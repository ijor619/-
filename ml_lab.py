"""Read-only StockBot ML laboratory: leakage-aware chronological baseline vs ML.

A small deterministic ridge-regression model is trained *in memory*, using only
pre-decision snapshots. No new runtime dependencies, model deployment, trade
orders, signal suppression, or mutation of the collecting SQLite database.

The research outcome is a virtual net R. Rejected, unfilled and still-open
candidates are NOT assigned negative labels or treated as zero-R wins/losses.
"""
from __future__ import annotations

import json
import math
import statistics
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path

from ml_collector import MLCollector, SCHEMA_VERSION

MSK = timezone(timedelta(hours=3))
MIN_LABELLED = 100
MIN_DAYS = 15
MIN_TRAIN = 50
MIN_VALID = 15
MIN_TEST = 15
MAX_ROWS = 10000
RIDGE_PENALTY = 10.0
# A positive forecast of R is the FIXED paper-only shadow decision rule.
# The threshold is never selected by looking at validation or holdout P/L.
PREDICTION_THRESHOLD_R = 0.0
SLIPPAGE_PCT_PER_SIDE = (0.02, 0.05)

# These columns come exclusively from the frozen features_json and from
# initial_confidence, which was captured before the adaptive correction.
NUMERIC_INPUTS = (
    "ch5", "ch15", "ch60", "market15", "buy_pct5", "buy_pct15",
    "volume_mult", "spread_pct", "book_imbalance", "microprice_edge_pct",
    "breadth", "sector_edge", "rsi14", "ema_edge_pct",
    "nearest_level_distance_pct", "minute_msk", "weekday_msk",
    "level_count", "initial_confidence", "turnover_log",
    "vwap_gap_pct", "prev_gap_pct",
)
SETUPS = ("breakout", "false_breakout", "pullback", "absorption")
ALLOWED_SCOPES = frozenset(("all", "watchlist", "market"))


@dataclass(frozen=True)
class Sample:
    candidate_id: str
    feature_ts: float
    closed_ts: float
    net_r: float
    entry_price: float
    exit_price: float
    stop_price: float
    initial_confidence: int
    features: dict
    setup: str
    source: str

    @property
    def day(self):
        return datetime.fromtimestamp(self.feature_ts, MSK).date()


def _finite(value):
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return n if math.isfinite(n) else None


def _read_sample(row: dict) -> Sample | None:
    """Reject corrupt / unknown-feature / lookahead rows before modeling."""
    try:
        if row.get("decision") != "queued":
            return None
        feature_ts, trigger_ts, close_ts = (
            _finite(row.get("feature_ts")), _finite(row.get("trigger_ts")),
            _finite(row.get("closed_ts")))
        net_r = _finite(row.get("net_r"))
        if any(x is None for x in (feature_ts, trigger_ts, close_ts, net_r)):
            return None
        if not (0 < feature_ts <= trigger_ts <= close_ts):
            return None
        features = json.loads(row["features_json"])
        plan = json.loads(row["plan_json"])
        if not isinstance(features, dict) or not isinstance(plan, dict):
            return None
        if features.get("feature_version") != SCHEMA_VERSION:
            return None
        setup = str(row.get("setup") or "")
        if setup not in SETUPS:
            return None
        source = str(row.get("source") or "")
        if source not in ("watchlist", "market"):
            return None
        # The entry/stop must remain inspectable for execution-cost stress
        # testing; these fields will NOT be used as prediction features.
        entry = _finite(row.get("entry_price"))
        exit_ = _finite(row.get("exit_price"))
        stop = _finite(plan.get("stop"))
        if None in (entry, exit_, stop) or entry <= 0 or exit_ <= 0 or abs(entry-stop) <= 0:
            return None
        initial_confidence = int(plan.get("initial_confidence", 0))
        return Sample(str(row["candidate_id"]), feature_ts, close_ts, net_r,
                      entry, exit_, stop, initial_confidence, features, setup, source)
    except (ValueError, TypeError, KeyError, OverflowError):
        return None


def _raw_inputs(sample: Sample) -> list[float | None]:
    f = sample.features
    price, prev, vwap = (_finite(f.get("price")),
                         _finite(f.get("prev_price")),
                         _finite(f.get("vwap")))
    turn = _finite(f.get("turnover_rub_min"))
    extra = {
        "initial_confidence": float(sample.initial_confidence),
        "turnover_log": math.log1p(turn) if turn is not None and turn >= 0 else None,
        "vwap_gap_pct": (price/vwap-1)*100 if price is not None and vwap and vwap>0 else None,
        "prev_gap_pct": (price/prev-1)*100 if price is not None and prev and prev>0 else None,
    }
    # The collector stores the initial score in the pre-decision plan (not the
    # adaptive final_confidence). Use this only if frozen with the snapshot.
    return [extra.get(k) if k in extra else _finite(f.get(k))
            for k in NUMERIC_INPUTS]


class RidgeRModel:
    """Train-only feature normalization + regularized least-squares estimator."""
    def __init__(self):
        self.means: list[float] = []
        self.scales: list[float] = []
        self.weights: list[float] = []

    def _vector(self, sample: Sample) -> list[float]:
        raw = _raw_inputs(sample)
        vec = [1.0]
        for j, v in enumerate(raw):
            mean, scale = self.means[j], self.scales[j]
            vec.append(max(-5.0, min(5.0, (v-mean)/scale)) if v is not None else 0.0)
            vec.append(1.0 if v is None else 0.0)
        vec.extend(1.0 if sample.setup == name else 0.0 for name in SETUPS)
        vec.extend((float(sample.features.get("direction") == 1),
                    float(sample.source == "market")))
        return vec

    def fit(self, samples: list[Sample]) -> None:
        if not samples:
            raise ValueError("Empty training set")
        raw = [_raw_inputs(s) for s in samples]
        self.means, self.scales = [], []
        for j in range(len(NUMERIC_INPUTS)):
            column = [row[j] for row in raw if row[j] is not None]
            avg = statistics.mean(column) if column else 0.0
            std = statistics.pstdev(column) if len(column) > 1 else 0.0
            self.means.append(avg)
            self.scales.append(max(std, 1e-6))
        xs = [self._vector(s) for s in samples]
        ys = [max(-3.0, min(3.0, s.net_r)) for s in samples]
        n, p = len(xs), len(xs[0])
        # Solve (X'X + L2*I) beta = X'y via pivoted elimination.
        a = [[0.0] * (p+1) for _ in range(p)]
        for row, y in zip(xs, ys):
            for j in range(p):
                a[j][-1] += row[j]*y
                for k in range(j, p):
                    a[j][k] += row[j]*row[k]
        for j in range(p):
            for k in range(j):
                a[j][k] = a[k][j]
            a[j][j] += (1e-9 if j == 0 else RIDGE_PENALTY)
        for i in range(p):
            pivot = max(range(i,p), key=lambda k: abs(a[k][i]))
            a[i], a[pivot] = a[pivot], a[i]
            if abs(a[i][i]) < 1e-12:
                raise ValueError("Non-invertible training matrix")
            inv = 1.0/a[i][i]
            for k in range(i,p+1):
                a[i][k] *= inv
            for j in range(p):
                if j == i:
                    continue
                factor = a[j][i]
                if factor:
                    for k in range(i,p+1):
                        a[j][k] -= factor*a[i][k]
        self.weights = [a[j][-1] for j in range(p)]

    def predict(self, sample: Sample) -> float:
        if not self.weights:
            raise RuntimeError("Model not fitted")
        return sum(a*b for a,b in zip(self.weights, self._vector(sample)))


def _cost_r(sample: Sample, pct_per_side: float) -> float:
    return (pct_per_side/100.0)*(sample.entry_price+sample.exit_price)/abs(
        sample.entry_price-sample.stop_price)


def trade_metrics(samples: list[Sample], *, slippage_pct_per_side: float = 0.0) -> dict:
    """All figures are in R per selected *virtual* trade, not account cash."""
    if not samples:
        return {"trades":0, "wins":0, "losses":0, "win_rate":None,
                "sum_r":0.0, "avg_r":None, "profit_factor":None,
                "max_drawdown_r":None}
    ordered = sorted(samples, key=lambda x:(x.feature_ts,x.candidate_id))
    results = [s.net_r - _cost_r(s, slippage_pct_per_side) for s in ordered]
    wins = [r for r in results if r >= .01]
    losses = [r for r in results if r <= -.01]
    total = sum(results)
    high = equity = drawdown = 0.0
    for result in results:
        equity += result
        high = max(high, equity)
        drawdown = max(drawdown, high-equity)
    gross_wins = sum(x for x in results if x > 0)
    gross_losses = -sum(x for x in results if x < 0)
    pf = gross_wins/gross_losses if gross_losses else None
    return {
        "trades":len(ordered), "wins":len(wins), "losses":len(losses),
        "win_rate":round(100*len(wins)/(len(wins)+len(losses)),1)
                    if wins or losses else None,
        "sum_r":round(total,3), "avg_r":round(total/len(results),4),
        "profit_factor":round(pf,3) if pf is not None else None,
        "max_drawdown_r":round(drawdown,3),
    }


def _comparison(samples: list[Sample], model: RidgeRModel) -> dict:
    kept = [s for s in samples if model.predict(s) > PREDICTION_THRESHOLD_R]
    skipped = [s for s in samples if model.predict(s) <= PREDICTION_THRESHOLD_R]
    return {
        "baseline":trade_metrics(samples),
        "ml":trade_metrics(kept),
        "kept":len(kept), "skipped":len(skipped),
        "skipped_winners":sum(s.net_r>=.01 for s in skipped),
        "skipped_losers":sum(s.net_r<=-.01 for s in skipped),
        "stress": {
            str(pct): {
                "baseline":trade_metrics(samples, slippage_pct_per_side=pct),
                "ml":trade_metrics(kept, slippage_pct_per_side=pct),
            } for pct in SLIPPAGE_PCT_PER_SIDE
        },
    }


def run_lab(rows: list[dict], scope: str = "all") -> dict:
    """Frozen chronological research experiment. No model is deployed.

    Split by *Moscow calendar date* (not random rows). The model is trained
    only on trades whose virtual exit preceded the earliest validation entry.
    Validation and later holdout are used for reporting only, never fitting,
    choosing thresholds or replacing a failed model.
    """
    if scope not in ALLOWED_SCOPES:
        raise ValueError("Unknown ML laboratory scope")
    filtered = [r for r in rows if scope == "all" or r.get("source") == scope]
    all_queued = [r for r in filtered if r.get("decision") == "queued"]
    samples = sorted((s for r in all_queued if (s := _read_sample(r)) is not None),
                     key=lambda s:(s.feature_ts,s.candidate_id))
    days = sorted({s.day for s in samples})
    base = {
        "scope":scope, "model":"train-only standardized ridge regression",
        "feature_version":SCHEMA_VERSION, "candidate_rows":len(filtered),
        "queued":len(all_queued), "labelled":len(samples),
        "unlabelled_or_invalid_queued":len(all_queued)-len(samples),
        "labelled_days":len(days), "min_labelled":MIN_LABELLED,
        "min_days":MIN_DAYS, "paper_only":True, "changes_signals":False,
    }
    if len(samples) < MIN_LABELLED or len(days) < MIN_DAYS:
        return {**base, "status":"insufficient",
                "message":"Недостаточно завершённых виртуальных сделок в разные дни. Обучение не запущено."}
    first = max(1, int(len(days)*.60))
    second = max(first+1, int(len(days)*.80))
    if second >= len(days):
        return {**base, "status":"insufficient", "message":"Недостаточно разных дат для разделения."}
    val_start, test_start = days[first], days[second]
    train_candidates = [s for s in samples if s.day < val_start]
    # A training label for a later-closed trade would be future information
    # at model fit time: remove overlapping training outcomes.
    val_midnight = datetime.combine(val_start, datetime.min.time(), MSK).timestamp()
    train = [s for s in train_candidates if s.closed_ts < val_midnight]
    validation = [s for s in samples if val_start <= s.day < test_start]
    holdout = [s for s in samples if s.day >= test_start]
    base.update({
        "train":len(train), "validation_count":len(validation),
        "holdout_count":len(holdout),
        "train_labels_excluded_as_future":len(train_candidates)-len(train),
        "validation_from":val_start.isoformat(),
        "holdout_from":test_start.isoformat(),
    })
    if min(len(train)/MIN_TRAIN, len(validation)/MIN_VALID,
           len(holdout)/MIN_TEST) < 1:
        return {**base, "status":"insufficient",
                "message":"После временного разделения и исключения будущих результатов выборка слишком мала."}
    model = RidgeRModel()
    model.fit(train)
    return {
        **base, "status":"research_only",
        "threshold_predicted_r":PREDICTION_THRESHOLD_R,
        "training":trade_metrics(train),
        "validation":_comparison(validation, model),
        "holdout":_comparison(holdout, model),
        "note":("Сравнение виртуальных результатов на одной выборке; "
                "изменения сигналов и ордера запрещены. "
                "Регулярный просмотр holdout повышает риск подгонки. "
                "Стресс-тест добавляет оценку проскальзывания поверх "
                "уже учтённой модельной комиссии."),
    }


def analyze_file(path: str | Path, scope: str = "all") -> dict:
    """Read the exact collector database; does not modify broker or journal."""
    collector = MLCollector(path)
    return run_lab(collector.export_rows(limit=MAX_ROWS), scope=scope)


def main():
    import argparse
    parser = argparse.ArgumentParser(description="StockBot read-only ML paper laboratory")
    parser.add_argument("--db", default="data/ml_candidates.sqlite3")
    parser.add_argument("--scope", choices=sorted(ALLOWED_SCOPES), default="all")
    args = parser.parse_args()
    print(json.dumps(analyze_file(args.db, args.scope),
                     indent=2, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
