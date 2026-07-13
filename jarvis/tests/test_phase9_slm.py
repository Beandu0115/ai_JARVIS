"""
Phase 9 (Master Prompt §4.1 row 5, §4.2) - SLM half of the Fast-Response
Agent's model class: always-warm, device-only, no cloud tier at all (see
jarvis/models/slm/base.py's docstring for why this differs from every
other hybrid-switch model class in this codebase).
"""
from __future__ import annotations

import pytest

from jarvis.models.slm.base import SLMResponse
from jarvis.models.slm.local_provider import LocalSLMProvider, SLMUnavailableError as ProviderEmptyReplyError
from jarvis.models.slm.router import (
    HeuristicTriviaClassifier,
    SLMNoProviderRegisteredError,
    SLMProviderNotFoundError,
    SLMRouter,
    SLMUnavailableError,
)


class FailingSLMBackend:
    async def complete(self, text, **kwargs):
        raise RuntimeError("backend exploded")


class EmptySLMBackend:
    async def complete(self, text, **kwargs):
        return ""


# ---------------------------------------------------------------------------
# is_trivial - the §4.2 on-device classifier
# ---------------------------------------------------------------------------


def test_short_greeting_is_trivial():
    classifier = HeuristicTriviaClassifier()
    assert classifier.is_trivial("hello there") is True


def test_long_request_is_not_trivial():
    classifier = HeuristicTriviaClassifier()
    long_text = "please " + "walk me through the details " * 5
    assert classifier.is_trivial(long_text) is False


def test_short_but_dangerous_sounding_request_is_not_trivial():
    """A short request containing an escalation keyword must never be
    treated as trivial just because it's short - length alone isn't a
    safe signal (§10.1: no agent gets implicit capability)."""
    classifier = HeuristicTriviaClassifier()
    assert classifier.is_trivial("delete my files") is False


def test_empty_text_is_not_trivial():
    classifier = HeuristicTriviaClassifier()
    assert classifier.is_trivial("") is False


def test_router_exposes_is_trivial_via_classifier():
    router = SLMRouter()
    router.register(LocalSLMProvider())
    assert router.is_trivial("hi") is True
    assert router.is_trivial("please research the history of Rome") is False


# ---------------------------------------------------------------------------
# respond() - device-only, still never fails silently
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_respond_uses_default_registered_provider():
    router = SLMRouter()
    router.register(LocalSLMProvider(name="slm-a"), is_default=True)
    response = await router.respond("hello")
    assert isinstance(response, SLMResponse)
    assert response.model_name == "slm-a"
    assert response.tier == "local"
    assert response.text


@pytest.mark.asyncio
async def test_respond_returns_canned_reply_for_known_greeting():
    router = SLMRouter()
    router.register(LocalSLMProvider())
    response = await router.respond("hello")
    assert response.text == "Hello! How can I help?"


@pytest.mark.asyncio
async def test_respond_explicit_provider_selection():
    router = SLMRouter()
    router.register(LocalSLMProvider(name="slm-a"))
    router.register(LocalSLMProvider(name="slm-b"), is_default=True)

    response = await router.respond("hi", provider="slm-a")
    assert response.model_name == "slm-a"


@pytest.mark.asyncio
async def test_respond_unknown_provider_raises():
    router = SLMRouter()
    router.register(LocalSLMProvider(name="slm-a"))
    with pytest.raises(SLMProviderNotFoundError):
        await router.respond("hi", provider="nonexistent")


@pytest.mark.asyncio
async def test_respond_with_no_provider_registered_raises():
    router = SLMRouter()
    with pytest.raises(SLMNoProviderRegisteredError):
        await router.respond("hi")


@pytest.mark.asyncio
async def test_respond_raises_typed_error_on_backend_failure_never_silent():
    router = SLMRouter(max_attempts=1)
    router.register(LocalSLMProvider(name="broken", backend=FailingSLMBackend()))
    with pytest.raises(SLMUnavailableError):
        await router.respond("hi", provider="broken")


@pytest.mark.asyncio
async def test_provider_itself_raises_on_empty_backend_reply():
    """The provider layer's own §0.2 guard: an empty string from the
    backend is a failure, not a quiet success."""
    provider = LocalSLMProvider(backend=EmptySLMBackend())
    with pytest.raises(ProviderEmptyReplyError):
        await provider.respond("hi")


@pytest.mark.asyncio
async def test_list_providers_reports_default_and_health():
    router = SLMRouter()
    router.register(LocalSLMProvider(name="slm-a"), is_default=True)
    router.register(LocalSLMProvider(name="slm-b"))

    statuses = {s.name: s for s in router.list_providers()}
    assert statuses["slm-a"].is_default is True
    assert statuses["slm-b"].is_default is False
    assert statuses["slm-a"].tier == "local"
    assert statuses["slm-a"].healthy is True


@pytest.mark.asyncio
async def test_list_providers_reflects_open_circuit_after_repeated_failures():
    router = SLMRouter(max_attempts=1)
    router.register(LocalSLMProvider(name="broken", backend=FailingSLMBackend()))

    for _ in range(3):
        with pytest.raises(SLMUnavailableError):
            await router.respond("hi", provider="broken")

    statuses = {s.name: s for s in router.list_providers()}
    assert statuses["broken"].healthy is False
