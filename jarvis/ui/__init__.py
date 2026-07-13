"""
UI / interaction layer (Master Prompt §14, §13 Phase 11).

Phases 7 and 8 were forced by their own trigger checks to build the
minimum slice of §14: `InputControlIndicator` and `ConfirmationQueue` each
render their own small, standalone HTML file so a human always has
*something* to look at (§14.2). Neither of those, on its own, is "the
§14 UI" - §13 Phase 11's Definition of Done is explicit that this phase
must design and build the interaction layer *properly*, not just leave
those two stub renders standing in for it, and that it must add the one
surface Phase 7/8's trigger checks didn't force: a way to read the audit
log (§10.5, §14.2's fourth row - "not 'later' forever").

This package is that unified surface: one dashboard (`dashboard.py`)
combining the input-control indicator, the confirmation queue, and a live
audit-log view, backed by one small dependency-free stdlib HTTP server
(`server.py`) that a human can actually open and act on - approve/reject a
pending action, trip/reset the kill switch - rather than a read-only
mockup. It answers §14.3's "primary surface" question for this build with
a lightweight local web UI (the simplest option that satisfies "a rendered
surface" and "a confirm/reject surface" without pulling in a new
dependency (§0.8's "don't add things speculatively" spirit) or requiring a
second device (§2, §0.9 - this is served from the same process, not a
separate deployable service)); it does not foreclose a richer client
(mobile companion, desktop shell) later.
"""
