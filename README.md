# JARVIS-AI-OS (v2 — clean start)

This is a from-scratch implementation of `MASTER_PROMPT.md` (the
reconciled, single-source-of-truth spec — see that file's own header),
started fresh rather than retrofitted onto the prior ~300-file build.
The prior build's `reference/` staging folder has since been fully
consumed and deleted per the master prompt's §0.5/§14 cleanup rule.

## Status: Phase 0-9 done, Phase 10 partially triggered/done, Phase 11 done, Phase 12 done, Phase 19 (production readiness) done, Phases 13-18 done (deep-research reports, documents/notes-tasks/calendar MCP servers, model cookbook, image gallery/editor, Docker packaging, primary-UI-surface decision — dashboard chat panel), Phase 20 done (multi-user accounts, admin-gated kill-switch reset/confirmation-approval, TOTP 2FA — off by default, opt in via `security.multi_user_enabled`). Phases 21-29 all done (self-hosted search fallback, cookbook v2, email triage, scheduled tasks + notifications, CalDAV sync, mobile PWA, model compare, API tokens/webhooks, themes/sessions/presets) — the §25 queue is closed in full, see `MASTER_PROMPT.md` §25.

## Quick start

```bash
pip install -e ".[dev]"
python -m jarvis setup          # one-time: configure provider API keys (all optional — skip for fully local mode)
python -m jarvis run --cli      # boots the whole app and drops you into a text chat loop
```

The dashboard URL (with its auth token) is printed on startup. See
`GETTING_STARTED.md` for the full walkthrough.

## Phases 13-16 (this update)

Four previously-queued feature phases (Master Prompt §21) are now built,
tested, and wired in wherever they need real credentials:

- **Phase 13 - Deep-Research report pipeline** (`jarvis/reports/research_report.py`):
  a rendering layer on top of the already-existing Research Agent
  (`jarvis/agents/research.py`'s new `research_and_report()`) that turns
  a research session into a standalone, saved Markdown/HTML report -
  never citing a source that wasn't actually retrieved.
- **Phase 14 - Documents + Notes/Tasks + Calendar MCP servers**:
  `jarvis/mcp/servers/documents_server.py` (path- and extension-scoped
  markdown/text co-editing, mirrors `FilesystemMCPServer`),
  `jarvis/mcp/servers/notes_tasks_server.py` (built entirely on Phase
  12's `MemoryStore`, per §0.12 - no new persistence tech), and
  `jarvis/mcp/servers/calendar_server.py` (the real Google Calendar API,
  `JARVIS_CALENDAR_OAUTH_TOKEN` - the deferral noted at §4.1 is now
  resolved). All three register in `JarvisApp._wire_phase14_servers()`;
  Calendar only registers when a real token is configured, same pattern
  as Search/Email.
- **Phase 15 - Model Cookbook** (`jarvis/models/cookbook.py`): read-only
  discovery over Ollama's own `/api/tags` API (never scraped) plus
  stdlib-only hardware detection, recommending an already-installed
  model - no new routing logic. A forced "Ollama unreachable" call
  raises `OllamaUnavailableError`, never a silently empty model list.
  Requires no new dependency.
- **Phase 16 - Image gallery/editor** (`jarvis/vision/gallery.py`): a
  thin persistence + listing layer over the existing `LCMRouter`, with a
  real Pillow-backed `crop()` (an optional `image` extra -
  `pip install -e ".[image]"`). Background-removal is a documented
  deferral (`remove_background()` raises `ImageEditingUnavailableError`)
  since no real local/cloud provider for it is wired in - never faked.
  Images persist via the same atomic-write + rotating-`.bak` pattern as
  `SkillsRegistry`/`LocalVectorStore`.
- **Phase 17 - Docker packaging** (`Dockerfile`, `docker-compose.yml`,
  `.env.example`): one-command `docker compose up`, non-root container
  user, secrets as environment variables only (never baked into the
  image). The Rust `hotpath` BM25 accelerator is deliberately not built
  into the image - it's an optional, profiling-triggered extra with an
  already-tested pure-Python fallback, not a base requirement.
- **Phase 18 - Primary UI surface decision** (`jarvis/ui/dashboard.py`,
  `jarvis/ui/server.py`): the local web dashboard is now the primary
  interaction surface, with a live chat panel (`POST /chat`) routed
  through the same `ConversationLoop` the `--cli` text loop and the voice
  pipeline already use - one turn-handling implementation, three thin
  front doors. See `MASTER_PROMPT.md` §24 for the full reasoning on why
  the dashboard (not voice-only, not a mobile companion) won.

56 new tests across `test_phase13_research_report.py`,
`test_phase14_documents_server.py`, `test_phase14_notes_tasks_server.py`,
`test_phase14_calendar_server.py`, `test_phase15_cookbook.py`, and
`test_phase16_gallery.py` (458/458 passing overall). See
`MASTER_PROMPT.md` §21 for each phase's full Definition of Done.

| Phase | What | Status |
|---|---|---|
| 0 | Config, logging hook, eventbus, init/supervisor, CI | ✅ done — 17/17 tests passing |
| 1 | MCP gateway + permission broker + first MCP server (filesystem) | ✅ done — out-of-scope call denial is a passing automated test (`test_gateway_rejects_out_of_scope_tool_call`) |
| 2 | Second MCP server (search/research, real API, no scraping) | ✅ done — 11 new tests: missing key / bad key / network-down / non-200 / malformed-response all raise typed errors, never an empty list; circuit breaker trips after 3 consecutive failures and short-circuits further calls |
| 3 | LLM hybrid switch + MoE router skeleton + basic RAG | ✅ done — hybrid switch + model-switcher (11 tests) + basic RAG (17 tests): content-aware chunking, hybrid dense+sparse retrieval with a reranking pass, TTL/freshness, redundant snapshot+backup vector store, and keyword-only fallback when the vector store is unavailable |
| 4 | STT/TTS with offline fallback | ✅ done — `STTRouter` (14 tests) and `TTSRouter` (14 tests), both the same hybrid-switch pattern as Phase 3's `ModelRouter`: cloud-preferred (Groq-Whisper / Azure Speech "Edge-TTS" voices), offline local-fallback (template Whisper/Kokoro backends), explicit provider selection never silently swapped. Both cloud and offline paths have passing tests, including a 200-with-empty-body TTS check (§0.2) and network-down fallback tests for both directions. |
| 5 | VLM + SAM for screen understanding | ✅ done — `VLMRouter` (17 tests) and `SAMRouter` (17 tests), the same hybrid-switch pattern applied twice more: cloud-preferred vision description (`CloudVLMProvider`, real multipart HTTP call, `JARVIS_VLM_API_KEY`) with offline local-fallback (`LocalVLMProvider`, zero-dependency placeholder), and cloud-preferred segmentation (`CloudSAMProvider`, `JARVIS_SAM_API_KEY`) with offline local-fallback (`LocalSAMProvider`, always returns a real non-empty region list, never nothing). A 200-with-empty-text VLM response is treated as a failure (§0.2 — no real image ever has an empty description); a 200-with-empty-regions SAM response is treated as a legitimate result, not a failure, since "nothing segmentable" is a real answer a segmentation model can give. Both feed Phase 7's Vision/Automation Agent and LAM later — this phase only builds the model-class seam (§4.1), not the agent yet. |
| 6 | Planner, Coding, Research, Analysis agents | ✅ done — sandbox built and tested *first* per §0.7: `jarvis/tests/test_phase6_shell_sandbox.py` (16 tests) proves all 4 sandbox layers (no shell interpreter ever runs → metacharacters/`$()` are inert; binary allowlist rejects shells/sudo/network clients; cwd is resolved-then-scope-checked, symlink escapes included; fresh network namespace + CPU/memory/nproc rlimits) *before* `jarvis/agents/coding.py` exists at all. Then 4 agents (15 more tests, `test_phase6_agents.py`): `PlannerAgent` (internal delegation only, no MCP scopes — concurrent task fan-out via `asyncio.gather`, one failing/unknown-capability subtask never cancels or hides its siblings), `CodingAgent` (filesystem+shell MCP, both scoped to its own project dir only), `ResearchAgent` (search MCP only — browser MCP is deferred to Phase 7's LAM, per §3), `AnalysisAgent` (read-only filesystem MCP + the Phase 3 `RAGPipeline` directly, since RAG is an in-process backend, not an MCP server). An end-to-end test wires the real Planner to real Coding/Research agents through the real gateway+broker, not fakes. |
| 7 | LAM + Vision/Automation Agent (desktop control) | ✅ done — 22 new tests, sandbox built and tested *first* per §0.7 (`test_phase7_automation_sandbox.py`, 16 tests) before `agents/vision_automation.py` was exercised at all (`test_phase7_agents.py`, 6 tests). All §10.2 mitigations implemented and tested, not just designed: **disposable sessions** (`AutomationMCPServer` gives every browser/input `resource` its own fresh backend instance, discarded on close, never reused — proven by asserting two sessions' backend instances and histories never overlap); **explicit per-session input-control grant** (`InputControlCenter.acquire`/`ensure_active` — a broker scope grant alone is never sufficient to move a mouse; every single input action re-checks a live session, not just once at acquire time); **a visible indicator** (`InputControlIndicator` — a real dependency-free HTML file re-rendered on every state change, resolving the §14 trigger check this phase forces rather than stubbing it out — see §14 note below); **a hard kill switch** (`KillSwitch` — trips immediately clear every active input session and the indicator via an `on_trip` hook, never auto-resets, and are re-checked on every subsequent input call so a trip mid-session stops it on the very next action). |
| 8 | Communication Agent + email/messaging MCP servers | ✅ done — 45 new tests across 4 files. Real provider APIs from day one (§0.3): `EmailMCPServer` (Gmail API - `drafts`/`drafts.send`/`messages.send`, `JARVIS_GMAIL_OAUTH_TOKEN`) and `MessagingMCPServer` (Slack `chat.postMessage`, `JARVIS_SLACK_BOT_TOKEN`, including a dedicated test for Slack's HTTP-200-but-`ok:false` failure shape - the exact "looks like success but isn't" pattern §0.2 warns about). `CommunicationAgent` enforces §5.1's "draft-then-confirm by default" end-to-end: every send drafts first, and only auto-sends when a recipient is *both* already-known (confirmed at least once before) *and* on the allowlist - a brand-new recipient always requires confirmation even if pre-listed on the allowlist, per §10.2 #3's literal wording. `ConfirmationQueue` (`jarvis/security/confirmation_queue.py`) resolves this phase's own §14 trigger check: a real confirm/reject surface, not just an internal API - approve/reject are terminal, and a real HTML file re-renders on every state change (same pattern as Phase 7's `InputControlIndicator`). `RateLimiter` (`jarvis/resilience/rate_limiter.py`) caps sends per rolling 60s window *at the MCP server*, so the cap holds even for confirmed sends and even if literally instructed to send hundreds at once (§10.2 #3) - drafting is exempt, since nothing left the system yet. Every draft/send, allowed or denied, lands in the same `gateway.call_log()` audit trail every other domain already uses (§10.5) - no new logging mechanism needed. |
| 9 | Fast-Response Agent (SLM), LCM image gen, MLM refinement | ✅ done — 3 new model-class seams + 1 new agent, 65 new tests across 5 files. **SLM** (`jarvis/models/slm/`): unlike every other §4.1 class, SLM has no cloud tier at all by design (§4.2: "always-warm, device-only") - `SLMRouter` only ever chooses between local providers, and separately exposes `is_trivial(text)`, the §4.2 "cheap on-device classifier [that] decides trivial-vs-not" (a word-count + escalation-keyword heuristic, injectable and swappable later). `FastResponseAgent` (`jarvis/agents/fast_response.py`) is the other "no MCP scopes" agent alongside the Planner (§5 table row 7: "None - device-local only") - it never subclasses the MCP-aware `Agent` base, since there's nothing for it to call through a gateway. A short-but-action-bearing request (e.g. "delete my files") is deliberately kept out of the trivial bucket by the keyword check, and both "not trivial" and "SLM itself failed" resolve to an explicit `handled=False` escalation, never a raised exception or a swallowed request (§0.2 applied to routing, not just tool calls). **LCM** (`jarvis/vision/lcm/`, router at `jarvis/vision/router/lcm_router.py`): the same cloud-preferred/local-fallback hybrid switch as VLM/SAM, applied to image generation - `CloudLCMProvider` (`JARVIS_LCM_API_KEY`) treats an HTTP-200-with-empty-image-bytes response as a failure, never a silent success (a real generation call never legitimately returns zero bytes, same reasoning as the VLM's empty-text check); `LocalLCMProvider` always returns a real, valid, decodable 1x1 PNG offline, never `b""` (same "real but trivial" idea as Phase 4 TTS's silent-but-valid WAV fallback). **MLM** (`jarvis/rag/mlm/`): "refinement" of the placeholder noted in Phase 3's `rag/embeddings.py` ("§4.1's MLM class") into an actual hybrid-switch model class with both of the table row's two capabilities - `embed()` and `classify()` - each with their own cloud/local automatic-and-explicit routing through `MLMRouter`. `LocalMLMProvider.embed()` reuses Phase 3's `HashingEmbedder` directly rather than duplicating it; `LocalMLMProvider.classify()` is a new deterministic keyword-overlap placeholder that always returns a real candidate label, even at zero overlap (a genuine low-confidence answer, not a failure). `MLMEmbedderAdapter` (`jarvis/rag/mlm/adapter.py`) bridges the async `MLMRouter` into `RAGPipeline`'s synchronous `Embedder` protocol - safe whether or not an event loop is already running on the calling thread - and, mirroring `RAGPipeline.query()`'s own vector-store-unavailable fallback one layer up, degrades to a local `HashingEmbedder` (loudly logged, never silent) rather than raising out of `embed()` if the MLM router is totally unavailable; verified end-to-end against a real `RAGPipeline` ingest+query, not just in isolation. |
| 10 | Device/backend split, Rust hot-path extraction | 🟨 partially triggered — the Rust hot-path half is done (§0.8's trigger fired: profiling `BM25Index.search()` at realistic RAG scale, see `rust/hotpath` below); the device/backend split (§2) is still deferred — no second device is real yet, so §0.9 says not to build it |
| 11 | Design and build the §14 UI/interaction layer properly | ✅ done — see `jarvis/ui/` and §14 note below |
| 12 | Memory & Skills persistence layer (cross-session memory + versioned, self-evolving skills) | ✅ done — see `jarvis/memory/` and §12 note below |
| 19 | Production Readiness & Wiring (real entrypoint, conversation loop, setup wizard, observability, cost guardrails, dashboard auth, backups) | ✅ done — run out-of-band, ahead of queued Phases 13–18; see `jarvis/boot/`, `jarvis/observability/`, and §19 note below |
| 17 | Docker packaging / one-command install | ✅ done — `Dockerfile` + `docker-compose.yml` + `.env.example`, 8 tests (7 static artifact checks + 1 real build/run smoke test, skipped where no Docker daemon exists) |
| 18 | Primary UI surface decision | ✅ done — dashboard (with a new live chat panel) is the primary surface, CLI and voice remain fully-supported secondary channels; see `MASTER_PROMPT.md` §24 |

Nothing below started until the phase above it is done, per the master
prompt's phase-gate rule. Phase 10's device/backend split remains
deferred (not started) per its own trigger condition - no second device
is real yet, so per §0.9 there is nothing to build there right now; that
half of the phase stays open and should be revisited only when that
assumption changes. Its other half - a profiler-proven CPU-bound hot path
(§0.8) - did fire: profiling `BM25Index.search()` at realistic RAG scale
found the full-corpus-rescore-per-query approach costing ~91ms/query,
almost entirely on documents that could never match. `sparse_retriever.py`
now fixes that at the Python level first (cached per-document term counts
+ a postings index that narrows candidates to only documents sharing a
query term - a correctness-preserving optimization, pinned down by
`test_search_results_unchanged_by_the_optimization`), and `rust/hotpath`
now carries the one remaining CPU-bound inner loop (`bm25_score`) as an
optional accelerator that is never a hard dependency - see its own module
doc comment and `jarvis/rag/_hotpath_bridge.py` for the fallback contract.

### §14 note (UI / interaction layer) - now resolved (Phase 11)
Phases 7 and 8 were each forced to resolve one row of §14.2's table to the
minimum honest degree their own Definition of Done required:
`InputControlIndicator` and `ConfirmationQueue` each render their own real,
dependency-free HTML file that changes with state. Phase 11 is what was
explicitly deferred at the time - designing and building the interaction
layer *properly* - and it's now done: `jarvis/ui/dashboard.py` renders one
unified control-center page combining the input-control indicator, the
kill switch (now with an actual pressable trip/reset control, closing
§14.2 row 3), the confirmation queue (approve/reject, closing row 2 for
every channel, not just email/messaging), and a live, merged audit-log
view over `PermissionBroker.audit_log()` + `MCPGateway.call_log()`
(closing row 4 - "not 'later' forever"). `jarvis/ui/server.py` serves it
over a small stdlib-only local HTTP server (no new dependency, per §0.8's
"don't add things speculatively" spirit) whose approve/reject/trip/reset
endpoints mutate the *real* security-layer objects directly - there is no
separate UI-side copy of that state to drift out of sync, and every
render re-reads live state so the page can never be a stale or fabricated
snapshot (§13 Phase 11's own Definition of Done calls that out as its own
§0.2 violation). This answers §14.3's "primary surface" question for this
build (a lightweight local web UI) without foreclosing a richer client
later, and without triggering §2's device/backend split, since it's
served from the same process rather than a separate deployable service.
15 new tests in `test_phase11_ui.py` cover both the pure-function renderer
and real HTTP requests against real objects (approve/reject/trip/reset,
404 on an unknown pending id, 409 on re-resolving an already-resolved
action - never a silent no-op, per §0.2).

### §12 note (Memory & Skills persistence) - Phase 12
Added after comparing this project against another self-hosted AI
workspace (Odysseus): persistent cross-session memory and versioned,
self-evolving skills were judged genuinely worth having; a documents/
notes/calendar/image-gallery surface was judged consumer-app polish, not
architecture, and was deliberately not copied - see `MASTER_PROMPT.md`
§21 for the full list of what was considered and deferred, and why.
`jarvis/memory/store.py`'s `MemoryStore` and `jarvis/memory/skills.py`'s
`SkillsRegistry` are both built entirely out of Phase 3's
already-bulletproofed `LocalVectorStore`/`BM25Index`/RRF-fusion rather
than a new database - a skill is never edited in place (`refine()`
always forks a new version and marks the old one superseded, with a full
`history()` lineage), and a fact's TTL/corruption-safe persistence
reuses the exact primary+backup snapshot logic RAG already had tested.
Both are optional, in-process fields on every agent (`agent.remember()`,
`agent.recall()`, `agent.find_skill()`, `agent.record_skill_outcome()`),
never MCP-gated, and the dashboard (§14) gained one small, live,
read-only "Memory & skills" section reporting counts. 31 new tests
across 5 files, 322/322 total passing. See `MASTER_PROMPT.md` §20 for
the full design writeup.

### §19 note (Production Readiness & Wiring) - Phase 19
A direct gap analysis against "is this actually usable and production-ready"
(independent of the Odysseus feature comparison in §21) found that every
phase through 12 built and tested a component in isolation, but nothing
ever assembled them into a process a person could actually start and talk
to. This phase closes that: `jarvis/boot/app.py`'s `JarvisApp` wires
config→logging→validation→security→MCP gateway→model router→memory/skills
→observability→UI into one process (`python -m jarvis run`); a real
conversation loop (`jarvis/boot/conversation.py`) strings STT/`FastResponseAgent`
/`ModelRouter`/TTS together end to end for the first time; `SecretsStore`
(`jarvis/config/secrets.py`) is the first real implementation of the
long-promised OS-keychain secrets storage; `validate_config()`
(`jarvis/config/validation.py`) fails fast at boot with every config
problem at once instead of three tool-calls deep into a task;
`run_setup_wizard()` (`python -m jarvis setup`) removes the "manually
export a dozen env vars" first-run friction; `CostTracker`
(`jarvis/resilience/cost_tracker.py`) adds a budget ceiling on cloud
spend as a fourth resilience axis alongside the permission broker,
circuit breaker, and rate limiter; `DashboardAuth`
(`jarvis/security/dashboard_auth.py`) closes the "dashboard can trip the
kill switch with zero authentication" gap while staying fully backward
compatible (auth is opt-in, `None` by default); `jarvis/observability/`
adds real structured/rotated logging, in-process metrics + a `/metrics`
endpoint, a `/healthz` health-check aggregator, and a bounded
crash/error-visibility ring buffer, all surfaced live on the dashboard;
`jarvis/memory/backup.py` adds scheduled, retained, timestamped backups
plus a schema-version marker on top of the existing snapshot/`.bak` pair.
`test_phase13_app_smoke.py` is the real end-to-end test: build → start →
answer a live conversation turn → hit the HTTP endpoints → stop → assert
memory/skills were snapshotted to disk. See `MASTER_PROMPT.md` §22 for
the full design writeup and the explicit list of what was deliberately
not built in this pass (a telemetry service, multi-user accounts, a
metrics exporter).

## Repo layout

```
jarvis/
  kernel/
    event_bus/    Phase 0 — async pub/sub, never-fail-silently by design
  boot/           Phase 0 — ServiceRegistry: supervises services, crash-recovery w/ backoff
                  Phase 19 — app.py (JarvisApp: the real assembled entrypoint) +
                  conversation.py (ConversationLoop: STT/FastResponseAgent/
                  ModelRouter/TTS strung into one "talk to it" experience)
  observability/  Phase 19 — MetricsRegistry (counters/gauges/timers, /metrics),
                  configure_logging (structured/rotated logs), HealthRegistry
                  (/healthz), ErrorReporter (bounded crash-visibility ring buffer)
  mcp/
    gateway/      Phase 1 — MCPGateway: every agent's only path to any tool
    servers/      Phase 1/2 — one MCP server per domain: filesystem (Phase 1),
                  search (Phase 2, real Brave Search API - set JARVIS_SEARCH_API_KEY,
                  never falls back to scraping — see §0.3), shell (Phase 6,
                  see below)
  memory/         Phase 12 — MemoryStore (persistent hybrid-recall fact memory)
                  + SkillsRegistry (versioned, self-evolving skills), both built
                  from Phase 3's RAG primitives rather than new persistence tech
                  Phase 19 — backup.py: BackupScheduler (periodic retained
                  timestamped backups) + schema-version marker on top of the
                  existing snapshot/.bak pair
  config/         Phase 0 — config.settings.Config, dot-path + env override
                  Phase 19 — secrets.py (SecretsStore: OS keyring / permission-
                  locked file fallback), validation.py (validate_config: fail
                  fast at boot with every problem at once), setup_wizard.py
                  (python -m jarvis setup)
  resilience/     Phase 2 — CircuitBreaker + retry-with-backoff (§11.3), used by
                  every external-API-backed MCP server going forward
                  Phase 19 — cost_tracker.py: CostTracker, a per-scope cloud-
                  spend budget ceiling, independent of the rate limiter
  security/       Phase 1 — PermissionBroker, the §10.1 central control point.
                  mcp/servers/shell_server.py (Phase 6) is the shell/terminal
                  MCP server §10.2 ranks as the single highest-risk
                  component - so, per §0.7, it shipped with its own
                  escape-attempt test suite (jarvis/tests/
                  test_phase6_shell_sandbox.py, 16 tests) before
                  agents/coding.py was allowed to exist. Four independent
                  layers, each tested on its own: (1) no shell interpreter
                  ever runs a command - argv is shlex-split and exec'd
                  directly, so `;`/`&&`/`|`/`$()` are inert literal text,
                  not interpreted; (2) a fixed binary allowlist that
                  excludes shells (sh/bash/zsh), sudo/su, and network
                  clients (curl/wget/ssh/nc) outright; (3) the working
                  directory is resolved (symlinks included) and must land
                  inside the granted project root, same check as the
                  filesystem server; (4) every call runs in a fresh Linux
                  network namespace (no route out - real TCP connects are
                  proven blocked, not mocked) under CPU-time/memory/
                  process-count rlimits. Honestly scoped as namespace+rlimit
                  sandboxing, not yet the full disposable container/VM §10.2
                  eventually wants - same "real thing now, swap in the
                  heavier version later" pattern as the local model/speech/
                  vision providers.
  models/
    providers/    Phase 3 — CloudModelProvider (real HTTP API) + LocalModelProvider
                  (offline, zero-dependency fallback; swap in a real local model
                  backend later without touching the router)
    router/       Phase 3 — ModelRouter: AUTOMATIC mode (cloud-preferred,
                  auto-falls-back to local on failure, response marked
                  `degraded=True`) and EXPLICIT mode (`route(prompt, model="x")`
                  - the model switcher: calls exactly that model, and if it
                  fails, raises rather than silently substituting a different
                  one, so a user's explicit model choice is never overridden.
                  `list_models()` reports every registered model + live health
                  for a UI-level switcher to read.
  rag/            Phase 3 — RAGPipeline (§6), the single entry point for the
                  rest of the system: content-aware chunking (code/table/prose
                  split differently, `chunker.py`), a zero-dependency
                  deterministic `HashingEmbedder` feeding a `LocalVectorStore`
                  (dense) alongside a pure-Python `BM25Index` (sparse), fused
                  with reciprocal-rank-fusion reranking (`reranker.py`) before
                  anything reaches an LLM's context. TTL/freshness is enforced
                  on both paths. The vector store snapshots to disk with a
                  rotating backup copy so a corrupted primary index is always
                  recoverable (§6's redundancy requirement, backend-object-
                  storage tier deferred per §0.9 until a second device is
                  real). If the vector store itself is unavailable, `query()`
                  degrades to keyword-only (BM25) results and logs a warning
                  — it never fails outright, and never silently returns []
                  when a keyword match exists (§0.2).
  speech/         Phase 4 — same hybrid-switch shape as models/router, applied
                  twice:
                    stt/  — GroqWhisperProvider (real multipart HTTP call to
                            Groq's Whisper endpoint, JARVIS_STT_API_KEY) +
                            LocalWhisperProvider (zero-dependency offline
                            placeholder - swap in whisper.cpp/faster-whisper
                            later)
                    tts/  — AzureEdgeTTSProvider (real HTTP call to the keyed
                            Azure Cognitive Services Speech REST endpoint
                            behind the neural "Edge" voices named in §7,
                            JARVIS_TTS_API_KEY; a 200 response with an empty
                            audio body is treated as a failure, not silent
                            success) + LocalKokoroTTSProvider (zero-dependency
                            offline placeholder emitting a real, valid silent
                            WAV - swap in kokoro-onnx later)
                    router/ — STTRouter + TTSRouter: AUTOMATIC cloud-preferred/
                            local-fallback with degraded=True marking,
                            EXPLICIT provider selection that never silently
                            swaps a caller's chosen provider.
  vision/         Phase 5 — same hybrid-switch shape as models/router and
                  speech/, applied to screen understanding:
                    vlm/  — CloudVLMProvider (real multipart HTTP call for
                            image description, JARVIS_VLM_API_KEY; a 200
                            with an empty description is treated as a
                            failure, not silent success) + LocalVLMProvider
                            (zero-dependency offline placeholder - swap in
                            LLaVA/Moondream later)
                    sam/  — CloudSAMProvider (real multipart HTTP call for
                            segmentation, JARVIS_SAM_API_KEY; a genuinely
                            empty region list from a real 200 is a valid
                            result, not a failure) + LocalSAMProvider
                            (zero-dependency offline placeholder that always
                            returns a real whole-image region, never
                            nothing - swap in segment-anything/MobileSAM
                            later)
                    router/ — VLMRouter + SAMRouter: AUTOMATIC cloud-
                            preferred/local-fallback with degraded=True
                            marking, EXPLICIT provider selection that never
                            silently swaps a caller's chosen provider.
                  Feeds the Vision/Automation Agent and LAM (Phase 7) -
                  this phase builds only the model-class seam (§4.1).
  agents/         Phase 6 — the four agents that don't need LAM or real-world
                  comms yet:
                    planner.py  — PlannerAgent: no MCP scopes of its own
                                  (§5: "None - internal delegation only").
                                  Sub-agents register already-scoped bound
                                  methods as named "capabilities";
                                  decompose()/run()/merge_results() fan a
                                  request out concurrently and always report
                                  completed vs. failed tasks separately -
                                  one bad/unknown-capability subtask never
                                  cancels or hides its siblings.
                    coding.py   — CodingAgent: filesystem (read+write) and
                                  shell MCP, both granted scoped to exactly
                                  its own project_dir - never "*".
                    research.py — ResearchAgent: search MCP only for now;
                                  browser MCP is deliberately not wired in
                                  until Phase 7's LAM delivers it (§3).
                                  research() runs multiple queries
                                  concurrently-ish (sequentially, keeps
                                  going past a failed sub-query), dedupes
                                  sources by URL, and reports errors
                                  alongside partial results rather than
                                  hiding them.
                    analysis.py — AnalysisAgent: read-only filesystem MCP +
                                  the Phase 3 RAGPipeline held directly (RAG
                                  is an in-process backend, not an MCP
                                  server, per §3's server list).
                  jarvis/mcp/servers/shell_server.py (below) is the other
                  half of this phase - built and its escape attempts tested
                  BEFORE coding.py was written, per §0.7.
  lam/            Phase 7 — LAM backends, the same hybrid-provider *shape*
                  as models/speech/vision (a Protocol + a zero-dependency
                  placeholder), applied to real-world action instead of
                  inference:
                    browser_backend.py — BrowserBackend protocol +
                            NullBrowserBackend (never opens a real browser;
                            deterministic, non-empty results, own history
                            per instance so session isolation is provable -
                            swap in Playwright later)
                    desktop_backend.py — DesktopBackend protocol +
                            NullDesktopBackend (never drives real hardware -
                            there's no honest offline-but-functional
                            equivalent for keystrokes/clicks the way a
                            silent WAV stands in for TTS - records
                            requested actions only; swap in pyautogui/
                            xdotool later)
                    input_control.py — InputControlCenter: the §10.2 #2
                            gate ("explicit per-session grant" *on top of*
                            the broker's scope check, not instead of it),
                            wired to the indicator and kill switch below so
                            a trip clears every active session immediately,
                            not just future ones.
  security/       (Phase 7 additions, alongside Phase 1's PermissionBroker)
                    kill_switch.py — KillSwitch: trip()/reset()/is_tripped(),
                            on_trip() hooks, never auto-resets.
                    input_indicator.py — InputControlIndicator: real
                            dependency-free HTML re-rendered on every state
                            change (§10.2, §14 trigger check - see the §14
                            note above).
  mcp/servers/
    automation_server.py — Phase 7 — AutomationMCPServer (domain
                            "automation"): browser.* actions (disposable
                            per-resource BrowserBackend) and input.*
                            actions (acquire/release/move/click/keypress,
                            gated by InputControlCenter on every call, not
                            just at acquire).
  agents/
    vision_automation.py — Phase 7 — VisionAutomationAgent: VLM+SAM held
                            directly (in-process, §4.1) for screen
                            understanding, automation MCP for browser/input
                            actions (never a direct backend call), with its
                            own agent-level check that input actions are
                            refused unless acquire_input_control() was
                            called on that exact instance first (defense in
                            depth on top of the server's own check).
    communication.py — Phase 8 — CommunicationAgent: email (draft ->
                            send_draft) + messaging (send) MCP scopes
                            granted "*" up front (no directory-style
                            scoping applies here, same reasoning as
                            ResearchAgent's search grant). Every
                            compose_email/send_message drafts or queues
                            first; only sends immediately when the
                            recipient/channel is both already-known
                            (confirmed at least once before) and on the
                            caller-supplied auto-send allowlist - a new
                            recipient always goes through confirmation
                            regardless of the allowlist (§5.1, §10.2 #3).
  mcp/servers/
    email_server.py — Phase 8 — EmailMCPServer (domain "email"): real
                            Gmail API (JARVIS_GMAIL_OAUTH_TOKEN), never
                            scraping (§0.3). draft/send_draft/send actions,
                            each failure mode (missing/rejected token,
                            network error, non-2xx, malformed response)
                            raising a distinct typed error - never an
                            empty result (§0.2). send_draft/send share a
                            RateLimiter (§10.2 #3); draft never counts
                            against it, since nothing has left the system.
    messaging_server.py — Phase 8 — MessagingMCPServer (domain
                            "messaging"): real Slack Web API
                            (JARVIS_SLACK_BOT_TOKEN, chat.postMessage).
                            Slack's HTTP-200-with-ok:false failure shape
                            gets its own dedicated handling/tests - a
                            classic §0.2 trap (looks like success, isn't).
                            No draft action here (Slack has no server-side
                            draft object); the draft-then-confirm gate for
                            messaging lives entirely in ConfirmationQueue.
  security/
    confirmation_queue.py — Phase 8 — ConfirmationQueue: the §14 trigger
                            check this phase is required to resolve - "a
                            real place for a human to see the draft and
                            confirm it", not a stub. submit/approve/reject
                            with terminal resolution (an already-resolved
                            action can't be re-resolved), plus a real
                            dependency-free HTML file re-rendered on every
                            state change, same pattern as Phase 7's
                            InputControlIndicator.
  resilience/
    rate_limiter.py — Phase 8 — RateLimiter: a sliding-window call cap
                            (§10.2 #3), held by the MCP server so it
                            applies to every send regardless of which path
                            (auto-send vs. human-confirmed) produced it.
  models/
    slm/            — Phase 9 — SLMProvider seam (base.py) + LocalSLMProvider
                            (local_provider.py, an always-warm zero-
                            dependency placeholder backend). No cloud tier
                            exists for this class by design (§4.2) - see
                            base.py's own docstring.
    slm/router.py   — Phase 9 — SLMRouter: chooses only between local
                            providers (no cloud-fallback split to make),
                            plus is_trivial(text) - the §4.2 "cheap
                            on-device classifier" - via an injectable
                            TriviaClassifier (HeuristicTriviaClassifier
                            shipped: short AND free of escalation
                            keywords, so a short-but-dangerous request
                            like "delete my files" is never misclassified
                            as trivial just for being short).
  agents/
    fast_response.py — Phase 9 — FastResponseAgent (§5 table row 7): no
                            MCP scopes ("None - device-local only"), same
                            "doesn't subclass agents.base.Agent" shape as
                            PlannerAgent. handle() checks is_trivial()
                            first; both "not trivial" and "SLM failed"
                            resolve to an explicit handled=False
                            escalation result, never an exception and
                            never a silently dropped request.
  vision/
    lcm/            — Phase 9 — LCMProvider seam (base.py): CloudLCMProvider
                            (real HTTP call, JARVIS_LCM_API_KEY - an
                            HTTP-200-with-empty-image-bytes response is
                            treated as a failure, never silent success)
                            + LocalLCMProvider (zero-dependency offline
                            placeholder emitting a real, valid, decodable
                            1x1 PNG - swap in a real local LCM checkpoint
                            later).
    router/lcm_router.py — Phase 9 — LCMRouter: same AUTOMATIC (cloud-
                            preferred/local-fallback, degraded=True
                            marking) / EXPLICIT (never silently swaps a
                            caller's chosen provider) shape as
                            VLMRouter/SAMRouter, applied to image
                            generation instead of description/segmentation.
  rag/
    mlm/            — Phase 9 — "refinement" of the §4.1 MLM class
                            placeholder noted in rag/embeddings.py into a
                            real hybrid-switch model class covering both
                            of the table row's capabilities:
                            CloudMLMProvider (real HTTP embed+classify
                            calls, JARVIS_MLM_API_KEY - an empty embedding
                            vector or an off-label classify response are
                            both treated as failures, never silent
                            successes) + LocalMLMProvider (embed() reuses
                            Phase 3's HashingEmbedder directly rather than
                            duplicating it; classify() is a new
                            deterministic keyword-overlap placeholder that
                            always returns a real candidate label, even at
                            zero overlap). mlm/router.py's MLMRouter is the
                            same AUTOMATIC/EXPLICIT hybrid shape as every
                            other §4.1 router, applied to both embed() and
                            classify(). mlm/adapter.py's
                            MLMEmbedderAdapter bridges the async
                            MLMRouter into RAGPipeline's synchronous
                            Embedder protocol (safe whether or not an
                            event loop is already running on the calling
                            thread) and degrades to a local
                            HashingEmbedder - loudly logged, never silent -
                            rather than raising out of embed() if the MLM
                            router is totally unavailable, mirroring
                            RAGPipeline.query()'s own vector-store-
                            unavailable fallback one layer up.
  reference/      Salvaged, NON-LIVE code from the prior build. Read its own README.
  tests/          Mirrors the phase structure above

rust/
  hotpath/        Phase 10 — carries exactly one real function, `bm25_score`
                  (`src/lib.rs`), promoted out of placeholder status once
                  profiling proved it CPU-bound in Python even after the
                  Python-level postings/cached-term-count rewrite in
                  `jarvis/rag/sparse_retriever.py`. Never a hard dependency —
                  `jarvis/rag/_hotpath_bridge.py` falls back to pure Python if
                  the extension isn't built or ever raises. Do not add further
                  logic here without its own profiler result. (§0.8)

jarvis/ui/        Phase 11 — the real §14 interaction layer (see §14 note
                  above): `dashboard.py` (pure render function) + `server.py`
                  (stdlib-only HTTP server exposing it, with real
                  approve/reject/trip/reset endpoints wired to the live
                  ConfirmationQueue/KillSwitch/InputControlIndicator/
                  PermissionBroker/MCPGateway objects — never a UI-side copy
                  of that state).
```

## Running it

```bash
pip install -e ".[dev]"
pytest -q
ruff check jarvis
```

To actually run the assembled application (Phase 19, not just its tests):

```bash
python -m jarvis setup        # first run only — configure provider API keys
python -m jarvis run          # starts the dashboard + all services, blocks until Ctrl-C
python -m jarvis run --cli    # same, plus a text conversation loop in this terminal
python -m jarvis healthcheck  # builds the app, prints health status, exits non-zero if unhealthy
```

Also installed as the `jarvis` console script (`pip install -e .` puts
`jarvis` on your `PATH`) — `jarvis run --cli` works identically to
`python -m jarvis run --cli`.

Rust crate (once you have a toolchain — this repo's CI builds it on every push):
```bash
cd rust/hotpath && cargo build && cargo test
```

## Rules this repo enforces mechanically, not just by convention

- **No merge without green tests.** CI runs `pytest -q` on every push (§0.1).
- **No silent tool failures.** `MCPGateway.call` either returns real data or
  raises `PermissionDenied`/`ToolExecutionError` — there is no path that
  returns an empty success (§0.2).
- **No god-files by default.** Soft ~300–400 line guideline; the largest
  file in `jarvis/` (excluding `reference/`) is `mcp/servers/shell_server.py`
  at 278 lines (§10.2's highest-risk component earns the most inline
  explanation of *why*, not just what) — still comfortably under the limit.
- **No dead code in the working tree.** `reference/` has an explicit
  expiry rule (see its README) instead of becoming a 15th archive folder.
- **MCP from day one.** The very first tool (filesystem) already goes
  through `MCPGateway` + `PermissionBroker` — nothing bypasses it, so there's
  no later migration to do (§0.6).
- **Rust is opt-in, not default.** `rust/hotpath` now carries one real,
  profiler-justified function (`bm25_score`); the pure-Python path it
  accelerates stays fully correct and fully tested on its own, and nothing
  else moves into the crate without its own profiling result (§0.8).
