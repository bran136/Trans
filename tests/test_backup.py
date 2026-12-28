"""Exercise archives entirely in temporary libraries, without model or network calls."""
import base64
import json
import fcntl
from pathlib import Path
import shutil
import sqlite3
import unittest
from unittest.mock import patch
import zipfile

from app_fixture import isolated_app


class ReadingBackupTests(unittest.TestCase):
    def setUp(self):
        self.b = self.enterContext(isolated_app())
        self.enterContext(patch.object(self.b, "schedule_tts_cache_stats_refresh"))
        self.enterContext(patch.object(self.b, "invalidate_tts_cache_stats"))
        self.service = self.b.app.extensions["reading_backups"]
        self.book = {"id": "1" * 32, "title": "备份测试", "format": "txt", "stored_name": "source.txt",
                     "content_revision": "original-revision", "updated_at": 1,
                     "chapters": [{"index": 0, "title": "第一章", "text": "第一句。第二句。"}],
                     "progress": {"chapter": 0, "sentence": 1}}
        self.b.write_book_record(self.book)
        self.b.upsert_book_index(self.book)
        directory = self.b.book_dir(self.book["id"])
        (directory / "source.txt").write_text("第一句。第二句。")
        (directory / ".source-before-edit").write_text("修改前原文")
        (directory / "search-index.sqlite3").write_bytes(b"not-a-backup-file")
        self.b.write_json_atomic(directory / "bookmarks.json", [{"id": "bookmark", "chapter": 0, "sentence": 1,
                                    "quote": "第二句。", "content_revision": "original-revision"}])

    def archive(self, full=False):
        export = self.service.new("full" if full else "light")
        self.service.export(export, {self.book["id"]: ["source", "reading", "txt_backup"] + (["audio"] if full else [])})
        job = self.service.new("upload")
        shutil.copyfile(self.service.root / export["id"] / "backup.zip", self.service.root / job["id"] / "backup.zip")
        self.service.preview(job)
        return job

    def reader_client(self):
        self.b.app.testing = True
        self.enterContext(patch.object(self.b, "require_auth", return_value=True))
        client = self.b.app.test_client()
        with client.session_transaction() as session:
            session["csrf_token"] = "x" * 32
        client.environ_base["HTTP_X_CSRF_TOKEN"] = "x" * 32
        return client, "/api/books/" + self.book["id"]

    def test_malformed_optional_shelf_info_cannot_block_other_books_or_erase_content(self):
        client, url = self.reader_client()
        other = {**self.book, "id": "2" * 32}
        self.b.write_book_record(other)
        book = {**self.book, "library": {"cover": "invalid"}}
        self.b.write_book_record(book)
        books = client.get("/api/books").json["books"]
        self.assertEqual({b["id"] for b in books}, {other["id"], book["id"]})
        self.assertEqual(client.get(url + "/chapters/0").status_code, 200)
        rows = client.get(url + "/health").json["checks"]
        self.assertTrue(any(row["problem"] and "封面" in row["label"] for row in rows))
        self.assertEqual(client.patch(url, json={"library": {"version": ""}}).status_code, 400)
        self.assertEqual(self.b.read_book_record(book["id"]), book)

    def test_highlights_and_custom_library_round_trip_and_revision_guards(self):
        client, url = self.reader_client()
        self.book["chapters"][0]["text"] = "第一📚句。第二句。"
        self.b.write_book_record(self.book)
        old = self.archive()
        library = dict(tags=["小说", "科幻"], favorite=True, pinned=False, version="", status="finished",
                       cover=base64.b64encode(b"\xff\xd8\xffcover\xff\xd9").decode())
        self.assertEqual(client.patch(url, json={"library": {**library, "cover": "invalid"}}).status_code, 400)
        response = client.patch(url, json={"library": library}).json["book"]
        self.assertNotIn("cover", response["library"])
        self.assertEqual(client.patch(url, json={"library": library}).status_code, 409)
        passage = dict(chapter=0, sentence=0, start=2, last=1, end=2, quote="📚句。第二",
                       content_revision="original-revision")
        lines = url + "/highlights"
        self.assertEqual(client.post(lines, json={**passage, "quote": "different"}).status_code, 400)
        self.assertEqual(client.post(lines, json={**passage, "start": 3}).status_code, 400)
        for _ in range(2):
            self.assertEqual(len(client.post(lines, json=passage).json["highlights"]), 1)
        job = self.archive()
        self.assertTrue(self.service.public(job)["books"][0]["has_highlights"])
        self.assertTrue(self.service.public(job)["books"][0]["has_library"])
        highlight = client.get(lines).json["highlights"][0]
        self.assertEqual(client.delete(lines, json=highlight).json["highlights"], [])
        self.service.compare(job)
        self.service.restore(job, self.book["id"], job["books"][0]["token"], True, ["reading"])
        restored = client.get(lines).json
        self.assertNotEqual(restored["content_revision"], passage["content_revision"])
        self.assertEqual(restored["highlights"], [{**highlight, "content_revision": restored["content_revision"]}])
        self.assertEqual(client.delete(lines, json=highlight).status_code, 409)
        self.service.compare(old)
        self.service.restore(old, self.book["id"], old["books"][0]["token"], True, ["reading"])
        preserved = client.get(lines).json
        self.assertEqual(preserved["highlights"][0]["quote"], passage["quote"])
        self.assertEqual(preserved["highlights"][0]["content_revision"], preserved["content_revision"])
        summary = self.b.read_book_summary(self.book["id"])
        self.assertEqual(summary["library"]["tags"], library["tags"])
        self.assertEqual(client.get(summary["cover_url"]).data, base64.b64decode(library["cover"]))

    def test_txt_title_only_keeps_positions_search_and_fixed_audio(self):
        client, url = self.reader_client()
        identity = self.book["id"]
        directory = self.b.book_dir(identity)
        chapter = url + "/chapters/0"
        self.book["audio_revision"] = "restored-audio"
        self.book["progress"]["percent"] = 50
        self.b.write_book_record(self.book)
        self.b.write_book_progress(self.book)
        self.add_audio()
        refs = self.service.current_refs(identity)
        (directory / "search-revision").write_text(self.book["content_revision"])
        with patch.object(self.b.reader_search.threading.Thread, "start", lambda thread: thread.run()):
            self.assertEqual(client.post(url + "/search-index").status_code, 202)
        self.b.ensure_tts_sentence_counts(self.book, {}, notify_statistics=False)
        indexes = [directory / name for name in ("search.sqlite3", "search-revision", "tts_sentence_counts.json")]
        before = [path.read_bytes() for path in indexes]
        passage = dict(chapter=0, sentence=0, start=0, last=0, end=3, quote="第一句",
                       content_revision=self.book["content_revision"])
        self.assertEqual(client.post(url + "/highlights", json=passage).status_code, 200)
        client.get(url + "/health?detail=1")
        with patch.object(self.b, "write_book_record", side_effect=AssertionError("unchanged title")):
            self.assertEqual(client.patch(chapter + "/title", json={"title": " 第一章 "}).status_code, 200)
        self.assertTrue(client.get("/api/books?health=1").json["health"][identity]["detail"])

        for method, action, title in (("PATCH", "title", "只改章名"), ("POST", "split", "首行标题")):
            response = client.open(chapter + "/" + action, method=method, json={"title": title, "line_index": 0})
            self.assertEqual(response.status_code, 200)
            if action == "split":
                self.assertFalse(response.json["split"])
            current = self.b.read_book_record(identity)
            for key in ("progress", "content_revision", "audio_revision"):
                self.assertEqual(current[key], self.book[key])
            self.assertEqual(current["chapters"], [{**self.book["chapters"][0], "title": title}])
            self.assertFalse(client.get(url + "/bookmarks").json["bookmarks"][0]["stale"])
            lines = client.get(url + "/highlights").json
            self.assertEqual(lines["content_revision"], lines["highlights"][0]["content_revision"])
            self.assertEqual(client.get(url + "/search?q=第一句").json["results"][0]["title"], title)
            self.assertEqual([path.read_bytes() for path in indexes], before)
            self.assertEqual(self.service.current_refs(identity), refs)
            self.assertNotIn(identity, client.get("/api/books?health=1").json["health"])
            rows = client.get(url + "/health?detail=1").json["checks"]
            self.assertFalse([r for r in rows if r["problem"]])

    def test_real_txt_split_still_invalidates_positions_and_audio(self):
        client, url = self.reader_client()
        self.book["chapters"][0]["text"] = "第一句。\n第二句。"
        self.b.write_book_record(self.book)
        self.add_audio()
        result = client.post(url + "/chapters/0/split", json={"line_index": 1})
        self.assertTrue(result.json["split"])
        self.assertEqual(len(result.json["chapters"]), 2)
        self.assertNotEqual(result.json["book"]["content_revision"], self.book["content_revision"])
        self.assertTrue(client.get(url + "/bookmarks").json["bookmarks"][0]["stale"])
        self.assertEqual(self.service.current_refs(self.book["id"]), [])

    def test_health_reuses_server_reports_until_the_book_changes(self):
        client, url = self.reader_client()
        identity = self.book["id"]
        directory = self.b.book_dir(identity)
        health = url + "/health"

        def saved():
            return client.get("/api/books?health=1").json["health"].get(identity)

        self.assertIsNone(saved())
        for detail in (False, True):
            result = client.get(health + ("?detail=1" if detail else "")).json
            self.assertIs(result["detail"], detail)
            self.assertGreater(result["checked_at"], 0)
            with patch.object(self.b.reader_health, "inspect", side_effect=AssertionError("unexpected rescan")):
                self.assertNotIn("health", client.get("/api/books").json)
                report = saved()
                self.assertIs(report["detail"], detail)
                self.assertEqual(report["checks"], result["checks"])
                self.assertEqual(report["checked_at"], result["checked_at"])
                self.assertEqual(client.get(health).json["checked_at"], result["checked_at"])

        self.b.write_book_progress(dict(self.book, progress={"chapter": 0, "sentence": 0}))
        self.assertEqual(saved(), report)
        # A chapter edit can change the layout even without a new revision or chapter count.
        self.book["chapters"][0]["title"] = "新目录"
        self.b.write_book_record(self.book)
        self.assertIsNone(saved())
        self.assertFalse(client.get(health).json["detail"])
        (directory / "source.txt").write_text("原书已替换")
        self.assertIsNone(saved())
        self.assertEqual(client.get(health).status_code, 200)
        (directory / ".health.json").write_bytes(b"{")
        self.assertIsNone(saved())
        self.assertEqual(client.get(health).status_code, 200)
        self.assertIsNotNone(saved())
        # A malformed directory must not keep a previous green report, or
        # trigger another scan at every visit until the book is fixed.
        (directory / "book.json").write_text("{")
        self.assertIsNone(saved())
        self.assertTrue(client.get(health).json["checks"][0]["problem"])
        self.assertEqual(saved()["checks"][0]["label"], "书籍结构")
        self.b.write_book_record(self.book)
        self.assertIsNone(saved())
        self.assertEqual(client.get(health).status_code, 200)
        self.assertEqual(client.delete(url).status_code, 200)
        self.assertIsNone(saved())
        self.assertFalse(directory.exists())

    def test_health_is_excluded_from_backups_and_invalidated_by_restore(self):
        client, url = self.reader_client()
        identity = self.book["id"]
        self.add_audio()
        for items in (["source"], ["audio"], ["txt_backup"], ["reading"], ["source", "reading", "audio"]):
            with self.subTest(items=items):
                report = client.get(url + "/health?detail=1").json
                job = self.selected_archive(items)
                self.assertFalse(any(name.endswith(".health.json") for name in job["manifest"]["files"]))
                saved = client.get("/api/books?health=1").json["health"][identity]
                self.assertEqual(saved["checked_at"], report["checked_at"])
                self.service.restore(job, identity, job["books"][0]["token"], True, items)
                self.assertNotIn(identity, client.get("/api/books?health=1").json["health"])

    def test_health_late_results_cannot_replace_newer_detail_or_revive_a_deleted_book(self):
        client, url = self.reader_client()
        directory = self.b.book_dir(self.book["id"])
        reports = self.b.reader_health.reports
        health = url + "/health"
        save = reports.Snapshot.save

        def finish_after(callback):
            def delayed(snapshot, backend, result):
                callback()
                return save(snapshot, backend, result)
            return patch.object(reports.Snapshot, "save", delayed)

        # Pause between inspection and publication, including when no report exists yet.
        def concurrent_detail():
            with patch.object(reports.Snapshot, "save", save):
                self.assertEqual(self.b.app.test_client().get(health + "?detail=1").status_code, 200)

        with finish_after(concurrent_detail):
            self.assertTrue(client.get(health).json["detail"])
        detail = client.get(health).json
        with patch.object(self.b.reader_health, "fixed_audio", side_effect=OSError):
            self.assertFalse(client.get(health + "?detail=1").json["persisted"])
        self.assertEqual(client.get(health).json["checked_at"], detail["checked_at"])

        archive = self.selected_archive(["reading"])
        with finish_after(lambda: self.service.restore(archive, self.book["id"], archive["books"][0]["token"], True, ["reading"])):
            self.assertEqual(client.get(health + "?detail=1").status_code, 409)
        self.assertFalse((directory / reports.REPORT).exists())
        with finish_after(lambda: client.delete(url)):
            self.assertEqual(client.get(health).status_code, 409)
        self.assertFalse(directory.exists())

    def test_health_distinguishes_old_progress_from_corrupt_search_and_truncated_audio(self):
        client, url = self.reader_client()
        directory = self.b.book_dir(self.book["id"])
        self.b.write_json_atomic(directory / "progress.json", {"content_revision": "old", "progress": {"chapter": 9}})
        (directory / "search-revision").write_text(self.book["content_revision"])
        db = sqlite3.connect(directory / "search.sqlite3")
        db.execute("CREATE TABLE metadata(revision TEXT, mode TEXT)")
        db.execute("INSERT INTO metadata VALUES (?, 'plain')", (self.b.reader_search.index_revision(directory),))
        db.commit()
        db.close()
        row = self.add_audio()
        audio = self.b.tts_cache_path(row["cache_key"], "m4a")
        self.assertFalse(any(c["problem"] for c in client.get(url + "/health").json["checks"]))
        audio.write_bytes(b"short")
        result = client.get(url + "/health?detail=1").json
        self.assertEqual([c["label"] for c in result["checks"] if c["problem"]], ["正文索引", "固定音频"])
        with patch.object(self.b.reader_search, "check_index", side_effect=sqlite3.OperationalError("database is locked")):
            self.assertEqual(client.post(url + "/health", json={"token": result["token"]}).status_code, 409)
        self.assertTrue((directory / "search.sqlite3").exists())
        after = client.post(url + "/health", json={"token": result["token"]}).json
        self.assertEqual([c["label"] for c in after["checks"] if c["problem"]], ["固定音频"])
        self.assertEqual(audio.read_bytes(), b"short")
        self.assertIsNone(after["token"])

    def test_health_checks_all_completed_audio_references_only_on_demand(self):
        client, url = self.reader_client()
        row = self.add_audio()
        conn = self.b.open_tts_offline_db()
        self.addCleanup(conn.close)
        # One shared file, two bad references after the old cutoff and an in-progress row.
        with conn:
            conn.executemany("INSERT INTO offline_tts_refs VALUES (?,?,?,?,?,?,?,?,?,?)", (
                tuple(dict(row, sentence_index=i, cache_key="d"*64 if i == 10000 else row["cache_key"],
                           size_bytes={20597: 9, 20598: 0}.get(i, 10)).values())
                for i in range(1, 20599)))
        with patch.object(self.b, "tts_cache_path", wraps=self.b.tts_cache_path) as lookup:
            self.assertEqual(client.get(url + "/health").status_code, 200)
            lookup.assert_not_called()
            result = client.get(url + "/health?detail=1").json
            self.assertLess(lookup.call_count, 100)
        audio = next(c for c in result["checks"] if c["label"] == "固定音频")
        self.assertTrue(audio["problem"])
        self.assertIn("已核对 20598 条引用，异常 2 条", audio["message"])
        self.assertFalse(audio["fix"])
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM offline_tts_refs").fetchone()[0], 20599)

    def test_health_detects_audio_metadata_that_prevents_restore(self):
        client, url = self.reader_client()
        row = self.add_audio()
        conn = self.b.open_tts_offline_db()
        self.addCleanup(conn.close)
        (self.b.book_dir(self.book["id"]) / "search-revision").write_text(self.book["content_revision"])

        def check_audio():
            result = client.get(url + "/health?detail=1").json
            self.assertIsNone(result["token"])
            return next(c for c in result["checks"] if c["label"] == "固定音频")

        # Another voice can have its own chapter hash. The first voice returns in the next batch.
        with conn:
            conn.executemany("INSERT INTO offline_tts_refs VALUES (?,?,?,?,?,?,?,?,?,?)", (
                tuple(dict(row, profile_key="d"*64, chapter_hash="e"*64, sentence_index=i,
                           sentence_text="字"*10000 if not i else row["sentence_text"]).values())
                for i in range(511)))
        self.assertFalse(check_audio()["problem"])
        conflict = dict(row, sentence_index=511, chapter_hash="e"*64)
        self.assertTrue(self.service.merge_issue([row], [conflict]))
        changes = [dict(sentence_index=-1), dict(profile_key="bad"), dict(chapter_hash="bad"),
                   dict(sentence_text="\0"+"字"*10000), dict(sentence_text="x"*40001),
                   dict(sentence_text=b"blob"), dict(created_at=float("inf"))]
        with conn:
            conn.execute("INSERT INTO offline_tts_refs VALUES (?,?,?,?,?,?,?,?,?,?)", tuple(conflict.values()))
            for i, change in enumerate(changes, 512):
                invalid = {**row, "sentence_index": i, **change}
                with self.assertRaisesRegex(ValueError, "固定音频记录无效"):
                    self.service.validate_refs([invalid], self.book, None, 1)
                conn.execute("INSERT INTO offline_tts_refs VALUES (?,?,?,?,?,?,?,?,?,?)", tuple(invalid.values()))
        self.assertIn("异常 8 条", check_audio()["message"])

    def test_health_never_replaces_missing_or_unreadable_shelf_with_one_book(self):
        client, url = self.reader_client()
        health = url + "/health?detail=1"
        (self.b.book_dir(self.book["id"]) / "search-revision").write_text(self.book["content_revision"])
        self.b.save_book_index([])
        plan = client.get(health).json
        self.assertIsNotNone(plan["token"])
        shelf = self.b.READER_INDEX_FILE
        for broken in (b"{", b"{}", b"[null]", None):
            if broken is None:
                shelf.unlink()
            else:
                shelf.write_bytes(broken)
            result = client.get(health).json
            self.assertIsNone(result["token"])
            self.assertEqual([c["label"] for c in result["checks"] if c["problem"]], ["书架索引"])
            self.assertEqual(client.post(health, json={"token": plan["token"]}).status_code, 409)
            self.assertEqual(shelf.read_bytes() if shelf.exists() else None, broken)

    def test_health_rechecks_and_never_repairs_personal_records(self):
        client, url = self.reader_client()
        directory = self.b.book_dir(self.book["id"])
        health = url + "/health?detail=1"
        # A missing revision marker must also be repairable without an index.
        plan = client.get(health).json
        self.assertEqual([r["code"] for r in plan["checks"] if r["problem"]], ["search"])
        self.assertFalse(any(r["problem"] for r in client.post(health, json={"token": plan["token"]}).json["checks"]))
        note = directory / "note.json"
        note.write_bytes(b"bad personal data")
        search = directory / "search.sqlite3"
        search.write_bytes(b"bad search")
        counts = self.b.book_tts_sentence_index_path(self.book["id"])
        counts.write_text("[]")
        self.b.save_book_index([])
        result = client.get(health).json
        checks = result["checks"]
        self.assertEqual([c["label"] for c in checks if c["problem"]], ["书架索引", "随手记", "正文索引", "听书句数索引"])
        plan = dict(token="stale")
        self.assertEqual(client.post(health, json=plan).status_code, 409)
        self.assertTrue(search.exists() and counts.exists())
        plan["token"] = result["token"]
        with patch.object(self.b, "active_tts_offline_job_for_book", return_value={"status": "running"}):
            self.assertEqual(client.post(health, json=plan).status_code, 409)
        source = directory / "source.txt"
        source.rename(directory / "missing")
        self.assertEqual(client.post(health, json=plan).status_code, 409)
        self.assertTrue(search.exists() and counts.exists())
        (directory / "missing").rename(source)
        # Even with the same content revision, replacing the original requires a new confirmation.
        source.write_text("第一句。第二句。")
        self.assertEqual(client.post(health, json=plan).status_code, 409)
        self.assertTrue(search.exists() and counts.exists())
        plan["token"] = client.get(health).json["token"]
        after = client.post(health, json=plan).json
        self.assertEqual([c["label"] for c in after["checks"] if c["problem"]], ["随手记"])
        self.assertFalse(search.exists() or counts.exists())
        self.assertEqual(note.read_bytes(), b"bad personal data")
        self.assertEqual((directory / "source.txt").read_text(), "第一句。第二句。")
        self.assertEqual(self.b.read_book_record(self.book["id"]), self.book)
        with patch.object(self.b.reader_search.threading.Thread, "start", lambda thread: thread.run()):
            self.assertEqual(client.post(url + "/search-index").status_code, 202)
        self.assertTrue(client.get(url + "/search?q=第二句").json["results"])
        counts.write_bytes(b"\xff")
        self.assertEqual(self.b.ensure_tts_sentence_counts(self.book, {}, notify_statistics=False)[1], {0: 2})
        self.assertEqual([r["label"] for r in client.get(health).json["checks"] if r["problem"]], ["随手记"])

    def test_preview_changes_nothing_and_light_archive_excludes_private_and_derived_data(self):
        before = self.b.book_record_path(self.book["id"]).read_bytes()
        job = self.archive()
        self.assertEqual(self.b.book_record_path(self.book["id"]).read_bytes(), before)
        self.assertEqual(job["status"], "preview")
        self.assertTrue(job["books"][0]["current"])
        with zipfile.ZipFile(self.service.root / job["id"] / "backup.zip") as archive:
            names = archive.namelist()
            self.assertTrue(any(name.endswith(".source-before-edit") for name in names))
            self.assertFalse(any("sqlite" in name or "config" in name or "audio/" in name for name in names))

    def test_replace_requires_confirmation_and_unchanged_preview(self):
        job = self.archive()
        token = job["books"][0]["token"]
        with self.assertRaises(ValueError):
            self.service.restore(job, self.book["id"], token, False)
        summary = self.b.read_book_summary(self.book["id"])
        summary["progress"] = {"chapter": 0, "sentence": 0}
        self.b.write_book_progress(summary)
        with self.assertRaisesRegex(ValueError, "发生变化"):
            self.service.restore(job, self.book["id"], token, True)
        self.assertEqual(self.b.read_book_record(self.book["id"])["progress"]["sentence"], 0)

    def test_restore_preserves_bookmarks_and_invalidates_old_clients(self):
        job = self.archive()
        before_inode = (self.b.book_dir(self.book["id"]) / ".text-edit.lock").stat().st_ino
        self.service.restore(job, self.book["id"], job["books"][0]["token"], True)
        restored = self.b.read_book_record(self.book["id"])
        self.assertNotEqual(restored["content_revision"], "original-revision")
        self.assertEqual(restored["progress"]["sentence"], 1)
        directory = self.b.book_dir(self.book["id"])
        self.assertEqual((directory / ".source-before-edit").read_text(), "修改前原文")
        self.assertEqual(json.loads((directory / "bookmarks.json").read_text())[0]["content_revision"], restored["content_revision"])
        self.assertFalse((directory / "search-index.sqlite3").exists())
        self.assertEqual(self.b.reader_search.revision(directory), restored["content_revision"])
        self.assertEqual((directory / ".text-edit.lock").stat().st_ino, before_inode)
        self.assertEqual(self.b.book_summary(restored)["audio_revision"], "original-revision")
        self.b.invalidate_book_search(restored)
        self.assertEqual(self.b.book_summary(restored)["audio_revision"], restored["content_revision"])

    def test_note_is_per_book_and_restore_checks_concurrent_edits(self):
        self.b.app.testing = True
        self.enterContext(patch.object(self.b, "require_auth", return_value=True))
        client = self.b.app.test_client()
        with client.session_transaction() as session:
            session["csrf_token"] = "x" * 32
        client.environ_base["HTTP_X_CSRF_TOKEN"] = "x" * 32
        url = f"/api/books/{self.book['id']}/note"
        old = self.archive()
        self.assertFalse(self.service.public(old)["books"][0]["has_note"])
        self.assertFalse(self.service.public(old)["contents"][0]["has_note"])
        self.assertEqual(client.get(url).json, {"text": "", "revision": ""})
        self.assertEqual(client.put(url, json={"text": "x" * 20001, "revision": ""}).status_code, 400)
        text = "# 读后感\n\n**第二行** 📚\n[参考](https://example.org/a?b=1&c=2)\n"
        note = client.put(url, json={"text": text, "revision": ""}).json
        self.assertEqual(client.put(url, json={"text": "旧页面", "revision": ""}).status_code, 409)
        other = {**self.book, "id": "2" * 32}
        self.b.write_book_record(other)
        self.assertEqual(client.get(f"/api/books/{other['id']}/note").json["text"], "")
        with self.assertRaisesRegex(ValueError, "变化"):
            self.service.restore(old, self.book["id"], old["books"][0]["token"], True)
        self.service.compare(old)
        self.service.restore(old, self.book["id"], old["books"][0]["token"], True, ["reading"])
        self.assertEqual(client.get(url).json, note)
        job = self.archive()
        public = self.service.public(job)
        self.assertTrue(public["books"][0]["has_note"])
        self.assertTrue(public["contents"][0]["has_note"])
        self.assertNotIn("读后感", json.dumps(public, ensure_ascii=False))
        changed = client.put(url, json={**note, "text": "新内容"}).json
        self.service.compare(job)
        self.service.restore(job, self.book["id"], job["books"][0]["token"], True, ["source"])
        self.assertEqual(client.get(url).json, changed)
        self.service.compare(job)
        self.service.restore(job, self.book["id"], job["books"][0]["token"], True, ["reading"])
        restored = client.get(url).json
        self.assertEqual(restored["text"], text)
        for stale in (note, changed):
            rejected = client.put(url, json={**stale, "text": "恢复前的页面继续写入"})
            self.assertEqual(rejected.status_code, 409)
            self.assertEqual(rejected.json["note"], restored)
        self.assertEqual(client.get(url).json, restored)
        self.assertNotIn(restored["revision"], {note["revision"], changed["revision"]})

    def add_audio(self):
        self.b.ensure_private_directory(self.b.TTS_CACHE_DIR)
        row = {"book_id": self.book["id"], "chapter_index": 0, "chapter_hash": "a"*64,
               "sentence_index": 0, "sentence_text": "第一句。", "profile_key": "b"*64,
               "cache_key": "c"*64, "audio_format": "m4a", "size_bytes": 10, "created_at": 1}
        self.b.tts_cache_path(row["cache_key"], "m4a").write_bytes(b"test-audio")
        conn = self.b.open_tts_offline_db()
        with conn:
            conn.execute("INSERT INTO offline_tts_refs VALUES (?,?,?,?,?,?,?,?,?,?)", tuple(row.values()))
        conn.close()
        return row

    def test_full_backup_restores_fixed_audio_without_api_calls_and_keeps_shared_files(self):
        row = self.add_audio()
        job = self.archive(full=True)
        audio = self.b.tts_cache_path(row["cache_key"], "m4a")
        audio.unlink()
        shared = self.b.tts_cache_path("d"*64, "m4a")
        shared.write_bytes(b"another-book-audio")
        shutil.rmtree(self.b.book_dir(self.book["id"]))
        self.service.restore(job, self.book["id"], "", False)
        self.assertEqual(audio.read_bytes(), b"test-audio")
        self.assertEqual(shared.read_bytes(), b"another-book-audio")
        conn = self.b.open_tts_offline_db()
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM offline_tts_refs").fetchone()[0], 1)
        finally:
            conn.close()
        self.assertEqual(self.b.read_book_record(self.book["id"])["title"], "备份测试")

    def test_restore_reuses_identical_audio_without_a_temporary_copy(self):
        row = self.add_audio()
        job = self.archive(full=True)
        original = self.service.extract
        def inspect(*args, **kwargs):
            original(*args, **kwargs)
            stage = args[3]
            temporary = stage / "audio" / (row["cache_key"] + ".m4a")
            live = self.b.tts_cache_path(row["cache_key"], "m4a")
            self.assertEqual(temporary.stat().st_ino, live.stat().st_ino)
        with patch.object(self.service, "extract", side_effect=inspect):
            self.service.restore(job, self.book["id"], job["books"][0]["token"], True)

    def test_light_restore_preserves_existing_fixed_audio(self):
        self.add_audio()
        job = self.archive()
        self.service.restore(job, self.book["id"], job["books"][0]["token"], True)
        conn = self.b.open_tts_offline_db()
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM offline_tts_refs").fetchone()[0], 1)
        finally:
            conn.close()

    def test_restore_does_not_replace_a_book_while_search_index_is_building(self):
        job = self.archive()
        before = self.b.book_record_path(self.book["id"]).read_bytes()
        with (self.b.READER_DIR / "search-build.lock").open("a+b") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(ValueError, "索引正在建立"):
                self.service.restore(job, self.book["id"], job["books"][0]["token"], True)
        self.assertEqual(self.b.book_record_path(self.book["id"]).read_bytes(), before)

    def test_interrupted_directory_swap_recovers_original_on_start(self):
        job = self.archive()
        directory = self.service.root / job["id"]
        stage = directory / "restore"
        stage.mkdir()
        self.b.write_json_atomic(directory / "pending.json", {"book_id": self.book["id"], "existed": True, "refs": []})
        target = self.b.book_dir(self.book["id"])
        target.rename(stage / "previous")
        # Simulate the next service startup, without importing or changing real data.
        self.service.recover_interrupted()
        self.assertTrue((target / "book.json").exists())
        self.assertFalse((directory / "pending.json").exists())
        self.assertEqual(self.b.read_book_record(self.book["id"])["content_revision"], "original-revision")

    def test_failed_swap_rolls_back_book_and_audio_references(self):
        self.add_audio()
        job = self.archive(full=True)
        before = self.b.book_record_path(self.book["id"]).read_bytes()
        original = self.b.os.replace
        def fail(source, destination):
            if Path(source).name == self.book["id"] and "restore" in Path(source).parts:
                raise OSError("simulated disk failure")
            return original(source, destination)
        with patch("os.replace", side_effect=fail):
            with self.assertRaises(OSError):
                self.service.restore(job, self.book["id"], job["books"][0]["token"], True)
        self.assertEqual(self.b.book_record_path(self.book["id"]).read_bytes(), before)
        conn = self.b.open_tts_offline_db()
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM offline_tts_refs").fetchone()[0], 1)
        conn.close()

    def test_missing_source_can_be_repaired_from_backup(self):
        job = self.archive()
        source = self.b.book_dir(self.book["id"]) / "source.txt"
        for items in (["source"], ["source", "reading"]):
            with self.subTest(items=items):
                source.unlink()
                self.service.compare(job)
                self.service.restore(job, self.book["id"], job["books"][0]["token"], True, items)
                self.assertEqual(source.read_text(), "第一句。第二句。")

    def test_unfinished_restore_cannot_be_deleted_or_overwritten_before_rollback(self):
        job = self.archive()
        directory = self.service.root / job["id"]
        original = Path.unlink
        def fail_journal(path, *args, **kwargs):
            if path == directory / "pending.json":
                raise OSError("simulated journal I/O failure")
            return original(path, *args, **kwargs)
        with patch.object(Path, "unlink", fail_journal):
            with self.assertRaises(OSError):
                self.service.restore(job, self.book["id"], job["books"][0]["token"], True)
        old = directory / "restore" / "previous" / "book.json"
        self.assertTrue(old.is_file())
        for operation in (lambda: self.service.delete(job["id"]),
                          lambda: self.service.restore(job, self.book["id"], "", True),
                          lambda: self.service.new("selected")):
            with self.assertRaisesRegex(ValueError, "回滚"):
                operation()
        job["expires_at"] = 0
        self.service.cleanup()
        self.assertTrue(old.is_file())
        self.service.recover_interrupted()
        self.assertEqual(self.b.read_book_record(self.book["id"])["content_revision"], "original-revision")

    def test_export_limits_match_import_and_failed_comparison_does_not_undo_restore(self):
        for limit in ("MAX_ENTRIES", "JSON_BYTES"):
            job = self.service.new("selected")
            with patch.dict(self.service.export.__globals__, {limit: 1}):
                with self.assertRaises(ValueError):
                    self.service.export(job, {self.book["id"]: ["source", "reading"]})
            self.assertFalse((self.service.root / job["id"] / "backup.zip").exists())
            self.assertFalse((self.service.root / job["id"] / "snapshot").exists())
        job = self.archive()
        with patch.object(self.service, "compare", side_effect=OSError("comparison read failed")):
            self.service.restore(job, self.book["id"], job["books"][0]["token"], True)
        self.assertEqual(job["status"], "preview")
        self.assertTrue(job["comparison_warning"])
        self.assertIn("已恢复", job["message"])
        self.assertEqual(job["books"], [])
        self.assertNotEqual(self.b.read_book_record(self.book["id"])["content_revision"], "original-revision")
        self.service.compare(job)
        self.assertNotIn("comparison_warning", job)
        self.assertEqual(len(job["books"]), 1)

    def test_path_traversal_and_checksum_corruption_are_rejected(self):
        job = self.archive()
        path = self.service.root / job["id"] / "backup.zip"
        with zipfile.ZipFile(path, "a") as archive:
            archive.writestr("../outside.txt", "bad")
        with self.assertRaisesRegex(ValueError, "不安全路径"):
            self.service.preview(job)
        self.assertFalse((self.service.root / "outside.txt").exists())
        job = self.archive()
        path = self.service.root / job["id"] / "backup.zip"
        with zipfile.ZipFile(path) as archive:
            records = {name: archive.read(name) for name in archive.namelist()}
        manifest = json.loads(records["manifest.json"])
        manifest["files"][next(iter(manifest["files"]))]["sha256"] = "0"*64
        records["manifest.json"] = json.dumps(manifest).encode()
        with zipfile.ZipFile(path, "w") as archive:
            for name, value in records.items():
                archive.writestr(name, value)
        with self.assertRaisesRegex(ValueError, "校验失败"):
            self.service.preview(job)

    def test_chunk_upload_checks_auth_csrf_size_and_offset(self):
        self.b.app.testing = True
        client = self.b.app.test_client()
        with patch.object(self.b, "require_auth", return_value=False):
            self.assertEqual(client.get("/api/reader/backups/" + "1"*32).status_code, 401)
        with patch.object(self.b, "require_auth", return_value=True), patch.object(self.b, "csrf_token", return_value="test"):
            self.assertEqual(client.post("/api/reader/backups", json={"kind": "upload"}).status_code, 403)
            headers = {"X-CSRF-Token": "test"}
            response = client.post("/api/reader/backups", json={"kind": "upload"}, headers=headers)
            identity = response.json["id"]
            url = "/api/reader/backups/" + identity
            headers["X-Upload-Offset"] = "0"
            self.assertEqual(client.put(url, data=b"123", headers=headers).json["offset"], 3)
            self.assertEqual(client.put(url, data=b"123", headers=headers).status_code, 409)
            self.assertEqual(client.put(url, data=b"x"*(4*1024*1024+1), headers=headers).status_code, 413)

    def selected_archive(self, items):
        job = self.service.new('selected')
        self.service.export(job, {self.book['id']: items})
        self.service.preview(job)
        return job

    def test_backup_downloads_preserve_bytes_and_ranges_without_http_caching(self):
        client, book_url = self.reader_client()
        job = self.selected_archive(["source", "reading", "txt_backup"])
        archive = self.service.root / job["id"] / "backup.zip"
        original = self.b.book_dir(self.book["id"]) / ".source-before-edit"
        for url, path in ((f"/api/reader/backups/{job['id']}/download", archive),
                          (book_url + "/text-backup?download=1", original)):
            for status, extra in ((200, {}), (206, {"Range": "bytes=1-7"})):
                with client.get(url, headers={"Accept-Encoding": "gzip", **extra}) as response:
                    self.assertEqual(response.status_code, status)
                    self.assertEqual(response.data, path.read_bytes() if status == 200 else path.read_bytes()[1:8])
                    self.assertNotIn("Content-Encoding", response.headers)
                    self.assertTrue(response.cache_control.private and response.cache_control.no_store)

    def test_each_backup_item_excludes_unselected_data(self):
        expected = {'source': 'source.txt', 'reading': 'book.json',
                    'txt_backup': '.source-before-edit', 'audio': 'audio-refs.json'}
        self.add_audio()
        for item, filename in expected.items():
            with self.subTest(item=item):
                job = self.selected_archive([item])
                with zipfile.ZipFile(self.service.root / job['id'] / 'backup.zip') as archive:
                    names = {Path(name).name for name in archive.namelist()}
                    self.assertIn(filename, names)
                    for other, excluded in expected.items():
                        if other != item:
                            self.assertNotIn(excluded, names)
                    self.assertEqual(job['books'][0]['items'], [item])

    def test_partial_restore_does_not_parse_or_rewrite_unselected_bookmarks(self):
        directory = self.b.book_dir(self.book["id"])
        marks = directory / "bookmarks.json"
        marks.write_bytes(b"damaged, still recoverable")
        inode = marks.stat().st_ino
        job = self.selected_archive(["txt_backup"])
        self.service.restore(job, self.book["id"], job["books"][0]["token"], True, ["txt_backup"])
        self.assertEqual(marks.stat().st_ino, inode)
        self.assertEqual(marks.read_bytes(), b"damaged, still recoverable")

    def test_health_and_backup_agree_on_current_and_stale_bookmarks(self):
        client, url = self.reader_client()
        directory = self.b.book_dir(self.book["id"])
        marks = directory / "bookmarks.json"
        for revision, invalid in (("old", False), (self.book["content_revision"], True)):
            self.b.write_json_atomic(marks, [{"id": "mark", "chapter": 3, "sentence": 1,
                                              "quote": "摘录", "content_revision": revision}])
            rows = client.get(url + "/health?detail=1").json["checks"]
            self.assertEqual(next(row["problem"] for row in rows if row["label"] == "书签"), invalid)
            if invalid:
                with self.assertRaisesRegex(ValueError, "书签"):
                    self.selected_archive(["reading"])
            else:
                self.selected_archive(["reading"])

    def test_partial_restore_preserves_unselected_items(self):
        row = self.add_audio()
        job = self.selected_archive(['txt_backup'])
        directory = self.b.book_dir(self.book['id'])
        (directory / '.source-before-edit').write_text('新的原文备份')
        counts = self.b.book_tts_sentence_index_path(self.book["id"])
        counts.write_text('{"chapters":{}}')
        search = directory / 'search.sqlite3'
        search.write_bytes(b'index')
        inodes = [path.stat().st_ino for path in (counts, search)]
        self.service.compare(job)
        original = self.b.read_book_record(self.book['id'])
        self.service.restore(job, self.book['id'], job['books'][0]['token'], True, ['txt_backup'])
        self.assertEqual((directory / '.source-before-edit').read_text(), '修改前原文')
        self.assertEqual(self.b.read_book_record(self.book['id']), original)
        self.assertEqual([path.stat().st_ino for path in (counts, search)], inodes)
        self.assertEqual(self.service.current_refs(self.book['id'])[0]['cache_key'], row['cache_key'])
        self.assertEqual((directory / 'source.txt').read_text(), '第一句。第二句。')

    def test_audio_merge_deduplicates_and_preserves_other_sentences(self):
        row = self.add_audio()
        job = self.selected_archive(['audio'])
        other = {**row, 'sentence_index': 1, 'sentence_text': '第二句。', 'cache_key': 'd'*64}
        self.b.tts_cache_path(other['cache_key'], 'm4a').write_bytes(b'other-audio')
        conn = self.b.open_tts_offline_db()
        with conn:
            conn.execute('INSERT INTO offline_tts_refs VALUES (?,?,?,?,?,?,?,?,?,?)', tuple(other.values()))
        conn.close()
        self.service.compare(job)
        self.assertEqual(job['books'][0]['merge_issue'], '')
        self.service.restore(job, self.book['id'], job['books'][0]['token'], True, ['audio'])
        self.assertEqual(len(self.service.current_refs(self.book['id'])), 2)
        self.service.restore(job, self.book['id'], job['books'][0]['token'], True, ['audio'])
        self.assertEqual(len(self.service.current_refs(self.book['id'])), 2)

    def test_audio_conflict_requires_explicit_replace_and_changed_body_requires_matching_source(self):
        self.add_audio()
        job = self.selected_archive(['source', 'reading', 'audio'])
        conn = self.b.open_tts_offline_db()
        with conn:
            conn.execute("UPDATE offline_tts_refs SET chapter_hash=?", ('e'*64,))
        conn.close()
        self.service.compare(job)
        self.assertTrue(job['books'][0]['merge_issue'])
        with self.assertRaisesRegex(ValueError, '无法合并'):
            self.service.restore(job, self.book['id'], job['books'][0]['token'], True, ['audio'])
        self.service.restore(job, self.book['id'], job['books'][0]['token'], True, ['audio'], 'replace')
        self.assertEqual(self.service.current_refs(self.book['id'])[0]['chapter_hash'], 'a'*64)
        changed = self.b.read_book_record(self.book['id'])
        changed['chapters'][0]['text'] = '不同正文。'
        self.b.write_book_record(changed)
        self.service.compare(job)
        with self.assertRaisesRegex(ValueError, '不一致'):
            self.service.restore(job, self.book['id'], job['books'][0]['token'], True, ['audio'], 'replace')
        self.service.restore(job, self.book['id'], job['books'][0]['token'], True, ['source', 'reading', 'audio'], 'replace')
        self.assertEqual(self.b.read_book_record(self.book['id'])['chapters'][0]['text'], '第一句。第二句。')

    def test_source_only_can_restore_a_missing_book_without_other_records(self):
        job = self.selected_archive(['source'])
        shutil.rmtree(self.b.book_dir(self.book['id']))
        self.service.restore(job, self.book['id'], '', False, ['source'])
        book = self.b.read_book_record(self.book['id'])
        self.assertEqual(book['progress'], {'chapter': 0, 'sentence': 0})
        self.assertIn('第一句。', book['chapters'][0]['text'])
        self.assertFalse((self.b.book_dir(self.book['id']) / '.source-before-edit').exists())

    def test_server_files_survive_restart_and_expire_without_access_renewal(self):
        import time
        job = self.selected_archive(['source'])
        restarted = type(self.service)(self.b)
        self.assertEqual(restarted.list_jobs()[0]['id'], job['id'])
        expiry = restarted.get(job['id'])['expires_at']
        restarted.get(job['id'])
        self.assertEqual(restarted.get(job['id'])['expires_at'], expiry)
        with patch('time.time', return_value=expiry + 1):
            self.assertEqual(restarted.list_jobs(), [])
        self.assertFalse((self.service.root / job['id']).exists())

    def test_estimate_deduplicates_audio_and_never_calls_models(self):
        row = self.add_audio()
        other = {**row, 'sentence_index': 1}
        conn = self.b.open_tts_offline_db()
        with conn:
            conn.execute('INSERT INTO offline_tts_refs VALUES (?,?,?,?,?,?,?,?,?,?)', tuple(other.values()))
        conn.close()
        value = self.service.estimate({self.book['id']: ['audio']})
        self.assertEqual(value, 2048 + 10 + 2 * (len('第一句。'.encode()) + 450))

    def test_source_change_keeps_old_bookmark_as_stale_and_unpins_without_deleting_audio(self):
        row = self.add_audio()
        job = self.selected_archive(['source'])
        directory = self.b.book_dir(self.book['id'])
        (directory / 'source.txt').write_text('新的正文。')
        self.service.compare(job)
        self.service.restore(job, self.book['id'], job['books'][0]['token'], True, ['source'])
        current = self.b.read_book_record(self.book['id'])
        marks = json.loads((directory / 'bookmarks.json').read_text())
        self.assertNotEqual(current['content_revision'], marks[0]['content_revision'])
        self.assertEqual(self.b.book_summary(current)['audio_revision'], current['content_revision'])
        self.assertEqual(marks[0]['quote'], '第二句。')
        self.assertEqual(self.service.current_refs(self.book['id']), [])
        self.assertTrue(self.b.tts_cache_path(row['cache_key'], 'm4a').exists())

    def test_legacy_archive_is_listed_after_restart_and_can_restore_selected_items(self):
        job = self.selected_archive(['source', 'reading', 'txt_backup'])
        path = self.service.root / job['id'] / 'backup.zip'
        with zipfile.ZipFile(path) as archive:
            records = {name: archive.read(name) for name in archive.namelist()}
        manifest = json.loads(records['manifest.json'])
        descriptor = f"books/{self.book['id']}/descriptor.json"
        del records[descriptor]
        del manifest['files'][descriptor]
        manifest['books'][0]['files'].remove(descriptor)
        manifest.update(format='trans-reading-1', kind='light')
        for key in ('items', 'source_sha256', 'layout_key'):
            manifest['books'][0].pop(key)
        records['manifest.json'] = json.dumps(manifest).encode()
        with zipfile.ZipFile(path, 'w') as archive:
            for name, data in records.items():
                archive.writestr(name, data)
        (path.parent / 'job.json').unlink()
        service = type(self.service)(self.b)
        loaded = service.get(job['id'])
        service.preview(loaded)
        self.assertIn('reading', loaded['books'][0]['items'])
        service.restore(loaded, self.book['id'], loaded['books'][0]['token'], True, ['reading'])
        self.assertEqual(self.b.read_book_record(self.book['id'])['progress']['sentence'], 1)
