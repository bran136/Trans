"""Book checks only write their report. Only indexes and chapter caches are repairable."""
from contextlib import closing
import hashlib
import json
import os
import re
import sqlite3
import stat
import threading
import time
import zipfile
import zlib

from flask import jsonify, request

import reader_chat_store as chats
import reader_health_store as reports
import reader_records as records
import reader_search


def read(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > 64 * 1024 * 1024:
        raise OSError("文件无法安全检查")
    return json.loads(path.read_text(encoding="utf-8"))


def read_shelf(b):
    # Normal shelf loading can initialize or rebuild the index. A single-book
    # check must never interpret an unreadable library as an empty one.
    items = read(b.READER_INDEX_FILE)
    if not isinstance(items, list) or any(
            not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]
            or any(type(item.get(key, 0)) not in (int, float) for key in ("last_opened_at", "created_at"))
            for item in items):
        raise ValueError("书架索引异常")
    return items


def source_ok(path, book, detail):
    if path.is_symlink() or not path.is_file() or not path.stat().st_size:
        return False
    if detail and book["format"] == "epub":
        with zipfile.ZipFile(path) as archive:
            return all(not c.get("href") or c["href"] in archive.NameToInfo for c in book["chapters"])
    if detail and book["format"] == "pdf":
        with path.open("rb") as file:
            return b"%PDF-" in file.read(1024)
    return True


def fixed_audio(b, identity, count):
    if not b.TTS_OFFLINE_DB.exists():
        return "无固定记录", False
    # One read-only snapshot. Bound working memory, not coverage, and never open the audio.
    with closing(sqlite3.connect(b.TTS_OFFLINE_DB.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        db.row_factory = sqlite3.Row
        # Only the length matters. SQLite stops counting at NUL, so let Python
        # check those exceptional strings if the byte length is inconclusive.
        limit = records.MAX_AUDIO_SENTENCE_CHARS
        rows = db.execute(
            """SELECT chapter_index, chapter_hash, sentence_index, profile_key,
                      cache_key, audio_format, size_bytes, created_at,
                      CASE WHEN typeof(sentence_text) != 'text' OR length(sentence_text) > ? THEN NULL
                           WHEN length(CAST(sentence_text AS BLOB)) <= ? OR NOT instr(sentence_text, char(0)) THEN ''
                           WHEN length(CAST(sentence_text AS BLOB)) <= ? THEN sentence_text END AS sentence_text
               FROM offline_tts_refs WHERE book_id=? AND size_bytes>0
               ORDER BY chapter_index, sentence_index, profile_key""", (limit, limit, 4 * limit, identity))
        checked = broken = 0
        current_chapter, hashes = None, {}
        while batch := rows.fetchmany(512):
            sizes = {}
            for row in batch:
                checked += 1
                if not records.valid_audio_ref(row, count, b.TTS_AUDIO_FORMATS):
                    broken += 1
                    continue
                # The primary key makes positions unique. As in backup merges, a voice
                # must refer to one version of the chapter, even across batch boundaries.
                if current_chapter != row["chapter_index"]:
                    current_chapter = row["chapter_index"]
                    hashes.clear()
                if hashes.setdefault(row["profile_key"], row["chapter_hash"]) != row["chapter_hash"]:
                    broken += 1
                    continue
                key, fmt = row["cache_key"], row["audio_format"]
                if (key, fmt) not in sizes:
                    try:
                        info = b.tts_cache_path(key, fmt).lstat()
                        sizes[key, fmt] = info.st_size if stat.S_ISREG(info.st_mode) else None
                    except FileNotFoundError:
                        sizes[key, fmt] = None
                if sizes[key, fmt] != row["size_bytes"]:
                    broken += 1
    message = f"已核对 {checked} 条引用"
    if broken:
        message += f"，异常 {broken} 条，请在听书缓存中核对"
    if checked > records.MAX_AUDIO_REFS:
        message += "，已超过单本书的固定音频恢复上限"
    return message, bool(broken) or checked > records.MAX_AUDIO_REFS


def valid_counts(b, book, data, detail):
    key = b.tts_sentence_index_book_key(book)
    if (data.get("version") != b.TTS_SENTENCE_INDEX_VERSION or data.get("book_key") != key
            or type(data.get("chunk_chars")) is not int or data["chunk_chars"] <= 0
            or not isinstance(data.get("chapters"), dict)):
        return False
    if not detail:
        return True
    if len(data["chapters"]) != len(book["chapters"]):
        return False
    for i, chapter in enumerate(book["chapters"]):
        entry = data["chapters"].get(str(chapter.get("index", i)))
        if (not isinstance(entry, dict) or type(entry.get("sentence_count")) is not int
                or entry["sentence_count"] < 0
                or entry.get("source_key") != b.tts_sentence_index_chapter_key(book, chapter, i, key)):
            return False
    return True


def inspect(b, identity, detail, *, repair_only=False, snapshot=None):
    directory = b.book_dir(identity)
    rows, invalid = [], {}

    def report(label, message="正常", problem=False, fix="", code=""):
        rows.append(dict(label=label, message=message, problem=problem, fix=fix,
                         code=code if fix else ""))

    try:
        if directory.is_symlink() or (directory / "book.json").is_symlink():
            raise ValueError
        # Book writers use atomic replacement. A library scan must not evict
        # the active reader's cache or hold its lock while parsing a large TXT.
        path = b.book_record_path(identity)
        originals = {path: b.book_file_signature(path.stat())}
        with path.open(encoding="utf-8") as file:
            book = json.load(file)
        records.validate_structure(book, identity)
        summary = b.book_summary(book)
        chapters = book["chapters"]
    except (ValueError, KeyError, TypeError, AttributeError, OSError, IndexError, OverflowError) as exc:
        if snapshot and (isinstance(exc, OSError) or directory.is_symlink() or (directory / "book.json").is_symlink()):
            snapshot.complete = False
        report("书籍结构", "记录缺失或目录异常，请从备份恢复", True)
        return rows, invalid, None

    revision = book.get("content_revision", "")
    report("书籍结构", f"{len(chapters)} 章" if not book.get("txt_pending_parse") else "原文修改待解析", bool(book.get("txt_pending_parse")))
    source = directory / book["stored_name"]
    if snapshot:
        snapshot.track_book(book)
    try:
        source_stamp = b.book_file_signature(source.lstat())
        valid_source = source_ok(source, book, detail)
        if valid_source:
            originals[source] = source_stamp
    except (OSError, ValueError, zipfile.BadZipFile):
        valid_source = False
    source_label = {"epub": "已核对章节路径", "pdf": "已核对文件头"}.get(book["format"]) if detail else None
    report("原书", (source_label or "文件存在") if valid_source else "缺失或无法读取，请从备份恢复", not valid_source)
    if "library" in book:
        try:
            records.validate_library(book["library"])
            report("分类与封面")
        except ValueError:
            report("分类与封面", "书架设置异常，请核对备份", True)
    try:
        indexed = [item for item in read_shelf(b) if item["id"] == identity]
    except (OSError, ValueError, RecursionError):
        report("书架索引", "无法读取完整索引，请刷新书架后重新检查", True)
    else:
        keys = ["title", "author", "format", "chapter_count", "content_revision", "cover_url"]
        if "library" in book or any("library" in row for row in indexed):
            keys.append("library")
        if len(indexed) != 1 or any(indexed[0].get(k, "") != summary[k] for k in keys):
            report("书架索引", "与书籍记录不一致", True, "同步书架索引", "shelf")
        else:
            report("书架索引")
    check_records(book, directory, report)
    check_indexes(b, book, directory, invalid, report, detail, valid_source)
    # Neither chats nor fixed audio can be repaired. Check them once in the final report.
    if detail and not repair_only:
        chat_path = directory / chats.CHAT_FILE
        if chat_path.exists() or chat_path.is_symlink():
            try:
                count = chats.snapshot_info(chat_path, book)["chat_count"]
                report("AI 对话", f"{count} 个")
            except (OSError, ValueError):
                report("AI 对话", "记录异常，请核对备份", True)
        try:
            message, problem = fixed_audio(b, identity, len(chapters))
            report("固定音频", message, problem)
        except (OSError, sqlite3.Error):
            if snapshot:
                snapshot.complete = False
            report("固定音频", "核对未完成，请稍后重新检查", True)
    if any(b.book_file_signature(file.lstat()) != stamp for file, stamp in originals.items()):
        raise ValueError("书籍正在更新")
    return rows, invalid, originals


def check_records(book, directory, report):
    revision = book.get("content_revision", "")
    chapters = book["chapters"]
    for name, label in (("progress", "阅读进度"), ("bookmarks", "书签"), ("highlights", "划线"), ("note", "随手记")):
        path = directory / (name + ".json")
        if not path.exists():
            report(label, "随书保存" if name == "progress" else "暂无记录")
            continue
        try:
            if name == "highlights":
                data = records.read_highlights(path)
            else:
                data = read(path)
            if name == "note":
                records.validate_book_note(data)
            elif name == "progress":
                if not isinstance(data.get("content_revision", ""), str):
                    raise ValueError
                if data.get("content_revision", "") != revision:
                    report(label, "已忽略旧版进度，使用书内记录")
                    continue
                if not isinstance(data.get("progress"), dict) or not {"chapter", "sentence"} <= data["progress"].keys():
                    raise ValueError
                records.validate_progress(data["progress"], len(chapters))
            elif name == "bookmarks":
                records.validate_bookmarks(data)
            if name in ("bookmarks", "highlights"):
                stale = sum(item.get("content_revision", "") != revision for item in data)
                records.validate_locations(data, book, label)
                report(label, f"{len(data)} 条" + (f"，其中 {stale} 条为旧版摘录" if stale else ""))
            else:
                report(label)
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            report(label, "记录异常，请核对备份", True)


def check_indexes(b, book, directory, invalid, report, detail, valid_source):
    identity = book["id"]
    revision = book.get("content_revision", "")
    chapters = book["chapters"]

    def check_file(path, predicate):
        if path.is_symlink():
            raise OSError("文件无法安全检查")
        stamp = b.book_file_signature(path.stat())
        try:
            valid = predicate()
        except sqlite3.Error as exc:
            # A busy database or a transient disk error is not evidence of damage.
            if (getattr(exc, "sqlite_errorname", "") not in {"SQLITE_NOTADB", "SQLITE_CORRUPT"}
                    and not str(exc).startswith(("no such table:", "no such column:"))):
                raise
            valid = False
        except (ValueError, KeyError, AttributeError, TypeError, IndexError):
            valid = False
        if not valid:
            invalid[path] = stamp
        return valid

    search = directory / "search.sqlite3"
    marker = directory / "search-revision"
    if marker.is_symlink():
        raise OSError("索引版本无法安全检查")
    try:
        current = reader_search.revision(directory) == (revision or "original")
    except UnicodeError:
        current = False
    if search.exists() and not check_file(search, lambda: current and reader_search.check_index(directory, detail)):
        report("正文索引", "索引失效", True, "移除失效索引，下次搜索重建" if valid_source else "", "search")
    elif not current:
        # A missing revision marker would make every rebuild abort.
        report("正文索引", "版本不一致", True, "同步搜索版本，下次搜索重建" if valid_source else "", "search")
    else:
        report("正文索引", "正常" if search.exists() else "搜索时创建")
    counts = b.book_tts_sentence_index_path(identity)
    if not counts.exists():
        report("听书句数索引", "按需建立")
    elif check_file(counts, lambda: valid_counts(b, book, read(counts), detail)):
        report("听书句数索引")
    else:
        report("听书句数索引", "索引失效", True, "移除失效索引，统计时重建" if valid_source else "", "counts")

    if not valid_source:
        # Derived data can be the last readable copy when the original is missing.
        invalid.clear()
        return
    if not detail or book["format"] != "epub":
        return

    cache_dir = b.book_chapter_cache_dir(identity)
    if cache_dir.is_symlink():
        raise OSError("章节缓存无法安全检查")

    def valid_chapter(path):
        index = int(path.stem)
        return index < len(chapters) and records.valid_epub_chapter_cache(read(path), index, revision, b.CHAPTER_CACHE_VERSION)

    checked = broken = protected = 0
    if cache_dir.exists():
        with os.scandir(cache_dir) as entries:
            for entry in entries:
                if not re.fullmatch(r"\d{6}\.json", entry.name):
                    continue
                path = cache_dir / entry.name
                checked += 1
                if not check_file(path, lambda: valid_chapter(path)):
                    broken += 1
                    # A ZIP directory alone does not guarantee readable chapter content.
                    # Only test reconstruction for files we would actually remove.
                    index = int(path.stem)
                    if index >= len(chapters) or not can_rebuild_chapter(b, directory, book, chapters[index]):
                        del invalid[path]
                        protected += 1
    message = f"检查 {checked} 章，异常 {broken} 章"
    if protected:
        message += f"，其中 {protected} 章无法从原书重建，已保留，请核对原书"
    report("章节缓存", message, bool(broken),
           f"移除 {broken - protected} 章异常缓存，阅读时重新解析" if broken > protected else "", "chapters")


def can_rebuild_chapter(b, directory, book, chapter):
    if not chapter.get("href"):
        return bool(chapter.get("text") or chapter.get("images"))
    try:
        b.parse_epub_chapter_content(directory / book["stored_name"], chapter["href"],
                                     chapter.get("fragment", ""), chapter.get("end_fragment", ""))
        return True
    except (OSError, ValueError, KeyError, RuntimeError, EOFError, zipfile.BadZipFile, zlib.error):
        return False


def repair_plan(book_id, rows, invalid, originals):
    # Confirm precisely the affected files, not just display labels.
    codes = [row["code"] for row in rows if row["code"]]
    if not codes:
        return codes, None
    plan = [book_id, codes, sorted((path.name, stamp) for path, stamp in (originals | invalid).items())]
    return codes, hashlib.sha256(json.dumps(plan).encode()).hexdigest()


def install(app, b):
    # A scan can overlap a confirmed repair. Limit disk work across tabs and devices.
    detail_slots = threading.BoundedSemaphore(2)

    @b.serialize_book_write
    def repair_book(book_id, actions):
        payload = b.request_json_object()
        rows, invalid, originals = inspect(b, book_id, True, repair_only=True)
        codes, token = repair_plan(book_id, rows, invalid, originals)
        if not token or payload.get("token") != token:
            return jsonify(error="检查结果已变化，请重新检查"), 409
        with reader_search.acquire_build_lock(b.READER_DIR), b.TTS_OFFLINE_JOB_LOCK, b.READER_IO_LOCK:
            if b.active_tts_offline_job_for_book(book_id):
                return jsonify(error="正在生成听书缓存，请完成后重新检查"), 409
            if any(b.book_file_signature(path.lstat()) != stamp for path, stamp in (originals | invalid).items()):
                return jsonify(error="书籍正在更新，请重新检查"), 409
            book = b.read_book_record(book_id)
            reports.invalidate(b.book_dir(book_id))
            if "shelf" in codes:
                b.upsert_book_index(book, existing=read_shelf(b))
            if "search" in codes:
                b.write_private_text_atomic(b.book_dir(book_id) / "search-revision", book.get("content_revision") or "original")
            for path in invalid:
                path.unlink()
        if b.book_tts_sentence_index_path(book_id) in invalid:
            b.schedule_tts_cache_stats_refresh(book_ids={book_id})
        actions.extend(row["fix"] for row in rows if row["fix"])

    @app.route("/api/books/<book_id>/health", methods=["GET", "POST"])
    def api_book_health(book_id):
        if not b.require_auth():
            return jsonify(error="unauthorized"), 401
        repair = request.method == "POST"
        detail = repair or request.args.get("detail") == "1"
        if detail and not detail_slots.acquire(blocking=False):
            return jsonify(error="正在进行其他详细检查，请稍后重试"), 429
        try:
            actions = []
            directory = b.book_dir(book_id)
            if repair:
                error = repair_book(book_id, actions)
                if error is not None:
                    return error
            # Do not hold the book's write lock while scanning chapters and audio.
            with b.READER_IO_LOCK:
                snapshot = reports.Snapshot(directory, chats.CHAT_FILE)
            if not detail:
                cached = reports.read(directory)
                if cached:
                    return jsonify(**cached, cached=True, repaired=[])
            rows, invalid, originals = inspect(b, book_id, detail, snapshot=snapshot)
            _, token = repair_plan(book_id, rows, invalid, originals)
            result = dict(checks=rows, token=token, detail=detail, checked_at=time.time())
            if snapshot.complete:
                try:
                    saved = snapshot.save(b, result)
                    return jsonify(**saved, cached=saved is not result, repaired=actions)
                except OSError:
                    app.logger.warning("无法保存书籍检查结果", exc_info=True)
            return jsonify(**result, persisted=False, repaired=actions)
        except (OSError, ValueError, RecursionError, sqlite3.Error):
            return jsonify(error="数据暂时无法核对，请稍后重新检查"), 409
        finally:
            if detail:
                detail_slots.release()
