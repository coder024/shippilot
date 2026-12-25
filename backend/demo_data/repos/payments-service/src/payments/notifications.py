from __future__ import annotations

from payments.currency import round_minor_units
from payments.models import Payment


def render_receipt(payment: Payment) -> str:
    amount = round_minor_units(payment.amount, payment.currency)
    return f"Receipt {payment.id}: {amount} {payment.currency} ({payment.status.value})"


def send_receipt_email(payment: Payment, email: str, smtp_client) -> bool:
    body = render_receipt(payment)
    return smtp_client.send(to=email, subject="Your receipt", body=body)
