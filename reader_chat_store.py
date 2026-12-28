"""Per-book conversations. No lock is held while the model is running."""
from dataclasses import dataclass
import json
import re
import time
import uuid
from weakref import WeakSet

from app_files import write_private_bytes_atomic
from reader_chat_web import validate_web
from reader_store import READER_IO_LOCK, book_dir, read_book_summary


CHAT_FILE = "chats.json"
MAX_CHATS = 100
MAX_TURNS = 200
MAX_CONTENT_BYTES = 8 * 1024 * 1024
REVISION_BYTES = 32
MAX_BYTES = MAX_CONTENT_BYTES + MAX_CHATS * MAX_TURNS * REVISION_BYTES
ID = re.compile(r"[a-f0-9]{32}\Z")
SURROGATE = re.compile(r"[\ud800-\udfff]")
TURN_KEYS = {"question", "answer", "provider", "scope", "chapter", "sentence",
             "content_revision", "sources", "created_at", "stopped"}


class ChatConflict(ValueError):
    pass


def _text(value, limit, *, optional=False):
    return (isinstance(value, str) and len(value) <= limit and (optional or bool(value.strip()))
            and not SURROGATE.search(value))


def _position(item, *, allow_empty=False):
    return (type(item.get("chapter")) is int and 0 <= item["chapter"] < 100000
            and type(item.get("sentence")) is int and (-1 if allow_empty else 0) <= item["sentence"] < 2**31)


def _timestamp(value):
    return type(value) in (int, float) and 0 <= value < 253402300800


def _validate_turn(turn):
    if (not isinstance(turn, dict) or set(turn) - {"quote", "web", "asked_at"} != TURN_KEYS
            or not _text(turn["question"], 4000) or not _text(turn["answer"], 32000)
            or not _text(turn.get("quote", ""), 2000, optional=True)
            or turn["provider"] not in ("deepseek", "mimo") or turn["scope"] not in ("read", "all")
            or not _position(turn, allow_empty=True) or not _text(turn["content_revision"], 2000, optional=True)
            or not _timestamp(turn["created_at"]) or type(turn["stopped"]) is not bool
            or "asked_at" in turn and not _timestamp(turn["asked_at"])
            or not isinstance(turn["sources"], list) or len(turn["sources"]) > 8):
        raise ValueError("AI 对话消息无效")
    if "web" in turn:
        validate_web(turn["web"])
    for source in turn["sources"]:
        if (not isinstance(source, dict) or set(source) != {"chapter", "sentence", "title", "text"}
                or not _position(source) or not _text(source["title"], 2000, optional=True)
                or not _text(source["text"], 1200)):
            raise ValueError("AI 对话引用无效")


def _validate(data, book_id):
    if (not isinstance(data, dict) or set(data) != {"version", "book_id", "chats"}
            or type(data["version"]) is not int or data["version"] != 1 or data["book_id"] != book_id
            or not isinstance(data["chats"], list) or not 1 <= len(data["chats"]) <= MAX_CHATS):
        raise ValueError("AI 对话文件无效或版本不受支持")
    seen = set()
    for chat in data["chats"]:
        if (not isinstance(chat, dict) or set(chat) != {"id", "title", "revision", "updated_at", "turns"}
                or not _valid_id(chat["id"]) or chat["id"] in seen or not _valid_id(chat["revision"])
                or not _text(chat["title"], 80) or not _timestamp(chat["updated_at"])
                or not isinstance(chat["turns"], list) or not 1 <= len(chat["turns"]) <= MAX_TURNS):
            raise ValueError("AI 对话记录无效")
        seen.add(chat["id"])
        for turn in chat["turns"]:
            _validate_turn(turn)


def _valid_id(value):
    return isinstance(value, str) and ID.fullmatch(value)


def _check_size(size, data=None):
    # A restore may replace every empty legacy edition ID with a 32-byte
    # revision. Cap the raw file before decoding, then charge only the
    # non-revision bytes so a valid full archive always survives that change.
    if size <= MAX_BYTES:
        if data is None or size <= MAX_CONTENT_BYTES:
            return
        revisions = sum(min(REVISION_BYTES, len(turn["content_revision"].encode()))
                        for chat in data["chats"] for turn in chat["turns"])
        if size - revisions <= MAX_CONTENT_BYTES:
            return
    raise ValueError("本书的 AI 对话超过 8 MiB，请先备份并清理旧对话")


def decode(raw, book_id):
    _check_size(len(raw))
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise ValueError("无法读取 AI 对话文件") from exc
    _validate(data, book_id)
    _check_size(len(raw), data)
    return data


def _read(path, book_id):
    if path.is_symlink():
        raise ValueError("AI 对话文件不能是符号链接")
    _check_size(path.stat().st_size)
    return decode(path.read_bytes(), book_id)


def _write(path, data):
    content = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
    _check_size(len(content), data)
    write_private_bytes_atomic(path, content)


def _load(book_id):
    book = read_book_summary(book_id)
    path = book_dir(book_id) / CHAT_FILE
    try:
        data = _read(path, book_id)
    except FileNotFoundError:
        data = {"version": 1, "book_id": book_id, "chats": []}
    return book, path, data


def _find(data, chat_id, revision=None):
    chat = next((c for c in data["chats"] if c["id"] == chat_id), None)
    if not chat or revision is not None and chat["revision"] != revision:
        raise ChatConflict("对话已更新或删除，请刷新后重试")
    return chat


def _summary(chat):
    return {**{k: chat[k] for k in ("id", "title", "revision", "updated_at")}, "count": len(chat["turns"])}


def list_chats(book_id):
    with READER_IO_LOCK:
        _, _, data = _load(book_id)
        return [_summary(chat) for chat in data["chats"]]


def get_chat(book_id, chat_id):
    with READER_IO_LOCK:
        _, _, data = _load(book_id)
        chat = _find(data, chat_id)
        return {**_summary(chat), "turns": chat["turns"]}


def _save_chat(path, data, chat):
    chat.update(revision=uuid.uuid4().hex, updated_at=time.time())
    if chat in data["chats"]:
        data["chats"].remove(chat)
    data["chats"].insert(0, chat)
    _write(path, data)
    return {**_summary(chat), "turns": chat["turns"]}


def rename_chat(book_id, chat_id, revision, title):
    if not _text(title, 80):
        raise ValueError("请输入 1 至 80 字的对话标题")
    with READER_IO_LOCK:
        _, path, data = _load(book_id)
        chat = _find(data, chat_id, revision or "")
        chat["title"] = title.strip()
        return _save_chat(path, data, chat)


def delete_chat(book_id, chat_id, revision):
    with READER_IO_LOCK:
        _, path, data = _load(book_id)
        data["chats"].remove(_find(data, chat_id, revision or ""))
        if data["chats"]:
            _write(path, data)
        else:
            path.unlink()


@dataclass(frozen=True, eq=False)
class _Ticket:
    book_id: str
    chat_id: str
    revision: str
    content_revision: str
    directory: int


# First questions have no saved revision. Keep only weak references to active
# requests so even restoring and then removing all chats invalidates them.
_pending = WeakSet()


def invalidate_pending(book_id):
    with READER_IO_LOCK:
        for ticket in list(_pending):
            if ticket.book_id == book_id:
                _pending.discard(ticket)


def _check_new(data):
    if len(data["chats"]) >= MAX_CHATS:
        raise ValueError("每本书最多保存 100 个对话，请先备份并清理旧对话")


def begin_turn(book_id, chat_id, revision, content_revision):
    with READER_IO_LOCK:
        book, path, data = _load(book_id)
        if book["content_revision"] != content_revision:
            raise ChatConflict("书籍内容已变化，请重新打开书籍")
        if chat_id in (None, "") and revision in (None, ""):
            _check_new(data)
            chat_id, revision, turns = uuid.uuid4().hex, "", []
        else:
            turns = _find(data, chat_id, revision or "")["turns"]
            if len(turns) >= MAX_TURNS:
                raise ValueError("此对话已达 200 轮，请新建对话")
        ticket = _Ticket(book_id, chat_id, revision, content_revision, path.parent.stat().st_ino)
        _pending.add(ticket)
        return ticket, turns


def _current_turn(ticket):
    book, path, data = _load(ticket.book_id)
    if (ticket not in _pending or book["content_revision"] != ticket.content_revision
            or path.parent.stat().st_ino != ticket.directory):
        raise ChatConflict("书籍或对话已变化，请刷新后重试")
    if ticket.revision:
        chat = _find(data, ticket.chat_id, ticket.revision)
    else:
        _check_new(data)
        if any(chat["id"] == ticket.chat_id for chat in data["chats"]):
            raise ChatConflict("对话已保存，请刷新后查看")
        chat = None
    return book, path, data, chat


def check_turn(ticket):
    with READER_IO_LOCK:
        _current_turn(ticket)


def _check_chapters(turn, chapter_count):
    if turn["chapter"] >= chapter_count or any(source["chapter"] >= chapter_count for source in turn["sources"]):
        raise ValueError("AI 对话位置超出目录")


def finish_turn(ticket, turn):
    _validate_turn(turn)
    with READER_IO_LOCK:
        book, path, data, chat = _current_turn(ticket)
        if turn["content_revision"] != ticket.content_revision:
            raise ChatConflict("书籍内容已变化，请重新打开书籍")
        _check_chapters(turn, book["chapter_count"])
        if chat is None:
            chat = {"id": ticket.chat_id, "title": " ".join(turn["question"].split())[:30], "turns": []}
        chat["turns"].append(turn)
        result = _save_chat(path, data, chat)
        _pending.discard(ticket)
        return result


def archive_count(data, revision, chapter_count):
    for chat in data["chats"]:
        for turn in chat["turns"]:
            if turn["content_revision"] == revision:
                _check_chapters(turn, chapter_count)
    return len(data["chats"])


def snapshot_info(path, book):
    data = _read(path, book["id"])
    revision = book.get("content_revision", "")
    return {"chat_count": archive_count(data, revision, len(book["chapters"])), "chat_revision": revision}


def prepare_restore(path, book, previous_revision, *, selected):
    """Rewrite the staged file atomically. It may be a hard link to live data."""
    data = _read(path, book["id"])
    revision = book.get("content_revision", "")
    for chat in data["chats"]:
        chat["revision"] = uuid.uuid4().hex
        for turn in chat["turns"]:
            if turn["content_revision"] == previous_revision:
                _check_chapters(turn, len(book["chapters"]))
                turn["content_revision"] = revision
            elif selected and turn["content_revision"] == revision:
                # Two incompatible historical editions may both have no version.
                turn["content_revision"] = uuid.uuid4().hex
    _write(path, data)
