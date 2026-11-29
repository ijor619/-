"""Tests for read-only Telegram Mini App API; no broker or external calls."""
import hashlib
import hmac
import json
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import urlencode

from aiohttp.test_utils import AioHTTPTestCase

from miniapp.server import create_app, verify_init_data, _mine, _edge


TOKEN = "123456:some-test-telegram-token"


def signed_data(uid: int = 123, timestamp: int | None = None) -> str:
    fields = {
        "auth_date": str(int(time.time()) if timestamp is None else timestamp),
        "query_id": "AAHFake",
        "user": json.dumps({"id": uid, "first_name": "Test"}, separators=(",", ":")),
    }
    check = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    key = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(key, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


class TelegramAuthTests(unittest.TestCase):
    def test_valid_signed_init_data(self):
        self.assertEqual(verify_init_data(signed_data(), TOKEN), 123)

    def test_bad_signature_rejected(self):
        with self.assertRaises(ValueError):
            verify_init_data(signed_data().replace("Test", "Evil"), TOKEN)

    def test_expired_data_rejected(self):
        with self.assertRaises(ValueError):
            verify_init_data(signed_data(timestamp=int(time.time()) - 90_000), TOKEN)

    def test_duplicate_auth_values_rejected(self):
        with self.assertRaises(ValueError):
            verify_init_data(signed_data() + "&user=%7B%7D", TOKEN)

    def test_no_token_rejected(self):
        with self.assertRaises(ValueError):
            verify_init_data(signed_data(), "")

    def test_user_isolation_and_no_private_fields(self):
        ideas = [
            {"id": "a", "deliveries": [{"uid": 123, "chat_id": 456}]},
            {"id": "b", "deliveries": [{"uid": 999, "chat_id": 888}]},
        ]
        mine = _mine(ideas, 123)
        self.assertEqual([x["id"] for x in mine], ["a"])
        self.assertEqual(_edge(mine, Path("/nonexistent"))["count"], 0)


class MiniAppApiTests(AioHTTPTestCase):
    async def get_application(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        path = Path(self.temp.name) / "ideas.json"
        data = {"version": 1, "ideas": [
            {"id": "my1", "ticker": "PLZL", "direction": 1, "status": "stop",
             "setup": "breakout", "confidence": 80, "created_ts": time.time() - 200,
             "trigger_ts": time.time() - 100, "realized_r": -1.2,
             "stop": 95, "trigger": 100, "target1": 110,
             "deliveries": [{"uid": 123, "chat_id": 555}]},
            {"id": "secret", "ticker": "YDEX", "direction": 1, "status": "target",
             "setup": "breakout", "confidence": 90, "created_ts": time.time() - 100,
             "trigger_ts": time.time() - 90, "realized_r": 1.5,
             "deliveries": [{"uid": 999, "chat_id": 999}]},
        ]}
        path.write_text(json.dumps(data), encoding="utf-8")
        return create_app(bot_token=TOKEN, journal_path=str(path))

    async def test_dashboard_denies_anonymous(self):
        response = await self.client.get("/api/dashboard")
        self.assertEqual(response.status, 401)

    async def test_dashboard_returns_only_owner_ideas_and_never_order_api(self):
        response = await self.client.get("/api/dashboard", headers={
            "X-Telegram-Init-Data": signed_data(uid=123)})
        self.assertEqual(response.status, 200)
        data = await response.json()
        self.assertEqual([x["id"] for x in data["ideas"]], ["my1"])
        self.assertNotIn("secret", json.dumps(data))
        self.assertNotIn("chat_id", json.dumps(data))
        self.assertFalse(data["trading_enabled"])
        self.assertEqual(data["mode"], "read-only")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual((await self.client.post("/api/orders", headers={"X-Telegram-Init-Data": signed_data()})).status, 404)

    async def test_home_and_js_serve_without_secret(self):
        response = await self.client.get("/")
        self.assertEqual(response.status, 200)
        self.assertIn("StockBot Terminal", await response.text())
        script = await self.client.get("/app.js")
        self.assertEqual(script.status, 200)
        self.assertNotIn(TOKEN, await script.text())


if __name__ == "__main__":
    unittest.main()
