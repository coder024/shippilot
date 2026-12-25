from decimal import Decimal

from payments.fraud import risk_score, should_block


def test_blocked_country_scores_max():
    assert risk_score(Decimal("5"), "XX", 0, False) == 1.0


def test_normal_payment_not_blocked():
    assert not should_block(risk_score(Decimal("50"), "US", 1, False))
