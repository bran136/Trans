"""Book records, progress, chapter locks and the shelf index. All callers share the same record caches."""

import copy
import json
import os
import re
import sys
import threading
from collections import OrderedDict

import reader_annotations
from app_files import (
    READER_BOOK_DIR, READER_DIR, READER_INDEX_FILE, ensure_private_directory, write_json_atomic,
    write_private_text_atomic,
)
from reader_text import clean_display_text


CHAPTER_CACHE_VERSION = 6
READER_IO_LOCK = threading.RLock()
CHAPTER_PARSE_LOCKS = {}
CHAPTER_PARSE_LOCKS_LOCK = threading.Lock()


def ensure_reader_dirs():
    ensure_private_directory(READER_BOOK_DIR)
    for directory in (READER_DIR, READER_BOOK_DIR):
        try:
            os.chmod(directory, 0o700)
        except OSError:
            pass
    if not READER_INDEX_FILE.exists():
        write_private_text_atomic(READER_INDEX_FILE, "[]\n")


def load_book_index():
    ensure_reader_dirs()
    with READER_IO_LOCK:
        try:
            data = json.loads(READER_INDEX_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return []
        return data if isinstance(data, list) else []


def save_book_index(books):
    ensure_reader_dirs()
    with READER_IO_LOCK:
        write_json_atomic(READER_INDEX_FILE, books, indent=2)


def chapter_parse_lock(book_id, chapter_index):
    key = (str(book_id), int(chapter_index))
    with CHAPTER_PARSE_LOCKS_LOCK:
        lock = CHAPTER_PARSE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            CHAPTER_PARSE_LOCKS[key] = lock
        return lock


def book_dir(book_id):
    if not re.fullmatch(r"[0-9a-f]{32}", str(book_id or "")):
        raise ValueError("书籍 ID 无效")
    return READER_BOOK_DIR / book_id


def book_record_path(book_id):
    return book_dir(book_id) / "book.json"


def book_chapter_cache_dir(book_id):
    return book_dir(book_id) / "chapters"


def book_chapter_cache_path(book_id, chapter_index):
    return book_chapter_cache_dir(book_id) / f"{int(chapter_index):06d}.json"


def book_tts_sentence_index_path(book_id):
    return book_dir(book_id) / "tts_sentence_counts.json"


# Per-process, bounded snapshots. Callers always receive independent mutable data.
BOOK_RECORD_CACHE = OrderedDict()
BOOK_SUMMARY_CACHE = OrderedDict()
BOOK_RECORD_CACHE_BYTES = 32 * 1024 * 1024
BOOK_RECORD_CACHE_COUNT = 8
BOOK_SUMMARY_CACHE_COUNT = 256


def book_file_signature(stat):
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def forget_book_record(book_id):
    BOOK_RECORD_CACHE.pop(book_id, None)
    BOOK_SUMMARY_CACHE.pop(book_id, None)


def book_record_memory_size(book):
    # JSON containers and strings only. Stop counting once the cache budget is exceeded.
    pending, seen, size = [book], set(), 0
    while pending:
        value = pending.pop()
        identity = id(value)
        if identity in seen:
            continue
        seen.add(identity)
        size += sys.getsizeof(value)
        if size > BOOK_RECORD_CACHE_BYTES:
            break
        if isinstance(value, dict):
            pending.extend(value.keys())
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
    return size


def read_book_base(book_id, summary_only=False):
    # Must be called under READER_IO_LOCK. Atomic file replacement and stat checks
    # also invalidate snapshots written by another server process.
    path = book_record_path(book_id)
    try:
        signature = book_file_signature(path.stat())
    except FileNotFoundError:
        forget_book_record(book_id)
        raise FileNotFoundError("书籍不存在") from None
    cache = BOOK_SUMMARY_CACHE if summary_only else BOOK_RECORD_CACHE
    entry = cache.get(book_id)
    if entry and entry[0] == signature:
        cache.move_to_end(book_id)
        return entry[1]
    with path.open(encoding="utf-8") as handle:
        signature = book_file_signature(os.fstat(handle.fileno()))
        book = json.load(handle)
    summary = book_summary(book)
    BOOK_SUMMARY_CACHE[book_id] = (signature, summary)
    BOOK_SUMMARY_CACHE.move_to_end(book_id)
    while len(BOOK_SUMMARY_CACHE) > BOOK_SUMMARY_CACHE_COUNT:
        BOOK_SUMMARY_CACHE.popitem(last=False)
    BOOK_RECORD_CACHE.pop(book_id, None)
    weight = book_record_memory_size(book)
    if weight <= BOOK_RECORD_CACHE_BYTES:
        BOOK_RECORD_CACHE[book_id] = (signature, book, weight)
        while (len(BOOK_RECORD_CACHE) > BOOK_RECORD_CACHE_COUNT
               or sum(item[2] for item in BOOK_RECORD_CACHE.values()) > BOOK_RECORD_CACHE_BYTES):
            BOOK_RECORD_CACHE.popitem(last=False)
    return summary if summary_only else book


def apply_book_progress(book):
    try:
        saved = json.loads((book_dir(book["id"]) / "progress.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, UnicodeError):
        return book
    if not isinstance(saved, dict) or saved.get("content_revision", "") != book.get("content_revision", ""):
        return book
    progress = saved.get("progress")
    if (not isinstance(progress, dict)
            or any(type(progress.get(key)) is not int or progress[key] < 0 for key in ("chapter", "sentence"))):
        return book
    count = book.get("chapter_count", len(book.get("chapters", [])))
    if progress["chapter"] >= max(1, count):
        return book
    book["progress"] = dict(progress)
    book["progress_version"] = saved.get("progress_version", 0)
    book["progress_writer"] = saved.get("progress_writer", "")
    book["progress_sequence"] = saved.get("progress_sequence", 0)
    for key in ("updated_at", "last_opened_at"):
        value = saved.get(key)
        if type(value) in (int, float) and value >= 0:
            book[key] = max(book.get(key) or 0, value)
    return book


def read_book_record(book_id):
    with READER_IO_LOCK:
        return apply_book_progress(copy.deepcopy(read_book_base(book_id)))


def read_book_summary(book_id):
    with READER_IO_LOCK:
        return apply_book_progress(copy.deepcopy(read_book_base(book_id, summary_only=True)))


def write_book_progress(summary):
    # The caller holds the book's write lock; content changes get a new revision.
    write_json_atomic(book_dir(summary["id"]) / "progress.json", {
        "content_revision": summary.get("content_revision", ""),
        "progress": summary.get("progress") or {"chapter": 0, "sentence": 0},
        "progress_version": summary.get("progress_version", 0),
        "progress_writer": summary.get("progress_writer", ""),
        "progress_sequence": summary.get("progress_sequence", 0),
        "updated_at": summary.get("updated_at", 0),
        "last_opened_at": summary.get("last_opened_at", 0),
    })


def write_book_record(book):
    target_dir = book_dir(book["id"])
    with READER_IO_LOCK:
        target_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
        os.chmod(target_dir, 0o700)
        write_json_atomic(book_record_path(book["id"]), book)
        forget_book_record(book["id"])


def book_summary(book):
    chapters = book.get("chapters", [])
    progress = book.get("progress", {})
    return {
        "id": book["id"],
        "title": book.get("title") or "未命名书籍",
        "author": book.get("author") or "",
        "format": book.get("format") or "",
        "content_revision": book.get("content_revision", ""),
        "txt_pending_parse": bool(book.get("txt_pending_parse")),
        "audio_revision": book.get("audio_revision", book.get("content_revision", "")),
        **reader_annotations.summary(book),
        "created_at": book.get("created_at", 0),
        "updated_at": book.get("updated_at", 0),
        "last_opened_at": book.get("last_opened_at") or book.get("updated_at") or book.get("created_at", 0),
        "chapter_count": len(chapters),
        "char_count": sum(int(chapter.get("char_count") or len(chapter.get("text", ""))) for chapter in chapters),
        "progress": progress,
        "progress_version": book.get("progress_version", 0),
    }


def display_chapter_title(chapter, index):
    title = clean_display_text(chapter.get("title") or "", 120)
    if title.lower() == "cover":
        return "封面"
    if title in {"未知", "目录", "Contents"}:
        return f"第 {index + 1} 章"
    return title or f"第 {index + 1} 章"


def book_chapter_summaries(book):
    return [
        {
            "index": chapter.get("index", index),
            "title": display_chapter_title(chapter, index),
            "level": max(1, min(int(chapter.get("level") or 1), 4)),
            "kind": chapter.get("kind", "chapter"),
            "char_count": int(chapter.get("char_count") or len(chapter.get("text", ""))),
            "cached": bool(chapter.get("cached") or chapter.get("text")),
        }
        for index, chapter in enumerate(book.get("chapters", []))
    ]


def rebuild_book_index():
    ensure_reader_dirs()
    with READER_IO_LOCK:
        summaries = []
        for path in READER_BOOK_DIR.glob("*/book.json"):
            try:
                summaries.append(read_book_summary(path.parent.name))
            except (OSError, json.JSONDecodeError, KeyError):
                continue
        summaries.sort(key=lambda item: (item.get("last_opened_at", 0), item.get("created_at", 0)), reverse=True)
        save_book_index(summaries)
        return summaries


def load_book_index_or_rebuild():
    books = load_book_index()
    if not all(isinstance(book, dict) and book.get("id") for book in books):
        return rebuild_book_index()
    record_ids = {path.parent.name for path in READER_BOOK_DIR.glob("*/book.json")}
    index_ids = {str(book["id"]) for book in books}
    if record_ids != index_ids or len(books) != len(index_ids):
        return rebuild_book_index()
    for book in books:
        apply_book_progress(book)
    books.sort(key=lambda item: (item.get("last_opened_at", 0), item.get("created_at", 0)), reverse=True)
    return books
