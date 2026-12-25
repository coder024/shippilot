from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from payments.currency import round_minor_units
from payments.ledger import post_entry
from payments.models import Payment, PaymentStatus, Refund

REFUND_WINDOW_DAYS = 30


class RefundError(Exception):
    pass


def validate_refund_window(payment: Payment, now: datetime | None = None) -> None:
    now = now or datetime.now(timezone.utc)
    if payment.captured_at is None:
        raise RefundError("payment was never captured")
    if now - payment.captured_at > timedelta(days=REFUND_WINDOW_DAYS):
        raise RefundError("outside refund window")


def calculate_refund_amount(payment: Payment, requested: Decimal | None) -> Decimal:
    """Full refund when `requested` is None, otherwise a partial refund capped at what is refundable."""
    amount = payment.refundable_amount if requested is None else requested
    if amount <= 0:
        raise RefundError("refund amount must be positive")
    if amount > payment.refundable_amount:
        raise RefundError("refund exceeds refundable amount")
    return round_minor_units(amount, payment.currency)


def process_refund(payment: Payment, requested: Decimal | None, reason: str, refund_id: str) -> Refund:
    validate_refund_window(payment)
    amount = calculate_refund_amount(payment, requested)
    post_entry(payment.merchant_id, -amount, payment.currency, f"refund:{refund_id}")
    post_entry(payment.customer_id, amount, payment.currency, f"refund:{refund_id}")
    payment.refunded_amount += amount
    payment.status = (PaymentStatus.REFUNDED if payment.refundable_amount == 0
                      else PaymentStatus.PARTIALLY_REFUNDED)
    return Refund(refund_id, payment.id, amount, reason)
