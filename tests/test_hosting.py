"""Hosted mode (Render): a password in front of everything; form filling only locally."""
from fastapi.testclient import TestClient

import app.server as srv


def test_local_mode_needs_no_password(monkeypatch):
    monkeypatch.setattr(srv, "HOSTED", False)
    monkeypatch.setattr(srv, "APP_PASSWORD", "")
    assert TestClient(srv.app).get("/api/config").status_code == 200


def test_hosted_mode_asks_for_the_password(monkeypatch):
    monkeypatch.setattr(srv, "HOSTED", True)
    monkeypatch.setattr(srv, "APP_PASSWORD", "s3cret")
    c = TestClient(srv.app)
    assert c.get("/healthz").status_code == 200                      # Render's health check needs no password
    r = c.get("/api/profiles")
    assert r.status_code == 401 and r.headers["www-authenticate"].startswith("Basic")
    assert c.get("/api/profiles", auth=("me", "wrong")).status_code == 401
    assert c.get("/api/profiles", auth=("me", "s3cret")).status_code == 200
    assert c.get("/api/config", auth=("me", "s3cret")).json()["hosted"] is True


def test_hosted_without_a_password_refuses_everything(monkeypatch):
    monkeypatch.setattr(srv, "HOSTED", True)
    monkeypatch.setattr(srv, "APP_PASSWORD", "")
    r = TestClient(srv.app).get("/api/profiles")
    assert r.status_code == 503 and "APP_PASSWORD" in r.text


def test_form_filling_is_local_only(monkeypatch):
    monkeypatch.setattr(srv, "HOSTED", True)
    monkeypatch.setattr(srv, "APP_PASSWORD", "s3cret")
    r = TestClient(srv.app).post("/api/runs/x/fill", json={"job_id": "URL-1", "form_url": "https://x.example"}, auth=("me", "s3cret"))
    assert r.status_code == 400 and "own computer" in r.json()["detail"]
