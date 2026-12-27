"""Audio coverage, snapshot validation and background refresh scheduling."""

import json
import re
import threading
import time
from collections import OrderedDict

from app_files import (
    READER_DIR, TTS_CACHE_DIR, TTS_CACHE_STATS_SNAPSHOT_FILE, TTS_PACK_CACHE_DIR,
    ensure_private_directory, write_json_atomic,
)
from reader_audio import MAX_TTS_AUDIO_BYTES
from reader_store import (
    book_file_signature, book_record_path, book_summary, book_tts_sentence_index_path, load_book_index,
    read_book_record, read_book_summary,
)
from reader_tts_store import (
    TTS_OFFLINE_LOCK, TTS_SENTENCE_INDEX_VERSION, file_allocated_bytes, load_tts_pack_manifest,
    load_tts_sentence_index, open_tts_offline_db, pinned_tts_cache_keys, tts_cache_key,
    tts_cache_limit_bytes, tts_cache_path, tts_cache_ttl_seconds, tts_offline_profile_key,
    tts_pack_audio_path, tts_sentence_index_book_key, tts_sentence_index_chapter_key,
)


TTS_BOOK_STATS_DEBOUNCE_SECONDS = 5


def book_audio_sentence_counts(summary, settings, previous):
    """Verify existing counts only when their source changes; never parse a book here."""
    book_id = summary["id"]
    path = book_tts_sentence_index_path(book_id)
    try:
        book_stat = book_record_path(book_id).stat()
        stamp = [list(book_file_signature(book_stat)), list(book_file_signature(path.stat())),
                 int(settings.get("chunk_chars", 260))]
    except OSError:
        return None, None
    if (previous.get("source_stamp") == stamp
            and previous.get("content_revision", "") == summary.get("content_revision", "")):
        return previous.get("chapter_sentences"), stamp
    cached = load_tts_sentence_index(book_id)
    if (cached.get("version") != TTS_SENTENCE_INDEX_VERSION
            or cached.get("chunk_chars") != stamp[-1]
            or not isinstance(cached.get("chapters"), dict)):
        return None, stamp
    # Do not evict actively read books or hold the reader lock for a large record.
    book = json.loads(book_record_path(book_id).read_text(encoding="utf-8"))
    if not isinstance(book, dict) or book.get("content_revision", "") != summary.get("content_revision", ""):
        return None, stamp
    book_key = tts_sentence_index_book_key(book)
    if cached.get("book_key") != book_key:
        return None, stamp
    counts = {}
    for fallback, chapter in enumerate(book.get("chapters", [])):
        index = int(chapter.get("index", fallback))
        entry = cached["chapters"].get(str(index), {})
        if not isinstance(entry, dict):
            return None, stamp
        count = entry.get("sentence_count")
        if (type(count) is not int or count < 0
                or entry.get("source_key") != tts_sentence_index_chapter_key(book, chapter, fallback, book_key)):
            return None, stamp
        counts[str(index)] = count
    if len(counts) != int(summary.get("chapter_count", 0)):
        return None, stamp
    # A concurrent edit/deletion must not publish counts for a different source.
    if (list(book_file_signature(book_record_path(book_id).stat())) != stamp[0]
            or list(book_file_signature(path.stat())) != stamp[1]):
        return None, None
    return counts, stamp


def add_book_audio_coverage(book, chapter, chapter_hash, category, indexes):
    chapter = str(int(chapter))
    if int(chapter) < 0 or int(chapter) >= book["chapter_count"]:
        return
    variants = book["_chapters"].setdefault(chapter, {})
    coverage = variants.setdefault(chapter_hash, {"temporary": set(), "fixed": set()})
    coverage[category].update(int(index) for index in indexes if int(index) >= 0)


def add_book_audio_pack(books, manifest, pinned, sentence_files, settings, profile_key, manifest_size):
    book = books.get(manifest.get("book_id"))
    if book is None or manifest.get("kind", "chapter") != "chapter":
        return
    category = "fixed" if pinned else "temporary"
    files = book["_files"][category]
    if manifest.get("audio_source") == "tts_cache":
        key = manifest["audio_cache_key"]
        if key not in sentence_files:
            return
        files["s:" + key] = sentence_files[key]
    else:
        try:
            files["p:" + manifest["pack_key"]] = file_allocated_bytes(tts_pack_audio_path(manifest).stat())
        except OSError:
            return
    files["m:" + manifest["pack_key"]] = manifest_size
    keys = manifest.get("sentence_cache_keys")
    current_profile = manifest.get("profile_key") == profile_key
    if not isinstance(keys, list) and current_profile:
        keys = [tts_cache_key(segment.get("text", ""), settings) for segment in manifest["segments"]]
    for key in keys or []:
        if isinstance(key, str) and key in sentence_files:
            files["s:" + key] = sentence_files[key]
    if current_profile:
        if (("content_revision" in manifest and manifest["content_revision"] != book["content_revision"])
                or ("chunk_chars" in manifest and manifest["chunk_chars"] != int(settings.get("chunk_chars", 260)))):
            book["_coverage_unknown"] = True
            return
        add_book_audio_coverage(book, manifest["chapter_index"], manifest["chapter_hash"], category,
                                [segment["index"] for segment in manifest["segments"]])


def audio_cache_coverage_percent(covered, total):
    if not total or not 0 <= covered <= total:
        return None
    return 100.0 if covered == total else min(99.9, round(100 * covered / total, 1))


def valid_tts_cache_stats_snapshot(data):
    required = {
        "entries", "size_bytes", "disk_size_bytes", "cache_entries",
        "cache_disk_size_bytes", "limit_bytes", "ttl_days", "oldest_accessed_at",
        "newest_accessed_at", "expired_entries", "pinned_entries",
        "pinned_size_bytes", "pinned_disk_size_bytes", "fixed_entries",
        "fixed_disk_size_bytes", "pack_entries", "pack_size_bytes",
        "pinned_pack_entries", "pinned_pack_size_bytes",
    }
    return isinstance(data, dict) and required.issubset(data) and all(
        isinstance(data.get(key), int)
        and not isinstance(data.get(key), bool)
        and data[key] >= 0
        for key in required
    )


def valid_book_audio_statistics(data):
    """Validate persisted derived data once, before exposing or reusing it."""
    def number(value):
        return type(value) in (int, float) and 0 <= value < float("inf")

    def count(value):
        return type(value) is int and value >= 0

    def percent(value):
        return value is None or (number(value) and value <= 100)

    if (not isinstance(data, dict) or data.get("schema") != 1
            or not number(data.get("updated_at"))
            or not isinstance(data.get("profile_key"), str)
            or not count(data.get("chunk_chars")) or not data["chunk_chars"]
            or not isinstance(data.get("books"), dict)):
        return False
    for book_id, book in data["books"].items():
        if (not isinstance(book_id, str) or not re.fullmatch(r"[0-9a-f]{32}", book_id) or not isinstance(book, dict)
                or not isinstance(book.get("content_revision"), str)
                or not count(book.get("chapter_count"))
                or not number(book.get("source_modified_at"))
                or type(book.get("coverage_verified")) is not bool
                or not percent(book.get("coverage_percent"))
                or not isinstance(book.get("chapter_hashes"), dict)
                or any(not isinstance(value, str) for value in book["chapter_hashes"].values())):
            return False
        counts = book.get("chapter_sentences")
        if counts is not None and (not isinstance(counts, dict) or len(counts) != book["chapter_count"]
                                   or not all(key.isdigit() and int(key) < book["chapter_count"] and count(value)
                                              for key, value in counts.items())):
            return False
        if book.get("total_sentences") != (sum(counts.values()) if counts is not None else None):
            return False
        for category in ("temporary", "fixed"):
            group = book.get(category)
            if (not isinstance(group, dict)
                    or not all(count(group.get(key)) for key in ("size_bytes", "sentences", "chapters"))
                    or not (group.get("complete_chapters") is None or count(group["complete_chapters"]))
                    or not percent(group.get("coverage_percent"))):
                return False
        if book["coverage_verified"] and (
                counts is None or book["temporary"]["sentences"] + book["fixed"]["sentences"] > sum(counts.values())):
            return False
    return True


class AudioStatistics:
    def __init__(self, backend):
        self.backend = backend
        self._lock = threading.RLock()
        self._state = {
            "data": None,
            "revision": 0,
            "data_revision": -1,
            "refreshing": False,
            "full_refresh": False,
            "scanning_full": False,
            "recheck_pending": False,
            "rechecking": False,
            "error": "",
            "pending_books": set(),
            "stop_timers": {},
            "stopped_books": set(),
            "pruned": False,
            "listening_events": OrderedDict(),
            "progress_percent": 0,
            "snapshot_loaded": False,
        }

    def prepare_book_audio_statistics(self, settings, sentence_files, summaries=None, recheck=False):
        with self._lock:
            previous = (self._state["data"] or {}).get("book_audio", {}).get("books", {})
        if recheck:
            previous = {}
        books = {}
        profile_key = tts_offline_profile_key(settings)
        for summary in load_book_index() if summaries is None else summaries:
            if not isinstance(summary, dict):
                continue
            book_id = summary.get("id", "")
            if not re.fullmatch(r"[0-9a-f]{32}", book_id):
                continue
            try:
                counts, stamp = book_audio_sentence_counts(summary, settings, previous.get(book_id, {}))
                modified = book_record_path(book_id).stat().st_mtime
            except FileNotFoundError:
                continue
            except (OSError, ValueError, TypeError, KeyError):
                counts, stamp, modified = None, None, 0
            books[book_id] = {
                "content_revision": summary.get("content_revision", ""),
                "source_modified_at": modified,
                "chapter_count": int(summary.get("chapter_count", 0)),
                "chapter_sentences": counts, "source_stamp": stamp,
                "_files": {"temporary": {}, "fixed": {}},
                "_chapters": {},
                "_coverage_unknown": False,
            }
        if not books:
            return books
        with TTS_OFFLINE_LOCK:
            connection = open_tts_offline_db()
            try:
                rows = connection.execute(
                    "SELECT book_id, chapter_index, chapter_hash, profile_key, sentence_index, cache_key "
                    "FROM offline_tts_refs WHERE size_bytes > 0 AND audio_format = 'm4a' "
                    "AND book_id IN ({})".format(",".join("?" for _ in books)), tuple(books),
                ).fetchall()
            finally:
                connection.close()
        for row in rows:
            book = books.get(row["book_id"])
            size = sentence_files.get(row["cache_key"])
            if book is None or size is None:
                continue
            book["_files"]["fixed"]["s:" + row["cache_key"]] = size
            if row["profile_key"] == profile_key:
                add_book_audio_coverage(book, row["chapter_index"], row["chapter_hash"], "fixed", [row["sentence_index"]])
        return books

    def finish_book_audio_statistics(self, books, profile_key, settings):
        for book_id, book in list(books.items()):
            files = book.pop("_files")
            counts = book["chapter_sentences"]
            # Cache updates run in the statistics worker, never in a snapshot GET.
            # First-time playback also needs the shared denominator, without requiring
            # the user to open cache management or manually recalibrate the library.
            if counts is None and any(files.values()):
                try:
                    source = read_book_record(book_id)
                    if source.get("content_revision", "") == book["content_revision"]:
                        self.backend.ensure_tts_sentence_counts(source, settings, notify_statistics=False)
                        counts, stamp = book_audio_sentence_counts(book_summary(source), settings, {})
                        book["chapter_sentences"] = counts
                        book["source_stamp"] = stamp
                except (FileNotFoundError, ValueError):
                    # A concurrent delete/reparse queues fresh statistics of its own.
                    # Drop only the superseded book; genuine parsing errors still surface.
                    try:
                        current = read_book_summary(book_id)
                    except FileNotFoundError:
                        current = None
                    if current is None or current.get("content_revision", "") != book["content_revision"]:
                        books.pop(book_id, None)
                        continue
                    raise
            total = sum(counts.values()) if counts is not None else None
            categories = {
                name: {"size_bytes": sum(size for key, size in values.items()
                                         if name == "fixed" or key not in files["fixed"]),
                       "sentences": 0, "chapters": 0, "complete_chapters": 0}
                for name, values in files.items()
            }
            hashes, ambiguous = {}, book.pop("_coverage_unknown")
            for chapter, variants in book.pop("_chapters").items():
                if len(variants) != 1:
                    ambiguous = True
                    continue
                chapter_hash, coverage = next(iter(variants.items()))
                hashes[chapter] = chapter_hash
                # A fixed sentence can also occur in a partially fixed playback pack.
                coverage["temporary"].difference_update(coverage["fixed"])
                expected = counts.get(chapter) if counts is not None else None
                for name, indexes in coverage.items():
                    group = categories[name]
                    group["sentences"] += len(indexes)
                    group["chapters"] += bool(indexes)
                    group["complete_chapters"] += bool(expected and len(indexes) == expected)
                if expected is not None and len(coverage["temporary"] | coverage["fixed"]) > expected:
                    ambiguous = True
            known = counts is not None and not ambiguous
            for group in categories.values():
                empty = not group["size_bytes"] and not group["sentences"]
                group["coverage_percent"] = audio_cache_coverage_percent(group["sentences"], total) if known else None
                if empty:
                    group["coverage_percent"] = 0
                if not known:
                    group["complete_chapters"] = None
            book.update(categories)
            book["chapter_hashes"] = hashes
            book["total_sentences"] = total
            book["coverage_verified"] = known
            book["coverage_percent"] = audio_cache_coverage_percent(sum(g["sentences"] for g in categories.values()), total) if known else None
            if all(g["coverage_percent"] == 0 for g in categories.values()):
                book["coverage_percent"] = 0
        return {"schema": 1, "updated_at": time.time(), "profile_key": profile_key,
                "chunk_chars": int(settings.get("chunk_chars", 260)), "books": books}

    def scan_book_audio_statistics(self, book_ids, report_progress):
        """Reconcile only affected books, using the existing pack ownership index."""
        settings = self.backend.load_config()["reader_tts"]
        profile_key = tts_offline_profile_key(settings)
        with self._lock:
            previous = (self._state["data"] or {}).get("book_audio", {})
        summaries = {book["id"]: book for book in load_book_index() if isinstance(book, dict) and book.get("id")}
        compatible = (previous.get("schema") == 1 and previous.get("profile_key") == profile_key
                      and previous.get("chunk_chars") == int(settings.get("chunk_chars", 260)))
        merged = dict(previous.get("books", {})) if compatible else {}
        if not compatible:
            book_ids = set(summaries) | set(previous.get("books", {}))
        for position, book_id in enumerate(sorted(book_ids)):
            summary = summaries.get(book_id)
            if summary is None:
                merged.pop(book_id, None)
                continue
            paths = self.backend.audio_cache.tts_pack_manifests_for_book(book_id)
            manifests, keys = [], set()
            with TTS_OFFLINE_LOCK:
                connection = open_tts_offline_db()
                try:
                    keys.update(row[0] for row in connection.execute(
                        "SELECT cache_key FROM offline_tts_refs WHERE book_id=? AND size_bytes>0 AND audio_format='m4a'",
                        (book_id,),
                    ))
                finally:
                    connection.close()
            for path in paths:
                try:
                    manifest = load_tts_pack_manifest(path.stem)
                except (OSError, ValueError, TypeError, KeyError):
                    continue
                if not manifest or manifest.get("book_id") != book_id:
                    continue
                manifests.append((path, manifest))
                manifest_keys = manifest.get("sentence_cache_keys")
                if not isinstance(manifest_keys, list):
                    manifest_keys = ([tts_cache_key(segment.get("text", ""), settings) for segment in manifest["segments"]]
                                     if manifest.get("profile_key") == profile_key else [])
                keys.update(key for key in manifest_keys if isinstance(key, str))
                if manifest.get("audio_source") == "tts_cache":
                    keys.add(manifest.get("audio_cache_key", ""))
            sentence_files = {}
            for key in keys:
                if not re.fullmatch(r"[0-9a-f]{64}", key):
                    continue
                try:
                    path = tts_cache_path(key, "m4a")
                    stat = path.stat()
                    if not path.is_symlink() and 0 < stat.st_size <= MAX_TTS_AUDIO_BYTES:
                        sentence_files[key] = file_allocated_bytes(stat)
                except OSError:
                    continue
            books = self.prepare_book_audio_statistics(settings, sentence_files, [summary])
            pinned = self.backend.audio_cache.pinned_tts_pack_keys(book_id, paths)
            for index, (path, manifest) in enumerate(manifests):
                try:
                    add_book_audio_pack(books, manifest, path.stem in pinned, sentence_files, settings,
                                        profile_key, file_allocated_bytes(path.stat()))
                except (OSError, KeyError, TypeError, ValueError):
                    continue
                if index % 100 == 0:
                    report_progress(min(99, int(100 * (position + index / max(1, len(manifests))) / max(1, len(book_ids)))))
            merged.pop(book_id, None)
            merged.update(self.finish_book_audio_statistics(books, profile_key, settings)["books"])
            report_progress(min(99, int(100 * (position + 1) / max(1, len(book_ids)))))
        result = self.finish_book_audio_statistics({}, profile_key, settings)
        result["books"] = merged
        return result

    def scan_tts_cache_stats(self, report_progress=None, recheck=False):
        # Enumerate once; progress measures checked files, not estimated elapsed time.
        if recheck:
            self.backend.audio_cache.tts_pack_manifests_for_book(None, rebuild=True)
        sentence_paths = list(TTS_CACHE_DIR.glob("*.m4a"))
        pack_paths = list(TTS_PACK_CACHE_DIR.glob("*.m4a"))
        manifest_paths = list(TTS_PACK_CACHE_DIR.glob("*.json"))
        total_files = len(sentence_paths) + len(pack_paths) + len(manifest_paths)
        completed, last_percent = 0, -1

        def scan_paths(paths):
            nonlocal completed, last_percent
            for path in paths:
                yield path
                completed += 1
                percent = min(99, completed * 100 // max(1, total_files))
                if report_progress is not None and percent != last_percent:
                    report_progress(percent)
                    last_percent = percent

        now = time.time()
        ttl = tts_cache_ttl_seconds()
        limit = tts_cache_limit_bytes()
        entries = 0
        total_size = 0
        total_disk_size = 0
        oldest_accessed_at = None
        newest_accessed_at = None
        expired_entries = 0
        pinned_keys = pinned_tts_cache_keys(completed_only=True)
        pinned_entries = 0
        pinned_size = 0
        pinned_disk_size = 0
        sentence_files = {}
        if TTS_CACHE_DIR.exists():
            for path in scan_paths(sentence_paths):
                if not path.is_file() or path.is_symlink():
                    continue
                if not re.fullmatch(r"[0-9a-f]{64}", path.stem):
                    continue
                try:
                    stat = path.stat()
                except OSError:
                    continue
                if stat.st_size <= 0 or stat.st_size > MAX_TTS_AUDIO_BYTES:
                    continue
                allocated_size = file_allocated_bytes(stat)
                sentence_files[path.stem] = allocated_size
                if path.stem in pinned_keys:
                    pinned_entries += 1
                    pinned_size += stat.st_size
                    pinned_disk_size += allocated_size
                entries += 1
                total_size += stat.st_size
                total_disk_size += allocated_size
                oldest_accessed_at = stat.st_mtime if oldest_accessed_at is None else min(oldest_accessed_at, stat.st_mtime)
                newest_accessed_at = stat.st_mtime if newest_accessed_at is None else max(newest_accessed_at, stat.st_mtime)
                if now - stat.st_mtime > ttl and path.stem not in pinned_keys:
                    expired_entries += 1
        pack_entries = 0
        pack_size = 0
        pack_disk_size = 0
        pinned_pack_entries = 0
        pinned_pack_size = 0
        pinned_pack_disk_size = 0
        pinned_pack_keys = self.backend.audio_cache.pinned_tts_pack_keys(manifest_paths=manifest_paths)
        if TTS_PACK_CACHE_DIR.exists():
            for path in scan_paths(pack_paths):
                try:
                    stat = path.stat()
                except OSError:
                    continue
                manifest = load_tts_pack_manifest(path.stem)
                if not manifest:
                    continue
                pinned = path.stem in pinned_pack_keys
                allocated_size = file_allocated_bytes(stat)
                pack_entries += 1
                pack_size += stat.st_size
                pack_disk_size += allocated_size
                if pinned:
                    pinned_pack_entries += 1
                    pinned_pack_size += stat.st_size
                    pinned_pack_disk_size += allocated_size
        pack_manifest_disk_size = 0
        pinned_pack_manifest_disk_size = 0
        settings = self.backend.load_config()["reader_tts"]
        profile_key = tts_offline_profile_key(settings)
        book_audio = self.prepare_book_audio_statistics(settings, sentence_files, recheck=recheck)
        if TTS_PACK_CACHE_DIR.exists():
            for path in scan_paths(manifest_paths):
                manifest = load_tts_pack_manifest(path.stem)
                if not manifest:
                    continue
                try:
                    stat = path.stat()
                except OSError:
                    continue
                allocated_size = file_allocated_bytes(stat)
                pack_manifest_disk_size += allocated_size
                if path.stem in pinned_pack_keys:
                    pinned_pack_manifest_disk_size += allocated_size
                try:
                    add_book_audio_pack(book_audio, manifest, path.stem in pinned_pack_keys,
                                        sentence_files, settings, profile_key, allocated_size)
                except (KeyError, TypeError, ValueError):
                    continue
        cache_entries = max(0, entries - pinned_entries)
        cache_disk_size = (
            max(0, total_disk_size - pinned_disk_size)
            + max(0, pack_disk_size - pinned_pack_disk_size)
            + max(0, pack_manifest_disk_size - pinned_pack_manifest_disk_size)
        )
        fixed_disk_size = pinned_disk_size + pinned_pack_disk_size + pinned_pack_manifest_disk_size
        return {
            "entries": entries,
            "size_bytes": total_size,
            "disk_size_bytes": total_disk_size,
            "cache_entries": cache_entries,
            "cache_disk_size_bytes": cache_disk_size,
            "limit_bytes": limit,
            "ttl_days": max(1, round(ttl / 86400)),
            "oldest_accessed_at": int(oldest_accessed_at or 0),
            "newest_accessed_at": int(newest_accessed_at or 0),
            "expired_entries": expired_entries,
            "pinned_entries": pinned_entries,
            "pinned_size_bytes": pinned_size,
            "pinned_disk_size_bytes": pinned_disk_size,
            "fixed_entries": pinned_entries,
            "fixed_disk_size_bytes": fixed_disk_size,
            "pack_entries": pack_entries,
            "pack_size_bytes": pack_size,
            "pinned_pack_entries": pinned_pack_entries,
            "pinned_pack_size_bytes": pinned_pack_size,
            "book_audio": self.finish_book_audio_statistics(book_audio, profile_key, settings),
        }

    def load_tts_cache_stats_snapshot(self):
        with self._lock:
            if self._state["snapshot_loaded"]:
                return
            self._state["snapshot_loaded"] = True
            try:
                payload = json.loads(TTS_CACHE_STATS_SNAPSHOT_FILE.read_text(encoding="utf-8"))
            except (OSError, ValueError, RecursionError):
                return
            data = payload.get("data") if isinstance(payload, dict) and payload.get("schema") == 1 else None
            if not valid_tts_cache_stats_snapshot(data):
                return
            if not valid_book_audio_statistics(data.get("book_audio")):
                data.pop("book_audio", None)
            self._state["data"] = data
            # Reconcile once after a process restart, not on an elapsed-time schedule.
            self._state["data_revision"] = -1
        self.backend.app.logger.info(
            "tts cache stats snapshot loaded entries=%s packs=%s",
            data["entries"],
            data["pack_entries"],
        )

    def save_tts_cache_stats_snapshot(self, data):
        try:
            ensure_private_directory(READER_DIR)
            write_json_atomic(TTS_CACHE_STATS_SNAPSHOT_FILE, {
                "schema": 1,
                "saved_at": int(time.time()),
                "data": data,
            })
        except OSError as exc:
            self.backend.app.logger.warning("tts cache stats snapshot write failed error=%s", exc)

    def refresh_tts_cache_stats_snapshot(self):
        def report_progress(percent):
            with self._lock:
                self._state["progress_percent"] = percent

        while True:
            with self._lock:
                state = self._state
                full = state["full_refresh"] or state["data"] is None
                recheck = state["recheck_pending"]
                state["recheck_pending"] = False
                state["rechecking"] = recheck
                book_ids = set(state["pending_books"])
                state["full_refresh"] = False
                state["scanning_full"] = full
                state["pending_books"].clear()
                revision = state["revision"]
                state["progress_percent"] = 0
                state["error"] = ""
            started = time.perf_counter()
            try:
                if full:
                    data = self.scan_tts_cache_stats(report_progress, recheck=recheck)
                else:
                    audio = self.scan_book_audio_statistics(book_ids, report_progress)
                    with self._lock:
                        data = {**state["data"], "book_audio": audio}
                with self._lock:
                    state["data"] = data
                    if full:
                        state["data_revision"] = revision
                    state["progress_percent"] = 100
                self.save_tts_cache_stats_snapshot(data)
                self.backend.app.logger.info("tts cache stats refreshed scope=%s elapsed=%.3fs",
                                "all" if full else len(book_ids), time.perf_counter() - started)
            except Exception:
                self.backend.app.logger.exception("tts cache stats refresh failed")
                # Keep the old snapshot and failed work for the next event/manual retry.
                # Do not loop immediately on an unreadable file or unavailable database.
                with self._lock:
                    state["full_refresh"] |= full
                    state["recheck_pending"] |= recheck
                    state["pending_books"].update(book_ids)
                    state["error"] = "缓存统计更新失败，请点击刷新重试"
                    state["refreshing"] = False
                    state["scanning_full"] = False
                    state["rechecking"] = False
                return
            with self._lock:
                state["rechecking"] = False
                if not state["full_refresh"] and not state["pending_books"]:
                    state["refreshing"] = False
                    state["scanning_full"] = False
                    return

    def schedule_tts_cache_stats_refresh(self, force=False, book_ids=None, recheck=False):
        self.load_tts_cache_stats_snapshot()
        with self._lock:
            state = self._state
            if recheck:
                if state["refreshing"] and (state["rechecking"] or state["recheck_pending"]):
                    return False
                state["recheck_pending"] = True
                state["full_refresh"] = True
            if book_ids is None and not force and not recheck and state["refreshing"] and state["scanning_full"]:
                return False
            if book_ids is not None:
                state["pending_books"].update(book_ids)
            elif recheck or force or state["data"] is None or state["data_revision"] != state["revision"]:
                state["full_refresh"] = True
            else:
                return False
            if state["refreshing"]:
                return False
            state["refreshing"] = True
            state["progress_percent"] = 0
            state["error"] = ""
        try:
            threading.Thread(target=self.refresh_tts_cache_stats_snapshot, name="tts-cache-stats", daemon=True).start()
        except Exception:
            with self._lock:
                state["refreshing"] = False
                state["error"] = "缓存统计更新失败，请点击刷新重试"
            self.backend.app.logger.exception("tts cache stats worker could not start")
            return False
        return True

    def record_listening_event(self, book_id, session_id, client, sequence, playing):
        # Rapid pause/resume requests can arrive out of order.
        with self._lock:
            events = self._state["listening_events"]
            key = (session_id, client, book_id)
            if sequence <= events.get(key, 0):
                return
            events[key] = sequence
            events.move_to_end(key)
            while len(events) > 1024:
                events.popitem(last=False)
            self.update_listening_statistics(book_id, playing)

    def clear_listening_state(self, book_id):
        with self._lock:
            timer = self._state["stop_timers"].pop(book_id, None)
            if timer:
                timer.cancel()
            self._state["stopped_books"].discard(book_id)

    def update_listening_statistics(self, book_id, playing):
        # Debounce on the server: navigating away can suspend browser timers.
        with self._lock:
            state = self._state
            previous = state["stop_timers"].pop(book_id, None)
            if previous:
                previous.cancel()
            if playing:
                state["stopped_books"].discard(book_id)
                return
            state["stopped_books"].add(book_id)

            def stopped():
                with self._lock:
                    if state["stop_timers"].get(book_id) is not timer:
                        return
                    state["stop_timers"].pop(book_id, None)
                self.schedule_tts_cache_stats_refresh(book_ids={book_id})

            timer = threading.Timer(TTS_BOOK_STATS_DEBOUNCE_SECONDS, stopped)
            timer.daemon = True
            state["stop_timers"][book_id] = timer
            timer.start()

    def refresh_finished_book_audio(self, book_id):
        # An in-flight audio build can finish after the listener has already stopped.
        if self.backend.active_tts_offline_job_for_book(book_id):
            return
        with self._lock:
            if book_id in self._state["stopped_books"]:
                self.update_listening_statistics(book_id, False)

    def invalidate_tts_cache_stats(self, refresh=False, book_id=None):
        with self._lock:
            self._state["revision"] += 1
        if refresh:
            self.schedule_tts_cache_stats_refresh(force=True, book_ids={book_id} if book_id else None)

    def mark_cache_pruned(self):
        with self._lock:
            self._state["pruned"] = True

    def take_prune_notification(self):
        with self._lock:
            pruned = self._state["pruned"]
            self._state["pruned"] = False
            return pruned

    def book_audio_snapshot(self, settings, *, since, profile, chunk):
        profile_key = tts_offline_profile_key(settings)
        self.load_tts_cache_stats_snapshot()
        # Read-only: imports, cache changes, settings changes and explicit refresh
        # schedule the work. Opening this dialog must not start a library scan.
        with self._lock:
            data = (self._state["data"] or {}).get("book_audio")
            ready = (isinstance(data, dict) and data.get("schema") == 1
                     and data.get("profile_key") == profile_key
                     and data.get("chunk_chars") == int(settings.get("chunk_chars", 260)))
            refreshing = self._state["refreshing"] or bool(self._state["stop_timers"])
            progress_percent = self._state["progress_percent"] if self._state["refreshing"] else 0
            error = self._state["error"]
        result = {key: value for key, value in data.items() if key != "books"} if ready else {}
        unchanged = ready and (
            since == str(data["updated_at"])
            and profile == profile_key
            and chunk == str(data["chunk_chars"])
        )
        result.update({
            "ready": ready, "refreshing": refreshing, "progress_percent": progress_percent, "error": error,
            "profile_key": profile_key, "unchanged": unchanged,
            "books": {
                book_id: {key: value for key, value in book.items() if key != "source_stamp"}
                for book_id, book in data["books"].items()
            } if ready and not unchanged else {},
        })
        return result

    def tts_cache_stats(self):
        self.load_tts_cache_stats_snapshot()
        self.schedule_tts_cache_stats_refresh()
        with self._lock:
            data = self._state["data"]
            refreshing = self._state["refreshing"]
        if data is not None:
            result = {key: value for key, value in data.items() if key != "book_audio"}
            result["refreshing"] = refreshing
            return result
        # Initial requests share the background scan, never launch a second full scan.
        return {"ready": False, "refreshing": refreshing, "limit_bytes": tts_cache_limit_bytes(),
                "ttl_days": max(1, round(tts_cache_ttl_seconds() / 86400))}
