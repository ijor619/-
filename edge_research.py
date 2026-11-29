"""Read-only, forward-separated trading-idea research. Never places broker orders.

All reports show completed triggered ideas delivered to a user. An immutable,
local timestamp starts the forward trial when the user first runs /edge.
The trial policy should remain frozen during its evaluation period.
"""
from __future__ import annotations

import json
import math
import os
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Iterable

from ideas import TERMINAL, Idea, is_tradeable

MSK = timezone(timedelta(hours=3))
EXTRA_ROUND_TRIP_BPS = 10.0  # additional 0.05% on entry + 0.05% on exit
MIN_FORWARD_TRADES = 100
MIN_FORWARD_DAYS = 30
MIN_PROFIT_FACTOR = 1.30
MIN_STRESSED_PF = 1.15
MIN_STRESSED_EXPECTANCY_R = 0.10
MAX_DRAWDOWN_R = 12.0


def trial_start(data_dir: str, now: float | None = None) -> float:
    """Create once, atomically; never move the trial start date backwards."""
    path = os.path.join(data_dir, "edge_forward_start.json")
    os.makedirs(data_dir, exist_ok=True)
    t = float(time.time() if now is None else now)
    payload = json.dumps({"version": 1, "start_ts": t, "policy": "edge-v1"})
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(payload)
    with open(path, encoding="utf-8") as file:
        data = json.load(file)
    if data.get("version") != 1 or data.get("policy") != "edge-v1":
        raise ValueError("unknown or changed forward-trial policy")
    start = float(data["start_ts"])
    if not math.isfinite(start) or start <= 0 or start > time.time() + 300:
        raise ValueError("invalid forward-trial start timestamp")
    return start


def _executed(rows: Iterable[Idea]) -> list[Idea]:
    return sorted(
        (x for x in rows if x.trigger_ts > 0 and x.status in TERMINAL
         and x.entry_price > 0 and x.exit_price > 0 and x.stop > 0
         and math.isfinite(x.realized_r)),
        key=lambda x: (x.closed_ts, x.id),
    )


def _extra_cost_r(x: Idea, extra_bps: float = EXTRA_ROUND_TRIP_BPS) -> float:
    """Extra, on top of *already-recorded* entry+exit broker commissions."""
    risk_per_share = abs(x.entry_price - x.stop)
    if risk_per_share <= 0:
        return 0.0
    return ((x.entry_price + x.exit_price) / 2.0) * (extra_bps / 10_000) / risk_per_share


def metrics(rows: Iterable[Idea], extra_bps: float = EXTRA_ROUND_TRIP_BPS) -> dict:
    xs = _executed(rows)
    net = [x.realized_r for x in xs]
    stressed = [x.realized_r - _extra_cost_r(x, extra_bps) for x in xs]
    equity, peak, max_dd = 0.0, 0.0, 0.0
    for r in stressed:
        equity += r
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)

    def pf(vals: list[float]) -> float | None:
        profits = sum(x for x in vals if x > 0)
        losses = -sum(x for x in vals if x < 0)
        return profits / losses if losses > 0 else (math.inf if profits else None)

    return {
        "n": len(xs),
        "days": len({datetime.fromtimestamp(x.trigger_ts, MSK).date() for x in xs}),
        "net_r": sum(net),
        "gross_r": sum(x.gross_r for x in xs),
        "commission_r": sum(x.commission_r for x in xs),
        "avg_r": sum(net) / len(xs) if xs else 0.0,
        "pf": pf(net),
        "stressed_r": sum(stressed),
        "stressed_avg_r": sum(stressed) / len(xs) if xs else 0.0,
        "stressed_pf": pf(stressed),
        "max_drawdown_r": max_dd,
        "wins": sum(r > 0.01 for r in net),
        "losses": sum(r < -0.01 for r in net),
        "timed": sum(x.status == "expired" for x in xs),
    }


def _fmt_pf(x: float | None) -> str:
    if x is None:
        return "—"
    if math.isinf(x):
        return "∞"
    return f"{x:.2f}"


def _metric_lines(label: str, rows: list[Idea]) -> list[str]:
    d = metrics(rows)
    return [
        f"<b>{label}</b>: {d['n']} сделок / {d['days']} дней",
        f"Итог: {d['net_r']:+.2f}R; среднее {d['avg_r']:+.3f}R; PF {_fmt_pf(d['pf'])}",
        f"С дополнительными {EXTRA_ROUND_TRIP_BPS:g} б.п. издержек: "
        f"{d['stressed_r']:+.2f}R; среднее {d['stressed_avg_r']:+.3f}R; "
        f"PF {_fmt_pf(d['stressed_pf'])}; просадка {d['max_drawdown_r']:.1f}R",
        f"Плюс/минус: {d['wins']}/{d['losses']}; по времени: {d['timed']}",
    ]


def _gate(rows: list[Idea]) -> list[str]:
    d = metrics(rows)
    checks = [
        ("≥100 сделок", d["n"] >= MIN_FORWARD_TRADES),
        ("≥30 разных дней входа", d["days"] >= MIN_FORWARD_DAYS),
        ("PF ≥1.30 после комиссии", d["pf"] is not None and d["pf"] >= MIN_PROFIT_FACTOR),
        ("PF ≥1.15 при доп. издержках", d["stressed_pf"] is not None and d["stressed_pf"] >= MIN_STRESSED_PF),
        ("Ожидание ≥+0.10R при доп. издержках", d["stressed_avg_r"] >= MIN_STRESSED_EXPECTANCY_R and d["n"] > 0),
        ("Просадка ≤12R", d["n"] > 0 and d["max_drawdown_r"] <= MAX_DRAWDOWN_R),
    ]
    return [("✅ " if ok else "❌ ") + name for name, ok in checks]


def report(all_ideas: Iterable[Idea], uid: int, data_dir: str,
           now: float | None = None, days: int = 180) -> str:
    current = float(time.time() if now is None else now)
    cutoff = current - max(1, min(int(days), 180)) * 86400
    start = trial_start(data_dir, now=current)
    delivered = [x for x in all_ideas if x.created_ts >= cutoff
                 and any(d.uid == uid for d in x.deliveries)]
    history = _executed(delivered)
    # The previously developed tradeability policy is assessed retrospectively
    # for old records. Do not interpret that as a historical live decision.
    eligible = [x for x in history if is_tradeable(x)]
    forward = [x for x in eligible if x.created_ts >= start]
    start_label = datetime.fromtimestamp(start, MSK).strftime("%d.%m.%Y %H:%M МСК")
    lines = [
        "🔬 <b>StockBot · проверка торгового преимущества</b>",
        f"Старт независимого наблюдения: <b>{start_label}</b>",
        "Алгоритм не отправляет реальные заявки.",
        "",
        *_metric_lines("Вся история (описательная)", history),
        "",
        *_metric_lines("Исторический фильтр (ретроспективно)", eligible),
        "",
        *_metric_lines("Новые идеи после старта (проверочная выборка)", forward),
        "",
        "<b>Пороги для дальнейшего исследования:</b>",
        *_gate(forward),
    ]
    if forward:
        groups: dict[str, list[Idea]] = defaultdict(list)
        for x in forward:
            groups[f"{x.ticker}/{x.setup}/{'L' if x.direction > 0 else 'S'}"].append(x)
        lines.append("")
        lines.append("<b>Новые сделки по группам (не выбирать задним числом):</b>")
        for name, xs in sorted(groups.items(), key=lambda item: -len(item[1]))[:8]:
            d = metrics(xs)
            lines.append(f"{name}: n={d['n']}, E={d['avg_r']:+.2f}R")
    lines.extend([
        "",
        "<i>Пороговые проверки — исследовательские, не разрешение на реальную торговлю. "
        "Симуляция использует рассчитанные входы/выходы без реальных исполнений. "
        "Комиссия 0.04% на каждую сторону уже учтена в журнале; "
        "дополнительные 10 б.п. — стресс-сценарий, не измеренное проскальзывание. "
        "Идеи могут пересекаться по времени, сумма R не равна доходности счёта. "
        "При смене стратегии/фильтров нужен новый независимый период.</i>",
    ])
    return "\n".join(lines)
