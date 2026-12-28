"""Personal library metadata and revision-bound passages, independent of playback."""
import json
import uuid

from flask import jsonify, request

import reader_records as records


def update_library(book, payload):
    old = book.get("library", {})
    if "library" in book:
        records.validate_library(old)
    data = payload.get("library")
    if not isinstance(data, dict) or data.get("version") != old.get("version", ""):
        return False
    data = {**data, "version": uuid.uuid4().hex}
    data.setdefault("cover", old.get("cover", ""))
    records.validate_library(data)
    book["library"] = data
    return True


def summary(book):
    library = book.get("library", {})
    if "library" in book:
        try:
            records.validate_library(library, verify_image=False)
        except ValueError:
            # Keep the book readable without overwriting its damaged settings.
            library = {}
    custom = bool(library.get("cover"))
    url = f"/api/books/{book['id']}/cover" if custom or book.get("cover_name") else ""
    if custom:
        url += "?v=" + library["version"]
    return {"cover_url": url, "library": {**{k: v for k, v in library.items() if k != "cover"},
                                          "custom": custom}}


def passage_position(book, payload):
    position = {key: payload.get(key) for key in records.POSITION}
    if any(type(n) is not int or n < 0 for n in position.values()):
        raise ValueError("划线位置无效")
    chapter, first, _, last, _ = position.values()
    if chapter >= len(book["chapters"]) or not first <= last <= first + 2000:
        raise ValueError("选区超出范围")
    return position


def passage(b, book, payload):
    position = passage_position(book, payload)
    detail = b.chapter_payload(book, position["chapter"], include_book=False)["chapter"]
    sentences = [s["text"] for p in detail["paragraphs"] for s in p.get("sentences", [])]
    quote = passage_quote(sentences, position, payload.get("quote"))
    return {**position, "id": uuid.uuid4().hex, "quote": quote, "title": detail["title"][:240],
            "content_revision": book.get("content_revision", "")}


def passage_quote(sentences, position, expected):
    # DOM ranges use UTF-16 offsets. Reconstruct from the same sentences as the reader.
    _, first, start, last, end = (position[key] for key in records.POSITION)
    if last >= len(sentences) or first == last and start >= end:
        raise ValueError("划线位置无效")
    parts = sentences[first:last + 1]
    if start >= len(parts[0].encode("utf-16-le")) // 2 or not 0 < end <= len(parts[-1].encode("utf-16-le")) // 2:
        raise ValueError("划线边界无效")
    parts[-1] = parts[-1].encode("utf-16-le")[:end * 2].decode("utf-16-le")
    parts[0] = parts[0].encode("utf-16-le")[start * 2:].decode("utf-16-le")
    quote = "".join(parts)
    if not quote.strip() or len(quote) > 2000 or quote != expected:
        raise ValueError("请重新选择正文，单条划线最多 2000 字")
    return quote


def install(app, b):
    @app.route("/api/books/<book_id>/highlights", methods=["GET", "POST", "DELETE"])
    @b.serialize_book_write
    def api_highlights(book_id):
        if not b.require_auth():
            return jsonify(error="unauthorized"), 401
        try:
            with b.READER_IO_LOCK:
                book = b.read_book_summary(book_id)
                path = b.book_dir(book_id) / "highlights.json"
                items = records.read_highlights(path)
            revision = book.get("content_revision", "")
            if request.method in ("POST", "DELETE"):
                payload = b.request_json_object()
                if payload.get("content_revision") != revision:
                    return jsonify(error="正文已变化，请重新打开本书"), 409
                if request.method == "DELETE":
                    items = [i for i in items if i["id"] != payload.get("id")]
                else:
                    item = passage(b, b.read_book_record(book_id), payload)
                    if not any(all(i[k] == item[k] for k in (*records.POSITION, "content_revision", "quote")) for i in items):
                        items.append(item)
                records.validate_highlights(items)
                if len(json.dumps(items, ensure_ascii=False).encode()) > records.MAX_HIGHLIGHT_BYTES - 128000:
                    raise ValueError("划线文件过大")
                with b.READER_IO_LOCK:
                    b.write_json_atomic(path, items)
            return jsonify(highlights=items, content_revision=revision)
        except FileNotFoundError:
            return jsonify(error="书籍不存在"), 404
        except (ValueError, OSError):
            return jsonify(error="划线读写失败，请检查选区、划线数量和数据完整性"), 400
