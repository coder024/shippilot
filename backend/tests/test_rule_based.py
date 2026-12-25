from app.agents.rule_based import build_playwright_spec, classify, first_error_lines, pick_root_cause


def test_classify():
    assert classify("ERROR: No matching distribution found for x==9") == "dependency"
    assert classify('psycopg.errors.UndefinedTable: relation "x" does not exist') == "database_migration"
    assert classify("src/a.py:3:1: F401 `os` imported but unused") == "lint_or_type_error"
    assert classify("web/a.tsx(1,2): error TS2345: nope") == "lint_or_type_error"
    assert classify("FAILED tests/test_a.py::t - AssertionError") == "test_failure"
    assert classify("The job has exceeded the maximum execution time of 30 minutes.") == "infra_flaky"


def test_first_error_lines_prefers_specific_lines():
    log = "starting\nerror: something\nE   AssertionError: in src/payments/x.py\ndone"
    assert first_error_lines(log)[0].startswith("E   AssertionError")


def test_root_cause_prefers_source_over_docs_and_tests():
    changed = [
        {"path": "README.md", "patch": "+x"},
        {"path": "src/payments/fraud.py", "patch": "+threshold"},
        {"path": "tests/test_fraud.py", "patch": "+y"},
    ]
    root, conf, _ = pick_root_cause("test_failure", "FAILED tests/test_fraud.py::t", changed, [])
    assert root == "src/payments/fraud.py" and 0 < conf <= 0.95


def test_infra_has_no_root_cause():
    assert pick_root_cause("infra_flaky", "", [{"path": "a.py"}], [])[0] is None


def test_playwright_spec_only_uses_existing_selectors():
    src = '<p data-testid="total">x</p><button onClick={pay}>Pay now</button><p role="status">Done</p>'
    code, used = build_playwright_spec("T", ["Total is visible", "Clicking pay shows success"], src)
    assert "getByTestId('total')" in code and "name: 'Pay now'" in code and "toHaveText('Done')" in code
    assert all("alert" not in u for u in used)
