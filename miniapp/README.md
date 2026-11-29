# StockBot Terminal — Telegram Mini App MVP

A mobile **research + editable personal trading diary** for an existing StockBot bot. Market data and broker access remain read-only. Personal journal records can be created and edited through the authenticated API; no broker orders are ever placed. Frontend uses HTML/CSS/JavaScript without a build step; backend uses aiohttp + SQLite.

## Scope of this first iteration

- Overview: historical net R, average results, PF and executed-idea count.
- Overview: MOEX quotes for five watchlist securities, with individual timestamps; dedicated **Market** tab lists the *entire live filtered screener universe* (currently ~73 symbols, dynamic), not only the watchlist. Every row includes last price/time, change for selected 15m/30m/1h/4h/1d period when available, daily turnover and sector. Search/sort/filter runs in-browser. Unavailable history remains blank, never falsely 0%.
- Ideas: the most recent 30 **delivered to the authenticated user**, no details about other users.
- Research: historical results and the independent post-`/edge 180` observation period.
- Diary: editable paper/manual-real trade records, quantity, entry/exit prices and dates, stop/target, fee override, notes, separate P&L in rubles, R and percent.
- Idempotent **explicit** import of Telegram «Взял» decisions as drafts with NO assumed fill. Telegram signal data are never overwritten by the diary.
- Separate paper/manual-real statistics and paper calendar of closed trades; immutable audit history of each journal edit, optimistic revision conflict handling.
- **No broker order, account-management or trade-execution endpoints. No simulated portfolio claiming real profitability.**

## Run behind HTTPS (separate service)

Run the Mini App API from the repository root, using the same **persistent** `data` directory as the bot. The existing `ideas.json` is read-only; the API writes only its own `miniapp_diary.sqlite3` and SQLite-managed sidecars there:

```bash
export WEBAPP_BOT_TOKEN='<the Telegram token of the EXISTING StockBot>'
export DATA_FILE='/app/data/users.json'
export MOEX_CA_BUNDLE='/app/certs/russian_trusted_root_ca.pem'
export MINIAPP_HOST='127.0.0.1'
export MINIAPP_PORT='8088'
python -m miniapp.server
```

The `DATA_FILE` directory locates `ideas.json`, `edge_forward_start.json` and persistent diary database `miniapp_diary.sqlite3`. The API needs read access to existing bot data and **write access to its own SQLite diary file**. If deployed separately, use safely synchronized read-only copies of bot journals and a persistent writable volume for the diary. **Do not place SQLite on an unsafe network-mounted filesystem or assume Bothost exposes a second process/shared writable volume.** Verify hosting support first and back up the diary database regularly.

Publish the service behind a valid HTTPS reverse proxy (e.g. `https://terminal.example.com/`). Ensure the proxy does not cache private API responses. The service defaults to listening on loopback; configure `MINIAPP_HOST` only if a trusted reverse proxy or container network requires it.

Then on the **existing bot's** deployment, configure:

```bash
MINIAPP_URL=https://terminal.example.com/
```

Restart/redeploy the bot and send `/terminal` in your private chat with it. Telegram displays a Web App button. The browser sends `Telegram.WebApp.initData` to the backend; **the backend verifies its HMAC using the existing bot token** and rejects stale or tampered tokens. The API also enforces `OWNER_ID` when configured; set the same `OWNER_ID` as the bot for a private deployment.

**Do not place BOT_TOKEN, T-Invest secrets, OWNER_ID or any API keys in the frontend or URL.** `WEBAPP_BOT_TOKEN` must only be set on the API server. Never ask users to paste this secret into a browser.

## Local verification

```bash
python -m unittest tests.test_miniapp tests.test_trade_diary -v
python -m unittest discover -s tests -p 'test_*.py' -v
```

Opening the frontend outside Telegram deliberately does not reveal personal account/idea data; no demo login bypass is built into production.

## Deployment and next increments

1. Confirm a persistent shared `data` directory and HTTPS hosting for the independent API.
2. Run the server using the same bot token and test `/terminal` in the existing bot.
3. In a separate PR, expand the screener to 73+ instruments with filtering/pagination; this MVP intentionally shows only the existing five watchlist stocks.
4. Later add candlesticks, native broker **read-only** execution import with immutable fill records, richer `/edge` analytics, screenshots and optional push refresh. Journal edits are NOT evidence of broker fills. No real-trading feature until the prospective edge criteria and safeguards are independently validated.

The existing bot keeps working even when `MINIAPP_URL` is absent, and the Mini App's independent API can be started or stopped without changing trading logic.

## Trade journal boundaries

- /api/diary: GET list and POST manual entry; /api/diary/{id}: PATCH with mandatory `revision` field; /api/diary/{id}/history: GET audit; /api/diary/sync: POST idempotent import of decisions marked «Взял» for the authenticated user.
- Imported ideas are **drafts** with entry_price=0, quantity=0; their suggested entry is stored separately as `plan_entry`. A user must explicitly confirm an execution to label an entry open or closed.
- Entries can be `paper` or `manual_real`; these modes are reported separately and never added to strategy /edge results. «Ручная реальная» means user-entered and unverified, not pulled from broker.
- Realised manual P&L uses signed price movement × quantity minus 0.04% estimated commission per side, or a full-round-trip fee override if supplied. It excludes slippage, exchange fees, taxes and borrowing costs.
- All mutating requests require verified Telegram initData; entries and edit histories are isolated by Telegram ID. SQLite audit trails record before/after, and revision mismatches return HTTP 409.
- There is **no broker token usage** in diary endpoints and no order placement API.

## Screener Market tab

The existing StockBot `Screener` is passed to the optional in-process aiohttp server; it is **not** instantiated twice and the API does not make T-Invest or MOEX requests. Authenticated `GET /api/market?window=1d` returns the full current liquidity-filtered universe, last-price timestamps and window-change values. Supported windows: `15m`, `30m`, `1h`, `4h`, `1d`. On startup, short-window price history can be insufficient; those changes are `null` and the UI explicitly says they're unavailable. In standalone Mini App process without a shared screener instance, endpoint responds `state=unavailable` (never silently returns five watchlist stocks).

The Overview tab retains five watchlist quotes. The Market tab is based on the screener's **liquidity-selected subset**, not the entire exchange listing; the number of instruments changes as market turnover changes. Market screen is private like the rest of the app and offers no trading or broker mutation.
