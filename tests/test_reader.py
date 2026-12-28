"""Protect shared book, audio cache and progress behavior across the reader modules."""

import os
import unittest
from unittest.mock import patch

from app_fixture import isolated_app


class ReaderDataTests(unittest.TestCase):
    def setUp(self):
        self.backend = self.enterContext(isolated_app())
        self.book = {
            "id": "1" * 32, "title": "测试书籍", "format": "txt",
            "content_revision": "revision-1", "updated_at": 1,
            "chapters": [{"title": "第一章", "text": "第一句。第二句。"}],
            "progress": {"chapter": 0, "sentence": 0},
        }
        self.backend.write_book_record(self.book)

    def test_progress_write_does_not_rewrite_book(self):
        path = self.backend.book_record_path(self.book["id"])
        before = path.read_bytes()
        before_stat = path.stat()
        summary = self.backend.read_book_summary(self.book["id"])
        summary["progress"] = {"chapter": 0, "sentence": 1, "percent": 50}
        summary["updated_at"] = 2
        self.backend.write_book_progress(summary)
        self.assertEqual(self.backend.read_book_record(self.book["id"])["progress"], summary["progress"])
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual((path.stat().st_ino, path.stat().st_mtime_ns),
                         (before_stat.st_ino, before_stat.st_mtime_ns))

    def test_reparsed_book_does_not_apply_old_progress(self):
        summary = self.backend.read_book_summary(self.book["id"])
        summary["progress"] = {"chapter": 0, "sentence": 1}
        self.backend.write_book_progress(summary)
        self.book["content_revision"] = "revision-2"
        self.book["chapters"][0]["text"] = "重新解析后的正文。"
        self.backend.write_book_record(self.book)
        loaded = self.backend.read_book_record(self.book["id"])
        self.assertEqual(loaded["progress"], {"chapter": 0, "sentence": 0})
        self.assertEqual(loaded["chapters"][0]["text"], "重新解析后的正文。")

    def test_late_epub_parse_cannot_rewrite_restored_book(self):
        self.book.update(format="epub", stored_name="source.epub", chapters=[{"title": "原章节", "href": "chapter.xhtml"}])
        self.backend.write_book_record(self.book)
        old = self.backend.read_book_record(self.book["id"])
        def parse(*args):
            self.book.update(content_revision="restored", chapters=[{"title": "恢复后的章节", "href": "new.xhtml"}])
            self.backend.write_book_record(self.book)
            return {"text": "旧内容。", "images": [], "blocks": []}
        with patch.object(self.backend, "parse_epub_chapter_content", side_effect=parse):
            with self.assertRaisesRegex(ValueError, "书籍已更新"):
                self.backend.ensure_chapter_text(old, 0)
        self.assertEqual(self.backend.read_book_record(self.book["id"])["chapters"][0]["title"], "恢复后的章节")
        self.assertFalse(self.backend.book_chapter_cache_path(self.book["id"], 0).exists())

    def test_mutating_a_read_result_does_not_change_cached_book(self):
        loaded = self.backend.read_book_record(self.book["id"])
        loaded["chapters"][0]["text"] = "调用者修改的内容"
        loaded["progress"]["sentence"] = 1
        again = self.backend.read_book_record(self.book["id"])
        self.assertEqual(again["chapters"], self.book["chapters"])
        self.assertEqual(again["progress"], self.book["progress"])

    def test_statistics_get_never_starts_a_scan_even_without_a_snapshot(self):
        with self.backend.app.test_request_context(), \
                patch.object(self.backend, "require_auth", return_value=True), \
                patch.object(self.backend, "schedule_tts_cache_stats_refresh") as schedule, \
                patch.object(self.backend.audio_stats, "schedule_tts_cache_stats_refresh") as scan:
            for _ in range(2):
                response = self.backend.app.view_functions["api_reader_audio_statistics"]()
                self.assertFalse(response.get_json()["ready"])
            schedule.assert_not_called()
            scan.assert_not_called()

    def test_unreadable_indexes_do_not_block_shelf_or_offline_status(self):
        b = self.backend
        book_id = self.book["id"]
        settings = b.load_config()["reader_tts"]
        original = b.book_record_path(book_id).read_bytes()
        with patch.object(b, "schedule_tts_cache_stats_refresh"), \
                patch.object(b.audio_stats, "schedule_tts_cache_stats_refresh") as scan:
            status = b.offline_audio.tts_offline_book_status
            expected, _ = status(self.book, settings)
            snapshot, = b.book_dir(book_id).glob("tts_offline_status_*.json")
            for path in (b.READER_INDEX_FILE, b.book_tts_sentence_index_path(book_id),
                         snapshot, b.READER_DIR / "tts_cache_stats.json"):
                path.write_bytes(b"\xff")
            self.assertEqual([item["id"] for item in b.load_book_index_or_rebuild()], [book_id])
            self.assertEqual(status(self.book, settings)[0], expected)
            self.assertTrue(status(self.book, settings)[1]["snapshot_hit"])
            b.audio_stats.load_tts_cache_stats_snapshot()
            scan.assert_not_called()
        self.assertEqual(b.book_record_path(book_id).read_bytes(), original)

    def test_playback_and_offline_manifest_reuse_the_same_cached_sentence(self):
        b = self.backend
        config = b.load_config()
        settings = config["reader_tts"]
        settings.update(enabled=True, api_key="sk-test-only", cache_enabled=True)
        self.book["chapters"][0]["text"] = "只有一句。"
        b.write_book_record(self.book)
        chapter = b.tts_offline_chapter_data(self.book, 0, settings)
        sentence, = chapter["sentences"]
        path = b.tts_cache_path(sentence["cache_key"], "m4a")
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"cached-audio")
        b.save_tts_offline_ref(self.book["id"], chapter, sentence, b.tts_offline_profile_key(settings),
                               "m4a", path.stat().st_size)
        payload = {"book_id": self.book["id"], "chapter_index": 0, "sentence_index": 0}
        with b.app.test_request_context(method="POST", json=payload), \
                patch.object(b, "load_config", return_value=config), \
                patch.object(b, "require_auth", return_value=True), \
                patch.object(b.audio_cache, "maybe_prune_tts_pack_cache"), \
                patch.object(b.synthesis, "request_mimo_tts", side_effect=AssertionError("cache miss")), \
                patch("reader_synthesis.tts_audio_duration", return_value=6.0) as duration:
            play = b.app.view_functions["api_reader_tts_pack"]
            online = play().get_json()
            self.assertEqual(play().get_json(), online)
            duration.assert_called_once_with(path)
            offline = b.app.view_functions["api_book_tts_offline_manifest"](self.book["id"], 0).get_json()
            entry, = offline["entries"]
            self.assertEqual(entry["pack_key"], online["pack_key"])
            self.assertEqual(entry["segments"], online["segments"])

            # Exercise the response hooks too. Byte offsets in both sources
            # refer to the original M4A, even when the client accepts gzip.
            b.app.testing = True
            client = b.app.test_client()
            for url in (online["url"], entry["url"]):
                with client.get(url, headers={"Accept-Encoding": "gzip", "Range": "bytes=2-6"}) as chunk:
                    self.assertEqual((chunk.status_code, chunk.data), (206, b"cached-audio"[2:7]))
                    self.assertEqual(chunk.headers["Content-Range"], "bytes 2-6/12")
                    self.assertNotIn("Content-Encoding", chunk.headers)
                    self.assertTrue(chunk.cache_control.private and chunk.cache_control.no_store)

            # A second book can stream the same sentence without pinning it.
            # Delete the first book between publishing the second URL and fetching it.
            peer = "2" * 32
            b.write_book_record({**self.book, "id": peer})
            os.utime(path, (1, 1))
            with b.app.test_request_context(method="POST", json={**payload, "book_id": peer}):
                other = play().get_json()
            self.assertNotEqual(other["pack_key"], online["pack_key"])
            with patch.object(b, "invalidate_tts_cache_stats"):
                b.delete_tts_offline_refs(self.book["id"], delete_files=True)
            with b.app.test_request_context():
                response = b.app.make_response(b.app.view_functions["api_reader_tts_pack_audio"](other["pack_key"]))
                self.addCleanup(response.close)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(b"".join(response.response), b"cached-audio")

    def test_book_deletion_keeps_audio_pinned_during_pack_cleanup(self):
        b = self.backend
        settings = b.load_config()["reader_tts"]
        profile = b.tts_offline_profile_key(settings)
        chapter = b.tts_offline_chapter_data(self.book, 0, settings)
        shared, private = chapter["sentences"]
        paths = [b.tts_cache_path(s["cache_key"], "m4a") for s in (shared, private)]
        paths[0].parent.mkdir(exist_ok=True)
        for sentence, path in zip((shared, private), paths):
            path.write_bytes(b"audio")
            os.utime(path, (1, 1))  # Outside the grace period for active playback.
            b.save_tts_offline_ref(self.book["id"], chapter, sentence, profile, "m4a", 5)

        def start_other_download(*args):
            # Another book can pin the same sentence before writing its size.
            b.save_tts_offline_ref("2" * 32, chapter, shared, profile, "m4a")
            return {"entries": 0, "size_bytes": 0}

        with patch.object(b, "invalidate_tts_cache_stats"), \
                patch.object(b.audio_cache, "delete_unpinned_tts_pack_files", side_effect=start_other_download):
            result = b.delete_tts_offline_refs(self.book["id"], delete_files=True)
        self.assertTrue(paths[0].is_file())
        self.assertFalse(paths[1].exists())
        self.assertEqual(result["removed_size_bytes"], 5)

    def test_audio_update_builds_missing_shared_counts_once_and_empty_cache_is_zero(self):
        import copy
        settings = self.backend.load_config()["reader_tts"]
        book_id = self.book["id"]
        empty = {"content_revision": "revision-1", "chapter_count": 1,
                 "chapter_sentences": None, "source_stamp": None,
                 "_files": {"temporary": {}, "fixed": {}},
                 "_chapters": {}, "_coverage_unknown": False}
        with patch.object(self.backend, "schedule_tts_cache_stats_refresh") as schedule:
            result = self.backend.audio_stats.finish_book_audio_statistics({book_id: copy.deepcopy(empty)}, "p", settings)["books"][book_id]
            self.assertEqual(result["temporary"]["coverage_percent"], 0)
            self.assertEqual(result["fixed"]["coverage_percent"], 0)
            self.assertEqual(result["coverage_percent"], 0)
            self.assertFalse(self.backend.book_tts_sentence_index_path(book_id).exists())
            cached = copy.deepcopy(empty)
            cached["_files"]["temporary"] = {"p:audio": 100}
            cached["_chapters"] = {"0": {"hash": {"temporary": {0}, "fixed": set()}}}
            after = self.backend.audio_stats.finish_book_audio_statistics({book_id: copy.deepcopy(cached)}, "p", settings)["books"][book_id]
            self.assertTrue(after["coverage_verified"])
            self.assertGreater(after["total_sentences"], 0)
            self.assertEqual(after["temporary"]["coverage_percent"], round(100 / after["total_sentences"], 1))
            counts, stamp = self.backend.book_audio_sentence_counts(self.backend.book_summary(self.book), settings, after)
            self.assertEqual(sum(counts.values()), after["total_sentences"])
            cached.update(chapter_sentences=counts, source_stamp=stamp)
            index_path = self.backend.book_tts_sentence_index_path(book_id)
            index_before = (index_path.read_bytes(), index_path.stat().st_mtime_ns)
            with patch.object(self.backend, "ensure_tts_sentence_counts", side_effect=AssertionError("must reuse valid counts")):
                again = self.backend.audio_stats.finish_book_audio_statistics({book_id: cached}, "p", settings)["books"][book_id]
            self.assertEqual(again["temporary"], after["temporary"])
            self.assertEqual((index_path.read_bytes(), index_path.stat().st_mtime_ns), index_before)
            schedule.assert_not_called()

    def test_sentence_index_cannot_publish_after_book_deletion_or_reparse(self):
        import shutil
        settings = self.backend.load_config()["reader_tts"]
        book_id = self.book["id"]
        for action in ("delete", "reparse"):
            with self.subTest(action=action):
                self.backend.write_book_record(self.book)
                def changed_while_counting(*args, **kwargs):
                    if action == "delete":
                        shutil.rmtree(self.backend.book_dir(book_id))
                    else:
                        self.backend.write_book_record({**self.book, "content_revision": "new-revision"})
                    return {"sentences": [{"index": 0, "text": "旧正文。"}]}
                with patch.object(self.backend, "tts_offline_chapter_data", side_effect=changed_while_counting), \
                        patch.object(self.backend, "schedule_tts_cache_stats_refresh"):
                    with self.assertRaises((FileNotFoundError, ValueError)):
                        self.backend.ensure_tts_sentence_counts(self.book, settings, notify_statistics=False)
                self.assertFalse(self.backend.book_tts_sentence_index_path(book_id).exists())
                if action == "delete":
                    self.assertFalse(self.backend.book_dir(book_id).exists())

    def save_progress(self, writer, version, sequence, sentence):
        body = {"content_revision": "revision-1", "chapter": 0, "sentence": sentence,
                "progress_version": version, "progress_writer": writer, "progress_sequence": sequence}
        with self.backend.app.test_request_context(method="PUT", json=body), \
                patch.object(self.backend, "require_auth", return_value=True):
            response = self.backend.app.make_response(self.backend.app.view_functions["api_book_progress"](self.book["id"]))
            return response.status_code, response.get_json()

    def test_old_device_cannot_replace_newer_progress(self):
        status, result = self.save_progress("device-a-session", 0, 1, 1)
        self.assertEqual(status, 200)
        self.assertEqual(result["book"]["progress_version"], 1)
        status, result = self.save_progress("device-b-session", 0, 1, 0)
        self.assertEqual(status, 409)
        self.assertEqual(result["code"], "progress_conflict")
        self.assertEqual(self.backend.read_book_summary(self.book["id"])["progress"]["sentence"], 1)

    def test_reopened_device_can_intentionally_read_backwards(self):
        self.save_progress("device-a-session", 0, 1, 1)
        status, result = self.save_progress("device-b-session", 1, 1, 0)
        self.assertEqual(status, 200)
        self.assertEqual(result["book"]["progress"]["sentence"], 0)
        self.assertEqual(self.save_progress("device-a-session", 1, 2, 1)[0], 409)

    def test_reordered_requests_from_same_session_do_not_move_backwards(self):
        self.save_progress("device-a-session", 0, 1, 0)
        self.assertEqual(self.save_progress("device-a-session", 0, 3, 1)[0], 200)
        status, result = self.save_progress("device-a-session", 0, 2, 0)
        self.assertEqual(status, 200)
        self.assertTrue(result["stale"])
        self.assertEqual(result["book"]["progress"]["sentence"], 1)
        self.assertEqual(result["book"]["progress_version"], 2)
        self.assertEqual(self.backend.book_summary(self.backend.read_book_record(self.book["id"]))["progress_version"], 2)

    def bookmarks(self, method="GET", payload=None):
        with self.backend.app.test_request_context(method=method, json=payload), \
                patch.object(self.backend, "require_auth", return_value=True):
            response = self.backend.app.make_response(self.backend.app.view_functions["api_book_bookmarks"](self.book["id"]))
            return response.status_code, response.get_json()

    def test_bookmark_uses_server_text_and_deduplicates_position(self):
        payload = {"content_revision": "revision-1", "chapter": 0, "sentence": 1, "quote": "伪造的引用"}
        status, first = self.bookmarks("POST", payload)
        self.assertEqual(status, 200)
        self.assertFalse(first["duplicate"])
        status, result = self.bookmarks("POST", payload)
        self.assertEqual(status, 200)
        self.assertTrue(result["duplicate"])
        self.assertEqual(len(result["bookmarks"]), 1)
        self.assertEqual(result["bookmarks"][0]["quote"], "第二句。")
        self.assertFalse(result["bookmarks"][0]["stale"])
        self.bookmarks("DELETE", {"id": result["bookmarks"][0]["id"]})
        self.assertEqual(self.bookmarks()[1]["bookmarks"], [])

    def test_reparse_keeps_bookmark_excerpt_but_marks_position_stale(self):
        payload = {"content_revision": "revision-1", "chapter": 0, "sentence": 0}
        self.bookmarks("POST", payload)
        self.book["content_revision"] = "revision-2"
        self.backend.write_book_record(self.book)
        record = self.bookmarks()[1]["bookmarks"][0]
        self.assertTrue(record["stale"])
        self.assertEqual(record["quote"], "第一句。")
        self.assertEqual(self.bookmarks("POST", payload)[0], 409)


if __name__ == "__main__":
    unittest.main()
