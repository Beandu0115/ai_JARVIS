"""
TTS router (Master Prompt §7, mirrors §4.2's ModelRouter / STTRouter pattern).

Same two modes, same rules, applied to speech synthesis instead of
transcription or text generation:

  1. AUTOMATIC (no provider requested): cloud-preferred (Edge-TTS/Azure
     Speech), local-fallback (offline Kokoro-ONNX). If the default cloud
     provider is failing (circuit open, or the call itself fails after
     retries), the router automatically falls back to the default local
     provider and marks the result `degraded=True`. Never silent in the
     logs (§0.2): every automatic fallback is logged as a warning.

  2. EXPLICIT (`provider=` given): the caller picked a specific TTS
     provider on purpose. The router calls exactly that provider and
     raises rather than silently substituting a different one if it fails.

This is Phase 4's Definition of Done for the TTS half (mirrors the STT
half and Phase 3's model router): killing network mid-session
demonstrably falls back to local synthesis rather than hanging or
silently failing - see `test_automatic_falls_back_to_local_when_network_down`.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from jarvis.resilience.circuit_breaker import CircuitBreaker, CircuitOpenError, call_with_retry
from jarvis.speech.tts.base import SynthesisResult, TTSProvider

logger = logging.getLogger("jarvis.speech.tts_router")


class TTSModelNotFoundError(Exception):
    """Raised when an explicitly-requested TTS provider name isn't registered at all."""


class TTSUnavailableAllTiersError(Exception):
    """Raised when an explicitly-requested provider is registered but the call failed,
    or when automatic mode has no working cloud provider and no local fallback."""


@dataclass
class TTSProviderStatus:
    name: str
    tier: str
    healthy: bool
    is_default: bool


class TTSRouter:
    def __init__(
        self,
        default_cloud: str | None = None,
        default_local: str | None = None,
        max_attempts: int = 3,
    ):
        self._providers: dict[str, TTSProvider] = {}
        self._breakers: dict[str, CircuitBreaker] = {}
        self._default_cloud = default_cloud
        self._default_local = default_local
        self._max_attempts = max_attempts

    def register(self, provider: TTSProvider, *, is_default: bool = False) -> None:
        self._providers[provider.name] = provider
        self._breakers[provider.name] = CircuitBreaker(
            name=f"tts:{provider.name}", failure_threshold=3, reset_timeout_s=30.0
        )
        if is_default:
            if provider.tier == "cloud":
                self._default_cloud = provider.name
            else:
                self._default_local = provider.name
        logger.info("tts_provider registered name=%s tier=%s default=%s", provider.name, provider.tier, is_default)

    def list_providers(self) -> list[TTSProviderStatus]:
        return [
            TTSProviderStatus(
                name=name,
                tier=provider.tier,
                healthy=self._breakers[name].state.value != "open",
                is_default=(name == self._default_cloud or name == self._default_local),
            )
            for name, provider in self._providers.items()
        ]

    async def synthesize(
        self, text: str, provider: str | None = None, **kwargs: Any
    ) -> SynthesisResult:
        if provider is not None:
            return await self._synthesize_explicit(text, provider, **kwargs)
        return await self._synthesize_automatic(text, **kwargs)

    # -- explicit ------------------------------------------------------------
    async def _synthesize_explicit(
        self, text: str, provider: str, **kwargs: Any
    ) -> SynthesisResult:
        if provider not in self._providers:
            raise TTSModelNotFoundError(
                f"'{provider}' is not a registered TTS provider. Available: {list(self._providers)}"
            )

        tts_provider = self._providers[provider]
        breaker = self._breakers[provider]
        try:
            result = await call_with_retry(
                lambda: tts_provider.synthesize(text, **kwargs),
                breaker=breaker,
                max_attempts=self._max_attempts,
            )
        except CircuitOpenError as exc:
            raise TTSUnavailableAllTiersError(
                f"'{provider}' is currently unavailable (circuit open): {exc}"
            ) from exc
        except Exception as exc:
            # Caller explicitly chose this provider - never silently swap to another one.
            raise TTSUnavailableAllTiersError(
                f"explicitly-requested TTS provider '{provider}' failed: {exc}"
            ) from exc

        logger.info("tts synthesized explicit provider=%s", provider)
        return result

    # -- automatic: cloud-preferred, local-fallback ---------------------------
    async def _synthesize_automatic(self, text: str, **kwargs: Any) -> SynthesisResult:
        if self._default_cloud and self._default_cloud in self._providers:
            provider = self._providers[self._default_cloud]
            breaker = self._breakers[self._default_cloud]
            try:
                result = await call_with_retry(
                    lambda: provider.synthesize(text, **kwargs),
                    breaker=breaker,
                    max_attempts=self._max_attempts,
                )
                logger.info("tts synthesized automatic provider=%s tier=cloud", self._default_cloud)
                return result
            except Exception as exc:
                logger.warning(
                    "automatic tts routing: cloud provider '%s' failed, falling back to local: %s",
                    self._default_cloud,
                    exc,
                )

        if not self._default_local or self._default_local not in self._providers:
            raise TTSUnavailableAllTiersError(
                "no cloud TTS provider available and no local fallback provider registered"
            )

        local_provider = self._providers[self._default_local]
        result = await local_provider.synthesize(text, **kwargs)
        result.degraded = True
        logger.info("tts synthesized automatic provider=%s tier=local degraded=True", self._default_local)
        return result
