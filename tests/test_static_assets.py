"""Regression tests for template fingerprints and versioned public assets."""
import gzip
import hashlib
import os
import unittest
import zipfile
from email.utils import formatdate
from pathlib import Path
from unittest.mock import patch

from flask import request

from app_fixture import isolated_app


class StaticAssetTests(unittest.TestCase):
    def setUp(self):
        self.b = self.enterContext(isolated_app())
        self.b.app.testing = True
        self.client = self.b.app.test_client()
        self.root = self.b.BASE_DIR / "static"
        self.root.mkdir()
        self.script = self.root / "reader.js"
        self.data = b"const text = 'hello';\n" * 300
        self.script.write_bytes(self.data)

    def url(self, filename="reader.js"):
        with self.b.app.test_request_context("/"):
            return self.b.inject_asset_url()["asset_url"](filename)

    def test_digest_compatible_and_reused_until_replacement_or_creation(self):
        second = self.root / "reader.css"
        paths = (self.script, second)
        expected = hashlib.sha256(b"seedstatic/reader.js\0" + self.data +
                                  b"\0static/reader.css\0missing\0").hexdigest()[:8]
        self.assertEqual(self.b.content_fingerprint(paths, 8, "seed"), expected)
        original = self.url()
        with patch.object(Path, "read_bytes", side_effect=AssertionError("read unchanged file")):
            self.assertEqual(self.b.content_fingerprint(paths, 8, "seed"), expected)
            self.assertEqual(self.url(), original)
        second.write_bytes(b"body {}")
        self.assertNotEqual(self.b.content_fingerprint(paths, 8, "seed"), expected)
        stamp = self.script.stat().st_mtime_ns
        second.write_bytes(self.data.upper())
        os.utime(second, ns=(stamp, stamp))
        second.replace(self.script)
        self.assertNotEqual(self.url(), original)
        date = formatdate(stamp / 1e9, usegmt=True)
        with self.client.get(original, headers={"If-Modified-Since": date}) as response:
            self.assertEqual((response.status_code, response.data), (200, self.data.upper()))
        for url in (original, "/static/reader.js", "/static/reader.js?v=bogus"):
            with self.client.get(url, headers={"Accept-Encoding": "gzip"}) as response:
                self.assertEqual(gzip.decompress(response.data), self.data.upper())
                self.assertNotIn("immutable", response.headers["Cache-Control"])

    def test_versioned_scripts_and_styles_negotiate_gzip_and_cache_privately(self):
        for filename in ("reader.js", "reader.css", "vendor/codemirror/editor.min.mjs"):
            path = self.root / filename
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(self.data)
            url = self.url(filename)
            with self.client.get(url, headers={"Accept-Encoding": "br, gzip"}) as response:
                self.assertEqual(response.headers["Content-Encoding"], "gzip")
                self.assertIn("Accept-Encoding", response.vary)
                self.assertTrue(response.cache_control.private)
                self.assertTrue(response.cache_control.immutable)
                self.assertLess(response.content_length, len(self.data))
                self.assertEqual(gzip.decompress(response.data), self.data)
        for encoding in ("br", "gzip;q=0", "gzip;q=0.5, identity;q=1"):
            with self.client.get(url, headers={"Accept-Encoding": encoding}) as response:
                self.assertEqual(response.data, self.data)
                self.assertIn("Accept-Encoding", response.vary)
        self.assertEqual(self.client.get(url, headers={"Accept-Encoding": "*;q=0"}).status_code, 406)

    def test_conditional_requests_and_ranges_use_the_selected_representation(self):
        url = self.url()
        headers = {"Accept-Encoding": "gzip"}
        with self.client.get(url, headers=headers) as response:
            tag = response.headers["ETag"]
            size = response.content_length
        head = self.client.head(url, headers=headers)
        self.assertEqual((head.data, head.content_length, head.headers["ETag"]), (b"", size, tag))
        cached = self.client.get(url, headers={**headers, "If-None-Match": tag})
        self.assertEqual((cached.status_code, cached.data), (304, b""))
        self.assertIn("Accept-Encoding", cached.vary)
        with self.client.get(url, headers={"If-None-Match": tag}) as plain:
            self.assertEqual((plain.status_code, plain.data), (200, self.data))
            self.assertNotEqual(plain.headers["ETag"], tag)
        with self.client.get(url, headers={**headers, "Range": "bytes=2-6"}) as partial:
            self.assertEqual((partial.status_code, partial.data), (206, self.data[2:7]))
            self.assertEqual(partial.headers["Content-Range"], f"bytes 2-6/{len(self.data)}")
            self.assertNotIn("Content-Encoding", partial.headers)

    def test_static_folder_and_path_boundaries(self):
        url = self.url()
        self.assertEqual(self.client.get("/static/../app.py?v=bad").status_code, 404)
        self.b.app.static_folder = str(self.root / "other")
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_versioned_assets_never_cache_errors(self):
        font = "/static/fonts/book.woff2?v=1"
        for url, headers, status in ((font, {}, 404), (self.url(), {"If-Match": '"old"'}, 412)):
            with self.client.get(url, headers=headers) as response:
                self.assertEqual(response.status_code, status)
                self.assertTrue(response.cache_control.no_store)
                self.assertFalse(response.cache_control.immutable)
        (self.root / "fonts").mkdir()
        (self.root / "fonts/book.woff2").write_bytes(b"font")
        with self.client.get(font) as response:
            self.assertTrue(response.cache_control.public and response.cache_control.immutable)

    def test_backup_page_and_private_book_images(self):
        identity = "a" * 32
        self.b.write_book_record(dict(id=identity, title="试读", format="epub", stored_name="demo.epub",
                                      chapters=[{"title": "第一章"}], cover_name="cover.jpg"))
        directory = self.b.book_dir(identity)
        (directory / "cover.jpg").write_bytes(b"cover")
        with zipfile.ZipFile(directory / "demo.epub", "w") as archive:
            archive.writestr("image.jpg", b"image")
        (self.b.BASE_DIR / "templates").mkdir()
        (self.b.BASE_DIR / "templates/reader_backup.html").write_text("{{ csrf_token() }}")
        with patch.object(self.b, "require_auth", return_value=True):
            page = self.client.get("/reader/backup")
            self.assertEqual(page.status_code, 200)
            self.assertTrue(page.cache_control.no_store)
            for name in ("cover", "assets/image.jpg"):
                url = f"/api/books/{identity}/{name}"
                with self.client.get(url, headers={"Accept-Encoding": "gzip"}) as image:
                    self.assertEqual(image.status_code, 200)
                    self.assertTrue(image.cache_control.private and image.cache_control.no_cache)
                    self.assertNotIn("Content-Encoding", image.headers)

    def test_public_assets_do_not_depend_on_the_session_cookie(self):
        with self.client.session_transaction() as session:
            session.permanent = True
        with self.client.get(self.url(), headers={"Accept-Encoding": "gzip"}) as script:
            self.assertNotIn("Cookie", script.vary)
            self.assertNotIn("Set-Cookie", script.headers)
        page = self.client.get("/api/books")
        self.assertIn("Cookie", page.vary)
        self.assertIn("Set-Cookie", page.headers)

    def test_books_negotiate_gzip_without_changing_auth_or_caching(self):
        headers = {"Accept-Encoding": "gzip"}
        response = self.client.get("/api/books", headers=headers)
        self.assertEqual(response.status_code, 401)
        self.assertNotIn("Content-Encoding", response.headers)
        books = [{"title": f"测试书 {i}"} for i in range(100)]
        with patch.object(self.b, "require_auth", return_value=True), \
                patch("reader_api.load_book_index_or_rebuild", return_value=books):
            original = self.client.get("/api/books")
            packed = self.client.get("/api/books", headers=headers)
            self.assertEqual(gzip.decompress(packed.data), original.data)
            self.assertLess(packed.content_length, original.content_length)
            self.assertEqual(packed.content_length, len(packed.data))
            self.assertTrue(packed.cache_control.no_store)
            self.assertIn("Accept-Encoding", original.vary)
            self.assertIn("Accept-Encoding", packed.vary)
            for extra in ({"Accept-Encoding": "gzip;q=0"}, {"Range": "bytes=0-100"}):
                self.assertEqual(self.client.get("/api/books", headers={**headers, **extra}).data, original.data)
            full = self.client.get("/api/books", headers={"Range": "bytes=0-100", "Accept-Encoding": "gzip, identity;q=0"})
            self.assertEqual((full.status_code, gzip.decompress(full.data)), (200, original.data))
            books.clear()
            for encoding, status in (("*;q=0", 406), ("gzip, identity;q=0", 200)):
                small = self.client.get("/api/books", headers={"Accept-Encoding": encoding})
                self.assertEqual(small.status_code, status)
                if status == 200:
                    self.assertEqual(small.headers["Content-Encoding"], "gzip")

    def test_only_complete_unencoded_content_json_is_compressed(self):
        app = self.b.app
        response = app.response_class
        large = b'["' + b"a" * 4000 + b'"]'
        headers = {"Accept-Encoding": "gzip"}
        for path in ("/login", "/api/security", "/api/bootstrap", "/api/reader/backups"):
            with app.test_request_context(path, headers=headers):
                self.assertIsNotNone(request.endpoint)
                data = response(large, mimetype="application/json")
                self.assertEqual(self.b.compress_json(data).data, large)
        with app.test_request_context("/api/books", headers=headers):
            for data in (response(b"{}", mimetype="application/json"), response(large, mimetype="audio/mp4"),
                         response(large, mimetype="application/json", status=206),
                         response(large, mimetype="application/json", headers={"Cache-Control": "no-transform"}),
                         response(large, mimetype="application/json", headers={"Content-Encoding": "br"})):
                raw = data.data
                self.assertEqual(self.b.compress_json(data).data, raw)
            stream = response(iter([large]), mimetype="application/json")
            self.assertTrue(self.b.compress_json(stream).is_streamed)
