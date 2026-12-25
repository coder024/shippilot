from decimal import Decimal

from payments.currency import convert_amount, minor_units, round_minor_units


def test_jpy_has_no_minor_units():
    assert minor_units("JPY") == 0
    assert round_minor_units(Decimal("199.5"), "JPY") == Decimal("200")


def test_bhd_three_decimals():
    assert round_minor_units(Decimal("1.23456"), "BHD") == Decimal("1.235")


def test_convert_usd_to_eur():
    assert convert_amount(Decimal("108"), "USD", "EUR") == Decimal("100.00")
