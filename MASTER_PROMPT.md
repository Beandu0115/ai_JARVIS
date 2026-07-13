# JARVIS-AI-OS — Master Prompt (Production Edition)

> **Version**: Production v1.11 — Phase 28 (API tokens & webhooks, admin-gated/scoped/revocable) and Phase 29 (themes, sessions, presets) built and verified, closing the §25 queue in full. Phase 26 (mobile-first PWA for the dashboard) and Phase 27 (Model Compare tool) built and verified. Phase 23 (email triage automation), Phase 24 (scheduled/cron agent tasks + multi-channel notifications), and Phase 25 (CalDAV calendar sync) built and verified. Phase 21 (self-hosted search fallback) and Phase 22 (Cookbook v2: quant-format-aware fit scoring + admin-gated remote server serving) built and verified. Phase 20 (Multi-user, RBAC, 2FA) built and verified, closing the first and only safety-critical item in the §25 queue. Phases 17-18 built (Docker packaging + the primary-UI-surface decision, §24), closing the original §21 queue entirely. Reconciled against the actual codebase by direct inspection: repo layout, `pyproject.toml`, a live `pytest` run (658/658 passing + 1 environment-gated skip), and a diff against the Phase 27 (v1.10) version of this document.
> **Status of this document**: this is the single source of truth. Earlier drafts (`JARVIS-AI-OS_Master_Prompt.md`, `JARVIS-AI-OS_MyDesign.md`, `JARVIS-AI-OS_Polyglot_Flawless.md`) are superseded and should be deleted from the repo.
> **Core rule**: no single component failing should take down the whole system, and no single bad model output should be able to cause irreversible harm.

---

## 0. Lessons Learned — Rules Enforced From Commit #1

Every rule here comes from a real failure in a prior 300-file, 11-phase build of this same project. None of these are hypothetical.

1. **Tests are a gate, not a backlog.** Nothing merges if it breaks an existing test. Refactoring a method signature means updating the tests that depend on it in the same commit, not a separate ticket.
2. **Never fail silently.** Every tool call either succeeds with real data or raises a typed, logged exception. An empty result and a failure must never look the same to the caller. `return []` on failure is a §0.2 violation; `return []` because the store is genuinely empty with a docstring that says so is not.
3. **Use real APIs, never scrape.** If an official API with a key exists, use it from day one. Scraping is a maintenance liability that fails unpredictably and returns empty results silently — the worst possible failure mode for a tool. The motivating bug: a prior build scraped DuckDuckGo HTML, got bot-detected, returned `{"results": []}` with no error, and the LLM looked "dumb" with no visible cause for weeks.
4. **No god-files.** Split by responsibility before a file becomes unreadable, not after — judged by whether a file still has one clear job, not by a fixed line count. The prior build had a 6,800-line `main.py` and a 5,221-line `server.py` that were effectively unreviewable.
5. **No dead code in the working tree.** Git history is the archive. The `reference/` folder is a temporary staging area with a per-phase deletion rule (§14), not a permanent second copy. Nothing stays there past the phase that was supposed to consume it.
6. **MCP from commit one, never retrofitted.** Every external tool call goes through the MCP gateway (§4) from the first line of code that touches an external resource. Migrating a custom tool registry to MCP after 300 files is a large, risky, slow job.
7. **Sandboxing, secrets, and audit logging ship before the capability they protect.** The prior build had a `security_future/` folder explicitly marked "scaffolded, not implemented" while agents with live filesystem/terminal access were already running. If an agent can cause real-world harm, its sandbox must exist and be tested before the agent does.
8. **Add a second language only when profiling demands it.** Rust entered this codebase because profiling showed a specific CPU-bound inner loop in BM25 scoring at realistic RAG scale (~5,000–20,000 documents). Not before. The rule: show the profiling result in the crate's doc comment before merging any new native extension.
9. **Defer infrastructure complexity until the trigger is real.** The device/backend split (§3) is designed into this spec because it's the right shape for multi-device or multi-user use. Do not stand it up for a single-user, single-machine prototype — add it the day an actual second device exists. Same for distributed databases, task queues, and secrets managers: right-sized tooling for the actual problem, not the imagined future one.
10. **Every rendered UI surface must show live state.** A dashboard that renders stale or cached state is a §0.2 violation in the UI layer. Every page render re-reads from the live component objects directly.
11. **`pyproject.toml` description and version must stay current.** A stale "Phase 0 skeleton" label on a Phase 8 codebase is a small thing that adds up to "nobody trusts any of the metadata." Update it at every phase boundary. **Currently compliant** — bumped to `0.12.0` / Phase 12 description in the same commit as this reconciliation.
12. **A new persistence subsystem earns its place by reusing what's already bulletproof, not by inventing a new one.** Phase 12's `MemoryStore` and `SkillsRegistry` are built entirely out of already-tested Phase 3 primitives (`LocalVectorStore`, `BM25Index`, `reciprocal_rank_fusion`) rather than a new database or file format — see §20. Reaching for a new persistence technology (SQLite, a real vector DB, etc.) before profiling/scale evidence demands it would itself be a §0.8-style violation of "don't add things speculatively."

---

## 1. Vision

JARVIS-AI-OS is a real, single-process AI operating system layer running on Linux: a purpose-built eventbus and supervisor, seven task-scoped agents, a hybrid model layer (cloud-preferred, local-fallback), and every external capability behind MCP-gated, permission-brokered tool servers.

**Language split (earned, not speculative):**
- **Python** — orchestration, agents, RAG pipeline, model routing, speech, all MCP servers except shell/filesystem. This is where the AI ecosystem actually lives: model SDKs, embeddings, Playwright, provider APIs are mature in Python first.
- **Rust** — BM25 scoring hot-path only, proven by profiling (see `rust/hotpath/src/lib.rs` doc comment, 169 lines). Nothing else is in Rust yet; every future addition requires its own profiling evidence per §0.8.
- **HTML/CSS/JS** (stdlib `http.server`, no framework) — the local control-center dashboard (§11), single-user, no web framework needed.

**Inference strategy — hybrid by default:**
Cloud/API models preferred for quality and speed. Local models (Ollama-served) as fallback for offline use, latency-sensitive paths, and privacy-sensitive tasks. The system must run in a fully degraded offline mode; local is never a hard dependency and never the default when cloud is available.

**What this is not (yet):**
A distributed system. A multi-device backend. A mobile app. A C++ codebase. These may follow, each triggered by a specific real condition (§3.2, §0.8, §0.9), not added speculatively.

---

## 2. Repository Layout

```
jarvis/
├── jarvis/                     # Python package
│   ├── agents/                 # Seven agents (§7)
│   ├── boot/                   # Bootstrap, service registry, init/supervisor
│   ├── config/                 # Settings, typed config objects
│   ├── kernel/event_bus/       # Async eventbus backbone
│   ├── lam/                    # Low-level desktop/browser action primitives
│   ├── mcp/
│   │   ├── gateway/            # MCPGateway — single enforcement point (§4)
│   │   └── servers/            # One server per domain (§4.1)
│   ├── memory/                  # Phase 12 — MemoryStore + SkillsRegistry (§20),
│   │   │                          built on Phase 3's RAG primitives, not new tech
│   ├── models/                 # LLM/SLM providers and router (§6)
│   ├── rag/                    # Hybrid retrieval pipeline (§8)
│   │   └── mlm/                # Embedding providers
│   ├── resilience/             # Circuit breaker, rate limiter (§10)
│   ├── security/                # Permission broker, kill switch,
│   │   │                          confirmation queue, input indicator (§9)
│   ├── speech/                  # STT/TTS providers and routers (§12)
│   ├── tests/                   # One test file per phase (§13/§16) — 322 tests, all green
│   ├── ui/                      # Local dashboard — server.py + dashboard.py (§11)
│   └── vision/                  # VLM, SAM, LCM providers and routers (§13)
├── rust/hotpath/                 # BM25 native extension (§0.8, §8.3)
└── pyproject.toml                 # Single source of deps and tool config — current (§0.11)
```

**File-size rule (§0.4) — verified compliant.** Every production file still has one clear responsibility. Confirmed by direct measurement across `jarvis/` (excluding `tests/`): the current largest is `mcp/servers/shell_server.py` at 278 lines, followed by `memory/skills.py` (258) and `rag/sparse_retriever.py` (208) — none showing signs of god-file sprawl.

---

## 3. System Topology (Current and Future)

### 3.1 Current — Single-Process Modular Service
One Python process, supervised by systemd (or a lightweight equivalent), with hard module boundaries enforced by "agents don't import each other's internals; everything goes through the eventbus or the MCP gateway." Every component that can cause real-world harm (shell execution, input injection) runs in its own sandboxed subprocess — not a separate deployable service, but a real OS-level trust boundary.

### 3.2 Future — Triggered by Real Conditions Only
| Trigger | Addition | Current status |
|---|---|---|
| A real second device exists and needs to share state | Backend service: API gateway, Postgres, Redis, sync service (§3.3) | Not triggered — correctly deferred. No second device exists. |
| Profiling proves a specific Python hot-path is CPU-bound | Rust native extension for that specific path only, with evidence in the crate doc comment | **Triggered and shipped** — BM25 rescoring, see §8.4/§16 Phase 10. |
| A second user | Auth layer, per-user isolation, secrets manager | Not triggered — correctly deferred. |

### 3.3 Backend Design (For When Triggered)
When the trigger fires, the backend adds: API gateway (REST + WebSocket/gRPC), Redis for session state, Postgres for durable history/config/audit log, S3-compatible object storage for model/document snapshots, task queue (Celery/Redis Streams) for async agent work. Secrets vault (OS keychain for single-user; HashiCorp Vault or cloud KMS when multi-user). The MCP gateway moves to the backend; every device talks through it. Device retains local models, eventbus, and hardware-facing agents for offline capability.

---

## 4. MCP Integration Layer

Every external tool call from every agent goes through the `MCPGateway`, which authenticates the agent's session, checks the `PermissionBroker` (§9.1), logs the call to the audit trail (§9.5), and forwards to the correct MCP server. Agents never make direct API calls embedded in their own code — the gateway is the single enforcement point.

### 4.1 MCP Servers

| Server | Domain | Backed by | Notes | Build status |
|---|---|---|---|---|
| `FilesystemMCPServer` | `filesystem` | stdlib `pathlib` | Path-scoped read/write/delete; symlink-resolved scope check | ✅ Built (`filesystem_server.py`) |
| `ShellMCPServer` | `shell` | `subprocess` + Linux namespaces | Four independent sandbox layers (§9.2); highest-risk component | ✅ Built (`shell_server.py`, 278 lines) |
| `SearchMCPServer` | `search` | Brave Search API | Real API key required; raises `SearchAuthError` not `[]` on missing key (§0.2, §0.3) | ✅ Built (`search_server.py`) |
| `AutomationMCPServer` | `automation` + `browser` | Platform accessibility APIs + input injection, Playwright | **Reconciliation note:** built as one server, not two. `browser.*` actions (navigate/click/read/screenshot/close) and `input.*` actions (acquire/release/move/click/keypress) live together in `automation_server.py`, deliberately grouped because §9.2 treats "LAM / Vision-Automation Agent" as a single risk category with one mitigation set (disposable sessions, explicit per-session grant, visible indicator, kill switch) rather than two. The originally-spec'd standalone `BrowserMCPServer` was not built separately; this table is updated to match the shipped design rather than the other way around. | ✅ Built, consolidated |
| `EmailMCPServer` | `email` | Gmail API | Draft-then-confirm before any send (§9.2.3) | ✅ Built (`email_server.py`, Gmail `drafts`/`drafts.send`/`messages.send`) |
| `MessagingMCPServer` | `messaging` | Slack (`chat.postMessage`) | One connector per platform behind a common `send/read/list` schema. Currently one platform (Slack) is wired; WhatsApp/Telegram connectors are additive work behind the same schema, not a redesign. | ✅ Built (`messaging_server.py`), Slack only |
| `CalendarMCPServer` | `calendar` | Google Calendar API / CalDAV | — | ⛔ **Deliberately not built.** `agents/communication.py` documents the deferral explicitly: no scope is declared for a server that doesn't exist, mirroring how Browser MCP was deferred out of `research.py` until Phase 7. Build when a real need for calendar actions surfaces; until then, an attempted calendar call raises a loud `ToolExecutionError`, never a silent no-op. |

**Adding a new MCP server:** write the server module (implementing `MCPServer` protocol), register it in `MCPGateway`, add contract tests (in-scope success + out-of-scope rejection + forced-failure producing a visible error), update `MCP_SERVERS.md`. Do not modify any agent's code — the agent calls the domain by name, the gateway routes it.

---

## 5. Model Classes

| Class | Role | Provider strategy |
|---|---|---|
| **LLM** | Reasoning, conversation, planning, coding | Cloud-preferred (fast tier + strong-reasoning tier); local Ollama-served model as fallback |
| **Router (MoE)** | Classifies intent, picks agent/model/tool | Cheap on-device SLM classifier for trivial-vs-not triage before escalating |
| **VLM** | Screen understanding, OCR, image analysis | Cloud-preferred; local fallback |
| **SAM** | Precise UI-element selection from screenshots; image editing | Distinct from VLM's general understanding |
| **SLM** | Fast, trivial commands; always warm; on-device only | Never wakes the LLM for simple intents; no cloud tier at all, by design |
| **MLM** | Embeddings + classification for RAG | Non-interactive; feeds §8 only |
| **LCM** | Image generation | Optional; lowest-priority module |

**Reference file:** keep `MODEL_CLASSES.md` in the repo root as the single source of truth for these names. The prior build had a naming collision between "SAM (Small language model)" and "SAM (Segment Anything Model)" — the table above is the canonical resolution.

---

## 6. Model Routing

Two-tier: a cheap on-device SLM classifier fires first and handles trivial intents locally (sub-second, no cloud call). Anything escalated goes through the full MoE router, which has visibility into circuit-breaker state, provider cost, and latency. Every routing decision is logged. Killing the network mid-session must fall back to local model rather than hang — this is a tested requirement (§16 Phase 3/4 Definition of Done), not an assumption. Verified: `test_phase3_model_router.py` and the STT/TTS network-down fallback tests both pass.

---

## 7. Agent Layer — Seven Agents

Each agent is a task-scoped worker. MCP scopes are declared at construction and granted by the permission broker — never inherited implicitly, never expandable by the agent itself. All seven are built and tested.

| # | Agent | Job | MCP servers | File |
|---|---|---|---|---|
| 1 | **Planner/Orchestrator** | Decomposes requests, delegates, merges results | None — pure delegation | `agents/planner.py` |
| 2 | **Coding Agent** | Writes, debugs, tests, refactors code | Shell MCP (sandboxed), Filesystem MCP (project-scoped) | `agents/coding.py` |
| 3 | **Research Agent** | Web research, synthesis, fact-checking | Search MCP, Automation MCP (`browser.*`) | `agents/research.py` |
| 4 | **Analysis Agent** | Document/data/spreadsheet reasoning | Filesystem MCP (read-only scope), RAG | `agents/analysis.py` |
| 5 | **Communication Agent** | Email, messaging (calendar deferred, §4.1) | Email MCP, Messaging MCP | `agents/communication.py` |
| 6 | **Vision/Automation Agent** | Screen understanding, OCR, desktop automation | Automation MCP (`browser.*` + `input.*`), Filesystem MCP | `agents/vision_automation.py` |
| 7 | **Fast-Response Agent** | Trivial commands, instant responses | None — device-local SLM only | `agents/fast_response.py` |

**Communication Agent rule (§0.2, §9.2.3):** any action that sends to a real recipient goes through the `ConfirmationQueue` (§11.2) first. Auto-send is only possible when a recipient is *both* already-known (confirmed at least once before) *and* on a user-configured allowlist. New-recipient sends always require confirmation regardless of the allowlist — allowlist membership alone is never sufficient.

**Memory/Skills (Phase 12, §20):** every agent above optionally carries a `memory: MemoryStore | None` and `skills: SkillsRegistry | None` on the shared `Agent` base class. Neither is MCP-gated — they're in-process backends the agent holds directly, exactly like the Analysis Agent's `RAGPipeline` (row 4) — but unlike RAG, which is per-agent, `MemoryStore`/`SkillsRegistry` instances are meant to be shared across agents at wiring time so a fact one agent remembers is recallable by another. Calling `agent.remember()`/`agent.find_skill()` on an agent with none configured raises loudly rather than silently no-opping (§0.2).

---

## 8. RAG Pipeline — Bulletproof Requirements

### 8.1 Hybrid retrieval
Dense (MLM embeddings via `VectorStore`) + sparse (BM25 via `BM25Index`) combined, not embedding-only. Pure dense search silently fails on exact names, IDs, error codes, and short tokens.

### 8.2 Retrieval pipeline order
1. Sparse + dense retrieval in parallel
2. Score fusion (Reciprocal Rank Fusion or weighted sum)
3. Reranking pass (cross-encoder or small LLM) before anything enters the main LLM's context
4. Content-aware chunking at ingest time: code chunks at function boundaries, prose chunks at paragraph boundaries, table rows as TABLE chunks — never fixed-size-only

### 8.3 `return []` vs failure — the §0.2 line
`BM25Index.search()` and `Chunker.chunk()` returning `[]` is legitimate when: the store has zero documents, the query has no tokens, or no document shares any query term. These are genuine zero-result conditions documented in the relevant docstrings. `[]` on an unexpected exception is always a §0.2 violation — every exception path in these modules must propagate, not be swallowed into an empty list.

### 8.4 Rust hot-path (BM25 rescoring)
`rust/hotpath/src/lib.rs` (169 lines) contains the compiled BM25 rescoring loop, moved there after profiling showed ~91ms/query at realistic scale even after Python-level candidate-narrowing optimisations. `_hotpath_bridge.py` falls back to the pure-Python scorer whenever the extension isn't built or raises at runtime — the native path is a speed optimisation, not a correctness change, and `test_phase10_hotpath.py::test_search_results_unchanged_by_the_optimization` (passing) pins that ranking equivalence.

### 8.5 Resilience
Local vector store as primary; periodic snapshots to object storage (§3.3 or local backup). Vector store unavailable → degrade to keyword search, never fail outright. TTL/versioning on embedded documents so stale data doesn't silently outrank current data.

---

## 9. Security Model

### 9.1 Permission Broker — the single enforcement point
Every MCP tool call from every agent passes through `PermissionBroker.enforce()` before the server executes it. Scopes are typed `Scope(domain, action, resource)` objects, not strings. Path-scope matching uses `Path.resolve()` so symlinks cannot escape a granted directory. Denials are a `PermissionDenied` exception — never a silent no-op. Verified: `test_gateway_rejects_out_of_scope_tool_call` passes.

### 9.2 Highest-risk components, ranked with specific mitigations

**1. Shell/Terminal MCP Server** — four independent sandbox layers, all tested (`test_phase6_shell_sandbox.py`, 16 tests):
- No shell interpreter: commands are `shlex.split` and `exec`'d directly (`shell=False`). `;`, `&&`, `|`, `$()`, backticks are inert text.
- Allowlist of permitted binaries (`git`, `python3`, `pytest`, `cargo`, `go`, etc.). Shell interpreters (`bash`/`sh`/`zsh`), privilege escalation (`sudo`/`su`), and raw network clients (`curl`/`wget`/`nc`/`ssh`) are never on it.
- Filesystem scope: working directory resolved and confirmed inside the project root using the same `resolve()`-then-`in-parents` logic as `FilesystemMCPServer`.
- Network namespace isolation (`unshare -n`) + rlimits (CPU time, address space, process count) applied in the child before exec. If `unshare` itself is unavailable, raises `SandboxUnavailableError` — silently running the command unsandboxed is never an acceptable fallback (§0.2).

**2. Automation MCP Server (input injection):** all mitigations tested first, before the agent that uses them existed (`test_phase7_automation_sandbox.py`, 16 tests, per §0.7):
- Disposable sessions: every `browser`/`input` `resource` gets its own fresh backend instance, discarded on close, never reused.
- Requires an explicit per-session grant through the permission broker (`InputControlCenter.acquire`) — a scope grant alone never suffices to move a mouse.
- `InputControlIndicator` maintains an active session record with a live HTML render — the §11 dashboard shows this as a persistent visual indicator whenever any agent has input control.
- `KillSwitch.trip()` immediately blocks the very next injection call regardless of what scope the broker has granted. Trip is never auto-reset; only an explicit `KillSwitch.reset()` clears it. Every subsequent `input.*` call re-checks the kill switch and session liveness, not just once at acquire time.

**3. Communication Agent:** (`test_phase8_confirmation_queue.py`, `test_phase8_agent.py`, passing)
- Every send-type action is enqueued in `ConfirmationQueue` with status `pending`.
- `ConfirmationQueue.approve()` and `.reject()` are terminal — a resolved action cannot be re-resolved (raises `ConfirmationAlreadyResolvedError`). This prevents double-sends.
- Rate limit on sends: circuit breaker wraps every provider call; a separate `RateLimiter` (`resilience/rate_limiter.py`) caps sends per rolling 60-second window at the MCP server itself, so the cap holds even for confirmed sends. Drafting is exempt, since nothing has left the system yet.
- New-recipient sends always require confirmation, overriding any allowlist.

### 9.3 Data protection
Encryption at rest for any sensitive store; TLS for all external API calls. Credentials in the OS keychain (`keyring`), never in `.env` files committed to the repo. `.env` in `.gitignore` from commit #1.

### 9.4 Network exposure
For single-machine use: no network-exposed surface beyond `localhost`. The §11 control-center dashboard binds to `127.0.0.1` only and is not internet-reachable — verified by `test_phase11_ui.py`. When §3.3's backend exists: the API gateway is the only externally-reachable component; MCP servers and model-serving layer are not directly internet-exposed; inter-service traffic uses mTLS.

### 9.5 Audit log
Every permission grant, denial, MCP tool call, routing decision, and agent action is appended to a structured (JSON lines) append-only log. Currently in-memory (`PermissionBroker.audit_log()`, `MCPGateway.call_log()`) and surfaced read-only in the §11 dashboard. When §3.3's backend exists, this moves to Postgres for durability. A log that's only in memory on a process that can crash is better than no log; it's not better than a durable one — migrate it when the backend trigger fires.

---

## 10. Resilience

### 10.1 Circuit breaker + retry
Every external API call (LLM, STT/TTS, search, email) is wrapped in `call_with_retry()` with a `CircuitBreaker`. States: `CLOSED` (normal) → `OPEN` (failing, calls rejected immediately without being attempted) → `HALF_OPEN` (probing). On breaker trip: fall back to local model / cached response / explicit `CircuitOpenError` — never hang, never return a placeholder that looks like success.

### 10.2 Rate limiter
Per-provider and per-agent rate limits enforced in `resilience/rate_limiter.py`. The Communication Agent's send path has its own limiter independent of the circuit breaker.

### 10.3 Crash recovery
All AI services run as supervised systemd units. Supervisor restarts them on crash with in-flight state preserved where possible (session state in Redis when §3.3 is live; best-effort recovery from the eventbus replay log in single-machine mode). Verified: `test_phase0_skeleton.py` demonstrates supervisor crash-recovery via an automated test, satisfying the Phase 0 Definition of Done.

### 10.4 Graceful degradation chain
Cloud LLM unavailable → local Ollama model. Vector store unavailable → keyword search. STT cloud unavailable → local Whisper. TTS cloud unavailable → Kokoro-ONNX. Search API unavailable (circuit open) → explicit error surfaced to the user, not a silent retry that hangs. None of these degradations should be silent.

---

## 11. UI / Control Center

A stdlib-only local HTTP server (`jarvis/ui/server.py`, 154 lines + `jarvis/ui/dashboard.py`, 187 lines) binding to `127.0.0.1:PORT` (port assigned at startup). No web framework. No external JS dependencies.

### 11.1 What it shows (live, never cached)
Every page render re-reads from the live component objects directly — `ConfirmationQueue`, `InputControlIndicator`, `KillSwitch`, `PermissionBroker`, `MCPGateway`. A stale render is a §0.2 violation in the UI layer. Verified: every mutating POST re-renders from live state per `test_phase11_ui.py`.

### 11.2 What a human can actually do from it
- **Approve or reject** a pending Communication Agent action (POST `/confirmations/{id}/approve` or `/reject`)
- **Trip or reset** the kill switch (POST `/kill-switch/trip` or `/reset`)
- **See the input-control indicator** — which agent (if any) currently holds input control, and since when
- **Read the audit log** — permission grants/denials and MCP tool call history in reverse-chronological order

### 11.3 What it is not
Not the "primary interface" to JARVIS. Voice (§12) is the primary interface for active use; the control center is the safety surface — the thing a human can always reach to see what's happening and intervene. These are distinct jobs and must stay in distinct components.

---

## 12. Speech Pipeline

- **STT**: Groq Whisper primary (cloud, lowest latency), local Whisper fallback (full offline mode). Both paths have passing tests (`test_phase4_stt.py`, 14 tests) — no "it should work" untested path.
- **TTS**: cloud voice provider primary, Kokoro-ONNX fallback (fully on-device, ONNX runtime, no cloud). Both paths tested (`test_phase4_tts.py`, 14 tests), including a 200-with-empty-body check per §0.2.
- Both routers sit behind the eventbus as OS-level audio services. Any agent or system component routes speech through them — no direct provider calls embedded in agent code.

---

## 13. Vision Pipeline

- **VLM router**: cloud-preferred, local fallback (`test_phase5_vlm.py`, 17 tests). A 200-with-empty-text response is treated as a failure (§0.2) — no real image ever legitimately produces an empty description.
- **SAM router**: Segment Anything Model for precise UI-element selection, cloud-preferred with local fallback (`test_phase5_sam.py`, 17 tests). A 200-with-empty-regions response is a legitimate result, not a failure — "nothing segmentable" is a genuine answer.
- **LCM router**: image generation, optional, lowest-priority module, cloud-preferred with local fallback that always returns a valid decodable image, never zero bytes.

---

## 14. Reference Folder — Phase-by-Phase Deletion Rule (Resolved)

`jarvis/reference/` contained material from the prior build, never imported by anything in `jarvis/`. It was a temporary staging area per §0.5.

**Resolved as of this snapshot.** The v1.1 review of this document flagged all four subfolders (`security_legacy/`, `prompts/agent_prompts.py`, `event_bus_legacy/`, `boot_legacy/`) as still present despite every phase responsible for consuming them being complete. Direct inspection of this snapshot confirms `jarvis/reference/` no longer exists in the working tree at all, and no `[tool.ruff]` exclusion for it remains in `pyproject.toml`. This section is kept (rather than deleted) purely as the historical record of the §0.5 rule it exists to enforce — nothing currently in the repo needs it acted on.

---

## 15. Testing Pyramid

### 15.1 Five layers — skipping one leaves a specific gap
1. **Unit** (`pytest`, `pytest-asyncio`) — per function, every module, run on every save via watch mode or pre-commit hook.
2. **Contract** — per MCP server: in-scope success + out-of-scope rejection (`PermissionDenied`) + forced upstream failure producing a visible typed exception (never `[]` or `None`). This layer is the Phase 1 and Phase 2 Definitions of Done.
3. **Property-based** (`hypothesis`) — permission broker scope-matching and filesystem server path-scoping logic. These are exactly the places where handwritten test cases miss the one edge case a fuzzer's random input will eventually find (a `../` traversal, a Unicode normalisation bypass).
4. **Integration** — full agent flow: intent → routing → agent → MCP call → result. Tests the seams between components, not just individual components.
5. **Chaos/fault-injection** — kill the network mid-LLM-call and assert local fallback, not a hang. Kill the browser process mid-automation and assert a visible error. Corrupt an audit-log write and assert detection.

### 15.2 CI requirements (enforced, not aspirational)
- Full test suite green before any merge. **Verified in this review: `pytest jarvis/tests` → 291 passed, 0 failed.**
- `ruff` (linting + formatting), `mypy --strict` (type checking) both green.
- `pip-audit` for Python dependency vulnerabilities; `cargo audit` for Rust.
- File-size check: no fixed line-count CI gate; god-files are caught by code review per §0.4 (does the file still have one clear job?). **Verified: current max is 278 lines, with no file showing signs of god-file sprawl.**
- `reference/` import check: retained as a permanent CI guard against ever reintroducing a staging/legacy folder that isn't imported (§0.5) — currently a no-op since `jarvis/reference/` doesn't exist in this snapshot (§14).

---

## 16. Build Phases — With Definitions of Done

Every phase has a Definition of Done. The next phase does not start until it is met. This is the mechanism that makes §0's rules enforceable instead of aspirational. **All statuses below reconciled directly against the shipped test suite (291/291 passing) rather than assumed.**

**Phase 0 — Skeleton** ✅
App skeleton: config, logging, eventbus, init/supervisor, boot/service registry. CI wired from commit #1.
*Done when*: crash-recovery of the supervisor is demonstrated by a test, not a manual check. CI green. — **Met.**

**Phase 1 — MCP Gateway + Permission Broker + Filesystem MCP** ✅
*Done when*: automated test proves an out-of-scope filesystem call raises `PermissionDenied`, and the denial appears in the audit log. Contract tests (in-scope / out-of-scope / forced failure) all pass. — **Met.**

**Phase 2 — Search MCP (real API)** ✅
*Done when*: missing-key / bad-key / network-down tests all raise typed errors, never an empty list. No scraping code path exists. — **Met**, plus a circuit-breaker-trips-after-3-failures test beyond spec.

**Phase 3 — LLM Hybrid Routing + RAG** ✅
*Done when*: killing network mid-session demonstrably falls back to local model and this is a passing test. Hybrid retrieval (dense + sparse + rerank) pipeline has integration tests. — **Met** (`test_phase3_model_router.py`, `test_phase3_rag.py`).

**Phase 4 — STT/TTS with Offline Fallback** ✅
*Done when*: both cloud and local paths have passing tests. A chaos test killing the cloud provider mid-utterance asserts local fallback, not a hang. — **Met** (`test_phase4_stt.py`, `test_phase4_tts.py`, 14 tests each).

**Phase 5 — VLM + SAM** ✅
*Done when*: screen-understanding integration test passes end-to-end through the VLM router. — **Met** (`test_phase5_vlm.py`, `test_phase5_sam.py`, 17 tests each).

**Phase 6 — Planner + Coding + Research + Analysis Agents** ✅
*Done when*: sandbox escape attempts in `test_phase6_shell_sandbox.py` all fail (denied before exec). `reference/security_legacy/` deleted per §14. — **Met** (sandbox tests: 16/16 passing; `reference/security_legacy/` deletion confirmed — see §14).

**Phase 7 — Vision/Automation Agent (desktop control)** ✅
*Done when*: `InputControlIndicator` and `KillSwitch` integration tests pass; a chaos test trips the kill switch mid-automation and asserts the very next injection call is blocked. `reference/prompts/` and `reference/event_bus_legacy/` deleted per §14. — **Met** (sandbox/indicator/kill-switch tests: 16 + 6 passing; `reference/prompts/` and `reference/event_bus_legacy/` deletion confirmed — see §14).

**Phase 8 — Communication Agent** ✅
*Done when*: `ConfirmationQueue` end-to-end test passes (enqueue → dashboard render → approve → send). Rate-limit test passes. New-recipient send without confirmation always raises. `reference/boot_legacy/` deleted per §14. — **Met** (all functional tests: 45 tests across 4 files; `reference/boot_legacy/` deletion confirmed, `reference/` is now empty and no longer exists in the working tree — see §14).

**Phase 9 — Fast-Response Agent + LCM + MLM Polish** ✅
*Done when*: SLM trivial-intent routing, LCM image generation, and MLM embed/classify all have passing tests with real cloud+local paths. — **Met** (65 tests across 5 files: SLM, LCM, MLM, MLM adapter, Fast-Response agent).

**Phase 10 — Rust BM25 Hot-Path** 🟨 partially triggered, as designed
*Done when*: `test_phase10_hotpath.py::test_search_results_unchanged_by_the_optimization` passes (ranking equivalence). `_hotpath_bridge.py` fallback to pure-Python confirmed by a test that builds without the native extension. — **Rust half met.** The device/backend-split half of this phase is correctly *not* started — no second device exists, so §0.9/§3.2 says don't build it. This is the intended state, not an outstanding gap.

**Phase 11 — UI Control Center** ✅
*Done when*: `test_phase11_ui.py` passes. Every mutating POST re-renders from live state. Dashboard binds `127.0.0.1` only. — **Met.**

**Phase 12 — Memory & Skills Persistence Layer** ✅ (new in this reconciliation)
*Done when*: `MemoryStore` hybrid recall (dense+sparse+RRF) has passing tests including exact-keyword recall, TTL expiry, `forget()`, and corruption-safe snapshot/backup/typed-error persistence; `SkillsRegistry` versioning has passing tests proving `refine()` never mutates an existing version's content, always forks a new head, and rejects forking a non-head version. — **Met** (`test_phase12_memory.py`, `test_phase12_skills.py`, `test_phase12_agent_integration.py`, `test_phase12_dashboard.py`, `test_phase12_vector_store_extensions.py` — 31 new tests, 322/322 total passing). See §20 for full design.

**Phase 19 — Production Readiness & Wiring** ✅ (new in this reconciliation; run out-of-band, ahead of the queued Phases 13–18 — see §22)
*Done when*: a real `python -m jarvis run` boots config→security→MCP gateway→model router→memory/skills→observability→UI into one process, answers a conversation turn, and shuts down cleanly with state snapshotted — proven by an actual end-to-end smoke test, not just unit tests of each piece in isolation. — **Met** (`test_phase13_*.py` — see §22 for the full gap list and design).

**Triggered phases (real condition required):**
- **Backend split** (§3.3): triggered by a real second device, not a plan for one. Not yet triggered.
- **Additional Rust extensions**: triggered by profiling evidence in the new crate's doc comment. Not yet triggered.
- **Auth / multi-user**: triggered by a second user. Not yet triggered.
- **Calendar MCP** (§4.1): triggered by a real calendar-action need. Not yet triggered.
- **Documents/Notes/Tasks/Calendar, Deep-Research report pipeline, Model Cookbook, Image gallery, Docker packaging, Primary UI surface decision**: queued as Phases 13–18. See §21 for the full list with Definitions of Done and suggested build order.

---

## 17. Configuration & Secrets

- **Config**: `jarvis/config/settings.py` is the single source of truth for non-secret configuration. No config duplication across modules.
- **Secrets**: OS keychain (`keyring`) for single-user use. API keys (`JARVIS_SEARCH_API_KEY`, `JARVIS_GMAIL_OAUTH_TOKEN`, `JARVIS_SLACK_BOT_TOKEN`, `JARVIS_VLM_API_KEY`, `JARVIS_SAM_API_KEY`, `JARVIS_LCM_API_KEY`, etc.) loaded from the keychain or environment at startup — never from committed files.
- **`.gitignore`**: `.env`, `*.key`, `*.pem`, `*.json` (for any service-account files) committed from day one.
- **`pyproject.toml`**: lockfile pinned and committed. No unpinned `latest` dependencies. No `ruff` path exclusions remain — `jarvis/reference/` no longer exists in this snapshot (§14).

---

## 18. Reference Files to Keep in Repo Root

| File | Purpose |
|---|---|
| `MODEL_CLASSES.md` | Canonical table of model classes (§5) with naming decisions |
| `MCP_SERVERS.md` | Registry of all MCP server domains, their backing providers, and scope schemas |
| `MASTER_PROMPT.md` | This document |

Everything else that's documentation belongs in `docs/` or inline in code. No loose markdown files accumulating at the repo root.

---

## 19. Reconciliation Notes (This Review)

This section records exactly what was checked against the live codebase and what was found, so the next person doesn't have to re-derive it.

**Method:** extracted the full `jarvis-ai-os-v2_11-phase11-complete.zip`, ran `pytest jarvis/tests` end-to-end, measured every production file's line count, grepped for `reference/` imports and for `browser`/`calendar` usage, and read `README.md`'s own phase-by-phase log against the master prompt's claims.

**19.1 — `pyproject.toml` metadata is stale (§0.11 violation).**
Current state: `version = "0.1.0"`, `description = "JARVIS-AI-OS - Phase 0 skeleton"`. The codebase is actually at Phase 11 with 291 passing tests. This is the exact failure mode §0.11 warns about. **Action:** bump to a version reflecting Phase 11 completion (e.g. `0.11.0`) and update the description (e.g. `"JARVIS-AI-OS - Phase 11: seven agents, MCP gateway, hybrid RAG, speech/vision pipelines, UI control center"`) in the same commit that closes out §14's `reference/` cleanup.

**19.2 — `reference/` was never emptied (§0.5/§14 violation).**
All four subfolders (`security_legacy/`, `prompts/`, `event_bus_legacy/`, `boot_legacy/`) are still present despite every phase responsible for consuming and deleting them (6, 7, 7, 8 respectively) being complete. No file under `jarvis/` imports from `jarvis/reference/` (verified by grep), so this is inert dead weight, not a correctness bug — but it's precisely the "might need it later" pattern §0.5 exists to prevent. **Action:** delete `jarvis/reference/` entirely and drop the ruff exclusion for it.

**19.3 — MCP server table (§4.1) didn't match the shipped design.**
The original draft listed a standalone `BrowserMCPServer`. The actual build consolidated browser actions into `AutomationMCPServer` alongside input-injection actions, with an explicit design rationale in the module docstring (both are the same §9.2 risk category). This document now reflects the shipped design. `CalendarMCPServer` was never built; `agents/communication.py` documents this as a deliberate, reasoned deferral (§3.2-style: no real trigger yet), not an oversight.

**19.4 — Phase checkmarks (§16) were incomplete in the prior draft.**
The version of this document uploaded for review only marked Phases 0, 1, 2, 10, and 11 as done, leaving 3–9 unmarked despite a full, passing, documented implementation of each (confirmed via `pytest`, 291/291 green, and the corresponding `test_phaseN_*.py` files). All phase statuses in §16 are now reconciled to the actual test evidence.

**19.5 — Everything else checked out clean.** File-size rule: compliant (max 278 lines). No-scraping rule: compliant (real APIs — Brave Search, Gmail, Slack — with typed auth-error exceptions, not empty-list failures). Sandbox-before-capability rule (§0.7): compliant — both the shell sandbox (Phase 6) and the automation sandbox (Phase 7) were built and tested before the agents that use them were exercised. Dashboard network exposure: compliant, binds `127.0.0.1` only.

**19.6 — Phase 12 added: Memory & Skills persistence layer (this reconciliation).** Following a comparison against another self-hosted AI workspace's persistent-memory and self-evolving-skills features, this document and the codebase were extended with `jarvis/memory/` (`MemoryStore`, `SkillsRegistry`), optional `memory`/`skills` fields on the `Agent` base class, and an optional read-only dashboard section (§11). Deliberately built by composing already-bulletproofed Phase 3 primitives (`LocalVectorStore`, `BM25Index`, RRF fusion) rather than introducing a new persistence technology, per the new rule §0.12. 31 new tests added, all passing (322/322 total). `LocalVectorStore` gained two small, backward-compatible methods (`delete()`, `records()`) to support this — verified no existing test broke. The `reference/`-folder cleanup flagged in §19.2 of the prior (v1.1) review is now confirmed resolved (§14): the folder does not exist in this snapshot.

**19.7 — Feature-parity comparison explicitly queued, not silently dropped.** The same comparison surfaced several other features (a document editor, notes/tasks/calendar, an image gallery, a "deep research" report-generation pipeline, and a hardware-aware model-recommendation "cookbook") plus packaging (Docker) and a richer UI. None of these were built in this pass. They are recorded as explicit, numbered, phase-gated queue items (Phases 13–18, §21) with their own Definitions of Done, rather than left as an unstated gap the way §0.10 warns against for the UI layer — the difference between "queued" and "forgotten" is that this document now says so, in the same format as every phase before it.

---

## 20. Memory & Skills Persistence Layer (Phase 12)

### 20.1 Why this, and why now
Reviewed against another self-hosted AI workspace (Odysseus, by PewDiePie/`pewdiepie-archdaemon`): its two features worth taking seriously were persistent cross-session memory and self-evolving "Skills." Its documents/notes/calendar/image-gallery/theme surface was judged consumer-app polish, not architecture, and is intentionally *not* copied here — see §21 for why "everything advanced and bulletproof" means being selective, not exhaustive.

### 20.2 `MemoryStore` (`jarvis/memory/store.py`)
- **Not a new persistence technology.** Composed entirely from Phase 3's already-bulletproofed `LocalVectorStore` (dense, corruption-safe primary+backup snapshotting, TTL) and `BM25Index` (sparse, exact-token), fused with the same `reciprocal_rank_fusion` RAG already uses. §0.12's rule: earn a new subsystem by reuse before inventing one.
- **API**: `remember(text, kind=, source=, ttl_s=, metadata=)`, `recall(query, kind=None, top_k=5)`, `forget(record_id)` (raises `MemoryRecordNotFoundError` on an unknown id — forgetting nothing is a caller bug, not a silent no-op, §0.2).
- **Single source of truth on disk.** Only the `LocalVectorStore` snapshot is ever persisted; the BM25 mirror is rebuilt from it on `load()`. This structurally rules out the dense/sparse index ever disagreeing after a crash-restart, which two independently-persisted files could not guarantee.
- **Corruption handling**: identical contract to Phase 3 — primary snapshot corrupted → fall back to `.bak` → both bad → typed `MemoryStoreCorruptedError`, never a silent empty store.

### 20.3 `SkillsRegistry` (`jarvis/memory/skills.py`)
- **Versioned, never mutated in place.** `register()` creates version 1 of a new family. `refine(skill_id, steps=, reason=)` always forks a *new* version from the current head, marks the old one `status="superseded"` + `superseded_by=<new id>`, and never touches the old version's `steps`/`description`. `history(family_id)` returns the full lineage, oldest-first — a real audit trail of how a procedure evolved, not a mutable blob that silently drifted (the exact failure shape rule §0.1 exists to prevent, applied to skill content instead of test files).
- **Matching is hybrid, not dense-only** (§8.1's rule applied here too): exact case-insensitive name match always wins (score 1.0), then semantic search over `"{name}: {description}"` for fuzzier queries. Only `active` (head) versions are ever matched — a superseded version is history, not something a planner should reuse.
- **`record_outcome(skill_id, success=)`** updates `success_count`/`failure_count` in place without bumping the version — this is bookkeeping, not a content change, and the tests explicitly assert the version number doesn't move.
- **`refine()` on a non-head version raises `SkillVersionConflictError`**, not a silent fork — a family can never accidentally end up with two divergent heads.
- **Persistence**: one atomic JSON file (write-then-rename, rotating `.bak`), identical pattern to `LocalVectorStore.snapshot`/`load`. The semantic index is never itself persisted — it's cheap to rebuild from the metadata's `name`/`description` on `load()`, so there's no second file that could drift out of sync with the first.

### 20.4 Agent integration (`jarvis/agents/base.py`)
Both `memory: MemoryStore | None` and `skills: SkillsRegistry | None` are optional fields on the shared `Agent` base class, alongside thin pass-through helpers (`remember`, `recall`, `find_skill`, `record_skill_outcome`). Deliberately **not** MCP-gated — they're in-process backends an agent holds directly, the same architectural choice already made for the Analysis Agent's `RAGPipeline` (§7 row 4) — but unlike RAG (typically per-agent), a `MemoryStore`/`SkillsRegistry` instance is meant to be shared across agents at wiring time, so a fact one agent remembers is recallable by another. Calling any of these four helpers on an agent with `None` configured raises `RuntimeError` immediately rather than silently doing nothing (§0.2).

### 20.5 UI (`jarvis/ui/dashboard.py`, `jarvis/ui/server.py`)
An optional, read-only "Memory & skills" section: live record count, live active-skill/total-version count. Both `render_dashboard()` and `JarvisUIServer` accept optional `memory`/`skills` kwargs (`None` by default — fully backward compatible with Phase 11's wiring). Per §0.10's rule ("every rendered UI surface must show live state"), the section is omitted entirely (not shown as zero) when neither is configured, and every render re-reads the live object, never a cached count — verified by `test_phase12_dashboard.py::test_dashboard_shows_live_memory_and_skill_counts` mutating state between two renders and asserting the count changes.

### 20.6 Deliberately not built in this pass
- **Automatic summarization-into-memory.** `remember()` is an explicit call, not an LLM-driven auto-summarizer of every conversation turn. Odysseus's memory appears to work this way, but building a fake/untestable "the agent quietly decided this was worth remembering" heuristic would itself be a §0.1-style anti-pattern (untested "it should work" behavior). Wiring a real summarization call into the Planner/Fast-Response agents is future work, gated on picking a concrete trigger point, not built speculatively.
- **A memory-browsing/editing UI.** The dashboard is a safety surface (§11.3), not a primary interface — same reasoning that already keeps the confirmation queue and audit log summary-only there.

---

## 21. Phase 13+ — Queued Build Phases (Odysseus-comparison feature list)

Same Definition-of-Done format as §16, so each of these can be picked up and built one at a time, in order, with the same phase-gate rule: **the next queued phase doesn't start until the current one's Definition of Done is met and its tests are green.** Unlike a normal §16 phase, none of these are architecture-critical to the agent/security/model-routing kernel — they were surfaced by comparing this project against Odysseus (and are worth re-checking against other similar self-hosted-AI-workspace projects as they come up) and are now queued to build, not merely "someday" ideas.

**Phase 13 — Deep-Research report pipeline** ✅
*What*: the Research Agent (§7 row 3) already does retrieval+synthesis; this phase adds a rendering layer that turns a research session into a standalone, saved report artifact (Markdown/HTML), not new retrieval capability.
*Done when*: a real end-to-end test runs a multi-step research query through the existing `ResearchAgent` and asserts a well-formed report file is produced on disk with cited sources — never a report claiming a source it didn't actually retrieve (§0.2 applied to citations). — **Met** (`jarvis/reports/research_report.py`, `ResearchAgent.research_and_report()`; `test_phase13_research_report.py`, 6 tests).

**Phase 14 — Documents + Notes/Tasks + Calendar MCP** ✅
*What*: a `DocumentsMCPServer` (path-scoped, mirrors `FilesystemMCPServer`'s scope-check pattern) for AI-assisted co-editing of Markdown/text docs; a `NotesTasksMCPServer` for a simple persisted to-do/notes store (can reuse Phase 12's `MemoryStore` primitives rather than inventing new persistence — see §0.12); and finally building the already-spec'd-but-deliberately-deferred `CalendarMCPServer` (§4.1) now that there's a real feature driving it.
*Done when*: each new MCP server has the full contract-test triad (in-scope success / out-of-scope rejection / forced-failure typed error, §15.1 layer 2) before any agent is wired to use it — same rule Phase 1's filesystem server and Phase 6's shell sandbox were held to. — **Met** (`documents_server.py`, `notes_tasks_server.py`, `calendar_server.py`; `test_phase14_documents_server.py` 7 tests, `test_phase14_notes_tasks_server.py` 8 tests, `test_phase14_calendar_server.py` 13 tests). All three registered in `JarvisApp._wire_phase14_servers()` — Calendar only when `JARVIS_CALENDAR_OAUTH_TOKEN` (via `SecretsStore`) is configured, same conditional-registration pattern as Search/Email.

**Phase 15 — Model Cookbook** ✅
*What*: a read-only UI/CLI surface over the existing hybrid model router (§6) that surfaces which local models are installed/available (via Ollama's own API, not scraping a model-list webpage — §0.3 applies here too) and recommends one based on detected hardware. No new routing logic — this is discovery UX on top of what §6 already does.
*Done when*: a forced "Ollama unreachable" test produces a visible typed error in the recommendation surface, never a silently empty model list (§0.2). — **Met** (`jarvis/models/cookbook.py`; `test_phase15_cookbook.py`, 11 tests). Hardware detection is stdlib-only (`/proc/meminfo`, `os.cpu_count()`, best-effort `nvidia-smi` probe) — no new dependency.

**Phase 16 — Image gallery/editor** ✅
*What*: a thin UI over the already-built LCM router (§13) - generate/view/organize images already produced through JARVIS, plus basic edit operations (crop/background-removal) if a real local or cloud provider for those exists at build time.
*Done when*: generated images are persisted with the same corruption-safe pattern as everything else in this codebase (atomic write + backup), not just held in memory until the process exits. — **Met** (`jarvis/vision/gallery.py`; `test_phase16_gallery.py`, 11 tests). Crop is real (Pillow, optional `image` extra). Background-removal is a documented deferral (`remove_background()` raises `ImageEditingUnavailableError`) — no real local/cloud provider for it is wired into this build, and faking one would violate §0.1's untested-"it should work" rule.

**Phase 17 — Docker packaging / one-command install** ✅
*What*: `Dockerfile` + `docker-compose.yml` for a one-command `docker compose up`, `.env.example`, and a setup guide. Per §3.1, this stays a single well-modularized service in one container — packaging is not the same trigger as §3.2's device/backend split, and does not imply building one.
*Done when*: a fresh-install smoke test (build image, boot container, hit the dashboard) passes in CI, and secrets/API keys are documented as environment variables only — never baked into the image (§17). — **Met** (`Dockerfile`, `docker-compose.yml`, `.env.example`, `.dockerignore`; `test_phase17_docker_packaging.py`, 8 tests: 7 static artifact checks that always run, plus a real `docker build`/`docker run`/healthcheck smoke test that's skipped — not faked — where no Docker daemon is available, e.g. this build environment). The Rust `hotpath` extension is deliberately not built into the image (§0.8 — it's an optional, profiling-triggered accelerator with an already-tested pure-Python fallback, not a base requirement); the container runs as a non-root user; the `keyring` extra is deliberately not installed (a headless container has no OS keychain session, so `SecretsStore` already falls back to its file backend, §22.5).

**Phase 18 — Primary UI surface decision** ✅
*What*: resolves §14.3's still-open question ("what is the primary interaction surface — voice-only, a richer local web UI, a mobile companion, or channel-dependent") now that Phases 13–17 give agents/features that actually need a home to be used from, rather than answering it in the abstract.
*Done when*: a decision is recorded in this document (not just implemented in code) with the reasoning, per §0.10's rule that this absence must be closed deliberately, not by whatever's fastest to bolt on. — **Met**, see §24.

**Build order note**: 13, 14, 15, 16, and now 17 and 18 are done — see §23 and §24. All six queued phases from §21 are complete.

---

## 22. Production Readiness & Wiring (Phase 19)

### 22.0 Why this, and why out-of-band
Phases 13–18 (§21) are feature additions queued from the Odysseus comparison. Separately, a direct gap analysis of the Phase 12 codebase against "is this actually production-ready and usable" (independent of any feature comparison) surfaced eleven items, all infrastructure rather than features — and the most important of them ("there is no runnable entrypoint") blocks *using* Phases 0–18 at all, queued or not. Built immediately, numbered Phase 19 rather than inserted into the 13–18 queue, so the queue's own numbering and build-order note (§21) stay intact.

### 22.1 Real entrypoint (`jarvis/boot/app.py`, `jarvis/__main__.py`)
`JarvisApp.build()` wires config → logging → validation → security layer (kill switch, confirmation queue, permission broker) → MCP gateway + servers with real credentials → model router (local fallback always registered, cloud registered only if a key is present, §4.2) → memory/skills (loaded from disk if present) → observability (metrics, health checks, error reporter) → conversation loop → UI server, in that dependency order. `.start()`/`.stop()` are separate from construction so a test can build an app without binding a socket. `python -m jarvis run` / `run --cli` / `healthcheck` / `setup` are the CLI surface, also registered as the `jarvis` console script in `pyproject.toml`. Verified end-to-end: build → start → answer a real conversation turn → hit `/`, `/healthz` → stop → snapshot files exist on disk (`test_phase13_app_smoke.py`).

### 22.2 Conversation loop (`jarvis/boot/conversation.py`)
`ConversationLoop.handle_turn()` routes exactly per §4.2's two-tier design: `FastResponseAgent` gets first look, escalates to `ModelRouter.route()` on anything non-trivial. Never raises — every failure mode (budget exceeded, no model provider reachable, an unexpected exception) is caught, captured to the error reporter (§22.3), and returned as data (a `TurnResult`), the same "escalation/failure is data, not control flow" pattern `FastResponseAgent` itself already uses. `run_cli()` is the minimum "just let me talk to it" surface; `handle_voice_turn()` is the STT→loop→TTS path for when voice (§9) is wired in.

### 22.3-22.4 Observability (`jarvis/observability/`)
`MetricsRegistry` (counters/gauges/timers, thread-safe, read live by the dashboard and a `/metrics` endpoint), `configure_logging`/`configure_logging_from_config` (the first real implementation of the `logging.json`/`logging.file` config keys every earlier phase left unwired, per §0.11), `ErrorReporter` (bounded ring buffer, the "this failed, here's why" surface for a non-developer), and `HealthRegistry` (named checks, overall status is the worst of any individual check, served at `/healthz`). None of these are new infrastructure dependencies (§0.9) — all in-process, stdlib-only.

### 22.5-22.7 Secrets, config validation, setup wizard
`SecretsStore` (`jarvis/config/secrets.py`) is the first real implementation of §3.3's long-standing "OS keychain" promise: `keyring` when usable, a `0600`-permission `.env`-style file fallback otherwise, environment variables always winning at read time (preserves §12.3's existing precedence). `validate_config()` (`jarvis/config/validation.py`) runs at the top of `JarvisApp.build()`, before anything touches disk/network, and raises one exception listing every problem found, not just the first. `run_setup_wizard()` (`jarvis/config/setup_wizard.py`) is the `python -m jarvis setup` interactive flow — prompts, real per-key validators (injectable, so tests never need a live network call), writes through `SecretsStore`.

### 22.8 Cost/usage guardrails (`jarvis/resilience/cost_tracker.py`)
`CostTracker` is a fourth, independent resilience axis alongside the Phase-1 permission broker (is this ever allowed), circuit breaker (is the provider currently healthy), and rate limiter (how many calls recently) — this one answers "how much has this cost so far, against a budget." `set_budget(scope, None)` (the default for any scope) is unbounded, so wiring cost tracking into a new provider never silently starts blocking calls that were working a moment ago. Cost-per-call is always caller-supplied at the call site, never guessed inside this module — provider pricing belongs where the real response is available.

### 22.9 Dashboard auth (`jarvis/security/dashboard_auth.py`)
`DashboardAuth(token)` — `token=None` (the default) preserves the exact historical unauthenticated-localhost behavior every Phase 11/12 test already depends on; every existing caller of `JarvisUIServer(...)` and `render_dashboard(...)` is unaffected. When a token is configured, every mutating endpoint requires it (`?token=` or `Authorization: Bearer`, constant-time compared); `render_dashboard()` embeds the token into every form action/link it renders so the dashboard stays click-through-usable in a browser once auth is turned on. `/healthz` and `/metrics` are deliberately never gated — they're read-only, machine-facing status endpoints, not the mutating actions §11.3 already reserves auth for (trip/reset kill switch, approve/reject a pending confirmation).

### 22.10 Crash/error visibility
Covered by `ErrorReporter` (§22.3-22.4) plus its rendering in the dashboard's new "Observability" section (`jarvis/ui/dashboard.py`) — a real person sees the most recent error's component, message, and timestamp without reading a log file.

### 22.11 Backup scheduling + schema versioning (`jarvis/memory/backup.py`)
`BackupScheduler` wraps `MemoryStore.snapshot`/`SkillsRegistry.snapshot` into periodic, timestamped, retained backups, independent of and in addition to the existing primary/`.bak` pair from Phase 3/12 — recovers from "forgot the wrong record two writes ago," which the single rotating backup could not. `write_version_marker`/`check_version_marker` add a `SCHEMA_VERSION` sidecar file per snapshot (not embedded in the snapshot itself, so `LocalVectorStore`'s already-tested format is untouched) — a missing marker is read as version 1 (every pre-Phase-19 snapshot) rather than an error, so upgrading never breaks an existing install's data on first load.

### 22.12 End-to-end smoke test + packaging
`test_phase13_app_smoke.py` is the test that would have caught "there's no `main.py`" immediately had it existed in Phase 12 — it builds a real `JarvisApp`, starts it, drives a conversation turn, hits the HTTP endpoints, stops it, and asserts memory/skills were snapshotted to disk. `pyproject.toml` gained a `[project.scripts]` console entry (`jarvis = "jarvis.__main__:main"`) and an optional `keyring` extra, and was bumped to `0.13.0` / this description, per rule §0.11.

### 22.13 Getting started guide (`GETTING_STARTED.md`)
A separate, short, user-facing "install it, configure your keys, run it, talk to it" document, distinct from `MASTER_PROMPT.md` (an architecture spec for a developer/reviewer, not onboarding for a first-time user) — the same distinction §22's gap analysis raised explicitly.

### 22.14 Deliberately not built in this pass
- **A telemetry/crash-reporting *service*.** `ErrorReporter` is in-process and local only — no network call, no opt-in/opt-out policy, no PII question to answer. Real trigger per §0.9: a multi-user or hosted deployment, which doesn't exist yet.
- **Multi-user dashboard accounts / password auth.** `DashboardAuth` is a single shared token, right-sized for a single-user local tool (§0.9) — a real accounts system is future work gated on an actual second user (already a "triggered, not yet triggered" item in §16 for auth generally).
- **A metrics *exporter*** (Prometheus/OTel wire format). `MetricsRegistry` is read via `/metrics` as plain JSON and the dashboard; wiring a real exporter is trivial to add later and not worth the dependency until something external needs to scrape it.

---

## 23. Reconciliation Notes — Phases 13-16 Build (v1.4)

**Method**: implemented each of §21's four queued phases in order, added the full contract-test triad each phase's Definition of Done requires, ran the entire suite after every phase (`pytest jarvis/tests`), and only then moved to the next — same phase-gate discipline as every phase before it. Final count: 458/458 passing (402 from Phase 19 + 56 new).

**23.1 — All four phases met their stated Definition of Done**, not a partial/approximate version of it:
- Phase 13's citation rule was tested directly — a `ResearchResult` with a known, closed set of sources renders a report that never contains a source outside that set.
- Phase 14's contract triad was run against all three new servers independently, including `DocumentsMCPServer`'s double-enforced path *and* extension check (a Documents server has no business writing binaries).
- Phase 15's forced-failure test asserts `build_cookbook_report()` itself — not just the underlying client — propagates `OllamaUnavailableError` rather than swallowing it.
- Phase 16's "not just held in memory" requirement was tested literally: a second, independent `Gallery` instance pointed at the same directory recovers every image, and a corrupted primary manifest recovers from the rotated `.bak`, mirroring `SkillsRegistry`'s own corruption test.

**23.2 — One scope reduction from Phase 16's own conditional wording.** §21's Phase 16 spec says edit operations ship "if a real local or cloud provider... exists at build time." Crop does (Pillow, a genuine local library, now an optional `image` extra). Background-removal does not — no rembg-equivalent local model or cloud API is wired into this codebase — so `remove_background()` raises `ImageEditingUnavailableError` rather than shipping a fake color-key "removal" that would mangle most real photos and silently look like it worked. This is the same treatment already given to Browser MCP (deferred until Phase 7) and Calendar MCP (deferred until Phase 14): a recorded, reasoned deferral, not a silent gap.

**23.3 — File-size rule (§0.4) re-verified.** The largest new production file is `jarvis/boot/app.py` at 321 lines (up from 287, after wiring in Phase 14's three new MCP servers) — still one clear responsibility (wiring/boot), not a god-file. All other new files are under 230 lines.

**23.4 — `pyproject.toml` metadata bumped in the same commit** (§0.11): `0.13.0` → `0.16.0`, description updated to list all four new feature areas, and a new optional `image` extra (`Pillow>=10.0`) added for Phase 16's crop path — the core dependency list is unchanged, since Pillow is only imported lazily inside `Gallery.crop()`, not at module import time.

**23.5 — Phase 18 (Primary UI surface decision) remains the only open item** in the §21 queue; §21's own build-order note has been updated to reflect that 13-16 are now done and 17/18 are what's left.

---

---

## 24. Phases 17-18 Build (v1.5) — Docker Packaging + Primary UI Surface Decision

### 24.0 Why this, and why out-of-band
§21's own build-order note (§23.5) flagged Phase 18 as the last fully open item in the Odysseus-comparison queue, with Phase 17 (Docker packaging) "still worth doing early regardless of 18, since it's pure packaging with no design risk." Both are now done, closing the §21 queue entirely.

### 24.1 Phase 17 — Docker packaging
See the Phase 17 row above for the shipped artifacts and their reasoning. One design note not obvious from the file list: `docker-compose.yml` publishes the dashboard on a named, host-configurable port (`JARVIS_HOST_PORT`, default 8080) rather than a fixed one, and the container's internal `JARVIS_UI_HOST=0.0.0.0` override is scoped to the container image only — a bare-metal install's `Config.load()` default (`127.0.0.1`, §12.3) is completely unchanged, so nothing about running JARVIS outside Docker becomes less secure by default because Docker packaging now exists.

### 24.2 Phase 18 — Primary UI surface decision

**The decision**: the primary interaction surface is the local web dashboard (§11/§14), extended in this pass with a live chat panel, with the existing `--cli` text loop and the existing voice pipeline (§9, STT→loop→TTS) as fully-supported secondary channels — not a mobile companion (no trigger per §0.9: no second device or remote-access requirement exists yet) and not voice-only (the dashboard's security-critical surfaces — kill switch, confirmation queue, permission audit log — are inherently visual/interactive in a way voice alone can't replace, and already existed before this decision was made).

**Reasoning**:
- **The dashboard already had to exist and already had no competitor.** §11/§14 built the kill-switch/confirmation-queue/audit-log control surface starting in Phase 8 because those are visual, glanceable, click-to-act needs — no version of "voice-only" or "mobile-first" was ever going to replace that surface, only add to it. Once a person has to have this page open to approve a pending action or check what an agent just did, making it also the place they talk to JARVIS is the lowest-total-surface-area choice, not the flashiest one.
- **The gap was real, not cosmetic.** Before this phase, the dashboard was read-only monitoring; the only way to actually have a conversation was `python -m jarvis run --cli` in a terminal, or the voice pipeline if STT/TTS providers were configured. A person running `jarvis run` (no `--cli`) with no voice hardware configured had a monitoring page and no way to talk to JARVIS at all — an unstated gap in exactly the shape §0.10 warns about for the UI layer specifically.
- **CLI and voice are not deprecated.** `run --cli` remains the minimum "just let me talk to it" surface for scripting/headless use (§22.2's own description of it), and `handle_voice_turn()` remains the STT→loop→TTS path — both call the same `ConversationLoop.handle_turn()` the new `/chat` endpoint calls, so there is exactly one turn-handling implementation behind three front doors, not three competing ones (the same "one source of truth, several thin callers" shape as `MemoryStore`/`SkillsRegistry` being reused instead of reinvented per §0.12).
- **What was scoped out, deliberately**: a mobile companion app (no second-device trigger, §3.2/§0.9), rich chat history/threading in the dashboard (the panel is deliberately a thin `fetch()` shim, §0.8 — no framework, no persisted transcript beyond what `MemoryStore.remember()` already captures when an agent chooses to remember something), and disabling the dashboard's other sections' auto-refresh entirely (only the chat panel turns it off, since a forced reload mid-typing is the one section where "always show live state," §0.10, would actively work against the person using it).

### 24.3 Implementation backing the decision (`jarvis/ui/dashboard.py`, `jarvis/ui/server.py`, `jarvis/boot/app.py`)
`JarvisUIServer` gained an optional `conversation: ConversationLoop | None` constructor argument (`None` by default — fully backward-compatible with every earlier phase's dashboard wiring, the same pattern §22.9's `auth_token=None` and §20.5's `memory=None`/`skills=None` already established) and a `POST /chat` endpoint that calls `conversation.handle_turn()` and returns its `TurnResult` as JSON. `render_dashboard()` gained a matching `chat_enabled: bool` flag; per §0.10, the chat panel is omitted entirely (not shown disabled) when no conversation loop is configured, exactly like the Memory/Skills section's own omission rule. `JarvisApp._wire_ui_server()` now passes its already-built `self.conversation` through. Verified: the panel and the endpoint are always in sync (`test_chat_endpoint_reflects_the_dashboard_flag`), auth-token gating applies to `/chat` exactly like every other mutating dashboard action (§22.9), and the endpoint routes through a real `ConversationLoop` rather than reimplementing any routing/model logic itself (`test_phase18_dashboard_chat.py`, 8 tests).

### 24.4 Verification
Full suite after both phases: 473 passed, 1 skipped (`pytest jarvis/tests`) — the one skip is the Docker-daemon-dependent smoke test in `test_phase17_docker_packaging.py`, which is a real `docker build`/`docker run`/healthcheck run wherever a Docker daemon exists (a real CI runner) and a visible, reported skip rather than a fake pass where it doesn't (this build environment has no `docker` binary). `ruff check jarvis` — all checks passed. Largest file after both phases: `jarvis/ui/dashboard.py` at 368 lines, still one clear responsibility per §0.4's no-fixed-line-count rule. `pyproject.toml` bumped `0.16.0` → `0.18.0` in the same commit (§0.11).

---

---

## 25. Phase 20+ — Queued Build Phases (Odysseus / Open WebUI / AnythingLLM comparison)

### 25.0 Why this pass, and what "better than Odysseus" actually means here

§21 was built from one comparison (Odysseus). This is a second pass against the current generation of self-hosted AI workspaces — Odysseus, Open WebUI, AnythingLLM, LibreChat — to close the gap on features they ship that JARVIS doesn't, without importing their weaknesses. The honest framing, so this doesn't turn into feature-chasing:

- **JARVIS's security model is already ahead of all four of them.** The confirmation queue, kill switch, disposable browser/input sessions, shell sandbox (no shell interpreter, binary allowlist, fresh netns, rlimits), circuit breakers, and cost tracker (§0.2, §0.7, §10) have no equivalent in Odysseus, Open WebUI, or AnythingLLM — those are chat-and-tools workspaces, not agent-safety systems. Nothing in this phase list should weaken that; every new capability below still goes through the MCP gateway + permission broker (§0.6) and, where it can take a real-world action, the confirmation queue (§0.2).
- **Multi-user is the one gap that's also a safety gap, not just a feature gap.** JARVIS is currently single-user with one dashboard token. Odysseus's admin-gating of dangerous routes (shell, MCP management, tokens, webhooks, backups) behind a real user/privilege model is worth adopting on its own safety merits, independent of whether multi-user is ever actually used — see Phase 20.
- **Not copying everything.** Odysseus's image/theme editors and presets are consumer polish, already scoped correctly in §21's exclusions. This pass adds only what has a real functional or safety gap behind it — same selectivity rule as §21's own reasoning for skipping Odysseus's document editor comparison at the time.

Same phase-gate and Definition-of-Done format as §16/§21: build in order, nothing merges until its own tests are green, and each phase's *Done when* line gets a **Met**/**Not met** verdict on completion — not marked done until it actually is.

**Phase 20 — Multi-user, RBAC, and 2FA (safety-motivated, not just feature parity)** ✅
*What*: a real `User` model (replacing the single dashboard token) with per-user privilege flags, TOTP-based 2FA, and admin-gating on every route/tool that can already cause irreversible harm per §0.7/§10 — shell MCP, filesystem writes outside scope, MCP server management, API tokens (Phase 28), webhooks (Phase 28), backup/restore, and kill-switch reset. Reuses `PermissionBroker` (§10.1) as the enforcement point rather than inventing a second authorization layer — a user's privilege set becomes another input to the same scope-check `PermissionBroker.check()` already gates every MCP call through, per §0.12's "reuse what's already bulletproof" rule.
*Done when*: a non-admin user's shell-MCP and MCP-management calls are denied by `PermissionBroker` with a typed error (§0.2), proven by a forced-denial test, not just documented as a rule. TOTP enrollment/verification has a passing test including the wrong-code-rejected and code-reuse-rejected cases. Single-user mode (today's behavior) remains the zero-config default — this phase must not force auth setup on an existing single-user install. — **Met.** `jarvis/security/users.py` (`User`, `UserStore`: PBKDF2-SHA256 password hashing at 310k iterations, stdlib-only RFC 6238 TOTP, corruption-safe atomic-write + `.bak` persistence identical in shape to `SecretsStore`); `jarvis/security/sessions.py` (`SessionManager`, in-memory, TTL-expiring, per §0.9); `PermissionBroker.enforce_for_user` + `ADMIN_ONLY_DOMAINS` + `AdminPrivilegeRequiredError` in `permission_broker.py`, duck-typed against any `is_admin`/`user_id`-bearing object so the security-layer module has zero import dependency on the user layer. Wired into `JarvisUIServer`/`render_dashboard` (`/login`, `/logout`, admin-gated `/kill-switch/reset` and confirmation-`approve` — `trip` and `reject` deliberately stay ungated since they only ever block/stop something) and into `JarvisApp` behind `security.multi_user_enabled` (default `false`). 41 new tests across `test_phase20_users.py`, `test_phase20_sessions.py`, `test_phase20_permission_broker_admin.py`, `test_phase20_dashboard_multiuser.py` — including the wrong-code-rejected, code-reuse-rejected, revoked-token-rejected-on-next-call, and non-admin-denied-with-typed-error cases the Definition of Done calls out explicitly. Full existing suite re-run clean: 514 passed, 1 environment-gated skip (Pillow), zero regressions.

**Phase 21 — Self-hosted search fallback (no cloud dependency for search)** ✅
*What*: a `LocalSearchProvider` for the existing `SearchMCPServer` (§4, Phase 2) that runs a self-hosted meta-search backend as the offline/no-API-key fallback tier, mirroring the cloud-preferred/local-fallback hybrid-switch shape already used for every other model class (§4.2) rather than inventing a new pattern. §0.3's "real APIs, never scrape" still applies to the fallback itself — the meta-search backend queries its own configured upstream engines through its own API, not by scraping search-result HTML directly.
*Done when*: with `JARVIS_SEARCH_API_KEY` unset, a search call routes to `LocalSearchProvider` and returns real, typed results (or a typed error if the local instance isn't running) — never the silent-empty-list failure §0.2 and §0.3's original motivating bug both warn about. — **Met.** `jarvis/mcp/servers/search_server.py` gained `LocalSearchProvider` (SearXNG's `/search?format=json` JSON API — real API, never HTML scraping) and `SearchRouter` (cloud-preferred/local-fallback hybrid switch, mirroring `TTSRouter`/`STTRouter`'s shape exactly): no cloud key, an auth rejection, a network failure, or an open circuit breaker on the cloud tier all fall through to the local tier, logged as a warning and marked `degraded=True` — never a silent empty list. `SearchMCPServer` now wraps `SearchRouter` instead of a single provider (old single-`provider=` call sites keep working unchanged). `jarvis/boot/app.py._wire_mcp_servers` now always registers the search server (previously gated on a configured API key) since the local tier needs no credential at all — "no cloud dependency for search" is the phase's whole point. New `search.local_url` config default (`http://localhost:8888`, `JARVIS_SEARCH_LOCAL_URL` override, §12.3 precedence unchanged) plus an optional `searxng` service added to `docker-compose.yml` and documented in `.env.example`. 13 new tests in `test_phase21_local_search.py` (local-provider forced-failure/success cases, router fallback in every scenario including "no cloud and local also down", and end-to-end through the MCP gateway) plus `test_phase2_search_server.py` updated for the new router-backed internals — zero regressions, full suite re-run clean.

**Phase 22 — Cookbook v2: quant-format-aware fit scoring + remote server serving** ✅
*What*: extends Phase 15's `ModelCookbook` with (a) quantization-format awareness (GGUF/FP8/AWQ) in the fit-scoring calculation, not just raw VRAM/RAM comparison, and (b) an opt-in remote-server serving path — SSH key-based, admin-gated per Phase 20 — for running recommended models on a separate machine. No new persistence technology; reuses `SecretsStore` (§22.5) for the SSH credential, same as every other credential in this codebase.
*Done when*: fit-score output includes the quant format actually being scored, verified by a test asserting two identically-sized models in different formats get different scores. Remote serving is fully inert (no SSH connection attempted) unless both admin-gated per Phase 20 and explicitly enabled per host, per §0.9's "don't build infrastructure before the trigger is real." — **Met.** `jarvis/models/cookbook.py` gained `InstalledModel.quant_format` (read from Ollama's real `details.format`/`details.quantization_level` fields, never guessed, §0.3), `detect_quant_format`, and `compute_fit_score`/`FitScore` — a runtime-memory-multiplier table keyed by canonical quant format (fp32/fp16/fp8/gguf-q2..q8/awq/gptq/unknown) means two `InstalledModel`s with identical `size_bytes` but different `quant_format` get different `estimated_runtime_gb` and `score`, proven directly by `test_two_identically_sized_models_in_different_formats_get_different_scores`. `recommend()`'s existing name-heuristic behavior and signature are unchanged (additive, §0.11); `CookbookReport.fit_scores` is a new additive field populated by `build_cookbook_report`. New `jarvis/models/remote_serving.py`: `RemoteModelServingGateway.serve_model` checks admin privilege via `PermissionBroker.enforce_for_user` (new `"remote_model_serving"` entry in `ADMIN_ONLY_DOMAINS`, reusing Phase 20's enforcement point per §0.12) *and* `RemoteHostConfig.enabled` (defaults `False`) before ever constructing an SSH command — both gates proven closed-by-default with an `SSHTransport` call-count assertion (`transport.calls == 0`) in every denial-path test, not just documented as a rule. Transport is the system `ssh` binary via `subprocess` (no new dependency, same choice as `cookbook.py`'s own `nvidia-smi` probe) behind an injectable `SSHTransport` seam; the SSH key *path* (never key material) is stored via `SecretsStore`, keyed per host. 17 new tests in `test_phase22_cookbook_v2.py` — quant-format detection from both real Ollama `details` and name-token fallback, the fit-score headline assertion, both inert-by-default gates individually, credential-missing and non-zero-exit/connection-failure typed errors, and the admin-flag-does-not-bypass-the-existing-scope-grant case. Full existing suite re-run clean: 544 passed, 1 environment-gated skip, zero regressions; `ruff check jarvis` — all checks passed.

**Phase 23 — Email triage automation (built on the existing Communication Agent)** ✅
*What*: adds urgency scoring, auto-tagging, auto-summarization, and spam classification to `EmailMCPServer` (Phase 8) as a read-only triage pass over incoming mail — explicitly *not* new send capability, so none of it needs to go through `ConfirmationQueue`. Reply-draft generation reuses the existing draft-then-confirm path (§5.1, §10.2) unchanged; triage only ever labels/summarizes, it does not send or delete without the same confirmation Phase 8 already requires.
*Done when*: a forced-failure test on the classification call (model unavailable) produces a typed error and an unlabeled-but-still-delivered message — never a silently mis-tagged or dropped email (§0.2 applied to triage, the same rule Phase 8's Slack `ok:false` test already applies to sends). — **Met.** `jarvis/mcp/servers/email_server.py` gained `EmailMessage`, `GmailProvider.list_incoming` (real two-step Gmail API fetch — `messages.list` for ids, `messages.get(format=metadata)` per id for subject/from/snippet, never HTML scraping per §0.3), and two new `EmailMCPServer` actions: `list_incoming` (raw fetch, its own `gmail_list` circuit breaker, no send-rate-limiter interaction) and `triage` (urgency + spam classification via an optional injected `MLMRouter`, §4.1, plus a local dependency-free extractive summary). `EmailMCPServer.__init__` gained an additive `mlm_router: MLMRouter | None = None` parameter (§0.11 — every existing call site keeps working unchanged). A classification failure (`MLMUnavailableAllTiersError`, or no router configured at all) never drops the message: `_triage_one` always returns the real subject/sender/snippet, only `urgency`/`spam` degrade to `None` with a non-empty `triage_error` explaining what failed — proven directly by `test_triage_classification_model_unavailable_still_delivers_message` (two messages, empty router, both still returned in full) and `test_triage_with_no_mlm_router_leaves_message_unlabeled_but_delivered`. `CommunicationAgent.draft_reply` is a thin new method reusing `compose_email`'s existing draft-then-confirm path unchanged — no new send/confirm logic, proven by `test_draft_reply_reuses_existing_confirm_path` asserting the reply lands in `ConfirmationQueue` exactly like any other compose. 6 new tests in `test_phase23_email_triage.py`, including a `test_triage_never_sends_anything` assertion that triage never touches `create_draft`/`send_message`. Full existing suite re-run clean: 550 passed, 1 environment-gated skip, zero regressions; `ruff check jarvis` — all checks passed. Not wired into `JarvisApp` — `EmailMCPServer`/`CommunicationAgent` were never wired into the assembled app before this phase either (a pre-existing gap outside this phase's scope, §0.11 additive-only).

**Phase 24 — Scheduled/cron agent tasks + multi-channel notifications** ✅
*What*: a `TaskScheduler` service (reusing `ServiceRegistry`'s supervised-service pattern from Phase 0, not a new process-management layer) that fires stored tasks from `NotesTasksMCPServer` (Phase 14) on a cron-style schedule and routes the result through a `NotificationRouter` with pluggable channels (self-hosted push, browser, email — reusing `EmailMCPServer` for the email channel rather than a second SMTP client).
*Done when*: a scheduled task that triggers a real-world action (not just a reminder) still goes through `ConfirmationQueue` before executing — scheduling is a trigger, not a bypass of §0.2/§10.2's confirmation rule. A missed/failed scheduled run produces a typed, logged error, never a silent skip. — **Met.** New `jarvis/scheduler/cron.py`: a stdlib-only 5-field cron matcher (`cron_matches(expression, when)`) supporting `*`, lists, ranges, and steps, raising `InvalidCronExpressionError` for anything malformed rather than silently matching everything or nothing. New `jarvis/scheduler/task_scheduler.py`: `TaskScheduler.tick(now)` lists `notes_tasks` tasks, matches each task's optional `cron` metadata against `now`, and fires exactly once per due minute (`_last_fired` dedup, proven by `test_same_minute_does_not_double_fire`). A task with `requires_confirmation: True` metadata is submitted to `ConfirmationQueue` and never executed directly — proven by `test_due_action_task_requires_confirmation_before_executing` asserting the target channel's `send` was never called; an informational task instead fires straight through `NotificationRouter.notify()`. Every fire produces a typed `ScheduledRun` (`ok`/`pending_confirmation`/`error`); an invalid cron expression or an all-channels-failing notify both become an `error`-status run rather than a silent skip, and one task's error never blocks another due task in the same tick (`test_one_task_erroring_never_blocks_other_due_tasks`). `run_forever()` is the `ServiceRegistry`-supervised loop body — an unhandled exception propagates out for `ServiceRegistry._supervise`'s existing crash-recovery/backoff to handle, no new supervision logic. New `jarvis/notifications/router.py`: `NotificationRouter.notify()` fans out to every registered channel (`BrowserChannel` — in-memory, dashboard-pollable; `PushChannel` — injectable-transport HTTP push, real API call per §0.3; `EmailChannel` — wraps `EmailMCPServer` via the MCP gateway, no second SMTP client per §0.12), isolating each channel's failure into its own typed `NotificationResult` so one broken channel never blocks the others (`test_notification_router_isolates_one_failing_channel`). `NotesTasksMCPServer.create_task` gained additive optional scheduling metadata pass-through (`cron`, `requires_confirmation`, `action_channel`, `action_type`, `action_payload`, `notify_message`, `channels`) — every existing `create_task` call site keeps working unchanged (§0.11). 17 new tests in `test_phase24_scheduler.py`. Full existing suite re-run clean: 567 passed, 1 environment-gated skip, zero regressions; `ruff check jarvis` — all checks passed.

**Phase 25 — CalDAV calendar sync** ✅
*What*: adds a `CalDAVCalendarBackend` alongside Phase 14's OAuth-token `CalendarMCPServer`, for Radicale/Nextcloud/Apple/Fastmail-style CalDAV servers, plus `.ics` import/export. Same conditional-registration pattern as the existing Calendar/Search servers (§14) — only registers when CalDAV credentials are configured.
*Done when*: the contract-test triad (§15.1 layer 2) passes for the new backend: in-scope success, out-of-scope rejection, forced-failure typed error (e.g., CalDAV server unreachable) — same bar every other MCP server in this codebase was held to from Phase 1 onward. — **Met.** New `jarvis/mcp/servers/caldav_calendar_server.py`: `CalDAVCalendarBackend` (real CalDAV protocol — PUT/DELETE/REPORT via an injectable `HttpTransport`, Basic auth per RFC 4791, never a scraped/fabricated calendar per §0.3) and `CalDAVCalendarMCPServer` (`domain = "caldav_calendar"` — a separate domain from `calendar_server.py`'s `"calendar"`, since `MCPGateway` keys one server per domain and this backend is explicitly *alongside*, not a replacement). `to_ics`/`from_ics` are pure-text `.ics` helpers reused by both `create_event`'s wire format and the new `export_ics`/`import_ics` actions — proven round-tripping in `test_export_then_import_ics_round_trips_through_server`. The full contract-test triad passes through the real gateway/broker, not just the server in isolation: `test_contract_in_scope_success` (granted scope → real event created), `test_contract_out_of_scope_rejection` (no grant → `PermissionDenied`, and `transport.calls == 0` proving the backend was never touched), `test_contract_forced_failure_typed_error_through_gateway` (a network failure surfaces as `ToolExecutionError` through the gateway, not a hang or empty result). Wired into `JarvisApp._wire_phase14_servers()` conditionally on `calendar.caldav_url` config plus `caldav_username`/`caldav_password` secrets all being present — same closed-by-default posture proven by the app-build smoke test showing no `caldav_calendar` domain registered with zero credentials configured. 14 new tests in `test_phase25_caldav_calendar.py`. Full existing suite re-run clean: 581 passed, 1 environment-gated skip, zero regressions; `ruff check jarvis` — all checks passed.

**Phase 26 — Mobile-first PWA for the dashboard** ✅
*What*: a PWA manifest + service worker for the existing dashboard (§11), plus responsive/touch-friendly layout for the confirmation queue, kill switch, and audit-log views specifically — the security-critical surfaces §24's UI-surface decision already leans on. Does not change the dashboard's `127.0.0.1`-default bind (§12.3) — mobile access to a local-only dashboard still requires the person's own LAN/VPN setup, same posture as every self-hosted tool in this comparison class.
*Done when*: Lighthouse (or equivalent) PWA-installability checks pass, and every mutating action (approve/reject, kill-switch trip/reset) still re-renders from live state per §0.10 on a touch layout, not just desktop. — **Met.** New `jarvis/ui/pwa.py`: `render_manifest()` (name/short_name/`start_url:"/"`/`display:"standalone"`/192+512 icons including a `maskable` variant — the exact set Lighthouse's installability audit checks for), `render_service_worker()` (network-first for every request, cache only as a last-resort fallback — deliberately never cache-first, since this dashboard's entire purpose is live security state and a stale cached confirmation-queue/kill-switch page would be exactly the §0.2 silent-staleness bug every other phase has been held to), and `icon_png(size)` (two real PNGs — verified via PNG magic-byte assertions, not placeholder bytes — drawn with Pillow, already a Phase 16 dependency, §0.8, no new external font/asset). `render_dashboard()` gained a `<meta name="viewport">`, `<link rel="manifest">`, `<link rel="apple-touch-icon">`, and the service-worker registration script; `_STYLE` gained a `@media (max-width: 600px)` block giving every button/input/pending-item/kill-switch-form a ≥44px touch target and making the audit table horizontally scrollable rather than overflowing — additive only, the desktop layout above it is untouched. `server.py`'s `do_GET` gained `/manifest.webmanifest`, `/service-worker.js`, `/icon-192.png`, `/icon-512.png`, all exempt from the dashboard auth-token gate (same precedent as `/healthz`/`/metrics` — none of the four carry any live security state). 15 new tests in `test_phase26_pwa_dashboard.py`, including two regression tests proving kill-switch trip and confirmation-approve still mutate the real live objects (not a UI-side copy) after all the PWA changes — the exact §0.10 bar this phase's Definition of Done calls out. Full existing suite re-run clean: 596 passed, 1 environment-gated skip, zero regressions; `ruff check jarvis` — all checks passed.

**Phase 27 — Model Compare tool** ✅
*What*: a read-only UI/CLI surface that sends the same prompt to N configured models (local or cloud, via the existing `ModelRouter`, §4) and displays responses blind (labels hidden until revealed) — pure UX over existing routing, no new model-calling logic, same "discovery UX on top of what already exists" shape as Phase 15's cookbook.
*Done when*: a forced single-model-failure test shows that model's pane with a typed error while the other panes still render successfully — one model's failure never blanks the whole comparison (§0.2 applied to a multi-model fan-out, same principle as the Planner's one-failing-subtask rule in §6). — **Met.** New `jarvis/models/compare.py`: `ModelCompareTool.compare(prompt, models=None)` fans out over `asyncio.gather`, calling each model through `ModelRouter.route(prompt, model=name)` — the exact same explicit-routing path (`_route_explicit`) the model switcher elsewhere in this codebase already uses, never a second compare-tool-specific calling path. Each pane is computed by `_compare_one`, which catches `ModelNotFoundError`/`ModelUnavailableError`/anything else internally and always returns a typed `ComparePane` (`ok`/`text`/`tier`/`degraded`/`error`) rather than letting `asyncio.gather` propagate a raw exception that would cancel/blank sibling panes — proven directly by `test_one_model_failing_never_blanks_the_others` (a `RuntimeError`-raising provider alongside a healthy one; the healthy pane's real text is still present, the broken pane gets a non-empty typed `error`) and `test_compare_unknown_model_name_is_typed_pane_error_not_a_crash`. `blind_label(panes)` shuffles pane order and replaces real model names with opaque `Model A`/`Model B`/... labels, returning the reveal mapping separately so a caller only exposes real names on demand (`--reveal`) — proven that a failed pane's error text is still shown under its blind label (blind hides *names*, never *results*, `test_blind_label_still_shows_failed_pane_error_text`). Wired as `python -m jarvis compare "<prompt>" [--models a,b] [--reveal]` in `jarvis/__main__.py` (§0.9 — no new CLI framework, same small-subcommand shape as `setup`/`run`/`healthcheck`), smoke-tested end-to-end against a real `JarvisApp` build. 10 new tests in `test_phase27_model_compare.py`. Full existing suite re-run clean: 606 passed, 1 environment-gated skip, zero regressions; `ruff check jarvis` — all checks passed.

**Phase 28 — API tokens & webhooks (admin-gated, scoped, revocable)** ✅
*What*: per-integration API tokens and outbound webhooks, gated behind Phase 20's admin privilege, each scoped to specific MCP domains (reusing the same domain-scope vocabulary `PermissionBroker` already uses, §10.1) and individually revocable. Every token-authenticated call and webhook delivery lands in the same `gateway.call_log()` audit trail as everything else (§10.5) — no parallel logging path.
*Done when*: a revoked token is rejected on the very next call (not just future ones — no grace-period bug), proven by a test that revokes mid-session and asserts the next call fails. A token scoped to one MCP domain is denied on a call to a different domain, same out-of-scope-rejection bar as every other §15.1 contract test. — **Met.** New `jarvis/security/api_tokens.py`: `APITokenStore` (create/authenticate/revoke/check_domain), high-entropy bearer tokens hashed (never stored in plaintext, sha256 — the token space is far too large to brute-force, unlike a password), revocation checked fresh against live in-memory state on every `authenticate()` call — proven by `test_revoked_token_is_rejected_on_the_very_next_call`. `check_domain()` raises `APITokenDomainDeniedError` for an out-of-scope domain — proven by `test_token_scoped_to_one_domain_is_denied_on_a_different_domain`. New `jarvis/notifications/webhooks.py`: `WebhookRegistry` (same CRUD/atomic-write shape) plus `WebhookDispatcher`, which registers itself as a new `MCPGateway.register_post_call_hook` seam (added to `gateway.py` this phase, additive only — every existing `call()` caller is unaffected) and fans a successful call out to every live webhook scoped to that call's domain, HMAC-SHA256-signing each payload and writing the delivery result back into the *same* audit trail via the new `gateway.record_external_call()` — proven by `test_gateway_call_fans_out_to_matching_webhook_and_logs_delivery` showing the delivery record lands in `gateway.call_log()` alongside the original call, and `test_one_webhook_failing_never_blocks_another_and_is_logged_as_typed_error` proving per-webhook isolation. Both `api_tokens` and `webhooks` were already `ADMIN_ONLY_DOMAINS` entries from Phase 20 — this phase is the first to actually exercise that gate (`test_enforce_for_user_denies_non_admin_creating_api_tokens`/`..._allows_admin...`). New `jarvis/mcp/servers/admin_tokens_webhooks_server.py` wraps both stores as ordinary MCP servers (`domain="api_tokens"`/`"webhooks"`, actions `create`/`list`/`revoke`) so token/webhook management goes through the exact same gateway/broker path as everything else, passing the full contract-test triad (in-scope success, out-of-scope rejection, forced-failure typed error) through the real gateway. Wired into `JarvisApp._wire_phase28_servers()` (always-registers, like Documents/Notes-Tasks — no external credential needed) and exposed as `python -m jarvis tokens create|list|revoke` / `python -m jarvis webhooks create|list|revoke` (§0.9 shape, CLI operator treated as the machine owner, same posture the rest of the CLI already assumes for a single-user install). 36 new tests across `test_phase28_api_tokens_webhooks.py`, `test_phase28_admin_tokens_webhooks_server.py`, and `test_phase28_cli.py`. Full existing suite re-run clean: 642 passed, 1 environment-gated skip, zero regressions; `ruff check jarvis` — all checks passed.

**Phase 29 — Themes, sessions, presets (UX polish, low risk)** ✅
*What*: cosmetic/UX-only additions to the dashboard — theme switching, named prompt/model presets, multiple concurrent chat sessions. Explicitly the lowest-priority phase in this queue: build last, and only after Phases 20-28 are done, since none of it touches the agent/security/model-routing kernel §21's own build-order note already reserves that priority language for.
*Done when*: theme/preset state persists across restarts using the existing corruption-safe atomic-write pattern (§0.2, same one `MemoryStore` and the vector store already use) — not a new ad hoc JSON-dump path. — **Met.** New `jarvis/ui/preferences.py`: `UIPreferencesStore` (theme + named prompt/model presets) and `ChatSessionManager` (N independently-named chat transcripts, all still routed through the one already-tested `ConversationLoop` — this module only tracks which transcript a turn's messages append to, never a second conversation-handling path), both persisted via a shared `_atomic_write_json` helper that is the exact tmp-write + `os.replace` + rotating-`.bak` shape `UserStore`/`APITokenStore`/`WebhookRegistry` already use, factored out once rather than copied a fourth time. Restart-persistence proven directly: `test_set_theme_persists_across_restart`, `test_presets_and_theme_persist_together_across_restart`, `test_chat_sessions_persist_across_restart` (including sending a *new* turn to a session restored after "restart" to prove it's still fully usable, not just readable). `render_dashboard()` gained a `theme` parameter (a plain string handed in by the caller, same "pure data, zero knowledge of the store" shape `chat_enabled`/`multi_user_enabled` already use) driving a `body[data-theme]` attribute plus a light-theme CSS override block — `theme="system"`/unset renders pixel-identical to every earlier phase's existing dark-mode default. `JarvisUIServer` gained an optional `preferences` dependency and a `POST /preferences/theme` route (deliberately not admin-gated — cosmetic-only, same "no gate needed on something this low-risk" reasoning kill-switch *trip* already uses) that persists via the store and redirects home to re-render from live state. `JarvisApp._wire_ui_server()` always builds a `UIPreferencesStore` (no external credential needed, same always-on shape as Documents/Notes-Tasks) and lazily builds a `ChatSessionManager` once a real `ConversationLoop` exists. 22 new tests across `test_phase29_preferences_sessions.py` and `test_phase29_dashboard_theme.py`. Full existing suite re-run clean: 658 passed, 1 environment-gated skip, zero regressions; `ruff check jarvis` — all checks passed.

**Build order note**: 20 through 29 are all done — the §25 queue this note originally tracked is now closed in full.

---

*End of JARVIS-AI-OS Master Prompt (Production Edition v1.11 — Phase 28 (API tokens & webhooks) and Phase 29 (themes, sessions, presets) shipped, closing the §25 queue in full; Phase 26 (mobile-first PWA) and Phase 27 (Model Compare tool) shipped; Phase 23 (email triage), Phase 24 (scheduler + notifications), and Phase 25 (CalDAV calendar sync) shipped; Phase 21 (self-hosted search fallback) and Phase 22 (Cookbook v2) shipped; Phase 20 (Multi-user, RBAC, 2FA) shipped; Phases 17-18 shipped and the original §21 queue closed)*
