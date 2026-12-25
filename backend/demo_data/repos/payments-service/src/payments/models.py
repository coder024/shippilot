from __future__ import annotations

import enum
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal


class PaymentStatus(str, enum.Enum):
    PENDING = "pending"
    CAPTURED = "captured"
    REFUNDED = "refunded"
    PARTIALLY_REFUNDED = "partially_refunded"
    FAILED = "failed"


@dataclass
class Payment:
    id: str
    customer_id: str
    merchant_id: str
    amount: Decimal
    currency: str
    status: PaymentStatus = PaymentStatus.PENDING
    captured_at: datetime | None = None
    refunded_amount: Decimal = Decimal("0")
    metadata: dict = field(default_factory=dict)

    @property
    def refundable_amount(self) -> Decimal:
        return self.amount - self.refunded_amount


@dataclass
class Refund:
    id: str
    payment_id: str
    amount: Decimal
    reason: str
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
