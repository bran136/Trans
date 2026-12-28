"""Settings changes and account-scoped balance reads using disposable data."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import unittest
from unittest.mock import Mock, patch

from flask import request

from app_fixture import isolated_app


class ToolSettingsTests(unittest.TestCase):
    def setUp(self):
        self.b = self.enterContext(isolated_app())
        self.b.app.testing = True
        self.enterContext(patch.object(self.b, "require_auth", return_value=True))
        self.enterContext(patch.object(self.b, "csrf_token", return_value="test-csrf"))
        self.enterContext(patch.object(self.b, "schedule_tts_cache_stats_refresh"))
        self.enterContext(patch.object(self.b, "public_reader_tts_config", return_value={}))

    def put(self, path, payload):
        return self.b.app.test_client().put(path, json=payload, headers={"X-CSRF-Token": "test-csrf"})

    def test_overlapping_translation_and_audio_updates_preserve_both(self):
        entered, release = Event(), Event()
        original = self.b.request_json_object

        def read_body():
            if request.path == "/api/reader/tts-config":
                entered.set()
                self.assertTrue(release.wait(5))
            return original()

        with patch.object(self.b, "request_json_object", side_effect=read_body), ThreadPoolExecutor(1) as pool:
            audio = pool.submit(self.put, "/api/reader/tts-config", {"enabled": True, "chunk_chars": 410})
            try:
                self.assertTrue(entered.wait(5))
                self.assertEqual(self.put("/api/config", {"google": {"enabled": False}}).status_code, 200)
            finally:
                release.set()
            self.assertEqual(audio.result().status_code, 200)
        saved = self.b.load_config()
        self.assertFalse(saved["google"]["enabled"])
        self.assertEqual(saved["reader_tts"]["chunk_chars"], 410)
        self.assertTrue(self.b.DEFAULT_CONFIG["google"]["enabled"])

    def test_pasted_unicode_separators_in_speech_style_survive_save_and_reload(self):
        b = self.b
        style = "沉稳\u2028语速适中\u2029放松"
        b.update_reader_tts_config(b.load_config(), {"enabled": True, "style_prompt": style})
        b.save_dotenv_values({"DEEPSEEK_API_KEY": "test-second"})
        b.os.environ.pop("MIMO_TTS_STYLE_PROMPT")
        b.load_dotenv()
        self.assertEqual(b.load_config()["reader_tts"]["style_prompt"], style)

    def test_failed_dotenv_write_preserves_password_and_both_settings_files(self):
        b = self.b
        b.save_dotenv_values({"DEEPSEEK_API_KEY": "test-first"})
        before = b.load_config()
        env = (b.BASE_DIR / ".env").read_bytes()
        with patch.object(b, "write_private_text_atomic", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                b.update_app_password(b.load_config(), "replacement-test-password")
            result = self.put("/api/config", {"deepseek": {"enabled": True, "timeout": 80, "api_key": "test-second"}})
            self.assertEqual(result.status_code, 400)
        self.assertEqual(b.load_config(), before)
        self.assertEqual((b.BASE_DIR / ".env").read_bytes(), env)

    def test_balance_cache_and_rate_limit_follow_key_and_gateway(self):
        b = self.b
        client = b.app.test_client()
        url = "/api/deepseek/balance"
        b.save_dotenv_values({"DEEPSEEK_API_KEY": "test-first"})
        reply = Mock()
        with patch.object(b.requests, "get", return_value=reply) as get:
            for index, value in enumerate(("12.34", "0.00", "1.00")):
                if index == 1:
                    b.save_dotenv_values({"DEEPSEEK_API_KEY": "test-second"})
                if index == 2:
                    b.save_dotenv_values({"DEEPSEEK_BASE_URL": "https://api.deepseek.com/v1"})
                reply.json.return_value = {"balance_infos": [{"currency": "CNY", "total_balance": value}]}
                with patch.object(b.time, "time", return_value=1700000000):
                    self.assertEqual(client.get(url).json["balance"]["total_balance"], value)
                with patch.object(b.time, "time", return_value=1700000010):
                    data = client.get(url).json
                self.assertEqual(data["balance"]["total_balance"], value)
                self.assertEqual(data["refresh_after"], 890)
                self.assertEqual(get.call_count, index + 1)

    def test_old_balance_response_cannot_replace_a_newer_account(self):
        b = self.b
        url = "/api/deepseek/balance"
        b.save_dotenv_values({"DEEPSEEK_API_KEY": "test-first"})

        def query(*args, headers, **kwargs):
            old = headers["Authorization"] == "Bearer test-first"
            if old:
                b.save_dotenv_values({"DEEPSEEK_API_KEY": "test-second"})
                self.assertEqual(b.app.test_client().get(url).status_code, 200)
            reply = Mock()
            reply.json.return_value = {"balance_infos": [{"currency": "CNY", "total_balance": "8" if old else "2"}]}
            return reply

        with patch.object(b.requests, "get", side_effect=query) as get:
            client = b.app.test_client()
            self.assertNotIn("balance", client.get(url).json)
            self.assertEqual(client.get(url).json["balance"]["total_balance"], "2")
            self.assertEqual(get.call_count, 2)
