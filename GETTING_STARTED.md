# Getting started with JARVIS-AI-OS

This is the short version: install it, add your keys (optional), run it,
talk to it. For the full architecture spec, see `MASTER_PROMPT.md` — that
document is written for a developer/reviewer, not for a first run.

## 1. Install

Requires Python 3.11+.

```bash
git clone <this repo>
cd jarvis-ai-os
pip install -e ".[dev]"
```

Optional: install the `keyring` extra if you want your API keys stored in
your OS keychain (macOS Keychain / Windows Credential Manager / Linux
Secret Service) instead of a permission-locked local file:

```bash
pip install -e ".[keyring]"
```

### Or: run it in Docker (one command)

If you'd rather not install Python locally at all:

```bash
cp .env.example .env   # fill in any API keys you have — all optional
docker compose up
```

This builds the image and starts JARVIS with a persistent named volume
for its data directory. The dashboard is published at
`http://localhost:8080/` (override the host port with `JARVIS_HOST_PORT`
in `.env`). Check `docker compose logs -f jarvis` for the dashboard's
access token, printed the same way as a bare-metal run. See `Dockerfile`
and `docker-compose.yml` for what's actually running — a single
container, no extra services, secrets passed as environment variables
only and never baked into the image.

## 2. Configure your API keys (optional)

JARVIS runs fully offline with zero keys — it just won't be very smart.
To connect a real cloud model/speech/search provider, run the setup
wizard:

```bash
python -m jarvis setup
```

It will ask for (all optional — press Enter to skip any of them):

- **Cloud LLM provider API key** — set as `JARVIS_MODEL_API_KEY` if you'd
  rather use an environment variable instead of the wizard.
- **Cloud speech-to-text API key** (`JARVIS_STT_API_KEY`)
- **Cloud text-to-speech API key** (`JARVIS_TTS_API_KEY`)
- **Web search provider API key** (`JARVIS_SEARCH_API_KEY`)

You can re-run `python -m jarvis setup` any time to add a key you skipped
the first time — it won't ask again about a key you've already set.

An environment variable of the matching name always overrides whatever
was saved by the wizard, so CI/containers can configure JARVIS without
ever running the interactive wizard at all.

## 3. Run it

```bash
python -m jarvis run --cli
```

This starts the whole system — security layer, MCP gateway, model
router, memory, observability, and the dashboard — and drops you into a
text conversation loop right in this terminal. Type a message, get a
response, type `exit` to quit.

The dashboard's URL (with its access token already included) is printed
on startup, e.g.:

```
Starting JARVIS. Dashboard: http://127.0.0.1:51423/?token=...
```

Open that link in a browser to see the live control center: pending
confirmations, the kill switch, memory/skills counts, system health, and
a **chat panel** — the dashboard is JARVIS's primary interaction surface
(see `MASTER_PROMPT.md` §24 for the reasoning), so you can talk to it
right there instead of needing `--cli` or a voice setup. The terminal
loop and voice pipeline remain fully supported for scripting/headless use
and hands-free use respectively — all three call the same conversation
loop underneath.

If you'd rather run without the terminal chat loop (dashboard only, e.g.
as a background service):

```bash
python -m jarvis run
```

Stop either with `Ctrl-C` — JARVIS snapshots its memory and skills to
disk before it exits, so nothing from the session is lost.

## 4. Check it's healthy

```bash
python -m jarvis healthcheck
```

Prints an overall status (`healthy` / `degraded` / `unhealthy`) plus each
individual check, and exits with a non-zero status code if anything's
wrong — this is what you'd wire into a process supervisor's health probe.

## Where things are stored

By default, everything lives under `~/.jarvis/`:

- `~/.jarvis/secrets.env` — your API keys, if you skipped the `keyring`
  extra (permission-locked, readable only by you)
- `~/.jarvis/memory.snapshot` / `skills.snapshot` — persistent memory and
  skills
- `~/.jarvis/backups/` — periodic, retained backup snapshots
- `~/.jarvis/pending.html` / `indicator.html` — the live status pages the
  dashboard is built from

Pass `--data-dir /somewhere/else` to `python -m jarvis run` to use a
different location.

## Troubleshooting

**"JARVIS cannot start — configuration is invalid"** — the error message
lists every problem found, all at once. Fix each line and try again; the
most common one is no model provider configured at all, which
`python -m jarvis setup` fixes.

**Dashboard shows "Unauthorized"** — you're missing the `?token=...` from
the URL that was printed on startup. Copy the full URL, token included.

**Nothing answers in the CLI loop** — run `python -m jarvis healthcheck`
first; if `model_router` reports `degraded`, you're running in
local-only mode (no cloud key configured), which still works but gives
much simpler answers than a real cloud model.
