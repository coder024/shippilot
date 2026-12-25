from __future__ import annotations

from decimal import Decimal

BLOCKED_COUNTRIES = {"XX", "ZZ"}
HIGH_RISK_THRESHOLD = 0.8


def is_blocked_country(country_code: str) -> bool:
    return country_code.upper() in BLOCKED_COUNTRIES


def risk_score(amount: Decimal, country_code: str, attempts_last_hour: int, new_card: bool) -> float:
    score = 0.0
    if amount > Decimal("1000"):
        score += 0.3
    if attempts_last_hour > 3:
        score += 0.4
    if new_card:
        score += 0.2
    if is_blocked_country(country_code):
        score = 1.0
    return min(score, 1.0)


def should_block(score: float) -> bool:
    return score >= HIGH_RISK_THRESHOLD
