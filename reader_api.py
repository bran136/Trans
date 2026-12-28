"""Shelf, imports, search, chapter editing and reading progress. Writes use the shared book lock."""

import base64
import binascii
import gzip
import hashlib
import json
import os
import posixpath
import re
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time
import uuid
import zipfile
import zlib
from io import BytesIO
from pathlib import Path
from urllib.parse import unquote

from flask import jsonify, redirect, render_template, request, send_file, url_for
from werkzeug.utils import secure_filename

import reader_annotations
import reader_health_store
import reader_records
import reader_search
from app_files import READER_DIR, write_json_atomic, write_private_bytes_atomic, write_private_text_atomic
from reader_epub_parser import unwrap_nested_epub_zip
from reader_offline import TTS_OFFLINE_JOB_LOCK
from reader_store import (
    CHAPTER_CACHE_VERSION, READER_IO_LOCK, book_chapter_cache_dir, book_chapter_summaries, book_dir,
    book_record_path, book_summary, book_tts_sentence_index_path, forget_book_record,
    load_book_index_or_rebuild, read_book_base, read_book_record, read_book_summary,
    write_book_progress, write_book_record,
)
from reader_text import MAX_BOOK_UPLOAD_BYTES, clean_display_text, decode_text_bytes, split_plain_chapters


def install(app, b):
    @app.route("/api/books")
    def api_books():
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        books = load_book_index_or_rebuild()
        data = {"books": books, "supported": sorted(b.SUPPORTED_BOOK_EXTENSIONS)}
        if request.args.get("health") == "1":
            data["health"] = reader_health_store.for_shelf(b, books)
        return jsonify(data)

    @app.route("/api/book-imports")
    def api_book_imports():
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        with b.BOOK_IMPORT_LOCK:
            b.cleanup_import_jobs_locked()
            jobs = [b.public_import_job(job) for job in b.BOOK_IMPORT_JOBS.values()]
            return jsonify({"jobs": jobs, "active": b.active_import_count_locked(), "limit": b.MAX_ACTIVE_BOOK_IMPORTS})

    def process_book_import_job(job_id, book_id, original_path, original_name, safe_name, suffix, remote_addr):
        job_started = time.perf_counter()
        b.update_import_job(job_id, status="parsing", message="正在解析书本", progress=35)
        target_dir = book_dir(book_id)
        try:
            if suffix == ".epub" and unwrap_nested_epub_zip(original_path):
                app.logger.info("nested epub zip unwrapped ip=%s name=%s", remote_addr, original_name)
            parse_started = time.perf_counter()
            parsed = b.parse_book_file(original_path, original_name)
            parse_seconds = time.perf_counter() - parse_started
            b.update_import_job(job_id, status="parsing", message="正在保存书籍", progress=76)
            cover_name = b.save_epub_cover(original_path, book_id, parsed.get("cover")) if suffix == ".epub" else ""
            now = int(time.time())
            book = {
                "id": book_id,
                "title": parsed["title"],
                "author": parsed["author"],
                "author_manually_set": False,
                "format": suffix.lstrip("."),
                "original_name": original_name,
                "stored_name": safe_name,
                "cover_name": cover_name,
                "lazy": bool(parsed.get("lazy")),
                "metadata_version": CHAPTER_CACHE_VERSION,
                "created_at": now,
                "updated_at": now,
                "last_opened_at": now,
                "progress": {"chapter": 0, "sentence": 0},
                "chapters": parsed["chapters"],
            }
            write_started = time.perf_counter()
            write_book_record(book)
            write_seconds = time.perf_counter() - write_started
            summary = book_summary(book)
            b.update_import_job(job_id, status="parsing", message="正在更新书架", progress=92)
            index_started = time.perf_counter()
            b.upsert_book_index(book)
            index_seconds = time.perf_counter() - index_started
            b.update_import_job(job_id, status="done", message="导入完成", progress=100, book=summary)
            app.logger.info(
                "book uploaded ip=%s id=%s name=%s size=%s parse=%.3fs write=%.3fs index=%.3fs total=%.3fs chapters=%s",
                remote_addr,
                book_id,
                original_name,
                original_path.stat().st_size,
                parse_seconds,
                write_seconds,
                index_seconds,
                time.perf_counter() - job_started,
                len(parsed["chapters"]),
            )
        except Exception as exc:
            shutil.rmtree(target_dir, ignore_errors=True)
            b.update_import_job(job_id, status="error", message="导入失败", progress=100, error=str(exc))
            app.logger.warning("book upload failed ip=%s name=%s error=%s", remote_addr, original_name, exc)

    @app.route("/api/books", methods=["POST"])
    def api_books_upload():
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        with b.BOOK_IMPORT_LOCK:
            b.cleanup_import_jobs_locked()
            if b.active_import_count_locked() >= b.MAX_ACTIVE_BOOK_IMPORTS:
                return jsonify({"error": "已有 2 本书正在导入，请等待至少一本完成"}), 429
        upload = request.files.get("book")
        if not upload or not upload.filename:
            return jsonify({"error": "请选择要导入的书籍文件"}), 400
        original_name = b.clean_single_line_value(upload.filename)
        suffix = b.detect_book_suffix(original_name)
        if suffix not in b.SUPPORTED_BOOK_EXTENSIONS:
            app.logger.warning("book upload unsupported ip=%s name=%s suffix=%s", request.remote_addr, original_name, suffix)
            return jsonify({"error": "当前支持 TXT、EPUB、PDF"}), 400
        if request.content_length and request.content_length > MAX_BOOK_UPLOAD_BYTES:
            return jsonify({"error": "书籍文件过大，最大 50MB"}), 413
        book_id = uuid.uuid4().hex
        target_dir = book_dir(book_id)
        target_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
        os.chmod(target_dir, 0o700)
        safe_name = secure_filename(original_name)
        if not safe_name or Path(safe_name).suffix.lower() != suffix:
            safe_stem = Path(safe_name).stem or "book"
            if safe_stem.lower().endswith(".epub"):
                safe_stem = safe_stem[:-5] or "book"
            safe_name = f"{safe_stem}{suffix}"
        original_path = target_dir / safe_name
        job_id = uuid.uuid4().hex
        now = time.time()
        with b.BOOK_IMPORT_LOCK:
            b.cleanup_import_jobs_locked()
            if b.active_import_count_locked() >= b.MAX_ACTIVE_BOOK_IMPORTS:
                shutil.rmtree(target_dir, ignore_errors=True)
                return jsonify({"error": "已有 2 本书正在导入，请等待至少一本完成"}), 429
            b.BOOK_IMPORT_JOBS[job_id] = {
                "id": job_id,
                "book_id": book_id,
                "name": original_name,
                "status": "uploading",
                "message": "正在上传",
                "progress": 0,
                "error": "",
                "book": None,
                "created_at": now,
                "updated_at": now,
            }
        try:
            save_started = time.perf_counter()
            upload.save(original_path)
            os.chmod(original_path, 0o600)
            save_seconds = time.perf_counter() - save_started
            if original_path.stat().st_size > MAX_BOOK_UPLOAD_BYTES:
                raise ValueError("书籍文件过大，最大 50MB")
            b.update_import_job(job_id, status="parsing", message="服务器已接收文件", progress=25)
            app.logger.info(
                "book upload received ip=%s id=%s name=%s size=%s save=%.3fs",
                request.remote_addr,
                book_id,
                original_name,
                original_path.stat().st_size,
                save_seconds,
            )
            worker = threading.Thread(
                target=process_book_import_job,
                args=(job_id, book_id, original_path, original_name, safe_name, suffix, request.remote_addr),
                daemon=True,
            )
            worker.start()
            with b.BOOK_IMPORT_LOCK:
                return jsonify({"ok": True, "job": b.public_import_job(b.BOOK_IMPORT_JOBS[job_id])}), 202
        except Exception as exc:
            shutil.rmtree(target_dir, ignore_errors=True)
            b.update_import_job(job_id, status="error", message="导入失败", progress=100, error=str(exc))
            app.logger.warning("book upload failed before parsing ip=%s name=%s error=%s", request.remote_addr, original_name, exc)
            return jsonify({"error": str(exc)}), 400

    @app.route("/api/books/<book_id>/search-index", methods=["POST"])
    def api_book_search_index(book_id):
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        try:
            directory = book_dir(book_id)
            if not book_record_path(book_id).exists():
                raise FileNotFoundError("书籍不存在")
            reader_search.start_index(directory, READER_DIR, lambda: read_book_record(book_id),
                                      b.search_chapter_paragraphs, app.logger)
            return jsonify({"ok": True}), 202
        except FileNotFoundError as exc:
            return jsonify({"error": str(exc)}), 404
        except (ValueError, OSError) as exc:
            return jsonify({"error": str(exc)}), 400

    @app.route("/api/books/<book_id>/search")
    def api_book_search(book_id):
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        try:
            directory = book_dir(book_id)
            if not book_record_path(book_id).exists():
                raise FileNotFoundError("书籍不存在")
            query = request.args.get("q", "").strip()
            if not 2 <= len(query) <= 80 or "\x00" in query:
                raise ValueError("请输入 2–80 个字符")
            cursor = min(2**63 - 1, max(0, int(request.args.get("cursor", "0"))))
            if reader_search.ready(directory):
                result = reader_search.search(directory, query, cursor)
                if result is not None:
                    if cursor and request.args.get("revision") != result["revision"]:
                        return jsonify({"error": "书籍内容已更新，请重新搜索"}), 409
                    # TXT titles may change without moving a single indexed passage.
                    if result["results"] and read_book_summary(book_id)["format"] == "txt":
                        with READER_IO_LOCK:
                            book = read_book_base(book_id)
                            if result["revision"] != reader_search.book_index_revision(book):
                                return jsonify({"error": "书籍内容已更新，请重新搜索"}), 409
                            chapters = book["chapters"]
                            for hit in result["results"]:
                                if type(hit["chapter"]) is int and 0 <= hit["chapter"] < len(chapters):
                                    hit["title"] = chapters[hit["chapter"]].get("title", "")
                    return jsonify(result)
            status_path = directory / "search-status.json"
            try:
                status = json.loads(status_path.read_text())
            except (FileNotFoundError, ValueError):
                status = None
            # A completed index can be stale after editing; request a rebuild.
            if not isinstance(status, dict) or status.get("status") == "ready":
                status = {"status": "waiting"}
            return jsonify(status), 202
        except FileNotFoundError as exc:
            return jsonify({"error": str(exc)}), 404
        except (ValueError, OSError) as exc:
            return jsonify({"error": str(exc)}), 400
        except sqlite3.Error:
            return jsonify({"error": "本次搜索用时过长，请输入更具体的关键词"}), 503

    @app.route("/reader/books/<book_id>/edit")
    def txt_editor_page(book_id):
        if not b.require_auth():
            return redirect(url_for("login"))
        try:
            book = read_book_record(book_id)
            if book.get("format") != "txt":
                return "全文编辑仅支持 TXT 书籍", 400
            return render_template("txt_editor.html", book_id=book_id)
        except (FileNotFoundError, ValueError):
            return "书籍不存在", 404

    @app.route("/api/books/<book_id>/edit-lease", methods=["POST"])
    @b.serialize_book_write
    def api_txt_edit_lease(book_id):
        payload = b.request_json_object() if request.is_json else request.form
        token = payload.get("token", "")
        action = payload.get("action", "")
        if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{64}", token):
            return jsonify({"error": "编辑会话无效"}), 400
        if action == "acquire" and read_book_record(book_id).get("format") != "txt":
            return jsonify({"error": "全文编辑仅支持 TXT"}), 400
        lease = b.read_txt_edit_lease(book_id)
        own = bool(lease and secrets.compare_digest(lease["token"], token))
        path = book_dir(book_id) / ".editor-lease.json"
        if action == "release":
            if own:
                path.unlink(missing_ok=True)
            return jsonify({"ok": True})
        if action not in {"acquire", "renew"}:
            return jsonify({"error": "编辑会话操作无效"}), 400
        if (lease and not own) or (action == "renew" and not own):
            return b.editor_lock_error()
        write_json_atomic(path, {"token": token, "expires": time.time() + b.TXT_EDIT_LEASE_SECONDS})
        return jsonify({"ok": True, "expires_in": b.TXT_EDIT_LEASE_SECONDS})

    def txt_editor_chapters(book):
        chapters = []
        for chapter in book.get("chapters", []):
            first_line = re.search(r"\S[^\r\n]*", chapter.get("text", ""))
            chapters.append({"title": chapter["title"], "anchor": first_line.group().strip() if first_line else ""})
        return chapters

    def txt_backup_info(book_id):
        try:
            stamp = (book_dir(book_id) / ".source-before-edit").stat().st_mtime
            return {"has_backup": True, "backup_time": stamp}
        except FileNotFoundError:
            return {"has_backup": False, "backup_time": None}

    @app.route("/api/books/<book_id>/text-backup", methods=["GET", "DELETE"])
    @b.serialize_book_write
    def api_book_text_backup(book_id):
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        try:
            with READER_IO_LOCK:
                book = read_book_record(book_id)
                if book.get("format") != "txt":
                    raise ValueError("全文编辑仅支持 TXT")
                if request.method == "DELETE":
                    (book_dir(book_id) / ".source-before-edit").unlink(missing_ok=True)
                    return jsonify({"ok": True, **txt_backup_info(book_id)})
                raw = (book_dir(book_id) / ".source-before-edit").read_bytes()
            if request.args.get("download") == "1":
                return send_file(BytesIO(raw), mimetype="text/plain", as_attachment=True,
                                 download_name="book-before-edit.txt", max_age=0)
            text = decode_text_bytes(raw)
            return jsonify({"text": text, "chapters": txt_editor_chapters({"chapters": split_plain_chapters(text)}), **txt_backup_info(book_id)})
        except FileNotFoundError:
            return jsonify({"error": "没有可恢复的原文备份"}), 404
        except (ValueError, OSError) as exc:
            return jsonify({"error": str(exc)}), 400

    def read_txt_edit_payload():
        if request.mimetype != b.TXT_DELTA_MIMETYPE:
            if request.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise ValueError("不支持的正文传输编码")
            return b.request_json_object(), False
        if request.headers.get("Content-Encoding", "").lower() != "gzip":
            raise ValueError("差异上传必须使用 gzip 压缩")
        try:
            with gzip.GzipFile(fileobj=BytesIO(request.get_data()), mode="rb") as stream:
                raw = stream.read(b.MAX_TXT_DELTA_BYTES + 1)
            if len(raw) > b.MAX_TXT_DELTA_BYTES:
                raise ValueError("解压后的修改数据过大")
            payload = json.loads(raw)
        except (OSError, EOFError, zlib.error, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
            raise ValueError("修改数据损坏，请重新保存") from exc
        if not isinstance(payload, dict) or type(payload.get("version")) is not int or payload["version"] != 1:
            raise ValueError("不支持的差异格式")
        return payload, True

    def apply_txt_delta(previous, payload):
        # Textareas normalize CRLF/CR to LF before editing. Offsets refer to UTF-8 bytes.
        base = decode_text_bytes(previous).replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")
        size, ops = payload.get("size"), payload.get("ops")
        if type(size) is not int or not 0 < size <= MAX_BOOK_UPLOAD_BYTES:
            raise ValueError("正文大小无效或超过 50MB")
        if not isinstance(ops, list) or not 0 < len(ops) <= 500000:
            raise ValueError("修改片段数量无效")
        result = bytearray()
        for operation in ops:
            if not isinstance(operation, dict) or len(operation) != 1:
                raise ValueError("修改片段格式无效")
            if "copy" in operation:
                span = operation["copy"]
                if not isinstance(span, list) or len(span) != 2 or any(type(n) is not int for n in span):
                    raise ValueError("原文引用无效")
                start, length = span
                if start < 0 or length <= 0 or start + length > len(base) or len(result) + length > size:
                    raise ValueError("原文引用超出范围")
                result.extend(memoryview(base)[start:start + length])
            elif "insert" in operation:
                value = operation["insert"]
                if not isinstance(value, str) or len(value) > ((size - len(result) + 2) // 3) * 4:
                    raise ValueError("新增文字超出范围")
                try:
                    inserted = base64.b64decode(value, validate=True)
                except (ValueError, binascii.Error) as exc:
                    raise ValueError("新增文字编码无效") from exc
                if len(result) + len(inserted) > size:
                    raise ValueError("新增文字超出范围")
                result.extend(inserted)
            else:
                raise ValueError("未知的修改片段")
        if len(result) != size:
            raise ValueError("还原后的正文大小不一致")
        try:
            return result.decode("utf-8")
        except UnicodeError as exc:
            raise ValueError("还原后的正文编码无效") from exc

    @app.route("/api/books/<book_id>/text", methods=["GET", "PUT"])
    @b.serialize_book_write
    def api_book_text(book_id):
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        try:
            if request.method == "GET":
                if not b.owns_txt_edit_lease(book_id):
                    return b.editor_lock_error()
                book, path, raw, token = b.txt_source_snapshot(book_id)
                return jsonify({"title": book["title"], "text": decode_text_bytes(raw), "revision": token,
                                "max_chars": MAX_BOOK_UPLOAD_BYTES, "max_bytes": MAX_BOOK_UPLOAD_BYTES, "chapters": txt_editor_chapters(book),
                                **txt_backup_info(book_id),
                                "pending_parse": bool(book.get("txt_pending_parse"))})
            payload, is_delta = read_txt_edit_payload()
            parse = payload.get("parse", True)
            if type(parse) is not bool:
                raise ValueError("解析选项无效")
            # Serialize editors across workers; no API keys or runtime data enter the editor.
            directory = book_dir(book_id)
            if not directory.exists():
                raise FileNotFoundError("书籍不存在")
            with TTS_OFFLINE_JOB_LOCK, READER_IO_LOCK:
                if b.active_tts_offline_job_for_book(book_id):
                    return jsonify({"error": "该书正在生成离线缓存，请等待任务完成后保存"}), 409
                book, source, previous, token = b.txt_source_snapshot(book_id)
                if payload.get("revision") != token:
                    return jsonify({"error": "书籍已被其他页面修改，请先保留当前文字，再重新加载"}), 409
                text = (decode_text_bytes(previous) if payload.get("reparse_current") is True and not is_delta
                        else apply_txt_delta(previous, payload) if is_delta else payload.get("text"))
                if not isinstance(text, str) or not text.strip() or "\x00" in text:
                    raise ValueError("正文不能为空或包含空字符")
                if len(text.encode("utf-8")) > MAX_BOOK_UPLOAD_BYTES:
                    raise ValueError("正文超过 50MB，未保存任何修改")
                fd, name = tempfile.mkstemp(suffix=".txt", prefix=".editing-", dir=directory)
                os.close(fd)
                staged = Path(name)
                try:
                    staged.write_text(text, encoding="utf-8")
                    source_changed = text != decode_text_bytes(previous)
                    updated = {**book, "updated_at": int(time.time())}
                    if parse:
                        parsed = b.parse_book_file(staged, book.get("original_name") or source.name)
                        old_chapter = int((book.get("progress") or {}).get("chapter") or 0)
                        old_title = next((c.get("title") for i, c in enumerate(book["chapters"]) if i == old_chapter), "")
                        position = next((i for i, c in enumerate(parsed["chapters"]) if c["title"] == old_title),
                                        min(old_chapter, len(parsed["chapters"]) - 1))
                        updated.update({"chapters": parsed["chapters"], "lazy": False,
                                        "metadata_version": CHAPTER_CACHE_VERSION,
                                        "progress": {"chapter": max(0, position), "sentence": 0}})
                        updated.pop("txt_pending_parse", None)
                        if not book.get("author_manually_set"):
                            updated["author"] = parsed.get("author", "")
                    elif source_changed:
                        updated["txt_pending_parse"] = True
                    backup = directory / ".source-before-edit"
                    old_backup_stat = backup.stat() if source_changed and backup.exists() else None
                    old_backup = backup.read_bytes() if old_backup_stat else None
                    try:
                        if source_changed:
                            write_private_bytes_atomic(backup, previous)
                        if parse:
                            b.delete_tts_offline_refs(book_id)
                            b.invalidate_book_search(updated)
                        os.replace(staged, source)
                        write_book_record(updated)
                        b.upsert_book_index(updated)
                    except Exception:
                        write_private_bytes_atomic(source, previous)
                        write_book_record(book)
                        b.upsert_book_index(book)
                        write_private_text_atomic(directory / "search-revision", book.get("content_revision") or "original")
                        if source_changed:
                            if old_backup is None:
                                backup.unlink(missing_ok=True)
                            else:
                                write_private_bytes_atomic(backup, old_backup)
                                os.utime(backup, ns=(old_backup_stat.st_atime_ns, old_backup_stat.st_mtime_ns))
                        raise
                    if parse:
                        shutil.rmtree(book_chapter_cache_dir(book_id), ignore_errors=True)
                        try:
                            book_tts_sentence_index_path(book_id).unlink(missing_ok=True)
                        except OSError:
                            app.logger.warning("stale sentence index cleanup failed book=%s", book_id)
                    new_token = hashlib.sha256(source.read_bytes() + reader_search.revision(directory).encode()).hexdigest()
                    app.logger.info("txt full text saved ip=%s book=%s", request.remote_addr, book_id)
                    return jsonify({"ok": True, "book": book_summary(updated), "revision": new_token,
                                    "chapters": txt_editor_chapters(updated), **txt_backup_info(book_id),
                                    "pending_parse": bool(updated.get("txt_pending_parse")), "parsed": parse})
                finally:
                    staged.unlink(missing_ok=True)
        except FileNotFoundError as exc:
            return jsonify({"error": str(exc)}), 404
        except (ValueError, OSError) as exc:
            return jsonify({"error": str(exc)}), 400

    @app.route("/api/books/<book_id>")
    @b.serialize_book_write
    def api_book_detail(book_id):
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        try:
            book = read_book_record(book_id)
            needs_metadata_refresh = (
                book.get("format") in {"epub", "pdf"}
                and book.get("metadata_version") != CHAPTER_CACHE_VERSION
            )
            if needs_metadata_refresh:
                with TTS_OFFLINE_JOB_LOCK:
                    active = b.active_tts_offline_job_for_book(book_id)
                    if active:
                        return jsonify({
                            "error": "该书正在生成离线缓存，请等待任务完成后重新打开",
                            "job": active,
                        }), 409
                    book = b.refresh_book_chapter_metadata(book)
            if request.args.get("inspect") != "1" and not b.read_txt_edit_lease(book_id) and not book.get("txt_pending_parse"):
                now = int(time.time())
                book["last_opened_at"] = now
                book["updated_at"] = max(int(book.get("updated_at") or 0), now)
                write_book_progress(book_summary(book))
            return jsonify({"book": book_summary(book), "chapters": book_chapter_summaries(book)})
        except Exception as exc:
            return jsonify({"error": str(exc)}), 404

    @app.route("/api/books/<book_id>", methods=["PATCH"])
    @b.serialize_book_write
    def api_book_update(book_id):
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        payload = b.request_json_object()
        has_title = "title" in payload
        has_author = "author" in payload
        if not has_title and not has_author and "library" not in payload:
            return jsonify({"error": "没有可更新的书籍信息"}), 400
        title = clean_display_text(payload.get("title"), 160) if has_title else ""
        author = clean_display_text(payload.get("author"), 120) if has_author else ""
        if has_title and not title:
            return jsonify({"error": "书名不能为空"}), 400
        try:
            with READER_IO_LOCK:
                book = read_book_record(book_id)
                if "library" in payload and not reader_annotations.update_library(book, payload):
                    return jsonify(error="书籍信息已变化，请刷新后重新编辑"), 409
                if has_title:
                    book["title"] = title
                    book["title_manually_set"] = True
                if has_author:
                    book["author"] = author
                    book["author_manually_set"] = True
                book["updated_at"] = int(time.time())
                write_book_record(book)
                b.upsert_book_index(book)
            app.logger.info(
                "book metadata updated ip=%s id=%s fields=%s",
                request.remote_addr,
                book_id,
                ",".join(key for key, present in (("title", has_title), ("author", has_author), ("library", "library" in payload)) if present),
            )
            return jsonify({"ok": True, "book": book_summary(book)})
        except FileNotFoundError as exc:
            return jsonify({"error": str(exc)}), 404
        except Exception as exc:
            return jsonify({"error": str(exc)}), 400

    @app.route("/api/books/<book_id>/reparse", methods=["POST"])
    @b.serialize_book_write
    def api_book_reparse(book_id):
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        try:
            with TTS_OFFLINE_JOB_LOCK:
                active = b.active_tts_offline_job_for_book(book_id)
                if active:
                    return jsonify({
                        "error": "该书正在生成离线缓存，请等待任务完成",
                        "job": active,
                    }), 409
                book = b.reparse_book_record(book_id)
                b.delete_tts_offline_refs(book_id)
            app.logger.info("book reparsed ip=%s id=%s", request.remote_addr, book_id)
            return jsonify({"ok": True, "book": book_summary(book)})
        except FileNotFoundError as exc:
            return jsonify({"error": str(exc)}), 404
        except Exception as exc:
            app.logger.warning("book reparse failed ip=%s id=%s error=%s", request.remote_addr, book_id, exc)
            return jsonify({"error": str(exc)}), 400

    @app.route("/api/books/<book_id>/clear-toc", methods=["POST"])
    @b.serialize_book_write
    def api_book_clear_toc(book_id):
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        try:
            with TTS_OFFLINE_JOB_LOCK:
                active = b.active_tts_offline_job_for_book(book_id)
                if active:
                    return jsonify({
                        "error": "该书正在生成离线缓存，请等待任务完成",
                        "job": active,
                    }), 409
                book = b.clear_txt_book_toc(book_id)
                b.delete_tts_offline_refs(book_id)
            app.logger.info("book toc cleared ip=%s id=%s", request.remote_addr, book_id)
            return jsonify({"ok": True, "book": book_summary(book)})
        except FileNotFoundError as exc:
            return jsonify({"error": str(exc)}), 404
        except Exception as exc:
            app.logger.warning("book clear toc failed ip=%s id=%s error=%s", request.remote_addr, book_id, exc)
            return jsonify({"error": str(exc)}), 400

    @app.route("/api/books/<book_id>/cover")
    def api_book_cover(book_id):
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        try:
            # Shelf thumbnails only need immutable fields, not a copy of every chapter.
            with READER_IO_LOCK:
                book = read_book_base(book_id)
                library = book.get("library")
                cover_name = book.get("cover_name", "")
            if isinstance(library, dict) and library.get("cover"):
                try:
                    image = reader_records.decode_cover(library["cover"])
                except (ValueError, TypeError):
                    pass  # A damaged custom thumbnail must not hide the original cover.
                else:
                    return send_file(BytesIO(image), mimetype="image/jpeg")
            if not cover_name or Path(cover_name).name != cover_name:
                return jsonify({"error": "封面不存在"}), 404
            cover_path = book_dir(book_id) / cover_name
            if not cover_path.exists():
                return jsonify({"error": "封面不存在"}), 404
            return send_file(cover_path)
        except Exception as exc:
            return jsonify({"error": str(exc)}), 404

    @app.route("/api/books/<book_id>/assets/<path:asset_path>")
    def api_book_asset(book_id, asset_path):
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        try:
            book = read_book_record(book_id)
            if book.get("format") != "epub":
                return jsonify({"error": "资源不存在"}), 404
            asset_path = posixpath.normpath(unquote(asset_path))
            if asset_path.startswith("../") or asset_path.startswith("/") or asset_path == "..":
                return jsonify({"error": "资源路径无效"}), 400
            suffix = Path(asset_path).suffix.lower()
            mime = {
                ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg",
                ".png": "image/png",
                ".webp": "image/webp",
                ".gif": "image/gif",
            }.get(suffix)
            if not mime:
                return jsonify({"error": "资源类型不支持"}), 400
            source_path = book_dir(book_id) / book.get("stored_name", "")
            with zipfile.ZipFile(source_path) as zf:
                info = zf.getinfo(asset_path)
                if info.file_size > 8 * 1024 * 1024:
                    return jsonify({"error": "图片过大"}), 413
                return send_file(BytesIO(zf.read(asset_path)), mimetype=mime)
        except KeyError:
            return jsonify({"error": "资源不存在"}), 404
        except Exception as exc:
            return jsonify({"error": str(exc)}), 404

    @app.route("/api/books/<book_id>/chapters/<int:chapter_index>")
    def api_book_chapter(book_id, chapter_index):
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        try:
            book = read_book_record(book_id)
            result = b.chapter_payload(book, chapter_index)
            b.apply_epub_display(book, chapter_index, result["chapter"])
            return jsonify(result)
        except FileNotFoundError as exc:
            return jsonify({"error": str(exc)}), 404
        except Exception as exc:
            return jsonify({"error": str(exc)}), 400

    @app.route("/api/books/<book_id>/chapters/<int:chapter_index>/title", methods=["PATCH"])
    @b.serialize_book_write
    def api_txt_chapter_title_update(book_id, chapter_index):
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        payload = b.request_json_object()
        try:
            book = b.update_txt_chapter_title(book_id, chapter_index, payload.get("title", ""))
            return jsonify({"ok": True, "book": book_summary(book)})
        except FileNotFoundError as exc:
            return jsonify({"error": str(exc)}), 404
        except Exception as exc:
            return jsonify({"error": str(exc)}), 400

    @app.route("/api/books/<book_id>/chapters/<int:chapter_index>/title", methods=["DELETE"])
    @b.serialize_book_write
    def api_txt_chapter_title_delete(book_id, chapter_index):
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        started = time.perf_counter()
        try:
            with TTS_OFFLINE_JOB_LOCK:
                active = b.active_tts_offline_job_for_book(book_id)
                if active:
                    return jsonify({
                        "error": "该书正在生成离线缓存，请等待任务完成",
                        "job": active,
                    }), 409
                book = b.delete_txt_chapter_title(book_id, chapter_index)
                cleanup_started = time.perf_counter()
                b.delete_tts_offline_refs(book_id)
                cleanup_seconds = time.perf_counter() - cleanup_started
            app.logger.info(
                "txt chapter title deleted ip=%s book=%s chapter=%s cleanup=%.3fs total=%.3fs",
                request.remote_addr,
                book_id,
                chapter_index,
                cleanup_seconds,
                time.perf_counter() - started,
            )
            return jsonify({
                "ok": True,
                "book": book_summary(book),
                "chapters": book_chapter_summaries(book),
            })
        except FileNotFoundError as exc:
            return jsonify({"error": str(exc)}), 404
        except Exception as exc:
            return jsonify({"error": str(exc)}), 400

    @app.route("/api/books/<book_id>/chapters/<int:chapter_index>/lines")
    def api_txt_chapter_lines(book_id, chapter_index):
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        try:
            book, lines = b.txt_chapter_lines(book_id, chapter_index)
            return jsonify({"book": book_summary(book), "lines": lines})
        except FileNotFoundError as exc:
            return jsonify({"error": str(exc)}), 404
        except Exception as exc:
            return jsonify({"error": str(exc)}), 400

    @app.route("/api/books/<book_id>/chapters/<int:chapter_index>/split", methods=["POST"])
    @b.serialize_book_write
    def api_txt_chapter_split(book_id, chapter_index):
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        payload = b.request_json_object()
        started = time.perf_counter()
        try:
            line_index = int(payload.get("line_index", -1))
            with TTS_OFFLINE_JOB_LOCK:
                active = b.active_tts_offline_job_for_book(book_id)
                if active:
                    return jsonify({
                        "error": "该书正在生成离线缓存，请等待任务完成",
                        "job": active,
                    }), 409
                book, split = b.split_txt_chapter_at_line(book_id, chapter_index, line_index, payload.get("title", ""))
                cleanup_started = time.perf_counter()
                if split:
                    b.delete_tts_offline_refs(book_id)
                cleanup_seconds = time.perf_counter() - cleanup_started
            app.logger.info(
                "txt chapter title added ip=%s book=%s chapter=%s line=%s cleanup=%.3fs total=%.3fs",
                request.remote_addr,
                book_id,
                chapter_index,
                line_index,
                cleanup_seconds,
                time.perf_counter() - started,
            )
            return jsonify({
                "ok": True,
                "split": split,
                "book": book_summary(book),
                "chapters": book_chapter_summaries(book),
            })
        except FileNotFoundError as exc:
            return jsonify({"error": str(exc)}), 404
        except Exception as exc:
            return jsonify({"error": str(exc)}), 400

    @app.route("/api/books/<book_id>/note", methods=["GET", "PUT"])
    @b.serialize_book_write
    def api_book_note(book_id):
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        try:
            # Restore swaps the book directory under this lock. A GET must not
            # mistake the interval between renames for a book without a note.
            with READER_IO_LOCK:
                read_book_summary(book_id)
                path = book_dir(book_id) / "note.json"
                try:
                    note = json.loads(path.read_text(encoding="utf-8"))
                    reader_records.validate_book_note(note)
                except FileNotFoundError:
                    note = {"text": "", "revision": ""}
            if request.method == "PUT":
                data = b.request_json_object()
                if data.get("revision") != note["revision"]:
                    return jsonify({"error": "其他设备已修改随手记", "note": note}), 409
                updated = {"text": data.get("text"), "revision": uuid.uuid4().hex}
                reader_records.validate_book_note(updated)
                if note["text"] != updated["text"]:
                    write_json_atomic(path, updated)
                    note = updated
            return jsonify(note)
        except FileNotFoundError:
            return jsonify({"error": "书籍不存在"}), 404
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except OSError:
            return jsonify({"error": "随手记读写失败，请稍后重试"}), 500

    @app.route("/api/books/<book_id>/bookmarks", methods=["GET", "POST", "DELETE"])
    @b.serialize_book_write
    def api_book_bookmarks(book_id):
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        try:
            book = read_book_summary(book_id)
            path = book_dir(book_id) / "bookmarks.json"
            try:
                bookmarks = json.loads(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                bookmarks = []
            if not isinstance(bookmarks, list) or not all(isinstance(item, dict) for item in bookmarks):
                raise ValueError("书签文件无效，请从备份恢复")
            duplicate = False
            if request.method == "DELETE":
                bookmark_id = b.request_json_object().get("id")
                bookmarks = [item for item in bookmarks if item.get("id") != bookmark_id]
                write_json_atomic(path, bookmarks)
            elif request.method == "POST":
                payload = b.request_json_object()
                if payload.get("content_revision") != book.get("content_revision", ""):
                    return jsonify({"error": "正文已更新，请重新打开本书后添加书签"}), 409
                chapter, sentence = payload.get("chapter"), payload.get("sentence")
                if type(chapter) is not int or type(sentence) is not int or chapter < 0 or sentence < 0:
                    raise ValueError("书签位置无效")
                duplicate = any(item.get("content_revision") == book.get("content_revision", "")
                                and item.get("chapter") == chapter and item.get("sentence") == sentence for item in bookmarks)
                if not duplicate:
                    if len(bookmarks) >= 200:
                        raise ValueError("每本书最多保存 200 个书签，请先删除不需要的书签")
                    detail = b.chapter_payload(read_book_record(book_id), chapter, include_book=False)["chapter"]
                    sentences = [entry for paragraph in detail["paragraphs"] for entry in paragraph.get("sentences", [])]
                    if sentence >= len(sentences):
                        raise ValueError("书签位置无效")
                    bookmarks.insert(0, {"id": uuid.uuid4().hex, "chapter": chapter, "sentence": sentence,
                                         "title": detail["title"], "quote": sentences[sentence]["text"][:240],
                                         "content_revision": book.get("content_revision", ""), "created_at": int(time.time())})
                    write_json_atomic(path, bookmarks)
            return jsonify({"duplicate": duplicate, "bookmarks": [{**item, "stale": item.get("content_revision") != book.get("content_revision", "")}
                                          for item in bookmarks]})
        except FileNotFoundError:
            return jsonify({"error": "书籍不存在"}), 404
        except (ValueError, IndexError) as exc:
            return jsonify({"error": str(exc)}), 400

    @app.route("/api/books/<book_id>/progress", methods=["PUT"])
    @b.serialize_book_write
    def api_book_progress(book_id):
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        payload = b.request_json_object()
        try:
            with READER_IO_LOCK:
                book = read_book_summary(book_id)
                if "content_revision" in payload and payload["content_revision"] != book.get("content_revision", ""):
                    return jsonify({"error": "书籍正文或目录已更新，请重新打开本书", "code": "content_changed"}), 409
                version = payload.get("progress_version")
                writer = payload.get("progress_writer")
                sequence = payload.get("progress_sequence")
                if (type(version) is not int or version < 0 or type(sequence) is not int or sequence < 1
                        or not isinstance(writer, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", writer)):
                    return jsonify({"error": "请刷新页面后继续同步阅读进度", "code": "progress_conflict"}), 409
                current_version = book.get("progress_version", 0)
                same_writer = writer == book.get("progress_writer")
                if same_writer and sequence <= book.get("progress_sequence", 0):
                    return jsonify({"ok": True, "stale": True, "book": book})
                if not same_writer and version != current_version:
                    return jsonify({"error": "其他页面已更新进度，请重新打开本书后继续同步",
                                    "code": "progress_conflict", "book": book}), 409
                chapter = int(payload.get("chapter", 0))
                sentence = int(payload.get("sentence", 0))
                chapter = max(0, min(chapter, max(book["chapter_count"] - 1, 0)))
                sentence = max(0, sentence)
                now = int(time.time())
                book["progress"] = {"chapter": chapter, "sentence": sentence}
                if "percent" in payload:
                    percent = payload["percent"]
                    if type(percent) not in (int, float) or not 0 <= percent <= 100:
                        raise ValueError("阅读进度无效")
                    book["progress"]["percent"] = round(percent, 1)
                book["updated_at"] = now
                book["last_opened_at"] = now
                book["progress_version"] = current_version + 1
                book["progress_writer"] = writer
                book["progress_sequence"] = sequence
                write_book_progress(book)
            return jsonify({"ok": True, "book": book})
        except Exception as exc:
            return jsonify({"error": str(exc)}), 400

    @app.route("/api/books/<book_id>", methods=["DELETE"])
    @b.serialize_book_write
    def api_book_delete(book_id):
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        try:
            target_dir = book_dir(book_id)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        started = time.perf_counter()
        with TTS_OFFLINE_JOB_LOCK:
            active = b.active_tts_offline_job_for_book(book_id)
            if active:
                return jsonify({
                    "error": "该书正在生成离线缓存，请等待任务完成",
                    "job": active,
                }), 409
            with READER_IO_LOCK:
                if not target_dir.exists():
                    return jsonify({"error": "书籍不存在"}), 404
                cleanup_started = time.perf_counter()
                removed = b.delete_tts_offline_refs(book_id, delete_files=True)
                cleanup_seconds = time.perf_counter() - cleanup_started
                shutil.rmtree(target_dir)
                forget_book_record(book_id)
                b.remove_from_book_index(book_id)
        app.logger.info(
            "book deleted ip=%s id=%s refs=%s packs=%s cleanup=%.3fs total=%.3fs",
            request.remote_addr,
            book_id,
            removed["entries"],
            removed["pack_entries"],
            cleanup_seconds,
            time.perf_counter() - started,
        )
        return jsonify({"ok": True})
