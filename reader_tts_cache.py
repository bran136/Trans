"""Shared audio ownership, retention policies and cache cleanup."""

import json
import os
import re
import sqlite3
import threading
import time

from app_files import TTS_CACHE_DIR, TTS_PACK_CACHE_DIR, TTS_PACK_INDEX_DB, ensure_private_directory
from reader_tts_store import (
    TTS_CACHE_LOCK, TTS_OFFLINE_JOB_RETENTION_SECONDS, TTS_OFFLINE_LOCK, TTS_PACK_CACHE_LOCK,
    is_tts_cache_pinned, load_tts_pack_manifest, open_tts_offline_db, pinned_tts_cache_keys,
    tts_cache_key_lock, tts_cache_limit_bytes, tts_cache_path, tts_cache_ttl_seconds,
    tts_pack_cache_paths, tts_pack_key_lock,
)


TTS_PACK_PRUNE_INTERVAL_SECONDS = 60
TTS_CACHE_PRUNE_LOCK = threading.Lock()
TTS_PACK_PRUNE_STATE = {"time": 0.0, "running": False}


def tts_cache_file_stamp(path):
    try:
        stat = path.stat()
        return (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
    except FileNotFoundError:
        return None


def recently_used_tts_file(mtime_ns):
    # Allow time between publishing a playback URL and fetching its audio.
    return time.time() - mtime_ns / 1e9 < TTS_PACK_PRUNE_INTERVAL_SECONDS


def tts_pack_reference_identities():
    # A pending offline download must be protected before its audio is written.
    with TTS_OFFLINE_LOCK:
        connection = open_tts_offline_db()
        try:
            return {
                (row["book_id"], int(row["chapter_index"]), row["chapter_hash"],
                 row["profile_key"], int(row["sentence_index"]))
                for row in connection.execute(
                    "SELECT book_id, chapter_index, chapter_hash, profile_key, sentence_index "
                    "FROM offline_tts_refs WHERE size_bytes > 0 OR created_at >= ?",
                    (time.time() - TTS_OFFLINE_JOB_RETENTION_SECONDS,),
                )
            }
        finally:
            connection.close()


def tts_pack_has_reference(manifest, references):
    try:
        identity = (manifest["book_id"], int(manifest["chapter_index"]),
                    manifest["chapter_hash"], manifest["profile_key"])
        return any(identity + (int(segment["index"]),) in references
                   for segment in manifest["segments"])
    except (KeyError, TypeError, ValueError):
        return False


class AudioCache:
    def __init__(self, backend):
        self.backend = backend

    def tts_pack_manifests_for_book(self, book_id, rebuild=False):
        # Pack keys include book identity and are immutable. Reconcile filenames
        # so older caches, new packs and external removals need no write-path hooks.
        # Only previously unseen manifests need to be read in full.
        with TTS_PACK_CACHE_LOCK:
            paths = {
                path.stem: path for path in TTS_PACK_CACHE_DIR.glob("*.json")
                if re.fullmatch(r"[0-9a-f]{64}", path.stem)
            }
            connection = None
            try:
                ensure_private_directory(TTS_PACK_INDEX_DB.parent)
                connection = sqlite3.connect(TTS_PACK_INDEX_DB, timeout=5)
                os.chmod(TTS_PACK_INDEX_DB, 0o600)
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS pack_owners ("
                    "pack_key TEXT PRIMARY KEY, book_id TEXT NOT NULL) WITHOUT ROWID"
                )
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS pack_owners_book ON pack_owners(book_id)"
                )
                known = {row[0] for row in connection.execute("SELECT pack_key FROM pack_owners")}
                missing = known - paths.keys()
                additions = []
                for pack_key in paths.keys() if rebuild else paths.keys() - known:
                    try:
                        manifest = json.loads(paths[pack_key].read_text(encoding="utf-8"))
                    except (OSError, ValueError, TypeError):
                        continue
                    if not isinstance(manifest, dict) or manifest.get("pack_key") != pack_key:
                        continue
                    owner = manifest.get("book_id")
                    if not isinstance(owner, str) or not re.fullmatch(r"[0-9a-f]{32}", owner):
                        continue
                    additions.append((pack_key, owner))
                if rebuild or missing or additions:
                    with connection:
                        if rebuild:
                            connection.execute("DELETE FROM pack_owners")
                        connection.executemany(
                            "DELETE FROM pack_owners WHERE pack_key = ?",
                            ((key,) for key in missing),
                        )
                        connection.executemany(
                            "INSERT OR REPLACE INTO pack_owners(pack_key, book_id) VALUES (?, ?)",
                            additions,
                        )
                if book_id is None:
                    return list(paths.values())
                return [
                    paths[row[0]] for row in connection.execute(
                        "SELECT pack_key FROM pack_owners WHERE book_id = ?", (book_id,),
                    ) if row[0] in paths
                ]
            except (OSError, sqlite3.Error) as exc:
                self.backend.app.logger.warning("tts pack ownership index unavailable; scanning manifests error=%s", exc)
                return list(paths.values())
            finally:
                if connection is not None:
                    connection.close()

    def pinned_tts_pack_keys(self, book_id=None, manifest_paths=None):
        if not TTS_PACK_CACHE_DIR.is_dir():
            return set()
        with TTS_OFFLINE_LOCK:
            connection = open_tts_offline_db()
            try:
                rows = connection.execute(
                    """
                    SELECT book_id, chapter_index, chapter_hash, profile_key, sentence_index,
                           cache_key, audio_format
                    FROM offline_tts_refs WHERE size_bytes > 0
                    """ + (" AND book_id = ?" if book_id is not None else ""),
                    (book_id,) if book_id is not None else (),
                ).fetchall()
            finally:
                connection.close()
        references = set()
        for row in rows:
            path = tts_cache_path(row["cache_key"], row["audio_format"])
            try:
                if not path.is_file() or path.stat().st_size <= 0:
                    continue
            except OSError:
                continue
            references.add((
                row["book_id"], int(row["chapter_index"]), row["chapter_hash"],
                row["profile_key"], int(row["sentence_index"]),
            ))
        pinned = set()
        if manifest_paths is None:
            manifest_paths = (
                self.tts_pack_manifests_for_book(book_id) if book_id is not None
                else TTS_PACK_CACHE_DIR.glob("*.json")
            )
        for manifest_path in manifest_paths:
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                if not isinstance(manifest, dict) or manifest.get("kind", "chapter") != "chapter":
                    continue
                identity = (
                    manifest["book_id"], int(manifest["chapter_index"]),
                    manifest["chapter_hash"], manifest["profile_key"],
                )
                required = {identity + (int(segment["index"]),) for segment in manifest["segments"]}
                pack_key = manifest["pack_key"]
            except (OSError, KeyError, TypeError, ValueError, OverflowError):
                continue
            if required and required.issubset(references):
                pinned.add(pack_key)
        return pinned

    def delete_unpinned_tts_pack_files(
        self,
        book_id,
        chapter_indexes=None,
        profile_key=None,
        preserve_pinned=True,
    ):
        selected = None if chapter_indexes is None else {int(index) for index in chapter_indexes}
        entries = 0
        size_bytes = 0
        if not TTS_PACK_CACHE_DIR.is_dir():
            return {"entries": 0, "size_bytes": 0}
        manifest_paths = self.tts_pack_manifests_for_book(book_id)
        pinned_keys = self.pinned_tts_pack_keys(book_id, manifest_paths) if preserve_pinned else set()
        for manifest_path in manifest_paths:
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                continue
            if not isinstance(manifest, dict):
                continue
            pack_key = manifest_path.stem
            if not re.fullmatch(r"[0-9a-f]{64}", pack_key) or manifest.get("pack_key") != pack_key:
                continue
            if manifest.get("book_id") != book_id:
                continue
            if selected is not None:
                try:
                    if int(manifest.get("chapter_index", -1)) not in selected:
                        continue
                except (TypeError, ValueError):
                    continue
            if profile_key and manifest.get("profile_key") != profile_key:
                continue
            if pack_key in pinned_keys:
                continue
            audio_path, stored_manifest_path = tts_pack_cache_paths(pack_key)
            try:
                size_bytes += audio_path.stat().st_size
            except OSError:
                pass
            for candidate in (audio_path, stored_manifest_path):
                try:
                    candidate.unlink()
                except OSError:
                    pass
            entries += 1
        return {"entries": entries, "size_bytes": size_bytes}

    def delete_unreferenced_tts_files(self, rows):
        """Remove a deleted book's sentences only if no other download needs them."""
        if not rows:
            return 0
        removed_size = 0
        with TTS_OFFLINE_LOCK:
            connection = open_tts_offline_db()
        try:
            for row in rows:
                key = row["cache_key"]
                if not re.fullmatch(r"[0-9a-f]{64}", key):
                    continue
                key_lock = tts_cache_key_lock(key)
                if not key_lock.acquire(blocking=False):
                    continue  # Leave busy files for normal cache pruning.
                try:
                    # A download can pin this key while we clean up the book's packs.
                    # Keep the indexed lookup and unlink atomic, even for pending refs.
                    with TTS_CACHE_LOCK, TTS_OFFLINE_LOCK:
                        if connection.execute(
                            "SELECT 1 FROM offline_tts_refs WHERE cache_key = ? LIMIT 1", (key,),
                        ).fetchone():
                            continue
                        path = tts_cache_path(key, row["audio_format"])
                        stat = path.stat()
                        # Another book's online single-sentence pack can use this
                        # file without a fixed reference. Let normal pruning handle it.
                        if recently_used_tts_file(stat.st_mtime_ns):
                            continue
                        path.unlink()
                        removed_size += stat.st_size
                except OSError:
                    pass
                finally:
                    key_lock.release()
        finally:
            connection.close()
        return removed_size

    def find_cached_tts(self, cache_path):
        if not cache_path.exists():
            return None
        try:
            stat = cache_path.stat()
            if not cache_path.is_file() or stat.st_size <= 0:
                cache_path.unlink(missing_ok=True)
                self.backend.invalidate_tts_cache_stats()
                return None
            if time.time() - stat.st_mtime > tts_cache_ttl_seconds() and not is_tts_cache_pinned(cache_path.stem):
                cache_path.unlink()
                self.backend.invalidate_tts_cache_stats()
                return None
            os.chmod(cache_path, 0o600)
            os.utime(cache_path, None)
            return cache_path
        except OSError:
            return None

    def remove_tts_cache_candidate(self, paths, stamps, cache_key, pack=False, manifest=None):
        key_lock = tts_pack_key_lock(cache_key) if pack else tts_cache_key_lock(cache_key)
        # Never wait behind generation or remove a pack currently being built.
        if not key_lock.acquire(blocking=False):
            return False
        try:
            cache_lock = TTS_PACK_CACHE_LOCK if pack else TTS_CACHE_LOCK
            with cache_lock, TTS_OFFLINE_LOCK:
                if any(tts_cache_file_stamp(path) != stamp for path, stamp in zip(paths, stamps)):
                    return False
                if any(stamp and recently_used_tts_file(stamp[0]) for stamp in stamps):
                    return False
                if pack:
                    if manifest:
                        connection = open_tts_offline_db()
                        try:
                            row = connection.execute(
                                "SELECT 1 FROM offline_tts_refs WHERE book_id = ? AND chapter_index = ? "
                                "AND chapter_hash = ? AND profile_key = ? "
                                "AND (size_bytes > 0 OR created_at >= ?) LIMIT 1",
                                (manifest.get("book_id"), manifest.get("chapter_index"),
                                 manifest.get("chapter_hash"), manifest.get("profile_key"),
                                 time.time() - TTS_OFFLINE_JOB_RETENTION_SECONDS),
                            ).fetchone()
                            if row is not None:
                                return False
                        finally:
                            connection.close()
                elif is_tts_cache_pinned(cache_key):
                    return False
                for path in paths:
                    path.unlink(missing_ok=True)
            self.backend.invalidate_tts_cache_stats()
            self.backend.audio_stats.mark_cache_pruned()
            return True
        except OSError:
            return False
        finally:
            key_lock.release()

    def prune_tts_cache(self):
        ensure_private_directory(TTS_CACHE_DIR)
        files = []
        total = 0
        now = time.time()
        ttl = tts_cache_ttl_seconds()
        pinned_keys = pinned_tts_cache_keys()
        for path in TTS_CACHE_DIR.glob("*.m4a"):
            if not re.fullmatch(r"[0-9a-f]{64}", path.stem) or path.stem in pinned_keys:
                continue
            try:
                stamp = tts_cache_file_stamp(path)
            except OSError:
                continue
            if stamp is None:
                continue
            if now - stamp[0] / 1e9 > ttl:
                if self.remove_tts_cache_candidate([path], [stamp], path.stem):
                    continue
            files.append((stamp[0], stamp[2], path, stamp))
            total += stamp[2]
        limit = max(5 * 1024 * 1024, tts_cache_limit_bytes() // 2)
        if total <= limit:
            return
        for _, size, path, stamp in sorted(files):
            if self.remove_tts_cache_candidate([path], [stamp], path.stem):
                total -= size
            if total <= limit:
                break

    def prune_tts_pack_cache(self):
        ensure_private_directory(TTS_PACK_CACHE_DIR)
        now = time.time()
        ttl = tts_cache_ttl_seconds()
        references = tts_pack_reference_identities()
        candidates = []
        total = 0
        for manifest_path in TTS_PACK_CACHE_DIR.glob("*.json"):
            pack_key = manifest_path.stem
            if not re.fullmatch(r"[0-9a-f]{64}", pack_key):
                continue
            audio_path, _ = tts_pack_cache_paths(pack_key)
            paths = [audio_path, manifest_path]
            try:
                stamps = [tts_cache_file_stamp(path) for path in paths]
                manifest = load_tts_pack_manifest(pack_key)
            except (OSError, ValueError, TypeError, KeyError):
                continue
            if manifest and tts_pack_has_reference(manifest, references):
                continue
            if not manifest:
                try:
                    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    raw = None
                self.remove_tts_cache_candidate(
                    paths, stamps, pack_key, pack=True,
                    manifest=raw if isinstance(raw, dict) else None,
                )
                continue
            indexed = manifest.get("audio_source") == "tts_cache"
            stamp = stamps[1] if indexed else stamps[0]
            if stamp is None:
                continue
            if now - stamp[0] / 1e9 > ttl:
                if self.remove_tts_cache_candidate(paths, stamps, pack_key, pack=True, manifest=manifest):
                    continue
            if not indexed:
                candidates.append((stamp[0], stamp[2], paths, stamps, pack_key, manifest))
                total += stamp[2]
        limit = max(5 * 1024 * 1024, tts_cache_limit_bytes() // 2)
        for _, size, paths, stamps, pack_key, manifest in sorted(candidates):
            if total <= limit:
                break
            if self.remove_tts_cache_candidate(paths, stamps, pack_key, pack=True, manifest=manifest):
                total -= size
        for audio_path in TTS_PACK_CACHE_DIR.glob("*.m4a"):
            if not re.fullmatch(r"[0-9a-f]{64}", audio_path.stem):
                continue
            _, manifest_path = tts_pack_cache_paths(audio_path.stem)
            try:
                stamps = [tts_cache_file_stamp(audio_path), tts_cache_file_stamp(manifest_path)]
            except OSError:
                continue
            if stamps[1] is None:
                self.remove_tts_cache_candidate([audio_path, manifest_path], stamps, audio_path.stem, pack=True)

    def maybe_prune_tts_pack_cache(self, force=False):
        # Both caches share one throttled worker. No full-directory scan runs in
        # the playback request, and scanning does not hold either cache lock.
        now = time.monotonic()
        with TTS_CACHE_PRUNE_LOCK:
            if TTS_PACK_PRUNE_STATE["running"]:
                return False
            if not force and now - TTS_PACK_PRUNE_STATE["time"] < TTS_PACK_PRUNE_INTERVAL_SECONDS:
                return False
            TTS_PACK_PRUNE_STATE["running"] = True

        def clean():
            started = time.perf_counter()
            try:
                for prune in (self.prune_tts_cache, self.prune_tts_pack_cache):
                    try:
                        prune()
                    except Exception:
                        self.backend.app.logger.exception("tts cache background cleanup failed phase=%s", prune.__name__)
            finally:
                with TTS_CACHE_PRUNE_LOCK:
                    TTS_PACK_PRUNE_STATE["time"] = time.monotonic()
                    TTS_PACK_PRUNE_STATE["running"] = False
                if self.backend.audio_stats.take_prune_notification():
                    self.backend.schedule_tts_cache_stats_refresh(force=True)
                self.backend.app.logger.info("tts cache background cleanup elapsed=%.3fs", time.perf_counter() - started)

        try:
            threading.Thread(target=clean, name="tts-cache-prune", daemon=True).start()
        except Exception:
            with TTS_CACHE_PRUNE_LOCK:
                TTS_PACK_PRUNE_STATE["running"] = False
            self.backend.app.logger.exception("tts cache cleanup worker could not start")
            return False
        return True
