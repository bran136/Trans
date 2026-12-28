"""Isolated conversation storage, stale requests and selective archive restores."""
import json
import os
import shutil
import unittest
from unittest.mock import patch

from app_fixture import isolated_app


class ChatStoreTests(unittest.TestCase):
    def setUp(self):
        self.b = self.enterContext(isolated_app())
        import reader_chat_store
        self.store = reader_chat_store
        self.enterContext(patch.object(self.b, "schedule_tts_cache_stats_refresh"))
        self.enterContext(patch.object(self.b, "invalidate_tts_cache_stats"))
        self.backups = self.b.app.extensions["reading_backups"]
        self.identity = "2" * 32
        self.book = {"id": self.identity, "title": "测试书籍", "format": "txt", "stored_name": "source.txt",
                     "content_revision": "edition-one", "updated_at": 1,
                     "chapters": [{"index": 0, "title": "第一章", "text": "第一句。第二句。"}],
                     "progress": {"chapter": 0, "sentence": 1}}
        self.b.write_book_record(self.book)
        self.b.upsert_book_index(self.book)
        self.directory = self.b.book_dir(self.identity)
        (self.directory / "source.txt").write_text("第一句。第二句。")
        self.path = self.directory / "chats.json"
        self.turn = dict(question="这句话是什么意思？", answer="私密回答", provider="deepseek", scope="read",
                         chapter=0, sentence=1, content_revision="edition-one", created_at=100, stopped=False,
                         sources=[dict(chapter=0, sentence=0, title="第一章", text="第一句。")])

    def begin(self, chat=None):
        return self.store.begin_turn(self.identity, chat and chat["id"], chat and chat["revision"],
                                     self.book["content_revision"])[0]

    def archive(self, *items):
        job = self.backups.new("selected")
        self.backups.export(job, {self.identity: list(items)})
        self.backups.preview(job)
        return job

    def restore(self, job, *items):
        self.backups.restore(job, self.identity, job["books"][0]["token"], True, list(items))

    def test_optimistic_writes_are_scoped_to_each_chat_and_book(self):
        first, other = self.begin(), self.begin()
        self.assertEqual(self.store.list_chats(self.identity), [])
        self.assertFalse(self.path.exists())
        chat = self.store.finish_turn(first, self.turn)
        self.assertEqual(chat["title"], self.turn["question"])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        pending = self.begin(chat)
        second = self.store.finish_turn(other, {**self.turn, "sentence": -1, "sources": [], "stopped": True})
        self.store.check_turn(pending)
        updated = self.store.finish_turn(pending, self.turn)
        summary = self.store.list_chats(self.identity)
        self.assertEqual([s["count"] for s in summary], [2, 1])
        self.assertNotIn("turns", summary[0])
        with self.assertRaises(self.store.ChatConflict):
            self.store.finish_turn(pending, self.turn)
        stale = self.begin(updated)
        renamed = self.store.rename_chat(self.identity, chat["id"], updated["revision"], "自定义")
        with self.assertRaises(self.store.ChatConflict):
            self.store.check_turn(stale)
        with self.assertRaises(self.store.ChatConflict):
            self.store.delete_chat(self.identity, chat["id"], updated["revision"])
        pending = self.begin(renamed)
        self.store.delete_chat(self.identity, chat["id"], renamed["revision"])
        with self.assertRaises(self.store.ChatConflict):
            self.store.finish_turn(pending, self.turn)
        self.store.delete_chat(self.identity, second["id"], second["revision"])
        self.assertFalse(self.path.exists())
        pending = self.begin()
        shutil.rmtree(self.directory)
        with self.assertRaises(FileNotFoundError):
            self.store.finish_turn(pending, self.turn)
        self.assertFalse(self.directory.exists())

    def test_chat_only_restore_preserves_indexes_and_invalidates_old_and_new_requests(self):
        legacy = self.store.finish_turn(self.begin(), {**self.turn, "provider": "mimo"})
        web = {"status": "completed", "citations": [{"title": "标题", "url": "https://example.org/paper"}]}
        chat = self.store.finish_turn(self.begin(legacy), {**self.turn, "web": web, "asked_at": 75.5})
        with self.assertRaisesRegex(ValueError, "消息无效"):
            self.store.finish_turn(self.begin(chat), {**self.turn, "asked_at": "invalid"})
        with self.assertRaisesRegex(ValueError, "联网搜索引用"):
            self.store.finish_turn(self.begin(chat), {**self.turn, "web": {**web, "citations": [
                {"title": "无效地址", "url": "javascript:alert(1)"}]}})
        (self.directory / "search.sqlite3").write_bytes(b"index")
        (self.directory / "tts_sentence_counts.json").write_bytes(b"{}")
        self.b.write_book_progress(self.b.read_book_summary(self.identity))
        self.assertTrue(self.backups.catalog()[0]["has_chats"])
        archive = self.archive("chats")
        public = self.backups.public(archive)
        self.assertNotIn(self.turn["answer"], json.dumps(public, ensure_ascii=False))
        self.assertEqual(public["books"][0]["chat_count"], 1)
        self.assertTrue(public["contents"][0]["has_chats"])
        self.assertFalse(any(name.endswith("book.json") for name in archive["manifest"]["files"]))
        current = self.store.rename_chat(self.identity, chat["id"], chat["revision"], "新标题")
        with self.assertRaisesRegex(ValueError, "刷新对比"):
            self.restore(archive, "chats")
        pending, first = self.begin(current), self.begin()
        self.backups.compare(archive)
        def files():
            return {p.name: (p.stat().st_ino, p.read_bytes()) for p in self.directory.iterdir() if p != self.path}
        original = files()
        # A check after preview must not block restore. Only the report should disappear.
        self.b.app.testing = True
        with patch.object(self.b, "require_auth", return_value=True):
            client = self.b.app.test_client()
            self.assertEqual(client.get(f"/api/books/{self.identity}/health?detail=1").status_code, 200)
            self.assertIn(self.identity, client.get("/api/books?health=1").json["health"])
        self.restore(archive, "chats")
        self.assertEqual(files(), original)
        self.b.invalidate_tts_cache_stats.assert_not_called()
        restored = self.store.get_chat(self.identity, chat["id"])
        self.assertEqual(restored["turns"], chat["turns"])
        self.assertEqual(restored["title"], chat["title"])
        self.assertNotEqual(restored["revision"], chat["revision"])
        self.store.delete_chat(self.identity, restored["id"], restored["revision"])
        for ticket in (pending, first):
            with self.assertRaises(self.store.ChatConflict):
                self.store.check_turn(ticket)

    def test_incompatible_archive_is_visible_but_excluded_from_model_context(self):
        from reader_chat_context import BookContext
        # Older books may have no edition identifier. Verify both the source
        # and the chapter layout before treating old turns as current.
        self.book["content_revision"] = ""
        self.b.write_book_record(self.book)
        chat = self.store.finish_turn(self.begin(), {**self.turn, "content_revision": ""})
        archive = self.archive("chats")
        for change in ("layout", "source"):
            with self.subTest(change):
                self.book["chapters"][0]["title"] = "新目录" if change == "layout" else "第一章"
                if change == "source":
                    (self.directory / "source.txt").write_text("不同原文")
                self.b.write_book_record(self.book)
                self.backups.compare(archive)
                self.assertFalse(archive["books"][0]["compatible"])
                self.restore(archive, "chats")
                restored = self.store.get_chat(self.identity, chat["id"])
                first = restored["turns"][0]
                self.assertEqual(first["sources"], self.turn["sources"])
                self.assertNotEqual(first["content_revision"], "")
                context = BookContext(self.b, self.book, {"content_revision": "", "chapter": 0,
                                                          "sentence": 0, "scope": "all"})
                messages = context.messages("新问题", restored["turns"])
                self.assertNotIn(self.turn["answer"], repr(messages))
                self.assertNotIn(self.turn["question"], repr(messages))

    def test_full_legacy_archive_has_room_to_rebind_edition_ids(self):
        self.book["content_revision"] = ""
        self.b.write_book_record(self.book)
        chat = self.store.finish_turn(self.begin(), {**self.turn, "content_revision": ""})
        size = self.path.stat().st_size
        with patch.object(self.store, "MAX_CONTENT_BYTES", size):
            archive = self.archive("source", "reading", "chats")
            self.restore(archive, "source", "reading", "chats")
            self.assertEqual(self.path.stat().st_size, size + 32)
            revision = self.b.read_book_summary(self.identity)["content_revision"]
            restored = self.store.get_chat(self.identity, chat["id"])
            self.assertEqual(restored["turns"][0]["content_revision"], revision)
            self.restore(self.archive("chats"), "chats")
            original = self.path.read_bytes()
            data = json.loads(original)
            data["chats"][0]["turns"][0]["answer"] += "x"
            with self.assertRaisesRegex(ValueError, "超过"):
                self.store.decode(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode(),
                                  self.identity)
            with self.assertRaisesRegex(ValueError, "超过"):
                self.store._write(self.path, data)
            self.assertEqual(self.path.read_bytes(), original)

    def test_reparse_and_unselected_or_selected_restores_keep_old_quotes(self):
        chat = self.store.finish_turn(self.begin(), self.turn)
        pending = self.begin(chat)
        self.book["content_revision"] = "edition-two"
        self.b.write_book_record(self.book)
        with self.assertRaises(self.store.ChatConflict):
            self.store.finish_turn(pending, self.turn)
        chat = self.store.finish_turn(self.begin(chat), {**self.turn, "content_revision": "edition-two"})
        old = self.archive("source", "reading")
        self.assertFalse(self.backups.public(old)["books"][0]["has_chats"])
        complete = self.archive("source", "reading", "chats")
        self.restore(old, "reading")
        def check():
            revision = self.b.read_book_summary(self.identity)["content_revision"]
            turns = self.store.get_chat(self.identity, chat["id"])["turns"]
            self.assertEqual(turns[0], self.turn)
            self.assertEqual(turns[1], {**self.turn, "content_revision": revision})
            self.assertNotEqual(revision, "edition-two")
        check()
        shutil.rmtree(self.directory)
        self.backups.compare(complete)
        with self.assertRaisesRegex(ValueError, "原书"):
            self.restore(complete, "chats")
        self.restore(complete, "source", "reading", "chats")
        check()

    def test_bad_data_and_failure_mid_restore_cannot_erase_local_records(self):
        chat = self.store.finish_turn(self.begin(), self.turn)
        archive = self.archive("source", "reading", "chats")
        self.store.rename_chat(self.identity, chat["id"], chat["revision"], "保留这个标题")
        self.backups.compare(archive)
        original = self.path.read_bytes()
        replace = os.replace
        def fail_swap(src, dest):
            if dest == self.directory and src.name == self.identity:
                raise OSError("interrupted")
            replace(src, dest)
        with patch("reader_backup.os.replace", side_effect=fail_swap), self.assertRaisesRegex(OSError, "interrupted"):
            self.restore(archive, "reading", "chats")
        self.assertEqual(self.path.read_bytes(), original)
        damaged = json.loads(original)
        damaged["chats"][0]["turns"][0]["sources"][0]["text"] = "x" * 1201
        self.b.write_json_atomic(self.path, damaged)
        import reader_health
        rows, _, _ = reader_health.inspect(self.b, self.identity, True)
        self.assertTrue(any(row["label"] == "AI 对话" and row["problem"] and not row["fix"] for row in rows))
        with self.assertRaisesRegex(ValueError, "引用无效"):
            self.begin()
        with self.assertRaisesRegex(ValueError, "引用无效"):
            self.archive("chats")
        self.assertEqual(json.loads(self.path.read_bytes()), damaged)
        self.backups.compare(archive)
        self.restore(archive, "reading")
        self.assertEqual(json.loads(self.path.read_bytes()), damaged)
