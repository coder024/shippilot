from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Decimal

SUPPORTED_CURRENCIES = {"USD", "EUR", "GBP", "INR", "JPY", "KRW", "BHD"}
_MINOR_UNITS = {"JPY": 0, "KRW": 0, "BHD": 3}
_RATES_TO_USD = {"USD": Decimal("1"), "EUR": Decimal("1.08"), "GBP": Decimal("1.27"),
                 "INR": Decimal("0.012"), "JPY": Decimal("0.0067"), "KRW": Decimal("0.00073"),
                 "BHD": Decimal("2.65")}


class UnsupportedCurrencyError(ValueError):
    pass


def minor_units(currency: str) -> int:
    """Number of decimal places used by the currency (USD 2, JPY 0, BHD 3)."""
    return _MINOR_UNITS.get(currency, 2)


def round_minor_units(amount: Decimal, currency: str) -> Decimal:
    quantum = Decimal(1).scaleb(-minor_units(currency))
    return amount.quantize(quantum, rounding=ROUND_HALF_EVEN)


def convert_amount(amount: Decimal, from_currency: str, to_currency: str) -> Decimal:
    for c in (from_currency, to_currency):
        if c not in SUPPORTED_CURRENCIES:
            raise UnsupportedCurrencyError(c)
    usd = amount * _RATES_TO_USD[from_currency]
    return round_minor_units(usd / _RATES_TO_USD[to_currency], to_currency)
