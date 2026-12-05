# V0.7 P0-A: research memory and safe local task replay

Base: codex-dev d2a8c255e4e33bcd9ee8c30b5047be3249718544. This is an incremental development branch, not a production release.

## Implemented in this slice

- Source-backed compact SQLite/FTS5 index of historical experiments, issued predictions and verified outcomes. Research Agent no longer hard-limits itself to the newest four runs; each call selects recent and older records per kind with a 7,000-byte memory budget and records referenced IDs and context digest. No user preferences or arbitrary historical prose are automatically sent upstream.
- Read-only research memory endpoints under /api/v1/memory and /api/v1/memory/references. Unknown causes remain undetermined. Explicit available-at cutoff and symbol filtering.
- Local sync, peer sync and backtest jobs keep original IDs, attempts, event log and reproducible research feature matrix / immutable dataset references. A single backend service can replay a safely interrupted job up to three attempts; paid calls, unknown legacy replay inputs and changed versions are not retried. Completed/paused jobs are not awakened. This is full-step replay, not arbitrary Python checkpointing. No paid calls added.
- Database additions only; do not run multiple backend services against one database. Before launching this branch, stop the existing service and run `python scripts/backup_v07.py data/fip.sqlite3 data/fip-before-v07.sqlite3`. Keep the original backup. To roll back code, stop the service and switch to previous code; the old code ignores new tables. Restore the backup only if necessary after preserving newly created records separately. Never overwrite your live database while it is running.
- Model VERSION, candidate qualification, active cohorts and existing predictions remain untouched in this commit.

## Validation

Four targeted tests of the two new isolated modules executed in Linux Python/SQLite with synthetic fixtures: 4/4 PASS. Blob fingerprints matched those tested locally. See docs/qa-v07/targeted-tests.log. The integrated app, Windows, actual user database migration, full test suite and real providers have NOT been tested in this environment. Run the full suite and controlled restart integration tests before deployment.

## Not yet implemented

independent approved fact/hypothesis and user preference memory; three-agent memory policy/consent; full event inbox, persistent scheduling, pause/resume UI, transactional budget handling for new AI tasks, automatic post-close research loop, global budget, Windows background launcher, frontend memory and research pages. No real long-term performance improvement claimed. Do not merge yet.

## P0-B calendar enrollment correction

Cohorts can now register on a confirmed session without 39 confirmed future dates. A pending end uses an empty legacy DB field and null API value, resolved once into an append-only bounds table when the calendar supports the full period. The original cohort ID, first session, model version, training cutoff and recipe remain intact. Report elapsed exchange sessions, matured target sessions and unpaired matured sessions separately. No forecast is manufactured; no release before the calendar confirms the end and the target matures. Unknown current exchange dates cannot initiate forecasts. Existing cohorts are preserved.

Controlled-calendar regression: 1/1 pass in Linux against the new forward_eval module, using dependency stubs and a synthetic limited/extended calendar. This is NOT a verified 2027 exchange schedule. Full integration, calendar-library regression, UI display, Windows and real cohort enrollment remain unverified. Previous prediction records without a cohort must not be backfilled.

## Additional local smoke evidence

Verified the backup script against a temporary SQLite fixture, including Chinese file names, unchanged original archive, integrity check and refusal to overwrite an existing backup. Real installed exchange_calendars 4.13.1 with a controlled 2026-12-07 registration: XSHG last_session 2026-12-31, cohort created with unknown end; NASDAQ last_session 2027-12-03, cohort created with known end. No real forecast generated. See docs/qa-v07/smoke.log. Local source/test blob fingerprints verified against the branch. Full repo clone unavailable (DNS). Do not describe these targeted checks as a full integrated acceptance.
