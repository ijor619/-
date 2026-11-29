"""Editable Telegram Mini App trade diary with per-user SQLite isolation.

Only a personal diary: never interacts with broker/order APIs. Telegram's
"Взял" button creates a *draft*, not evidence of an executed order.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
import time
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

MSK = timezone(timedelta(hours=3))
FEE_PER_SIDE = 0.0004
TRADE_MODES = {"paper", "manual_real"}
STATUSES = {"draft", "open", "closed"}
EDITABLE = {
    "ticker", "direction", "mode", "status", "quantity", "entry_price",
    "exit_price", "stop_price", "target_price", "entry_ts", "exit_ts",
    "fee_override_rub", "notes",
}
FIELDS = (
    "id", "uid", "source_idea_id", "source_kind", "plan_entry", "plan_created_ts",
    "ticker", "direction", "mode", "status", "quantity", "entry_price",
    "exit_price", "stop_price", "target_price", "entry_ts", "exit_ts",
    "fee_override_rub", "notes", "created_ts", "updated_ts", "revision",
)


class DiaryError(ValueError):
    """Invalid journal edit; no data was written."""


class DiaryConflict(Exception):
    """Optimistic concurrency token is stale."""


class DiaryNotFound(Exception):
    """Trade does not exist for this Telegram user."""


@contextmanager
def connect(path: str | Path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 10000")
        with conn:
            yield conn
    finally:
        conn.close()


def initialize(path: str | Path) -> None:
    with connect(path) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS diary_trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            uid INTEGER NOT NULL,
            source_idea_id TEXT,
            source_kind TEXT NOT NULL DEFAULT 'manual',
            plan_entry REAL NOT NULL DEFAULT 0,
            plan_created_ts REAL,
            ticker TEXT NOT NULL,
            direction INTEGER NOT NULL CHECK(direction IN (-1, 1)),
            mode TEXT NOT NULL CHECK(mode IN ('paper', 'manual_real')),
            status TEXT NOT NULL CHECK(status IN ('draft', 'open', 'closed')),
            quantity REAL NOT NULL DEFAULT 0,
            entry_price REAL NOT NULL DEFAULT 0,
            exit_price REAL NOT NULL DEFAULT 0,
            stop_price REAL NOT NULL DEFAULT 0,
            target_price REAL NOT NULL DEFAULT 0,
            entry_ts REAL,
            exit_ts REAL,
            fee_override_rub REAL,
            notes TEXT NOT NULL DEFAULT '',
            created_ts REAL NOT NULL,
            updated_ts REAL NOT NULL,
            revision INTEGER NOT NULL DEFAULT 1,
            UNIQUE(uid, source_idea_id)
        )""")
        db.execute("""CREATE INDEX IF NOT EXISTS diary_user_recent
            ON diary_trades(uid, updated_ts DESC)""")
        db.execute("""CREATE TABLE IF NOT EXISTS diary_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            uid INTEGER NOT NULL,
            trade_id INTEGER NOT NULL REFERENCES diary_trades(id),
            event_type TEXT NOT NULL,
            occurred_ts REAL NOT NULL,
            before_json TEXT,
            after_json TEXT NOT NULL
        )""")
        db.execute("""CREATE INDEX IF NOT EXISTS diary_events_user_trade
            ON diary_events(uid, trade_id, id DESC)""")


def _number(value: Any, label: str, *, allow_none=False, max_value=1e12) -> float | None:
    if allow_none and value in (None, ""):
        return None
    if isinstance(value, bool):
        raise DiaryError(f"{label}: должно быть число")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise DiaryError(f"{label}: должно быть число") from None
    if not math.isfinite(number) or not 0 <= number <= max_value:
        raise DiaryError(f"{label}: недопустимое значение")
    return number


def _timestamp(value: Any, label: str) -> float | None:
    number = _number(value, label, allow_none=True, max_value=4102444800)
    if number is not None and number < 1262304000:
        raise DiaryError(f"{label}: укажи дату после 2010 года")
    return number


def _validate(body: dict, existing: dict | None = None) -> dict:
    if not isinstance(body, dict) or set(body) - EDITABLE:
        raise DiaryError("Некорректные поля сделки")
    data = {
        "ticker": "", "direction": 1, "mode": "paper", "status": "draft",
        "quantity": 0.0, "entry_price": 0.0, "exit_price": 0.0,
        "stop_price": 0.0, "target_price": 0.0, "entry_ts": None,
        "exit_ts": None, "fee_override_rub": None, "notes": "",
    }
    if existing:
        data.update({field: existing[field] for field in data})
    data.update(body)
    ticker = str(data["ticker"]).strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9]{0,9}", ticker):
        raise DiaryError("Тикер: только латинские буквы и цифры, до 10 символов")
    data["ticker"] = ticker
    if isinstance(data["direction"], bool) or data["direction"] not in (-1, 1):
        raise DiaryError("Направление должно быть лонг или шорт")
    if not isinstance(data["mode"], str) or data["mode"] not in TRADE_MODES:
        raise DiaryError("Неизвестный тип сделки")
    if not isinstance(data["status"], str) or data["status"] not in STATUSES:
        raise DiaryError("Неизвестный статус сделки")
    for field in ("entry_price", "exit_price", "stop_price", "target_price"):
        data[field] = _number(data[field], field, max_value=1e9)
    qty = _number(data["quantity"], "Количество акций", max_value=1e9)
    if qty != int(qty):
        raise DiaryError("Количество акций должно быть целым")
    data["quantity"] = int(qty)
    data["fee_override_rub"] = _number(
        data["fee_override_rub"], "Комиссия", allow_none=True, max_value=1e9)
    data["entry_ts"] = _timestamp(data["entry_ts"], "Время входа")
    data["exit_ts"] = _timestamp(data["exit_ts"], "Время выхода")
    if not isinstance(data["notes"], str) or len(data["notes"]) > 3000:
        raise DiaryError("Заметка не должна превышать 3000 символов")
    if data["status"] in ("open", "closed"):
        if not data["quantity"] or not data["entry_price"]:
            raise DiaryError("Укажи реальную цену входа и количество акций")
        data["entry_ts"] = data["entry_ts"] or time.time()
    if data["status"] == "closed":
        if not data["exit_price"]:
            raise DiaryError("Для закрытой сделки нужна цена выхода")
        data["exit_ts"] = data["exit_ts"] or time.time()
        if data["exit_ts"] < data["entry_ts"]:
            raise DiaryError("Выход не может быть раньше входа")
    if data["status"] != "closed":
        data["exit_ts"] = None
    return data


def _calendar_date(row: dict) -> str:
    """One historical date per journal record, always in Moscow time.

    Draft: date of original signal if imported, else draft creation.
    Open: actual user-entered entry time, else creation.
    Closed: actual user-entered exit time, else last edit.
    """
    state = row["status"]
    if state == "draft":
        stamp = row["plan_created_ts"] or row["created_ts"]
    elif state == "open":
        stamp = row["entry_ts"] or row["created_ts"]
    else:
        stamp = row["exit_ts"] or row["updated_ts"]
    return datetime.fromtimestamp(stamp, MSK).date().isoformat()


def _row_dict(row: sqlite3.Row | dict) -> dict:
    result = dict(row)
    result.pop("uid", None)
    result["calendar_date"] = _calendar_date(result)
    if result["status"] == "closed" and result["entry_price"] > 0 and result["quantity"] > 0:
        q, entry, exit_ = result["quantity"], result["entry_price"], result["exit_price"]
        gross = (exit_ - entry) * q * result["direction"]
        fee = result["fee_override_rub"]
        if fee is None:
            fee = FEE_PER_SIDE * q * (entry + exit_)
        net = gross - fee
        risk = abs(entry - result["stop_price"]) * q
        # A stop on the wrong side is invalid for R, even though a user may
        # intentionally record one and still calculate RUB P&L.
        stop_ok = ((result["direction"] == 1 and result["stop_price"] < entry)
                   or (result["direction"] == -1 and result["stop_price"] > entry))
        result["pnl"] = {
            "gross_rub": round(gross, 2),
            "fee_rub": round(fee, 2),
            "net_rub": round(net, 2),
            "net_pct": round(net / (entry * q) * 100, 3),
            "r": round(net / risk, 3) if stop_ok and risk > 0 else None,
            "fee_source": "manual" if result["fee_override_rub"] is not None else "estimated",
        }
    else:
        result["pnl"] = None
    return result


def _event(db: sqlite3.Connection, uid: int, trade_id: int, kind: str,
           before: dict | None, after: dict) -> None:
    # Private journal events, not broker execution records.
    db.execute("""INSERT INTO diary_events
        (uid,trade_id,event_type,occurred_ts,before_json,after_json)
        VALUES(?,?,?,?,?,?)""",
        (uid, trade_id, kind, time.time(),
         json.dumps(before, ensure_ascii=False) if before else None,
         json.dumps(after, ensure_ascii=False)))


def _fetch(db: sqlite3.Connection, uid: int, trade_id: int) -> dict:
    row = db.execute("SELECT * FROM diary_trades WHERE uid=? AND id=?", (uid, trade_id)).fetchone()
    if row is None:
        raise DiaryNotFound("Сделка не найдена")
    return dict(row)


def _insert(db: sqlite3.Connection, uid: int, data: dict,
            *, source_id: str | None = None, plan_entry: float = 0,
            plan_created_ts: float | None = None) -> dict:
    now = time.time()
    columns = [
        "uid", "source_idea_id", "source_kind", "plan_entry", "plan_created_ts",
        *data.keys(), "created_ts", "updated_ts", "revision",
    ]
    values = [
        uid, source_id, "signal_taken" if source_id else "manual",
        plan_entry, plan_created_ts, *data.values(), now, now, 1,
    ]
    cursor = db.execute(
        f"INSERT INTO diary_trades({','.join(columns)}) VALUES({','.join('?' for _ in columns)})",
        values)
    inserted = _fetch(db, uid, cursor.lastrowid)
    _event(db, uid, cursor.lastrowid, "signal_import" if source_id else "create",
           None, inserted)
    return _row_dict(inserted)


def create_trade(path: str | Path, uid: int, payload: dict) -> dict:
    data = _validate(payload)
    with connect(path) as db:
        return _insert(db, uid, data)


def update_trade(path: str | Path, uid: int, trade_id: int,
                 payload: dict, revision: int) -> dict:
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
        raise DiaryError("Отсутствует номер версии сделки")
    with connect(path) as db:
        original = _fetch(db, uid, trade_id)
        if original["revision"] != revision:
            raise DiaryConflict("Сделка уже изменена в другом окне — обнови страницу")
        data = _validate(payload, original)
        updated_at = time.time()
        assignments = ", ".join(f"{key}=?" for key in data)
        values = [*data.values(), updated_at, uid, trade_id, revision]
        cursor = db.execute(
            f"UPDATE diary_trades SET {assignments},updated_ts=?,revision=revision+1 "
            "WHERE uid=? AND id=? AND revision=?", values)
        if cursor.rowcount != 1:
            raise DiaryConflict("Сделка уже изменена в другом окне")
        new = _fetch(db, uid, trade_id)
        _event(db, uid, trade_id, "edit", original, new)
        return _row_dict(new)


def sync_taken(path: str | Path, uid: int, ideas: list[dict]) -> int:
    """Import taken signals only as empty execution drafts, idempotently."""
    count = 0
    with connect(path) as db:
        for idea in ideas:
            if not isinstance(idea, dict):
                continue
            if not any(d.get("uid") == uid and d.get("decision") == "taken"
                       for d in idea.get("deliveries", [])):
                continue
            idea_id = str(idea.get("id", ""))
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", idea_id):
                continue
            if db.execute("SELECT id FROM diary_trades WHERE uid=? AND source_idea_id=?",
                          (uid, idea_id)).fetchone():
                continue
            try:
                payload = _validate({
                    "ticker": idea.get("ticker"),
                    "direction": idea.get("direction"),
                    "mode": "paper",
                    "status": "draft",
                    "entry_price": 0,  # no broker fill was confirmed
                    "quantity": 0,
                    "stop_price": idea.get("stop", 0),
                    "target_price": idea.get("target1", 0),
                })
                plan = _number(idea.get("trigger", 0), "Плановая цена входа", max_value=1e9)
                _insert(db, uid, payload, source_id=idea_id,
                        plan_entry=plan, plan_created_ts=idea.get("created_ts"))
                count += 1
            except (DiaryError, sqlite3.IntegrityError):
                continue
    return count


def list_trades(path: str | Path, uid: int, limit: int = 250) -> dict:
    with connect(path) as db:
        rows = db.execute(
            "SELECT * FROM diary_trades WHERE uid=? ORDER BY updated_ts DESC,id DESC LIMIT ?",
            (uid, min(max(1, limit), 500))).fetchall()
    trades = [_row_dict(row) for row in rows]
    completed = [t for t in trades if t["status"] == "closed" and t["pnl"]]
    groups: dict[str, dict] = {}
    calendar: dict[tuple[str, str], dict] = defaultdict(
        lambda: {"count": 0, "draft": 0, "open": 0, "closed": 0, "net_rub": 0.0})
    for mode in ("paper", "manual_real"):
        group = [t for t in completed if t["mode"] == mode]
        positives = [t for t in group if t["pnl"]["net_rub"] > 0]
        gains = sum(t["pnl"]["net_rub"] for t in positives)
        losses = -sum(t["pnl"]["net_rub"] for t in group if t["pnl"]["net_rub"] < 0)
        groups[mode] = {
            "closed": len(group),
            "wins": len(positives),
            "losses": sum(t["pnl"]["net_rub"] < 0 for t in group),
            "net_rub": round(sum(t["pnl"]["net_rub"] for t in group), 2),
            "pf": round(gains / losses, 2) if losses > 0 else None,
        }
    for trade in trades:
        d = calendar[(trade["calendar_date"], trade["mode"])]
        d["count"] += 1
        d[trade["status"]] += 1
        # Never suggest an unrealised gain for draft/open entries.
        if trade["status"] == "closed" and trade["pnl"] is not None:
            d["net_rub"] += trade["pnl"]["net_rub"]
    days = [{"date": date, "mode": mode, **{k: round(v, 2) if k == "net_rub" else v
             for k, v in data.items()}}
            for (date, mode), data in sorted(calendar.items(), reverse=True)]
    return {"trades": trades, "summary": groups, "calendar": days,
            "commission_per_side_pct": FEE_PER_SIDE * 100,
            "source": "manual diary, not broker-verified"}


def trade_events(path: str | Path, uid: int, trade_id: int) -> list[dict]:
    with connect(path) as db:
        _fetch(db, uid, trade_id)
        events = db.execute(
            """SELECT id, event_type, occurred_ts, before_json, after_json
               FROM diary_events WHERE uid=? AND trade_id=?
               ORDER BY id DESC LIMIT 50""", (uid, trade_id)).fetchall()
    return [{"id": x["id"], "event_type": x["event_type"],
             "occurred_ts": x["occurred_ts"],
             "before": json.loads(x["before_json"]) if x["before_json"] else None,
             "after": json.loads(x["after_json"])} for x in events]
