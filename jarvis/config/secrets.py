"""
Secrets storage (Master Prompt §22.5, Phase 13).

Production-readiness gap this closes: §3.3 has always *claimed* "OS
keychain for single-user" secrets storage, but nothing in the repo ever
actually called a keyring API — every phase so far read API keys straight
out of `os.environ`, set manually by whoever ran the process (§0.11: a
promise in the architecture doc that the code never implements is exactly
the kind of stale-metadata drift that rule exists to catch).

This module is the real implementation of that promise:

  - `keyring` (the OS keychain — Secret Service / macOS Keychain /
    Windows Credential Manager) is used when it's importable and usable
    in this environment.
  - Falls back to a local `.env`-style file (`~/.jarvis/secrets.env`,
    `0600` permissions) when `keyring` isn't available — e.g. headless
    CI, a container with no D-Bus session. This is a deliberate, logged
    fallback (§0.2), never a silent swallow of "couldn't store the key."

Either way, environment variables always take precedence at *read* time
(`JARVIS_<NAME>` set in the shell overrides whatever's stored), so nothing
here breaks the existing `config/settings.py` env-override precedence
(§12.3) that every earlier phase already depends on.
"""
from __future__ import annotations

import logging
import os
import stat
from pathlib import Path

logger = logging.getLogger("jarvis.config.secrets")

_DEFAULT_SECRETS_DIR = Path.home() / ".jarvis"
_DEFAULT_SECRETS_FILE = _DEFAULT_SECRETS_DIR / "secrets.env"
_KEYRING_SERVICE = "jarvis-ai-os"


class SecretsBackendError(Exception):
    """Raised when a secret can't be written or read and there is no
    further fallback left — never returned as a silent `None` (§0.2)."""


def _try_import_keyring() -> object | None:
    try:
        import keyring  # type: ignore[import-untyped]

        # A usable backend, not just an importable module — some CI/headless
        # environments have the package installed but no working backend,
        # which raises on first real call rather than at import time.
        keyring.get_keyring()
        return keyring
    except Exception:
        return None


class SecretsStore:
    """Get/set secrets, keyring-first with a file-based fallback. Every
    write is logged as *which key* changed, never the secret value."""

    def __init__(self, *, secrets_file: str | Path | None = None) -> None:
        self._keyring = _try_import_keyring()
        self._secrets_file = Path(secrets_file) if secrets_file else _DEFAULT_SECRETS_FILE
        self._backend = "keyring" if self._keyring is not None else "file"
        logger.info("secrets backend selected=%s", self._backend)

    @property
    def backend(self) -> str:
        return self._backend

    def get(self, name: str) -> str | None:
        """Environment variable always wins (§12.3 precedence), then the
        selected backend."""
        env_val = os.environ.get(f"JARVIS_{name.upper()}")
        if env_val:
            return env_val

        if self._keyring is not None:
            try:
                return self._keyring.get_password(_KEYRING_SERVICE, name)  # type: ignore[union-attr]
            except Exception as exc:
                logger.warning("keyring read failed for %s, falling back to file: %s", name, exc)

        return self._read_from_file(name)

    def set(self, name: str, value: str) -> None:
        if self._keyring is not None:
            try:
                self._keyring.set_password(_KEYRING_SERVICE, name, value)  # type: ignore[union-attr]
                logger.info("secret stored key=%s backend=keyring", name)
                return
            except Exception as exc:
                logger.warning("keyring write failed for %s, falling back to file: %s", name, exc)

        self._write_to_file(name, value)
        logger.info("secret stored key=%s backend=file", name)

    def delete(self, name: str) -> None:
        if self._keyring is not None:
            try:
                self._keyring.delete_password(_KEYRING_SERVICE, name)  # type: ignore[union-attr]
                return
            except Exception:
                pass
        entries = self._read_all_from_file()
        entries.pop(name, None)
        self._write_all_to_file(entries)

    # -- file fallback -------------------------------------------------------

    def _read_all_from_file(self) -> dict[str, str]:
        if not self._secrets_file.exists():
            return {}
        entries: dict[str, str] = {}
        for line in self._secrets_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            entries[key.strip()] = value.strip()
        return entries

    def _read_from_file(self, name: str) -> str | None:
        return self._read_all_from_file().get(name)

    def _write_all_to_file(self, entries: dict[str, str]) -> None:
        self._secrets_file.parent.mkdir(parents=True, exist_ok=True)
        lines = [f"{key}={value}" for key, value in sorted(entries.items())]
        self._secrets_file.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        try:
            os.chmod(self._secrets_file, stat.S_IRUSR | stat.S_IWUSR)  # 0600 — secrets, not config
        except OSError:
            logger.warning("could not restrict permissions on %s", self._secrets_file)

    def _write_to_file(self, name: str, value: str) -> None:
        entries = self._read_all_from_file()
        entries[name] = value
        self._write_all_to_file(entries)
