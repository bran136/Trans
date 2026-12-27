"""Audio keys, sentence indexes, SQLite references and pack manifests shared by playback and offline jobs."""

import hashlib
import json
import os
import re
import sqlite3
import threading
import time

from app_files import (
    READER_DIR, TTS_CACHE_DIR, TTS_OFFLINE_DB, TTS_PACK_CACHE_DIR, ensure_private_directory,
)
from reader_audio import (
    MAX_TTS_AUDIO_BYTES, TTS_PACK_MIN_SECONDS, estimate_tts_duration, tts_pack_sentence_groups,
)
from reader_store import READER_IO_LOCK, book_dir, book_tts_sentence_index_path


MAX_TTS_PACK_BYTES = 32 * 1024 * 1024
TTS_PACK_SCHEMA_VERSION = 2
TTS_PACK_PREFETCH_HINT_LIMIT = 16
TTS_SENTENCE_INDEX_VERSION = 1
TTS_CACHE_LOCK = threading.RLock()
TTS_CACHE_KEY_LOCKS = tuple(threading.Lock() for _ in range(64))
TTS_PACK_KEY_LOCKS = tuple(threading.Lock() for _ in range(32))
TTS_SENTENCE_INDEX_LOCKS = tuple(threading.Lock() for _ in range(32))
TTS_PACK_CACHE_LOCK = threading.RLock()
TTS_OFFLINE_LOCK = threading.RLock()
TTS_OFFLINE_JOB_RETENTION_SECONDS = 3600
TTS_AUDIO_FORMATS = {
    "m4a": "audio/mp4",
}


def tts_cache_limit_bytes():
    try:
        limit_mb = int(os.getenv("TTS_CACHE_LIMIT_MB", "80"))
    except ValueError:
        limit_mb = 80
    return max(10, min(limit_mb, 8192)) * 1024 * 1024


def tts_cache_ttl_seconds():
    try:
        ttl_days = int(os.getenv("TTS_CACHE_TTL_DAYS", "7"))
    except ValueError:
        ttl_days = 7
    return max(1, min(ttl_days, 365)) * 24 * 60 * 60


def file_allocated_bytes(stat):
    blocks = getattr(stat, "st_blocks", None)
    if blocks is None or blocks <= 0:
        return max(0, int(stat.st_size))
    return int(blocks) * 512


def clean_tts_text(value, max_chars):
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:max_chars]


def tts_cache_payload(text, settings):
    return {
        "schema": 2,
        "provider": "mimo",
        "text": text,
        "model": settings.get("model"),
        "voice_id": settings.get("voice_id"),
        # Keep the legacy cache namespace so converted WAV files retain their keys.
        "format": "wav",
        "style_prompt": settings.get("style_prompt"),
    }


def tts_cache_key(text, settings):
    raw = json.dumps(tts_cache_payload(text, settings), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def tts_cache_path(cache_key, audio_format):
    suffix = audio_format if audio_format in TTS_AUDIO_FORMATS else "m4a"
    return TTS_CACHE_DIR / f"{cache_key}.{suffix}"


def tts_cache_key_lock(cache_key):
    return TTS_CACHE_KEY_LOCKS[int(cache_key[:8], 16) % len(TTS_CACHE_KEY_LOCKS)]


def open_tts_offline_db():
    ensure_private_directory(READER_DIR)
    connection = sqlite3.connect(TTS_OFFLINE_DB, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA busy_timeout=30000")
    connection.execute("PRAGMA synchronous=NORMAL")
    os.chmod(TTS_OFFLINE_DB, 0o600)
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS offline_tts_refs (
            book_id TEXT NOT NULL,
            chapter_index INTEGER NOT NULL,
            chapter_hash TEXT NOT NULL,
            sentence_index INTEGER NOT NULL,
            sentence_text TEXT NOT NULL,
            profile_key TEXT NOT NULL,
            cache_key TEXT NOT NULL,
            audio_format TEXT NOT NULL,
            size_bytes INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            PRIMARY KEY (book_id, chapter_index, sentence_index, profile_key)
        )
        """
    )
    connection.execute("CREATE INDEX IF NOT EXISTS offline_tts_cache_key ON offline_tts_refs(cache_key)")
    connection.execute("CREATE INDEX IF NOT EXISTS offline_tts_book_profile ON offline_tts_refs(book_id, profile_key)")
    connection.commit()
    return connection


def tts_offline_profile_key(settings):
    payload = tts_cache_payload("", settings)
    payload.pop("text", None)
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def tts_sentence_index_book_key(book):
    payload = {
        "format": book.get("format", ""),
        "metadata_version": int(book.get("metadata_version") or 0),
    }
    if book.get("format") == "epub":
        stored_name = book.get("stored_name", "")
        source_path = book_dir(book["id"]) / stored_name if stored_name else None
        try:
            stat = source_path.stat() if source_path else None
        except OSError:
            stat = None
        payload.update({
            "stored_name": stored_name,
            "omit_epub_notes": True,
            "source_size": int(stat.st_size) if stat else -1,
            "source_mtime_ns": int(stat.st_mtime_ns) if stat else -1,
            "chapters": [
                [
                    int(chapter.get("index", index)),
                    chapter.get("href", ""),
                    chapter.get("fragment", ""),
                    chapter.get("end_fragment", ""),
                ]
                for index, chapter in enumerate(book.get("chapters", []))
            ],
        })
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def tts_sentence_index_chapter_key(book, chapter_record, fallback_index, book_key):
    if book.get("format") == "epub":
        payload = {
            "book": book_key,
            "index": int(chapter_record.get("index", fallback_index)),
            "href": chapter_record.get("href", ""),
            "fragment": chapter_record.get("fragment", ""),
            "end_fragment": chapter_record.get("end_fragment", ""),
        }
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    else:
        raw = str(chapter_record.get("text", ""))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def load_tts_sentence_index(book_id):
    path = book_tts_sentence_index_path(book_id)
    with READER_IO_LOCK:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return {}
    return data if isinstance(data, dict) else {}


def pinned_tts_cache_keys(completed_only=False):
    pending_cutoff = time.time() - TTS_OFFLINE_JOB_RETENTION_SECONDS
    where = "size_bytes > 0 AND audio_format = 'm4a'" if completed_only else "size_bytes > 0 OR created_at >= ?"
    params = () if completed_only else (pending_cutoff,)
    with TTS_OFFLINE_LOCK:
        connection = open_tts_offline_db()
        try:
            return {
                row["cache_key"]
                for row in connection.execute(
                    f"SELECT DISTINCT cache_key FROM offline_tts_refs WHERE {where}",
                    params,
                )
            }
        finally:
            connection.close()


def is_tts_cache_pinned(cache_key):
    pending_cutoff = time.time() - TTS_OFFLINE_JOB_RETENTION_SECONDS
    with TTS_OFFLINE_LOCK:
        connection = open_tts_offline_db()
        try:
            row = connection.execute(
                "SELECT 1 FROM offline_tts_refs WHERE cache_key = ? AND (size_bytes > 0 OR created_at >= ?) LIMIT 1",
                (cache_key, pending_cutoff),
            ).fetchone()
            return row is not None
        finally:
            connection.close()


def save_tts_offline_ref(book_id, chapter, sentence, profile_key, audio_format, size_bytes=0):
    with TTS_OFFLINE_LOCK:
        connection = open_tts_offline_db()
        try:
            with connection:
                connection.execute(
                    """
                    INSERT INTO offline_tts_refs (
                        book_id, chapter_index, chapter_hash, sentence_index, sentence_text,
                        profile_key, cache_key, audio_format, size_bytes, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(book_id, chapter_index, sentence_index, profile_key) DO UPDATE SET
                        chapter_hash = excluded.chapter_hash,
                        sentence_text = excluded.sentence_text,
                        cache_key = excluded.cache_key,
                        audio_format = excluded.audio_format,
                        size_bytes = CASE WHEN offline_tts_refs.cache_key = excluded.cache_key AND excluded.size_bytes = 0 THEN offline_tts_refs.size_bytes ELSE excluded.size_bytes END,
                        created_at = excluded.created_at
                    """,
                    (
                        book_id,
                        chapter["index"],
                        chapter["hash"],
                        sentence["index"],
                        sentence["text"],
                        profile_key,
                        sentence["cache_key"],
                        audio_format,
                        max(0, int(size_bytes)),
                        time.time(),
                    ),
                )
        finally:
            connection.close()


def remove_tts_offline_ref(book_id, chapter_index, sentence_index, profile_key):
    with TTS_OFFLINE_LOCK:
        connection = open_tts_offline_db()
        try:
            with connection:
                connection.execute(
                    "DELETE FROM offline_tts_refs WHERE book_id = ? AND chapter_index = ? AND sentence_index = ? AND profile_key = ?",
                    (book_id, chapter_index, sentence_index, profile_key),
                )
        finally:
            connection.close()


def load_tts_offline_refs_by_chapter(book_id, profile_key):
    with TTS_OFFLINE_LOCK:
        connection = open_tts_offline_db()
        try:
            rows = connection.execute(
                """
                SELECT chapter_index, chapter_hash, sentence_index, sentence_text,
                       cache_key, audio_format
                FROM offline_tts_refs
                WHERE book_id = ? AND profile_key = ? AND size_bytes > 0
                """,
                (book_id, profile_key),
            ).fetchall()
        finally:
            connection.close()
    grouped = {}
    for row in rows:
        grouped.setdefault(int(row["chapter_index"]), []).append(row)
    return grouped


def valid_tts_offline_sentence_indexes_from_rows(chapter, rows):
    expected = {int(item["index"]): item for item in chapter["sentences"]}
    valid = set()
    for row in rows:
        sentence = expected.get(int(row["sentence_index"]))
        if (
            row["audio_format"] != "m4a"
            or row["chapter_hash"] != chapter["hash"]
            or not sentence
            or row["sentence_text"] != sentence["text"]
            or row["cache_key"] != sentence["cache_key"]
        ):
            continue
        path = tts_cache_path(row["cache_key"], "m4a")
        try:
            if path.is_file() and path.stat().st_size > 0:
                valid.add(int(row["sentence_index"]))
        except OSError:
            continue
    return valid


def valid_tts_offline_sentence_indexes(book_id, chapter, profile_key):
    rows = load_tts_offline_refs_by_chapter(book_id, profile_key).get(int(chapter["index"]), [])
    return valid_tts_offline_sentence_indexes_from_rows(chapter, rows)


def valid_tts_offline_pack(book_id, chapter, spec, profile_key, valid_sentences=None):
    required = {int(item["index"]) for item in spec["sentences"]}
    if valid_sentences is None:
        valid_sentences = valid_tts_offline_sentence_indexes(book_id, chapter, profile_key)
    if not required or not required.issubset(valid_sentences):
        return None
    manifest = load_tts_pack_manifest(spec["pack_key"])
    if not tts_pack_manifest_matches(manifest, book_id, chapter, spec, profile_key):
        return None
    segment_indexes = {int(item.get("index", -1)) for item in manifest.get("segments", [])}
    return manifest if segment_indexes == required else None


def tts_pack_specs(chapter, settings):
    profile_key = tts_offline_profile_key(settings)
    groups = []
    for current in tts_pack_sentence_groups(chapter):
        estimated = sum(estimate_tts_duration(item["text"]) for item in current)
        payload = {
            "schema": TTS_PACK_SCHEMA_VERSION,
            "kind": "chapter",
            "book_id": chapter["book_id"],
            "chapter_index": int(chapter["index"]),
            "profile_key": profile_key,
            "chapter_hash": chapter["hash"],
            "sentences": [[item["index"], item["cache_key"]] for item in current],
        }
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        groups.append({
            "kind": "chapter",
            "pack_key": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
            "start_sentence_index": current[0]["index"],
            "end_sentence_index": current[-1]["index"],
            "sentence_count": len(current),
            "estimated_duration": round(estimated, 3),
            "sentences": list(current),
        })
    return groups


def tts_pack_cache_paths(pack_key):
    return TTS_PACK_CACHE_DIR / f"{pack_key}.m4a", TTS_PACK_CACHE_DIR / f"{pack_key}.json"


def indexed_tts_pack_key_matches(manifest):
    if manifest.get("audio_source") != "tts_cache":
        return True
    try:
        segment = manifest["segments"][0]
        payload = {
            "schema": TTS_PACK_SCHEMA_VERSION,
            "kind": manifest.get("kind", "chapter"),
            "book_id": manifest["book_id"],
            "chapter_index": int(manifest["chapter_index"]),
            "profile_key": manifest["profile_key"],
            "chapter_hash": manifest["chapter_hash"],
            "sentences": [[
                int(segment["index"]),
                manifest["audio_cache_key"],
            ]],
        }
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest() == manifest["pack_key"]
    except (IndexError, KeyError, TypeError, ValueError, OverflowError):
        return False


def tts_pack_audio_path(manifest):
    if manifest.get("audio_source") == "tts_cache":
        cache_key = str(manifest.get("audio_cache_key") or "")
        if not re.fullmatch(r"[0-9a-f]{64}", cache_key):
            raise ValueError("单句播放包索引无效")
        return tts_cache_path(cache_key, "m4a")
    return tts_pack_cache_paths(manifest["pack_key"])[0]


def touch_tts_pack_cache(pack_key, manifest=None):
    current = manifest or load_tts_pack_manifest(pack_key)
    paths = [tts_pack_cache_paths(pack_key)[1]]
    if current:
        try:
            paths.append(tts_pack_audio_path(current))
        except (KeyError, TypeError, ValueError):
            pass
    else:
        paths.append(tts_pack_cache_paths(pack_key)[0])
    for path in paths:
        try:
            os.utime(path, None)
        except OSError:
            pass


def tts_pack_key_lock(pack_key):
    return TTS_PACK_KEY_LOCKS[int(pack_key[:8], 16) % len(TTS_PACK_KEY_LOCKS)]


def load_tts_pack_manifest(pack_key):
    _, manifest_path = tts_pack_cache_paths(pack_key)
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict):
            return None
        audio_path = tts_pack_audio_path(manifest)
        audio_size = audio_path.stat().st_size
        schema_version = int(manifest.get("schema_version", 0))
        sentence_count = int(manifest.get("sentence_count", 0))
    except (KeyError, OSError, ValueError, TypeError, OverflowError):
        return None
    audio_source = manifest.get("audio_source", "pack_cache")
    size_limit = MAX_TTS_AUDIO_BYTES if audio_source == "tts_cache" else MAX_TTS_PACK_BYTES
    if (
        manifest.get("pack_key") != pack_key
        or schema_version != TTS_PACK_SCHEMA_VERSION
        or not isinstance(manifest.get("segments"), list)
        or not manifest["segments"]
        or audio_source not in {"pack_cache", "tts_cache"}
        or not indexed_tts_pack_key_matches(manifest)
        or audio_size <= 0
        or audio_size > size_limit
        or (
            audio_source == "tts_cache"
            and (
                sentence_count != 1
                or len(manifest["segments"]) != 1
            )
        )
    ):
        return None
    previous_end = 0.0
    first_segment = True
    try:
        for segment in manifest["segments"]:
            start = float(segment["start"])
            end = float(segment["end"])
            int(segment["index"])
            if (not -float("inf") < start < end < float("inf")
                    or (first_segment and abs(start) > 0.05) or start < previous_end - 0.01):
                return None
            first_segment = False
            previous_end = end
        if sentence_count != len(manifest["segments"]):
            return None
        duration = float(manifest.get("duration", 0))
        if not TTS_PACK_MIN_SECONDS - 0.05 <= duration < float("inf") or abs(previous_end - duration) > 0.1:
            return None
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    return manifest


def tts_pack_manifest_matches(manifest, book_id, chapter, spec, profile_key):
    if not manifest:
        return False
    try:
        if (
            manifest.get("kind", "chapter") != spec.get("kind", "chapter")
            or manifest.get("book_id") != book_id
            or int(manifest.get("chapter_index", -1)) != int(chapter["index"])
            or manifest.get("chapter_hash") != chapter["hash"]
            or manifest.get("profile_key") != profile_key
            or int(manifest.get("start_sentence_index", -1)) != int(spec["start_sentence_index"])
            or int(manifest.get("end_sentence_index", -1)) != int(spec["end_sentence_index"])
            or int(manifest.get("sentence_count", 0)) != int(spec["sentence_count"])
        ):
            return False
        expected = [(int(item["index"]), item["text"]) for item in spec["sentences"]]
        actual = [
            (int(item.get("index", -1)), item.get("text", ""))
            for item in manifest.get("segments", [])
        ]
    except (KeyError, TypeError, ValueError):
        return False
    return actual == expected


def reader_tts_pack_manifest(
    book_id,
    chapter,
    spec,
    profile_key,
    duration,
    size_bytes,
    segments,
    **extra,
):
    return {
        "schema_version": TTS_PACK_SCHEMA_VERSION,
        "kind": "chapter",
        "pack_key": spec["pack_key"],
        "book_id": book_id,
        "chapter_index": int(chapter["index"]),
        "chapter_hash": chapter["hash"],
        "profile_key": profile_key,
        "start_sentence_index": spec["start_sentence_index"],
        "end_sentence_index": spec["end_sentence_index"],
        "sentence_count": spec["sentence_count"],
        "duration": round(duration, 3),
        "size_bytes": int(size_bytes),
        "segments": segments,
        "sentence_cache_keys": [sentence["cache_key"] for sentence in spec["sentences"]],
        "created_at": time.time(),
        **({key: chapter[key] for key in ("content_revision", "chunk_chars") if key in chapter}),
        **extra,
    }


def public_tts_pack_manifest(manifest, audio_url, next_specs=None):
    following = list(next_specs or [])
    return {
        "schema_version": TTS_PACK_SCHEMA_VERSION,
        "kind": manifest.get("kind", "chapter"),
        "pack_key": manifest["pack_key"],
        "book_id": manifest["book_id"],
        "chapter_index": int(manifest["chapter_index"]),
        "chapter_hash": manifest["chapter_hash"],
        "profile_key": manifest["profile_key"],
        "start_sentence_index": int(manifest["start_sentence_index"]),
        "end_sentence_index": int(manifest["end_sentence_index"]),
        "sentence_count": int(manifest["sentence_count"]),
        "duration": float(manifest["duration"]),
        "size_bytes": int(manifest["size_bytes"]),
        "format": "m4a",
        "segments": manifest["segments"],
        "url": audio_url,
        "next_start_sentence_indexes": [
            int(spec["start_sentence_index"])
            for spec in following[:TTS_PACK_PREFETCH_HINT_LIMIT]
        ],
        "remaining_pack_count": len(following),
    }
