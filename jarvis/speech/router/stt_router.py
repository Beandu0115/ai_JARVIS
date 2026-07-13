"""
STT router (Master Prompt §7, mirrors §4.2's ModelRouter pattern).

Two modes, same rules as the LLM router (Phase 3):

  1. AUTOMATIC (no provider requested): cloud-preferred (Groq-Whisper),
     local-fallback (offline Whisper). If the default cloud provider is
     failing (circuit open, or the call itself fails after retries), the
     router automatically falls back to the default local provider and
     marks the result `degraded=True`. Never silent in the logs (§0.2):
     every automatic fallback is logged as a warning with the reason.

  2. EXPLICIT (`provider=` given): the caller picked a specific STT
     provider on purpose. The router calls exactly that provider and
     raises rather than silently substituting a different one if it fails.

This is Phase 4's Definition of Done for the STT half: killing network
mid-session demonstrably falls back to local transcription rather than
hanging or silently failing - proven by
`test_automatic_falls_back_to_local_when_network_down` (mirrors the
Phase 3 model-router test of the same name).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from jarvis.resilience.circuit_breaker import CircuitBreaker, CircuitOpenError, call_with_retry
from jarvis.speech.stt.base import STTProvider, TranscriptionResult

logger = logging.getLogger("jarvis.speech.router")


class STTModelNotFoundError(Exception):
    """Raised when an explicitly-requested STT provider name isn't registered at all."""


class STTUnavailableAllTiersError(Exception):
    """Raised when an explicitly-requested provider is registered but the call failed,
    or when automatic mode has no working cloud provider and no local fallback."""


@dataclass
class STTProviderStatus:
    name: str
    tier: str
    healthy: bool
    is_default: bool


class STTRouter:
    def __init__(
        self,
        default_cloud: str | None = None,
        default_local: str | None = None,
        max_attempts: int = 3,
    ):
        self._providers: dict[str, STTProvider] = {}
        self._breakers: dict[str, CircuitBreaker] = {}
        self._default_cloud = default_cloud
        self._default_local = default_local
        self._max_attempts = max_attempts

    def register(self, provider: STTProvider, *, is_default: bool = False) -> None:
        self._providers[provider.name] = provider
        self._breakers[provider.name] = CircuitBreaker(
            name=f"stt:{provider.name}", failure_threshold=3, reset_timeout_s=30.0
        )
        if is_default:
            if provider.tier == "cloud":
                self._default_cloud = provider.name
            else:
                self._default_local = provider.name
        logger.info("stt_provider registered name=%s tier=%s default=%s", provider.name, provider.tier, is_default)

    def list_providers(self) -> list[STTProviderStatus]:
        return [
            STTProviderStatus(
                name=name,
                tier=provider.tier,
                healthy=self._breakers[name].state.value != "open",
                is_default=(name == self._default_cloud or name == self._default_local),
            )
            for name, provider in self._providers.items()
        ]

    async def transcribe(
        self, audio: bytes, provider: str | None = None, **kwargs: Any
    ) -> TranscriptionResult:
        if provider is not None:
            return await self._transcribe_explicit(audio, provider, **kwargs)
        return await self._transcribe_automatic(audio, **kwargs)

    # -- explicit ----------------------------------------------------------
    async def _transcribe_explicit(
        self, audio: bytes, provider: str, **kwargs: Any
    ) -> TranscriptionResult:
        if provider not in self._providers:
            raise STTModelNotFoundError(
                f"'{provider}' is not a registered STT provider. Available: {list(self._providers)}"
            )

        stt_provider = self._providers[provider]
        breaker = self._breakers[provider]
        try:
            result = await call_with_retry(
                lambda: stt_provider.transcribe(audio, **kwargs),
                breaker=breaker,
                max_attempts=self._max_attempts,
            )
        except CircuitOpenError as exc:
            raise STTUnavailableAllTiersError(
                f"'{provider}' is currently unavailable (circuit open): {exc}"
            ) from exc
        except Exception as exc:
            # Caller explicitly chose this provider - never silently swap to another one.
            raise STTUnavailableAllTiersError(
                f"explicitly-requested STT provider '{provider}' failed: {exc}"
            ) from exc

        logger.info("stt transcribed explicit provider=%s", provider)
        return result

    # -- automatic: cloud-preferred, local-fallback -------------------------
    async def _transcribe_automatic(self, audio: bytes, **kwargs: Any) -> TranscriptionResult:
        if self._default_cloud and self._default_cloud in self._providers:
            provider = self._providers[self._default_cloud]
            breaker = self._breakers[self._default_cloud]
            try:
                result = await call_with_retry(
                    lambda: provider.transcribe(audio, **kwargs),
                    breaker=breaker,
                    max_attempts=self._max_attempts,
                )
                logger.info("stt transcribed automatic provider=%s tier=cloud", self._default_cloud)
                return result
            except Exception as exc:
                logger.warning(
                    "automatic stt routing: cloud provider '%s' failed, falling back to local: %s",
                    self._default_cloud,
                    exc,
                )

        if not self._default_local or self._default_local not in self._providers:
            raise STTUnavailableAllTiersError(
                "no cloud STT provider available and no local fallback provider registered"
            )

        local_provider = self._providers[self._default_local]
        result = await local_provider.transcribe(audio, **kwargs)
        result.degraded = True
        logger.info("stt transcribed automatic provider=%s tier=local degraded=True", self._default_local)
        return result
