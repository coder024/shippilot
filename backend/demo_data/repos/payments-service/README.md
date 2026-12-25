# payments-service

Handles card payments, refunds, currency conversion and the double-entry ledger for the online store.

## Layout
- `src/payments/api.py` HTTP handlers
- `src/payments/refunds.py` refund rules (30-day window, partial refunds)
- `src/payments/currency.py` currency conversion and minor-unit rounding
- `src/payments/ledger.py` double-entry ledger
- `src/payments/fraud.py` risk scoring
- `web/src/Checkout.tsx` checkout page

## Running tests
`pytest -q` for the service, `npm test` in `web/`.
