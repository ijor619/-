"""Safety regressions for opt-in market-wide paper ideas."""
from __future__ import annotations

import tempfile
import time
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from store import Store, UserProfile
from flow import FlowMonitor
from market_idea_scan import (
    MARKET_BATCH_SIZE, MARKET_SCAN_INTERVAL, MARKET_MAX_DAILY_ALERTS,
    MarketRotation, eligible_tickers, eligible_for_market_alert, market_daily_count,
)


class MarketIdeaScanTests(unittest.TestCase):
    def make_scr(self):
        now = time.time()
        def s(ticker, turnover, age=20):
            return SimpleNamespace(ticker=ticker, turnover=turnover,
                                   last=100., last_ts=now-age,
                                   change=lambda window: (1.0 if ticker == "GAZP" else
                                                          -0.5 if ticker == "LKOH" else None))
        return SimpleNamespace(secs={
            "SBER": s("SBER", 4e9),
            "GAZP": s("GAZP", 3e9),
            "LKOH": s("LKOH", 2e9),
            "RUAL": s("RUAL", 120e6),
            "ILLIQ": s("ILLIQ", 2e6),
            "STALE": s("STALE", 500e6, age=900),
        })

    def test_only_liquid_fresh_market_securities(self):
        self.assertEqual(eligible_tickers(self.make_scr()),
                         ["SBER", "GAZP", "LKOH", "RUAL"])
        self.assertEqual(eligible_tickers(None), [])

    def test_rotation_limits_extra_calls_and_preserves_watchlist(self):
        scr = self.make_scr()
        r = MarketRotation()
        first = r.next_batch(scr, {"SBER"}, now=1000)
        self.assertEqual(first, ["GAZP", "LKOH"][:MARKET_BATCH_SIZE])
        self.assertEqual(r.next_batch(scr, {"SBER"}, now=1001), [])
        second = r.next_batch(scr, {"SBER"}, now=1000+MARKET_SCAN_INTERVAL)
        self.assertTrue(set(second).issubset({"GAZP", "LKOH", "RUAL"}))
        self.assertLessEqual(len(second), MARKET_BATCH_SIZE)
        self.assertEqual(r.checked, len(first)+len(second))
        self.assertNotIn("SBER", first+second)

    def test_focus_keeps_strong_movers_for_multi_tick_confirmations(self):
        rotation = MarketRotation()
        scr = self.make_scr()
        chosen = rotation.focus(scr, {"SBER"})
        self.assertEqual(chosen[0], "GAZP")
        self.assertIn("LKOH", chosen)
        self.assertNotIn("SBER", chosen)
        self.assertNotIn("STALE", chosen)
        self.assertEqual(rotation.focus(scr, {"SBER"}), chosen)

    def test_new_and_migrated_users_are_opt_out(self):
        self.assertFalse(UserProfile().idea_market_alerts)
        self.assertFalse(UserProfile.from_dict({"idea_alerts": True}).idea_market_alerts)
        p = UserProfile()
        p.idea_market_alerts = True
        self.assertTrue(UserProfile.from_dict(p.to_dict()).idea_market_alerts)
        with tempfile.TemporaryDirectory() as td:
            store = Store(str(Path(td) / "users.json"))
            store.get(123).idea_market_alerts = True
            store.save()
            reopened = Store(str(Path(td) / "users.json"))
            self.assertTrue(reopened.get(123).idea_market_alerts)
            self.assertFalse(reopened.get(456).idea_market_alerts)
            self.assertEqual(reopened.get(456).idea_market_started_ts, 0.0)

    def test_market_notifications_require_opt_in_confidence_and_daily_budget(self):
        p = UserProfile()
        self.assertFalse(eligible_for_market_alert(p, 90, daily_sent=0, hour_msk=12))
        p.idea_market_alerts = True
        self.assertFalse(eligible_for_market_alert(p, 60, daily_sent=0, hour_msk=12))
        self.assertTrue(eligible_for_market_alert(p, 90, daily_sent=0, hour_msk=12))
        self.assertFalse(eligible_for_market_alert(p, 90,
                          daily_sent=MARKET_MAX_DAILY_ALERTS, hour_msk=12))
        p.idea_alerts = False
        self.assertFalse(eligible_for_market_alert(p, 90, daily_sent=0, hour_msk=12))

    def test_market_delivery_count_is_per_user_and_moscow_day(self):
        tz = timezone(timedelta(hours=3))
        today = datetime(2026, 12, 10, 12, tzinfo=tz).timestamp()
        yesterday = datetime(2026, 12, 9, 12, tzinfo=tz).timestamp()
        delivery = lambda uid, ts, market: SimpleNamespace(uid=uid, sent_ts=ts, market=market)
        journal = SimpleNamespace(ideas=[
            SimpleNamespace(deliveries=[
                delivery(123, today, True),
                delivery(123, yesterday, True),
                delivery(123, today, False),
                delivery(999, today, True),
            ])
        ])
        self.assertEqual(market_daily_count(journal, 123, now=today), 1)
        self.assertEqual(market_daily_count(journal, 999, now=today), 1)

    def test_watchlist_priority_and_opt_in_market_subscriber(self):
        watcher = UserProfile()
        watcher.watchlist = ["SBER"]
        market = UserProfile()
        market.idea_market_alerts = True
        inactive = UserProfile()
        owner = SimpleNamespace()
        owner.store = SimpleNamespace(all=lambda: [
            (1, watcher), (2, market), (3, inactive)])
        owner.idea_journal = SimpleNamespace(ideas=[])
        with patch("flow.now_msk", return_value=datetime(2026,12,10,12)):
            recipients = FlowMonitor._idea_recipients(owner, "SBER", 85)
        self.assertEqual([(uid, is_market) for uid, _, is_market in recipients],
                         [(1, False), (2, True)])
        with patch("flow.now_msk", return_value=datetime(2026,12,10,12)):
            self.assertEqual(FlowMonitor._idea_recipients(owner, "GAZP", 85),
                             [(2, market, True)])


if __name__ == "__main__":
    unittest.main()
