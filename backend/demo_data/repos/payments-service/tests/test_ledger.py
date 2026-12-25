from decimal import Decimal

from payments.ledger import balance_for_account, is_balanced, post_entry


def test_double_entry_balances():
    post_entry("m1", Decimal("-10"), "USD", "refund:t1")
    post_entry("c1", Decimal("10"), "USD", "refund:t1")
    assert is_balanced("refund:t1")
    assert balance_for_account("c1")["USD"] >= Decimal("10")
