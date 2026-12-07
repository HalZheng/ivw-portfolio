# Changelog

All notable changes to this project will be documented in this file.

The format follows Keep a Changelog, and the project uses Semantic Versioning.

## [Unreleased]

### Added

- Account-level `data_source` setting; CLI `--source` overrides it.
- `backtest.end: latest` resolves to the last session in the local snapshot.
- Warnings for missing or empty corporate-action seed files in doctor, sync, check and snapshot commands.
- `SYNTHETIC_DATA` warnings in plan, report and run-due outputs when using fixture data.
- Mock-based tests for Tencent/Eastmoney parsing, retry handling, dividend/split detection and database sync.
- Local data bootstrap flow documented: sync → check → snapshot → backtest.
- Latest-holdings snapshot commands: `ivw holdings show` and `ivw holdings set`.
- SHA-256 verification for frozen snapshots.
- Explicit missing-session policies for snapshots and database backtests.
- Shared execution module used by both backtest and live planning.
- Open-source documentation, MIT license, data notice and CI workflow.

### Changed

- Default plan/report/doctor/run-due data source is now the offline synthetic fixture.
- Real backtests and real plans read a locally generated snapshot under `data/`.
- Replaced the event-sourced accounting ledger with a latest-holdings snapshot.
- Backtest metrics are anchored to initial cash and include first-day P&L.
- Unsupported schedule options are rejected during configuration loading.
- `doctor` now validates the selected data source and holdings snapshot.
- Strict source-mismatch errors are no longer swallowed as a verification-unavailable warning.
- Corporate-action detection classifies clear splits and flags ambiguous jumps for review.

### Fixed

- An unavailable Eastmoney verification source now degrades to a warning instead of aborting `data sync`.
- Synthetic-data warnings are ASCII-only so Windows CI consoles can print them.

### Removed

- Bundled real market snapshot, `bars.csv`, and seed corporate actions; data is now fetched and generated locally.
- Strict event ledger, deposits, withdrawals, manual adjustments, fill recording and reconciliation commands.
- Outdated migration and reference specifications.

## [0.1.0] - Unreleased

Initial development version. No public release has been tagged yet.
