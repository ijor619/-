"""Immutable pre-decision feature snapshots + later virtual outcomes for future ML.

Only candidate observations are stored here. Rejections are UNLABELLED, never
treated as losing trades. No user identifiers, tokens or broker account data.
The collector never sends orders and is isolated from strategy decisions.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
import math
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

MSK = timezone(timedelta(hours=3))
SCHEMA_VERSION = 1
TERMINAL = frozenset(("target", "stop", "protected", "expired", "cancelled"))
KEEP_DAYS = 365
MAX_BATCH = 300

# Explicit allow-list prevents accidentally persisting personal data or a
# post-trade metric as a model feature.
NUMERIC_FEATURES = (
    "price", "prev_price", "vwap", "ch5", "ch15", "ch60",
    "market15", "buy_pct5", "buy_pct15", "volume_mult",
    "spread_pct", "book_imbalance", "microprice_edge_pct",
    "breadth", "sector_edge", "rsi14", "ema_edge_pct",
    "turnover_rub_min",
)


def _finite(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        n = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return n if math.isfinite(n) else None


def features_at_creation(idea, ctx, *, sector: str = "") -> dict:
    """Every field must be available at candidate creation, never afterwards."""
    time_msk = datetime.fromtimestamp(idea.created_ts, MSK)
    nearest = ctx.nearest()
    features = {key: _finite(getattr(ctx, key, None)) for key in NUMERIC_FEATURES}
    features.update({
        "feature_version": SCHEMA_VERSION,
        "minute_msk": time_msk.hour * 60 + time_msk.minute,
        "weekday_msk": time_msk.weekday(),
        "direction": int(idea.direction),
        "setup": str(idea.setup),
        "ticker": str(idea.ticker),
        "source_sector": str(sector or "")[:64],
        "lot": int(ctx.lot),
        "level_count": len(ctx.levels),
        "nearest_level_kind": str(nearest[0])[:80] if nearest else None,
        "nearest_level_distance_pct": _finite(nearest[2]) if nearest else None,
        "fresh": bool(ctx.fresh),
        "has_event_risk": bool(ctx.event_risk),
        "has_news_risk": bool(ctx.news_risk),
    })
    return features


def plan_at_creation(idea) -> dict:
    """Never use this later as proof of a fill."""
    return {
        "trigger": _finite(idea.trigger),
        "entry_lo": _finite(idea.entry_lo),
        "entry_hi": _finite(idea.entry_hi),
        "stop": _finite(idea.stop),
        "target1": _finite(idea.target1),
        "target2": _finite(idea.target2),
        "level_name": str(idea.level_name)[:80],
        "level": _finite(idea.level),
        "initial_confidence": int(idea.confidence),
        "reasons": [str(s)[:200] for s in idea.reasons[:10]],
        "cautions": [str(s)[:200] for s in idea.cautions[:10]],
    }


class MLCollector:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS ml_candidates (
                candidate_id TEXT PRIMARY KEY,
                schema_version INTEGER NOT NULL,
                feature_ts REAL NOT NULL,
                ticker TEXT NOT NULL,
                setup TEXT NOT NULL,
                direction INTEGER NOT NULL,
                source TEXT NOT NULL,
                features_json TEXT NOT NULL,
                plan_json TEXT NOT NULL,
                initial_confidence INTEGER NOT NULL,
                final_confidence INTEGER,
                decision TEXT NOT NULL,
                rejection_reason TEXT NOT NULL DEFAULT '',
                outcome_status TEXT,
                trigger_ts REAL,
                closed_ts REAL,
                entry_price REAL,
                exit_price REAL,
                net_r REAL,
                gross_r REAL,
                commission_r REAL,
                updated_ts REAL NOT NULL
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS ml_decision_idx ON ml_candidates(decision, feature_ts)")
            db.execute("CREATE INDEX IF NOT EXISTS ml_outcome_idx ON ml_candidates(outcome_status, feature_ts)")

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(str(self.path), timeout=3.0)
        try:
            db.execute("PRAGMA busy_timeout=3000")
            with db:
                yield db
        finally:
            db.close()

    def record_candidates(self, observations: list[tuple]) -> None:
        """Save decisions made by the unmodified idea engine in one transaction.

        Observation: (idea, context, engine_gate, reason, source, sector).
        On duplicate IDs, *never* overwrite the feature snapshot.
        """
        if not observations:
            return
        now = time.time()
        with self._connect() as db:
            for idea, ctx, gate, reason, source, sector in observations[:MAX_BATCH]:
                features = features_at_creation(idea, ctx, sector=sector)
                plan = plan_at_creation(idea)
                db.execute(
                    """INSERT OR IGNORE INTO ml_candidates
                       (candidate_id, schema_version, feature_ts, ticker, setup,
                        direction, source, features_json, plan_json,
                        initial_confidence, final_confidence, decision,
                        rejection_reason, updated_ts)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (idea.id, SCHEMA_VERSION, float(idea.created_ts),
                     idea.ticker, idea.setup, idea.direction, source,
                     json.dumps(features, ensure_ascii=False, allow_nan=False),
                     json.dumps(plan, ensure_ascii=False, allow_nan=False),
                     int(idea.confidence), int(idea.confidence), gate,
                     str(reason)[:200], now),
                )

    def update_decisions(self, updates: list[tuple]) -> None:
        """Only change the later decision; never change original features."""
        if not updates:
            return
        now = time.time()
        with self._connect() as db:
            for idea, decision, reason in updates[:MAX_BATCH]:
                db.execute(
                    """UPDATE ml_candidates
                       SET decision=?, rejection_reason=?, final_confidence=?, updated_ts=?
                       WHERE candidate_id=?""",
                    (str(decision)[:40], str(reason)[:200],
                     int(idea.confidence), now, idea.id),
                )

    def update_outcomes(self, ideas: list) -> None:
        """Only queued candidates with observed terminal virtual outcomes have R labels.

        Rejected/no-recipient ideas remain unlabelled (NULL), even if their
        theoretical trigger price is later crossed.
        """
        if not ideas:
            return
        now = time.time()
        with self._connect() as db:
            for idea in ideas[:MAX_BATCH]:
                ended = idea.status in TERMINAL and bool(idea.closed_ts)
                triggered = bool(idea.trigger_ts)
                result = _finite(idea.realized_r) if ended and triggered else None
                db.execute(
                    """UPDATE ml_candidates
                       SET outcome_status=?, trigger_ts=?, closed_ts=?,
                           entry_price=?, exit_price=?,
                           net_r=?, gross_r=?, commission_r=?, updated_ts=?
                       WHERE candidate_id=? AND decision='queued'""",
                    (idea.status,
                     _finite(idea.trigger_ts) if triggered else None,
                     _finite(idea.closed_ts) if ended else None,
                     _finite(idea.entry_price) if triggered else None,
                     _finite(idea.exit_price) if ended else None,
                     result,
                     _finite(idea.gross_r) if result is not None else None,
                     _finite(idea.commission_r) if result is not None else None,
                     now, idea.id),
                )

    def summary(self) -> dict:
        with self._connect() as db:
            total, queued, rejected, labelled = db.execute(
                """SELECT count(*),
                          sum(CASE WHEN decision='queued' THEN 1 ELSE 0 END),
                          sum(CASE WHEN decision NOT IN ('queued','candidate') THEN 1 ELSE 0 END),
                          sum(CASE WHEN net_r IS NOT NULL THEN 1 ELSE 0 END)
                   FROM ml_candidates"""
            ).fetchone()
        return {"total": total or 0, "queued": queued or 0,
                "rejected": rejected or 0, "labelled": labelled or 0,
                "schema_version": SCHEMA_VERSION}

    def export_rows(self, limit: int = 10000) -> list[dict]:
        """Bounded administrative/offline export; never a public endpoint."""
        limit = max(1, min(int(limit), 10000))
        with self._connect() as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute(
                """SELECT * FROM ml_candidates
                   ORDER BY feature_ts DESC, candidate_id LIMIT ?""", (limit,))]

    def prune(self, now: float | None = None) -> int:
        """Optional maintenance; never erase unresolved samples automatically."""
        cutoff = (time.time() if now is None else now) - KEEP_DAYS * 86400
        with self._connect() as db:
            cursor = db.execute(
                """DELETE FROM ml_candidates
                   WHERE feature_ts < ? AND outcome_status IN
                   ('target','stop','protected','expired','cancelled')""",
                (cutoff,),
            )
            return cursor.rowcount
