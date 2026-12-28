"""End-to-end chat requests against an isolated book and a simulated streaming model."""
import copy
import json
import sqlite3
import time
import unittest
import uuid
import zipfile
from unittest.mock import patch

from app_fixture import isolated_app


class Stream:
    def __init__(self, *deltas, status=200, complete=True):
        self.status_code = status
        self.deltas = deltas
        self.complete = complete
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True

    def iter_lines(self, **kwargs):
        yield b": keepalive"
        for delta in self.deltas:
            if isinstance(delta, str):
                delta = {"content": delta}
            choice = delta if "delta" in delta else {"delta": delta}
            yield b"data: " + json.dumps({"choices": [choice]}).encode()
        if self.complete:
            yield b"data: [DONE]"


def tools(*calls):
    return Stream(*({"tool_calls": [{"index": i, "id": "call" + str(i),
                                     "function": {"name": name, "arguments": json.dumps(args)[:4]}}]}
                    for i, (name, args) in enumerate(calls)),
                  *({"tool_calls": [{"index": i, "function": {"arguments": json.dumps(args)[4:]}}]}
                    for i, (_, args) in enumerate(calls)))


class ReaderChatTests(unittest.TestCase):
    def setUp(self):
        self.b = self.enterContext(isolated_app())
        self.b.app.testing = True
        self.client = self.b.app.test_client()
        self.book = {"id": "1" * 32, "title": "独立测试", "format": "txt", "content_revision": "r1", "updated_at": 1,
                     "stored_name": "do-not-send.txt",
                     "chapters": [{"index": 0, "title": "第一章", "text": "河🌙边。未读内容。"},
                                  {"index": 1, "title": "后文标题", "text": "结局秘密。"}]}
        self.b.write_book_record(self.book)
        self.base = "/api/books/" + self.book["id"] + "/chats"
        self.assertEqual(self.client.get(self.base).status_code, 401)
        self.cfg = self.b.load_config()
        with self.client.session_transaction() as session:
            session["csrf_token"] = "b" * 32
        login = self.client.post("/login", headers={"Accept": "application/json"},
                                 data={"csrf_token": "b" * 32, "password": self.cfg["app_password"]})
        self.assertTrue(login.json["ok"])
        with self.client.session_transaction() as session:
            self.client.environ_base["HTTP_X_CSRF_TOKEN"] = session["csrf_token"]
        self.cfg["deepseek"].update(api_key="secret-1", enabled=False)
        self.cfg["reader_tts"].update(api_key="secret-2", enabled=False)
        self.enterContext(patch.object(self.b, "load_config", return_value=self.cfg))
        self.calls, self.responses = [], []

        def post(url, **kwargs):
            self.assertFalse(kwargs["allow_redirects"])
            self.calls.append((url, copy.deepcopy(kwargs["json"])))
            return self.responses.pop(0)
        self.enterContext(patch("reader_chat_provider.requests.post", side_effect=post))

    def send(self, **overrides):
        data = {"request_id": uuid.uuid4().hex, "question": "谁？", "provider": "deepseek",
                "chapter": 0, "sentence": 0, "content_revision": "r1", "chat_id": "", "revision": ""}
        return self.client.post(self.base + "/send", json={**data, **overrides})

    def events(self, **overrides):
        response = self.send(**overrides)
        self.assertEqual(response.status_code, 200, response.data)
        return [json.loads(line) for line in response.data.splitlines()]

    def test_separate_question_and_answer_times_are_server_assigned(self):
        self.responses.append(Stream("答复"))
        with patch("reader_chat_api.time", wraps=time) as clock:
            clock.time.side_effect = [1700000059.5, 1700000061.25]
            chat = self.events(asked_at=123)[-1]["chat"]
        saved = self.client.get(self.base + "/" + chat["id"]).json["chat"]["turns"][0]
        self.assertEqual((saved["asked_at"], saved["created_at"]), (1700000059.5, 1700000061.25))

    def test_tools_read_on_demand_and_validate_selection(self):
        self.responses.extend([tools(("search_book", {"keyword": "河"}), ("list_chapters", {"start": 1})),
                               tools(("read_book", {"chapter": 1, "sentence": 2}),
                                     ("read_book", {"chapter": 2, "sentence": 1})),
                               Stream({"reasoning_content": "不显示"}, "答", "案[1]")])
        passage = dict(chapter=0, sentence=0, last=0, start=1, end=3, quote="🌙")
        fake = {"results": [{"chapter": 0, "sentence": 0, "snippet": "错误的索引摘要"}, {"chapter": 1}]}
        with patch.object(self.b.reader_search, "ready", return_value=True), \
             patch.object(self.b.reader_search, "search", return_value=fake):
            events = self.events(passage=passage)
        turn = events[-1]["chat"]["turns"][0]
        self.assertEqual((turn["answer"], turn["quote"]), ("答案[1]", "🌙"))
        self.assertEqual(turn["sources"], [
            dict(chapter=0, sentence=0, title="第一章", text="河🌙边。未读内容。"),
            dict(chapter=0, sentence=1, title="第一章", text="未读内容。"),
            dict(chapter=1, sentence=0, title="后文标题", text="结局秘密。"),
        ])
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.calls[-1][1]["tools"], [{"type": "deepseek_web_search"}])
        initial = json.dumps(self.calls[0], ensure_ascii=False)
        self.assertIn("🌙", initial)
        for unrequested in ("河🌙边", "未读内容", "后文标题", "结局秘密"):
            self.assertNotIn(unrequested, initial)
        sent = json.dumps(self.calls, ensure_ascii=False)
        for private in ("错误的索引摘要", "do-not-send.txt", "secret-", self.book["id"]):
            self.assertNotIn(private, sent)
        self.assertEqual(self.send(passage={**passage, "quote": "伪造"}).status_code, 400)
        self.assertEqual(self.send(passage={**passage, "last": 1}).status_code, 400)
        self.assertEqual(self.send(sentence=5).status_code, 400)
        self.assertEqual(self.send(content_revision="stale").status_code, 409)
        self.assertEqual(len(self.calls), 3)

    def test_general_question_sends_no_text_and_will_not_silently_expand_old_permissions(self):
        self.assertEqual(self.send(scope="read").status_code, 409)
        self.assertFalse(self.calls)
        self.responses.append(Stream("根据已有知识回答"))
        chat = self.events(question="这本书的写作背景是什么？")[-1]["chat"]
        self.assertEqual(len(self.calls), 1)
        body = self.calls[0][1]
        self.assertEqual(body["tool_choice"], "auto")
        self.assertEqual([t for t in body["tools"] if t["type"] != "function"], [{"type": "deepseek_web_search"}])
        self.assertEqual({tool["function"]["name"] for tool in body["tools"] if tool["type"] == "function"},
                         {"read_book", "list_chapters", "search_book"})
        self.assertFalse(chat["turns"][0]["sources"])
        initial = json.dumps(body["messages"], ensure_ascii=False)
        for private in ("河🌙边", "未读内容", "后文标题", "结局秘密"):
            self.assertNotIn(private, initial)

    def test_rewind_preserves_history_but_does_not_resend_tool_output_or_allow_path_access(self):
        self.responses.extend([Stream("已读解释"), Stream("后面解释"),
                               tools(("read_book", {"chapter": 2, "sentence": 1})), Stream("全书解释"),
                               tools(("read_book", {"chapter": 1, "sentence": 1, "path": "/etc"}),
                                     ("read_book", {"chapter": 0, "sentence": 0})), Stream("继续")])
        chat = self.events()[-1]["chat"]
        for params in (dict(sentence=1), dict(chapter=1), dict(chapter=0)):
            chat = self.events(chat_id=chat["id"], revision=chat["revision"], **params)[-1]["chat"]
        self.assertIn("结局秘密", json.dumps(self.calls[3], ensure_ascii=False))
        last = json.dumps(self.calls[-1], ensure_ascii=False)
        self.assertIn("已读解释", last)
        self.assertIn("后面解释", last)
        self.assertIn("全书解释", last)
        self.assertNotIn("结局秘密", last)
        self.assertFalse(chat["turns"][-1]["sources"])

    def test_long_latest_exchange_retains_followup_context_within_budget(self):
        from reader_chat_context import BookContext, HISTORY_CHARS
        context = BookContext(self.b, self.book, dict(content_revision="r1", chapter=0, sentence=0))
        turn = dict(stopped=False, content_revision="r1", question="请解释选文", quote="选文" * 1000,
                    answer="第一点" + "细节。\n" * 1100 + "结论")
        history = [{**turn, "question": "更早的问题"}, turn,
                   {**turn, "question": "旧版", "content_revision": "old"},
                   {**turn, "question": "已停止", "stopped": True}]
        data = json.loads(context.messages("再说说第一点", history)[1]["content"])
        recent = data["历史问答"]
        self.assertEqual([row["问题"] for row in recent], [turn["question"]])
        self.assertEqual(recent[0]["选文"], turn["quote"])
        self.assertTrue(recent[0]["回答"].startswith("第一点"))
        self.assertTrue(recent[0]["回答"].endswith("结论"))
        self.assertIn("已截断", recent[0]["回答"])
        self.assertLessEqual(len(json.dumps(recent, ensure_ascii=False, separators=(",", ":"))), HISTORY_CHARS)

    def test_server_side_search_progress_citations_and_book_tools_share_one_question(self):
        self.cfg["deepseek"]["model"] = "deepseek-v4-pro"
        started = {"id": "srvtoolu_test", "index": 0, "type": "deepseek_web_search", "kind": "search",
                   "action": {"type": "search", "queries": ["private query"]}}
        finished = {**started, "status": "completed",
                    "sources": [{"url": "https://unused.example.com/", "snippet": "not a citation"}]}
        steps = [{"index": 0, "calls": [finished]}]
        def cite(url, title=None):
            return {"type": "url_citation", "url_citation": {"title": title, "url": url,
                                                             "start_index": 0, "end_index": 2}}
        url = "https://example.org/paper"
        annotations = [cite(url, "论文"), cite(url), cite("javascript:alert(0)"), cite("https://user:p@foo/"),
                       cite("https://second.example.org/x"), cite("https://[invalid/")]
        self.responses.extend([
            Stream({"reasoning_content": "earlier-step"},
                   {"delta": {}, "server_tool_event": {"type": "step_reasoning_done", "step": 0}},
                   {"delta": {}, "server_tool_event": {"type": "call_started", "step": 0, "call": started}},
                   {"delta": {}, "server_tool_event": {"type": "call_completed", "step": 0, "call": finished}},
                   {"reasoning_content": "private-"}, {"reasoning_content": "continuation"},
                   {"delta": {"server_tool_calls": steps, "tool_calls": [
                       {"id": "local", "index": 0, "function": {"name": "read_book",
                        "arguments": '{"chapter":1,"sentence":1}'}}]}, "finish_reason": "tool_calls"}),
            Stream("参考[1]", {"delta": {"annotations": annotations}, "finish_reason": "stop"}),
            Stream("继续回答")])
        events = self.events()
        self.assertTrue(any("联网搜索" in event.get("text", "") for event in events))
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.calls[0][0], "https://api.deepseek.com/chat/completions")
        self.assertEqual(self.calls[0][1]["model"], "deepseek-flash")
        self.assertEqual(self.calls[0][1]["thinking"], {"type": "enabled"})
        self.assertEqual(self.calls[0][1]["reasoning_effort"], "low")
        self.assertEqual(self.cfg["deepseek"]["model"], "deepseek-v4-pro")
        self.assertEqual(self.calls[1][1]["messages"][-2]["server_tool_calls"], steps)
        self.assertEqual(self.calls[1][1]["messages"][-2]["reasoning_content"], "private-continuation")
        self.assertNotIn("private-continuation", repr(events))
        self.assertEqual(self.calls[1][1]["messages"][-1]["tool_call_id"], "local")
        chat = events[-1]["chat"]
        turn = chat["turns"][0]
        self.assertEqual(turn["web"], {"status": "completed", "citations": [
            {"url": url, "title": "论文"}, {"url": "https://second.example.org/x", "title": "second.example.org"}]})
        self.assertTrue(turn["sources"])
        self.assertEqual(self.client.get(self.base + "/" + chat["id"]).json["chat"], chat)
        for private in ("private query", "not a citation", "unused.example.com", "javascript:", "user:p"):
            self.assertNotIn(private, repr(events))
        self.events(chat_id=chat["id"], revision=chat["revision"])
        self.assertNotIn("private query", repr(self.calls[-1]))
        self.assertNotIn("reasoning_content", repr(self.calls[-1]))
        self.assertIn("参考[1]", repr(self.calls[-1]))
        self.assertNotIn("not a citation", repr(self.calls[-1]))

    def test_search_failure_is_explicit_and_does_not_retry(self):
        failed = {"type": "deepseek_web_search", "kind": "search", "status": "failed", "error": {"code": "timeout"}}
        self.responses.append(Stream("未能搜索", {"delta": {"server_tool_calls": [{"calls": [failed]}]},
                                                "finish_reason": "stop"}))
        turn = self.events()[-1]["chat"]["turns"][0]
        self.assertEqual(turn["web"], {"status": "failed", "citations": []})
        self.assertEqual(len(self.calls), 1)

    def test_deepseek_only_no_retry_rename_conflict_and_no_keys(self):
        self.assertEqual(self.client.get(self.base).json["provider"], "deepseek")
        self.responses.append(Stream("private error", status=401))
        self.assertEqual(self.events()[-1]["type"], "error")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.client.get(self.base).json["chats"], [])
        self.assertEqual(self.send(provider="mimo").status_code, 409)
        self.responses.append(Stream("你好"))
        chat = self.events(sentence=-1)[-1]["chat"]
        self.cfg["deepseek"]["api_key"] = ""
        self.assertTrue(self.cfg["reader_tts"]["api_key"])
        self.assertEqual(self.send().status_code, 409)
        url = self.base + "/" + chat["id"]
        self.assertFalse(self.client.get(self.base).json["provider"])
        self.assertEqual(self.client.get(url).json["chat"], chat)
        self.assertEqual(self.send(provider="mimo").status_code, 409)
        data = {"title": "自定义标题", "revision": chat["revision"]}
        self.assertEqual(self.client.patch(url, json=data, headers={"X-CSRF-Token": "wrong"}).status_code, 403)
        changed = self.client.patch(url, json=data).json["chat"]
        self.assertEqual(changed["title"], data["title"])
        self.assertEqual(self.client.delete(url, json=data).status_code, 409)
        self.assertTrue(self.client.delete(url, json={"revision": changed["revision"]}).json["ok"])
        self.assertFalse(self.client.get(self.base).json["chats"])
        self.assertEqual(len(self.calls), 2)

    def test_stop_partial_disconnect_and_no_duplicate_billing(self):
        request_id = uuid.uuid4().hex
        first = Stream("部分", "剩余")
        self.responses.extend([first, Stream("截断", complete=False)])
        response = self.send(request_id=request_id)
        self.assertEqual(self.send().status_code, 409)
        for raw in response.response:
            if json.loads(raw)["type"] == "delta":
                self.client.post(self.base + "/stop", json={"request_id": request_id})
                break
        turn = json.loads(response.data.splitlines()[-1])["chat"]["turns"][0]
        self.assertTrue(first.closed)
        self.assertTrue(turn["stopped"])
        self.assertEqual(turn["answer"], "部分")
        self.assertEqual(self.send(request_id=request_id).status_code, 409)
        self.assertEqual(self.events()[-1]["type"], "error")
        before_call = uuid.uuid4().hex
        canceled = self.send(request_id=before_call)
        self.client.post(self.base + "/stop", json={"request_id": before_call})
        self.assertEqual(json.loads(canceled.data.splitlines()[-1])["type"], "stopped")
        pending = self.send()
        pending.close()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(len(self.client.get(self.base).json["chats"]), 1)
        early = uuid.uuid4().hex
        self.client.post(self.base + "/stop", json={"request_id": early})
        self.assertEqual(self.send(request_id=early).status_code, 409)
        self.responses.append(Stream("正常"))
        self.assertEqual(self.events()[-1]["type"], "done")

    def test_epub_generated_heading_only_sent_on_request_and_no_cache_writes(self):
        from reader_chat_context import BookContext
        directory = self.b.book_dir(self.book["id"])
        source = directory / "sample.epub"
        with zipfile.ZipFile(source, "w") as z:
            z.writestr("META-INF/container.xml", '<container><rootfile full-path="book.opf"/></container>')
            z.writestr("book.opf", '<package><manifest><item id="a" href="one.htm" media-type="text/html"/>'
                       '</manifest><spine><itemref idref="a"/></spine></package>')
            z.writestr("one.htm", "<body><h2>第一章</h2><p>此处出现检索关键词。这里是后半段秘密。</p></body>")
        parsed = self.b.parse_book_file(source, source.name)
        book = {**self.book, "format": "epub", "stored_name": source.name, "chapters": parsed["chapters"]}
        self.b.write_book_record(book)
        previous = (directory / "book.json").read_bytes()
        data = dict(content_revision="r1", chapter=0, sentence=1)
        context = BookContext(self.b, book, data)
        self.assertNotIn("秘密", repr(context.messages("请解读", [])))
        result = context.call("search_book", {"keyword": "检索关键词"})
        self.assertIn("此处出现", result)
        self.assertIn("秘密", result)
        self.assertEqual((directory / "book.json").read_bytes(), previous)
        self.assertFalse((directory / "chapters").exists())

    def test_missing_index_and_distant_chapters(self):
        from reader_chat_context import BookContext
        chapters = [{"index": i, "title": str(i), "text": f"测试{i}。"} for i in range(30)]
        data = dict(content_revision="r1", chapter=0, sentence=0)
        context = BookContext(self.b, {**self.book, "chapters": chapters}, data)
        self.assertIn("测试29", context.call("search_book", {"keyword": "测试29"}))
        self.assertEqual(set(context.sentences), {0, 29})
        epub = BookContext(self.b, {**self.book, "format": "epub", "chapters": chapters}, data)
        self.assertIn("部分", epub.call("search_book", {"keyword": "测试29"}))
        self.assertIn("测试29", epub.call("read_book", {"chapter": 30, "sentence": 1}))
        self.assertFalse((self.b.book_dir(self.book["id"]) / "search.sqlite3").exists())

    def test_damaged_index_falls_back_to_text_without_writing_and_uses_reader_titles(self):
        from reader_chat_context import BookContext
        directory = self.b.book_dir(self.book["id"])
        index = directory / "search.sqlite3"
        with sqlite3.connect(index) as db:
            db.execute("CREATE TABLE metadata(revision, mode)")
            db.execute("INSERT INTO metadata VALUES (?, 'plain')", (self.b.reader_search.index_revision(directory),))
            db.execute("CREATE TABLE passages(id, chapter, title, text, folded, positions)")
            db.execute("INSERT INTO passages VALUES (1, 0, 'Cover', '河', '河', 'null')")
        db.close()
        self.assertTrue(self.b.reader_search.ready(directory))
        before = index.read_bytes()
        self.book["chapters"][0]["title"] = "Cover"
        context = BookContext(self.b, self.book, dict(content_revision="r1", chapter=0, sentence=0))
        self.assertEqual(json.loads(context.call("list_chapters", {"start": 1}))["1"], "封面")
        for damage in ("positions", "revision"):
            with self.subTest(damage=damage):
                if damage == "revision":
                    (directory / "search-revision").write_bytes(b"\xff")
                source = json.loads(context.call("search_book", {"keyword": "河"}))["片段"][0]
                self.assertEqual(source["title"], "封面")
                self.assertIn("河🌙边", source["text"])
                self.assertEqual(index.read_bytes(), before)

    def test_excerpt_keeps_spacing_and_finds_words_split_across_reader_sentences(self):
        from reader_chat_context import BookContext
        text = "前文。\n" + "首" * 218 + "四海之内皆兄弟。\nSome words. More words.\nNext line."
        book = {**self.book, "chapters": [{"index": 0, "title": "开篇", "text": text}]}
        passage = dict(chapter=0, sentence=3, start=5, last=4, end=4, quote="words.More")
        context = BookContext(self.b, book, dict(content_revision="r1", chapter=0, sentence=3, passage=passage))
        self.assertEqual(context.quote, "words.More")
        matches = json.loads(context.call("search_book", {"keyword": "四海之内"}))["片段"]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["sentence"], 2)
        self.assertEqual(matches[0]["text"], text.split("\n", 1)[1])
        self.assertEqual(context.sources[0]["sentence"], 1)
        excerpt = json.loads(context.call("read_book", {"chapter": 1, "sentence": 5}))
        self.assertEqual(excerpt["text"], "More words.\nNext line.")

    def test_credential_change_during_lookup_cancels_next_request(self):
        self.responses.append(tools(("read_book", {"chapter": 1, "sentence": 1})))
        response = self.send()
        for raw in response.response:
            if "查阅" in json.loads(raw).get("text", ""):
                self.cfg["deepseek"]["api_key"] = ""
                break
        self.assertEqual(json.loads(response.data.splitlines()[-1])["status"], 409)
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(self.client.get(self.base).json["chats"])

    def test_signout_during_lookup_cancels_next_request_and_save(self):
        self.responses.append(tools(("read_book", {"chapter": 1, "sentence": 1})))
        response = self.send()
        for raw in response.response:
            if "查阅" in json.loads(raw).get("text", ""):
                self.assertTrue(self.client.post("/logout").json["ok"])
                break
        self.assertEqual(self.client.get(self.base).status_code, 401)
        self.assertEqual(json.loads(response.data.splitlines()[-1])["status"], 401)
        self.assertEqual(len(self.calls), 1)
        self.assertFalse((self.b.book_dir(self.book["id"]) / "chats.json").exists())

    def test_edition_changes_during_retrieval_cancel_next_call_and_persistence(self):
        self.responses.append(tools(("read_book", {"chapter": 1, "sentence": 1})))
        response = self.send()
        for raw in response.response:
            if "查阅" in json.loads(raw).get("text", ""):
                self.b.write_book_record({**self.book, "content_revision": "new"})
                break
        self.assertEqual(json.loads(response.data.splitlines()[-1])["status"], 409)
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(self.client.get(self.base).json["chats"])


if __name__ == "__main__":
    unittest.main()
