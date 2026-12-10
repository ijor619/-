"""Conservative, opt-in market-wide idea scanning policy.

Uses the already-filtered StockBot screener universe; never submits broker orders.
"""
from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, timezone

MSK = timezone(timedelta(hours=3))
MARKET_BATCH_SIZE = max(1, min(3, int(os.getenv("IDEA_MARKET_BATCH_SIZE", "2"))))
MARKET_SCAN_INTERVAL = max(60, int(os.getenv("IDEA_MARKET_SCAN_INTERVAL", "90")))
MARKET_MAX_DAILY_ALERTS = max(1, min(10, int(os.getenv("IDEA_MARKET_MAX_DAILY_ALERTS", "6"))))
MARKET_MIN_CONFIDENCE = max(65, min(95, int(os.getenv("IDEA_MARKET_MIN_CONFIDENCE", "75"))))
MARKET_MIN_TURNOVER_RUB = max(50_000_000, float(os.getenv("IDEA_MARKET_MIN_TURNOVER_RUB", "100000000")))
MARKET_MAX_UNIVERSE = 120
MARKET_FOCUS_COUNT = max(1, min(4, int(os.getenv("IDEA_MARKET_FOCUS_COUNT", "3"))))


def eligible_tickers(screener) -> list[str]:
    """Only liquid securities from the existing warm, priced screener universe."""
    if screener is None or not screener.secs:
        return []
    now = time.time()
    eligible = [
        sec for sec in list(screener.secs.values())
        if sec.turnover >= MARKET_MIN_TURNOVER_RUB
        and sec.last > 0 and sec.last_ts > 0
        and 0 <= now - sec.last_ts <= 180
    ]
    eligible.sort(key=lambda sec: (-sec.turnover, sec.ticker))
    return [sec.ticker for sec in eligible[:MARKET_MAX_UNIVERSE]]


class MarketRotation:
    def __init__(self) -> None:
        self.cursor = 0
        self.last_batch_ts = 0.0
        self.checked = 0
        self.last_batch: list[str] = []
        self.universe_count = 0
        self.last_error = ""
        self.focus_tickers: list[str] = []

    def focus(self, screener, watched: set[str]) -> list[str]:
        """Monitor a bounded set of active movers continuously for confirmations.

        Rest of the screener still gets a low-rate rotating discovery pass.
        """
        pool = eligible_tickers(screener)
        scored = []
        for ticker in pool:
            if ticker in watched:
                continue
            sec = screener.secs[ticker]
            pct = sec.change("15m")
            # No history != 0% market move; still admit liquid candidates
            # as a low-priority fallback after a restart.
            strength = abs(pct) if pct is not None else -1.0
            scored.append((strength, sec.turnover, ticker))
        scored.sort(key=lambda t: (-t[0], -t[1], t[2]))
        self.focus_tickers = [ticker for _, _, ticker in scored[:MARKET_FOCUS_COUNT]]
        return self.focus_tickers

    def next_batch(self, screener, watched: set[str], *, now: float | None = None) -> list[str]:
        now = time.time() if now is None else now
        if now - self.last_batch_ts < MARKET_SCAN_INTERVAL:
            return []
        pool = [t for t in eligible_tickers(screener) if t not in watched]
        self.universe_count = len(pool)
        if not pool:
            self.last_batch = []
            return []
        count = min(MARKET_BATCH_SIZE, len(pool))
        result = [pool[(self.cursor + i) % len(pool)] for i in range(count)]
        self.cursor = (self.cursor + count) % len(pool)
        self.last_batch_ts = now
        self.last_batch = result
        self.checked += len(result)
        return result


def eligible_for_market_alert(profile, confidence: int, *, daily_sent: int, hour_msk: int) -> bool:
    """User must explicitly opt in; extra market ideas have a daily notification cap."""
    return bool(
        profile.idea_alerts
        and profile.idea_market_alerts
        and not profile.is_quiet(hour_msk)
        and confidence >= max(profile.idea_min_conf, MARKET_MIN_CONFIDENCE)
        and daily_sent < MARKET_MAX_DAILY_ALERTS
    )


def market_daily_count(journal, uid: int, *, now: float | None = None) -> int:
    now = time.time() if now is None else now
    today = datetime.fromtimestamp(now, MSK).date()
    count = 0
    for idea in journal.ideas:
        for delivery in idea.deliveries:
            if delivery.uid != uid or not delivery.sent_ts:
                continue
            if datetime.fromtimestamp(delivery.sent_ts, MSK).date() == today:
                if getattr(delivery, "market", False):
                    count += 1
    return count
