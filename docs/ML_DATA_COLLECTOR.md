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
