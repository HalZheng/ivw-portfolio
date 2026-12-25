# Changelog

All notable changes to this project will be documented in this file.

The format follows Keep a Changelog, and the project uses Semantic Versioning.

## [Unreleased]

### Changed

- `ivw notify --dry-run` and `ivw morning --dry-run` now render their full safety-gated message/checklist even when `account.yaml` has no `notify` block (`status="would_send"`, `channel=null`, no network delivery or `notify.json` write), enabling keyless agent-hosted scheduling where the agent replies in chat. Non-dry-run behavior is unchanged (`unconfigured`); `notify --test --dry-run` without `notify` also stays `unconfigured`.
- `ivw ops` short-circuits on non-trading days (weekends and SSE holidays): returns `status: "not_session"` with exit code 0 and skips market sync, snapshot writes, `observe` and notifications; session runs include `status: "ok"`. `GO-LIVE-GUIDE.md` scheduling notes, `out/signals/` backup lists, and cross-machine bootstrap steps (`seed.csv` stays local/private per `DATA-NOTICE.md`) updated accordingly.
- Generated `plan.md` post-execution instructions recommend `ivw fill` (with `--if-hash` reminder) for exchange orders and `ivw holdings update` / `holdings confirm --date ...` for OTC guidance and confirmation, instead of full-overwrite `holdings set`.
- Optional `notify.failure_alert` sends one redacted operational alert to a backup channel when primary delivery fails, deduped by `FAILURE_ALERT:<event>:<date>:<error_code>:<channel>` and strictly non-recursive (an alert failure only records `recursion_guarded`; `--dry-run` never sends). `doctor` checks both primary and backup environment variable names without printing values.
- `ivw morning --account <id> --as-of <执行日>` pushes one idempotent execution-day checklist (account, date, `plan_hash`, per-order name(code)/direction/shares or amount/reference and limit price/fee, cash before/after, mixed-plan OTC guidance and warnings). Deduped under `MORNING_DUE:<执行日>:<plan_hash>` separately from signal-day `PLAN_DUE`, with the same synthetic/stale/missing-data safety gates and `--dry-run`.
- `ivw data actions dividends` fetches Eastmoney F10 distribution tables into a pending-review draft CSV (`data/actions/dividends_draft.csv`), converting "per 10 shares" amounts to `cash_per_share`, carrying `record_date`/`pay_date`, flagging non-CNY or undisclosed ratios as `review`, and reporting new/overlap/conflict/duplicate counts. Draft rows are blocked by `read_action_seed` (`ACTION_REVIEW_REQUIRED`) so seed, database and snapshots stay untouched until manual confirmation.
- `ivw doctor` now checks notify channel environment variables (process env or `.env.local`, variable names only, never values), dividend coverage for expected-distributing ETFs in the account universe (`WARN ACTIONS_DIVIDEND_MISSING`), and past-due unconfirmed plans (`WARN PLAN_UNCONFIRMED`, with optional `--as-of`). WARN never affects the exit code.

- Added `ivw fill`: record actual fills against the covering plan's exchange orders (`order_id`/sequence/symbol, optional shares and fill price) and update positions/products plus cash in one locked snapshot write, with accumulated partial fills, plan/date/hash guards, manual or account-fee-estimated commission, and `executed`/`partial` confirmation status. Mixed-plan OTC or amount guidance remains pending and is flagged; no separate `cashflow add --also-cash` is needed for trades.
- Live performance report now overlays a theoretical strategy unit-NAV curve: replays locally saved monthly `signal.json` weights for the account's strategy with next-open execution, whole-lot sizing, the account's cash floor and fees, benchmarks against the live TWRR NAV, and reports tracking difference/tracking error, theoretical fees and signal-close-to-next-open slippage cost. Curve is included in `performance --json`, `performance.html` and the text summary; missing/invalid signals render an explicit unavailable reason without breaking the report.
- CLI orchestration moved into `service.py`: `ops` sync→check→snapshot→observe→notify, batch notification, and `data sync`/`snapshot`/`check` share one market scope, held-symbol union and `sync_bars` argument builder; `signal` and `plan` stdout now serialize the full artifact payload (including `execution_hash`, `data_hash`, `config_hash`, `universe`, `outside`, `prices` and `min_cash_ratio`) instead of hand-picked fields.
- Unified live execution pipeline for `plan` and `gap`: asset gaps map to held products (including `preferences` with deterministic fallback/sell-priority rules), exchange legs become whole-lot orders, OTC/value/aggregate legs become amount guidance, and both share one cash budget with fees, minimum trade size, order caps and cash floor. Mixed accounts now use `mode=mixed` (exchange orders plus guidance) instead of returning no orders, pending assets stay frozen, and periodic dividends/other receivable stay outside spendable cash; pure on-exchange plans match `execution.build_orders` order-for-order.
- Default preset replaced: the explicit-exception clause is removed (`exceptions_allowed: false`) and the default is the floor `guard-4-515450` (`config/presets/guard-4-515450.yaml`, `config/backtest.yaml`, `accounts/*/account.yaml`, `docs/default-preset.json` schema 2.1, `docs/DEFAULT-PRESET.md`, README hero/preset sections). The floor is the `guard-4` rule plus the 515450 dividend leg, chosen by index construction rules (single GICS sector ≤30%, single stock ≤5%, banks ~29-31%) rather than by backtest score; the record states external checks do not cover 515450. `guard-4` stays as the 512890 baseline for external comparisons; `guard-cash-4` (cash-clearing switch, three external checks worse) stays recorded under `rejected_challengers` as a research candidate. A challenger needs all three external checks not worse than `guard-4`, 756 forward observations, 756 sessions of independent pre-window history, and neighbour-parameter sign stability.
- Forward observations now adjudicate implementation fidelity and the drawdown bound only (`forward_never_decides: return_significance`): a ~0.89pp/yr edge needs decades, not 756 sessions.
- `ivw ops --observe` adds every observation candidate's universe to the snapshot symbols so candidate observations are not blocked when no account holds that leg; `observe` tracks `guard-4-515450` among the 12 candidates.
- Tests: `tests/test_default_preset.py` rewritten for the no-exception floor rule (recomputed external deltas, documented-table evidence, reconciliation without the `prospective_observation_started` loophole).

### Added

- `ivw data actions seed --preset <名字>|--account <id> [--dry-run]` merges Eastmoney F10 `cash_dividend`/`split` rows idempotently into local `data/actions/seed.csv` (`source=manual`) so `seed.csv` can be bootstrapped or refreshed on a fresh machine without copying files or hand-editing CSV, while remaining git-ignored per `DATA-NOTICE.md`. Existing rows are never deleted or overwritten on value mismatch (`conflict_details` reported, existing value kept); `review` rows are excluded and listed in `review_skipped`; pre-existing unreviewed seeds fail with `ACTION_REVIEW_REQUIRED`; writes are validated with `read_action_seed` and written atomically only when content changes.
- Strict configuration validation: unknown keys in preset/system YAML and sections, non-integer floats, booleans-as-numbers and invalid `alerts.drift` now fail with `CONFIG_INVALID`/`NOT_IMPLEMENTED` instead of being silently ignored; malformed YAML and plan JSON return stable error codes (`CONFIG_INVALID`, `PLAN_INVALID`). `system.yaml` `strict_verify` now acts as the default for `data sync --strict`, and `primary`/`verify` reject unsupported providers instead of being dead fields.
- Signal cache integrity checks: cached signals are verified against `signal_hash`, strategy/data fingerprints, signal/effective dates and `STRATEGY_ALGORITHM_VERSION`; tampered, partial or mis-dated artifacts are rebuilt from inputs instead of being reused. `gap` now rebuilds stale-algorithm or invalid cached signals too.
- Atomic artifact writes (`fsutil.atomic_write_text`) for signal/plan/report/run-due state and snapshot files, plus a process lock around `run-due`/`notify` due checks; `SIGNAL_DUE` dedupe keys now include `signal_hash`.
- `doctor` now loads holdings and verifies fixture/snapshot sources instead of only checking file existence.
- No-trade plans can be confirmed `executed` without repeating cash/positions; `--sell-only` help text and docs state it only fills the target cash shortfall (living-expense/withdrawal use case).
- Tests for all above plus strict seed validation, seed-authoritative action replacement, db benchmark actions/fingerprint, permanent warmup shortage refusal, and `tail_guard` high `hot_cash_weight` edge case.
- `ivw observe --all-candidates` records/replays all 12 observation presets in one invocation.
- Second batch: quotes updates hold a per-account lock; notify source-mismatch errors name the plan's recorded `--source`; execution rejects residual orders below `min_trade` after budget/cap and allows a full exit to sell an odd-lot remainder; `max_order_pct >= min_trade` is validated at config load.
- Third batch: `docs/forward-manifest.json` is updated by `ivw observe` and committed so CI always checks prospective observation counts and record hashes; its summaries contain no market data. Forward archive inputs are stored in a content-addressed `out/forward/.objects/` store and hard-linked into each record's `inputs/` to avoid duplicating identical snapshots. `ivw ops --as-of <date>` runs sync → check → snapshot → optional observe → notify for all accounts with one shared symbol-union snapshot.

- External validation scripts and dependencies are now versioned under `research/validation/` with committed result logs and a machine-readable summary. CI runs an offline PBO smoke test; `pip install -e ".[research]"` adds scipy/scikit-learn for full reruns.
- Default preset admission rule and explicit exception record (`docs/DEFAULT-PRESET.md`, `docs/default-preset.json`) make the guard-cash-4 decision checkable instead of score-only.
- Bond-cap replay seeds (`cap_seed_date`, `cap_seed_value`, `cap_legacy_seed_date`) are configurable strategy fields; `signal.md` records the replay month-end and month count, and insufficient-history errors name the seed and date reached.
- Holdings and notify locks carry PID/creation time and recover stale locks; README preset numbers are cross-checked against `docs/preset-results.json` in CI.
- Off-market fee and volatility-risk research scripts referenced by `docs/OFFMARKET-FEES.md` and `docs/VOL-RISK-OFF.md` are versioned under `research/offmarket/` and `research/vol-risk-off/` (data caches remain local in `out/research/`).
- `tests/test_default_preset.py` now ties `default-preset.json` evidence scores to the tables in `docs/CANDIDATES.md` / `docs/ASSET-ALTERNATIVES.md` and `docs/preset-results.json`, recomputes `rank_first`, and checks `prospective_observations` against local `out/forward/<preset>/` records.

- Push notifications: `ivw notify --account <id> --as-of <date> [--dry-run|--test]` runs due checks and pushes the signal-day personal plan to a private Server酱 (Turbo / Server酱³ / Max) or Feishu bot. Feishu supports both custom-bot webhook mode and app mode (tenant_access_token + `im/v1/messages`), sends a JSON 2.0 interactive card template (header, colored buy/sell markdown, grey notation footer, chat-list summary), and falls back to text if the card is rejected. Account-level `notify` config stores only environment variable names; credentials are read from the environment and redacted from errors. Only `PLAN_DUE` plans with actual trade adjustments are sent; synthetic fixture data, stale/missing data, invalid or confirmed plans, and no-trade plans are blocked. Delivery receipts live in `accounts/<id>/state/notify.json` (separate from `run-due` dedupe), are recorded only after channel business success, and remain retryable after failures. Docs: `docs/NOTIFY.md`.
- Account-level `strategy.target_cash_weight` override: derives a distinct `StrategySpec`/`strategy_hash` and signal so on-exchange accounts can run 0% normal cash while off-market accounts keep the preset's 10%; `hot_cash_weight` defense is unchanged. Fusion presets no longer require `target_cash_weight=0.10` (with `hot_cash_weight >= target_cash_weight` for guarded types), and `ivw backtest --preset <id> --target-cash <ratio>` backtests a cash variant.
- Live instrument switching: holdings outside a newly bound preset's universe are valued and treated as zero-target exits in `plan`, `gap`, `report` and `run-due`; account-scoped `data sync`/`snapshot`/`check` include held symbols, and mapped products on old directions can be updated or removed.
- `research/comparisons/compare_alpha_beta.py` and its generated chart in `out/research/`: Jensen-alpha/beta quadrant chart over all 12 built-in presets, with switchable time windows (1 to 6.4 years), two A-share benchmarks and underlying-ETF reference points.
- `research/comparisons/compare_offmarket_fees.py` and `docs/OFFMARKET-FEES.md`: off-market ETF-feeder fee study (A vs C share) that FIFO-matches sells to buys, charges Class A subscription + hold-tier redemption and Class C daily service fee, then rescores all recommended strategies. Finds Class A cheaper at 1-discount channels, strategy ranking unchanged, and flags that 511270 has no feeder and QDII feeders are purchase-limited. Documents the off-market bond substitute (7-10y CGB/CDB index funds such as 003376/003377), the 511260 feeder's CNY 5m minimum, and that on-exchange Nasdaq ETFs are not purchase-limited but carry a premium.
- `docs/OFFMARKET-FEES.md` default-strategy section: maps `guard-cash-4 + 515450` to real Alipay funds (006961/006962 as the 7-10y CDB bond proxy, 008163/008164 dividend feeder, 000216/000217 gold feeder, 160213 Nasdaq QDII LOF), documents subscription/redemption/sales-service fees at the 1-discount channel and current QDII purchase limits, and reports fee-only overlay (v4 84.14 A / 83.78 C vs 84.41 venue) plus real-NAV replay (v4 81.24/80.71 with ETF public signals and v4 78.13/77.49 with pure OTC signals).
- `guard-soe-4` research preset: `multi_cap` with 561580 (central-SOE dividend ETF) in place of the dividend low-vol ETF; observation-only because its guard-4 backtest has 725 sessions and no 756-session score.
- `research/comparisons/compare_dividend.py` and the dividend-category review in `docs/ASSET-ALTERNATIVES.md`: 30-candidate ETF swap study plus dividend-sleeve blends, A/HK satellites and momentum/min-vol rotation. Finds 515450 (S&P A-share large-cap dividend low-vol 50) is the strongest full-history challenger to 512890 (higher CAGR/lower drawdown/stress/small-capital score, slightly lower v2 and slower recovery), while dividend quality, HK satellites and rotation fail to improve the score; default `guard-4` stays on 512890.
- `research/comparisons/compare_asset_swaps.py`, `research/comparisons/compare_combinations.py`, `docs/ASSET-ALTERNATIVES.md`: ETF-level dividend/fifth-asset swap study and the 21-combination strategy comparison that selected the new default universe.
- Parallel v3 and v2 scorecards in backtest JSON and Markdown, including tail returns, mean drawdown and execution sensitivity.
- Default `guard-4` for the demo and standard backtest. `classic-4` and `defensive-5` replace `c0-270` and `diversified-5` with legacy ID support; `adaptive-4` and `balanced-5` remain available as comparisons.
- `guard-4`, `shrink-4` and `tail-4` presets for signals, backtests and forward observations, plus `regime-4` for backtests using simulated account NAV.
- `guard-cash-4` research preset: the volatility-spike defense holds 55% cash and 45% bonds instead of keeping 45% in risk assets. `hot_cash_weight` (default 0.10) is a public strategy input and part of the strategy hash when set.
- `guard-nasdaq-4` research preset: boost the Nasdaq ETF's allocation score by `1 / 0.70` when its 60-session volatility is at or below the prior 250 observations' 75th percentile.
- `fusion-4` research preset for signals, backtests and forward observations: a blended bond target and 60-day relative reversal with inverse-volatility power 1.5 for non-bond assets.
- Strategy signal layer: `ivw signal` produces target weights, frozen signal-day prices and fingerprints without reading any holdings, written to `out/signals/<strategy key>/<date>/`.
- `StrategySpec` with `strategy_hash` (strategy, schedule, universe) and a separate `execution_hash` for personal execution settings.
- Plans now report `achieved_weights`, `residual_drift`, `max_abs_drift` and per-order `shortfalls` (`LOT_ROUNDING`, `MIN_TRADE`, `ORDER_CAP`, `CASH_FLOOR`).
- `run-due` emits strategy-level `SIGNAL_DUE` events (targets only) and account-level `PLAN_DUE` events; a missing holdings snapshot no longer blocks the signal.
- Strategy-level `data_source` in `config/presets/<id>.yaml`: it decides which market data the public signal is computed from.
- Account-level `data_source` setting for personal valuation; CLI `--source` overrides it.
- `backtest.end: latest` resolves to the last session in the local snapshot.
- Warnings for missing or empty corporate-action seed files in doctor, sync, check and snapshot commands.
- `SYNTHETIC_DATA` warnings in plan, report and run-due outputs when using fixture data.
- Mock-based tests for Tencent/Eastmoney parsing, retry handling, dividend/split detection and database sync.
- Local data bootstrap flow documented: sync → check → snapshot → backtest.
- README first-run walkthrough: virtualenv activation, `ivw doctor` as step 0, creating an account with `ivw init`, the `--as-of` signal-date rule, `ivw report`, corporate-action detect/import commands and the available backtest configs.
- Latest-holdings snapshot commands: `ivw holdings show` and `ivw holdings set`.
- Partial holdings updates, snapshot history and restore, and explicit confirmation of executed, partial or skipped plans.
- Mixed portfolio valuation with mapped exchange-traded and OTC products, estimated market values, in-flight subscriptions and redemptions, and local quotes managed by `ivw quotes`.
- `ivw gap` for RMB allocation guidance and mid-cycle deposit or withdrawal previews using the latest signal.
- SHA-256 verification for frozen snapshots.
- Explicit missing-session policies for snapshots and database backtests.
- Shared execution module used by both backtest and live planning.
- Open-source documentation, MIT license, data notice and CI workflow.

### Fixed

- Calendar: `calendar.py` supplements ``exchange-calendars`` with the official 2027 XSHG holiday table and falls back to Mon-Fri sessions afterwards, so the 2026-12-31 month-end signal no longer fails with `CALENDAR_OUT_OF_RANGE`; `doctor`/`ops` warn before official holiday coverage ends.
- Cash-flow correctness: `cashflow add --also-cash` rejects backdated flows that a snapshot already includes; entries record `cash_applied` and `cash_applied_amount` so `cashflow void` reverses snapshot cash in one atomic step.
- Dividend receivable now respects `pay_date` (not only `ex_date`), and `read_action_seed` keeps `record_date`/`pay_date` from the CSV.
- `account_gap` checks the cached signal's `data_hash` before reuse; read paths no longer create an empty `market.db`; seed refresh no longer wipes manually imported actions.
- Signals warn when a universe has no corporate actions; notify pushes a deduplicated alert for blocked reminders, loads `.env.local`, retries transient network errors, and uses the domestic buy-red/sell-green card colors.
- `observe` resumes on a fresh chain segment after a missed month-end instead of failing permanently, and keeps `docs/default-preset.json`'s observation count in sync with the manifest; `backtest` YAML accepts all implemented strategy types; `plan_for` is used consistently for confirmations and due checks; quotes writes refresh `performance.html` and overwrite stale quotes.
- Backtest `db` source now loads benchmark corporate actions and fingerprints the full close/open/actions history instead of only `close.tail(60)`; fixture fingerprint includes actions. Permanent warmup-history shortages now fail closed instead of producing an all-cash backtest.
- Existing `seed_actions` files are treated as the authoritative action list on sync/snapshot (deletions propagate); invalid action seed columns/values fail with `DATA_INVALID`; snapshot action files are rebuilt from the database instead of re-merging stale snapshot rows.
- `tail_guard` with `hot_cash_weight=0.55` no longer divides by zero in hot defense when risk budget is zero.
- Data snapshot default session window is raised to 500 for all bond strategies (`BOND_STRATEGIES`), not only fusion strategies.
- `--all` commands report `CONFIG_INVALID` when `accounts/` is missing instead of raising a raw filesystem error.

- Refreshing a snapshot no longer double-counts a corrected corporate action: the merge keeps one row per `(symbol, type, ex_date)` with the database row winning, instead of concatenating old and new values that `build_total_return` would then sum.
- `ivw data snapshot --rebuild` regenerates the snapshot from the database alone, so bars and actions deleted from the database finally propagate; deleting the snapshot directory is no longer the only way to reset a window.
- `tests/test_default_preset.py` no longer requires `prospective_observations` to be 0 in a fresh clone: the ledger reconciliation is skipped when the local ledger is absent, and a ledger-independent assertion enforces the 756-observation review trigger instead.
- An unavailable Eastmoney verification source now degrades to a warning instead of aborting `data sync`.
- Synthetic-data warnings are ASCII-only so Windows CI consoles can print them.
- `docs/default-preset.json` stress/small-account baseline values were the 2020-09 window's `guard-4` scores mixed into the 2021 window comparison; corrected to 79.45 / 79.03 from the same-window table.

### Changed

- README/docs clarify `guard-nasdaq-4`/`guard-soe-4` as observation-oriented suggestions (not hard-blocked), `--sell-only` semantics, seed action replacement, `strict_verify` behavior, and refreshed architecture/config notes.

- Rolling a snapshot forward is now append-only: refreshing an existing snapshot directory keeps its earliest rows, so a fixed `--sessions` refresh no longer changes `data_hash` for earlier signal dates or triggers a false `PLAN_STALE`. Delete the snapshot directory to reset the window.
- Signal payloads include `algorithm_version` (`STRATEGY_ALGORITHM_VERSION`) and reuse checks it, so strategy code changes can invalidate cached signals; `ivw plan --force` now also forces signal rebuilds, and `PLAN_STALE` messages name the exact `ivw plan --account <id> --as-of <date> --force` command (including execution-day `run-due` events).
- Backtest benchmark `return_basis` is `raw_close_price` when no benchmark corporate action applies in the window (matching the actual calculation) and `total_return` otherwise; reports and docs follow the declared basis. `NO_CORPORATE_ACTIONS` warnings are emitted per missing symbol as `NO_CORPORATE_ACTIONS[代码]`.
- `data sync` writes bars and seeded corporate actions in one transaction; missing assets.yaml entries now fail with `CONFIG_INVALID` instead of silently inferring the exchange; lock acquisition/release verify the lock payload/token before unlinking; snapshot `code_version` reads the package version.
- Signal `data_hash` now fingerprints only market rows and corporate actions consumed through the signal date; appending later closes or rolling a snapshot no longer changes `signal_hash`, `plan_hash` or triggers `PLAN_STALE`. Execution-day revalidation recomputes the fingerprint instead of pinning the stored one.
- `run-due` reuses matching signals/plans on signal days and reports `PLAN_STALE` instead of silently overwriting published plans; `--force` re-emits reminders only. `notify` selects the plan covering `--as-of` so retries of older dates do not pick up a newer plan.
- Backtest benchmarks use total-return prices (with a raw-price comparison), and empty corporate actions now emit `NO_CORPORATE_ACTIONS` in summary/report. Total-return rebuilding is vectorised and target calculations read only panels through the signal date.
- `assets.yaml` `exchange` is the single source of truth for fetch prefixes/secids; unknown asset fields are rejected. `data sync` writes all symbols in one transaction, and `run-due`/notify locks recover stale leases.

- Performance scoring is now v4, replacing v2 and v3: CAGR 40 points (linear 0-15%), Sharpe 15, max drawdown 15, ES1 5, worst rolling 1-year 5, worst rolling 3-year 5, longest underwater 5, and turnover/execution drag 10. This halves the rolling-window and recovery penalties, removes positive-year ratio, mean drawdown and ES5, and reports only `metrics.scorecard_v4` in `report.md` (legacy v1 stays in `metrics.scorecard` for historical reproduction; v2/v3 fields are removed).
- All built-in presets moved from 515100 to 512890 (dividend low-vol ETF); on 2026-12-21 the default `guard-cash-4` switched its dividend leg to 515450 (S&P A-share large-cap dividend low-vol 50) while the other presets keep 512890 as comparison. Recent-sample v2 improved for every preset (e.g. guard-4 81.79 -> 82.82); the 2015-2020 early proxy is no longer available for 512890, so preset comparison tables report the recent sample only.
- Default preset changed from `guard-4` to `guard-cash-4` with 515450 (`config/backtest.yaml`, `accounts/demo/account.yaml`, `config/presets/guard-cash-4.yaml`, `config/assets.yaml`): under v4 it ranks first in both 2021-01 and 2020-09 windows (84.41 / 79.82) and first in stress and CNY 50k small-capital scenarios. External checks still show `guard-cash-4` below `guard-4` under v4 (US TLT/IEF 41.52/41.18 vs 43.09/44.32; 2005-2014 proxy 42.82 vs 45.19; early CSCV PBO 0.557) and 515450 has only 2020-onward history; these are documented as risk flags rather than a veto. `guard-4` remains the 512890 no-timing baseline.
- Accounts may no longer override public strategy inputs (`universe`, `schedule`, `strategy.type/lookback/max_weight/cap_basis/target_cash_weight`); they are rejected at load time, so one preset always means one public signal. Accounts can override personal execution settings and define product buy/sell preferences.
- Account configs reject unknown keys and an `id` that differs from the account directory, instead of silently ignoring them.
- `plan` resolves its signal from the strategy config's data source; account market data is used for `gap`, `report`, drift alerts and ETF reference prices when recording estimated market values.
- The bundled `config/presets/c0-270.yaml` declares `data_source: snapshot`, so offline runs need an explicit `--source fixture`.
- `run-due` groups signals by strategy and strategy data source, reports the strategy and personal sources separately, and no longer needs the personal market data to emit `PLAN_DUE`.
- `doctor` checks the strategy and personal data sources separately.
- `universe` now lives in the strategy config (`config/presets/<id>.yaml`); accounts bind a strategy with `preset` and may no longer declare their own universe.
- `ivw signal` takes only `--preset`; the universe comes from the strategy config.
- `plan` consumes a signal artifact (reused when strategy and data fingerprints match, rebuilt otherwise) instead of recomputing targets per account.
- Plans include valuation and guidance. Mixed holdings, pending items or unconfirmed dividends produce amount guidance instead of lot orders. Plan reuse also checks the recomputed plan hash, so valuation changes and older plan formats can require regeneration.
- `run-due` revalidates holdings, execution settings, and signal-day data before issuing execution guidance, and defers the next matching personal plan until the outstanding one is confirmed or a complete snapshot is recorded.
- Personal plans and reminders stop on stale prices or NAVs using exchange-session age limits. Reports and previews can show the last known prices with warnings.
- Account configs default to local-only. Documented private backups and restoring accounts with the matching frozen market data.
- `run-due` output is split into `signals` and `accounts` sections with separate dedupe state.
- Default plan/report/doctor/run-due data source is now the offline synthetic fixture.
- Real backtests and real plans read a locally generated snapshot under `data/`.
- Replaced the event-sourced accounting ledger with a latest-holdings snapshot.
- Backtest metrics are anchored to initial cash and include first-day P&L.
- Unsupported schedule options are rejected during configuration loading.
- `doctor` now validates the selected data source and holdings snapshot.
- Strict source-mismatch errors are no longer swallowed as a verification-unavailable warning.
- Corporate-action detection classifies clear splits and flags ambiguous jumps for review.
- Error messages now name the next step: a missing snapshot points to `data sync`/`data snapshot` or `--source fixture`, a missing bar on the signal date reports the covered data range, a wrong `--as-of` reports the expected signal date, a holdings snapshot newer than the signal date explains how to fix it, an invalid account id states the allowed pattern, and a missing config file mentions `--root`.

### Removed

- Bundled real market snapshot, `bars.csv`, and seed corporate actions; data is now fetched and generated locally.
- Strict event ledger, deposits, withdrawals, manual adjustments, fill recording and reconciliation commands.
- Outdated migration and reference specifications.


## [0.1.0] - Unreleased

Initial development version. No public release has been tagged yet.
