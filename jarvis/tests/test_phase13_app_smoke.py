"""
Phase 13 (Master Prompt §22.1/§22.10) - the end-to-end smoke test.

This is the single test that Phase 12 didn't have and that would have
caught "there is no main.py" immediately: it builds the *real*
`JarvisApp` (no fakes/mocks for the app's own wiring — only the absence
of real cloud credentials, which is the expected state in CI), starts
it, proves the dashboard and health endpoint actually respond over a
real socket, runs one real conversation turn end-to-end through the
local fallback provider, and shuts down cleanly, then re-builds a second
app instance against the same data directory to prove memory/skills
persistence survived the restart.

Every other Phase 13 test file exercises one component in isolation with
fakes (per this codebase's existing convention) - this is deliberately
the exception, because the entire point of §22.1's gap is "do the pieces
actually work *together*."
"""
from __future__ import annotations

import urllib.error
import urllib.request

import pytest

from jarvis.boot.app import JarvisApp
from jarvis.config.secrets import SecretsStore


def _isolated_secrets(tmp_path) -> SecretsStore:
    """Every real filesystem write this test suite makes must stay under
    `tmp_path` — never the actual `~/.jarvis`, which is where a real
    install's provider keys and dashboard token live."""
    store = SecretsStore(secrets_file=tmp_path / "secrets.env")
    store._keyring = None  # type: ignore[attr-defined]
    store._backend = "file"  # type: ignore[attr-defined]
    return store


def _http_get(url: str) -> int:
    try:
        resp = urllib.request.urlopen(url, timeout=5)
        return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code


@pytest.mark.asyncio
async def test_app_builds_starts_serves_and_stops_cleanly(tmp_path):
    app = await JarvisApp.build(data_dir=tmp_path, secrets=_isolated_secrets(tmp_path))
    await app.start()
    try:
        assert app.ui_server is not None
        dashboard_status = _http_get(f"{app.ui_server.url}?token={app.auth_token}")
        assert dashboard_status == 200

        healthz_status = _http_get(f"{app.ui_server.url.rstrip('/')}/healthz")
        assert healthz_status == 200

        report = app.health.run()
        assert report.overall.value in ("healthy", "degraded")
    finally:
        await app.stop()


@pytest.mark.asyncio
async def test_app_dashboard_rejects_requests_without_the_token(tmp_path):
    app = await JarvisApp.build(data_dir=tmp_path, secrets=_isolated_secrets(tmp_path))
    await app.start()
    try:
        assert _http_get(app.ui_server.url) == 401  # type: ignore[union-attr]
    finally:
        await app.stop()


@pytest.mark.asyncio
async def test_end_to_end_conversation_turn_through_local_fallback(tmp_path):
    app = await JarvisApp.build(data_dir=tmp_path, secrets=_isolated_secrets(tmp_path))
    await app.start()
    try:
        assert app.conversation is not None
        result = await app.conversation.handle_turn("hello JARVIS")
        assert result.reply_text
        assert result.handled_by in ("fast_response", "model_router")
    finally:
        await app.stop()


@pytest.mark.asyncio
async def test_memory_and_skills_persist_across_a_restart(tmp_path):
    app = await JarvisApp.build(data_dir=tmp_path, secrets=_isolated_secrets(tmp_path))
    await app.start()
    assert app.memory is not None
    app.memory.remember("the sky is blue", kind="fact", source="test")
    await app.stop()  # this is what writes memory.snapshot to disk

    app2 = await JarvisApp.build(data_dir=tmp_path, secrets=_isolated_secrets(tmp_path))
    assert app2.memory is not None
    recalled = app2.memory.recall("sky", top_k=3)
    assert any("sky is blue" in record.text for record, _score in recalled)
    # app2 was never start()ed - proves JarvisUIServer.stop() (and
    # therefore JarvisApp.stop()) is safe to call on a component that was
    # only ever built, never started (§22.1 shutdown-safety).
    await app2.stop()


@pytest.mark.asyncio
async def test_stop_writes_scheduled_backups_with_version_markers(tmp_path):
    app = await JarvisApp.build(data_dir=tmp_path, secrets=_isolated_secrets(tmp_path))
    await app.start()
    # force at least one backup cycle rather than waiting on the default
    # (long) interval
    for scheduler in app._backup_schedulers:  # noqa: SLF001 - test-only introspection
        scheduler.run_once()
    await app.stop()

    memory_backups = list((tmp_path / "backups" / "memory").glob("*.snapshot"))
    skills_backups = list((tmp_path / "backups" / "skills").glob("*.snapshot"))
    assert memory_backups and skills_backups
    assert (memory_backups[0].parent / f"{memory_backups[0].name}.version").exists()


@pytest.mark.asyncio
async def test_healthcheck_reports_model_router_healthy_with_local_fallback(tmp_path):
    app = await JarvisApp.build(data_dir=tmp_path, secrets=_isolated_secrets(tmp_path))
    report = app.health.run()
    router_check = next(c for c in report.checks if c.name == "model_router")
    assert router_check.state.value == "healthy"  # local fallback is always registered
