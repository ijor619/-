# StockBot Terminal — Telegram Mini App MVP

A mobile, **read-only** interface for an existing StockBot bot. This folder has a lightweight frontend (HTML/CSS/JavaScript, no build step) and a separate aiohttp API.

## Scope of this first iteration

- Overview: historical net R, average results, PF and executed-idea count.
- Market: MOEX prices for PLZL/RUAL/YDEX/OZON/LKOH with individual quote timestamps, staleness notices and source.
- Ideas: the most recent 30 **delivered to the authenticated user**, no details about other users.
- Research: historical results and the independent post-`/edge 180` observation period.
- **No broker order, account-management or trade-execution endpoints. No simulated portfolio claiming real profitability.**

## Run behind HTTPS (separate service)

Run the Mini App API from the repository root, using the same read-only/persisted `data` directory as the bot:

```bash
export WEBAPP_BOT_TOKEN='<the Telegram token of the EXISTING StockBot>'
export DATA_FILE='/app/data/users.json'
export MOEX_CA_BUNDLE='/app/certs/russian_trusted_root_ca.pem'
export MINIAPP_HOST='127.0.0.1'
export MINIAPP_PORT='8088'
python -m miniapp.server
```

The `DATA_FILE` directory is used to locate `ideas.json` and `edge_forward_start.json`. The Mini App backend must be able to read those files from the same **persistent shared storage** as the bot. If deployed separately, mount a read-only copy or shared volume; **the current Bothost runtime may not expose volumes or allow an additional process**. Do not assume it works until verified with the hosting provider.

Publish the service behind a valid HTTPS reverse proxy (e.g. `https://terminal.example.com/`). Ensure the proxy does not cache private API responses. The service defaults to listening on loopback; configure `MINIAPP_HOST` only if a trusted reverse proxy or container network requires it.

Then on the **existing bot's** deployment, configure:

```bash
MINIAPP_URL=https://terminal.example.com/
```

Restart/redeploy the bot and send `/terminal` in your private chat with it. Telegram displays a Web App button. The browser sends `Telegram.WebApp.initData` to the backend; **the backend verifies its HMAC using the existing bot token** and rejects stale or tampered tokens.

**Do not place BOT_TOKEN, T-Invest secrets, OWNER_ID or any API keys in the frontend or URL.** `WEBAPP_BOT_TOKEN` must only be set on the API server. Never ask users to paste this secret into a browser.

## Local verification

```bash
python -m unittest tests.test_miniapp -v
python -m unittest discover -s tests -p 'test_*.py' -v
```

Opening the frontend outside Telegram deliberately does not reveal personal account/idea data; no demo login bypass is built into production.

## Deployment and next increments

1. Confirm a persistent shared `data` directory and HTTPS hosting for the independent API.
2. Run the server using the same bot token and test `/terminal` in the existing bot.
3. In a separate PR, expand the screener to 73+ instruments with filtering/pagination; this MVP intentionally shows only the existing five watchlist stocks.
4. Later add candlesticks, a separate virtual-portfolio journal, actual broker execution validation, richer `/edge` analytics and optional push refresh. No real-trading feature until the prospective edge criteria and safeguards are independently validated.

The existing bot keeps working even when `MINIAPP_URL` is absent, and the Mini App's independent API can be started or stopped without changing trading logic.
