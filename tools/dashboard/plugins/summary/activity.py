"""Every question review on Activity.

The Activity timeline already shows librarian runs: rows of ``dispatch_runs``
(kind ``librarian``) whose output directory holds a ``results.json`` the card
renders. A question review is recorded the same way, one row per decision,
on the machine that made it (``librarian_type = "ask_review"``). No second
log: Activity, its filters and its cards are unchanged apart from the name
"Question review".

``dispatch_runs`` is this machine's run history (a node-local projection, as
for every other librarian run); the question itself lives in Settings.
"""
from __future__ import annotations

import json
import logging
import time
import uuid

logger = logging.getLogger(__name__)
LIBRARIAN_TYPE = "ask_review"


def record_review(*, row: dict, verdict: str, org: str = "", notes: list[str], by: str, model: str = "",
                  provider: str = "", cost_usd: float | None = None, latency_ms: int = 0,
                  started_at: float | None = None, edited: bool = False, state: str = "",
                  limited: bool = False) -> str | None:
    """One Activity entry for one review decision. Never raises: a failed
    entry is logged and the review goes on."""
    try:
        from agents import dispatch_db
        from tools.data_paths import resolve_store

        now = time.time()
        run_id = f"ask-review-{time.strftime('%Y%m%d-%H%M%S', time.gmtime(now))}-{uuid.uuid4().hex[:6]}"
        out_dir = resolve_store("agent_runs") / run_id
        out_dir.mkdir(parents=True, exist_ok=True)
        shown = state == "shown"
        if limited:
            notes = list(notes) + ["The librarian's daily limit is reached; reviewed on the fixed checks only."]
        head = {"ok": "shown", "return": "sent back", "edited": "shown in the librarian's words"}.get(
            "edited" if edited else verdict, verdict)
        cost = f"${cost_usd:.4f}" if cost_usd else "$0"
        meta = " · ".join(x for x in (by, provider, f"{latency_ms / 1000:.1f}s" if latency_ms else "", cost) if x)
        results = {
            "status": "done",
            "kind": LIBRARIAN_TYPE,
            "extracted": [{"type": "work" if shown else "pitfall",
                           "description": f"\u201c{row.get('ask', '')}\u201d \u2014 {head}",
                           "reason": "; ".join(notes)[:600] if notes else ""}],
            # Activity shows ``notes`` on an open standalone librarian card, so
            # the verdict and its reasons go there in full.
            "notes": (f"\u201c{row.get('ask', '')}\u201d \u2014 {head}."
                      + (" Reasons: " + " ".join(notes) if notes else "")
                      + f" Asked by {row.get('session_ref', '')}. {meta}"),
            "ask": row.get("ask", ""), "session": row.get("session_ref", ""), "verdict": verdict,
            "org": org,
            "edited": edited, "state": state, "returns": row.get("returns", 0),
            "outcome": "refused_by_limit" if limited else "ok",
            "by": by, "model": model, "provider": provider, "cost_usd": cost_usd, "latency_ms": latency_ms,
        }
        (out_dir / "results.json").write_text(json.dumps(results, indent=1))
        dispatch_db.insert_run(
            run_id=run_id, bead_id="", started_at=started_at or now, completed_at=now,
            status="DONE", reason=f"{head}: {row.get('ask', '')}"[:300], decision=None,
            commit_hash="", branch="", branch_base="", image="", container_name="", exit_code=0,
            output_dir=str(out_dir), librarian_type=LIBRARIAN_TYPE, kind="librarian")
        return run_id
    except Exception:  # noqa: BLE001 — Activity is a view; a failure never blocks the review
        logger.warning("summary: could not record a question review on Activity", exc_info=True)
        return None


def reviews_today(org: str) -> int:
    """Model reviews this machine has recorded today (UTC). Counted from the
    Activity rows themselves, so the limit survives a restart. Fixed-check
    rows don't count: only those with a model."""
    try:
        from agents import dispatch_db
        conn = dispatch_db._get_conn()
        try:
            rows = conn.execute(
                "SELECT output_dir FROM dispatch_runs WHERE librarian_type=? AND completed_at >= date('now')",
                (LIBRARIAN_TYPE,)).fetchall()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        return 0
    n = 0
    for (out_dir,) in rows:
        try:
            with open(f"{out_dir}/results.json") as fh:
                res = json.load(fh)
            if res.get("model") and res.get("org", org) == org:
                n += 1
        except (OSError, ValueError):
            continue
    return n
