"""Authenticated book conversations. No file lock spans a network call."""
from collections import OrderedDict
from functools import wraps
import json
import threading
import time

from flask import Response, jsonify, request, session

import reader_chat_provider as ai
import reader_chat_store as store
from reader_chat_context import BookContext
from reader_chat_web import WebSearch


class Generations:
    """Short-lived request IDs, scoped to a signed-in client on this single-process server."""
    def __init__(self):
        self.lock = threading.Lock()
        self.active = {}
        self.recent = OrderedDict()

    def _remember(self, key):
        self.recent[key] = True
        if len(self.recent) > 512:
            self.recent.popitem(last=False)

    def start(self, key, chat_id):
        with self.lock:
            if key in self.recent:
                raise store.ChatConflict("此请求已处理或取消，请重新加载对话")
            for other, (chat, _) in self.active.items():
                if key[0] == other[0] or (chat_id and other[1] == key[1] and chat_id == chat):
                    raise store.ChatConflict("已有问题正在回答，请等待或停止后再试")
            # Leave request threads available for playback, stop, progress and other APIs.
            if len(self.active) >= 2:
                raise store.ChatConflict("AI 对话繁忙，请稍后再试")
            event = threading.Event()
            self.active[key] = (chat_id, event)
            return event

    def stop(self, key):
        with self.lock:
            if key in self.active:
                self.active[key][1].set()
            else:
                self._remember(key)  # A stop may arrive before the corresponding POST.

    def finish(self, key):
        with self.lock:
            if self.active.pop(key, None):
                self._remember(key)


def _line(**event):
    return json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"


class _LoginExpired(Exception):
    pass


def _answer(b, provider, context, ticket, question, history, stop, login, asked_at):
    next_check = time.monotonic() + 5

    def check_login():
        nonlocal next_check
        config = b.load_config()
        if not b.security_session_matches(config["app_password"], b.read_security_state(), login=login):
            raise _LoginExpired
        next_check = time.monotonic() + 5
        return config

    def validate():
        # A key can be removed or replaced during a local lookup. Never send
        # the next request with old credentials or switch accounts mid-turn.
        store.check_turn(ticket)
        if ai.configured(check_login()) != provider:
            raise store.ChatConflict("AI 服务配置已变化，请重新加载对话")

    messages = context.messages(question, history)
    web = WebSearch()
    pieces, size = [], 0
    try:
        for event in ai.generate(provider, context, messages, web, stop, validate):
            if time.monotonic() >= next_check:
                check_login()
            if event["type"] == "delta":
                size += len(event["text"])
                if size > 32000:
                    raise ai.ChatError("回答过长，请缩小问题范围")
                pieces.append(event["text"])
            yield _line(**event)
    except ai.ChatError:
        if not stop.is_set():
            raise
    answer = "".join(pieces).strip()
    if not answer:
        if not stop.is_set():
            raise ai.ChatError("未收到回答，请检查模型设置或稍后再试")
        yield _line(type="stopped")
        return
    turn = {"question": question, "quote": context.quote, "answer": answer, "provider": provider.name,
            "scope": "all", "chapter": context.chapter, "sentence": context.sentence,
            "content_revision": ticket.content_revision, "sources": context.sources,
            "asked_at": asked_at, "created_at": time.time(), "stopped": stop.is_set()}
    if web.status:
        turn["web"] = web.summary()
    check_login()
    try:
        chat = store.finish_turn(ticket, turn)
    except store.ChatConflict:
        raise
    except ValueError as exc:
        raise ai.ChatError(str(exc)) from exc
    yield _line(type="done", chat=chat)


def _client_request(book_id, data, b):
    identity = data.get("request_id")
    if not isinstance(identity, str) or not store.ID.fullmatch(identity):
        raise ValueError("请求标识无效")
    return session.get("client_id") or b.csrf_token(), book_id, identity


def install(app, b):
    jobs = Generations()
    root = "/api/books/<book_id>/chats"

    def authenticated(func):
        @wraps(func)
        def endpoint(book_id, **kwargs):
            if not b.require_auth():
                return jsonify(error="unauthorized"), 401
            try:
                b.book_dir(book_id)
                return func(book_id, **kwargs)
            except store.ChatConflict as exc:
                return jsonify(error=str(exc)), 409
            except FileNotFoundError:
                return jsonify(error="书籍不存在，请刷新书架"), 404
            except (OSError, UnicodeError):
                return jsonify(error="无法读写对话，请检查书籍数据"), 400
            except ValueError as exc:
                return jsonify(error=str(exc)), 400
        return endpoint

    @app.get(root)
    @authenticated
    def api_book_chats(book_id):
        provider = ai.configured(b.load_config())
        with b.READER_IO_LOCK:
            revision = b.read_book_summary(book_id).get("content_revision", "")
            chats = store.list_chats(book_id)
        return jsonify(provider=provider.name if provider else "", content_revision=revision, chats=chats)

    @app.route(root + "/<chat_id>", methods=["GET", "PATCH", "DELETE"])
    @authenticated
    def api_book_chat(book_id, chat_id):
        if request.method in ("GET", "HEAD"):
            return jsonify(chat=store.get_chat(book_id, chat_id))
        data = b.request_json_object()
        if request.method == "PATCH":
            return jsonify(chat=store.rename_chat(book_id, chat_id, data.get("revision"), data.get("title")))
        store.delete_chat(book_id, chat_id, data.get("revision"))
        return jsonify(ok=True)

    @app.post(root + "/stop")
    @authenticated
    def api_book_chat_stop(book_id):
        jobs.stop(_client_request(book_id, b.request_json_object(), b))
        return jsonify(ok=True)

    @app.post(root + "/send")
    @authenticated
    def api_book_chat_send(book_id):
        asked_at = time.time()
        data = b.request_json_object()
        key = _client_request(book_id, data, b)
        # The stream outlives Flask's request. Retain only the signed login
        # identity so a revoked client cannot keep fetching excerpts.
        login = {k: session.get(k) for k in ("authenticated", "auth_version", "client_id")}
        # An older tab may still promise a restricted lookup. Do not silently broaden it.
        if data.get("scope", "all") != "all":
            raise store.ChatConflict("本书已改为按需查阅全文，请刷新页面后重新提问")
        question = data.get("question")
        if not isinstance(question, str) or not 1 <= len(question.strip()) <= 4000:
            raise ValueError("请输入 1 至 4000 字的问题")
        question = question.strip()
        question.encode("utf-8")
        provider = ai.configured(b.load_config())
        if not provider:
            raise store.ChatConflict("DeepSeek 未配置，AI 辅助阅读不可用")
        if provider.name != data.get("provider"):
            raise store.ChatConflict("AI 服务未配置或已变化，请重新加载对话")
        ticket, history = store.begin_turn(book_id, data.get("chat_id"), data.get("revision"),
                                           data.get("content_revision"))
        stop = jobs.start(key, ticket.chat_id)
        try:
            context = BookContext(b, b.read_book_record(book_id), data)
        except Exception:
            jobs.finish(key)
            raise

        def stream():
            try:
                yield from _answer(b, provider, context, ticket, question, history, stop, login, asked_at)
            except _LoginExpired:
                yield _line(type="error", error="登录已失效，请刷新页面后重新登录", status=401)
            except (ai.ChatError, store.ChatConflict) as exc:
                yield _line(type="error", error=str(exc), status=409 if isinstance(exc, store.ChatConflict) else 502)
            except FileNotFoundError:
                yield _line(type="error", error="书籍或原文已变化，请重新打开本书", status=409)
            except Exception as exc:
                app.logger.warning("book chat failed (%s)", type(exc).__name__)
                yield _line(type="error", error="无法完成问答，请检查书籍与对话数据后重试")
            finally:
                jobs.finish(key)

        response = Response(stream(), mimetype="application/x-ndjson", headers={"X-Accel-Buffering": "no"})
        response.call_on_close(lambda: jobs.finish(key))
        return response
