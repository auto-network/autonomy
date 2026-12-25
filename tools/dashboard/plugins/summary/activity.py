"""Every question review on Activity.

The Activity timeline already shows librarian runs: rows of ``dispatch_runs``
(kind ``librarian``) whose output directory holds a ``results.json`` the card
renders. A question review is recorded the same way, one row per decision,
on the machine that made it (``librarian_type = "ask_review"``). No second
log: Activity, its filters and its cards are unchanged apart from the name
"Question review".

``results.json`` carries one RUN in the shape agreed with the agent-spend
work (auto-1222-211932, 2026-12-22): a run is one piece of work with 0..n
billed CALLS; a review settled by the fixed checks alone has no calls. Limits
are not stored; a tripped limit is one ``stopped`` run naming it.

``dispatch_runs`` is this machine's run history (a node-local projection, as
for every other librarian run); the question itself lives in Settings.
"""
from __future__ import annotations

import json
import logging
import time
import uuid

from tools.data_paths import open_session_file

logger = logging.getLogger(__name__)
LIBRARIAN_TYPE = "ask_review"
USE = "summary.question-review"
UPDATE_USE = "summary.update-review"        # the words of a progress report; same rows, same daily limit


def _machine() -> str:
    try:
        from tools.dashboard.vault_open_central import this_machine_itself
        return this_machine_itself()
    except Exception:  # noqa: BLE001
        return ""


def record_call(call: dict, *, org: str, update: bool) -> None:
    """A review's model call, as soon as its reply is here. The review's own
    entry names the same call again, which adds its run and counts nothing."""
    from tools.dashboard import token_ledger
    token_ledger.record_call(call, use=UPDATE_USE if update else USE, org=org)


def record_plan_call(res, *, started: float) -> None:
    """The plan's half of a review done twice, as soon as its reply is here."""
    from tools.dashboard import token_ledger
    from tools.dashboard.plugins.summary import asks
    token_ledger.record_call(asks.call_record(res, started=started), use=COMPARE_USE)


def _write_run(*, run: dict, title: str, status: str = "DONE", librarian_type: str = LIBRARIAN_TYPE) -> str | None:
    from tools.dashboard import token_ledger
    for index, call in enumerate(run.get("calls") or ()):
        token_ledger.record_call(call, use=run["use"], org=run.get("org") or "", run_id=run["run_id"], index=index)
    from agents import dispatch_db
    from tools.data_paths import resolve_store

    out_dir = resolve_store("agent_runs") / run["run_id"]
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "results.json").write_text(json.dumps(run, indent=1))
    dispatch_db.insert_run(
        run_id=run["run_id"], bead_id="", started_at=run["started_at"],
        completed_at=run["started_at"] + run["duration_ms"] / 1000, status=status, reason=title[:300],
        decision=None, commit_hash="", branch="", branch_base="", image="", container_name="", exit_code=0,
        output_dir=str(out_dir), librarian_type=librarian_type, kind="librarian")
    return run["run_id"]


def _new_id(now: float) -> str:
    return f"ask-review-{time.strftime('%Y%m%d-%H%M%S', time.gmtime(now))}-{uuid.uuid4().hex[:6]}"


def record_review(*, row: dict, verdict: str, notes: list[str], by: str, org: str = "", key: str = "",
                  calls: list[dict] | None = None, started_at: float | None = None, edited: bool = False,
                  state: str = "", limited: bool = False, outcome: str = "ok", update: str = "",
                  **_ignored) -> str | None:
    """One Activity run for one review decision. Never raises: a failed
    entry is logged and the review goes on."""
    try:
        now = time.time()
        calls = list(calls or [])
        started = started_at or now
        shown = state == "shown"
        head = "shown in the librarian's words" if edited else {"ok": "shown", "return": "sent back", "decided": "go with the default; decided without the operator"}.get(
            verdict, verdict)
        what = f"\u201c{row.get('ask', '')}\u201d"
        if update:
            what = f"Update on {what}: \u201c{update}\u201d"
        notes = list(notes)
        orig = row.get("submitted") or {}
        if edited and orig.get("ask") and not update:
            # Kept here only: the card shows the question, not how it was edited.
            notes.append(f"The session's own words: \u201c{orig['ask']}\u201d"
                         + (f" ({orig['why']})" if orig.get("why") else "")
                         + (" Answers: " + " / ".join(o.get("label", "") for o in orig.get("options") or [])
                            if orig.get("options") else ""))
        if limited:
            notes.append("The librarian's daily limit on this computer is reached; reviewed on the fixed checks only.")
            _stopped_once(org=org, reason=f"this computer's daily limit of {_limit()} model readings reached")
        cost = sum(c["cost_usd"] for c in calls if c.get("cost_usd") is not None)
        tokens = sum(c.get("input_tokens", 0) + c.get("cache_read_tokens", 0) + c.get("output_tokens", 0)
                     for c in calls)
        meta = " · ".join(x for x in (
            by, (calls[0].get("provider") if calls else ""), (calls[0].get("model") if calls else ""),
            f"{tokens} tokens" if calls else "no model call", f"${cost:.4f}" if calls else "") if x)
        reason = (f"{what} \u2014 {head}."
                  + (" Reasons: " + " ".join(notes) if notes else ""))
        run = {
            "run_id": _new_id(now), "started_at": started, "duration_ms": int((now - started) * 1000),
            "use": UPDATE_USE if update else USE, "org": org, "machine": _machine(), "for_session": row.get("session_ref") or None,
            "trigger": {"kind": "ask", "ref": key},
            "outcome": outcome, "reason": reason,
            "calls": calls,
            # What Activity's open card shows (its librarian notes field):
            "status": "done", "kind": LIBRARIAN_TYPE,
            "extracted": [{"type": "work" if shown else "pitfall",
                           "description": f"{what} \u2014 {head}",
                           "reason": "; ".join(notes)[:600]}],
            "notes": f"{reason} Asked by {row.get('session_ref', '')}. {meta}",
            "ask": row.get("ask", ""), "verdict": verdict, "edited": edited, "state": state,
            "returns": row.get("returns", 0), "by": by,
        }
        return _write_run(run=run, title=f"{what} \u2014 {head}")
    except Exception:  # noqa: BLE001 — Activity is a view; a failure never blocks the review
        logger.warning("summary: could not record a question review on Activity", exc_info=True)
        return None


def _limit() -> int:
    from tools.dashboard.plugins.summary.asks import REVIEWS_PER_DAY
    return REVIEWS_PER_DAY


class CountUnreadable(RuntimeError):
    """Today's runs could not be read; callers treat it as "limit reached"."""


def _today_runs() -> list[dict]:
    try:
        from agents import dispatch_db
        conn = dispatch_db._get_conn()
        try:
            rows = conn.execute(
                "SELECT output_dir FROM dispatch_runs WHERE librarian_type=? AND completed_at >= date('now')",
                (LIBRARIAN_TYPE,)).fetchall()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        raise CountUnreadable(str(exc)) from None
    out = []
    for (out_dir,) in rows:
        try:
            with open_session_file(f"{out_dir}/results.json") as fh:
                out.append(json.load(fh))
        except (OSError, ValueError):
            continue
    return out


COMPARE_USE = "summary.review-comparison"


def record_comparison(req, decided, plan, problem: str) -> str | None:
    """One Activity entry for a review done twice: who decided, what the
    Claude plan would have said, and how long each took."""
    from tools.dashboard.plugins.summary import asks, plan_review
    now = time.time()
    try:
        card = json.loads(req.new_markdown)
    except ValueError:
        card = {}
    what = card.get("ask") or (card.get("update") or {}).get("headline") or card.get("question") or "a review"
    a, b = plan_review.verdict_of(decided), plan_review.verdict_of(plan) if plan else "failed"
    line = (f"\u201c{what}\u201d: OpenRouter {a} in {decided.latency_ms / 1000:.1f} s; the Claude plan "
            + (f"{b} in {plan.latency_ms / 1000:.1f} s" if plan else f"gave no verdict ({problem})"))
    same = "same verdict" if a == b else "different verdicts" if plan else "no comparison"
    return _write_run(run={
        "run_id": _new_id(now), "started_at": now, "duration_ms": plan.latency_ms if plan else 0, "use": COMPARE_USE,
        "org": "", "machine": _machine(), "for_session": None, "trigger": {"kind": "comparison", "ref": ""},
        "outcome": "ok" if plan else "failed", "reason": f"{line} \u2014 {same}.",
        "calls": [asks.call_record(plan, started=now - plan.latency_ms / 1000)] if plan else [],
        "status": "done", "kind": LIBRARIAN_TYPE, "notes": f"{line} \u2014 {same}. OpenRouter's verdict was used.",
        "compared": {"openrouter": {"verdict": a, "ms": decided.latency_ms}, "plan": {"verdict": b, "ms": plan.latency_ms if plan else None},
                     "same": a == b}}, title=f"{line} \u2014 {same}")


def record_status_limit(org: str, project: str, what: str) -> str | None:
    """A project's status job met a 24-hour limit: one ``stopped`` run. The
    caller asks once per project per day (status_limits)."""
    try:
        now = time.time()
        reason = f"24-hour limit reached: {what}"
        return _write_run(run={
            "run_id": _new_id(now), "started_at": now, "duration_ms": 0, "use": "summary.project-status", "org": org,
            "machine": _machine(), "for_session": None, "trigger": {"kind": "limit", "ref": f"project {project}"},
            "outcome": "stopped", "reason": reason, "calls": [], "status": "done", "kind": LIBRARIAN_TYPE,
            "notes": f"The status of \u201c{project}\u201d pauses: {what}. It goes on as earlier runs get older than 24 hours."},
            title=f"Status of \u201c{project}\u201d paused: {what}")
    except Exception:  # noqa: BLE001 — Activity is a view; the limit holds either way
        logger.warning("summary: could not record a status limit on Activity", exc_info=True)
        return None


WAITING_TYPE = "waiting_review"
ATTENTION_TYPE = "attention_review"


def _tokens_of(run_id: str) -> int | None:
    """Tokens of a job by the calls recorded for its session; None when none are yet."""
    try:
        from tools.dashboard.dao import dashboard_db
        got = dashboard_db.get_conn().execute(
            "SELECT SUM(input_tokens + cache_creation_tokens + cache_read_tokens + output_tokens) "
            "FROM token_usage WHERE tmux_name = ?", (run_id,)).fetchone()[0]
        return int(got) if got else None
    except Exception:  # noqa: BLE001 — said as "not recorded"
        logger.warning("summary: tokens of %s unreadable", run_id, exc_info=True)
        return None


def record_waiting_review(org: str, key: str, row: dict) -> str | None:
    """One Activity entry for a finished review of waiting sessions, also
    when it found nothing: silence must be visible."""
    try:
        from tools.dashboard.plugins.summary import waiting
        started = waiting.started_at(key)
        sessions, ok = row.get("sessions") or [], row["state"] == "done"
        advice = [s for s in sessions if s.get("would") in ("send", "hold")]
        if row.get("stopped"):
            title = f"Waiting sessions: stopped after three failed reviews in a row. The last: {row.get('reason', '')}"
        elif not ok:
            title = f"Waiting sessions: the review failed: {row.get('reason', '')}"
        elif not sessions:
            title = "Waiting sessions: checked, nothing has changed since the last review"
        else:
            title = (f"Waiting sessions: looked at {len(sessions)}, "
                     + (f"{len(advice)} could keep working" if advice else "none has work it could do meanwhile"))
        tokens = _tokens_of(row["run_id"]) if row.get("run_id") else None
        cost = "" if not row.get("run_id") else f" Tokens: {tokens:,}." if tokens else " Tokens: not recorded yet."
        return _write_run(librarian_type=WAITING_TYPE, status="DONE" if ok else "FAILED", title=title, run={
            "run_id": f"waiting-review-{key}", "started_at": started,
            "duration_ms": int((row["finished_at"] - started) * 1000),
            "use": "summary.waiting-review", "org": org, "machine": _machine(), "for_session": None,
            "trigger": {"kind": "schedule", "ref": "twice a day"}, "outcome": "ok" if ok else "failed",
            "reason": title, "calls": [], "status": "done", "kind": WAITING_TYPE, "job": row.get("run_id", ""),
            "extracted": [{"type": "work" if s in advice else "pitfall",
                           "description": f"{s['session_ref']} \u2014 {(s.get('verdict') or 'no verdict').lower()}, "
                                          f"would {s.get('would') or 'do nothing'}",
                           "reason": s.get("message") or s.get("why") or s.get("would_why") or ""} for s in sessions],
            "notes": ("No review starts again until you reset it or its code changes. " if row.get("stopped") else "")
                     + f"Shadow mode: nobody was messaged. Read {sum(s.get('pack_chars', 0) for s in sessions):,} "
                     f"characters about {len(sessions)} sessions.{cost}"})
    except Exception:  # noqa: BLE001 — Activity is a view; the review itself is stored
        logger.warning("summary: could not record a waiting review on Activity", exc_info=True)
        return None


def record_attention_review(org: str, session_ref: str, run: dict) -> str | None:
    """One Activity entry for a finished attention review, also when nothing
    was missed or it could not check. Counts only: what the operator said
    stays in the record."""
    try:
        from tools.dashboard.plugins.summary import attention_review
        ok, title = run["state"] == "done", attention_review.activity_line(run)
        tokens = _tokens_of(run["run_id"]) if run.get("run_id") else None
        return _write_run(librarian_type=ATTENTION_TYPE, status="DONE" if ok else "FAILED", title=title, run={
            "run_id": f"attention-review-{run['id']}", "started_at": run["started_at"],
            "duration_ms": int((run["finished_at"] - run["started_at"]) * 1000), "use": attention_review.USE,
            "org": org, "machine": _machine(), "for_session": session_ref,
            "trigger": {"kind": run["kind"], "ref": session_ref}, "outcome": "ok" if ok else "failed", "reason": title,
            "calls": [], "status": "done", "kind": ATTENTION_TYPE, "job": run.get("run_id", ""),
            "extracted": [{"type": "work", "description": f"{n} {state.replace('_', ' ')}", "reason": ""}
                          for state, n in (run.get("states") or {}).items()],
            "notes": f"Shadow mode: nobody was messaged. Read {run.get('bytes', 0):,} bytes."
                     + (f" {run['dropped']} flags failed the check and were dropped." if run.get("dropped") else "")
                     + (f" Tokens: {tokens:,}." if tokens else "")})
    except Exception:  # noqa: BLE001 — Activity is a view; the review itself is stored
        logger.warning("summary: could not record an attention review on Activity", exc_info=True)
        return None


def _stopped_once(*, org: str, reason: str) -> None:
    """One ``stopped`` run per organization per day when the limit trips,
    never one per refused review (a loop must not flood its own record)."""
    try:
        if any(r.get("outcome") == "stopped" and r.get("org") == org and r.get("use") == USE for r in _today_runs()):
            return
    except CountUnreadable:
        pass
    now = time.time()
    _write_run(run={"run_id": _new_id(now), "started_at": now, "duration_ms": 0, "use": USE, "org": org,
                    "machine": _machine(), "for_session": None, "trigger": {"kind": "limit", "ref": "reviews/day"},
                    "outcome": "stopped", "reason": reason, "calls": [], "status": "done", "kind": LIBRARIAN_TYPE,
                    "notes": f"Question reviews stopped for {org} today: {reason}. Asks are judged on the "
                             "fixed checks until tomorrow (UTC)."},
               title=f"stopped: {reason}")


def reviews_today(org: str) -> int:
    """How often this machine asked the model for *org* today (UTC), from the
    starts written down before each reading (use_gate.admit), so a restart
    changes nothing. Not from Activity: a question read twice is one entry
    there, and one that changed while it was read is none (auto-yeq4a).
    Raises CountUnreadable when they cannot be read."""
    from agents import use_gate
    now = time.time()
    try:
        return use_gate.starts_since(use_gate.QUESTION_REVIEW_USE, org=org, since=now - now % 86400)
    except Exception as exc:  # noqa: BLE001
        raise CountUnreadable(str(exc)) from None


class ReviewBudget:
    """The daily ceiling on model reviews, failing CLOSED.

    Each reading is counted in this process BEFORE the call is made; the
    count used is the higher of that and the stored one of this machine; and a
    stored count that cannot be read means "limit reached" (fixed checks
    only). So a locked dispatch.db or a full disk stops reviews instead of
    lifting the limit (study coordinator's review, 2026-12-22)."""

    def __init__(self, limit: int, stored=reviews_today, clock=time.time) -> None:
        import threading
        self.limit, self.stored, self.clock = limit, stored, clock
        self._taken: dict[tuple[str, str], int] = {}
        self._lock = threading.Lock()

    def reserve(self, org: str, keep: int = 0) -> tuple[bool, str]:
        """Take one review from today's budget. ``keep`` leaves that many for
        more important reviews (updates leave some for questions)."""
        day = time.strftime("%Y-%m-%d", time.gmtime(self.clock()))
        try:
            stored = self.stored(org)
        except Exception:  # noqa: BLE001 — unreadable: no model call
            return False, "today's review count could not be read; fixed checks only"
        with self._lock:
            taken = self._taken.get((org, day), 0)
            used = max(taken, stored)
            if self.limit > used >= self.limit - keep:
                return False, f"today's last {keep} reviews are kept for questions; fixed checks only"
            if used >= self.limit:
                return False, f"this computer's daily limit is reached ({used} of {self.limit} readings); fixed checks only"
            self._taken[(org, day)] = used + 1
            return True, ""


def local_entries(cutoff: str | None, limit: int = 200) -> list[dict]:
    """This machine's question reviews and waiting-session reviews as
    Activity timeline entries (the shape /api/timeline gives), newest first."""
    from agents import dispatch_db
    conn = dispatch_db._get_conn()
    try:
        types = (LIBRARIAN_TYPE, WAITING_TYPE, ATTENTION_TYPE)
        sql = ("SELECT id, status, reason, started_at, completed_at, duration_secs, output_dir, librarian_type "
               f"FROM dispatch_runs WHERE librarian_type IN ({', '.join('?' * len(types))})"
               + (" AND completed_at >= ?" if cutoff else "")
               + " ORDER BY completed_at DESC LIMIT ?")
        params = (*types, cutoff, limit) if cutoff else (*types, limit)
        rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()
    out = []
    for run_id, status, reason, started, completed, duration, out_dir, kind in rows:
        try:
            with open_session_file(f"{out_dir}/results.json") as fh:
                review = json.load(fh)
        except (OSError, ValueError):
            review = None
        out.append({"run_id": run_id, "bead_id": "", "kind": "librarian", "librarian_type": kind,
                    "status": status, "reason": reason, "started_at": started, "completed_at": completed,
                    "duration_secs": duration, "librarian_review": review})
    return out
