from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from payments.models import Payment, PaymentStatus
from payments.refunds import RefundError, calculate_refund_amount, process_refund, validate_refund_window


def _payment(**kw):
    base = dict(id="p1", customer_id="c1", merchant_id="m1", amount=Decimal("100.00"), currency="USD",
                status=PaymentStatus.CAPTURED, captured_at=datetime.now(timezone.utc))
    base.update(kw)
    return Payment(**base)


def test_full_refund_amount():
    assert calculate_refund_amount(_payment(), None) == Decimal("100.00")


def test_partial_refund_capped():
    with pytest.raises(RefundError):
        calculate_refund_amount(_payment(), Decimal("150"))


def test_refund_window_expired():
    old = _payment(captured_at=datetime.now(timezone.utc) - timedelta(days=31))
    with pytest.raises(RefundError, match="outside refund window"):
        validate_refund_window(old)


def test_process_refund_sets_status():
    p = _payment()
    process_refund(p, Decimal("40"), "damaged", "r1")
    assert p.status == PaymentStatus.PARTIALLY_REFUNDED
