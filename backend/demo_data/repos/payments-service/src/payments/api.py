from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, HTTPException

from payments.fraud import risk_score, should_block
from payments.models import Payment, PaymentStatus
from payments.refunds import RefundError, process_refund

router = APIRouter()
_PAYMENTS: dict[str, Payment] = {}


@router.post("/payments")
def create_payment(body: dict) -> dict:
    score = risk_score(Decimal(body["amount"]), body.get("country", "US"), body.get("attempts", 0),
                       body.get("new_card", False))
    if should_block(score):
        raise HTTPException(status_code=402, detail="payment blocked by risk checks")
    p = Payment(body["id"], body["customer_id"], body["merchant_id"], Decimal(body["amount"]),
                body["currency"], PaymentStatus.CAPTURED)
    _PAYMENTS[p.id] = p
    return {"id": p.id, "status": p.status.value}


@router.post("/payments/{payment_id}/refunds")
def refund_payment(payment_id: str, body: dict) -> dict:
    payment = _PAYMENTS.get(payment_id)
    if payment is None:
        raise HTTPException(status_code=404, detail="payment not found")
    try:
        refund = process_refund(payment, Decimal(body["amount"]) if body.get("amount") else None,
                                body.get("reason", ""), body["refund_id"])
    except RefundError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"refund_id": refund.id, "amount": str(refund.amount), "status": payment.status.value}


@router.get("/payments/{payment_id}")
def get_payment(payment_id: str) -> dict:
    payment = _PAYMENTS.get(payment_id)
    if payment is None:
        raise HTTPException(status_code=404, detail="payment not found")
    return {"id": payment.id, "amount": str(payment.amount), "status": payment.status.value}
