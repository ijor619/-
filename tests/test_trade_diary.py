"""Standalone trading diary regression tests; never sends broker orders."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from miniapp import diary


class DiaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "diary.sqlite3"
        diary.initialize(self.path)

    def test_create_edit_close_calculate_pnl_and_event_history(self):
        created = diary.create_trade(self.path, 10, {"ticker": "YDEX", "direction": 1})
        self.assertEqual(created["status"], "draft")
        self.assertEqual(created["pnl"], None)
        opened = diary.update_trade(self.path, 10, created["id"], {
            "status": "open", "quantity": 10, "entry_price": 100,
            "stop_price": 98, "entry_ts": time.time() - 300,
        }, created["revision"])
        self.assertEqual(opened["revision"], 2)
        closed = diary.update_trade(self.path, 10, opened["id"], {
            "status": "closed", "exit_price": 105, "exit_ts": time.time() - 50,
            "notes": "План отработал",
        }, opened["revision"])
        self.assertAlmostEqual(closed["pnl"]["gross_rub"], 50)
        self.assertAlmostEqual(closed["pnl"]["fee_rub"], 0.82)
        self.assertAlmostEqual(closed["pnl"]["net_rub"], 49.18)
        self.assertAlmostEqual(closed["pnl"]["r"], 2.459)
        summary = diary.list_trades(self.path, 10)
        self.assertEqual(summary["summary"]["paper"]["closed"], 1)
        self.assertEqual(len(summary["calendar"]), 1)
        self.assertEqual(len(diary.trade_events(self.path, 10, created["id"])), 3)

    def test_edited_commission_override_applies_exactly_once(self):
        t = diary.create_trade(self.path, 10, {
            "ticker": "LKOH", "direction": -1, "status": "closed",
            "quantity": 2, "entry_price": 100, "exit_price": 90,
            "stop_price": 103, "fee_override_rub": 4.5,
            "entry_ts": time.time() - 60, "exit_ts": time.time(),
            "mode": "manual_real",
        })
        self.assertEqual(t["pnl"]["gross_rub"], 20)
        self.assertEqual(t["pnl"]["fee_rub"], 4.5)
        self.assertEqual(t["pnl"]["net_rub"], 15.5)
        self.assertEqual(t["pnl"]["fee_source"], "manual")
        self.assertEqual(diary.list_trades(self.path, 10)["summary"]["manual_real"]["closed"], 1)

    def test_cannot_read_or_edit_another_users_trade(self):
        t = diary.create_trade(self.path, 10, {"ticker": "RUAL"})
        self.assertEqual(diary.list_trades(self.path, 20)["trades"], [])
        with self.assertRaises(diary.DiaryNotFound):
            diary.update_trade(self.path, 20, t["id"], {"notes": "bad"}, t["revision"])
        with self.assertRaises(diary.DiaryNotFound):
            diary.trade_events(self.path, 20, t["id"])

    def test_stale_revision_does_not_overwrite_newer_edit(self):
        t = diary.create_trade(self.path, 10, {"ticker": "RUAL"})
        diary.update_trade(self.path, 10, t["id"], {"notes": "current"}, t["revision"])
        with self.assertRaises(diary.DiaryConflict):
            diary.update_trade(self.path, 10, t["id"], {"notes": "old"}, t["revision"])

    def test_taken_signal_imports_as_unfilled_draft_only_once(self):
        ideas = [
            {"id": "safeabc", "ticker": "PLZL", "direction": 1, "trigger": 1018.8,
             "stop": 1011.1, "target1": 1026.5,
             "created_ts": time.time() - 100,
             "deliveries": [{"uid": 10, "decision": "taken"},
                            {"uid": 20, "decision": ""}]},
            {"id": "skipped", "ticker": "YDEX", "direction": -1,
             "deliveries": [{"uid": 10, "decision": "skipped"}]},
        ]
        self.assertEqual(diary.sync_taken(self.path, 10, ideas), 1)
        self.assertEqual(diary.sync_taken(self.path, 10, ideas), 0)
        t = diary.list_trades(self.path, 10)["trades"][0]
        self.assertEqual(t["source_idea_id"], "safeabc")
        self.assertEqual(t["plan_entry"], 1018.8)
        self.assertEqual(t["entry_price"], 0)
        self.assertEqual(t["quantity"], 0)
        self.assertIsNone(t["pnl"])
        self.assertEqual(t["status"], "draft")
        self.assertEqual(diary.list_trades(self.path, 20)["trades"], [])

    def test_calendar_includes_drafts_open_and_closed_without_unrealized_pnl(self):
        from datetime import datetime, timedelta, timezone
        msk = timezone(timedelta(hours=3))
        signal_ts = datetime(2026, 11, 12, 14, 30, tzinfo=msk).timestamp()
        entry_ts = datetime(2026, 11, 13, 10, 10, tzinfo=msk).timestamp()
        exit_ts = datetime(2026, 11, 14, 11, 20, tzinfo=msk).timestamp()

        # An imported draft is assigned the original signal date.
        idea = {"id": "nov12", "ticker": "RUAL", "direction": 1,
                "stop": 20, "target1": 24, "trigger": 22,
                "created_ts": signal_ts,
                "deliveries": [{"uid": 10, "decision": "taken"}]}
        diary.sync_taken(self.path, 10, [idea])
        opening = diary.create_trade(self.path, 10, {"ticker": "YDEX",
            "mode": "manual_real", "status": "open", "entry_ts": entry_ts,
            "quantity": 2, "entry_price": 100, "stop_price": 98})
        diary.create_trade(self.path, 10, {"ticker": "PLZL",
            "mode": "paper", "status": "closed", "entry_ts": entry_ts,
            "exit_ts": exit_ts, "quantity": 2, "entry_price": 100,
            "exit_price": 110, "stop_price": 98})
        result = diary.list_trades(self.path, 10)
        days = {(d["date"], d["mode"]): d for d in result["calendar"]}
        self.assertEqual(days[("2026-11-12", "paper")]["draft"], 1)
        self.assertEqual(days[("2026-11-12", "paper")]["net_rub"], 0)
        self.assertEqual(days[("2026-11-13", "manual_real")]["open"], 1)
        self.assertEqual(days[("2026-11-13", "manual_real")]["net_rub"], 0)
        self.assertEqual(days[("2026-11-14", "paper")]["closed"], 1)
        self.assertGreater(days[("2026-11-14", "paper")]["net_rub"], 0)
        self.assertEqual(len(result["trades"]), 3)
        self.assertEqual(diary.list_trades(self.path, 999)["calendar"], [])

    def test_bad_fields_invalid_dates_and_nonfinite_numbers_rejected(self):
        with self.assertRaises(diary.DiaryError):
            diary.create_trade(self.path, 10, {"ticker": "YDEX", "uid": 11})
        with self.assertRaises(diary.DiaryError):
            diary.create_trade(self.path, 10, {"ticker": "YDEX", "entry_price": "NaN"})
        with self.assertRaises(diary.DiaryError):
            diary.create_trade(self.path, 10, {"ticker": "YDEX", "mode": ["paper"]})
        with self.assertRaises(diary.DiaryError):
            diary.create_trade(self.path, 10, {"ticker": "YDEX", "status": "closed"})
        with self.assertRaises(diary.DiaryError):
            diary.create_trade(self.path, 10, {
                "ticker": "YDEX", "status": "closed", "quantity": 10,
                "entry_price": 100, "exit_price": 101,
                "entry_ts": time.time(), "exit_ts": time.time()-3600,
            })


if __name__ == "__main__":
    unittest.main()
