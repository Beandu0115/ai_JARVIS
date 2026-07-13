"""
SLM (Small Language Model) provider base types (Master Prompt §4.1, row 5).

"Small local model for fast, simple commands without waking the big LLM -
always-warm, device-only tier." Unlike every other model class in this
codebase, the SLM class has no cloud tier at all by design - the whole
point (§4.2's two-tier routing, §5 table row 7's Fast-Response Agent) is
instant, offline, zero-network handling of trivial commands. Sending a
"trivial" command to the cloud first would defeat the purpose. So there is
no SLMRouter automatic/explicit cloud-vs-local split the way ModelRouter/
VLMRouter/SAMRouter have one - `tier` is always "local" here, and
`SLMRouter` (router.py) only ever chooses between *local* providers.

An `SLMProvider` still never fails silently (§0.2): a real failure raises,
it never returns an empty/placeholder response dressed up as success.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass
class SLMResponse:
    text: str
    model_name: str
    tier: str = "local"  # always "local" - see module docstring


class SLMProvider(Protocol):
    name: str
    tier: str  # always "local"

    async def respond(self, text: str, **kwargs: Any) -> SLMResponse: ...
