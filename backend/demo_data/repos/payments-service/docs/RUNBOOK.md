# Runbook

## Refunds failing with "outside refund window"
Refunds are allowed for 30 days after capture. Check `REFUND_WINDOW_DAYS` in `refunds.py` and the
payment's `captured_at` timezone. All timestamps must be UTC.

## Ledger imbalance alert
Every payment posts two ledger entries (debit customer, credit merchant). If `balance_for_account`
drifts, look for a code path that posts only one side. `post_entry` must be called inside a transaction.

## Currency rounding errors
JPY and KRW have zero minor units; BHD has three. Never assume two decimals; use `minor_units()`.

## Database connection errors in CI
CI uses a Postgres service container. "connection refused" right after start is usually the container
not being ready yet; the `retry` helper in `db.py` handles this. Repeated failures mean a migration broke.
