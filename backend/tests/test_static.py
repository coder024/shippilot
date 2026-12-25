from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.main import mount_frontend


def test_frontend_is_served_without_hiding_api_errors(tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<title>ShipPilot</title>")
    (tmp_path / "assets" / "app.js").write_text("ok")
    app = FastAPI()
    mount_frontend(app, tmp_path)
    client = TestClient(app)
    assert "ShipPilot" in client.get("/").text
    assert "ShipPilot" in client.get("/runs/123").text  # a refresh on a client-side route
    assert client.get("/assets/app.js").text == "ok"
    assert client.get("/api/nope").status_code == 404
