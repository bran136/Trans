"""Shared reader record rules for the shelf, archives and integrity checks.

No application, server or playback dependencies. Callers own locking and writes.
"""
import base64
import json
import math
from pathlib import Path
import re

MAX_HIGHLIGHT_BYTES = 8 * 1024 * 1024
MAX_AUDIO_REFS = 500000
MAX_AUDIO_SENTENCE_CHARS = 10000
POSITION = ("chapter", "sentence", "start", "last", "end")


def valid_audio_ref(row, chapter_count, formats):
    """Shared by archive restore and read-only checks of completed audio references."""
    return (all(re.fullmatch(r"[a-f0-9]{64}", str(row[key])) for key in ("cache_key", "chapter_hash", "profile_key"))
            and type(row["chapter_index"]) is int and 0 <= row["chapter_index"] < chapter_count
            and type(row["sentence_index"]) is int and row["sentence_index"] >= 0
            and isinstance(row["sentence_text"], str) and len(row["sentence_text"]) <= MAX_AUDIO_SENTENCE_CHARS
            and row["audio_format"] in formats
            and type(row["created_at"]) in (int, float) and math.isfinite(row["created_at"]))


def validate_library(data, *, verify_image=True):
    if (not isinstance(data, dict) or set(data) != {"tags", "status", "favorite", "pinned", "cover", "version"}
            or data["status"] not in ("auto", "unread", "reading", "finished")
            or not all(type(data[key]) is bool for key in ("favorite", "pinned"))
            or not isinstance(data["version"], str) or not re.fullmatch("[0-9a-f]{32}", data["version"])
            or not isinstance(data["tags"], list) or len(data["tags"]) > 12
            or any(not isinstance(t, str) or not 1 <= len(t.strip()) <= 24 or re.search(r"[,，\x00-\x1f]", t)
                   for t in data["tags"])):
        raise ValueError("分类或状态无效，最多 12 个标签，每个不超过 24 字")
    cover = data["cover"]
    if not isinstance(cover, str) or len(cover) > 160000:
        raise ValueError("封面过大或格式错误")
    if verify_image and cover:
        decode_cover(cover)


def decode_cover(cover):
    raw = base64.b64decode(cover, validate=True)
    if not raw.startswith(b"\xff\xd8\xff") or not raw.endswith(b"\xff\xd9"):
        raise ValueError("封面格式错误")
    return raw


def safe_name(name):
    return isinstance(name, str) and name not in {"", ".", ".."} and Path(name).name == name and "\\" not in name


def valid_cover_name(name):
    return isinstance(name, str) and re.fullmatch(r"cover\.(jpg|jpeg|png|webp|gif)", name) is not None


def validate_book(book, identity):
    validate_structure(book, identity)
    if "library" in book:
        validate_library(book["library"])


def validate_structure(book, identity):
    if (not isinstance(book, dict) or book.get("id") != identity or book.get("format") not in ("txt", "epub", "pdf")
            or not safe_name(book.get("stored_name")) or not str(book["stored_name"]).endswith("." + book["format"])
            or book.get("cover_name") and not valid_cover_name(book["cover_name"])):
        raise ValueError("书籍记录无效")
    if int(book.get("metadata_version") or 0) < 0:
        raise ValueError("章节版本无效")
    for key in ("title", "author", "original_name", "content_revision", "audio_revision"):
        if key in book and (not isinstance(book[key], str) or len(book[key]) > 2000):
            raise ValueError("书籍信息无效")
    for key in ("created_at", "updated_at", "last_opened_at"):
        if key in book and (type(book[key]) not in (int, float) or not math.isfinite(book[key]) or book[key] < 0):
            raise ValueError("书籍时间无效")
    if "lazy" in book and type(book["lazy"]) is not bool:
        raise ValueError("书籍类型无效")
    chapters = book.get("chapters")
    if not isinstance(chapters, list) or not chapters or len(chapters) > 100000:
        raise ValueError("章节目录无效")
    for i, chapter in enumerate(chapters):
        if not isinstance(chapter, dict) or not isinstance(chapter.get("text", ""), str) or not isinstance(chapter.get("title", ""), str):
            raise ValueError("章节记录无效")
        if chapter.get("index", i) != i:
            raise ValueError("章节顺序无效")
        for key in ("index", "level", "char_count", "image_count"):
            if key in chapter and (type(chapter[key]) is not int or chapter[key] < 0):
                raise ValueError("章节信息无效")
        for key in ("href", "fragment", "end_fragment", "media_type"):
            if key in chapter and not isinstance(chapter[key], str):
                raise ValueError("章节资源无效")
    validate_progress(book.get("progress", {}), len(chapters))


def validate_progress(progress, count):
    if not isinstance(progress, dict) or any(type(progress.get(key, 0)) is not int or progress.get(key, 0) < 0 for key in ("chapter", "sentence")):
        raise ValueError("阅读进度无效")
    if progress.get("chapter", 0) >= count:
        raise ValueError("阅读进度超出目录")
    if "percent" in progress and (type(progress["percent"]) not in (int, float)
            or not math.isfinite(progress["percent"]) or not 0 <= progress["percent"] <= 100):
        raise ValueError("阅读百分比无效")


def validate_book_note(note):
    if (not isinstance(note, dict) or set(note) != {"text", "revision"}
            or not isinstance(note["text"], str) or len(note["text"].encode("utf-16-le")) > 40000
            or not isinstance(note["revision"], str) or not re.fullmatch(r"[a-f0-9]{32}", note["revision"])):
        raise ValueError("随手记格式无效或超过 20000 字")


def validate_bookmarks(items):
    if not isinstance(items, list) or len(items) > 200:
        raise ValueError("书签记录无效")
    for item in items:
        if (not isinstance(item, dict) or not isinstance(item.get("id"), str)
                or not all(isinstance(item.get(k, ""), str) for k in ("title", "quote", "content_revision"))
                or any(type(item.get(k)) is not int or item[k] < 0 for k in ("chapter", "sentence"))):
            raise ValueError("书签内容无效")


def validate_locations(items, book, label):
    # Old excerpts remain readable after a reparse, even if that chapter is gone.
    revision = book.get("content_revision", "")
    count = len(book["chapters"])
    if any(item.get("content_revision", "") == revision and item["chapter"] >= count for item in items):
        raise ValueError(f"{label}位置超出目录")


def validate_highlights(items):
    if not isinstance(items, list) or len(items) > 1000:
        raise ValueError("每本书最多保存 1000 条划线")
    ids = set()
    for item in items:
        if (not isinstance(item, dict) or set(item) != {*POSITION, "id", "quote", "title", "content_revision"}
                or any(type(item[key]) is not int or item[key] < 0 for key in POSITION)
                or item["last"] < item["sentence"] or item["last"] - item["sentence"] > 2000
                or not item["end"] or (item["sentence"] == item["last"] and item["start"] >= item["end"])
                or not all(isinstance(item[k], str) and len(item[k]) <= 2000
                           for k in ("id", "title", "quote", "content_revision"))
                or not re.fullmatch("[0-9a-f]{32}", item["id"]) or item["id"] in ids
                or not item["quote"].strip()):
            raise ValueError("划线记录无效")
        ids.add(item["id"])


def read_highlights(path):
    try:
        if path.stat().st_size > MAX_HIGHLIGHT_BYTES:
            raise ValueError("划线文件过大")
        items = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    validate_highlights(items)
    return items


def valid_epub_chapter_cache(data, index, revision, parser_version):
    if (not isinstance(data, dict) or data.get("parser_version") != parser_version
            or type(data.get("index")) is not int or data["index"] != index
            or data.get("content_revision", "") != revision
            or not isinstance(data.get("title", ""), str) or not isinstance(data.get("text"), str)
            or type(data.get("char_count")) is not int or data["char_count"] != len(data["text"])
            or not isinstance(data.get("images", []), list) or not isinstance(data.get("blocks", []), list)):
        return False
    return (all(isinstance(image, str) for image in data.get("images", []))
            and all(isinstance(block, dict) and block.get("type") in ("text", "image")
                    and isinstance(block.get("text" if block["type"] == "text" else "href"), str)
                    for block in data.get("blocks", [])))
