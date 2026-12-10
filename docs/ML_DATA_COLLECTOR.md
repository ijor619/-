# StockBot ML Data Collector — v1

The collector is an **observational dataset recorder**, not a trained model,
not a new signal engine and not an order execution feature. All original
`IdeaEngine` checks, confidence thresholds, real-broker protections, and
existing notifications remain unchanged.

## Dataset

Storage: `ml_candidates.sqlite3`, alongside `ideas.json` in the same
persistent data directory as StockBot. Schema version 1. SQLite is separate
from the user diary and signal journal; no existing schema is migrated.

A row is created **when the detector generates a candidate**, including
candidates rejected by quality, geometry, cooldown and duplicate checks.
Following filters update only the `decision` and `final_confidence` columns:
`tradeability_rejected`, `active_conflict`, `no_recipients` or `queued`.

`features_json` is a frozen snapshot taken at generation time, **before**
the adaptive confidence correction and before publication. Includes prices and
market context available at generation time, relative strength, order-book and
volume indicators (null if unavailable), ticker/setup/direction, time in
Moscow, sector and nearest relevant level. Immutable `plan_json` has the
proposed entry, stop, targets and raw rationale.

After a *queued* virtual idea changes lifecycle state, outcome fields are
updated separately. Numeric `net_r`, `gross_r` and `commission_r` are written
only for a **triggered, completed virtual trade**. Untriggered expiries and
all rejected candidates receive SQL NULL (not zero, not a loss). The dataset
does **not** contain users' Telegram IDs, bot tokens, portfolio details or
broker account identifiers. Outcomes are virtual and omit actual slippage.

Important statistical limitation: only the ideas that the existing policy
queued and followed have reliable outcome labels. Rejected observations are
**unlabelled**; a later modeling phase must not classify them as losing trades.
Unlabelled data can be used to audit selection bias / covariate drift but not
as supervised P&L labels.

## Telegram

- `/mlstats`: count captured candidates, queued ideas, rejections and labelled
  triggered-and-closed virtual outcomes.
- `/mlexport`: sends most recent 10,000 rows as compressed JSON Lines
  (`stockbot_ml_candidates.jsonl.gz`). **Fail-closed owner-only**: requires
  `OWNER_ID` in Bothost and the calling Telegram user to match. No browser
  endpoint exposes the dataset.

The export includes SQL columns and `features_json` / `plan_json` strings.
To train later, parse JSON columns, filter `decision='queued'` and
`net_r IS NOT NULL`, and split train/validation strictly by `feature_ts`.
Do not use outcome fields or post-decision confidence in model features.

## Reliability

The dataset is written in one SQLite transaction per tick, with immutable
insertions keyed by `candidate_id`; results and decisions are updated
idempotently, separately. A database/storage error is logged and **must not
stop trading signals**. The collector does not make API requests. The
automatic 180-day retention policy of the *old* `ideas.json` does not apply
to the new ML database; optional maintenance removes only completed
samples older than 365 days if explicitly invoked.

Real ML model training is intentionally **not included** in v1. Before
any model can filter alerts, it needs chronological out-of-sample validation,
commission/slippage stress tests and monitoring for changes in market
conditions. No profitability is assumed.

## ML Laboratory v1 (shadow research, not production filtering)

After updating Bothost, run `/mllab` or open **Mini App → Аналитика → ML-лаборатория**.
Only the Telegram user explicitly listed in `OWNER_ID` can access the
aggregated lab results; in installations without OWNER_ID, the API fails
closed to avoid exposing global market research data.

Commands:
- `/mllab` or `/mllab all`: historical research over all queued, triggered,
  completed virtual ideas with v1 pre-decision feature snapshots.
- `/mllab market`: only the expanded liquid-market idea pilot.
- `/mllab watchlist`: only the user's original watchlist-sourced ideas.
- `python -m ml_lab --db data/ml_candidates.sqlite3 --scope all`: offline
  repeatable JSON report from exactly the same database.

**No fictitious model on sparse data.** The lab refuses to fit until it has at
least **100 labelled, triggered, closed paper ideas across at least 15 distinct
Moscow trading dates**, with usable train/validation/test partitions.

Model: tiny, deterministic, L2-regularized linear regression (ridge) in the
Python standard library. The target is net **R**, not a purported
"probability of profit." Historical data is split by Moscow calendar date
(earlier 60% of days train, next 20% validation, final 20% held out). A training
trade is excluded if its result became known after the first validation day
began. Numeric inputs are normalized using **train-only** statistics;
all post-trade columns, `final_confidence`, execution prices, gross/net R,
and outcome metadata are *not* passed to the predictor. The initial raw score
from immutable `plan_json` is allowed because it existed before the signal.

The sole paper shadow policy is pre-registered: **keep a trade if predicted
net R > 0**. Validation does not tune the threshold or refit the model.
The held-out comparison reports, **on the same virtual trades**, baseline
vs model-selected results: count, total R, average R, profit factor, virtual
drawdown and count of profitable opportunities the model skipped. Stress
scenarios subtract **another 0.02% or 0.05% per side in slippage**, over and
above commissions already included in net R. Nothing in this evaluation
represents actual fills or guarantees profit. Total R is a sum of
per-trade stop-risk multiples, not account cash P/L.

Critical limitations: rejected ideas, untriggered plans, and still-open trades
have **no outcome labels**, so this pilot estimates filtering power only on
already queued, completed trades (selection bias). Repeatedly reviewing and
adjusting a strategy against the same held-out segment risks overfitting. A
future valid deployment would require a separately locked, genuinely new
forward **shadow trial** before any live filtering is considered.

No CatBoost dependency is installed in production: ridge is the safe
dependency-free reference implementation. A more complex model can later be
compared offline under the same chronological protocol. Model is rebuilt
on request only in memory, never saved as an active predictor. **No order
placement, changes to Telegram signal filtering, or model auto-deployment.**
