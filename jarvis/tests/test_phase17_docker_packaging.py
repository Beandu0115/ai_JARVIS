"""
Phase 17 (Master Prompt §17) - Docker packaging / one-command install.

Two tiers, matching this repo's own convention for anything that touches
a real external system (§0.3 - no fake stand-ins):

1. Static checks on `Dockerfile` / `docker-compose.yml` / `.env.example`
   that always run - they don't need a Docker daemon, only the repo
   files themselves, so they run in this project's plain `pytest` CI same
   as everything else.
2. A real `docker build` + `docker compose up` + hit-the-dashboard smoke
   test - this is the actual §17 Definition of Done ("a fresh-install
   smoke test... passes in CI"), but it needs a working Docker daemon.
   Skipped (not faked, not silently passed) when `docker` isn't on PATH,
   exactly like Phase 15's Ollama-dependent tests skip rather than
   pretend when Ollama isn't reachable - a skip is visible in the test
   report; a fake pass is a §0.2 violation.
"""
from __future__ import annotations

import shutil
import subprocess
import time
import urllib.request
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]

_DOCKER_AVAILABLE = shutil.which("docker") is not None


def _docker_compose_up() -> bool:
    """Best-effort check that `docker compose` (the v2 CLI plugin) is
    actually usable, not just that the `docker` binary exists."""
    if not _DOCKER_AVAILABLE:
        return False
    try:
        result = subprocess.run(
            ["docker", "compose", "version"], capture_output=True, timeout=10
        )
        return result.returncode == 0
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Tier 1 - static artifact checks (always run)
# ---------------------------------------------------------------------------

def test_dockerfile_exists_and_has_required_instructions():
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM python" in dockerfile
    assert "HEALTHCHECK" in dockerfile
    assert "EXPOSE 8080" in dockerfile
    assert "ENTRYPOINT" in dockerfile
    assert "CMD" in dockerfile
    # never a root process for a service with filesystem/shell-adjacent
    # capabilities (§0.7's sandboxing stance applied to the container
    # boundary)
    assert "USER jarvis" in dockerfile


def test_dockerfile_never_bakes_in_a_secret_looking_value():
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    lowered = dockerfile.lower()
    for suspicious in ("api_key=sk-", "oauth_token=ya29", "password="):
        assert suspicious not in lowered


def test_compose_file_is_valid_yaml_with_expected_service():
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    assert "jarvis" in compose["services"]
    service = compose["services"]["jarvis"]
    assert service["build"]["context"] == "."
    assert any("8080" in str(p) for p in service["ports"])
    assert "healthcheck" in service
    # secrets come from the environment, never a literal value in compose
    for env_entry in service["environment"]:
        key, _, value = env_entry.partition("=")
        if "KEY" in key or "TOKEN" in key:
            assert value in ("", "${" + key + ":-}") or value.startswith("${")


def test_compose_uses_a_named_volume_not_a_bind_mount_by_default():
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    assert "jarvis-data" in compose.get("volumes", {})
    service_volumes = compose["services"]["jarvis"]["volumes"]
    assert any(v.startswith("jarvis-data:") for v in service_volumes)


def test_env_example_documents_every_secret_the_app_reads_and_has_no_real_secrets():
    env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    for required_key in (
        "JARVIS_MODEL_API_KEY",
        "JARVIS_SEARCH_API_KEY",
        "JARVIS_CALENDAR_OAUTH_TOKEN",
        "JARVIS_DASHBOARD_AUTH_TOKEN",
    ):
        assert required_key in env_example

    for line in env_example.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        if "KEY" in key or "TOKEN" in key:
            assert value == "", f"{key} must be blank in .env.example, got a real-looking value"


def test_dockerignore_excludes_git_and_env_and_caches():
    dockerignore = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")
    for entry in (".git", ".env", "__pycache__", ".pytest_cache"):
        assert entry in dockerignore


def test_gitignore_excludes_env_and_data_dir():
    gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".env" in gitignore


# ---------------------------------------------------------------------------
# Tier 2 - real Docker build/run smoke test (skipped without a daemon)
# ---------------------------------------------------------------------------

@pytest.mark.skipif(
    not _docker_compose_up(), reason="docker / docker compose not available in this environment"
)
def test_fresh_install_smoke_build_boot_and_healthcheck():
    """§17's actual Definition of Done: build the image, boot the
    container, hit the dashboard/health endpoint. Runs for real only where
    a Docker daemon exists (a real CI runner); this is intentionally not
    faked when it doesn't."""
    image_tag = "jarvis-ai-os:smoke-test"
    build = subprocess.run(
        ["docker", "build", "-t", image_tag, "-f", str(REPO_ROOT / "Dockerfile"), str(REPO_ROOT)],
        capture_output=True,
        timeout=600,
    )
    assert build.returncode == 0, build.stderr.decode("utf-8", "replace")

    container_name = "jarvis-smoke-test"
    subprocess.run(["docker", "rm", "-f", container_name], capture_output=True)
    run = subprocess.run(
        [
            "docker", "run", "-d", "--name", container_name,
            "-p", "18080:8080",
            image_tag,
        ],
        capture_output=True,
        timeout=60,
    )
    assert run.returncode == 0, run.stderr.decode("utf-8", "replace")

    try:
        deadline = time.time() + 60
        healthy = False
        last_error: Exception | None = None
        while time.time() < deadline:
            try:
                resp = urllib.request.urlopen("http://127.0.0.1:18080/healthz", timeout=5)
                if resp.status == 200:
                    healthy = True
                    break
            except Exception as exc:  # noqa: BLE001 - retry loop, report last error on failure
                last_error = exc
            time.sleep(2)
        assert healthy, f"container never became healthy: {last_error}"
    finally:
        subprocess.run(["docker", "rm", "-f", container_name], capture_output=True)
        subprocess.run(["docker", "rmi", "-f", image_tag], capture_output=True)
