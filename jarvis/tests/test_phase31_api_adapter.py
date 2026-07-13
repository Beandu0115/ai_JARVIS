"""
Phase 31 — FastAPI HUD adapter tests.

Mirrors the backend's own §0.7 "tests before the feature" discipline:
auth-rejection and route-parity tests for the new adapter.
"""
from __future__ import annotations

import pytest
from httpx import AsyncClient, ASGITransport

from jarvis.boot.app import JarvisApp
from jarvis.config.secrets import SecretsStore


def _isolated_secrets(tmp_path) -> SecretsStore:
    store = SecretsStore(secrets_file=tmp_path / "secrets.env")
    store._keyring = None  # type: ignore[attr-defined]
    store._backend = "file"  # type: ignore[attr-defined]
    return store


@pytest.mark.asyncio
async def test_healthz_returns_200(tmp_path):
    app = await JarvisApp.build(data_dir=tmp_path, secrets=_isolated_secrets(tmp_path))
    transport = ASGITransport(app=app.api_adapter_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/healthz")
        assert resp.status_code == 200


@pytest.mark.asyncio
async def test_metrics_returns_json(tmp_path):
    app = await JarvisApp.build(data_dir=tmp_path, secrets=_isolated_secrets(tmp_path))
    transport = ASGITransport(app=app.api_adapter_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/metrics")
        assert resp.status_code == 200
        data = resp.json()
        assert "counters" in data


@pytest.mark.asyncio
async def test_kill_switch_status_endpoint(tmp_path):
    app = await JarvisApp.build(data_dir=tmp_path, secrets=_isolated_secrets(tmp_path))
    transport = ASGITransport(app=app.api_adapter_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/kill-switch/status")
        assert resp.status_code == 200
        data = resp.json()
        assert "tripped" in data
        assert "history" in data


@pytest.mark.asyncio
async def test_confirmations_list_endpoint(tmp_path):
    app = await JarvisApp.build(data_dir=tmp_path, secrets=_isolated_secrets(tmp_path))
    transport = ASGITransport(app=app.api_adapter_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/confirmations")
        assert resp.status_code == 200
        data = resp.json()
        assert "pending" in data


@pytest.mark.asyncio
async def test_audit_log_endpoint(tmp_path):
    app = await JarvisApp.build(data_dir=tmp_path, secrets=_isolated_secrets(tmp_path))
    transport = ASGITransport(app=app.api_adapter_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/audit-log")
        assert resp.status_code == 200
        data = resp.json()
        assert "entries" in data


@pytest.mark.asyncio
async def test_models_list_endpoint(tmp_path):
    app = await JarvisApp.build(data_dir=tmp_path, secrets=_isolated_secrets(tmp_path))
    transport = ASGITransport(app=app.api_adapter_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/models")
        assert resp.status_code == 200
        data = resp.json()
        assert "models" in data


@pytest.mark.asyncio
async def test_memory_endpoint(tmp_path):
    app = await JarvisApp.build(data_dir=tmp_path, secrets=_isolated_secrets(tmp_path))
    transport = ASGITransport(app=app.api_adapter_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/memory")
        assert resp.status_code == 200
        data = resp.json()
        assert "facts" in data


@pytest.mark.asyncio
async def test_kill_switch_trip_requires_auth(tmp_path):
    secrets = _isolated_secrets(tmp_path)
    app = await JarvisApp.build(data_dir=tmp_path, secrets=secrets)
    token = app.auth_token
    transport = ASGITransport(app=app.api_adapter_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/api/kill-switch/trip", json={})
        assert resp.status_code == 401


@pytest.mark.asyncio
async def test_kill_switch_trip_succeeds_with_auth(tmp_path):
    secrets = _isolated_secrets(tmp_path)
    app = await JarvisApp.build(data_dir=tmp_path, secrets=secrets)
    token = app.auth_token
    transport = ASGITransport(app=app.api_adapter_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/kill-switch/trip",
            json={},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["tripped"] is True


@pytest.mark.asyncio
async def test_confirmations_approve_requires_auth(tmp_path):
    secrets = _isolated_secrets(tmp_path)
    app = await JarvisApp.build(data_dir=tmp_path, secrets=secrets)
    transport = ASGITransport(app=app.api_adapter_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/api/confirmations/fake-id/approve", json={})
        assert resp.status_code == 401
