"""One replaceable report per book, excluded from backups and never trusted for repairs."""

from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from reader_records import safe_name, validate_structure


REPORT = ".health.json"
VERSION = 1
MAX_BYTES = 64 * 1024


def invalidate(directory):
    # Called under READER_IO_LOCK for repairs and in-place restores.
    if directory.is_symlink():
        raise ValueError("书籍目录异常")
    try:
        (directory / REPORT).unlink(missing_ok=True)
    except IsADirectoryError:
        pass  # An invalid report must not block book edits.


def stamp(info):
    # Backup export uses hard links, which change ctime without changing the source.
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


def signature(path):
    try:
        return stamp(path.lstat())
    except FileNotFoundError:
        return None


def epub_key(book):
    # First opening a chapter updates cache flags, counts and progress in book.json.
    # Compare the directory and publication metadata without those volatile fields.
    if book["format"] != "epub":
        return None
    keys = ("id", "title", "author", "format", "stored_name", "cover_name", "library",
            "content_revision", "audio_revision", "metadata_version", "created_at")
    toc = [{k: v for k, v in chapter.items() if k not in {"cached", "char_count"} and (k != "text" or v)}
           for chapter in book["chapters"]]
    return hashlib.sha256(json.dumps([[book.get(k) for k in keys], toc], sort_keys=True).encode()).hexdigest()


@lru_cache(maxsize=128)
def current_epub_key(path, record):
    # Cache only the digest for this file version, never its text or cover.
    with path.open("rb") as stream:
        if tuple(stamp(os.fstat(stream.fileno()))) != record:
            raise ValueError("书籍正在更新")
        book = json.load(stream)
    validate_structure(book, path.parent.name)
    return epub_key(book)


def matches_book(directory, data):
    path = directory / "book.json"
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        return False
    record = stamp(info)
    if data["record"] == record:
        return True
    if not data["epub_key"] or info.st_size > 64 * 1024 * 1024:
        return False
    return data["epub_key"] == current_epub_key(path, tuple(record))


def valid_result(result):
    if (set(result) != {"detail", "checked_at", "token", "checks"}
            or type(result["detail"]) is not bool or type(result["checked_at"]) not in (int, float)
            or not 0 < result["checked_at"] < 253402300800
            or result["token"] is not None and not re.fullmatch("[a-f0-9]{64}", result["token"])):
        return False
    rows = result["checks"]
    return isinstance(rows, list) and bool(rows) and all(
        set(row) == {"label", "message", "problem", "fix", "code"} and type(row["problem"]) is bool
        and all(isinstance(row[key], str) for key in ("label", "message", "fix", "code")) for row in rows)


def read(directory):
    """A missing, damaged or obsolete report is a cache miss, never a book error."""
    try:
        if directory.is_symlink():
            return None
        path = directory / REPORT
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            return None
        data = json.loads(path.read_bytes())
        if (data["version"] != VERSION or data["book_id"] != directory.name
                or not valid_result(data["result"]) or not matches_book(directory, data)):
            return None
        source = data["source"]
        if source is None:
            # A broken book.json has no trustworthy source name. Its own stamp
            # suffices to retain the structural error until the record changes.
            if not data["result"]["checks"][0]["problem"] or data["result"]["token"]:
                return None
        elif not safe_name(source) or data["stamp"] != signature(directory / source):
            return None
        if signature(path) == stamp(info):
            return data["result"]
    except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
        pass
    return None


def for_shelf(b, books):
    reports = {}
    for book in books:
        try:
            directory = b.book_dir(book["id"])
        except ValueError:
            continue
        report = read(directory)
        if report:
            reports[book["id"]] = report
    return reports


class Snapshot:
    """Guard an in-flight scan against deletion, restore, edits and concurrent scans."""

    def __init__(self, directory, chat_file):
        self.directory = directory
        self.guards = {path: signature(path) for path in (directory / "book.json", directory / chat_file)}
        self.previous = signature(directory / REPORT)
        self.source = self.epub_key = None
        self.complete = True

    def track_book(self, book):
        self.source = self.directory / book["stored_name"]
        self.guards[self.source] = signature(self.source)
        self.epub_key = epub_key(book)

    def save(self, b, result):
        # Stage outside the book directory so a late result cannot recreate a deleted book.
        data = dict(version=VERSION, book_id=self.directory.name, source=self.source and self.source.name,
                    record=self.guards[self.directory / "book.json"], epub_key=self.epub_key,
                    stamp=self.guards.get(self.source), result=result)
        path = self.directory / REPORT
        stream = tempfile.NamedTemporaryFile(dir=b.READER_BOOK_DIR, delete=False)
        try:
            with stream:
                stream.write(json.dumps(data, ensure_ascii=False).encode("utf-8"))
            with b.READER_IO_LOCK:
                if self.directory.is_symlink() or any(signature(p) != expected for p, expected in self.guards.items()):
                    raise ValueError("书籍正在更新")
                if signature(path) != self.previous:
                    current = read(self.directory)
                    if not current:
                        raise ValueError("检查结果已变化")
                    if current["detail"] or not result["detail"]:
                        return current
                os.replace(stream.name, path)
                return result
        finally:
            Path(stream.name).unlink(missing_ok=True)
