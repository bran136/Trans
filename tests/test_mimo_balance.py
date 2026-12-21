"""MiMo account queries with isolated data and simulated HTTP responses."""
import unittest
from unittest.mock import Mock, patch

from app_fixture import isolated_app


class MimoBalanceTests(unittest.TestCase):
    def setUp(self):
        self.b = self.enterContext(isolated_app())
        self.b.app.testing = True
        self.enterContext(patch.object(self.b, "require_auth", return_value=True))
        self.b.save_dotenv_values({"MIMO_API_KEY": "sk-test", "MIMO_BALANCE_URL": "https://example.org"})
        self.client = self.b.app.test_client()
        self.get = self.enterContext(patch.object(self.b.requests, "get"))
        self.response = Mock(status_code=200)
        self.response.json.return_value = {"balance_infos": [
            {"currency": "CNY", "total_available": "10.10", "frozen_balance": "0.20"}
        ]}
        self.get.return_value = self.response
        self.url = "/api/reader/mimo-balance"

    def test_official_endpoint_replaces_cookie_and_caches_available_balance(self):
        state = self.b.MIMO_BALANCE_STATE_FILE
        state.write_text('{"version":1,"cookies":{"userId":"old"},"auth_expired":true}')
        with patch.object(self.b.time, "time", return_value=1700000000):
            first = self.client.get(self.url).json["balance"]
        self.assertEqual(first["total_balance"], "9.90")
        with patch.object(self.b.time, "time", return_value=1700000005):
            cached = self.client.get(self.url).json
            self.assertEqual(cached["balance"], first)
            self.assertEqual(cached["refresh_after"], 895)
        self.get.assert_called_once()
        args, kwargs = self.get.call_args
        self.assertEqual(args, ("https://api.xiaomimimo.com/v1/platform/balance",))
        self.assertFalse(kwargs["allow_redirects"])
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer sk-test")
        self.assertNotIn("Cookie", kwargs["headers"])
        self.assertNotIn("cookies", state.read_text())
        self.assertNotIn("sk-test", state.read_text())
        with patch.object(self.b.time, "time", return_value=1700000010):
            refreshed = self.client.get(self.url + "?force=1").json["balance"]
        self.assertEqual(refreshed, {**first, "updated_at": 1700000010})
        self.response.json.return_value["balance_infos"][0]["total_available"] = "0.20"
        self.assertEqual(self.client.get(self.url + "?force=1").json["balance"]["total_balance"], "0.00")

    def test_errors_preserve_only_same_key_snapshot(self):
        self.client.get(self.url)
        self.response.json.return_value = {"balance_infos": []}
        result = self.client.get(self.url + "?force=1").json
        self.assertEqual(result["code"], "invalid_response")
        self.assertEqual(result["balance"]["total_balance"], "9.90")
        self.b.save_dotenv_values({"MIMO_API_KEY": "sk-new"})
        self.response.status_code = 401
        self.response.text = "sk-new"
        result = self.client.get(self.url).json
        self.assertEqual(result["code"], "invalid_key")
        self.assertIsNone(result["balance"])
        self.assertNotIn("sk-new", str(result))

    def test_key_changed_during_query_discards_result(self):
        def change_key(*args, **kwargs):
            self.b.save_dotenv_values({"MIMO_API_KEY": "sk-new"})
            return self.response

        self.get.side_effect = change_key
        self.assertEqual(self.client.get(self.url).json["code"], "config_changed")
        self.assertFalse(self.b.MIMO_BALANCE_STATE_FILE.exists())
