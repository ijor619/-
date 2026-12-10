"""ML Data Collector regressions: immutable features, correct outcome labels, no trades."""
from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path

from ideas import Idea, IdeaContext, IdeaEngine
from ml_collector import MLCollector, features_at_creation


def fake_idea(ident: str = "ml-example-1", *, confidence: int = 78) -> Idea:
    now = time.time()
    return Idea(
        id=ident, ticker="SBER", direction=1, setup="pullback",
        created_ts=now, updated_ts=now, expires_ts=now + 1800,
        status="prepared", trigger=100.1, entry_lo=100.05, entry_hi=100.15,
        stop=99.5, target1=101, target2=101.5, confidence=confidence,
    )


def fake_context(**overrides) -> IdeaContext:
    values = dict(ticker="SBER", price=100.0, prev_price=99.9,
                  levels=[("VWAP", 100.0)], ch5=.10, ch15=.2, ch60=.7,
                  market15=.02, buy_pct5=80, buy_pct15=62,
                  spread_pct=.03, turnover_rub_min=200_000, vwap=100,
                  book_imbalance=.10, sector_edge=.22, breadth=60,
                  event_risk="", news_risk="")
    values.update(overrides)
    return IdeaContext(**values)


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "ml.sqlite3"
        self.collector = MLCollector(self.path)

    def test_snapshot_saved_once_and_never_mutated_by_later_scores(self):
        idea = fake_idea(confidence=78)
        ctx = fake_context()
        self.collector.record_candidates([
            (idea, ctx, "candidate", "", "market", "Finance")
        ])
        before = self.collector.export_rows()[0]
        self.assertEqual(json.loads(before["plan_json"])["initial_confidence"], 78)
        self.assertEqual(json.loads(before["features_json"])["source_sector"], "Finance")
        idea.confidence = 91
        self.collector.record_candidates([
            (idea, fake_context(price=999), "candidate", "", "market", "")
        ])
        self.collector.update_decisions([(idea, "queued", "")])
        after = self.collector.export_rows()[0]
        self.assertEqual(before["features_json"], after["features_json"])
        self.assertEqual(before["plan_json"], after["plan_json"])
        self.assertEqual(after["initial_confidence"], 78)
        self.assertEqual(after["final_confidence"], 91)

    def test_rejections_do_not_become_negative_labels(self):
        reject = fake_idea("quality-reject")
        self.collector.record_candidates([
            (reject, fake_context(), "quality_rejected", "quality_gate",
             "watchlist", "")
        ])
        reject.status = "stop"
        reject.trigger_ts = time.time() - 50
        reject.closed_ts = time.time()
        reject.realized_r = -1.2
        self.collector.update_outcomes([reject])
        row = self.collector.export_rows()[0]
        self.assertIsNone(row["net_r"])
        self.assertIsNone(row["outcome_status"])
        self.assertEqual(self.collector.summary()["rejected"], 1)
        self.assertEqual(self.collector.summary()["labelled"], 0)

    def test_queued_open_and_untriggered_expiry_are_unlabelled(self):
        opening = fake_idea("open-case")
        expiry = fake_idea("expiry-case")
        self.collector.record_candidates([
            (opening, fake_context(), "candidate", "", "watchlist", ""),
            (expiry, fake_context(), "candidate", "", "market", ""),
        ])
        self.collector.update_decisions([(opening, "queued", ""), (expiry, "queued", "")])
        opening.status, opening.trigger_ts = "active", time.time() - 10
        expiry.status, expiry.closed_ts = "expired", time.time()
        self.collector.update_outcomes([opening, expiry])
        rows = {r["candidate_id"]: r for r in self.collector.export_rows()}
        self.assertEqual(rows["open-case"]["outcome_status"], "active")
        self.assertIsNone(rows["open-case"]["net_r"])
        self.assertEqual(rows["expiry-case"]["outcome_status"], "expired")
        self.assertIsNone(rows["expiry-case"]["net_r"])

    def test_closed_paper_outcome_added_later_without_feature_leakage(self):
        idea = fake_idea()
        self.collector.record_candidates([
            (idea, fake_context(), "candidate", "", "market", "")
        ])
        self.collector.update_decisions([(idea, "queued", "")])
        initial = self.collector.export_rows()[0]
        idea.status = "target"
        idea.trigger_ts = time.time() - 20
        idea.closed_ts = time.time()
        idea.entry_price = 100.1
        idea.exit_price = 101
        idea.realized_r = .98
        idea.gross_r = 1.5
        idea.commission_r = .52
        self.collector.update_outcomes([idea])
        reopened = MLCollector(self.path)
        after = reopened.export_rows()[0]
        self.assertEqual(initial["features_json"], after["features_json"])
        self.assertEqual(after["net_r"], .98)
        self.assertEqual(after["gross_r"], 1.5)
        self.assertEqual(reopened.summary()["labelled"], 1)
        self.assertIsNone(json.loads(after["features_json"]).get("net_r"))

    def test_optional_engine_observer_reports_rejected_setup(self):
        engine = IdeaEngine()
        reports = []
        ctx = fake_context(spread_pct=None)
        result = engine.candidates(ctx, on_candidate=lambda idea, gate, reason:
                                   reports.append((idea.setup, gate, reason)))
        self.assertEqual(result, [])
        self.assertTrue(any(gate == "quality_rejected" for _, gate, _ in reports))

    def test_no_private_identity_and_no_future_fields_in_features(self):
        idea = fake_idea()
        context = fake_context()
        obj = features_at_creation(idea, context, sector="Financial")
        for forbidden in ("uid", "chat_id", "bot_token", "account_id",
                          "exit_price", "realized_r", "target1", "closed_ts"):
            self.assertNotIn(forbidden, obj)
        self.assertIsNone(features_at_creation(
            idea, fake_context(volume_mult=None))["volume_mult"])
        self.assertEqual(obj["feature_version"], 1)


if __name__ == "__main__":
    unittest.main()
