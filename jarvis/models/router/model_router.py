"""
Model router / MoE router skeleton (Master Prompt §4.1, §4.2).

Two distinct modes, and they must never be confused with each other:

  1. AUTOMATIC (no model requested): cloud-preferred, local-fallback.
     If the default cloud provider is failing (circuit open, or the call
     itself fails after retries), the router automatically falls back to
     the default local provider and marks the response `degraded=True`.
     This is silent to the caller only in the sense that it doesn't raise -
     it is NEVER silent in the logs (§0.2): every automatic fallback is
     logged as a warning with the reason.

  2. EXPLICIT (`model=` given - the "model switcher"): the user picked a
     specific model on purpose. The router calls exactly that model. If it
     fails, the router raises rather than silently substituting a
     different model - swapping out a model a person explicitly chose
     would violate their intent, not honor it. `list_models()` exists so
     a UI-level model switcher can show what's available and healthy
     before the user picks.

Every routing decision (which provider was used, explicit vs automatic,
degraded or not) is returned on the response and logged (§4.2, §11.4).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from jarvis.models.providers.base import ModelProvider, ModelResponse
from jarvis.resilience.circuit_breaker import CircuitBreaker, CircuitOpenError, call_with_retry

logger = logging.getLogger("jarvis.models.router")


class ModelNotFoundError(Exception):
    """Raised when an explicitly-requested model name isn't registered at all."""


class ModelUnavailableError(Exception):
    """Raised when an explicitly-requested model is registered but the call failed."""


@dataclass
class ModelStatus:
    name: str
    tier: str
    healthy: bool
    is_default: bool


class ModelRouter:
    def __init__(
        self,
        default_cloud: str | None = None,
        default_local: str | None = None,
        max_attempts: int = 3,
    ):
        self._providers: dict[str, ModelProvider] = {}
        self._breakers: dict[str, CircuitBreaker] = {}
        self._default_cloud = default_cloud
        self._default_local = default_local
        self._max_attempts = max_attempts

    def register(self, provider: ModelProvider, *, is_default: bool = False) -> None:
        self._providers[provider.name] = provider
        self._breakers[provider.name] = CircuitBreaker(
            name=f"model:{provider.name}", failure_threshold=3, reset_timeout_s=30.0
        )
        if is_default:
            if provider.tier == "cloud":
                self._default_cloud = provider.name
            else:
                self._default_local = provider.name
        logger.info("model registered name=%s tier=%s default=%s", provider.name, provider.tier, is_default)

    def list_models(self) -> list[ModelStatus]:
        return [
            ModelStatus(
                name=name,
                tier=provider.tier,
                healthy=self._breakers[name].state.value != "open",
                is_default=(name == self._default_cloud or name == self._default_local),
            )
            for name, provider in self._providers.items()
        ]

    async def route(self, prompt: str, model: str | None = None, **kwargs: Any) -> ModelResponse:
        if model is not None:
            return await self._route_explicit(prompt, model, **kwargs)
        return await self._route_automatic(prompt, **kwargs)

    # -- explicit: the model switcher ------------------------------------
    async def _route_explicit(self, prompt: str, model: str, **kwargs: Any) -> ModelResponse:
        if model not in self._providers:
            raise ModelNotFoundError(
                f"'{model}' is not a registered model. Available: {list(self._providers)}"
            )

        provider = self._providers[model]
        breaker = self._breakers[model]
        try:
            response = await call_with_retry(
                lambda: provider.generate(prompt, **kwargs),
                breaker=breaker,
                max_attempts=self._max_attempts,
            )
        except CircuitOpenError as exc:
            raise ModelUnavailableError(f"'{model}' is currently unavailable (circuit open): {exc}") from exc
        except Exception as exc:
            # User explicitly chose this model - never silently swap to another one.
            raise ModelUnavailableError(f"explicitly-requested model '{model}' failed: {exc}") from exc

        logger.info("model routed explicit model=%s", model)
        return response

    # -- automatic: cloud-preferred, local-fallback -----------------------
    async def _route_automatic(self, prompt: str, **kwargs: Any) -> ModelResponse:
        if self._default_cloud and self._default_cloud in self._providers:
            provider = self._providers[self._default_cloud]
            breaker = self._breakers[self._default_cloud]
            try:
                response = await call_with_retry(
                    lambda: provider.generate(prompt, **kwargs),
                    breaker=breaker,
                    max_attempts=self._max_attempts,
                )
                logger.info("model routed automatic model=%s tier=cloud", self._default_cloud)
                return response
            except Exception as exc:
                logger.warning(
                    "automatic routing: cloud model '%s' failed, falling back to local: %s",
                    self._default_cloud,
                    exc,
                )

        if not self._default_local or self._default_local not in self._providers:
            raise ModelUnavailableError(
                "no cloud model available and no local fallback model registered"
            )

        local_provider = self._providers[self._default_local]
        response = await local_provider.generate(prompt, **kwargs)
        response.degraded = True
        logger.info("model routed automatic model=%s tier=local degraded=True", self._default_local)
        return response
