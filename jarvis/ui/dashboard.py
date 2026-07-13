"""
Unified dashboard renderer (Master Prompt §14, §13 Phase 11; re-skinned
and given a proper Settings modal in Phase 31, §25).

Pure function(s) of live component state -> HTML string. Deliberately has
no server-framework dependency and no persistence of its own: every call
re-reads `ConfirmationQueue`, `InputControlIndicator`, `KillSwitch`, and
the audit sources (`PermissionBroker`, `MCPGateway`) fresh, so the page a
human loads can never be a stale or fabricated snapshot (§13 Phase 11's
own Definition of Done calls that out explicitly as its own §0.2
violation) - it is either the real current state or the request fails.
"""
from __future__ import annotations

from html import escape
from typing import Iterable

from urllib.parse import quote

from jarvis.mcp.gateway.gateway import MCPGateway, ToolCallRecord
from jarvis.memory.skills import SkillsRegistry
from jarvis.memory.store import MemoryStore
from jarvis.models.router.model_router import ModelRouter, ModelStatus
from jarvis.observability.error_reporter import ErrorReporter
from jarvis.observability.health import HealthRegistry
from jarvis.observability.metrics import MetricsRegistry
from jarvis.security.confirmation_queue import ConfirmationQueue, PendingAction
from jarvis.security.input_indicator import InputControlIndicator
from jarvis.security.kill_switch import KillSwitch
from jarvis.security.permission_broker import AuditRecord, PermissionBroker
from jarvis.ui.pwa import render_registration_script


def _with_token(path: str, token: str | None) -> str:
    """Phase 13 (§22.9): when dashboard auth is enabled, every form action
    and link this module renders must carry the token forward, or a
    person using the auth-protected dashboard through a browser would hit
    a 401 on their very first click. `token=None` (auth disabled, the
    historical default) leaves every URL untouched."""
    if token is None:
        return path
    separator = "&" if "?" in path else "?"
    return f"{path}{separator}token={quote(token)}"

_STYLE = """
/* ---- Odysseus-parity HUD design system (Phase 31, §25) ----------------
   A real visual match for pewdiepie-archdaemon/odysseus's dashboard -
   terminal/monospace type, its dark red-on-#282c34 palette (and light
   counterpart), plus a proper tabbed Settings modal in the same shape as
   Odysseus's `#settings-modal` / `.settings-sidebar` / `.settings-panels`
   - taken further into HUD territory (bracket-framed panels, a radar
   pulse on the health pill, live badge counts on nav items). Every
   selector below either targets a NEW shell element (`.app-shell`,
   `.sidebar`, `.topbar`, `.pill`, `.modal`, ...) introduced in
   `render_dashboard`'s markup, or re-styles an EXISTING class
   (`.indicator`, `.killswitch`, `button.approve`, `table`, ...) in
   place - no render_* function's class names changed, so this is still
   a pure presentation layer over the exact same live-state markup. */
:root{
  --bg:#282c34; --bg-elev:#1e222a; --card:#20242c; --card-border:#355a66;
  --text:#c8d8e4; --text-dim:#7c93a0; --accent:#e06c75; --accent-soft:#e06c7522;
  --ok:#50fa7b; --warn:#f0ad4e; --danger:#ff4444; --radius:8px;
  --shadow:0 8px 28px rgba(0,0,0,.45); --sidebar-w:236px; --topbar-h:58px;
  --font-mono:'Fira Code','JetBrains Mono',ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
}
body[data-theme="light"]{
  --bg:#f5f5f5; --bg-elev:#ffffff; --card:#ffffff; --card-border:#c7ccd3;
  --text:#2b2b2b; --text-dim:#5f6672; --accent:#c0392b; --accent-soft:#c0392b14;
  --shadow:0 8px 24px rgba(20,30,60,.08);
}
*{box-sizing:border-box}
body{
  font-family:var(--font-mono); background:var(--bg); color:var(--text); margin:0; min-height:100vh;
  transition:background .2s ease,color .2s ease; position:relative;
}
body::before{
  content:"";position:fixed;inset:0;pointer-events:none;z-index:0;
  background:repeating-linear-gradient(0deg,rgba(255,255,255,.025) 0 1px,transparent 1px 3px);
}
a{color:var(--accent)}
h1{margin:0;font-size:1.1em;font-weight:600;letter-spacing:.02em}
h2{font-size:.76em;text-transform:uppercase;letter-spacing:.1em;color:var(--text-dim);
   margin:0 0 14px;font-weight:700;display:flex;align-items:center;gap:8px}
h2::before{content:"";width:8px;height:8px;border:1px solid var(--accent);transform:rotate(45deg);
   flex:0 0 auto}
h3{font-size:.82em;text-transform:uppercase;letter-spacing:.08em;color:var(--text-dim);margin:0 0 14px}
.app-shell{display:flex;min-height:100vh;position:relative;z-index:1}
.sidebar{
  width:var(--sidebar-w);flex:0 0 var(--sidebar-w);background:var(--bg-elev);
  border-right:1px solid var(--card-border);padding:18px 12px;position:sticky;top:0;
  height:100vh;overflow-y:auto;display:flex;flex-direction:column;
}
.brand{font-weight:700;font-size:1.05em;letter-spacing:.04em;padding:6px 10px 20px;
  display:flex;align-items:center;gap:8px;text-transform:uppercase}
.brand .dot{width:9px;height:9px;border-radius:50%;background:var(--ok);
  box-shadow:0 0 8px var(--ok);animation:pulse-dot 2.2s ease-in-out infinite}
@keyframes pulse-dot{0%,100%{opacity:1}50%{opacity:.35}}
.nav-links{display:flex;flex-direction:column;flex:1;min-height:0}
.nav-link,.nav-link-btn{
  display:flex;align-items:center;gap:10px;padding:9px 12px;border-radius:6px;
  font-size:.85em;color:var(--text-dim);text-decoration:none;margin-bottom:2px;
  transition:background .15s ease,color .15s ease;border-left:2px solid transparent;
  width:100%;text-align:left;background:transparent;border:none;border-left:2px solid transparent;
  font-family:inherit;cursor:pointer;
}
.nav-link:hover,.nav-link-btn:hover{background:var(--accent-soft);color:var(--text);
  border-left-color:var(--accent)}
.nav-badge{margin-left:auto;background:var(--danger);color:#fff;border-radius:999px;
  font-size:.68em;font-weight:700;padding:1px 6px;min-width:16px;text-align:center}
.nav-spacer{flex:1}
.nav-divider{height:1px;background:var(--card-border);margin:8px 6px}
.main{flex:1;min-width:0;display:flex;flex-direction:column}
.topbar{
  height:var(--topbar-h);flex:0 0 var(--topbar-h);display:flex;align-items:center;
  justify-content:space-between;padding:0 24px;border-bottom:1px solid var(--card-border);
  background:var(--bg-elev);position:sticky;top:0;z-index:5;backdrop-filter:blur(10px);
}
.topbar-right{display:flex;align-items:center;gap:14px}
.pill{
  position:relative;padding:5px 12px;border-radius:999px;font-size:.74em;font-weight:700;
  letter-spacing:.04em;text-transform:uppercase;background:var(--card);
  border:1px solid var(--card-border);color:var(--text-dim);
}
.pill.healthy{color:var(--ok);border-color:var(--ok)}
.pill.healthy::before{content:"";position:absolute;inset:-3px;border-radius:999px;
  border:1px solid var(--ok);opacity:.6;animation:radar 2.4s ease-out infinite}
@keyframes radar{0%{transform:scale(.85);opacity:.7}100%{transform:scale(1.5);opacity:0}}
.pill.degraded{color:var(--warn);border-color:var(--warn)}
.pill.unhealthy{color:var(--danger);border-color:var(--danger)}
.clock{font-variant-numeric:tabular-nums;color:var(--text-dim);font-size:.82em}
.icon-btn{
  background:var(--card);border:1px solid var(--card-border);color:var(--text-dim);
  border-radius:6px;width:32px;height:32px;display:inline-flex;align-items:center;
  justify-content:center;font-size:1em;cursor:pointer;padding:0;
}
.icon-btn:hover{color:var(--text);border-color:var(--accent)}
.content{padding:24px;max-width:1100px;display:grid;grid-template-columns:repeat(auto-fit,minmax(360px,1fr));
  gap:18px;align-content:start}
section{
  position:relative;background:var(--card);border:1px solid var(--card-border);
  border-radius:var(--radius);padding:18px 20px;box-shadow:var(--shadow);
  animation:rise .25s ease both;
}
section::before,section::after{
  content:"";position:absolute;width:10px;height:10px;border:2px solid var(--accent);
  opacity:.55;top:-1px;
}
section::before{left:-1px;border-right:none;border-bottom:none}
section::after{right:-1px;border-left:none;border-bottom:none}
section.span-2{grid-column:span 2}
@keyframes rise{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}
.indicator{padding:10px 14px;border-radius:var(--radius);font-weight:600;font-size:.92em}
.indicator.active{background:linear-gradient(135deg,#7d1f1f,#e06c75);color:#fff}
.indicator.idle{background:var(--bg-elev);color:var(--text-dim);border:1px solid var(--card-border)}
.killswitch{padding:10px 14px;border-radius:var(--radius);font-weight:600;margin-top:10px;font-size:.92em}
.killswitch.tripped{background:linear-gradient(135deg,#7d1f1f,#c0392b);color:#fff;animation:tripped-glow 1.6s ease-in-out infinite}
@keyframes tripped-glow{0%,100%{box-shadow:0 0 0 rgba(255,68,68,0)}50%{box-shadow:0 0 16px rgba(255,68,68,.55)}}
.killswitch.armed{background:var(--accent-soft);color:var(--ok)}
form.inline{display:inline}
button{
  cursor:pointer;border:none;border-radius:6px;padding:8px 14px;margin:4px 4px 0 0;
  color:#fff;font-size:.85em;font-weight:600;transition:filter .15s ease,transform .1s ease;
  font-family:inherit;
}
button:hover{filter:brightness(1.15)}
button:active{transform:scale(.97)}
button.approve{background:var(--ok);color:#06231a}
button.reject{background:var(--danger)}
button.trip{background:var(--danger)}
button.reset{background:var(--accent)}
ul.pending{list-style:none;padding:0;margin:0}
li.pending-item{background:var(--bg-elev);border:1px solid var(--card-border);padding:12px 14px;
                 margin:0 0 10px;border-radius:var(--radius);font-size:.9em}
li.pending-item:last-child{margin-bottom:0}
.no-pending{color:var(--text-dim);font-size:.9em;margin:0}
table{width:100%;border-collapse:collapse;font-size:.85em}
th{text-align:left;padding:6px 8px;color:var(--text-dim);font-weight:600;
   border-bottom:1px solid var(--card-border);font-size:.76em;text-transform:uppercase;letter-spacing:.05em}
td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--card-border)}
.denied{color:var(--danger);font-weight:600}
.allowed{color:var(--ok);font-weight:600}
.healthy{color:var(--ok);font-weight:600}
.degraded{color:var(--warn);font-weight:600}
.unhealthy{color:var(--danger);font-weight:600}
.model-row{display:flex;align-items:center;justify-content:space-between;
  padding:8px 0;border-bottom:1px solid var(--card-border);font-size:.9em}
.model-row:last-child{border-bottom:none}
.model-name{font-weight:600}
.model-tag{font-size:.7em;color:var(--text-dim);text-transform:uppercase;letter-spacing:.05em}
.badge-default{background:var(--accent-soft);color:var(--accent);border-radius:999px;
  padding:2px 8px;font-size:.66em;font-weight:700;margin-left:6px;text-transform:uppercase}
.modal{position:fixed;inset:0;z-index:50;background:rgba(6,8,12,.6);
  display:flex;align-items:center;justify-content:center;padding:20px}
.modal.hidden{display:none}
.modal-content.settings-modal-content{
  width:min(760px,94vw);max-height:82vh;background:var(--card);color:var(--text);
  border:1px solid var(--card-border);border-radius:var(--radius);box-shadow:var(--shadow);
  display:flex;flex-direction:column;overflow:hidden;
}
.modal-header{display:flex;align-items:center;justify-content:space-between;
  padding:14px 18px;border-bottom:1px solid var(--card-border)}
.modal-header h4{margin:0;font-size:.95em;letter-spacing:.02em}
.close-btn{background:transparent;color:var(--text-dim);font-size:1em;padding:4px 8px}
.close-btn:hover{color:var(--danger)}
.settings-layout{display:flex;flex:1;min-height:0}
.settings-sidebar{width:196px;flex:0 0 196px;border-right:1px solid var(--card-border);
  padding:10px;overflow-y:auto}
.settings-nav-item{display:block;width:100%;text-align:left;background:transparent;
  border:none;border-left:2px solid transparent;color:var(--text-dim);padding:8px 10px;
  border-radius:6px;font-size:.82em;margin-bottom:2px;font-family:inherit;cursor:pointer}
.settings-nav-item:hover{color:var(--text)}
.settings-nav-item.active{background:var(--accent-soft);color:var(--text);border-left-color:var(--accent)}
.settings-sidebar-divider{height:1px;background:var(--card-border);margin:8px 4px}
.settings-sidebar-label{font-size:.66em;text-transform:uppercase;color:var(--text-dim);
  padding:6px 10px;letter-spacing:.07em}
.settings-panels{flex:1;padding:18px 20px;overflow-y:auto}
.settings-panel.hidden{display:none}
.settings-row{display:flex;align-items:center;gap:10px;margin-bottom:14px;flex-wrap:wrap}
.settings-label{width:110px;flex:0 0 auto;color:var(--text-dim);font-size:.82em}
.settings-note{color:var(--text-dim);font-size:.85em;margin:0}
@media (max-width: 900px){
  .app-shell{flex-direction:column}
  .sidebar{width:100%;flex:none;height:auto;position:static;border-right:none;
    border-bottom:1px solid var(--card-border);display:flex;overflow-x:auto;
    align-items:center;padding:10px 12px;gap:4px}
  .brand{padding:0 10px;flex:0 0 auto}
  .nav-links{flex-direction:row}
  .nav-link,.nav-link-btn{white-space:nowrap;flex:0 0 auto;border-left:none;border-bottom:2px solid transparent}
  .nav-link:hover,.nav-link-btn:hover{border-left:none;border-bottom-color:var(--accent)}
  .nav-spacer{display:none}
  .nav-divider{display:none}
  .content{grid-template-columns:1fr;padding:16px}
  section.span-2{grid-column:span 1}
  .settings-layout{flex-direction:column}
  .settings-sidebar{width:100%;flex:none;border-right:none;border-bottom:1px solid var(--card-border);
    display:flex;overflow-x:auto;white-space:nowrap}
}
@media (max-width: 600px){
  button{padding:12px 18px;font-size:1rem;min-height:44px;min-width:44px}
  input[type=text],input[type=password]{
    font-size:16px;padding:10px;width:100%;box-sizing:border-box;margin:4px 0
  }
  li.pending-item form.inline{display:block;margin:6px 0}
  li.pending-item button{width:100%}
  .killswitch form.inline button{width:100%}
  table{display:block;overflow-x:auto;white-space:nowrap;-webkit-overflow-scrolling:touch}
  #chat-input{width:100% !important;box-sizing:border-box;margin-bottom:8px}
  #chat-send{width:100%}
  .topbar{padding:0 14px}
  .modal-content.settings-modal-content{max-height:92vh}
}
.theme-toggle select{padding:6px 10px;border-radius:6px;border:1px solid var(--card-border);
  background:var(--bg-elev);color:var(--text);font-family:inherit}

/* ---- Chat panel (Phase 31) ---- */
.chat-container{display:flex;flex-direction:column;height:100%}
.chat-log{
  background:var(--bg-elev);border:1px solid var(--card-border);border-radius:10px;
  padding:10px 14px;max-height:320px;overflow-y:auto;margin-bottom:10px;font-size:.9em;
  display:flex;flex-direction:column;gap:8px;
}
.chat-log:empty::before{
  content:'Start a conversation...';color:var(--text-dim);font-style:italic;
}
.chat-msg{display:flex;flex-direction:column;gap:2px;animation:rise .2s ease both}
.chat-msg-user{align-items:flex-end}
.chat-msg-assistant{align-items:flex-start}
.chat-bubble{
  max-width:85%;padding:8px 12px;border-radius:10px;font-size:.9em;line-height:1.5;
  word-wrap:break-word;
}
.chat-msg-user .chat-bubble{
  background:var(--accent-soft);color:var(--text);border-bottom-right-radius:2px;
}
.chat-msg-assistant .chat-bubble{
  background:var(--bg-elev);color:var(--text);border:1px solid var(--card-border);border-bottom-left-radius:2px;
}
.chat-meta{font-size:.68em;color:var(--text-dim);padding:0 4px}
.chat-meta-user{text-align:right}
.chat-meta-assistant{text-align:left}
.chat-input-bar{display:flex;gap:8px}
.chat-input-bar input{flex:1}
.chat-thinking{
  display:flex;align-items:center;gap:6px;padding:6px 10px;color:var(--text-dim);font-size:.82em;
}
.chat-thinking-dots{display:flex;gap:3px}
.chat-thinking-dots span{
  width:6px;height:6px;border-radius:50%;background:var(--text-dim);
  animation:think-bounce 1.2s ease-in-out infinite;
}
.chat-thinking-dots span:nth-child(2){animation-delay:.15s}
.chat-thinking-dots span:nth-child(3){animation-delay:.3s}
@keyframes think-bounce{0%,80%,100%{transform:translateY(0)}40%{transform:translateY(-6px)}}
.chat-error{color:var(--danger);font-size:.85em;padding:4px 0}
"""


def _fmt_time(ts: float) -> str:
    import datetime

    return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def _render_theme_toggle(theme: str, token: str | None) -> str:
    """Phase 29 (§25): a plain `<select>` + auto-submitting form posting
    to `/preferences/theme` - deliberately not admin-gated (cosmetic-only,
    §29's own scope note says this phase touches none of the
    agent/security/model-routing kernel, same reasoning kill-switch
    *trip* already uses for "no gate needed on something this low-risk").
    """
    action = _with_token("/preferences/theme", token)
    options = "".join(
        f"<option value='{escape(value)}'{' selected' if value == theme else ''}>{escape(value.capitalize())}</option>"
        for value in ("system", "light", "dark")
    )
    return (
        f"<form class='theme-toggle inline' method='post' action='{action}'>"
        f"<select name='theme' onchange='this.form.submit()'>{options}</select>"
        "</form>"
    )


def _render_indicator(indicator: InputControlIndicator, kill_switch: KillSwitch, token: str | None) -> str:
    state = indicator.snapshot()
    if state.active:
        indicator_html = (
            f'<div class="indicator active">\u26a0 INPUT CONTROL ACTIVE '
            f'&mdash; agent "{escape(state.agent_id or "")}" '
            f"(session {escape(state.session_id or '')})</div>"
        )
    else:
        indicator_html = '<div class="indicator idle">Input control idle</div>'

    tripped = kill_switch.is_tripped()
    if tripped:
        ks_html = (
            '<div class="killswitch tripped">KILL SWITCH TRIPPED &mdash; '
            "all input-control actions are blocked</div>"
            f'<form class="inline" method="post" action="{_with_token("/kill-switch/reset", token)}">'
            '<button type="submit" class="reset">Reset kill switch</button></form>'
        )
    else:
        ks_html = (
            '<div class="killswitch armed">Kill switch armed (not tripped)</div>'
            f'<form class="inline" method="post" action="{_with_token("/kill-switch/trip", token)}">'
            '<button type="submit" class="trip">Trip kill switch now</button></form>'
        )
    return f"<section id='security'><h2>Input control</h2>{indicator_html}{ks_html}</section>"


def _render_pending(pending: Iterable[PendingAction], token: str | None) -> str:
    pending = list(pending)
    if not pending:
        return (
            "<section id='confirmations'><h2>Pending confirmations</h2>"
            '<p class="no-pending">No actions awaiting confirmation.</p></section>'
        )
    items = []
    for p in pending:
        approve_url = _with_token(f"/confirmations/{escape(p.id)}/approve", token)
        reject_url = _with_token(f"/confirmations/{escape(p.id)}/reject", token)
        items.append(
            "<li class='pending-item'>"
            f"<strong>{escape(p.channel)}</strong> via agent <code>{escape(p.agent_id)}</code>"
            f"<br>{escape(p.summary)}"
            f"<br><small>id: {escape(p.id)}</small><br>"
            f"<form class='inline' method='post' action='{approve_url}'>"
            "<button type='submit' class='approve'>Approve</button></form>"
            f"<form class='inline' method='post' action='{reject_url}'>"
            "<button type='submit' class='reject'>Reject</button></form>"
            "</li>"
        )
    return f"<section id='confirmations'><h2>Pending confirmations</h2><ul class='pending'>{''.join(items)}</ul></section>"


def _merged_audit_rows(
    permission_broker: PermissionBroker, mcp_gateway: MCPGateway | None
) -> list[tuple[float, str]]:
    """Every permission check and every MCP tool call, one combined,
    time-ordered feed - a human reviewing the audit log (§10.5) should not
    have to check two separate logs to see what an agent actually did."""
    rows: list[tuple[float, str]] = []

    record: AuditRecord
    for record in permission_broker.audit_log():
        status = "allowed" if record.allowed else "denied"
        rows.append(
            (
                record.timestamp,
                f"<tr><td>{_fmt_time(record.timestamp)}</td><td>permission check</td>"
                f"<td>{escape(record.agent_id)}</td><td>{escape(record.scope)}</td>"
                f"<td class='{status}'>{status}</td></tr>",
            )
        )

    if mcp_gateway is not None:
        call: ToolCallRecord
        for call in mcp_gateway.call_log():
            status = "allowed" if call.allowed and not call.error else "denied"
            detail = f"{call.domain}.{call.action}:{call.resource}"
            if call.error:
                detail += f" ({escape(call.error)})"
            rows.append(
                (
                    call.timestamp,
                    f"<tr><td>{_fmt_time(call.timestamp)}</td><td>MCP tool call</td>"
                    f"<td>{escape(call.agent_id)}</td><td>{detail}</td>"
                    f"<td class='{status}'>{status}</td></tr>",
                )
            )

    rows.sort(key=lambda pair: pair[0], reverse=True)
    return rows


def _render_audit(
    permission_broker: PermissionBroker, mcp_gateway: MCPGateway | None, limit: int = 50
) -> str:
    rows = _merged_audit_rows(permission_broker, mcp_gateway)[:limit]
    if not rows:
        body = '<p class="no-pending">No permission checks or tool calls logged yet.</p>'
    else:
        table_rows = "".join(html for _, html in rows)
        body = (
            "<table><thead><tr><th>Time</th><th>Type</th><th>Agent</th>"
            f"<th>Detail</th><th>Result</th></tr></thead><tbody>{table_rows}</tbody></table>"
        )
    return f"<section id='audit'><h2>Audit log (most recent {limit})</h2>{body}</section>"


def _render_memory(memory: MemoryStore | None, skills: SkillsRegistry | None) -> str:
    """Read-only, live counts only (Phase 12, §21) - this is the control
    center's safety-surface job (§11.3), not a memory-browsing UI. Both
    args are optional and re-read fresh on every call; a `None` renders an
    honest "not configured" line rather than a fabricated zero (§0.2)."""
    if memory is None and skills is None:
        return ""
    mem_line = (
        f"<p>{len(memory)} remembered fact(s)</p>" if memory is not None
        else "<p class='no-pending'>Memory store not configured.</p>"
    )
    if skills is not None:
        skills_line = (
            f"<p>{skills.active_count()} active skill(s), {len(skills)} version(s) total</p>"
        )
    else:
        skills_line = "<p class='no-pending'>Skills registry not configured.</p>"
    return f"<section id='memory'><h2>Memory &amp; skills</h2>{mem_line}{skills_line}</section>"


def _render_models(model_router: "ModelRouter | None") -> str:
    """Phase 30 (§4.1/§4.2): a live, read-only view of `ModelRouter.list_models()`
    - the same registered-provider/circuit-breaker state the router itself
    uses to decide automatic fallback. `model_router=None` (not wired in
    by the caller) renders the same honest "not configured" line every
    other optional panel here uses, never a fabricated model list."""
    if model_router is None:
        return "<section id='models'><h2>Model router</h2><p class='no-pending'>Model router not configured.</p></section>"

    statuses: list[ModelStatus] = model_router.list_models()
    if not statuses:
        return "<section id='models'><h2>Model router</h2><p class='no-pending'>No models registered.</p></section>"

    rows = []
    for status in statuses:
        health_class = "healthy" if status.healthy else "unhealthy"
        health_label = "healthy" if status.healthy else "circuit open"
        default_badge = "<span class='badge-default'>default</span>" if status.is_default else ""
        rows.append(
            "<div class='model-row'>"
            f"<div><span class='model-name'>{escape(status.name)}</span>{default_badge}"
            f"<div class='model-tag'>{escape(status.tier)}</div></div>"
            f"<span class='{health_class}'>{health_label}</span>"
            "</div>"
        )
    return f"<section id='models'><h2>Model router</h2>{''.join(rows)}</section>"


def _render_observability(
    health: HealthRegistry | None,
    metrics: MetricsRegistry | None,
    error_reporter: ErrorReporter | None,
) -> str:
    """Phase 13 (§22.10) - a live, read-only summary of the three
    observability surfaces (§22.1/§22.3/§22.4), same "None renders an
    honest not-configured line, never a fabricated zero" contract as
    `_render_memory` already uses for Phase 12."""
    if health is None and metrics is None and error_reporter is None:
        return ""

    parts: list[str] = []

    if health is not None:
        report = health.run()
        parts.append(f"<p>Overall health: <strong>{escape(report.overall.value)}</strong></p>")
        if report.checks:
            rows = "".join(
                f"<tr><td>{escape(c.name)}</td><td class='{c.state.value}'>{escape(c.state.value)}</td>"
                f"<td>{escape(c.detail)}</td></tr>"
                for c in report.checks
            )
            parts.append(
                "<table><thead><tr><th>Check</th><th>State</th><th>Detail</th></tr></thead>"
                f"<tbody>{rows}</tbody></table>"
            )
    else:
        parts.append("<p class='no-pending'>Health registry not configured.</p>")

    if metrics is not None:
        snap = metrics.snapshot()
        counters = snap["counters"]
        parts.append(
            f"<p>{len(counters)} counter(s) recorded. "
            f"<a href='/metrics'>Full metrics (JSON)</a></p>"
        )
    else:
        parts.append("<p class='no-pending'>Metrics registry not configured.</p>")

    if error_reporter is not None:
        latest = error_reporter.latest()
        if latest is None:
            parts.append("<p>No errors captured.</p>")
        else:
            parts.append(
                "<p class='denied'>Last error "
                f"({_fmt_time(latest.timestamp)}, component <code>{escape(latest.component)}</code>): "
                f"{escape(latest.message)}</p>"
            )
    else:
        parts.append("<p class='no-pending'>Error reporter not configured.</p>")

    return f"<section id='observability'><h2>Observability</h2>{''.join(parts)}</section>"


def _render_chat(chat_enabled: bool, auth_token: str | None) -> str:
    """Phase 18 (§18.1) - the primary interaction surface's chat panel.

    Per §0.10's rule ("every rendered UI surface must show live state"),
    this section is omitted entirely (not shown disabled/empty) when no
    `ConversationLoop` is wired in, exactly like the Memory/Skills section
    is omitted when neither backend is configured.
    """
    if not chat_enabled:
        return "<section id='chat-section'><h2>Chat</h2><p class='no-pending'>Conversation loop not configured.</p></section>"

    token_js = escape(auth_token) if auth_token else ""
    return f"""<section id='chat-section' class='span-2'>
<h2>Chat</h2>
<div class='chat-container'>
  <div id='chat-log' class='chat-log'></div>
  <div id='chat-thinking' class='chat-thinking' style='display:none'>
    <div class='chat-thinking-dots'><span></span><span></span><span></span></div>
    <span>JARVIS is thinking...</span>
  </div>
  <form id='chat-form' class='inline chat-input-bar' onsubmit='return false;'>
    <input id='chat-input' type='text' placeholder='Talk to JARVIS...' autocomplete='off'/>
    <button type='submit' class='approve' id='chat-send'>Send</button>
  </form>
</div>
<script>
(function() {{
  var token = {token_js!r};
  var log = document.getElementById('chat-log');
  var form = document.getElementById('chat-form');
  var input = document.getElementById('chat-input');
  var thinking = document.getElementById('chat-thinking');

  function esc(s) {{
    s = String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    return s;
  }}
  function md(s) {{
    s = esc(s);
    s = s.replace(/\\*\\*(.+?)\\*\\*/g, '<strong>$1</strong>');
    s = s.replace(/\\*(.+?)\\*/g, '<em>$1</em>');
    s = s.replace(/`([^`]+)`/g, '<code style=\"background:var(--bg);padding:1px 5px;border-radius:4px;font-size:.88em\">$1</code>');
    s = s.replace(/```([\\s\\S]*?)```/g, '<pre style=\"background:var(--bg);padding:10px;border-radius:6px;overflow-x:auto\"><code>$1</code></pre>');
    s = s.replace(/\\[(.+?)\\]\\((.+?)\\)/g, '<a href=\"$2\" target=\"_blank\" rel=\"noopener\">$1</a>');
    return s;
  }}
  function time() {{
    var d = new Date();
    return d.getHours().toString().padStart(2,'0') + ':' + d.getMinutes().toString().padStart(2,'0');
  }}
  function appendUser(text) {{
    var wrap = document.createElement('div');
    wrap.className = 'chat-msg chat-msg-user';
    var bubble = document.createElement('div');
    bubble.className = 'chat-bubble';
    bubble.textContent = text;
    var meta = document.createElement('div');
    meta.className = 'chat-meta chat-meta-user';
    meta.textContent = 'you · ' + time();
    wrap.appendChild(bubble);
    wrap.appendChild(meta);
    log.appendChild(wrap);
    log.scrollTop = log.scrollHeight;
  }}
  function appendAssistant(text, error) {{
    var wrap = document.createElement('div');
    wrap.className = 'chat-msg chat-msg-assistant';
    var bubble = document.createElement('div');
    bubble.className = 'chat-bubble';
    if (error) {{
      bubble.className += ' chat-error';
      bubble.textContent = text;
    }} else {{
      bubble.innerHTML = md(text);
    }}
    var meta = document.createElement('div');
    meta.className = 'chat-meta chat-meta-assistant';
    meta.textContent = 'jarvis · ' + time();
    wrap.appendChild(bubble);
    wrap.appendChild(meta);
    log.appendChild(wrap);
    log.scrollTop = log.scrollHeight;
  }}
  function showThinking(show) {{
    if (thinking) thinking.style.display = show ? 'flex' : 'none';
  }}

  form.addEventListener('submit', function() {{
    var message = input.value.trim();
    if (!message) return;
    appendUser(message);
    input.value = '';
    showThinking(true);
    var url = '/chat/stream' + (token ? ('?token=' + encodeURIComponent(token)) : '');
    fetch(url, {{
      method: 'POST',
      headers: {{'Content-Type': 'application/json'}},
      body: JSON.stringify({{message: message}})
    }}).then(function(resp) {{
      showThinking(false);
      if (!resp.ok) return resp.json().then(function(e) {{ throw new Error(e.error || resp.statusText); }});
      return resp.json();
    }}).then(function(data) {{
      if (data.error) {{
        appendAssistant(data.error || '(no reply)', true);
      }} else {{
        appendAssistant(data.reply || '(no reply)', false);
      }}
    }}).catch(function(err) {{
      showThinking(false);
      appendAssistant('(error reaching JARVIS: ' + err.message + ')', true);
    }});
  }});
  input.focus();
}})();
</script>
</section>"""


def _render_user_badge(
    multi_user_enabled: bool,
    current_username: str | None,
    current_user_is_admin: bool,
    auth_token: str | None,
) -> str:
    """Phase 20 (§25): rendered only when `user_store` is actually
    configured — a single-user install (the historical default, `None`)
    never sees a login form at all, matching §0.9's opt-in requirement."""
    if not multi_user_enabled:
        return ""
    if current_username is None:
        return f"""<section id="account">
<h2>Account</h2>
<form id="login-form">
  <input type="text" id="login-username" placeholder="username" autocomplete="username" required>
  <input type="password" id="login-password" placeholder="password" autocomplete="current-password" required>
  <input type="text" id="login-totp" placeholder="2FA code (if enabled)" autocomplete="one-time-code">
  <button type="submit">Log in</button>
</form>
<p id="login-status" style="color:#c0392b"></p>
<script>
document.getElementById('login-form').addEventListener('submit', function(ev) {{
  ev.preventDefault();
  var body = {{
    username: document.getElementById('login-username').value,
    password: document.getElementById('login-password').value,
    totp_code: document.getElementById('login-totp').value || null
  }};
  var url = '/login' + ({("'?token=" + quote(auth_token) + "'") if auth_token else "''"});
  fetch(url, {{method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify(body)}})
    .then(function(resp) {{ return resp.json().then(function(data) {{ return {{status: resp.status, data: data}}; }}); }})
    .then(function(result) {{
      if (result.status === 200) {{ window.location.reload(); return; }}
      var msg = result.data.error === 'totp_required' ? 'Enter your 2FA code.' : 'Invalid username, password, or code.';
      document.getElementById('login-status').textContent = msg;
    }})
    .catch(function() {{ document.getElementById('login-status').textContent = 'Login request failed.'; }});
}});
</script>
</section>"""
    admin_label = " (admin)" if current_user_is_admin else ""
    return f"""<section id="account">
<h2>Account</h2>
<p>Logged in as <strong>{escape(current_username)}</strong>{admin_label}</p>
<form class="inline" method="post" action="{_with_token('/logout', auth_token)}">
  <button type="submit">Log out</button>
</form>
</section>"""


def _render_settings_modal(
    *,
    theme: str,
    auth_token: str | None,
    model_router: "ModelRouter | None",
    multi_user_enabled: bool,
    current_username: str | None,
    current_user_is_admin: bool,
) -> str:
    """Odysseus-shaped Settings modal (§25/§25.0): a tabbed config surface
    separate from the live operational panels in `.content` - the same
    split Odysseus itself draws (Services/AI/Appearance/Account/Admin are
    *settings*, not workspace panels). Reuses the exact same renderers
    (`_render_theme_toggle`, `_render_models`, `_render_user_badge`) the
    rest of this module already trusts for live, never-fabricated state -
    this function only decides where each one is placed, never what it
    says. A tab with nothing configured gets the same honest
    "not configured"-style line every other optional panel in this file
    uses (§0.2), instead of an empty or misleading panel."""
    models_html = _render_models(model_router)
    account_html = _render_user_badge(
        multi_user_enabled, current_username, current_user_is_admin, auth_token
    )
    if not account_html:
        account_html = (
            "<h3>Account</h3>"
            "<p class='settings-note'>Multi-user accounts are not enabled for this install.</p>"
        )

    admin_tab = ""
    admin_panel = ""
    if current_user_is_admin:
        admin_tab = "<button class='settings-nav-item' data-settings-tab='admin'>\u2699 System</button>"
        admin_panel = """<div class="settings-panel hidden" data-settings-panel="admin">
<h3>System</h3>
<p class="settings-note">Admin-gated surfaces live on the dashboard itself, live and unduplicated.</p>
<button type="button" onclick="closeSettings();location.hash='security';">Jump to Security &amp; kill switch</button>
<button type="button" onclick="closeSettings();location.hash='audit';">Jump to Audit log</button>
</div>"""

    return f"""<div id="settings-modal" class="modal hidden">
  <div class="modal-content settings-modal-content" role="dialog" aria-label="Settings">
    <div class="modal-header">
      <h4>\u2699 Settings</h4>
      <button type="button" class="close-btn" onclick="closeSettings()" aria-label="Close settings">\u2716</button>
    </div>
    <div class="settings-layout">
      <div class="settings-sidebar">
        <button class="settings-nav-item active" data-settings-tab="appearance">\U0001f3a8 Appearance</button>
        <button class="settings-nav-item" data-settings-tab="ai">\U0001f9ec Models</button>
        <div class="settings-sidebar-divider"></div>
        <button class="settings-nav-item" data-settings-tab="account">\U0001f464 Account</button>
        {admin_tab}
      </div>
      <div class="settings-panels">
        <div class="settings-panel" data-settings-panel="appearance">
          <h3>Appearance</h3>
          <div class="settings-row">
            <label class="settings-label">Theme</label>
            {_render_theme_toggle(theme, auth_token)}
          </div>
        </div>
        <div class="settings-panel hidden" data-settings-panel="ai">
          {models_html}
        </div>
        <div class="settings-panel hidden" data-settings-panel="account">
          {account_html}
        </div>
        {admin_panel}
      </div>
    </div>
  </div>
</div>
<script>
(function() {{
  function openSettings(tab) {{
    var modal = document.getElementById('settings-modal');
    if (modal) {{ modal.classList.remove('hidden'); }}
    switchSettingsTab(tab || 'appearance');
  }}
  function closeSettings() {{
    var modal = document.getElementById('settings-modal');
    if (modal) {{ modal.classList.add('hidden'); }}
  }}
  function switchSettingsTab(tab) {{
    document.querySelectorAll('.settings-nav-item').forEach(function(el) {{
      el.classList.toggle('active', el.getAttribute('data-settings-tab') === tab);
    }});
    document.querySelectorAll('.settings-panel').forEach(function(el) {{
      el.classList.toggle('hidden', el.getAttribute('data-settings-panel') !== tab);
    }});
  }}
  window.openSettings = openSettings;
  window.closeSettings = closeSettings;
  document.querySelectorAll('.settings-nav-item').forEach(function(el) {{
    el.addEventListener('click', function() {{ switchSettingsTab(el.getAttribute('data-settings-tab')); }});
  }});
  var modal = document.getElementById('settings-modal');
  if (modal) {{
    modal.addEventListener('click', function(ev) {{ if (ev.target === modal) {{ closeSettings(); }} }});
  }}
  document.addEventListener('keydown', function(ev) {{
    if (ev.key === 'Escape') {{ closeSettings(); }}
  }});
}})();
</script>"""


def _health_pill(health: HealthRegistry | None) -> str:
    """A compact, always-visible topbar summary of the same `HealthRegistry`
    state `_render_observability` shows in full below - re-read fresh here
    too (cheap, read-only, §0.2: no cached/stale status ever shown in the
    one place a person glances at first)."""
    if health is None:
        return "<span class='pill' id='health-pill'>health: n/a</span>"
    report = health.run()
    css_class = report.overall.value  # "healthy" | "degraded" | "unhealthy"
    return f"<span class='pill {escape(css_class)}' id='health-pill'>{escape(css_class)}</span>"


def render_dashboard(
    *,
    confirmation_queue: ConfirmationQueue,
    input_indicator: InputControlIndicator,
    kill_switch: KillSwitch,
    permission_broker: PermissionBroker,
    mcp_gateway: MCPGateway | None = None,
    memory: MemoryStore | None = None,
    skills: SkillsRegistry | None = None,
    health: HealthRegistry | None = None,
    metrics: MetricsRegistry | None = None,
    error_reporter: ErrorReporter | None = None,
    model_router: "ModelRouter | None" = None,
    auth_token: str | None = None,
    chat_enabled: bool = False,
    multi_user_enabled: bool = False,
    current_username: str | None = None,
    current_user_is_admin: bool = False,
    theme: str = "system",
) -> str:
    """Builds the full §14 dashboard page from live state. Never caches
    between calls - re-run this on every request (see `server.py`).
    `auth_token` (Phase 13, §22.9) is only ever used to build form/link
    URLs that carry the token forward - it is never rendered into the
    page itself. `chat_enabled` (Phase 18, §18.1) is only ever a bool
    flag from the caller ("is a real ConversationLoop wired in") - this
    module never touches the conversation loop itself, it only decides
    whether to render the panel that talks to it via `/chat`.
    `multi_user_enabled`/`current_username`/`current_user_is_admin`
    (Phase 20, §25) are the same shape: pure booleans/strings from the
    caller, never a reference to `UserStore`/`SessionManager` themselves -
    this module still has zero knowledge of how a session was resolved.
    `theme` (Phase 29, §25) is likewise a plain string from the caller
    (`UIPreferencesStore.theme`, resolved by the server) - this module
    never touches the preferences store itself, only renders whichever
    value it's handed and the toggle that posts a new one back.
    `model_router` (Phase 30, §4.1/§4.2) is the same optional-dependency
    shape as every panel above: `None` (not wired in by the caller)
    renders an honest not-configured line, never a fabricated model list."""
    pending_count = len(confirmation_queue.list_pending())
    pending_badge = f"<span class='nav-badge'>{pending_count}</span>" if pending_count else ""
    tripped_badge = "<span class='nav-badge'>!</span>" if kill_switch.is_tripped() else ""

    # Anchors for the live operational panels that stay on the main
    # dashboard (§0.10 - always the real, unduplicated state); Models
    # and Account are config surfaces and live only in the Settings
    # modal below, same split Odysseus itself draws.
    nav_links = [
        "<a class='nav-link' href='#overview'>\U0001f3e0 Overview</a>",
        f"<a class='nav-link' href='#security'>\U0001f6e1 Security{tripped_badge}</a>",
        f"<a class='nav-link' href='#confirmations'>\u2705 Confirmations{pending_badge}</a>",
        "<a class='nav-link' href='#memory'>\U0001f9e0 Memory</a>",
        "<a class='nav-link' href='#observability'>\U0001f4ca Observability</a>",
        "<a class='nav-link' href='#audit'>\U0001f4dc Audit log</a>",
    ]
    if chat_enabled:
        nav_links.append("<a class='nav-link' href='#chat-section'>\U0001f4ac Chat</a>")
    nav_links.append("<div class='nav-spacer'></div>")
    nav_links.append("<div class='nav-divider'></div>")
    nav_links.append(
        "<button type='button' class='nav-link-btn' onclick=\"openSettings('appearance')\">"
        "\u2699 Settings</button>"
    )

    content = "".join(
        [
            "<div id='overview'></div>",
            _render_chat(chat_enabled, auth_token),
            _render_indicator(input_indicator, kill_switch, auth_token),
            _render_pending(confirmation_queue.list_pending(), auth_token),
            _render_memory(memory, skills),
            _render_observability(health, metrics, error_reporter),
            _render_audit(permission_broker, mcp_gateway),
        ]
    )
    settings_modal = _render_settings_modal(
        theme=theme,
        auth_token=auth_token,
        model_router=model_router,
        multi_user_enabled=multi_user_enabled,
        current_username=current_username,
        current_user_is_admin=current_user_is_admin,
    )
    body = f"""<div class="app-shell">
<nav class="sidebar">
  <div class="brand"><span class="dot"></span>JARVIS</div>
  <div class="nav-links">
  {''.join(nav_links)}
  </div>
</nav>
<div class="main">
  <header class="topbar">
    <h1>Control Center</h1>
    <div class="topbar-right">
      {_health_pill(health)}
      <span class="clock" id="clock"></span>
      <button type="button" class="icon-btn" id="open-settings-btn" title="Settings"
              onclick="openSettings('appearance')">\u2699</button>
    </div>
  </header>
  <div class="content">
    {content}
  </div>
</div>
</div>
{settings_modal}
<script>
(function() {{
  function tick() {{
    var el = document.getElementById('clock');
    if (el) {{ el.textContent = new Date().toLocaleTimeString(); }}
  }}
  tick();
  setInterval(tick, 1000);
}})();
</script>"""
    # Phase 18: the periodic meta-refresh (which every earlier phase relied
    # on to keep §0.10's "always live state" promise for the *other*
    # sections) would wipe an in-progress chat conversation out from under
    # the person typing. Once a real conversation loop is wired in, this
    # page is JS-driven chat plus the same live sections re-read on every
    # POST/redirect instead of an unconditional auto-refresh; nothing goes
    # stale permanently, it's just no longer forced every 5 seconds.
    refresh_tag = "" if chat_enabled else "<meta http-equiv='refresh' content='5'>"
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        # Phase 26 (§25): viewport + manifest + theme-color turn this from
        # a desktop-only page into an installable, mobile-first PWA - the
        # manifest/icons/service-worker themselves carry zero live state
        # (see pwa.py's docstring), so they're safe to reference
        # unconditionally, same as this page always includes the
        # (auth-gated) audit-log section regardless of who's viewing it.
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        "<meta name='theme-color' content='#282c34'>"
        "<link rel='manifest' href='/manifest.webmanifest'>"
        "<link rel='apple-touch-icon' href='/icon-192.png'>"
        f"{refresh_tag}"
        f"<title>JARVIS Control Center</title><style>{_STYLE}</style></head>"
        f"<body data-theme='{escape(theme)}'>{body}{render_registration_script()}</body></html>"
    )
