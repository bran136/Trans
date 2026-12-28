"""Content versions, browser caching and HTTP compression for Trans."""

import gzip
import hashlib
from functools import lru_cache
from io import BytesIO

from flask import Flask, has_request_context, request, send_file
from flask.sessions import SecureCookieSessionInterface
from werkzeug.exceptions import NotAcceptable

from app_files import BASE_DIR


@lru_cache(maxsize=128)
def _source_bytes(path, signature):
    # The signature invalidates the cache for in-place writes and atomic replacements.
    return path.read_bytes()


def _read_source(path):
    stat = path.stat()
    signature = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    return _source_bytes(path, signature)


def content_fingerprint(paths, length=12, seed=""):
    sources = []
    for path in paths:
        try:
            data = _read_source(path)
        except OSError:
            data = b"missing"
        sources.append((path, data))
    return _source_fingerprint(tuple(sources), length, seed)


@lru_cache(maxsize=128)
def _source_fingerprint(sources, length, seed):
    digest = hashlib.sha256(seed.encode("utf-8"))
    for path, data in sources:
        try:
            relative_name = path.relative_to(BASE_DIR).as_posix()
        except ValueError:
            relative_name = path.name
        digest.update(relative_name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(data)
        digest.update(b"\0")
    return digest.hexdigest()[:length]


@lru_cache(maxsize=64)
def _gzip_asset(data):
    return gzip.compress(data, compresslevel=6, mtime=0)


def _encoding():
    accepted = request.accept_encodings
    identity_allowed = "identity" not in accepted or accepted["identity"] > 0
    encoding = accepted.best_match(("gzip", "identity"))
    if identity_allowed and ("Range" in request.headers or not encoding):
        encoding = "identity"
    return encoding, identity_allowed


class _PageSessions(SecureCookieSessionInterface):
    def should_set_cookie(self, app, session):
        # Refresh on pages and APIs, not on every public asset. A new cookie
        # would also make identical scripts vary across page navigations.
        if has_request_context() and request.endpoint == "static" and not session.accessed and not session.modified:
            return False
        return super().should_set_cookie(app, session)


class TransApp(Flask):
    session_interface = _PageSessions()

    def __init__(self, import_name, build_files):
        super().__init__(import_name)
        self._assets = {
            path.relative_to(BASE_DIR / "static").as_posix(): path
            for path in build_files if path.suffix in {".js", ".mjs", ".css", ".svg", ".webmanifest"}
        }

    def send_static_file(self, filename):
        path = self._assets.get(filename)
        if path is None or self.static_folder != str(BASE_DIR / "static"):
            return super().send_static_file(filename)
        try:
            data = _read_source(path)
        except OSError:
            return super().send_static_file(filename)
        version = request.args.get("v")
        immutable = version and version == _source_fingerprint(((path, data),), 12, "")

        # Choose the representation before Werkzeug evaluates validators and byte ranges.
        encoding, _ = _encoding()
        if not encoding:
            raise NotAcceptable()
        if encoding == "gzip":
            data = _gzip_asset(data)
        # Deployment can preserve mtimes across different builds. Only a
        # matching content validator should allow reuse of an old response.
        response = send_file(BytesIO(data), download_name=path.name, etag=hashlib.sha256(data).hexdigest())
        if encoding == "gzip":
            response.headers["Content-Encoding"] = "gzip"
        response.vary.add("Accept-Encoding")
        if immutable and response.status_code in {200, 206, 304}:
            response.headers["Cache-Control"] = "private, max-age=31536000, immutable"
        return response


# Only buffered content endpoints. Keep authentication, configuration, backups,
# server-rendered pages with CSRF tokens and streamed AI answers out of this path.
_COMPRESSIBLE_JSON = {
    "api_books", "api_book_imports", "api_book_detail", "api_book_chapter", "api_book_search",
    "api_book_text", "api_book_text_backup", "api_txt_chapter_lines", "api_book_update",
    "api_book_reparse", "api_book_clear_toc", "api_txt_chapter_title_update",
    "api_txt_chapter_title_delete", "api_txt_chapter_split", "api_book_health",
    "api_book_note", "api_book_bookmarks", "api_highlights", "api_book_chats", "api_book_chat",
    "api_reader_audio_statistics", "api_reader_tts_pack", "api_book_tts_offline_status",
    "api_book_tts_offline_manifest", "api_book_tts_offline_timing", "api_reader_tts_offline_job",
    "api_translate", "pdf_translation.jobs",
}


def compress_json(response):
    if (request.endpoint not in _COMPRESSIBLE_JSON or response.status_code != 200
            or response.mimetype != "application/json" or response.direct_passthrough or response.is_streamed
            or response.cache_control.no_transform
            or any(name in response.headers for name in ("Content-Encoding", "Content-Range", "ETag"))):
        return response
    response.vary.add("Accept-Encoding")
    encoding, identity_allowed = _encoding()
    if not encoding and request.method in {"GET", "HEAD"}:
        response.status_code = 406
        response.set_data(b"")
        return response
    if encoding != "gzip" or (identity_allowed and (response.content_length or 0) < 1024):
        return response
    raw = response.get_data()
    packed = gzip.compress(raw, compresslevel=1, mtime=0)
    if not identity_allowed or len(packed) < len(raw):
        response.set_data(packed)
        response.headers["Content-Encoding"] = "gzip"
    return response
