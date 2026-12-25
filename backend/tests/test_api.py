from tests.conftest import sign


def test_login_and_me(client, dev):
    r = client.get("/api/me", headers=dev)
    assert r.status_code == 200 and r.json()["team_name"] == "Payments"
    assert client.post("/api/auth/login", json={"email": "dev@payments.example", "password": "nope"}).status_code == 401
    assert client.get("/api/me").status_code == 401
    assert client.get("/api/me", headers={"Authorization": "Bearer junk"}).status_code == 401


def test_health(client):
    assert client.get("/healthz").json() == {"ok": True}
    assert client.get("/readyz").json()["chunks_indexed"] > 0


def test_rbac(client, viewer, dev):
    r = client.post("/api/runs", json={"agent": "release_readiness", "input": {}}, headers=viewer)
    assert r.status_code == 403
    r = client.post("/api/repos", json={"name": "x", "source": "y"}, headers=dev)
    assert r.status_code == 403


def test_search_endpoint(client, dev):
    r = client.get("/api/search", params={"q": "double entry ledger"}, headers=dev)
    assert r.status_code == 200 and "src/payments/ledger.py" in [h["path"] for h in r.json()[:3]]


def test_full_run_with_approval_over_http(client, dev, admin):
    r = client.post("/api/runs", json={"agent": "ci_investigator", "input": {"run_id": "9000"}}, headers=dev)
    assert r.status_code == 202
    run_id = r.json()["id"]
    run = client.get(f"/api/runs/{run_id}", headers=dev).json()
    assert run["status"] == "awaiting_approval"

    pending = [a for a in client.get("/api/approvals", headers=dev).json() if a["run_id"] == run_id]
    assert len(pending) == 1 and pending[0]["tool"] == "tickets__create_issue"
    r = client.post(f"/api/approvals/{pending[0]['id']}/approve", json={}, headers=admin)
    assert r.status_code == 200 and r.json()["decided_by"] == "admin@payments.example"
    assert client.post(f"/api/approvals/{pending[0]['id']}/approve", json={}, headers=admin).status_code == 409

    run = client.get(f"/api/runs/{run_id}", headers=dev).json()
    assert run["status"] == "succeeded"
    assert run["output"]["root_cause_file"] == "src/payments/refunds.py"
    assert [s["kind"] for s in run["steps"]][-1] == "final"


def test_team_isolation(client, dev, outsider):
    run_id = client.post(
        "/api/runs", json={"agent": "release_readiness", "input": {"branch": "main"}}, headers=dev
    ).json()["id"]
    assert client.get(f"/api/runs/{run_id}", headers=outsider).status_code == 404
    assert all(r["id"] != run_id for r in client.get("/api/runs", headers=outsider).json())
    assert client.get("/api/search", params={"q": "refund window"}, headers=outsider).json() == []


def test_unknown_agent(client, dev):
    assert client.post("/api/runs", json={"agent": "nope"}, headers=dev).status_code == 422


def test_webhook_requires_valid_signature(client):
    raw, _ = sign({"x": 1})
    r = client.post(
        "/api/webhooks/github", content=raw, headers={"X-GitHub-Event": "push", "X-Hub-Signature-256": "sha256=bad"}
    )
    assert r.status_code == 401


def test_failed_workflow_webhook_starts_investigation(client, dev):
    body = {
        "action": "completed",
        "repository": {"full_name": "acme/payments-service"},
        "workflow_run": {"id": 9005, "conclusion": "failure"},
    }
    raw, sig = sign(body)
    r = client.post(
        "/api/webhooks/github", content=raw, headers={"X-GitHub-Event": "workflow_run", "X-Hub-Signature-256": sig}
    )
    assert r.status_code == 202
    run_id = r.json()["actions"][0].split(":")[1]
    run = client.get(f"/api/runs/{run_id}", headers=dev).json()
    assert run["trigger"] == "webhook" and run["status"] == "awaiting_approval"


def test_push_webhook_reindexes(client):
    body = {
        "repository": {"full_name": "acme/payments-service"},
        "after": "abc123",
        "commits": [{"added": [], "modified": ["src/payments/fraud.py"]}],
    }
    raw, sig = sign(body)
    r = client.post("/api/webhooks/github", content=raw, headers={"X-GitHub-Event": "push", "X-Hub-Signature-256": sig})
    assert r.json()["actions"] == ["reindex:payments-service"]


def test_metrics_summary(client, dev):
    m = client.get("/api/metrics/summary", headers=dev).json()
    assert m["total_runs"] >= 1 and "ci_investigator" in m["agents"]


def test_eval_upload_is_admin_only(client, dev, admin):
    report = {"suite": "ci_investigator", "llm": "rule_based", "metrics": {"root_cause_accuracy": 0.9}}
    assert client.post("/api/evals", json=report, headers=dev).status_code == 403
    assert client.post("/api/evals", json=report, headers=admin).status_code == 201
    assert client.get("/api/evals", headers=dev).json()[0]["suite"] == "ci_investigator"
