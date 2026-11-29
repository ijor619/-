"""Offline tests: independent forward trial and conservative trading-readiness gates."""
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import edge_research as edge


def make_idea(t, r=0.25, ticker="SBER", id="a", commission=0.20):
    return SimpleNamespace(
        id=id, ticker=ticker, created_ts=t, trigger_ts=t + 10,
        closed_ts=t + 100, status="expired",
        entry_price=100.0, exit_price=100.25,
        stop=99.0, realized_r=r, gross_r=r + commission,
        commission_r=commission,
        setup="breakout", direction=1,
        deliveries=[SimpleNamespace(uid=123)],
    )


class EdgeResearchTests(unittest.TestCase):
    def test_trial_start_is_immutable(self):
        with tempfile.TemporaryDirectory() as d:
            first = edge.trial_start(d, now=time.time() - 10)
            later = edge.trial_start(d, now=time.time())
            self.assertEqual(first, later)
            self.assertTrue((Path(d) / "edge_forward_start.json").is_file())

    def test_stress_cost_is_added_not_double_counts_commission(self):
        x = make_idea(time.time() - 100, r=0.30)
        m = edge.metrics([x])
        self.assertAlmostEqual(m["net_r"], 0.30)
        self.assertAlmostEqual(m["commission_r"], 0.20)
        self.assertLess(m["stressed_r"], m["net_r"])
        self.assertAlmostEqual(m["stressed_r"], 0.30 - 0.100125, places=5)

    def test_old_ideas_not_in_forward_sample_and_readiness_stays_off(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as d:
            edge.trial_start(d, now=now - 50)
            old = make_idea(now - 200, r=5, id="old")
            recent = make_idea(now - 40, r=-0.3, id="new")
            with patch("edge_research.is_tradeable", return_value=True):
                result = edge.report([old, recent], 123, d, now=now, days=180)
            self.assertIn("Вся история (описательная)</b>: 2", result)
            self.assertIn("Новые идеи после старта (проверочная выборка)</b>: 1", result)
            self.assertIn("❌ ≥100 сделок", result)

    def test_filters_untriggered_and_nondelivered(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as d:
            good = make_idea(now - 10, id="valid")
            no_delivery = make_idea(now - 10, id="hidden")
            no_delivery.deliveries = []
            untriggered = make_idea(now - 10, id="not-triggered")
            untriggered.trigger_ts = 0
            with patch("edge_research.is_tradeable", return_value=True):
                result = edge.report([good, no_delivery, untriggered], 123, d, now=now)
            self.assertIn("Вся история (описательная)</b>: 1", result)

    def test_empty_forward_is_never_ready(self):
        gate = edge._gate([])
        self.assertTrue(all(x.startswith("❌") for x in gate))


if __name__ == "__main__":
    unittest.main()
