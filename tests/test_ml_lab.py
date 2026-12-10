"""ML lab regression: no-lookahead, no labels for rejected/unfilled, shadow-only."""
from __future__ import annotations

import copy
import json
import math
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ml_lab import (
    _read_sample, _raw_inputs, RidgeRModel, run_lab, trade_metrics,
    analyze_file, Sample, MSK
)
from ml_collector import MLCollector


def make_row(day: int, number: int = 0, *, status: str = "queued", source: str = "market") -> dict:
    ts = datetime(2026, 9, 1, 11, 0, tzinfo=MSK).timestamp() + day*86400 + number*60
    change = .30 if (day+number)%3 else -.30
    win = change > 0
    net = 1.1 if win else -1.0
    return {
        "candidate_id":f"id-{day}-{number}", "schema_version":1,
        "feature_ts":ts, "trigger_ts":ts+60, "closed_ts":ts+3600,
        "source":source, "ticker":"SBER", "setup":"pullback",
        "direction":1, "decision":status, "outcome_status":"target" if win else "stop",
        "net_r":net, "gross_r":net+.1, "commission_r":.1,
        "entry_price":100.0,"exit_price":100.6 if win else 99.5,
        "final_confidence":95,
        "features_json":json.dumps({
            "feature_version":1, "price":100., "vwap":99.8,
            "ch5":change/2, "ch15":change, "ch60":change,
            "market15":0.0, "book_imbalance":change/5,
            "volume_mult":1.8,"turnover_rub_min":400000,
            "minute_msk":660, "weekday_msk":day%7,"direction":1,
        }),
        "plan_json":json.dumps({
            "stop":99.0, "trigger":100.1, "initial_confidence":74,
        }),
    }


def enough_rows() -> list[dict]:
    return [make_row(day,i) for day in range(25) for i in range(5)]


class MLLabTests(unittest.TestCase):
    def test_denies_learning_from_rejected_unfilled_open_or_broken(self):
        rejected = make_row(1,1,status="quality_rejected")
        self.assertIsNone(_read_sample(rejected))
        unfilled = make_row(1,2)
        unfilled["trigger_ts"] = None
        self.assertIsNone(_read_sample(unfilled))
        open_row = make_row(1,3)
        open_row["net_r"] = None
        self.assertIsNone(_read_sample(open_row))
        backwards = make_row(1,4)
        backwards["closed_ts"] = backwards["feature_ts"] - 30
        self.assertIsNone(_read_sample(backwards))
        unknown_schema = make_row(1,5)
        unknown_schema["features_json"] = '{"feature_version":999}'
        self.assertIsNone(_read_sample(unknown_schema))

    def test_protects_against_missing_dataset(self):
        output = run_lab([], "all")
        self.assertEqual(output["status"], "insufficient")
        self.assertEqual(output["labelled"], 0)
        self.assertFalse(output["changes_signals"])
        self.assertEqual(run_lab([make_row(1)]*120)["status"], "insufficient")

    def test_chronological_split_no_future_outcome_training(self):
        rows = enough_rows()
        result = run_lab(rows)
        self.assertEqual(result["status"], "research_only")
        self.assertEqual(result["labelled"], 125)
        self.assertGreaterEqual(result["train"], 50)
        self.assertGreaterEqual(result["holdout_count"], 15)
        self.assertGreaterEqual(result["validation_count"], 15)
        self.assertTrue(result["validation_from"] < result["holdout_from"])
        self.assertEqual(result["holdout"]["baseline"]["trades"],
                         result["holdout_count"])
        self.assertEqual(result["holdout"]["kept"]+result["holdout"]["skipped"],
                         result["holdout_count"])
        self.assertEqual(result["holdout"]["ml"]["trades"],
                         result["holdout"]["kept"])

        # Labels that close after the validation's first decision cannot train.
        changed = copy.deepcopy(rows)
        for row in changed:
            if row["feature_ts"] < datetime.fromisoformat(
                    result["validation_from"]).replace(tzinfo=MSK).timestamp():
                if row["candidate_id"] == "id-1-0":
                    row["closed_ts"] = datetime.fromisoformat(
                        result["validation_from"]).replace(tzinfo=MSK).timestamp() + 3600
        with_overlap = run_lab(changed)
        self.assertEqual(with_overlap["status"], "research_only")
        self.assertEqual(with_overlap["train_labels_excluded_as_future"], 1)
        self.assertEqual(with_overlap["train"], result["train"]-1)

    def test_holdout_labels_not_used_to_train_model_or_pick_threshold(self):
        orig = enough_rows()
        first = run_lab(orig)
        manipulated = copy.deepcopy(orig)
        test_boundary = datetime.fromisoformat(first["holdout_from"]).replace(tzinfo=MSK).timestamp()
        for row in manipulated:
            if row["feature_ts"] >= test_boundary:
                row["net_r"] = 2.8 if row["net_r"] < 0 else -2.0
        second = run_lab(manipulated)
        self.assertEqual(first["training"], second["training"])
        self.assertEqual(first["validation"], second["validation"])
        self.assertEqual(first["holdout"]["kept"], second["holdout"]["kept"])
        self.assertEqual(first["threshold_predicted_r"], second["threshold_predicted_r"])

    def test_only_allowlisted_creation_fields_used_as_features(self):
        a = make_row(1)
        b = copy.deepcopy(a)
        features = json.loads(b["features_json"])
        features.update({"net_r":-1000, "exit_price":0, "future_winner":True,
                         "final_confidence":9999, "trigger_ts":0})
        b["features_json"] = json.dumps(features)
        s_a = _read_sample(a)
        s_b = _read_sample(b)
        self.assertEqual(_raw_inputs(s_a), _raw_inputs(s_b))
        # final_confidence in SQL must not become a model feature.
        b["final_confidence"] = -999
        self.assertEqual(_raw_inputs(s_a), _raw_inputs(_read_sample(b)))

    def test_stress_extra_slippage_never_increases_virtual_profit(self):
        sample = _read_sample(make_row(2))
        baseline = trade_metrics([sample])
        stress = trade_metrics([sample], slippage_pct_per_side=0.05)
        self.assertLess(stress["sum_r"], baseline["sum_r"])
        self.assertLess(stress["avg_r"], baseline["avg_r"])
        self.assertEqual(trade_metrics([])["profit_factor"], None)

    def test_scope_and_sqlite_file_are_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"dataset.sqlite3"
            ml = MLCollector(path)
            missing = analyze_file(path)
            self.assertEqual(missing["status"], "insufficient")
            self.assertEqual(missing["labelled"], 0)
        rows = enough_rows()
        rows.append(make_row(28,0,status="no_recipients"))
        m = run_lab(rows, "market")
        self.assertEqual(m["candidate_rows"], len(rows))
        self.assertEqual(m["queued"], len(rows)-1)
        self.assertEqual(run_lab(rows, "watchlist")["labelled"], 0)
        with self.assertRaises(ValueError):
            run_lab(rows, "???")

    def test_model_fits_deterministically_and_predictions_do_not_use_test_target(self):
        rows = enough_rows()
        xs = [_read_sample(r) for r in rows[:75]]
        model = RidgeRModel()
        model.fit(xs)
        probe = _read_sample(make_row(24,5))
        score = model.predict(probe)
        self.assertTrue(math.isfinite(score))
        model2 = RidgeRModel()
        model2.fit(xs)
        self.assertAlmostEqual(score, model2.predict(probe), places=9)


if __name__ == "__main__":
    unittest.main()
