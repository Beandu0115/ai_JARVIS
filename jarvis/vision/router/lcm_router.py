"""
LCM router (Master Prompt §4.1/§4.2, mirrors VLMRouter/SAMRouter/ModelRouter
pattern).

Two modes, same rules as every other hybrid switch in this codebase:

  1. AUTOMATIC (no provider requested): cloud-preferred, local-fallback.
     If the default cloud provider is failing (circuit open, or the call
     itself fails after retries), the router automatically falls back to
     the default local provider and marks the result `degraded=True`.
     Never silent in the logs (§0.2): every automatic fallback is logged
     as a warning with the reason.

  2. EXPLICIT (`provider=` given): the caller picked a specific LCM
     provider on purpose. The router calls exactly that provider and
     raises rather than silently substituting a different one if it fails.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from jarvis.resilience.circuit_breaker import CircuitBreaker, CircuitOpenError, call_with_retry
from jarvis.vision.lcm.base import GeneratedImage, LCMProvider

logger = logging.getLogger("jarvis.vision.router")


class LCMProviderNotFoundError(Exception):
    """Raised when an explicitly-requested LCM provider name isn't registered at all."""


class LCMUnavailableAllTiersError(Exception):
    """Raised when an explicitly-requested provider is registered but the call failed,
    or when automatic mode has no working cloud provider and no local fallback."""


@dataclass
class LCMProviderStatus:
    name: str
    tier: str
    healthy: bool
    is_default: bool


class LCMRouter:
    def __init__(
        self,
        default_cloud: str | None = None,
        default_local: str | None = None,
        max_attempts: int = 3,
    ):
        self._providers: dict[str, LCMProvider] = {}
        self._breakers: dict[str, CircuitBreaker] = {}
        self._default_cloud = default_cloud
        self._default_local = default_local
        self._max_attempts = max_attempts

    def register(self, provider: LCMProvider, *, is_default: bool = False) -> None:
        self._providers[provider.name] = provider
        self._breakers[provider.name] = CircuitBreaker(
            name=f"lcm:{provider.name}", failure_threshold=3, reset_timeout_s=30.0
        )
        if is_default:
            if provider.tier == "cloud":
                self._default_cloud = provider.name
            else:
                self._default_local = provider.name
        logger.info("lcm_provider registered name=%s tier=%s default=%s", provider.name, provider.tier, is_default)

    def list_providers(self) -> list[LCMProviderStatus]:
        return [
            LCMProviderStatus(
                name=name,
                tier=provider.tier,
                healthy=self._breakers[name].state.value != "open",
                is_default=(name == self._default_cloud or name == self._default_local),
            )
            for name, provider in self._providers.items()
        ]

    async def generate(self, prompt: str, provider: str | None = None, **kwargs: Any) -> GeneratedImage:
        if provider is not None:
            return await self._generate_explicit(prompt, provider, **kwargs)
        return await self._generate_automatic(prompt, **kwargs)

    # -- explicit ------------------------------------------------------------
    async def _generate_explicit(self, prompt: str, provider: str, **kwargs: Any) -> GeneratedImage:
        if provider not in self._providers:
            raise LCMProviderNotFoundError(
                f"'{provider}' is not a registered LCM provider. Available: {list(self._providers)}"
            )

        lcm_provider = self._providers[provider]
        breaker = self._breakers[provider]
        try:
            result = await call_with_retry(
                lambda: lcm_provider.generate(prompt, **kwargs),
                breaker=breaker,
                max_attempts=self._max_attempts,
            )
        except CircuitOpenError as exc:
            raise LCMUnavailableAllTiersError(
                f"'{provider}' is currently unavailable (circuit open): {exc}"
            ) from exc
        except Exception as exc:
            # Caller explicitly chose this provider - never silently swap to another one.
            raise LCMUnavailableAllTiersError(
                f"explicitly-requested LCM provider '{provider}' failed: {exc}"
            ) from exc

        logger.info("lcm generated explicit provider=%s", provider)
        return result

    # -- automatic: cloud-preferred, local-fallback ---------------------------
    async def _generate_automatic(self, prompt: str, **kwargs: Any) -> GeneratedImage:
        if self._default_cloud and self._default_cloud in self._providers:
            provider = self._providers[self._default_cloud]
            breaker = self._breakers[self._default_cloud]
            try:
                result = await call_with_retry(
                    lambda: provider.generate(prompt, **kwargs),
                    breaker=breaker,
                    max_attempts=self._max_attempts,
                )
                logger.info("lcm generated automatic provider=%s tier=cloud", self._default_cloud)
                return result
            except Exception as exc:
                logger.warning(
                    "automatic lcm routing: cloud provider '%s' failed, falling back to local: %s",
                    self._default_cloud,
                    exc,
                )

        if not self._default_local or self._default_local not in self._providers:
            raise LCMUnavailableAllTiersError(
                "no cloud LCM provider available and no local fallback provider registered"
            )

        local_provider = self._providers[self._default_local]
        result = await local_provider.generate(prompt, **kwargs)
        result.degraded = True
        logger.info("lcm generated automatic provider=%s tier=local degraded=True", self._default_local)
        return result
