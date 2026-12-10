"""Telegram Mini App API for StockBot: private editable diary; broker read-only.

Start: python -m miniapp.server behind HTTPS reverse proxy.
No broker order or account-mutation endpoints exist.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import math
import os
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import parse_qsl

from aiohttp import web, ClientSession, ClientTimeout

import moex
from miniapp import diary
from screener import MIN_TURNOVER
from ml_lab import ALLOWED_SCOPES, analyze_file

log = logging.getLogger(__name__)
HERE = Path(__file__).resolve().parent
MSK = timezone(timedelta(hours=3))
TICKERS = ("PLZL", "RUAL", "YDEX", "OZON", "LKOH")
MAX_AUTH_AGE_SEC = 86400
MAX_INIT_DATA_LENGTH = 8192
MAX_JOURNAL_BYTES = 16 * 1024 * 1024


def verify_init_data(raw: str, token: str, now: int | None = None) -> int:
    """Verify Telegram Mini Apps initData HMAC, freshness and user ID."""
    if not raw or len(raw) > MAX_INIT_DATA_LENGTH or not token:
        raise ValueError("missing Telegram authentication")
    pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True)
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError("duplicate auth parameter")
        data[key] = value
    received = data.pop("hash", "")
    if len(received) != 64:
        raise ValueError("missing auth hash")
    check = "\n".join(f"{key}={value}" for key, value in sorted(data.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(received.lower(), expected):
        raise ValueError("invalid Telegram authentication")
    try:
        timestamp = int(data["auth_date"])
        user = json.loads(data["user"])
        user_id = int(user["id"])
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        raise ValueError("invalid user identity") from None
    clock = int(time.time()) if now is None else now
    if timestamp > clock + 60 or clock - timestamp > MAX_AUTH_AGE_SEC or user_id <= 0:
        raise ValueError("expired Telegram authentication")
    return user_id


@web.middleware
async def api_guard(request: web.Request, handler):
    if request.path.startswith("/api/"):
        raw = request.headers.get("X-Telegram-Init-Data", "")
        try:
            request["uid"] = verify_init_data(raw, request.app["bot_token"])
            if request.app["allowed_ids"] and request["uid"] not in request.app["allowed_ids"]:
                raise ValueError("private app")
        except ValueError:
            raise web.HTTPUnauthorized(text="Open StockBot Terminal through Telegram")
    response = await handler(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self' https://telegram.org; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; "
        "frame-ancestors https://web.telegram.org https://*.telegram.org")
    return response


def _journal(path: Path) -> list[dict]:
    try:
        if path.stat().st_size > MAX_JOURNAL_BYTES:
            raise ValueError("journal exceeds size limit")
        data = json.loads(path.read_text(encoding="utf-8"))
        return data.get("ideas", []) if data.get("version") == 1 else []
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        log.exception("Mini App journal unavailable")
        return []


def _mine(rows: list[dict], uid: int) -> list[dict]:
    return [x for x in rows if any(d.get("uid") == uid for d in x.get("deliveries", []))]


def _pf(vals: list[float]) -> float | None:
    pos = sum(r for r in vals if r > 0)
    neg = -sum(r for r in vals if r < 0)
    return round(pos / neg, 2) if neg else None


def _edge(rows: list[dict], data_dir: Path) -> dict:
    finished = [x for x in rows if x.get("trigger_ts", 0) > 0
                and x.get("status") in ("target", "stop", "protected", "expired")
                and isinstance(x.get("realized_r"), (int, float))]
    amounts = [float(x["realized_r"]) for x in finished]
    start = None
    try:
        meta = json.loads((data_dir / "edge_forward_start.json").read_text(encoding="utf-8"))
        start = float(meta["start_ts"])
    except (OSError, ValueError, TypeError, KeyError):
        pass
    fresh = [x for x in finished if start and x.get("created_ts", 0) >= start]
    fresh_r = [float(x["realized_r"]) for x in fresh]
    return {"count": len(finished), "net_r": round(sum(amounts), 2),
            "average_r": round(sum(amounts) / len(amounts), 3) if amounts else 0,
            "pf": _pf(amounts), "wins": sum(r >= .01 for r in amounts),
            "losses": sum(r <= -.01 for r in amounts),
            "forward_start": datetime.fromtimestamp(start, MSK).isoformat() if start else None,
            "forward_count": len(fresh), "forward_net_r": round(sum(fresh_r), 2),
            "forward_pf": _pf(fresh_r), "ready": False}


async def api_dashboard(request: web.Request) -> web.Response:
    uid = request["uid"]
    journal = _mine(_journal(request.app["journal_path"]), uid)
    latest = sorted(journal, key=lambda x: x.get("created_ts", 0), reverse=True)[:30]
    ideas = []
    for x in latest:
        ideas.append({"id": str(x.get("id", ""))[:32],
                      "ticker": str(x.get("ticker", ""))[:12],
                      "direction": int(x.get("direction", 0)),
                      "setup": str(x.get("setup", ""))[:32],
                      "status": str(x.get("status", ""))[:24],
                      "confidence": int(x.get("confidence", 0)),
                      "entry": round(float(x.get("trigger", 0)), 4),
                      "stop": round(float(x.get("stop", 0)), 4),
                      "target": round(float(x.get("target1", 0)), 4),
                      "result_r": round(float(x.get("realized_r", 0)), 3),
                      "created_ts": int(x.get("created_ts", 0))})
    return web.json_response({"as_of": datetime.now(MSK).isoformat(),
                              "user_id": uid, "edge": _edge(journal, request.app["journal_path"].parent),
                              "ideas": ideas, "mode": "paper-and-manual-journal", "trading_enabled": False})


def _idea_detail(x: dict) -> dict:
    """Whitelist signal research fields; never return delivery metadata or private IDs."""
    def number(key: str):
        v = x.get(key)
        try:
            n = float(v)
        except (ValueError, TypeError):
            return None
        return round(n, 5) if math.isfinite(n) else None

    def labels(key: str) -> list[str]:
        values = x.get(key, [])
        return [str(v)[:400] for v in values[:20]] if isinstance(values, list) else []

    levels = x.get("levels", [])
    return {
        "id": str(x.get("id", ""))[:64],
        "ticker": str(x.get("ticker", ""))[:12],
        "direction": int(x.get("direction", 0)),
        "setup": str(x.get("setup", ""))[:40],
        "status": str(x.get("status", ""))[:32],
        "confidence": x.get("confidence"),
        "created_ts": number("created_ts"),
        "trigger_ts": number("trigger_ts"),
        "closed_ts": number("closed_ts"),
        "trigger": number("trigger"),
        "entry_lo": number("entry_lo"),
        "entry_hi": number("entry_hi"),
        "stop": number("stop"),
        "target1": number("target1"),
        "target2": number("target2"),
        "entry_price": number("entry_price"),
        "exit_price": number("exit_price"),
        "realized_r": number("realized_r"),
        "gross_r": number("gross_r"),
        "commission_r": number("commission_r"),
        "mfe_pct": number("mfe_pct"),
        "mae_pct": number("mae_pct"),
        "level_name": str(x.get("level_name", ""))[:150],
        "level": number("level"),
        "spread_pct": number("spread_pct"),
        "market_regime": str(x.get("market_regime", ""))[:100],
        "timeframe_score": number("timeframe_score"),
        "liquidity_rub_min": number("liquidity_rub_min"),
        "hold_minutes": number("hold_minutes"),
        "lot": number("lot"),
        "close_reason": str(x.get("close_reason", ""))[:400],
        "reasons": labels("reasons"),
        "cautions": labels("cautions"),
        "model_only": True,
    }


async def api_signal_detail(request: web.Request) -> web.Response:
    """Require authenticated delivery ownership for every requested idea ID."""
    idea_id = request.match_info["idea_id"]
    matching = next((x for x in _mine(_journal(request.app["journal_path"]), request["uid"])
                     if str(x.get("id", "")) == idea_id), None)
    if matching is None:
        raise web.HTTPNotFound(text="Сигнал недоступен")
    return web.json_response(_idea_detail(matching))


SCREENER_WINDOWS = frozenset(("15m", "30m", "1h", "4h", "1d"))


def _screener_market_snapshot(scr, window: str = "1d") -> dict:
    """Snapshot of the existing live screener universe; never fetches independently.

    Includes *every* selected security, including instruments without sufficient
    intraday history after restart. Missing changes are null, not a fabricated 0%.
    """
    if window not in SCREENER_WINDOWS:
        raise ValueError("Unsupported market interval")
    if scr is None:
        return {"state": "unavailable", "window": window, "total": 0,
                "priced": 0, "with_change": 0, "rows": [],
                "updated_at": None, "minimum_turnover_rub": None,
                "message": "Скринер доступен только в основном процессе StockBot."}

    def safe_number(value):
        try:
            v = float(value)
        except (ValueError, TypeError, OverflowError):
            return None
        return v if math.isfinite(v) else None

    # Background refresher replaces the dictionary atomically.
    current = list(scr.secs.values())
    rows = []
    for sec in current:
        price = safe_number(sec.last) if sec.last_ts else None
        if price is not None and price <= 0:
            price = None
        change = safe_number(sec.change(window)) if price is not None else None
        ts = safe_number(sec.last_ts)
        vol = safe_number(sec.vol_ratio())
        rows.append({
            "ticker": str(sec.ticker),
            "name": str(sec.name),
            "sector": str(sec.sector or ""),
            "price": price,
            "change_pct": round(change, 3) if change is not None else None,
            "turnover_rub": safe_number(sec.turnover),
            "volume_ratio": round(vol, 2) if vol is not None else None,
            "lot": int(sec.lot),
            "decimals": int(sec.decimals),
            "price_at": datetime.fromtimestamp(ts, MSK).isoformat() if ts else None,
        })
    rows.sort(key=lambda x: x["ticker"])
    updated = scr.updated.isoformat() if scr.updated else None
    return {"state": "ready" if rows else "warming",
            "window": window, "total": len(rows),
            "priced": sum(r["price"] is not None for r in rows),
            "with_change": sum(r["change_pct"] is not None for r in rows),
            "rows": rows, "updated_at": updated,
            "minimum_turnover_rub": MIN_TURNOVER,
            "message": ("Скринер загружается. Обнови страницу через минуту."
                        if not rows else None)}


async def api_ml_lab(request: web.Request) -> web.Response:
    """The collector has no per-user ownership; restrict aggregate ML to owner."""
    uid = request["uid"]
    allowed = request.app["allowed_ids"]
    if not allowed or uid not in allowed:
        raise web.HTTPForbidden(text="ML research is owner-only")
    scope = request.query.get("scope", "all")
    if scope not in ALLOWED_SCOPES:
        raise web.HTTPBadRequest(text="Invalid ML scope")
    db_path = request.app["journal_path"].parent / "ml_candidates.sqlite3"
    try:
        # Never fit a model on the aiohttp/Telegram polling event loop.
        report = await asyncio.to_thread(analyze_file, db_path, scope)
    except Exception:
        log.exception("Mini App ML lab read-only report failed")
        raise web.HTTPServiceUnavailable(text="ML lab is temporarily unavailable")
    return web.json_response(report)


async def api_market(request: web.Request) -> web.Response:
    window = request.query.get("window", "1d")
    if window not in SCREENER_WINDOWS:
        raise web.HTTPBadRequest(text="Неизвестный период скринера")
    result = _screener_market_snapshot(request.app["screener"], window)
    return web.json_response(result)


async def api_quotes(request: web.Request) -> web.Response:
    now = time.time()
    cached = request.app["quotes_cache"]
    if cached and now - cached["cached_at"] < 90:
        return web.json_response(cached["payload"])
    async with request.app["quote_lock"]:
        cached = request.app["quotes_cache"]
        if cached and now - cached["cached_at"] < 90:
            return web.json_response(cached["payload"])
        async def one(session, ticker):
            info = await moex.get_security_info(session, ticker)
            if info is None:
                return {"ticker": ticker, "error": "Нет справочной информации"}
            quote = await moex.get_quote(session, info)
            if quote is None:
                return {"ticker": ticker, "error": "Нет котировок"}
            return {"ticker": ticker, "name": info.name, "price": quote.price,
                    "change_pct": round(quote.change_pct, 2), "trading": quote.trading,
                    "as_of": quote.as_of.isoformat(), "source": quote.source}
        async with ClientSession(timeout=ClientTimeout(total=45)) as session:
            result = await asyncio.gather(*(one(session, t) for t in TICKERS),
                                          return_exceptions=True)
        items = [r if isinstance(r, dict) else
                 {"ticker": t, "error": "Источник временно недоступен"}
                 for t, r in zip(TICKERS, result)]
        payload = {"quotes": items, "source": "MOEX ISS", "realtime": False,
                   "as_of": datetime.now(MSK).isoformat()}
        request.app["quotes_cache"] = {"payload": payload, "cached_at": now}
        return web.json_response(payload)


async def api_diary_list(request: web.Request) -> web.Response:
    uid = request["uid"]
    return web.json_response(diary.list_trades(request.app["diary_path"], uid))


async def api_diary_sync(request: web.Request) -> web.Response:
    uid = request["uid"]
    ideas = _mine(_journal(request.app["journal_path"]), uid)
    count = diary.sync_taken(request.app["diary_path"], uid, ideas)
    return web.json_response({"imported": count})


async def api_diary_create(request: web.Request) -> web.Response:
    payload = await request.json()
    try:
        result = diary.create_trade(request.app["diary_path"], request["uid"], payload)
    except diary.DiaryError as exc:
        raise web.HTTPBadRequest(text=str(exc)) from exc
    return web.json_response(result, status=201)


async def api_diary_update(request: web.Request) -> web.Response:
    payload = await request.json()
    if not isinstance(payload, dict) or "revision" not in payload:
        raise web.HTTPBadRequest(text="Нужна версия записи")
    revision = payload["revision"]
    fields = {k: v for k, v in payload.items() if k != "revision"}
    try:
        result = diary.update_trade(request.app["diary_path"], request["uid"],
                                    int(request.match_info["trade_id"]), fields, revision)
    except diary.DiaryNotFound as exc:
        raise web.HTTPNotFound(text=str(exc)) from exc
    except diary.DiaryConflict as exc:
        raise web.HTTPConflict(text=str(exc)) from exc
    except diary.DiaryError as exc:
        raise web.HTTPBadRequest(text=str(exc)) from exc
    return web.json_response(result)


async def api_diary_history(request: web.Request) -> web.Response:
    try:
        events = diary.trade_events(request.app["diary_path"], request["uid"],
                                    int(request.match_info["trade_id"]))
    except diary.DiaryNotFound as exc:
        raise web.HTTPNotFound(text=str(exc)) from exc
    return web.json_response({"events": events})


async def index(request: web.Request) -> web.Response:
    return web.FileResponse(HERE / "index.html")


async def app_js(request: web.Request) -> web.Response:
    return web.FileResponse(HERE / "app.js")


async def diary_js(request: web.Request) -> web.Response:
    return web.FileResponse(HERE / "diary.js")


async def time_utils_js(request: web.Request) -> web.Response:
    return web.FileResponse(HERE / "time-utils.js")


async def market_js(request: web.Request) -> web.Response:
    return web.FileResponse(HERE / "market.js")


async def signal_details_js(request: web.Request) -> web.Response:
    return web.FileResponse(HERE / "signal-details.js")


async def ml_lab_js(request: web.Request) -> web.Response:
    return web.FileResponse(HERE / "ml-lab.js")


def create_app(bot_token: str | None = None, journal_path: str | None = None,
               screener=None) -> web.Application:
    token = bot_token or os.getenv("WEBAPP_BOT_TOKEN") or os.getenv("BOT_TOKEN", "")
    if not token:
        raise RuntimeError("WEBAPP_BOT_TOKEN or BOT_TOKEN is required")
    root = Path(journal_path or (Path(os.getenv("DATA_FILE", "data/users.json")).parent / "ideas.json"))
    app = web.Application(middlewares=[api_guard], client_max_size=16 * 1024)
    app["bot_token"] = token
    app["allowed_ids"] = {int(x) for x in os.getenv("OWNER_ID", "").replace(";", ",").split(",")
                          if x.strip().isdigit()}
    app["screener"] = screener
    app["journal_path"] = root
    app["diary_path"] = root.parent / "miniapp_diary.sqlite3"
    diary.initialize(app["diary_path"])
    app["quotes_cache"] = None
    app["quote_lock"] = asyncio.Lock()
    app.router.add_get("/", index)
    app.router.add_get("/app.js", app_js)
    app.router.add_get("/diary.js", diary_js)
    app.router.add_get("/time-utils.js", time_utils_js)
    app.router.add_get("/market.js", market_js)
    app.router.add_get("/signal-details.js", signal_details_js)
    app.router.add_get("/ml-lab.js", ml_lab_js)
    app.router.add_get("/api/dashboard", api_dashboard)
    app.router.add_get("/api/signals/{idea_id:[A-Za-z0-9_-]+}", api_signal_detail)
    app.router.add_get("/api/quotes", api_quotes)
    app.router.add_get("/api/market", api_market)
    app.router.add_get("/api/ml-lab", api_ml_lab)
    app.router.add_get("/api/diary", api_diary_list)
    app.router.add_post("/api/diary", api_diary_create)
    app.router.add_post("/api/diary/sync", api_diary_sync)
    app.router.add_patch("/api/diary/{trade_id:[0-9]+}", api_diary_update)
    app.router.add_get("/api/diary/{trade_id:[0-9]+}/history", api_diary_history)
    return app


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    web.run_app(create_app(), host=os.getenv("MINIAPP_HOST", "127.0.0.1"),
                port=int(os.getenv("MINIAPP_PORT", "8088")))
