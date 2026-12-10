# StockBot: opt-in market-wide paper idea pilot

The existing StockBot watchlist, hourly digests, raw tape alerts, bounce strategy and broker read-only safeguards remain unchanged. Global *trading ideas* are a separate optional mode, initially **off for every user** (including existing profiles).

## Telegram commands

- `/marketideas`: show current user mode and runtime scan progress.
- `/marketideas on`: start a new prospective, opt-in market-wide idea pilot. Starts an independent pilot timestamp on transition from OFF to ON.
- `/marketideas off`: stop global discovery and notifications; watchlist remains untouched. Already-open paper ideas continue lifecycle processing.
- `/marketstats`: report market-scanned ideas delivered in the current prospective pilot, including R and PF. Old watchlist ideas are excluded; switching back on starts a new prospective pilot.
- `/diag`: reports overall scan count and most recent batch.

## Design and safety constraints

- Source universe: the **existing live StockBot Screener** TQBR liquidity universe, not the entire MOEX instrument catalogue. An additional minimum observed turnover of 100 million RUB and valid price within the last 180 seconds are required. Maximum 120 eligible candidates.
- Persistent, low-cost market context is reused from `screener.secs`; **no second screener** is instantiated.
- Discovery: at most 2 rotating tickers every 90 seconds; continuous attention to at most 3 liquid 15-minute movers to accumulate history for confirmations. The rotation gradually covers eligible instruments, not every instrument in every second.
- Global symbols use conservative REST sampling rather than subscribing 70+ separate gRPC streams. At most three concurrent per-symbol analyzers. Existing watchlist subscriptions continue.
- All existing `IdeaEngine`, `is_tradeable`, lifecycle, event/news and risk filters still apply. Global recipients need confidence >=75 and at most 6 *additional* market alerts per Moscow calendar day, alongside personal min-confidence and quiet hours.
- Market ideas are tagged with `scan_source=market` and per-user `Delivery.market=true` when delivered outside watchlist; old journal records default to watchlist without destructive migration.
- No real broker orders, strategy tuning on the fly, or automatic conversion to real trading. `/marketstats` is research only; estimated commissions are included by the pre-existing idea journal but real slippage isn't.
- Database `users.json` gains `idea_market_alerts` (defaults false) and `idea_market_started_ts`. Stored in the already-persistent Bothost data directory.

The screener warms up after bot restart and does not provide fresh prices when MOEX is closed. Market-wide discovery correctly pauses when no fresh prices are available. The scanning policy is intentionally conservative to protect broker API quotas. It does **not** guarantee that every listed equity is actively monitored at all times.

Optional deployment overrides: `IDEA_MARKET_BATCH_SIZE` (1..3, default 2), `IDEA_MARKET_SCAN_INTERVAL` (minimum 60 sec, default 90), `IDEA_MARKET_FOCUS_COUNT` (1..4, default 3), `IDEA_MARKET_MIN_TURNOVER_RUB` (minimum 50,000,000; default 100,000,000), `IDEA_MARKET_MIN_CONFIDENCE` (65..95; default 75) and `IDEA_MARKET_MAX_DAILY_ALERTS` (1..10; default 6). No extra variables are needed for initial deployment.
