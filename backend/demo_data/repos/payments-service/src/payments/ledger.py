from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

_ENTRIES: list["LedgerEntry"] = []


@dataclass(frozen=True)
class LedgerEntry:
    account_id: str
    amount: Decimal
    currency: str
    reference: str


def post_entry(account_id: str, amount: Decimal, currency: str, reference: str) -> LedgerEntry:
    entry = LedgerEntry(account_id, amount, currency, reference)
    _ENTRIES.append(entry)
    return entry


def balance_for_account(account_id: str) -> dict[str, Decimal]:
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for e in _ENTRIES:
        if e.account_id == account_id:
            totals[e.currency] += e.amount
    return dict(totals)


def is_balanced(reference_prefix: str) -> bool:
    """Double-entry check: entries sharing a reference must sum to zero per currency."""
    sums: dict[str, Decimal] = defaultdict(Decimal)
    for e in _ENTRIES:
        if e.reference.startswith(reference_prefix):
            sums[e.currency] += e.amount
    return all(v == 0 for v in sums.values())
