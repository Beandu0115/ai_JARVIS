"""
MLM router (Master Prompt §4.1/§4.2, mirrors ModelRouter/VLMRouter/
SAMRouter/LCMRouter pattern) - applied to two operations (`embed`,
`classify`) instead of one, since the MLM class does both (§4.1 table row
8). Both operations share the same registered providers/breakers; a
provider registered once serves both calls.

Two modes per operation, same rules as every other hybrid switch in this
codebase:

  1. AUTOMATIC (no provider requested): cloud-preferred, local-fallback.
     A failing default cloud provider automatically falls back to the
     default local provider, result marked `degraded=True`, every
     fallback logged as a warning (§0.2) - never silent.

  2. EXPLICIT (`provider=` given): the caller picked a specific MLM
     provider on purpose. The router calls exactly that provider and
     raises rather than silently substituting a different one if it fails.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, cast

from jarvis.rag.mlm.base import ClassificationResult, EmbeddingResult, MLMProvider
from jarvis.resilience.circuit_breaker import CircuitBreaker, CircuitOpenError, call_with_retry

logger = logging.getLogger("jarvis.rag.mlm.router")


class MLMProviderNotFoundError(Exception):
    """Raised when an explicitly-requested MLM provider name isn't registered at all."""


class MLMUnavailableAllTiersError(Exception):
    """Raised when an explicitly-requested provider is registered but the call failed,
    or when automatic mode has no working cloud provider and no local fallback."""


@dataclass
class MLMProviderStatus:
    name: str
    tier: str
    healthy: bool
    is_default: bool


class MLMRouter:
    def __init__(
        self,
        default_cloud: str | None = None,
        default_local: str | None = None,
        max_attempts: int = 3,
    ):
        self._providers: dict[str, MLMProvider] = {}
        self._breakers: dict[str, CircuitBreaker] = {}
        self._default_cloud = default_cloud
        self._default_local = default_local
        self._max_attempts = max_attempts

    def register(self, provider: MLMProvider, *, is_default: bool = False) -> None:
        self._providers[provider.name] = provider
        self._breakers[provider.name] = CircuitBreaker(
            name=f"mlm:{provider.name}", failure_threshold=3, reset_timeout_s=30.0
        )
        if is_default:
            if provider.tier == "cloud":
                self._default_cloud = provider.name
            else:
                self._default_local = provider.name
        logger.info("mlm_provider registered name=%s tier=%s default=%s", provider.name, provider.tier, is_default)

    def list_providers(self) -> list[MLMProviderStatus]:
        return [
            MLMProviderStatus(
                name=name,
                tier=provider.tier,
                healthy=self._breakers[name].state.value != "open",
                is_default=(name == self._default_cloud or name == self._default_local),
            )
            for name, provider in self._providers.items()
        ]

    # -- embeddings ----------------------------------------------------------

    async def embed(self, text: str, provider: str | None = None, **kwargs: Any) -> EmbeddingResult:
        if provider is not None:
            return cast(EmbeddingResult, await self._run_explicit("embed", lambda p: p.embed(text, **kwargs), provider))
        return cast(EmbeddingResult, await self._run_automatic("embed", lambda p: p.embed(text, **kwargs)))

    # -- classification --------------------------------------------------------

    async def classify(
        self, text: str, labels: list[str], provider: str | None = None, **kwargs: Any
    ) -> ClassificationResult:
        if provider is not None:
            return cast(ClassificationResult, await self._run_explicit(
                "classify", lambda p: p.classify(text, labels, **kwargs), provider
            ))
        return cast(ClassificationResult, await self._run_automatic(
            "classify", lambda p: p.classify(text, labels, **kwargs)
        ))

    # -- shared explicit/automatic machinery ----------------------------------

    async def _run_explicit(self, op: str, call: Any, provider: str) -> Any:
        if provider not in self._providers:
            raise MLMProviderNotFoundError(
                f"'{provider}' is not a registered MLM provider. Available: {list(self._providers)}"
            )

        mlm_provider = self._providers[provider]
        breaker = self._breakers[provider]
        try:
            result = await call_with_retry(
                lambda: call(mlm_provider),
                breaker=breaker,
                max_attempts=self._max_attempts,
            )
        except CircuitOpenError as exc:
            raise MLMUnavailableAllTiersError(
                f"'{provider}' is currently unavailable (circuit open): {exc}"
            ) from exc
        except Exception as exc:
            # Caller explicitly chose this provider - never silently swap to another one.
            raise MLMUnavailableAllTiersError(
                f"explicitly-requested MLM provider '{provider}' failed {op}: {exc}"
            ) from exc

        logger.info("mlm %s explicit provider=%s", op, provider)
        return result

    async def _run_automatic(self, op: str, call: Any) -> Any:
        if self._default_cloud and self._default_cloud in self._providers:
            provider = self._providers[self._default_cloud]
            breaker = self._breakers[self._default_cloud]
            try:
                result = await call_with_retry(
                    lambda: call(provider),
                    breaker=breaker,
                    max_attempts=self._max_attempts,
                )
                logger.info("mlm %s automatic provider=%s tier=cloud", op, self._default_cloud)
                return result
            except Exception as exc:
                logger.warning(
                    "automatic mlm %s routing: cloud provider '%s' failed, falling back to local: %s",
                    op,
                    self._default_cloud,
                    exc,
                )

        if not self._default_local or self._default_local not in self._providers:
            raise MLMUnavailableAllTiersError(
                f"no cloud MLM provider available and no local fallback provider registered ({op})"
            )

        local_provider = self._providers[self._default_local]
        result = await call(local_provider)
        result.degraded = True
        logger.info("mlm %s automatic provider=%s tier=local degraded=True", op, self._default_local)
        return result
