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

from miniapp.server import create_app, verify_init_data, _mine, _edge, _screener_market_snapshot
from screener import Sec
from types import SimpleNamespace
from collections import deque
from datetime import datetime, timezone, timedelta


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


class ScreenerMarketTests(unittest.TestCase):
    def make_screener(self):
        now = time.time()
        growing = Sec("PLZL", "Полюс", "u1", 100, 8e9)
        growing.last, growing.last_ts, growing.sector = 105, now - 60, "Materials"
        growing.hist.extend([(now-3600,100), (now-1860,102), (now-60,105)])
        missing = Sec("YDEX", "Яндекс", "u2", 3000, 3e9)
        return SimpleNamespace(secs={"PLZL": growing, "YDEX": missing},
                               updated=datetime.fromtimestamp(now-60, timezone(timedelta(hours=3))))

    def test_market_returns_every_instrument_with_explicit_missing_data(self):
        result = _screener_market_snapshot(self.make_screener(), "1d")
        self.assertEqual(result["state"], "ready")
        self.assertEqual(result["total"], 2)
        self.assertEqual(result["priced"], 1)
        self.assertEqual(result["with_change"], 1)
        self.assertEqual([x["ticker"] for x in result["rows"]], ["PLZL", "YDEX"])
        first, second = result["rows"]
        self.assertEqual(first["change_pct"], 5)
        self.assertEqual(first["sector"], "Materials")
        self.assertEqual(first["price"], 105)
        self.assertIsNone(second["price"])
        self.assertIsNone(second["change_pct"])

    def test_short_window_after_restart_is_unknown_not_zero(self):
        result = _screener_market_snapshot(self.make_screener(), "4h")
        self.assertEqual(result["with_change"], 0)
        self.assertIsNone(result["rows"][0]["change_pct"])

    def test_empty_and_unavailable_market_are_explicit(self):
        self.assertEqual(_screener_market_snapshot(None)["state"], "unavailable")
        empty = SimpleNamespace(secs={}, updated=None)
        self.assertEqual(_screener_market_snapshot(empty)["state"], "warming")
        with self.assertRaises(ValueError):
            _screener_market_snapshot(self.make_screener(), "vol")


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
             "reasons": ["цена у сильного уровня", "покупки превышают продажи"],
             "cautions": ["проверь суммарный риск"],
             "level_name": "VWAP", "level": 99.9,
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
        self.assertEqual(data["mode"], "paper-and-manual-journal")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual((await self.client.post("/api/orders", headers={"X-Telegram-Init-Data": signed_data()})).status, 404)

    async def test_signal_breakdown_includes_real_reasons_but_not_private_metadata(self):
        headers = {"X-Telegram-Init-Data": signed_data(uid=123)}
        ok = await self.client.get("/api/signals/my1", headers=headers)
        self.assertEqual(ok.status, 200)
        data = await ok.json()
        self.assertEqual(data["reasons"], ["цена у сильного уровня",
                                           "покупки превышают продажи"])
        self.assertEqual(data["cautions"], ["проверь суммарный риск"])
        self.assertEqual(data["level_name"], "VWAP")
        self.assertTrue(data["model_only"])
        self.assertNotIn("deliveries", data)
        self.assertNotIn("chat_id", json.dumps(data))
        denied = await self.client.get("/api/signals/secret", headers=headers)
        self.assertEqual(denied.status, 404)
        anonymous = await self.client.get("/api/signals/my1")
        self.assertEqual(anonymous.status, 401)

    async def test_market_needs_auth_and_reports_screener_unavailable(self):
        noauth = await self.client.get("/api/market?window=1d")
        self.assertEqual(noauth.status, 401)
        headers = {"X-Telegram-Init-Data": signed_data(uid=123)}
        ok = await self.client.get("/api/market?window=1d", headers=headers)
        self.assertEqual(ok.status, 200)
        data = await ok.json()
        self.assertEqual(data["state"], "unavailable")
        self.assertEqual(data["rows"], [])
        self.assertEqual((await self.client.get(
            "/api/market?window=bogus", headers=headers)).status, 400)
        script = await self.client.get("/market.js")
        self.assertEqual(script.status, 200)
        self.assertIn("market-sector", await script.text())

    async def test_ml_lab_is_owner_only_and_cannot_change_trading_state(self):
        noauth = await self.client.get("/api/ml-lab")
        self.assertEqual(noauth.status, 401)
        owner_header = {"X-Telegram-Init-Data": signed_data(uid=123)}
        forbidden = await self.client.get("/api/ml-lab", headers=owner_header)
        self.assertEqual(forbidden.status, 403)
        # Explicit owner opt-in is essential: collector has no per-user data.
        self.app["allowed_ids"] = {123}
        ok = await self.client.get("/api/ml-lab?scope=all", headers=owner_header)
        self.assertEqual(ok.status, 200)
        report = await ok.json()
        self.assertEqual(report["status"], "insufficient")
        self.assertEqual(report["labelled"], 0)
        self.assertFalse(report["changes_signals"])
        other = await self.client.get("/api/ml-lab", headers={
            "X-Telegram-Init-Data": signed_data(uid=999)})
        self.assertEqual(other.status, 401)
        bad_scope = await self.client.get("/api/ml-lab?scope=secret", headers=owner_header)
        self.assertEqual(bad_scope.status, 400)
        js = await self.client.get("/ml-lab.js")
        self.assertEqual(js.status, 200)
        self.assertIn("ml-lab-result", await js.text())

    async def test_diary_endpoints_require_signed_auth_and_enforce_user_isolation(self):
        anon = await self.client.get("/api/diary")
        self.assertEqual(anon.status, 401)
        owner = {"X-Telegram-Init-Data": signed_data(uid=123)}
        other = {"X-Telegram-Init-Data": signed_data(uid=999)}
        created = await self.client.post("/api/diary", headers=owner,
                                         json={"ticker": "RUAL", "mode": "paper"})
        self.assertEqual(created.status, 201)
        trade = await created.json()
        self.assertEqual(trade["revision"], 1)
        outsider = await self.client.get("/api/diary", headers=other)
        self.assertEqual((await outsider.json())["trades"], [])
        blocked = await self.client.patch("/api/diary/" + str(trade["id"]),
            headers=other, json={"notes": "tamper", "revision": 1})
        self.assertEqual(blocked.status, 404)
        edit = await self.client.patch("/api/diary/" + str(trade["id"]),
            headers=owner, json={"notes": "new", "revision": 1})
        self.assertEqual(edit.status, 200)
        self.assertEqual((await edit.json())["revision"], 2)
        conflict = await self.client.patch("/api/diary/" + str(trade["id"]),
            headers=owner, json={"notes": "stale", "revision": 1})
        self.assertEqual(conflict.status, 409)
        history = await self.client.get("/api/diary/" + str(trade["id"]) + "/history",
                                        headers=owner)
        self.assertEqual(len((await history.json())["events"]), 2)
        denied_history = await self.client.get(
            "/api/diary/" + str(trade["id"]) + "/history", headers=other)
        self.assertEqual(denied_history.status, 404)

    async def test_home_and_js_serve_without_secret(self):
        response = await self.client.get("/")
        self.assertEqual(response.status, 200)
        self.assertIn("StockBot Terminal", await response.text())
        script = await self.client.get("/app.js")
        self.assertEqual(script.status, 200)
        self.assertNotIn(TOKEN, await script.text())
        diary_script = await self.client.get("/diary.js")
        self.assertEqual(diary_script.status, 200)
        self.assertNotIn(TOKEN, await diary_script.text())
        time_script = await self.client.get("/time-utils.js")
        self.assertEqual(time_script.status, 200)
        self.assertIn("fromMskParts", await time_script.text())
        signal_script = await self.client.get("/signal-details.js")
        self.assertEqual(signal_script.status, 200)
        self.assertIn("signal-detail", await signal_script.text())


if __name__ == "__main__":
    unittest.main()
