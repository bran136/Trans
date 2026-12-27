"""Server-side downloads, job lifecycle and per-book offline status snapshots."""

import hashlib
import json
import sqlite3
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

from app_files import (
    TTS_CACHE_DIR, ensure_private_directory, write_json_atomic, write_private_bytes_atomic,
)
from reader_store import book_dir, display_chapter_title, read_book_record
from reader_tts_store import (
    TTS_CACHE_LOCK, TTS_OFFLINE_JOB_RETENTION_SECONDS, TTS_OFFLINE_LOCK, TTS_PACK_CACHE_LOCK,
    TTS_PACK_SCHEMA_VERSION, TTS_SENTENCE_INDEX_VERSION, load_tts_offline_refs_by_chapter,
    load_tts_sentence_index, open_tts_offline_db, public_tts_pack_manifest, remove_tts_offline_ref,
    save_tts_offline_ref, tts_cache_path, tts_offline_profile_key, tts_pack_specs,
    valid_tts_offline_pack, valid_tts_offline_sentence_indexes,
    valid_tts_offline_sentence_indexes_from_rows,
)


TTS_OFFLINE_STATUS_SNAPSHOT_VERSION = 1
TTS_OFFLINE_STATUS_LOCKS = tuple(threading.Lock() for _ in range(32))
TTS_OFFLINE_JOB_LOCK = threading.RLock()
TTS_OFFLINE_JOBS = OrderedDict()
TTS_OFFLINE_CHAPTER_WORKERS = 2
TTS_OFFLINE_MAX_CHAPTERS = 300
TTS_OFFLINE_PACK_WORKERS = 2


def tts_offline_status_lock(book_id):
    return TTS_OFFLINE_STATUS_LOCKS[
        int(book_id[:8], 16) % len(TTS_OFFLINE_STATUS_LOCKS)
    ]


def tts_offline_status_snapshot_path(book_id, profile_key):
    return book_dir(book_id) / f"tts_offline_status_{profile_key}.json"


def invalidate_tts_offline_status_snapshot(book_id, profile_key):
    with tts_offline_status_lock(book_id):
        try:
            tts_offline_status_snapshot_path(book_id, profile_key).unlink()
        except OSError:
            pass


def tts_offline_ref_fingerprint(book_id, profile_key):
    with TTS_OFFLINE_LOCK:
        connection = open_tts_offline_db()
        try:
            row = connection.execute(
                """
                SELECT COUNT(*) AS entries,
                       COALESCE(SUM(size_bytes), 0) AS size_bytes,
                       COALESCE(MAX(created_at), 0) AS newest_created_at,
                       COALESCE(SUM(chapter_index), 0) AS chapter_sum,
                       COALESCE(SUM(sentence_index), 0) AS sentence_sum
                FROM offline_tts_refs
                WHERE book_id = ? AND profile_key = ?
                """,
                (book_id, profile_key),
            ).fetchone()
        finally:
            connection.close()
    return [
        int(row["entries"]),
        int(row["size_bytes"]),
        float(row["newest_created_at"]),
        int(row["chapter_sum"]),
        int(row["sentence_sum"]),
    ]


def tts_offline_book_signature(book, settings):
    sentence_index = load_tts_sentence_index(book["id"])
    payload = {
        "sentence_index_version": TTS_SENTENCE_INDEX_VERSION,
        "pack_schema_version": TTS_PACK_SCHEMA_VERSION,
        "chunk_chars": int(settings.get("chunk_chars", 260)),
        "sentence_index": sentence_index,
        "chapter_titles": [
            [
                int(chapter.get("index", index)),
                display_chapter_title(chapter, index),
            ]
            for index, chapter in enumerate(book.get("chapters", []))
        ],
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def load_tts_offline_status_snapshot(book_id, profile_key, book_signature, ref_fingerprint):
    path = tts_offline_status_snapshot_path(book_id, profile_key)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if (
        not isinstance(payload, dict)
        or payload.get("version") != TTS_OFFLINE_STATUS_SNAPSHOT_VERSION
        or payload.get("profile_key") != profile_key
        or payload.get("book_signature") != book_signature
        or payload.get("ref_fingerprint") != ref_fingerprint
        or not isinstance(payload.get("status"), dict)
        or not isinstance(payload["status"].get("chapters"), list)
    ):
        return None
    return payload["status"]


def cleanup_tts_offline_jobs_locked():
    cutoff = time.time() - TTS_OFFLINE_JOB_RETENTION_SECONDS
    stale = [
        job_id for job_id, job in TTS_OFFLINE_JOBS.items()
        if job.get("status") in {"done", "error", "cancelled"} and job.get("updated_at", 0) < cutoff
    ]
    for job_id in stale:
        TTS_OFFLINE_JOBS.pop(job_id, None)


def active_tts_offline_job_for_book(book_id):
    with TTS_OFFLINE_JOB_LOCK:
        cleanup_tts_offline_jobs_locked()
        job = next((
            item for item in TTS_OFFLINE_JOBS.values()
            if item.get("book_id") == book_id and item.get("status") in {"queued", "running"}
        ), None)
        return public_tts_offline_job(job) if job else None


def public_tts_offline_job(job):
    return {
        key: job.get(key)
        for key in (
            "id", "book_id", "chapter_indexes", "status", "message", "progress", "total_sentences",
            "completed_sentences", "failed_sentences", "cached_sentences", "generated_sentences",
            "total_packs", "completed_packs", "failed_packs", "size_bytes", "error",
            "cancel_requested", "created_at", "updated_at",
        )
    }


def update_tts_offline_job(job_id, **updates):
    with TTS_OFFLINE_JOB_LOCK:
        job = TTS_OFFLINE_JOBS.get(job_id)
        if not job:
            return
        job.update(updates)
        job["updated_at"] = time.time()
        total = max(1, int(job.get("total_sentences") or 0))
        completed = int(job.get("completed_sentences") or 0) + int(job.get("failed_sentences") or 0)
        if job.get("status") == "done":
            job["progress"] = 100
        elif total:
            job["progress"] = min(99, round(completed / total * 100))


def tts_offline_job_cancel_requested(job_id):
    with TTS_OFFLINE_JOB_LOCK:
        job = TTS_OFFLINE_JOBS.get(job_id)
        return bool(job and job.get("cancel_requested"))


class OfflineAudio:
    def __init__(self, backend):
        self.backend = backend

    def tts_offline_chapter_status(
        self,
        book,
        chapter_record,
        fallback_index,
        settings,
        profile_key,
        chapter_rows=None,
        inspect=False,
        known_sentence_count=None,
    ):
        chapter_index = int(chapter_record.get("index", fallback_index))
        rows = list(chapter_rows or [])
        if not rows and not inspect:
            if known_sentence_count is None:
                known_sentence_count = len(self.backend.tts_offline_chapter_data(
                    book, chapter_index, settings, include_cache_keys=False,
                )["sentences"])
            return {
                "index": chapter_index,
                "title": display_chapter_title(chapter_record, fallback_index),
                "chapter_hash": "",
                "server_sentences": 0,
                "total_sentences": int(known_sentence_count),
                "server_packs": 0,
                "total_packs": None,
                "server_size_bytes": 0,
                "server_sentence_size_bytes": 0,
                "server_pack_size_bytes": 0,
            }

        chapter = self.backend.tts_offline_chapter_data(book, chapter_index, settings)
        valid_sentences = valid_tts_offline_sentence_indexes_from_rows(chapter, rows)
        sentence_size_bytes = 0
        seen_sentence_keys = set()
        for sentence in chapter["sentences"]:
            if sentence["index"] not in valid_sentences or sentence["cache_key"] in seen_sentence_keys:
                continue
            seen_sentence_keys.add(sentence["cache_key"])
            try:
                sentence_size_bytes += tts_cache_path(sentence["cache_key"], "m4a").stat().st_size
            except OSError:
                pass
        pack_size_bytes = 0
        pack_count = 0
        specs = tts_pack_specs(chapter, settings)
        for spec in specs:
            manifest = valid_tts_offline_pack(book["id"], chapter, spec, profile_key, valid_sentences)
            if not manifest:
                continue
            pack_count += 1
            pack_size_bytes += int(manifest.get(
                "cache_size_bytes",
                manifest.get("size_bytes", 0),
            ))
        return {
            "index": chapter_index,
            "title": display_chapter_title(chapter_record, fallback_index),
            "chapter_hash": chapter["hash"],
            "server_sentences": len(valid_sentences),
            "total_sentences": len(chapter["sentences"]),
            "server_packs": pack_count,
            "total_packs": len(specs),
            "server_size_bytes": sentence_size_bytes + pack_size_bytes,
            "server_sentence_size_bytes": sentence_size_bytes,
            "server_pack_size_bytes": pack_size_bytes,
        }

    def save_tts_offline_status_snapshot(
        self,
        book_id,
        profile_key,
        book_signature,
        ref_fingerprint,
        status,
    ):
        try:
            write_json_atomic(
                tts_offline_status_snapshot_path(book_id, profile_key),
                {
                    "version": TTS_OFFLINE_STATUS_SNAPSHOT_VERSION,
                    "saved_at": int(time.time()),
                    "profile_key": profile_key,
                    "book_signature": book_signature,
                    "ref_fingerprint": ref_fingerprint,
                    "status": status,
                },
            )
        except OSError as exc:
            self.backend.app.logger.warning("tts offline status snapshot write failed book=%s error=%s", book_id, exc)

    def tts_offline_book_status(self, book, settings, use_snapshot=True):
        started = time.perf_counter()
        book, sentence_counts = self.backend.ensure_tts_sentence_counts(book, settings)
        sentence_index_seconds = time.perf_counter() - started
        profile_key = tts_offline_profile_key(settings)
        book_signature = tts_offline_book_signature(book, settings)
        lock = tts_offline_status_lock(book["id"])

        with lock:
            refs_started = time.perf_counter()
            ref_fingerprint = tts_offline_ref_fingerprint(book["id"], profile_key)
            refs_seconds = time.perf_counter() - refs_started
            snapshot_started = time.perf_counter()
            if use_snapshot:
                cached = load_tts_offline_status_snapshot(
                    book["id"],
                    profile_key,
                    book_signature,
                    ref_fingerprint,
                )
                if cached is not None:
                    return cached, {
                        "sentence_index_seconds": sentence_index_seconds,
                        "refs_seconds": refs_seconds,
                        "chapters_seconds": 0.0,
                        "snapshot_seconds": time.perf_counter() - snapshot_started,
                        "snapshot_hit": True,
                        "total_seconds": time.perf_counter() - started,
                    }

            snapshot_seconds = time.perf_counter() - snapshot_started
            refs_started = time.perf_counter()
            refs_by_chapter = load_tts_offline_refs_by_chapter(book["id"], profile_key)
            refs_seconds += time.perf_counter() - refs_started
            chapters_started = time.perf_counter()
            chapters = [
                self.tts_offline_chapter_status(
                    book,
                    chapter_record,
                    index,
                    settings,
                    profile_key,
                    refs_by_chapter.get(int(chapter_record.get("index", index)), []),
                    known_sentence_count=sentence_counts[int(chapter_record.get("index", index))],
                )
                for index, chapter_record in enumerate(book.get("chapters", []))
            ]
            chapters_seconds = time.perf_counter() - chapters_started

            voice_id = settings.get("voice_id") or "冰糖"
            voice = next((item for item in self.backend.TTS_VOICE_OPTIONS if item.get("id") == voice_id), None)
            status = {
                "profile_key": profile_key,
                "profile_label": (voice or {}).get("name") or voice_id,
                "pack_schema_version": TTS_PACK_SCHEMA_VERSION,
                "chapters": chapters,
            }
            if use_snapshot and ref_fingerprint == tts_offline_ref_fingerprint(book["id"], profile_key):
                self.save_tts_offline_status_snapshot(
                    book["id"],
                    profile_key,
                    book_signature,
                    ref_fingerprint,
                    status,
                )

        return status, {
            "sentence_index_seconds": sentence_index_seconds,
            "refs_seconds": refs_seconds,
            "chapters_seconds": chapters_seconds,
            "snapshot_seconds": snapshot_seconds,
            "snapshot_hit": False,
            "total_seconds": time.perf_counter() - started,
        }

    def tts_offline_chapter_manifest(self, book, chapter_index, config):
        settings = config["reader_tts"]
        profile_key = tts_offline_profile_key(settings)
        chapter = self.backend.tts_offline_chapter_data(book, chapter_index, settings)
        valid_sentences = valid_tts_offline_sentence_indexes(book["id"], chapter, profile_key)
        entries = []
        specs = tts_pack_specs(chapter, settings)
        for position, spec in enumerate(specs):
            manifest = valid_tts_offline_pack(book["id"], chapter, spec, profile_key, valid_sentences)
            if not manifest:
                continue
            entries.append(public_tts_pack_manifest(
                manifest,
                f"/api/books/{book['id']}/tts-offline/chapters/{chapter['index']}/packs/{spec['pack_key']}",
                specs[position + 1:],
            ))
        return {
            "book_id": book["id"],
            "chapter_index": chapter["index"],
            "chapter_title": chapter["title"],
            "chapter_hash": chapter["hash"],
            "profile_key": profile_key,
            "sentence_count": len(chapter["sentences"]),
            "pack_count": len(specs),
            "entries": entries,
        }

    def process_tts_offline_job(self, job_id, book_id, chapter_indexes):
        try:
            config = self.backend.load_config()
            config = json.loads(json.dumps(config))
            config["reader_tts"]["cache_enabled"] = True
            settings = config["reader_tts"]
            book = read_book_record(book_id)
            chapters = [self.backend.tts_offline_chapter_data(book, index, settings) for index in chapter_indexes]
            total = sum(len(chapter["sentences"]) for chapter in chapters)
            total_packs = sum(len(tts_pack_specs(chapter, settings)) for chapter in chapters)
            if tts_offline_job_cancel_requested(job_id):
                update_tts_offline_job(job_id, status="cancelled", message="任务已取消", total_sentences=total)
                return
            worker_count = min(TTS_OFFLINE_CHAPTER_WORKERS, len(chapters))
            message = "正在生成并固定服务器缓存"
            if worker_count > 1:
                message += f"（{worker_count} 章并行）"
            update_tts_offline_job(
                job_id,
                status="running",
                message=message,
                total_sentences=total,
                total_packs=total_packs,
            )
            profile_key = tts_offline_profile_key(settings)
            audio_format = "m4a"
            stats = {
                "completed_sentences": 0,
                "failed_sentences": 0,
                "cached_sentences": 0,
                "generated_sentences": 0,
                "completed_packs": 0,
                "failed_packs": 0,
                "size_bytes": 0,
                "error": "",
            }
            stats_lock = threading.Lock()

            def process_chapter(chapter):
                for sentence in chapter["sentences"]:
                    if tts_offline_job_cancel_requested(job_id):
                        return
                    save_tts_offline_ref(book_id, chapter, sentence, profile_key, audio_format)
                    succeeded = False
                    cached_result = False
                    size = 0
                    error = ""
                    try:
                        result = self.backend.synthesis.synthesize_reader_tts(sentence["text"], config)
                        path = result.get("path") or tts_cache_path(sentence["cache_key"], audio_format)
                        if not path.is_file() and result.get("data"):
                            with TTS_CACHE_LOCK:
                                ensure_private_directory(TTS_CACHE_DIR)
                                write_private_bytes_atomic(path, result["data"])
                        size = path.stat().st_size
                        save_tts_offline_ref(book_id, chapter, sentence, profile_key, audio_format, size)
                        succeeded = True
                        cached_result = bool(result.get("cached"))
                    except Exception as exc:
                        error = " ".join(str(exc).split())[:500]
                        try:
                            remove_tts_offline_ref(book_id, chapter["index"], sentence["index"], profile_key)
                        except sqlite3.Error as cleanup_error:
                            self.backend.app.logger.warning(
                                "tts offline failed ref cleanup error book=%s chapter=%s sentence=%s error=%s",
                                book_id,
                                chapter["index"],
                                sentence["index"],
                                cleanup_error,
                            )
                        self.backend.app.logger.warning(
                            "tts offline sentence failed book=%s chapter=%s sentence=%s key=%s chars=%s error=%s",
                            book_id,
                            chapter["index"],
                            sentence["index"],
                            sentence["cache_key"][:12],
                            len(sentence["text"]),
                            error,
                        )

                    with stats_lock:
                        if succeeded:
                            stats["completed_sentences"] += 1
                            stats["size_bytes"] += size
                            if cached_result:
                                stats["cached_sentences"] += 1
                            else:
                                stats["generated_sentences"] += 1
                        else:
                            stats["failed_sentences"] += 1
                            stats["error"] = error
                        update_tts_offline_job(job_id, **stats)

                if tts_offline_job_cancel_requested(job_id):
                    return
                valid_sentences = valid_tts_offline_sentence_indexes(book_id, chapter, profile_key)
                pack_specs = tts_pack_specs(chapter, settings)
                if pack_specs:
                    update_tts_offline_job(job_id, message="正在生成固定播放包")

                def process_pack(spec):
                    if tts_offline_job_cancel_requested(job_id):
                        return
                    required = {int(item["index"]) for item in spec["sentences"]}
                    succeeded = False
                    error = ""
                    try:
                        if not required.issubset(valid_sentences):
                            raise ValueError("播放包包含生成失败的句子")
                        self.backend.synthesis.build_reader_tts_pack(book_id, chapter, spec, config, prune_cache=False)
                        succeeded = True
                    except Exception as exc:
                        error = " ".join(str(exc).split())[:500]
                        self.backend.app.logger.warning(
                            "tts offline pack failed book=%s chapter=%s pack=%s sentences=%s-%s error=%s",
                            book_id,
                            chapter["index"],
                            spec["pack_key"][:12],
                            spec["start_sentence_index"],
                            spec["end_sentence_index"],
                            error,
                        )
                    with stats_lock:
                        if succeeded:
                            stats["completed_packs"] += 1
                        else:
                            stats["failed_packs"] += 1
                            if not stats["error"]:
                                stats["error"] = error
                        update_tts_offline_job(job_id, **stats)

                pack_worker_count = min(TTS_OFFLINE_PACK_WORKERS, len(pack_specs))
                if pack_worker_count == 1:
                    process_pack(pack_specs[0])
                elif pack_worker_count > 1:
                    with ThreadPoolExecutor(
                        max_workers=pack_worker_count,
                        thread_name_prefix="tts-offline-pack",
                    ) as executor:
                        list(executor.map(process_pack, pack_specs))

            if worker_count == 1:
                process_chapter(chapters[0])
            else:
                with ThreadPoolExecutor(
                    max_workers=worker_count,
                    thread_name_prefix="tts-offline-chapter",
                ) as executor:
                    list(executor.map(process_chapter, chapters))

            self.backend.audio_cache.maybe_prune_tts_pack_cache(force=True)

            with stats_lock:
                final_stats = dict(stats)
            cached = final_stats["cached_sentences"]
            generated = final_stats["generated_sentences"]
            failed = final_stats["failed_sentences"]
            completed_packs = final_stats["completed_packs"]
            failed_packs = final_stats["failed_packs"]
            total_size = final_stats["size_bytes"]
            if tts_offline_job_cancel_requested(job_id):
                message = f"已取消：复用 {cached} 句，生成 {generated} 句"
                if failed:
                    message += f"，失败 {failed} 句"
                update_tts_offline_job(job_id, status="cancelled", message=message)
                self.backend.app.logger.info(
                    "tts offline job cancelled book=%s chapters=%s cached=%s generated=%s failed=%s bytes=%s",
                    book_id,
                    len(chapter_indexes),
                    cached,
                    generated,
                    failed,
                    total_size,
                )
                return
            message = f"完成：复用 {cached} 句，生成 {generated} 句"
            if failed:
                message += f"，失败 {failed} 句"
            message += f"；播放包 {completed_packs}/{total_packs}"
            if failed_packs:
                message += f"，失败 {failed_packs} 包"
            update_tts_offline_job(job_id, status="done", message=message)
            self.backend.app.logger.info(
                "tts offline job done book=%s chapters=%s cached=%s generated=%s failed=%s bytes=%s",
                book_id,
                len(chapter_indexes),
                cached,
                generated,
                failed,
                total_size,
            )
        except Exception as exc:
            self.backend.app.logger.warning("tts offline job failed book=%s error=%s", book_id, exc)
            update_tts_offline_job(job_id, status="error", message="服务器固定缓存失败", error=str(exc))
        finally:
            self.backend.invalidate_tts_cache_stats(refresh=True, book_id=book_id)

    def delete_tts_offline_refs(self, book_id, chapter_indexes=None, profile_key=None, delete_files=False):
        with TTS_OFFLINE_LOCK:
            connection = open_tts_offline_db()
            try:
                params = [book_id]
                where = "book_id = ?"
                if chapter_indexes is not None:
                    placeholders = ",".join("?" for _ in chapter_indexes)
                    if not placeholders:
                        return {"entries": 0, "size_bytes": 0}
                    where += f" AND chapter_index IN ({placeholders})"
                    params.extend(chapter_indexes)
                if profile_key:
                    where += " AND profile_key = ?"
                    params.append(profile_key)
                rows = connection.execute(
                    f"SELECT DISTINCT cache_key, audio_format, size_bytes FROM offline_tts_refs WHERE {where}",
                    params,
                ).fetchall()
                with connection:
                    connection.execute(f"DELETE FROM offline_tts_refs WHERE {where}", params)
            finally:
                connection.close()
        affected_size = sum(max(0, int(row["size_bytes"] or 0)) for row in rows)
        # Every reference for this book is gone, so its own manifests cannot still
        # be pinned. Partial removals still protect packs used by other chapters.
        preserve_pinned_packs = chapter_indexes is not None or bool(profile_key)
        with TTS_PACK_CACHE_LOCK:
            removed_packs = self.backend.audio_cache.delete_unpinned_tts_pack_files(
                book_id, chapter_indexes, profile_key, preserve_pinned_packs,
            )
        removed_size = int(removed_packs["size_bytes"])
        if not delete_files:
            result = {
                "entries": len(rows),
                "pack_entries": removed_packs["entries"],
                "size_bytes": affected_size + removed_size,
                "removed_size_bytes": removed_size,
            }
            self.backend.invalidate_tts_cache_stats(refresh=True, book_id=book_id)
            return result
        removed_size += self.backend.audio_cache.delete_unreferenced_tts_files(rows)
        result = {
            "entries": len(rows),
            "pack_entries": removed_packs["entries"],
            "size_bytes": affected_size + removed_packs["size_bytes"],
            "removed_size_bytes": removed_size,
        }
        # Deleted single audio can also back another book's unpinned alias pack.
        self.backend.invalidate_tts_cache_stats(refresh=True)
        return result
