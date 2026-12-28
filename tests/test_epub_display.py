"""Presentation must preserve the canonical sentences and cached chapter data."""
import json
import unittest
from unittest.mock import patch
import zipfile

from app_fixture import isolated_app


class EpubDisplayTests(unittest.TestCase):
    def setUp(self):
        self.b = self.enterContext(isolated_app())
        self.b.app.testing = True
        self.enterContext(patch.object(self.b, "schedule_tts_cache_stats_refresh"))
        self.enterContext(patch.object(self.b, "require_auth", return_value=True))
        self.book = {"id": "1" * 32, "title": "试读", "format": "epub", "stored_name": "test.epub",
                     "content_revision": "rev1", "chapters": [{"title": "第一章", "href": "one.htm"}]}
        self.b.write_book_record(self.book)
        self.source = self.b.book_dir(self.book["id"]) / "test.epub"
        self.client = self.b.app.test_client()

    def display(self, body):
        with zipfile.ZipFile(self.source, "w") as zf:
            zf.writestr("META-INF/container.xml", '<container><rootfile full-path="book.opf"/></container>')
            zf.writestr("book.opf", '<package><manifest><item id="a" href="art.htm" media-type="text/html"/>'
                        '<item id="b" href="one.htm" media-type="text/html"/></manifest>'
                        '<spine><itemref idref="a"/><itemref idref="b"/></spine></package>')
            zf.writestr("art.htm", '<svg><image xlink:href="art.jpg"/></svg>')
            zf.writestr("art.jpg", b"test-only")
            zf.writestr("notes.xhtml", '<aside id="n" role="doc-footnote"><p>跨文件注释。</p></aside>')
            zf.writestr("style.css", ".ref {vertical-align:super} .title {color:#369; text-align:center}")
            zf.writestr("one.htm", '<head><link href="style.css" rel="stylesheet"/></head><body>' + body + '</body>')
        with self.b.app.test_request_context():
            original = self.b.chapter_payload(self.book, 0, include_book=False)["chapter"]
        cache = self.b.book_chapter_cache_path(self.book["id"], 0)
        previous = cache.read_bytes()
        result = self.client.get(f'/api/books/{self.book["id"]}/chapters/0').json["chapter"]
        self.assertEqual(previous, cache.read_bytes())
        def sentences(chapter):
            return [(s["index"], s["text"]) for p in chapter["paragraphs"] for s in p.get("sentences", [])]
        self.assertEqual(sentences(original), sentences(result))
        self.assertNotIn("runs", str(original))
        self.assertTrue(result["paragraphs"][0]["src"].endswith("/art.jpg"))
        return result, [run for p in result["paragraphs"] for s in p.get("sentences", []) for run in s.get("runs", [])]

    def test_health_repairs_only_bad_epub_cache_and_preserves_rich_text(self):
        self.display('<p>有<strong>重点</strong>的正文。</p>')
        identity = self.book["id"]
        url = f"/api/books/{identity}"
        self.b.upsert_book_index(self.b.read_book_record(identity))
        with self.client.session_transaction() as session:
            session["csrf_token"] = "x" * 32
        self.client.environ_base["HTTP_X_CSRF_TOKEN"] = "x" * 32
        passage = dict(chapter=0, sentence=0, start=1, last=0, end=4, quote="重点的", content_revision="rev1")
        self.assertEqual(self.client.post(url + "/highlights", json=passage).status_code, 200)
        cache = self.b.book_chapter_cache_path(identity, 0)
        original = self.source.read_bytes()
        (cache.parent.parent / "search-revision").write_text("rev1")
        good = cache.read_bytes()
        cache.write_text(json.dumps(dict(json.loads(good), index=5, text="其他章", char_count=3)))
        self.assertTrue(self.client.get(url + "/chapters/0").json["chapter"]["epub"])
        self.assertEqual(cache.read_bytes(), good)
        cache.write_text("{")
        health = url + "/health?detail=1"
        result = self.client.get(health).json
        self.assertEqual([row["code"] for row in result["checks"] if row["problem"]], ["chapters"])
        cache.write_bytes(good)
        self.assertEqual(self.client.post(health, json={"token": result["token"]}).status_code, 409)
        self.assertEqual(cache.read_bytes(), good)
        cache.write_text("[]")
        token = self.client.get(health).json["token"]
        self.assertEqual(self.client.post(health, json={"token": token}).status_code, 200)
        self.assertFalse(cache.exists())
        report = self.client.get("/api/books?health=1").json["health"][identity]
        self.assertTrue(report["detail"])
        self.assertIsNone(report["token"])
        self.assertTrue(self.client.get(url + "/chapters/0").json["chapter"]["epub"])
        self.assertEqual(self.client.get("/api/books?health=1").json["health"][identity], report)
        self.assertEqual(cache.read_bytes(), good)
        self.assertEqual(self.source.read_bytes(), original)
        self.assertEqual(self.client.get(url + "/highlights").json["highlights"][0]["quote"], "重点的")
        # Keep the revision, number of chapters and source, change just the chapter path.
        book = self.b.read_book_record(identity)
        book["chapters"][0]["href"] = "different.htm"
        self.b.write_book_record(book)
        self.assertNotIn(identity, self.client.get("/api/books?health=1").json["health"])

    def test_health_preserves_old_cache_when_epub_member_is_corrupt(self):
        self.display("<p>original text</p>")
        identity = self.book["id"]
        self.b.upsert_book_index(self.book)
        (self.source.parent / "search-revision").write_text("rev1")
        cache = self.b.book_chapter_cache_path(identity, 0)
        cache.write_text(json.dumps(dict(json.loads(cache.read_bytes()), parser_version=-1)))
        original = cache.read_bytes()
        health = f"/api/books/{identity}/health?detail=1"
        orphan = self.b.book_chapter_cache_path(identity, 1)
        orphan.write_bytes(original)
        plan = self.client.get(health).json
        self.assertIsNotNone(plan["token"])
        self.assertTrue(any("其中 1 章无法从原书重建" in row["message"] for row in plan["checks"]))
        # Keep the member names intact, but break the ZIP checksum.
        self.source.write_bytes(self.source.read_bytes().replace(b"original text", b"damaged  text"))
        with self.client.session_transaction() as session:
            session["csrf_token"] = "x" * 32
        self.client.environ_base["HTTP_X_CSRF_TOKEN"] = "x" * 32
        self.assertEqual(self.client.post(health, json={"token": plan["token"]}).status_code, 409)
        report = self.client.get(health).json
        self.assertIsNone(report["token"])
        self.assertTrue(any(row["problem"] and "已保留" in row["message"] for row in report["checks"]))
        self.assertEqual(cache.read_bytes(), original)
        self.assertEqual(orphan.read_bytes(), original)

    def test_health_checks_every_cached_chapter_of_large_epub(self):
        identity = self.book["id"]
        with zipfile.ZipFile(self.source, "w") as zf:
            zf.writestr("one.htm", "<p>正文</p>")
        self.book["chapters"] *= 2001
        self.b.write_book_record(self.book)
        self.b.upsert_book_index(self.book)
        directory = self.b.book_chapter_cache_dir(identity)
        directory.mkdir(exist_ok=True)
        for index in range(2001):
            data = dict(index=index, parser_version=self.b.CHAPTER_CACHE_VERSION,
                        content_revision="rev1", text="正文", char_count=2)
            (directory / f"{index:06d}.json").write_text(json.dumps(data))
        health = f"/api/books/{identity}/health"
        self.assertFalse(any(c["label"] == "章节缓存" for c in self.client.get(health).json["checks"]))
        rows = self.client.get(health + "?detail=1").json["checks"]
        check = next(c for c in rows if c["label"] == "章节缓存")
        self.assertEqual(check["message"], "检查 2001 章，异常 0 章")
        self.assertFalse(check["problem"])

    def test_repeated_markers_and_images(self):
        result, runs = self.display(
            '<p>正文<sup><small>①</small></sup>。</p><ul><li>① 第一条</li></ul>'
            '<img src="art.jpg"/><p>下段<sup>①</sup>。</p><li>① 第二条</li>'
            '<svg><image xlink:href="art.jpg"/></svg><img src="https://example.org/ext.jpg"/>')
        self.assertEqual([result["notes"][r["note"]] for r in runs if "note" in r], ["① 第一条", "① 第二条"])
        self.assertEqual(sum(row.get("type") == "image" for row in result["paragraphs"]), 3)

    def test_backlinks_superscripts_and_safe_colors(self):
        result, runs = self.display(
            '<h2 class="title">章名</h2><p>数量10<sup>15</sup><a class="ref" id="r" href="#n">①</a>。</p>'
            '<p><a id="n" href="#r">①</a> 解释</p><span style="color:rgb(150, 20, 30)">强调</span>'
            '<script>unsafe()</script><span style="color:url(unsafe)">文字</span>')
        self.assertEqual(result["notes"], ["①解释"])
        self.assertEqual([r["text"] for r in runs if "note" in r], ["①"])
        self.assertTrue(any(r["text"] == "15" and "sup" in r["styles"] for r in runs))
        self.assertIn("color-336699", str(runs))
        self.assertIn("color-96141e", str(runs))
        self.assertNotIn("unsafe", str(result))

    def speech(self, result):
        with patch.object(self.b, "parse_epub_layout", side_effect=AssertionError("unexpected second parse")):
            chapter = self.b.tts_offline_chapter_data(self.book, 0, self.b.DEFAULT_CONFIG["reader_tts"])
        spoken = [(s["index"], s["text"]) for s in chapter["sentences"]]
        expected = [(s["index"], s.get("tts_text", s["text"])) for p in result["paragraphs"]
                    for s in p.get("sentences", []) if s.get("tts_text", s["text"])]
        self.assertEqual(spoken, expected)
        return spoken

    def test_only_confirmed_notes_are_silent(self):
        result, _ = self.display(
            '<p>正文<sup>①</sup>继续。</p><ul><li>① 注释。</li></ul>'
            '<ul><li>① 普通列表。</li></ul><p>未配对<sup>②</sup>与10<sup>15</sup>。</p>'
            '<ol><li>② 正文项目。</li></ol><p><a href="#chapter">①</a>跨节。</p>'
            '<h2 id="chapter">① 第一章</h2>')
        self.assertEqual(self.speech(result), [(0, "正文继续。"), (2, "① 普通列表。"),
                         (3, "未配对②与1015。"), (4, "② 正文项目。"), (5, "①跨节。"), (6, "① 第一章")])

    def test_standalone_anchor_and_multiple_note_paragraphs(self):
        result, _ = self.display(
            '<p>正文<a href="#fn" epub:type="noteref">1</a>继续。</p>'
            '<a id="fn"></a><aside epub:type="footnote"><p>第一段。</p><p>第二段。</p></aside>'
            '<p>下段<a href="#other" class="ref">②</a>。</p><p><a id="other"></a>② 解释。</p>'
            '<p>保留正文。</p>')
        self.assertEqual(result["notes"], ["第一段。\n第二段。", "② 解释。"])
        self.assertEqual(self.speech(result), [(0, "正文继续。"), (3, "下段。"), (5, "保留正文。")])

    def test_svg_stays_after_text_or_inside_sentence(self):
        result, runs = self.display('<p>段首<svg><image href="art.jpg"/></svg>段尾。</p>'
                                    '<p>末段。<svg><image href="art.jpg"/></svg></p>')
        self.assertEqual([r.get("image", r["text"]).split("/")[-1] for r in runs], ["段首", "art.jpg", "段尾。"])
        self.assertEqual(result["paragraphs"][-1]["type"], "image")
        self.assertEqual(self.speech(result), [(0, "段首段尾。"), (1, "末段。")])

    def test_parentheses_numeric_backlinks_and_external_footnote(self):
        result, _ = self.display(
            '<p>开头<sup><small id="r"><a href="one.htm#fn">(1)</a></small></sup>末尾。</p>'
            '<p id="fn"><a href="#r">(1)</a> 解释。</p>'
            '<p>附注<a epub:type="noteref" href="notes.xhtml#n">[2]</a>。</p>'
            '<p>指数10<sup><a href="#other">2</a></sup>。</p><p id="other">2 普通章节内容。</p>')
        self.assertEqual(result["notes"], ["(1)解释。", "跨文件注释。"])
        spoken = self.b.tts_offline_chapter_data(self.book, 0, self.b.DEFAULT_CONFIG["reader_tts"])
        self.assertEqual("".join(s["text"] for s in spoken["sentences"]), "开头末尾。附注。指数102。2 普通章节内容。")

    def test_duplicate_and_trailing_toc_targets_preserve_content(self):
        blocks = self.b.extract_html_content_blocks('<p>开头</p><p id="next">后文</p><div id="end"></div>', "one.htm")
        entries = [{"fragment": f, "title": "标题"} for f in ("", "", "missing", "next", "end", "end")]
        chapters = self.b.epub_document_chapters(entries, blocks)
        self.assertEqual([(c["fragment"], c["end_fragment"]) for c in chapters], [("", "next"), ("next", "")])
        self.assertEqual([c["char_count"] for c in chapters], [2, 2])
        old = dict(self.book, chapters=entries, progress={"chapter": 4, "sentence": 0})
        self.assertEqual(self.b.remap_book_progress(old, {"chapters": chapters + [{"href": "other"}]})["chapter"], 1)

    def test_epub_backup_survives_lazy_parse_and_restore(self):
        service = self.b.app.extensions["reading_backups"]
        self.b.upsert_book_index(self.book)
        self.display('<h2>原文中的不同标题</h2><p>正文<sup>①</sup>。</p><li>① 解释。</li>')
        stored = self.b.read_book_record(self.book["id"])
        self.assertEqual(stored["chapters"][0]["title"], self.book["chapters"][0]["title"])
        settings = self.b.DEFAULT_CONFIG["reader_tts"]
        profile = self.b.tts_offline_profile_key(settings)
        with self.b.app.test_request_context():
            chapter = self.b.tts_offline_chapter_data(stored, 0, settings)
        sentence = chapter["sentences"][-1]
        self.assertEqual(sentence["text"], "正文。")
        self.b.ensure_private_directory(self.b.TTS_CACHE_DIR)
        audio = self.b.tts_cache_path(sentence["cache_key"], "m4a")
        audio.write_bytes(b"test-audio")
        self.b.save_tts_offline_ref(stored["id"], chapter, sentence, profile, "m4a", size_bytes=10)
        identity = stored["id"]
        directory = self.source.parent
        counts = self.b.ensure_tts_sentence_counts(stored, settings, notify_statistics=False)[1]
        chapter_cache = self.b.book_chapter_cache_path(identity, 0)
        sentence_index = self.b.book_tts_sentence_index_path(identity)
        tracked = [self.source, self.b.book_record_path(identity), self.b.READER_INDEX_FILE, chapter_cache, sentence_index]
        before = [(path.stat().st_ino, path.stat().st_mtime_ns) for path in tracked]
        with self.client.session_transaction() as session:
            session["csrf_token"] = "x" * 32
        url = f"/api/books/{identity}/note"
        saved = self.client.put(url, json={"text": "私人随手记", "revision": ""}, headers={"X-CSRF-Token": "x" * 32})
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(before, [(path.stat().st_ino, path.stat().st_mtime_ns) for path in tracked])
        job = service.new("selected")
        service.export(job, {self.book["id"]: ["source", "reading", "audio"]})
        (directory / "note.json").unlink()
        audio.unlink()
        service.preview(job)
        self.assertEqual(service.public(job)["contents"][0]["format"], "epub")
        self.assertTrue(job["books"][0]["compatible"])
        self.enterContext(patch.object(self.b, "invalidate_tts_cache_stats"))
        service.restore(job, self.book["id"], job["books"][0]["token"], True)
        restored = self.b.read_book_record(self.book["id"])
        self.assertEqual(self.client.get(url).json["text"], "私人随手记")
        self.assertEqual(self.b.load_book_index_or_rebuild()[0]["content_revision"], restored["content_revision"])
        self.assertFalse(chapter_cache.exists())
        self.assertFalse(sentence_index.exists())
        self.assertEqual(self.b.ensure_tts_sentence_counts(restored, settings, notify_statistics=False)[1], counts)
        self.assertTrue(sentence_index.exists())
        with patch.object(self.b.reader_search.threading.Thread, "start", lambda thread: thread.run()):
            self.b.reader_search.start_index(directory, self.b.READER_DIR, lambda: self.b.read_book_record(identity),
                                             self.b.search_chapter_paragraphs, self.b.app.logger)
        self.assertTrue(self.b.reader_search.ready(directory))
        self.assertTrue(self.b.reader_search.search(directory, "正文")["results"])
        self.assertFalse(self.b.reader_search.search(directory, "私人随手记")["results"])
        with self.b.app.test_request_context():
            chapter = self.b.tts_offline_chapter_data(restored, 0, settings)
        self.assertEqual(self.b.valid_tts_offline_sentence_indexes(restored["id"], chapter, profile), {sentence["index"]})
        self.assertNotEqual(restored["content_revision"], self.book["content_revision"])
        result = self.client.get(f'/api/books/{self.book["id"]}/chapters/0').json["chapter"]
        self.assertEqual(result["notes"], ["① 解释。"])
        self.assertTrue(chapter_cache.exists())
        self.assertNotIn("tts_text", self.b.book_record_path(self.book["id"]).read_text())
