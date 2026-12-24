"""Background scanner for session worktrees.

Caches ``agents.workspace_manager.scan_all_worktrees()`` results for the
dashboard and refreshes them periodically. Git operations are blocking, so
refreshes run in a worker thread.

For live rows, refresh also fetches the ``autonomy/github`` capability's
``source_control`` snapshot in parallel and caches it so HTTP handlers
can compose row + capability data without fanning out N gh calls per
GET. Capability fetches are best-effort: a row's local state survives
even when its capability lookup fails.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import threading
import time
from dataclasses import replace
from collections import deque
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor

from agents.capabilities.github import probe as github_probe
from agents.capabilities.github.service import (
    FAILURE_NO_HOST_TOKEN,
    FAILURE_NOT_MODIFIED,
    FAILURE_RATE_LIMITED,
    WorktreeGithubExecResult,
    derive_repo_host_and_slug,
    derive_repo_slug,
    normalize_review_stack,
    normalize_review_payload,
    parse_pull_response,
    source_control_repo_reviews_v1,
    source_control_review_read_by_id_v1,
    source_control_review_read_v1,
)
from agents.workspace_manager import (
    WORKTREES_DIR,
    WorktreeState,
    _git_output,
    _install_invalidation_hooks,
    _logical_repo_name,
    _worktree_dashboard_base_ref,
    git_call_count,
    scan_all_worktrees,
    scan_cache_stats,
)
from tools.dashboard import store_saves
from tools.graph import settings_ops
from tools.graph.schemas.source_control_review_state import (
    SCHEMA_REVISION as REVIEW_STATE_REVISION,
    SET_ID as REVIEW_STATE_SET_ID,
    SourceControlReviewStateV1,
)
from tools.graph.schemas.worktree_review_binding import (
    SCHEMA_REVISION as REVIEW_BINDING_REVISION,
    SET_ID as REVIEW_BINDING_SET_ID,
    parse_binding_key,
)
from tools.graph.schemas.worktree_watch import (
    SCHEMA_REVISION as WATCH_REVISION,
    SET_ID as WATCH_SET_ID,
)
from tools.graph.schemas.worktree_terminal_fire import (
    SCHEMA_REVISION as TERMINAL_FIRE_REVISION,
    SET_ID as TERMINAL_FIRE_SET_ID,
)
from tools.dashboard.dao import dashboard_db

logger = logging.getLogger(__name__)


# Per-row source_control snapshot. Shape mirrors the row composition spec
# (auto-4ze9o §source_control): a ready row carries ``review`` (which may
# itself be ``None`` when the branch has no PR); a degraded/unavailable
# row carries ``reason`` and ``None`` review so the UI can render a
# stable card without faking PR data.
_GITHUB_PROBE_TIMEOUT = 3.0
_GITHUB_REVIEW_TIMEOUT = 10.0

# Background fetch policy for source_control snapshots.
#
# The 30s scan loop is right for derivable local-git signals (graph://
# c64d0f5d-480 § Why we must become stateful) but should NOT make any
# external-network calls in the background. Per Jeremy's directive
# (2026-04-30): the only conceivable polling is for an active running
# PR in non-terminal state, and even that requires a safety valve.
#
# So the rules below are deliberately conservative:
#   - Silent (NAG_SILENT) rows: never fetch in background. Period.
#   - Watch-active rows: only fetch when the cached snapshot's
#     review.running flag is True AND the row is within its hourly
#     poll budget AND its watch TTL has elapsed.
#   - Force-refresh (POST /api/worktrees/refresh): always fetches,
#     bypasses TTL and budget. This is the operator-explicit path.
#
# Rate-limit backoff still applies as a circuit breaker on top of the
# above — when gh reports rate-limited, we suspend ALL fetches
# (including operator-triggered) for a window so we don't deepen the
# hole. Force-refresh that returns clean clears the backoff.
SOURCE_CONTROL_WATCH_TTL_SECONDS = 60.0
RATE_LIMIT_BACKOFF_SECONDS = 600.0
# Hard ceiling on background polls per (session, repo) per rolling
# hour. ~1/min average upper bound; in practice the running-gate
# means most rows poll far less. Stuck PRs (e.g. CI hangs) hit this
# cap and stop polling instead of draining quota indefinitely.
MAX_POLLS_PER_HOUR_PER_ROW = 60
_POLL_WINDOW_SECONDS = 3600.0

# Semantic invalidations are advisory, bounded, and deliberately cheaper than
# operator refreshes: they rescan local Git only and never call a source-control
# provider. A row receives at most one evaluation per debounce window even when
# several Git operations finish together.
INVALIDATION_QUIET_SECONDS = 0.250
INVALIDATION_MAX_SECONDS = 0.500
MAX_PENDING_INVALIDATIONS = 1024


# Nag modes for the source_control.watch block. The UI maps these onto
# Silent / Nag All Changes / Nag When Done buttons (settled design
# 3435e03f). The live timers stay in-memory on the monitor, but the
# row's requested watch mode is persisted in Settings so a dashboard
# restart can reconstruct the timer state.
NAG_SILENT = "silent"
NAG_ALL_CHANGES = "nag_all"
NAG_WHEN_DONE = "nag_done"
NAG_MODES = frozenset({NAG_SILENT, NAG_ALL_CHANGES, NAG_WHEN_DONE})
NAG_DEFAULT = NAG_SILENT
# Hard time-limit on every nag request. Per Jeremy (2026-04-30): "A
# request to watch / nag should always be time limited. You can never
# request infinite nags." Default is 1 hour; the API can shorten it
# but cannot extend past NAG_MAX_DURATION_SECONDS so a stuck or
# forgotten nag mode auto-reverts to silent.
NAG_DEFAULT_DURATION_SECONDS = 3600.0   # 1 hour by default
NAG_MAX_DURATION_SECONDS = 14400.0      # 4-hour absolute ceiling
# Hard ceiling for ``nag_when_terminal`` — the smart-cadence polling
# loop disarms automatically once this many seconds have elapsed since
# the row was armed (per Jeremy 2026-04-30, never unlimited polling).
NAG_DONE_TIMEOUT_SECONDS = 7200.0       # 2 hours


def _encode_json(payload) -> bytes:
    """Encode ``payload`` to compact UTF-8 JSON bytes.

    Matches Starlette's ``JSONResponse`` wire format (``ensure_ascii`` off,
    ``(",", ":")`` separators) so pre-encoded sweep bytes are byte-identical
    to what a per-request ``JSONResponse`` would have produced (auto-yq27f).
    """
    return json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        indent=None,
        separators=(",", ":"),
    ).encode("utf-8")


def _store_org(session_name: str) -> str:
    """The org whose Settings hold a Worktrees row's watch, PR-binding,
    review-state and terminal-fire rows: the session's org, else personal.
    Every one of them was the literal "autonomy", so on a node without it
    watch, nag and PR binding stopped working (auto-2v6ay.2, D5). Readers
    and writers derive it from the same session, so they meet."""
    from tools.dashboard.org_identity import UNKNOWN_SLUG

    org = org_for_session(session_name)
    return org if org and org != UNKNOWN_SLUG else "personal"


def org_for_session(session_name: str) -> str | None:
    """The org a session acts for, or None when it cannot be determined.

    Host-side GitHub execution authenticates as one organization, so this
    is what decides whose credential is used. Resolved through the same
    identity cascade the row payloads use; None leaves host mode off
    rather than letting a call run as whoever happens to be configured.
    """
    from tools.dashboard.org_identity import session_org_slug

    try:
        row = dashboard_db.get_session(session_name) or {}
    except (OSError, sqlite3.Error):
        logger.warning(
            "worktree_monitor: failed to resolve org for session=%s",
            session_name,
            exc_info=True,
        )
        return None
    return session_org_slug(row) or None


def _watch_key(session_name: str, repo_name: str) -> str:
    """Composite Settings key for one Worktrees row's watch state."""
    return f"{session_name}:{repo_name}"


def _read_watch_setting(session_name: str, repo_name: str):
    """Read the persisted watch row for one Worktrees row, if any."""
    key = _watch_key(session_name, repo_name)
    members = settings_ops.read_set(
        WATCH_SET_ID,
        org=_store_org(session_name),
    ).to_dict()
    return members.get(key)


def _terminal_fire_key(
    session_name: str,
    repo_name: str,
    review_id: str,
    head_sha: str,
) -> str:
    """Composite Settings key for one fired terminal notification."""
    return f"{session_name}:{repo_name}:{review_id}:{head_sha}"


def next_poll_delay(elapsed_seconds: float) -> float | None:
    """Smart-cadence delay (seconds) between background polls for a nag-armed row.

    Tight at the start to catch fast-failing checks, then relaxed once
    the row has been armed for more than 5 minutes. Returns ``None``
    when the 2-hour cap has been reached — the caller treats that as
    "disarm, do not poll any more."

    The schedule ramps:

    * ``elapsed < 30`` → 30s (the first poll fires at ``t=30s``)
    * ``30 ≤ elapsed < 300`` → 60s (one poll per minute through 5 min)
    * ``elapsed ≥ 300`` → 300s (every 5 min until timeout)

    Across the full 2-hour window, the schedule produces roughly 28
    polls per row — far cheaper than the legacy 60/hour budget while
    still tight enough to catch CI transitions in seconds rather than
    minutes.
    """
    if elapsed_seconds >= NAG_DONE_TIMEOUT_SECONDS:
        return None
    if elapsed_seconds < 30:
        return 30.0
    if elapsed_seconds < 300:
        return 60.0
    return 300.0


def _is_review_terminal(review: dict | None) -> bool:
    """A review's checks are *terminal* once at least one check exists
    and none of them are still ``running`` or ``pending``."""
    if not review:
        return False
    checks = review.get("checks") or []
    if not checks:
        return False
    for entry in checks:
        if not isinstance(entry, dict):
            continue
        if entry.get("status") in ("running", "pending"):
            return False
    return True


def _format_terminal_message(review: dict) -> str:
    """Compose the GREEN/RED CrossTalk body for a terminalized PR.

    Mirrors the wording from auto-bugm6 (the bead spec). The bead-spec
    message uses ``review.number`` as the PR identifier; falls back to
    ``review_id`` if number is unavailable.
    """
    checks = [c for c in (review.get("checks") or []) if isinstance(c, dict)]
    total = len(checks)
    failed = [c for c in checks if c.get("status") == "fail"]
    fail_count = len(failed)
    number = review.get("number")
    if number:
        pr_label = f"PR #{number}"
    else:
        pr_label = f"review {review.get('review_id') or '?'}"
    plural = "check" if total == 1 else "checks"
    if fail_count == 0:
        return (
            f"You got merged review status: {pr_label} — GREEN\n"
            f"All {total} {plural} passed."
        )
    names = [
        (c.get("label") or c.get("id") or "?").strip() or "?"
        for c in failed
    ]
    return (
        f"You got merged review status: {pr_label} — RED\n"
        f"{fail_count} of {total} {plural} failed: {', '.join(names)}"
    )


def _degraded_snapshot(
    *,
    state: str,
    reason: str | None,
    watch_mode: str = NAG_DEFAULT,
    details: dict | None = None,
) -> dict:
    snapshot = {
        "state": state,
        "implementation": "autonomy/github",
        "reason": reason,
        # Always plural — UI renders zero, one, or many reviews per row.
        # Keeping ``reviews`` (list) and ``review`` (first-or-None
        # back-compat alias) avoids a flag day for every consumer that
        # still reads the singular field; the alias drops in a follow-up.
        "reviews": [],
        "review": None,
        "watch": {"mode": watch_mode},
    }
    if details:
        # Only emit non-empty details so the snapshot stays compact when
        # the failure mode doesn't carry extra context.
        snapshot["details"] = details
    return snapshot


def _ready_snapshot(
    reviews: list[dict],
    *,
    watch_mode: str,
    stale: bool = False,
) -> dict:
    """Compose a ``state=ready`` snapshot with a (possibly empty) list of reviews.

    ``stale=True`` flags the whole snapshot when the resolver couldn't
    confirm freshness against the live container (e.g. the bindings
    were never refreshed and the cache is empty). The UI surfaces this
    as a "stale, refresh required" indicator.
    """
    snapshot: dict = {
        "state": "ready",
        "implementation": "autonomy/github",
        "reason": None,
        "reviews": list(reviews),
        # Back-compat alias — the first review (or None) under the
        # singular ``review`` field so legacy callers keep rendering
        # one PR while the UI migration to ``reviews`` plural rolls out.
        "review": reviews[0] if reviews else None,
        "watch": {"mode": watch_mode},
    }
    if stale:
        snapshot["stale"] = True
    return snapshot


# ── Binding-driven composition ───────────────────────────────────────


def _read_bindings(row: WorktreeState) -> list:
    """Read bindings for a row by ``<session>:<repo>:<branch>`` prefix.

    Returns the raw ``ResolvedSetting`` list — caller owns key parsing
    and payload composition. Always returns an empty list (never None)
    so the call site can branch on truthiness.
    """
    if not row.branch:
        return []
    prefix = f"{row.session_name}:{row.repo_name}:{row.branch}"
    members = settings_ops.read_set(
        REVIEW_BINDING_SET_ID,
        prefix=prefix,
        org=_store_org(row.session_name),
    )
    exact = sorted(members.members, key=lambda member: member.key)
    # Deterministic per-review ordering matters for stacked rows because
    # the UI falls back to the first review when no explicit review_id is
    # supplied (e.g. legacy single-PR overlay entry points).
    if exact:
        return exact

    repo_slug = derive_repo_slug(row.managed_clone) or ""
    if not repo_slug:
        return []
    commit_shas = {
        commit.sha for commit in (row.commits or [])
        if getattr(commit, "sha", None)
    }
    if not commit_shas:
        return []

    members = settings_ops.read_set(
        REVIEW_BINDING_SET_ID,
        prefix=f"{row.session_name}:{row.repo_name}",
        org=_store_org(row.session_name),
    )
    cache_map = _read_review_state_cache(repo_slug, _store_org(row.session_name))
    branch_groups: dict[str, dict] = {}
    for member in members.members:
        try:
            _session, _repo, branch, review_id = parse_binding_key(member.key)
        except ValueError:
            logger.warning(
                "worktree_monitor: malformed binding key %r — skipping",
                member.key,
            )
            continue
        group = branch_groups.setdefault(branch, {"branch": branch, "members": [], "matches": 0})
        group["members"].append(member)
        cache = cache_map.get(f"{repo_slug}:{review_id}")
        head_sha = str((cache or {}).get("head_sha") or "")
        if head_sha and head_sha in commit_shas:
            group["matches"] += 1

    candidates = [g for branch, g in branch_groups.items() if branch != row.branch and g["matches"] > 0]
    if not candidates:
        return []
    chosen = max(candidates, key=lambda group: (group["matches"], len(group["members"])))
    logger.info(
        "worktree_monitor: binding fallback matched %s/%s branch %r via cached head shas from %r (%d/%d reviews)",
        row.session_name,
        row.repo_name,
        row.branch,
        chosen["branch"],
        chosen["matches"],
        len(chosen["members"]),
    )
    return sorted(chosen["members"], key=lambda member: member.key)


def _read_bindings_batch(
    rows: list[WorktreeState],
) -> dict[tuple[str, str], list]:
    """Read bindings for multiple rows inside one thread hop.

    ``_read_bindings`` is a synchronous sqlite settings read
    (``settings_ops.read_set``); calling it once per row on the event
    loop is exactly the on-loop-DB-read pattern bead auto-3ylck flagged
    for the sibling harness.usage call site. Callers on the cache-miss
    path batch all rows needing a lookup into a single
    ``asyncio.to_thread(_read_bindings_batch, rows)`` instead of N
    per-row hops.
    """
    return {
        (row.session_name, row.repo_name): _read_bindings(row)
        for row in rows
    }


def _read_review_state_cache(repo_slug: str | None, org: str) -> dict[str, dict]:
    """Read the per-repo cache map ``{key: payload}`` for ``repo_slug``.

    ``repo_slug`` is the ``<owner>/<repo>`` form derived from the
    worktree's managed clone. Empty / None returns an empty dict so
    callers don't have to special-case the boundary.
    """
    if not repo_slug:
        return {}
    members = settings_ops.read_set(
        REVIEW_STATE_SET_ID,
        prefix=repo_slug,
        org=org,
    )
    return {m.key: m.payload for m in members.members}


async def _vm_rows(session_filter: Callable[[str], bool] | None = None,
                   known: list[WorktreeState] = ()) -> list[WorktreeState]:
    """The worktree rows of this dashboard's microVM sessions (their clones
    are in their guests, read through their hosts: microvm_worktrees, E2.3).
    Read before the monitor's lock is taken: a host call never runs under it
    (security review). A host that does not answer is logged, and its sessions
    keep their rows of *known*, marked unread: silence is not an empty clone.
    Every container row and every other host's rows still publish."""
    from tools.dashboard import microvm_worktrees

    out = []
    for host, _org, result in await microvm_worktrees.host_rows(session_filter):
        if isinstance(result, BaseException):
            logger.warning("worktree_monitor: %s's microVM rows unavailable: %s",
                           host[:12], result)
            silent = set(getattr(result, "sessions", ()))
            out += [replace(row, unread="its host did not answer", ff_eligible=False,
                            cherry_pick_eligible=False)
                    for row in known if row.session_name in silent]
            continue
        out += result
    return out


def review_title(session_name: str, repo_name: str, repo_slug: str, review_id: int | str,
                 *, timeout: int = 5) -> str | None:
    """A pull request's title for an approval review: the review-state
    cache when it holds one, else one capability read
    (source_control_review_read_by_id_v1, in the session's own worktree).
    ``None`` on any failure; the caller then names the number only."""
    cached = _read_review_state_cache(repo_slug, _store_org(session_name)).get(
        f"{repo_slug}:{review_id}") or {}
    if isinstance(cached.get("title"), str) and cached["title"]:
        return cached["title"]

    async def read():
        rows = await asyncio.to_thread(scan_all_worktrees)
        return await source_control_review_read_by_id_v1(
            session_name, repo_name, org=org_for_session(session_name),
            review_id=str(review_id), rows=rows, repo_slug=repo_slug, timeout=timeout)

    # The planner is synchronous and may run inside the dashboard's loop:
    # the read gets a loop of its own on a worker thread.
    result: list = []

    def run() -> None:
        try:
            result.append(asyncio.run(read()))
        except Exception:  # noqa: BLE001 - shown by number instead
            logger.debug("review_title: %s#%s unavailable", repo_slug, review_id, exc_info=True)

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(timeout + 5)
    if not result or not result[0].ok:
        return None
    title = parse_pull_response(result[0].stdout).get("title")
    return title if isinstance(title, str) and title else None


def _compose_review_payload(
    *,
    repo_slug: str,
    review_id: str,
    binding_payload: dict,
    cache: dict | None,
) -> dict:
    """Synthesize the per-review block the UI renders.

    Mirrors :class:`agents.capabilities.github.service.ReviewPayload`
    so the JS consumer doesn't need a second adapter. When the cache is
    missing for this binding, returns a stub flagged ``stale=True`` so
    the UI shows "refresh required" rather than crashing.

    ``commit_shas`` is intentionally empty — the cache is provider
    state, not local git state. Per-PR diff scoping uses
    ``binding.base_sha..cache.head_sha`` directly.
    """
    base_sha = binding_payload.get("base_sha", "") or ""
    if cache is None:
        # Operator declared the binding but no fetch has populated the
        # cache yet. Stub with the binding's base_sha + a stale flag so
        # the UI knows to nudge the operator toward Refresh.
        return {
            "number": int(review_id) if review_id.isdigit() else None,
            "review_id": review_id,
            "node_id": "",
            "url": "",
            "title": "",
            "body": "",
            "head_sha": "",
            "base_sha": base_sha,
            "base_branch": "",
            "state": "open",
            "is_draft": False,
            "aggregate_state": "yellow",
            "running": False,
            "checks": [],
            "checks_stable": False,
            "commit_shas": [],
            "stale": True,
        }

    checks = list(cache.get("checks") or [])
    # The cache deliberately omits per-check ``icon``; render-time
    # derivation lives in JS (``_iconFromLabel``). We surface the same
    # vocabulary the legacy normalizer does, so the existing tooltip
    # disc styling keeps working.
    running = any(
        (c.get("status") in ("running", "pending"))
        for c in checks
    )
    has_failure = any((c.get("status") == "fail") for c in checks)
    aggregate_state = "yellow" if has_failure else "green"

    return {
        "number": int(review_id) if review_id.isdigit() else None,
        "review_id": review_id,
        "node_id": cache.get("node_id") or "",
        "url": cache.get("url") or "",
        "title": cache.get("title") or "",
        "body": cache.get("body") or "",
        "head_sha": cache.get("head_sha") or "",
        # Per-PR scoping — the binding's base_sha overrides the cache's
        # base_sha so stacked PRs diff correctly even when the
        # provider's reported ``base.sha`` reflects the integration
        # branch instead of the previous PR's head.
        "base_sha": base_sha or (cache.get("base_sha") or ""),
        "base_branch": cache.get("base_branch") or "",
        "state": cache.get("state") or "open",
        "is_draft": bool(cache.get("is_draft")),
        "aggregate_state": aggregate_state,
        "running": running,
        "checks": checks,
        "checks_stable": bool(cache.get("checks_stable")),
        "commit_shas": [],
    }


def _compose_bound_snapshot(
    row: WorktreeState,
    *,
    bindings: list,
    watch_mode: str,
) -> dict:
    """Compose a ``ready`` snapshot from bindings + cache. Zero gh calls.

    The list order matches the bindings' key order
    (sorted by ``read_set``), which gives deterministic output when
    the operator declared a stack in order.
    """
    repo_slug = derive_repo_slug(row.managed_clone) or ""
    cache_map = _read_review_state_cache(repo_slug, _store_org(row.session_name))
    reviews: list[dict] = []
    any_stale = False
    for binding in bindings:
        try:
            _, _, _, review_id = parse_binding_key(binding.key)
        except ValueError:
            # Drop malformed binding keys — log so an operator can spot
            # the drift, but don't poison the snapshot.
            logger.warning(
                "worktree_monitor: malformed binding key %r — skipping",
                binding.key,
            )
            continue
        cache_key = f"{repo_slug}:{review_id}" if repo_slug else None
        cache = cache_map.get(cache_key) if cache_key else None
        payload = _compose_review_payload(
            repo_slug=repo_slug,
            review_id=review_id,
            binding_payload=binding.payload or {},
            cache=cache,
        )
        if payload.get("stale"):
            any_stale = True
        reviews.append(payload)
    return _ready_snapshot(reviews, watch_mode=watch_mode, stale=any_stale)


def _default_binding_base_sha(row: WorktreeState) -> str:
    """Resolve the first seeded binding's base SHA from the local worktree.

    The legacy ``gh pr list --head`` path does not expose ``baseRefOid``
    for the first PR on a branch, so auto-seeding must fill it from the
    dashboard's own review base ref.
    """
    try:
        base_ref = _worktree_dashboard_base_ref(row.worktree_path, row.repo_name)
    except Exception:
        return ""
    if not base_ref:
        return ""
    rc, out, _err = _git_output(
        ["rev-parse", "--verify", base_ref],
        row.worktree_path,
        timeout=15,
    )
    if rc != 0:
        return ""
    return out.strip()


def _cache_payload_from_review(review) -> dict:
    """Convert a normalized ReviewPayload into review_state schema shape."""
    checks: list[dict] = []
    for check in getattr(review, "checks", ()) or ():
        entry = {
            "id": str(getattr(check, "id", "") or ""),
            "label": str(getattr(check, "label", "") or ""),
            "status": str(getattr(check, "status", "") or ""),
        }
        detail = getattr(check, "detail", None)
        if detail:
            entry["detail"] = str(detail)
        checks.append(entry)
    return {
        "title": review.title,
        "body": review.body,
        "node_id": review.node_id,
        "state": review.state,
        "head_sha": review.head_sha,
        "base_sha": review.base_sha,
        "base_branch": review.base_branch,
        "is_draft": review.is_draft,
        "provider": "github",
        "checks": checks,
        "url": review.url,
    }


def _seed_bindings_from_legacy_reviews(row: WorktreeState, reviews) -> None:
    """Promote legacy branch-discovered reviews into binding/cache rows.

    Seed-only-when-missing for bindings: we never overwrite an existing
    operator-declared binding key. The review-state cache is safe to
    upsert because it is explicitly an evolving pull-through cache.
    """
    if not row.branch or not reviews:
        return
    repo_slug = derive_repo_slug(row.managed_clone) or ""
    first_base_sha = _default_binding_base_sha(row)
    for review in reviews:
        number = getattr(review, "number", None)
        if number is None:
            continue
        review_id = str(number)
        base_sha = str(getattr(review, "base_sha", "") or "")
        if not base_sha:
            base_sha = first_base_sha
        if not base_sha:
            continue

        binding_key = f"{row.session_name}:{row.repo_name}:{row.branch}:{review_id}"
        if settings_ops.read_set_key(REVIEW_BINDING_SET_ID, binding_key, org=_store_org(row.session_name)) is None:
            settings_ops.add_setting(
                REVIEW_BINDING_SET_ID,
                REVIEW_BINDING_REVISION,
                binding_key,
                {"base_sha": base_sha},
                org=_store_org(row.session_name),
            )

        if repo_slug:
            settings_ops.upsert_by_key(
                REVIEW_STATE_SET_ID,
                REVIEW_STATE_REVISION,
                f"{repo_slug}:{review_id}",
                _cache_payload_from_review(review),
                org=_store_org(row.session_name),
            )


def _details_from_op_result(op_result: WorktreeGithubExecResult) -> dict:
    """Pull operator-actionable diagnostics out of a failed gh op.

    ``exec_failed`` and similar non-auth failures are otherwise opaque
    via ``/api/worktrees`` — the operator gets the canonical reason
    code but no clue *why* gh didn't like the call. Surfacing the
    truncated stderr (and the gh argv tail) closes the loop without
    forcing host-side docker access for diagnosis.
    """
    details: dict = {}
    if op_result.error_message:
        details["error"] = op_result.error_message
    stderr = (op_result.stderr or "").strip()
    if stderr:
        details["stderr"] = stderr[:600]
    if op_result.exit_code:
        details["exit_code"] = op_result.exit_code
    if op_result.command:
        # Drop the docker exec prefix so the relevant gh argv reads
        # cleanly. Keep paths/refs intact for debug.
        cmd = op_result.command
        for marker in ("gh", "docker"):
            if marker in cmd:
                cmd = cmd[cmd.index(marker):]
                break
        details["command"] = cmd
    return details


def _owner_mapped(row: WorktreeState) -> bool:
    """Whether the row's repository owner has a GitHub credential mapped in its
    session's org, so its GitHub reads run host-side (auto-0zlbj). The mapping
    alone decides: a mapped entry that does not open still runs host-side, so
    the row shows the error naming the entry."""
    from agents.capabilities.github.service import (
        GithubCredentialError,
        derive_repo_host_and_slug,
        github_credential_entry,
        repo_owner,
    )
    host_and_slug = derive_repo_host_and_slug(row.managed_clone)
    owner = repo_owner(host_and_slug[1]) if host_and_slug else None
    try:
        return bool(owner) and bool(github_credential_entry(
            owner, org=org_for_session(row.session_name)))
    except GithubCredentialError:
        return False


async def _fetch_source_control(
    row: WorktreeState,
    all_rows: list[WorktreeState],
    *,
    watch_mode: str = NAG_DEFAULT,
) -> dict:
    """Probe + read the row's source_control snapshot for one live row.

    Binding-driven first: if the operator/agent declared one or more
    review bindings for this row, the snapshot is composed from the
    cached review_state + bindings with **zero** gh calls. Falls back
    to the legacy ``gh pr list --head <branch>`` auto-detect path when
    no bindings exist — preserves the no-config experience for
    operators who haven't adopted the binding flow yet.
    """
    bindings = _read_bindings(row)
    if bindings:
        # Cache-only path — never touches gh on a background tick.
        # The probe is intentionally skipped: cache reads don't depend
        # on the live container being up. ``refresh_one`` does the
        # network work and arms the cache.
        return _compose_bound_snapshot(
            row, bindings=bindings, watch_mode=watch_mode,
        )

    # A mapped owner's reads run host-side (_execute_op), so the session's
    # container -- which holds no GitHub credential -- is not probed
    # (auto-l3j2q). Only the legacy container path needs a ready container.
    probe_result = None
    if not await asyncio.to_thread(_owner_mapped, row):
        probe_result = await github_probe.probe_v1(
            row.session_name,
            timeout=int(_GITHUB_PROBE_TIMEOUT),
        )
    if probe_result is not None and probe_result.state != github_probe.STATE_READY:
        return _degraded_snapshot(
            state=probe_result.state,
            reason=probe_result.reason,
            watch_mode=watch_mode,
        )

    if not row.branch:
        # Probe ready but the worktree has no checked-out branch — we
        # can't ask gh for review state. Surface as degraded with a
        # specific reason rather than pretending review is null.
        return _degraded_snapshot(state="degraded", reason="no_branch", watch_mode=watch_mode)

    op_result: WorktreeGithubExecResult = await source_control_review_read_v1(
        row.session_name,
        row.repo_name,
        org=org_for_session(row.session_name),
        rows=all_rows,
        timeout=int(_GITHUB_REVIEW_TIMEOUT),
    )
    if not op_result.ok:
        return _degraded_snapshot(
            state="degraded",
            reason=op_result.failure,
            watch_mode=watch_mode,
            details=_details_from_op_result(op_result),
        )

    local_commit_shas = tuple(
        commit.sha for commit in (row.commits or [])
        if getattr(commit, "sha", None)
    )
    review_stack = normalize_review_stack(
        op_result.stdout,
        local_commit_shas=local_commit_shas,
    )
    if review_stack:
        try:
            # ``_seed_bindings_from_legacy_reviews`` reads
            # ``_default_binding_base_sha``'s sync ``_git_output`` call
            # (rev-parse in the worktree) plus sync settings_ops writes —
            # all off the event loop via one thread hop.
            await asyncio.to_thread(
                _seed_bindings_from_legacy_reviews, row, review_stack,
            )
        except Exception:
            logger.warning(
                "worktree_monitor: auto-seed bindings failed for %s/%s",
                row.session_name,
                row.repo_name,
                exc_info=True,
            )
    else:
        review = normalize_review_payload(op_result.stdout)
        review_stack = (review,) if review is not None else ()
    reviews = [review.to_dict() for review in review_stack]
    return _ready_snapshot(reviews, watch_mode=watch_mode)


# ── Operator-explicit force-fetch over bindings ──────────────────────


async def read_tracking_checks(
    session_name: str, repo_slug: str, *, head_sha: str, branch: str, number: str,
) -> list[dict] | None:
    """The tracked pull request's checks from its repository's CI sources
    (tools/dashboard/ci_checks.py; the member's fine-grained token cannot read
    GitHub check runs, auto-f8tm8), or None when no source could be read."""
    from tools.dashboard import ci_checks

    if not repo_slug:
        return None
    return await asyncio.to_thread(
        ci_checks.read_for_tracking, repo_slug, head_sha, branch, number,
        org=org_for_session(session_name),
    )



async def _refresh_bindings_via_rest(
    row: WorktreeState,
    all_rows: list[WorktreeState],
    bindings: list,
    *,
    watch_mode: str,
) -> tuple[dict, bool]:
    """Walk bindings, fetch each via REST, write the cache, and recompose.

    Returns ``(snapshot, rate_limited_seen)``. The caller arms the
    rate-limit backoff on True and recomposes from cache regardless.
    """
    repo_slug = derive_repo_slug(row.managed_clone) or ""
    cache_map = _read_review_state_cache(repo_slug, _store_org(row.session_name))
    rate_limited = False

    for binding in bindings:
        try:
            _, _, binding_branch, review_id = parse_binding_key(binding.key)
        except ValueError:
            logger.warning(
                "worktree_monitor: malformed binding key %r — skipping",
                binding.key,
            )
            continue
        cache_key = f"{repo_slug}:{review_id}"
        cached = cache_map.get(cache_key)
        cached_etag = (cached or {}).get("etag")

        # Only a *closed/merged* PR is safe to skip the network for —
        # GitHub's state field is authoritative and won't reopen under
        # us. A merely check-terminal *open* PR must still be
        # re-verified on every refresh: the cached checks may belong
        # to a head_sha GitHub has since moved past (rebase/force-push),
        # and that can only be discovered by asking GitHub again.
        cached_state = str((cached or {}).get("state") or "").lower()
        if cached_state in ("closed", "merged"):
            try:
                await asyncio.to_thread(
                    settings_ops.upsert_by_key, REVIEW_STATE_SET_ID, REVIEW_STATE_REVISION,
                    cache_key, cached, org=_store_org(row.session_name),
                )
            except Exception:
                logger.warning(
                    "worktree_monitor: cache touch failed for %s",
                    cache_key, exc_info=True,
                )
            continue

        rest = await source_control_review_read_by_id_v1(
            row.session_name,
            row.repo_name,
            org=org_for_session(row.session_name),
            review_id=review_id,
            rows=all_rows,
            repo_slug=repo_slug or None,
            etag=cached_etag,
            timeout=int(_GITHUB_REVIEW_TIMEOUT),
        )
        if rest.failure == FAILURE_NOT_MODIFIED:
            # The PR document did not change, but non-terminal reviews
            # can still have fresher check-runs. Reuse the cached head
            # sha for the sub-fetch and keep the rest of the payload.
            if cached is None:
                continue
            payload = dict(cached)
            head_sha = str(cached.get("head_sha") or "")
            prev_checks = list(cached.get("checks") or [])
            checks = prev_checks
            if head_sha:
                fresh = await read_tracking_checks(
                    row.session_name, repo_slug, head_sha=head_sha,
                    branch=binding_branch, number=review_id,
                )
                if fresh is not None:
                    checks = fresh
            payload["checks"] = checks
            # Debounce: only trust a "nothing pending" read once the
            # same head_sha has reported the same check count on two
            # consecutive fetches. GitHub does not create all of a
            # push's check-runs atomically, so an early poll can see a
            # handful of fast checks report success before the slower
            # ones even exist — that reads as "0 pending" despite CI
            # still being in flight.
            payload["checks_stable"] = len(checks) == len(prev_checks)
            try:
                await asyncio.to_thread(
                    settings_ops.upsert_by_key, REVIEW_STATE_SET_ID, REVIEW_STATE_REVISION,
                    cache_key, payload, org=_store_org(row.session_name),
                )
            except Exception:
                logger.warning(
                    "worktree_monitor: cache write failed for %s",
                    cache_key, exc_info=True,
                )
            continue
        if rest.failure == FAILURE_RATE_LIMITED:
            rate_limited = True
            # Leave the cached row alone — caller will surface degraded
            # state in the snapshot if everything was rate-limited.
            continue
        if not rest.ok:
            # Other failures: keep cache, log, move on.
            logger.warning(
                "worktree_monitor: REST review fetch failed for %s/%s "
                "review=%s failure=%s",
                row.session_name, row.repo_name, review_id, rest.failure,
            )
            continue

        parsed = parse_pull_response(rest.stdout, etag=cached_etag)
        head_sha = parsed.get("head_sha") or ""
        checks: list[dict] = []
        if head_sha:
            fresh = await read_tracking_checks(
                row.session_name, repo_slug, head_sha=head_sha,
                branch=binding_branch, number=review_id,
            )
            # Carry old checks forward when no CI source could be read —
            # partial freshness beats no checks at all.
            checks = fresh if fresh is not None else list((cached or {}).get("checks") or [])

        # See the debounce note in the FAILURE_NOT_MODIFIED branch above
        # — a head_sha change is itself a fresh commit, so it can never
        # be considered stable on its first sighting either.
        prev_head_sha = str((cached or {}).get("head_sha") or "")
        prev_check_count = len((cached or {}).get("checks") or [])
        checks_stable = (
            head_sha == prev_head_sha and len(checks) == prev_check_count
        )

        payload: dict = {
            "title": parsed["title"],
            "body": parsed["body"],
            "state": parsed["state"],
            "head_sha": parsed["head_sha"],
            "base_sha": parsed["base_sha"],
            "base_branch": parsed["base_branch"],
            "is_draft": parsed["is_draft"],
            "provider": "github",
            "checks": checks,
            "checks_stable": checks_stable,
        }
        if parsed.get("etag"):
            payload["etag"] = parsed["etag"]
        if parsed.get("url"):
            payload["url"] = parsed["url"]
        try:
            await asyncio.to_thread(
                settings_ops.upsert_by_key, REVIEW_STATE_SET_ID, REVIEW_STATE_REVISION,
                cache_key, payload, org=_store_org(row.session_name),
            )
        except Exception:
            logger.warning(
                "worktree_monitor: cache write failed for %s",
                cache_key, exc_info=True,
            )

    snapshot = _compose_bound_snapshot(
        row, bindings=bindings, watch_mode=watch_mode,
    )
    return snapshot, rate_limited


class WorktreeMonitor:
    """Polling cache for session worktree state + per-row capability data."""

    def __init__(
        self, *, interval_seconds: float = 30.0,
        evaluator_concurrency: int = 1,
    ) -> None:
        if evaluator_concurrency < 1 or evaluator_concurrency > 2:
            raise ValueError("evaluator_concurrency must be 1 or 2")
        self._interval_seconds = interval_seconds
        self._evaluator_concurrency = evaluator_concurrency
        self._invalidation_executor: ThreadPoolExecutor | None = None
        self._cache: list[WorktreeState] = []
        self._source_control_cache: dict[tuple[str, str], dict] = {}
        # Per-row last-fetch monotonic timestamp (used for the
        # watch-active TTL gate).
        self._source_control_fetched_at: dict[tuple[str, str], float] = {}
        # Per-row deque of recent poll timestamps (sliding-window
        # budget — graph://c64d0f5d-480 § safety valve discussion).
        self._poll_history: dict[tuple[str, str], deque[float]] = {}
        # Monotonic-clock instant before which we skip every capability
        # fetch — set when gh reports rate-limited, cleared on the next
        # successful operator-forced refresh that actually probes.
        self._capability_backoff_until: float = 0.0
        # Per-row (mode, expiry_monotonic) — silent has no entry.
        self._nag_modes: dict[tuple[str, str], tuple[str, float]] = {}
        # Rows whose persisted watch Setting has already been consulted
        # for this process lifetime. Avoids a DB read on every
        # ``get_nag_mode`` miss for permanently-silent rows.
        self._nag_settings_hydrated: set[tuple[str, str]] = set()
        # Per-row monotonic instant the row was armed for ``nag_done``.
        # The smart-cadence polling clock starts here. Cleared when the
        # row is moved off ``nag_done`` (silent or another mode).
        self._armed_at: dict[tuple[str, str], float] = {}
        # Per-row, per-review fired-state for terminal CrossTalks. The
        # value is the head_sha at the time of firing, so a subsequent
        # push that produces a new head_sha re-fires once it terminalizes.
        self._terminal_fired: dict[tuple[str, str], dict[str, str]] = {}
        # Optional async hook for terminal CrossTalk delivery. Server
        # startup wires the dashboard's ``_send_dashboard_ui_crosstalk``
        # path here; tests substitute a fake to assert wiring without
        # touching tmux. ``(target_session, message) -> Awaitable[None]``.
        self._terminal_notifier: (
            Callable[[str, str], Awaitable[None]] | None
        ) = None
        self._task: asyncio.Task | None = None
        self._invalidation_task: asyncio.Task | None = None
        self._invalidation_event: asyncio.Event | None = None
        self._pending_invalidations: dict[
            tuple[str, str], tuple[float, float, set[str]]
        ] = {}
        self._full_reconciliation_required = False
        self._lock: asyncio.Lock | None = None
        self._started = False
        # Whether a scan of everything has been through since the start. Until
        # then a row that isn't in the cache is not read yet, not absent.
        self._read_all = False
        self._read_all_event: asyncio.Event | None = None
        # Rows read on their own while the first scan runs: theirs is newer.
        self._read_alone: set[tuple[str, str]] = set()
        self._reading: dict[tuple[str, str], asyncio.Task] = {}
        self._first_scan: asyncio.Event | None = None
        # Row → JSON dict renderer, registered by the server at startup
        # (``_worktree_state_json``). Kept as a hook rather than an import to
        # avoid a monitor→server cycle. When set, each sweep renders + encodes
        # the whole payload on the worker thread so the request path serves
        # pre-encoded bytes with neither git nor json.dumps (auto-yq27f).
        self._row_renderer: Callable[[WorktreeState], dict] | None = None
        # Optional async hook invoked after a successful cache replacement and
        # after the refresh lock is released.  The dashboard uses it to publish
        # per-row state immediately; the monitor stays independent of EventBus.
        self._snapshot_callback: (
            Callable[[int, list[WorktreeState]], Awaitable[None]] | None
        ) = None
        self._snapshot_sequence = 0
        # Pre-encoded payload bytes keyed by org slug ("" = all orgs). ``None``
        # until the first sweep renders; callers fall back to per-request
        # rendering while it's None so a cold cache still serves correct data.
        self._rendered_json_by_org: dict[str, bytes] | None = None

    def set_row_renderer(
        self, renderer: Callable[[WorktreeState], dict] | None,
    ) -> None:
        """Register the row→JSON renderer used to pre-encode the payload.

        Server startup passes ``_worktree_state_json``; tests may pass a
        stub or ``None`` (which disables pre-rendering, so the request path
        falls back to rendering per call). Idempotent.
        """
        self._row_renderer = renderer

    def set_snapshot_callback(
        self,
        callback: Callable[[int, list[WorktreeState]], Awaitable[None]] | None,
    ) -> None:
        """Register the best-effort post-refresh snapshot publisher."""
        self._snapshot_callback = callback

    async def _notify_snapshot(
        self, sequence: int, snapshot: list[WorktreeState],
    ) -> None:
        """Best-effort publication shared by every cache-replacement path."""
        callback = self._snapshot_callback
        if callback is None or not self.ready:
            return          # a part of the list would read as the whole of it
        try:
            await callback(sequence, snapshot)
        except Exception:
            logger.exception("worktree_monitor: snapshot callback failed")

    def get_rendered_json(self, org: str = "") -> bytes | None:
        """Return pre-encoded ``/api/worktrees`` bytes for ``org``.

        ``org=""`` is the full payload. Returns ``None`` when no sweep has
        rendered yet (caller renders per-request as a fallback); returns
        ``b"[]"`` for a known-but-empty org once a render exists.
        """
        by_org = self._rendered_json_by_org
        if by_org is None:
            return None
        return by_org.get(org, b"[]")

    def _build_rendered_payload(self) -> dict[str, bytes]:
        """Render + encode the payload, partitioned per org. Worker-thread only.

        Runs the registered serializer (DB reads + json encode, no git — the
        target-branch label already lives on the row) once per sweep instead
        of once per request. Groups rows by resolved org slug so the
        one-org-at-a-time worktrees page serves its slice without re-encoding.
        """
        renderer = self._row_renderer
        rows = list(self._cache)
        payload = [renderer(row) for row in rows] if renderer else []
        by_org: dict[str, bytes] = {"": _encode_json(payload)}
        groups: dict[str, list[dict]] = {}
        for entry in payload:
            slug = ((entry.get("org") or {}).get("slug") or "")
            if slug:
                groups.setdefault(slug, []).append(entry)
        for slug, entries in groups.items():
            by_org[slug] = _encode_json(entries)
        return by_org

    async def refresh_rendered_cache(self) -> None:
        """Rebuild the pre-encoded payload cache off the event loop.

        Called at the end of every sweep, and by operator-refresh handlers
        after they hydrate extra capability state, so the cached bytes track
        the current ``self._cache`` + source-control snapshots. A no-op when
        no renderer is registered (e.g. bare unit tests).
        """
        if self._row_renderer is None:
            return
        try:
            self._rendered_json_by_org = await asyncio.to_thread(
                self._build_rendered_payload,
            )
        except Exception:
            # A render hiccup must not fail the sweep (or an operator refresh
            # that called us). Keep the previous pre-encoded cache — the
            # request path falls back to per-request render if it was never
            # built — and try again next sweep.
            logger.exception("worktree_monitor: rendered-payload rebuild failed")

    @property
    def ready(self) -> bool:
        """Whether everything has been read since the start. False: a row that
        is missing here means nothing, and callers say so or read it."""
        return self._read_all or not self._started

    async def row(self, session_name: str, repo_name: str) -> WorktreeState | None:
        """One worktree's row; None only when there is no such worktree. While
        the first scan runs, a row it hasn't reached is read on the spot, once
        however many ask for it."""
        key = (session_name, repo_name)

        def cached():
            return next((r for r in self.get_all() if (r.session_name, r.repo_name) == key), None)

        found = cached()
        if found is not None or self.ready:
            return found
        task = self._reading.get(key)
        if task is None:
            task = self._reading[key] = asyncio.create_task(self.refresh_local_one(*key))
            task.add_done_callback(lambda _t: self._reading.pop(key, None))
        await asyncio.shield(task)      # one asker going away stops nobody else's
        return cached()

    async def session_rows(self, session_name: str) -> None:
        """While the first scan runs: read *session_name*'s worktrees now."""
        folder = WORKTREES_DIR / session_name
        names = await asyncio.to_thread(lambda: [
            _logical_repo_name(p.name, session_name) for p in sorted(folder.iterdir()) if p.is_dir()
        ] if folder.is_dir() else [])
        for name in names:
            await self.row(session_name, name)

    def get_all(self) -> list[WorktreeState]:
        """Return a snapshot of cached worktree state."""
        return list(self._cache)

    def invalidate(
        self, session_name: str, repo_name: str, *, reason: str = "semantic",
    ) -> bool:
        """Coalesce a trusted hint for one row without doing inline Git work.

        Returns false only when the bounded pending map is full. In that case
        pending detail collapses to one reconciliation-required flag; the
        evaluator later walks known row keys (never an inline full sweep).
        """
        key = (session_name, repo_name)
        now = time.monotonic()
        pending = self._pending_invalidations.get(key)
        if pending is not None:
            first, _last, reasons = pending
            if len(reasons) < 8:
                reasons.add(reason)
            else:
                reasons.add("multiple")
            self._pending_invalidations[key] = (first, now, reasons)
        elif len(self._pending_invalidations) < MAX_PENDING_INVALIDATIONS:
            self._pending_invalidations[key] = (now, now, {reason})
        else:
            self._pending_invalidations.clear()
            self._full_reconciliation_required = True
            logger.warning(
                "worktree_monitor: invalidation queue overflow; reconciliation required",
            )
            accepted = False
            if self._invalidation_event is not None:
                self._invalidation_event.set()
            return accepted
        if self._invalidation_event is not None:
            self._invalidation_event.set()
        return True

    def invalidate_repo(self, repo_name: str, *, reason: str) -> int:
        """Enqueue every cached row whose target repository may have moved."""
        keys = {
            (row.session_name, row.repo_name)
            for row in self._cache if row.repo_name == repo_name
        }
        for session_name, name in keys:
            self.invalidate(session_name, name, reason=reason)
        return len(keys)

    async def refresh_local_one(
        self, session_name: str, repo_name: str,
    ) -> list[WorktreeState]:
        """Re-evaluate one row locally and publish, without capability I/O.

        The executor accepts a configured ceiling of two for future scheduling,
        but the monitor lock intentionally serializes evaluations today. This
        keeps cache replacement ordered and makes effective concurrency one.
        """
        if self._lock is None:
            self._lock = asyncio.Lock()
        vm_rows = await _vm_rows(lambda name: name == session_name, self._cache)
        async with self._lock:
            previous = next(
                (
                    row for row in self._cache
                    if (row.session_name, row.repo_name)
                    == (session_name, repo_name)
                ),
                None,
            )
            if self._invalidation_executor is None:
                self._invalidation_executor = ThreadPoolExecutor(
                    max_workers=self._evaluator_concurrency,
                    thread_name_prefix="worktree-evaluator",
                )
            def _scan_target():
                rows = scan_all_worktrees(
                    session_filter=lambda name: name == session_name,
                    repo_filter=lambda name: name == repo_name,
                )
                still_exists = bool(
                    previous is not None and previous.worktree_path.exists()
                )
                return rows, still_exists

            rows, previous_still_exists = await (
                asyncio.get_running_loop().run_in_executor(
                    self._invalidation_executor,
                    _scan_target,
                )
            )
            replacement = next(
                (row for row in rows if row.repo_name == repo_name), None,
            )
            if replacement is None:
                # A microVM session's clone is in its guest (E2.3).
                replacement = next(
                    (row for row in vm_rows if row.repo_name == repo_name), None,
                )
            kept = [
                row for row in self._cache
                if (row.session_name, row.repo_name) != (session_name, repo_name)
            ]
            if replacement is not None:
                kept.append(replacement)
            elif previous is not None and previous_still_exists:
                # An unreadable/partial scan is not evidence of deletion.
                # Retain the last authoritative row until reconciliation can
                # either read it or observe that its directory is truly gone.
                kept.append(previous)
            self._cache = kept
            if not self._read_all:
                self._read_alone.add((session_name, repo_name))
            await self.refresh_rendered_cache()
            snapshot = list(self._cache)
            self._snapshot_sequence += 1
            sequence = self._snapshot_sequence
        await self._notify_snapshot(sequence, snapshot)
        return snapshot

    async def _invalidation_loop(self) -> None:
        """Drain coalesced row hints through one local-Git evaluator."""
        assert self._invalidation_event is not None
        while True:
            if self._full_reconciliation_required:
                self._full_reconciliation_required = False
                keys = list(dict.fromkeys(
                    (row.session_name, row.repo_name) for row in self._cache
                ))
                for key in keys:
                    try:
                        await self.refresh_local_one(*key)
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        logger.exception(
                            "worktree_monitor: overflow reconciliation failed row=%s",
                            key,
                        )
                    await asyncio.sleep(0)
                continue
            if not self._pending_invalidations:
                self._invalidation_event.clear()
                await self._invalidation_event.wait()
            now = time.monotonic()
            due_key = None
            next_due = None
            for key, (first, last, _reasons) in self._pending_invalidations.items():
                due = min(
                    last + INVALIDATION_QUIET_SECONDS,
                    first + INVALIDATION_MAX_SECONDS,
                )
                if due <= now:
                    due_key = key
                    break
                next_due = due if next_due is None else min(next_due, due)
            if due_key is None:
                delay = max(0.0, (next_due or now) - now)
                self._invalidation_event.clear()
                try:
                    await asyncio.wait_for(
                        self._invalidation_event.wait(), timeout=delay,
                    )
                    continue
                except asyncio.TimeoutError:
                    continue
            _first, _last, reasons = self._pending_invalidations.pop(due_key)
            evaluation_started = time.monotonic()
            calls_before = git_call_count()
            try:
                await self.refresh_local_one(*due_key)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    "worktree_monitor: invalidation failed row=%s reasons=%s",
                    due_key, sorted(reasons),
                )
            else:
                logger.info(
                    "worktree_monitor: targeted row=%s reasons=%s "
                    "queue_delay=%.3fs duration=%.3fs git_calls=%d",
                    due_key, sorted(reasons), evaluation_started - _first,
                    time.monotonic() - evaluation_started,
                    git_call_count() - calls_before,
                )
            await asyncio.sleep(0)

    def get_source_control(self, session_name: str, repo_name: str) -> dict | None:
        """Return the cached source_control snapshot for a row, if any."""
        return self._source_control_cache.get((session_name, repo_name))

    def _clear_persisted_nag_mode(self, key: tuple[str, str]) -> None:
        """Delete the persisted watch row for ``key`` if one exists, and
        nobody has set the watch anew meanwhile."""
        def clear():
            setting = settings_ops.read_set_key(
                WATCH_SET_ID,
                _watch_key(*key),
                org=_store_org(key[0]),
            )
            if setting is not None and key not in self._nag_modes:
                settings_ops.remove_setting(setting["id"], org=_store_org(key[0]))
        store_saves.beside(clear, "worktree_monitor: clearing a watch that is over")

    def _clear_persisted_terminal_fires(self, key: tuple[str, str]) -> None:
        """Delete all persisted terminal-fire ledger rows for ``key``."""
        settings_ops.remove_settings_by_key_prefix(
            TERMINAL_FIRE_SET_ID,
            prefix=f"{key[0]}:{key[1]}",
            org=_store_org(key[0]),
        )

    def _has_persisted_terminal_fire(
        self,
        key: tuple[str, str],
        review_id: str,
        head_sha: str,
    ) -> bool:
        """True when this exact terminal PR head already fired once."""
        return settings_ops.read_set_key(
            TERMINAL_FIRE_SET_ID,
            _terminal_fire_key(key[0], key[1], review_id, head_sha),
            org=_store_org(key[0]),
        ) is not None

    def _rehydrate_nag_mode(self, key: tuple[str, str]) -> tuple[str, float] | None:
        """Load persisted watch state into the in-memory timers once.

        The Setting stores wall-clock timestamps; this helper converts
        them into the monotonic values the live poller uses.
        """
        if key in self._nag_settings_hydrated:
            return self._nag_modes.get(key)
        self._nag_settings_hydrated.add(key)

        setting = _read_watch_setting(*key)
        if setting is None or not isinstance(setting.payload, dict):
            return None

        payload = setting.payload
        mode = str(payload.get("mode") or NAG_DEFAULT)
        expires_at = payload.get("expires_at")
        if mode not in NAG_MODES or not isinstance(expires_at, (int, float)):
            self._clear_persisted_nag_mode(key)
            return None

        now_wall = time.time()
        remaining = float(expires_at) - now_wall
        if remaining <= 0.0 or mode == NAG_SILENT:
            self._clear_persisted_nag_mode(key)
            return None

        now_mono = time.monotonic()
        entry = (mode, now_mono + remaining)
        self._nag_modes[key] = entry
        if mode == NAG_WHEN_DONE:
            armed_at = payload.get("armed_at")
            if isinstance(armed_at, (int, float)):
                elapsed = max(0.0, now_wall - float(armed_at))
                self._armed_at[key] = now_mono - elapsed
            else:
                self._armed_at[key] = now_mono
        else:
            self._armed_at.pop(key, None)
        return entry

    def get_nag_mode(self, session_name: str, repo_name: str) -> str:
        """Return the live nag mode for a row.

        ``silent`` is returned both when no row entry exists and when
        the row's nag mode has expired — there's no concept of an
        "infinite" nag request (per Jeremy 2026-04-30). Callers don't
        have to know about expiry; the timer is invisible to the
        polling decision tree.
        """
        key = (session_name, repo_name)
        entry = self._nag_modes.get(key)
        if entry is None:
            entry = self._rehydrate_nag_mode(key)
        if entry is None:
            return NAG_DEFAULT
        mode, expiry = entry
        if time.monotonic() >= expiry:
            self._nag_modes.pop(key, None)
            self._armed_at.pop(key, None)
            self._clear_persisted_nag_mode(key)
            return NAG_DEFAULT
        return mode

    def get_nag_expiry_remaining(self, session_name: str, repo_name: str) -> float:
        """Seconds remaining on the row's nag mode (0.0 if silent/expired).

        UI surfaces this as a countdown so the operator knows when the
        nag will lapse and can re-arm if they still want to be paged.
        """
        key = (session_name, repo_name)
        entry = self._nag_modes.get(key)
        if entry is None:
            entry = self._rehydrate_nag_mode(key)
        if entry is None:
            return 0.0
        _mode, expiry = entry
        if time.monotonic() >= expiry:
            self._nag_modes.pop(key, None)
            self._armed_at.pop(key, None)
            self._clear_persisted_nag_mode(key)
            return 0.0
        return max(0.0, expiry - time.monotonic())

    def set_nag_mode(
        self,
        session_name: str,
        repo_name: str,
        mode: str,
        *,
        duration_seconds: float | None = None,
        reset_fired: bool = True,
    ) -> str:
        """Persist a nag mode for a row with a hard time limit.

        Per Jeremy (2026-04-30) every watch request is time-limited —
        an operator can never request infinite nags. ``mode=silent``
        clears the entry. Other modes record an expiry monotonic
        instant; ``duration_seconds`` defaults to
        :data:`NAG_DEFAULT_DURATION_SECONDS` and is clamped down to
        :data:`NAG_MAX_DURATION_SECONDS`. The poll decision tree then
        treats an expired entry exactly as silent — no further fetches.

        Updates the cached source_control snapshot in place when
        present so the next ``GET /api/worktrees`` reflects the new
        mode + remaining duration without waiting on the 30s loop.

        ``reset_fired=False`` re-arms ``nag_done`` without forgetting which
        head commits already reported: the automatic re-arm on push uses it,
        so a PR document GitHub has not yet moved to the pushed commit cannot
        re-report the previous commit's result. An explicit arm (the
        ``nag_when_terminal`` refresh) keeps the default and re-notifies.
        """
        if mode not in NAG_MODES:
            raise ValueError(
                f"invalid nag mode: {mode!r}; expected one of {sorted(NAG_MODES)}"
            )
        key = (session_name, repo_name)
        self._nag_settings_hydrated.add(key)

        if mode == NAG_SILENT:
            # Silent doesn't need a timer — clear the entry so
            # get_nag_mode + the watch block both reflect plain silent.
            self._nag_modes.pop(key, None)
            self._armed_at.pop(key, None)
            self._terminal_fired.pop(key, None)
            self._clear_persisted_nag_mode(key)
            self._clear_persisted_terminal_fires(key)
            cached = self._source_control_cache.get(key)
            if cached is not None:
                cached["watch"] = {"mode": NAG_SILENT}
            return mode

        if duration_seconds is None:
            duration_seconds = NAG_DEFAULT_DURATION_SECONDS
        if duration_seconds <= 0:
            raise ValueError(
                f"invalid nag duration: {duration_seconds!r}; must be > 0"
            )
        # Clamp to the absolute ceiling — even an explicit longer
        # request gets capped here so the safety guarantee holds.
        duration_seconds = min(float(duration_seconds), NAG_MAX_DURATION_SECONDS)
        now = time.monotonic()
        now_wall = time.time()
        expiry = now + duration_seconds
        self._nag_modes[key] = (mode, expiry)
        payload = {
            "mode": mode,
            "expires_at": now_wall + duration_seconds,
        }
        if mode == NAG_WHEN_DONE:
            # Reset the smart-cadence clock and clear any stale
            # fired-state so a re-arm re-notifies when checks
            # terminalize again at the current head_sha.
            self._armed_at[key] = now
            if reset_fired:
                self._terminal_fired[key] = {}
                self._clear_persisted_terminal_fires(key)
            payload["armed_at"] = now_wall
        else:
            # Other modes (currently nag_all) don't use the smart-cadence
            # clock; drop any leftover entry from a previous nag_done
            # cycle.
            self._armed_at.pop(key, None)
        settings_ops.upsert_by_key(
            WATCH_SET_ID,
            WATCH_REVISION,
            _watch_key(*key),
            payload,
            org=_store_org(session_name),
        )

        cached = self._source_control_cache.get(key)
        if cached is not None:
            cached["watch"] = {
                "mode": mode,
                "expires_in_seconds": int(duration_seconds),
            }
        return mode

    async def track_review(
        self, session_name: str, repo_name: str, *, reason: str,
    ) -> bool:
        """Start CI tracking for a row whose pull request was just created or
        pushed: arm ``nag_done`` for its 2-hour window and refresh the row's
        PR state now, so the Worktrees card shows the PR at once and the
        session receives one CrossTalk per PR as its checks finish.

        Only rows with a review binding are tracked — an unbound row's
        background polling would fall back to branch scanning, the
        rate-limited path bindings replaced. Returns whether tracking
        started. The prior fired ledger is kept, so a re-arm after a push
        reports the new head commit only.
        """
        row = next(
            (
                r for r in self._cache
                if r.session_name == session_name and r.repo_name == repo_name
            ),
            None,
        )
        if row is None:
            rows = await self.refresh_one(session_name, repo_name)
            row = next(
                (
                    r for r in rows
                    if r.session_name == session_name and r.repo_name == repo_name
                ),
                None,
            )
            if row is None:
                logger.info(
                    "worktree_monitor: no tracking for %s/%s (%s): no worktree row",
                    session_name, repo_name, reason,
                )
                return False
        if not await asyncio.to_thread(_read_bindings, row):
            logger.info(
                "worktree_monitor: no tracking for %s/%s (%s): branch %r has no "
                "review binding",
                session_name, repo_name, reason, row.branch,
            )
            return False
        # A row someone set to report every change keeps doing so; it only
        # lasts at least as long as this push's checks are tracked.
        mode = self.get_nag_mode(session_name, repo_name)
        if mode != NAG_ALL_CHANGES:
            mode = NAG_WHEN_DONE
        self.set_nag_mode(
            session_name, repo_name, mode,
            duration_seconds=max(
                NAG_DONE_TIMEOUT_SECONDS,
                self.get_nag_expiry_remaining(session_name, repo_name)
                if mode == NAG_ALL_CHANGES else 0.0),
            reset_fired=False,
        )
        await self.refresh_one(session_name, repo_name)
        logger.info(
            "worktree_monitor: tracking CI for %s/%s branch %r (%s) for %ds",
            session_name, repo_name, row.branch, reason,
            int(NAG_DONE_TIMEOUT_SECONDS),
        )
        return True

    def set_terminal_notifier(
        self,
        notifier: Callable[[str, str], Awaitable[None]] | None,
    ) -> None:
        """Register the async hook used to deliver terminal CrossTalks.

        Server startup calls this with ``_send_dashboard_ui_crosstalk``;
        tests pass a stub. ``None`` clears the hook (no notifications
        will fire). Idempotent — calling twice replaces the hook.
        """
        self._terminal_notifier = notifier

    async def refresh(
        self,
        *,
        force_capabilities: bool = False,
        session_filter: Callable[[str], bool] | None = None,
    ) -> list[WorktreeState]:
        """Force a scan and replace the cache.

        The underlying git sweep is binary-safe, including merge-tree
        eligibility checks for commits that add image assets.

        ``force_capabilities=True`` bypasses the per-row TTL and any
        active rate-limit back-off for EVERY live row — fan-out
        capability fetch. Today's only callers are tests; the
        operator-facing top-level refresh now passes the default
        (local-git only) and uses :meth:`refresh_one` for scoped
        operator-explicit fetches.

        ``session_filter`` scopes the git sweep to matching session
        names (the org-scoped worktrees page refresh); non-matching
        sessions keep their cached rows instead of being rescanned.
        """
        if self._lock is None:
            self._lock = asyncio.Lock()
        first = session_filter is None and not self._read_all
        if first and self._first_scan is not None:
            await self._first_scan.wait()       # one scan of everything serves both
            return list(self._cache)
        if first:
            self._first_scan = asyncio.Event()
        try:
            return await self._refresh(session_filter, first, force_capabilities)
        finally:
            if first:
                self._first_scan.set()
                self._first_scan = None

    async def _refresh(self, session_filter, first: bool, force_capabilities: bool) -> list[WorktreeState]:
        """The body of :meth:`refresh`; *first*: nothing has read everything yet."""
        if first:
            self._read_alone.clear()
        vm_rows = await _vm_rows(session_filter, self._cache)
        sweep_start = time.monotonic()
        calls_before = git_call_count()
        hits_before, misses_before = scan_cache_stats()
        if first:
            # Everything, which takes a while: without the lock, so that a
            # request about one worktree isn't kept waiting for all of them.
            scanned = await asyncio.to_thread(scan_all_worktrees)
        async with self._lock:
            if first:
                # A row read on its own meanwhile is newer than the scan's, and
                # one found gone stays gone.
                def key(row):
                    return row.session_name, row.repo_name

                in_vm, alone = {key(r) for r in vm_rows}, self._read_alone
                newer = [r for r in self._cache if key(r) in alone]
                rows = [r for r in scanned if key(r) not in alone] + [r for r in newer if key(r) not in in_vm]
                vm_rows = [r for r in vm_rows if key(r) not in alone] + [r for r in newer if key(r) in in_vm]
            elif session_filter is None:
                rows = await asyncio.to_thread(scan_all_worktrees)
            else:
                rows = await asyncio.to_thread(
                    lambda: scan_all_worktrees(session_filter=session_filter)
                )
            sweep_seconds = time.monotonic() - sweep_start
            hits_after, misses_after = scan_cache_stats()
            git_calls = git_call_count() - calls_before
            if session_filter is not None:
                kept = [
                    row for row in self._cache
                    if not session_filter(row.session_name)
                ]
                self._cache = kept + rows + vm_rows
                if not self._read_all:
                    self._read_alone.update((r.session_name, r.repo_name) for r in rows)
            else:
                self._cache = rows + vm_rows
            live_count = sum(1 for row in rows if row.session_live)
            logger.info(
                "worktree_monitor: sweep took %.2fs rows=%d live=%d git_calls=%d "
                "cache_hits=%d cache_misses=%d%s",
                sweep_seconds, len(rows), live_count, git_calls,
                hits_after - hits_before, misses_after - misses_before,
                " (scoped)" if session_filter is not None else "",
            )
            await self._refresh_source_control(
                rows, force_capabilities=force_capabilities,
            )
            # Pre-render the payload on the worker thread now that rows and
            # source-control snapshots are settled, so /api/worktrees serves
            # pre-encoded bytes without git or json.dumps (auto-yq27f).
            await self.refresh_rendered_cache()
            if session_filter is None:
                self._read_all = True
                if self._read_all_event is not None:
                    self._read_all_event.set()
            snapshot = list(self._cache)
            self._snapshot_sequence += 1
            sequence = self._snapshot_sequence

        # Publishing is deliberately outside ``_lock``: a slow or failed SSE
        # delivery must never hold up another authoritative Git refresh.
        await self._notify_snapshot(sequence, snapshot)
        return snapshot

    async def refresh_one(
        self, session_name: str, repo_name: str,
    ) -> list[WorktreeState]:
        """Force-refresh a single row's source_control snapshot.

        The operator-explicit force-GET path: scoped to one
        ``(session, repo)``. Re-runs the local-git scan (for
        consistency with the top-level refresh) and then fetches
        fresh capability data for ONLY the target row, bypassing TTL
        + per-row poll budget. The rate-limit backoff is still
        respected — refusing to re-fetch while the limit is hot
        would be the wrong move only if the operator could parse it
        themselves; the backoff already protects against deepening
        the hole.

        When the row isn't found / isn't live, the local-git scan
        still runs and the cache is updated, but no capability
        fetch happens. Returns the full row list so the caller can
        serve the updated snapshot.
        """
        if self._lock is None:
            self._lock = asyncio.Lock()
        vm_rows = await _vm_rows(lambda name: name == session_name, self._cache)
        async with self._lock:
            # Scope the git sweep to the one session being refreshed —
            # a single overlay Refresh click shouldn't pay for a full
            # sweep of every other session's worktrees.
            rows = await asyncio.to_thread(
                lambda: scan_all_worktrees(
                    session_filter=lambda name: name == session_name,
                )
            )
            kept = [row for row in self._cache if row.session_name != session_name]
            self._cache = kept + rows + vm_rows
            if not self._read_all:
                self._read_alone.update({(r.session_name, r.repo_name) for r in rows} | {(session_name, repo_name)})
            target = next(
                (
                    r for r in rows
                    if r.session_name == session_name
                    and r.repo_name == repo_name
                ),
                None,
            )
            if target is not None and not target.session_live:
                # Dead sessions have no container to exec into, but a row
                # whose owner has a vault credential mapped refreshes in host
                # mode, bound or not (auto-rn1dp; auto-0zlbj; auto-l3j2q). A
                # mapped entry that does not open still refreshes, so the row
                # shows the error naming the entry. Other dead rows skip —
                # the legacy fallback needs the container.
                if not _owner_mapped(target):
                    target = None
            if target is not None:
                await self._refresh_one_source_control(target, rows)
            await self.refresh_rendered_cache()
            snapshot = list(self._cache)
            self._snapshot_sequence += 1
            sequence = self._snapshot_sequence

        await self._notify_snapshot(sequence, snapshot)
        return snapshot

    async def discover_prs(self, rows: list[WorktreeState]) -> None:
        """Repo-level PR discovery for the operator-initiated Refresh.

        One host-mode ``gh pr list --repo <slug>`` per GitHub-backed repo
        among ``rows`` (auto-jwbgb, design f7c4c109-91a §Phase 1b), then
        LOCAL matching of ``headRefName`` against every row's branch —
        dead sessions included. Matched rows without bindings get them
        auto-seeded (same mechanism as the legacy per-row path); matched
        and unmatched rows alike get an authoritative snapshot, so "no
        PRs for this branch" becomes a stated fact instead of an unknown.
        Repos without a parseable GitHub remote or without a host token
        are skipped — token-less repos surface state=unavailable on rows
        that have no cached snapshot yet, never clobbering a good cache.

        MUST only run on operator-initiated refreshes (rate-limit
        discipline) — the background tick never calls this.

        Holds the monitor lock: the round-6 live race lost 18 of 29
        freshly-written snapshots because discovery mutated the cache
        concurrently with the startup sweep's read-then-replace in
        ``_refresh_source_control``. Every cache writer serializes on
        ``self._lock``.
        """
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            await self._discover_prs_locked(rows)

    async def _discover_prs_locked(self, rows: list[WorktreeState]) -> None:
        now = time.monotonic()
        if now < self._capability_backoff_until:
            logger.info(
                "worktree_monitor: discovery skipped — rate-limit backoff hot "
                "(%.0fs remaining)",
                self._capability_backoff_until - now,
            )
            return

        groups: dict[str, list[WorktreeState]] = {}
        for row in rows:
            groups.setdefault(row.repo_name, []).append(row)
        logger.info(
            "worktree_monitor: discovery over %d rows in %d repo groups: %s",
            len(rows), len(groups),
            {name: len(g) for name, g in groups.items()},
        )

        for repo_name, group in groups.items():
            host_and_slug = derive_repo_host_and_slug(group[0].managed_clone)
            if host_and_slug is None:
                logger.info(
                    "worktree_monitor: discovery skipping %s — no parseable "
                    "GitHub remote on %s",
                    repo_name, group[0].managed_clone,
                )
                continue
            host, slug = host_and_slug
            stdout, failure = await source_control_repo_reviews_v1(
                host, slug,
                org=org_for_session(group[0].session_name),
                timeout=int(_GITHUB_REVIEW_TIMEOUT),
            )
            logger.info(
                "worktree_monitor: discovery %s (%s) → failure=%s stdout_bytes=%d",
                slug, repo_name, failure, len(stdout or ""),
            )

            if failure == FAILURE_NO_HOST_TOKEN:
                for row in group:
                    key = (row.session_name, row.repo_name)
                    if key not in self._source_control_cache:
                        self._source_control_cache[key] = _degraded_snapshot(
                            state="unavailable",
                            reason=FAILURE_NO_HOST_TOKEN,
                            watch_mode=self.get_nag_mode(*key),
                        )
                continue
            if failure is not None:
                if failure == FAILURE_RATE_LIMITED:
                    self._capability_backoff_until = (
                        time.monotonic() + RATE_LIMIT_BACKOFF_SECONDS
                    )
                    return
                # Make the failure VISIBLE on rows that have nothing
                # cached — a blank card reads as "never checked", which
                # is how the host-gh-2.4.0 field rejection hid for a
                # whole verification pass. Good caches are never
                # clobbered.
                for row in group:
                    key = (row.session_name, row.repo_name)
                    if key not in self._source_control_cache:
                        self._source_control_cache[key] = _degraded_snapshot(
                            state="degraded",
                            reason=failure,
                            watch_mode=self.get_nag_mode(*key),
                        )
                continue  # detail logged by the service

            def _mark_degraded(reason: str) -> None:
                for row in group:
                    key = (row.session_name, row.repo_name)
                    if key not in self._source_control_cache:
                        self._source_control_cache[key] = _degraded_snapshot(
                            state="degraded",
                            reason=reason,
                            watch_mode=self.get_nag_mode(*key),
                        )

            try:
                prs = json.loads(stdout or "[]")
            except ValueError:
                logger.warning(
                    "worktree_monitor: discovery got unparseable pr list for %s",
                    slug,
                )
                _mark_degraded("unparseable_pr_list")
                continue
            if not isinstance(prs, list):
                _mark_degraded("unparseable_pr_list")
                continue

            wrote = 0
            for row in group:
                key = (row.session_name, row.repo_name)
                mine = [
                    p for p in prs
                    if isinstance(p, dict) and p.get("headRefName") == row.branch
                ]
                if mine:
                    local_shas = tuple(
                        c.sha for c in (row.commits or [])
                        if getattr(c, "sha", None)
                    )
                    stack = normalize_review_stack(
                        json.dumps(mine), local_commit_shas=local_shas,
                    )
                    if stack and not _read_bindings(row):
                        try:
                            await asyncio.to_thread(
                                _seed_bindings_from_legacy_reviews, row, stack,
                            )
                        except Exception:
                            logger.warning(
                                "worktree_monitor: discovery bind-seed failed "
                                "for %s/%s",
                                row.session_name, row.repo_name, exc_info=True,
                            )
                    snapshot = _ready_snapshot(
                        [r.to_dict() for r in stack],
                        watch_mode=self.get_nag_mode(*key),
                    )
                else:
                    snapshot = _ready_snapshot(
                        [], watch_mode=self.get_nag_mode(*key),
                    )
                self._source_control_cache[key] = snapshot
                self._source_control_fetched_at[key] = now
                wrote += 1
            logger.info(
                "worktree_monitor: discovery %s → %d open PRs, wrote %d/%d snapshots",
                slug, len(prs), wrote, len(group),
            )

    async def refresh_bound_rows(self, rows: list[WorktreeState]) -> None:
        """Chase full PR state (REST-by-id + check-runs) for bound rows.

        Runs after discovery inside the operator's org Refresh: discovery
        hydrates identity only (scalar fields — the GraphQL node-cap
        lesson), so without this pass a discovered PR wears a green badge
        with zero checks behind it. Bounded and cheap by construction —
        one ETag'd fetch per row that actually has bindings; rows without
        bindings are untouched. Never called on background ticks.
        Serializes on the monitor lock like every other cache writer.
        """
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            await self._refresh_bound_rows_locked(rows)

    async def _refresh_bound_rows_locked(self, rows: list[WorktreeState]) -> None:
        bindings_by_key = await asyncio.to_thread(_read_bindings_batch, rows)
        bound = [
            row for row in rows
            if bindings_by_key.get((row.session_name, row.repo_name))
        ]
        if not bound:
            return
        logger.info(
            "worktree_monitor: chasing checks for %d bound rows", len(bound),
        )
        for row in bound:
            await self._refresh_one_source_control(row, rows)

    async def _refresh_one_source_control(
        self, row: WorktreeState, all_rows: list[WorktreeState],
    ) -> None:
        """Single-row source_control fetch for the operator-explicit path.

        Bypasses TTL + poll budget but still respects rate-limit
        backoff. Updates the cache + fetched_at + poll_history in
        place; arms or clears the backoff based on the response.

        When the row has one or more declared bindings, REST-by-id
        ops drive the refresh (separate quota from GraphQL, ETag 304s
        are free). When no bindings exist, falls back to the legacy
        ``gh pr list`` auto-detect path so unbound rows still refresh.
        """
        key = (row.session_name, row.repo_name)
        now = time.monotonic()
        if now < self._capability_backoff_until:
            # Backoff is hot — refuse to deepen the hole. Surface
            # the back-off explicitly to the caller via the cache.
            self._source_control_cache[key] = _degraded_snapshot(
                state="degraded",
                reason=FAILURE_RATE_LIMITED,
                watch_mode=self.get_nag_mode(*key),
                details={
                    "backoff_seconds_remaining": max(
                        0, int(self._capability_backoff_until - now),
                    ),
                },
            )
            return

        bindings = _read_bindings(row)
        rate_limited = False
        try:
            if bindings:
                snapshot, rate_limited = await _refresh_bindings_via_rest(
                    row, all_rows, bindings,
                    watch_mode=self.get_nag_mode(*key),
                )
            else:
                snapshot = await _fetch_source_control(
                    row, all_rows,
                    watch_mode=self.get_nag_mode(*key),
                )
        except Exception as exc:
            logger.warning(
                "worktree_monitor: refresh_one failed for %s/%s: %s",
                row.session_name, row.repo_name, exc,
            )
            self._source_control_cache[key] = _degraded_snapshot(
                state="degraded",
                reason="probe_failed",
                watch_mode=self.get_nag_mode(*key),
            )
            return

        self._record_poll(key, now)
        self._source_control_cache[key] = snapshot
        self._source_control_fetched_at[key] = now
        await self._fire_terminal_transitions(key, snapshot)

        if rate_limited or snapshot.get("reason") == FAILURE_RATE_LIMITED:
            self._capability_backoff_until = now + RATE_LIMIT_BACKOFF_SECONDS
            logger.warning(
                "worktree_monitor: refresh_one hit rate-limit on %s/%s; "
                "backing off capability fetches for %ds",
                row.session_name, row.repo_name, int(RATE_LIMIT_BACKOFF_SECONDS),
            )
        elif self._capability_backoff_until > 0:
            # Clean response — clear any stale back-off.
            self._capability_backoff_until = 0.0

    async def _fire_terminal_transitions(
        self, key: tuple[str, str], snapshot: dict,
    ) -> None:
        """Fire one CrossTalk per PR that just transitioned to terminal.

        Only runs for rows armed under :data:`NAG_WHEN_DONE`. The fired
        ledger is keyed by ``head_sha``, so a subsequent push that
        produces a new head_sha re-fires once it terminalizes again.
        Best-effort: notifier failures are logged but never propagated
        — the cache write that triggered this call already succeeded.
        """
        if self.get_nag_mode(*key) != NAG_WHEN_DONE:
            return
        notifier = self._terminal_notifier
        if notifier is None:
            return
        if not isinstance(snapshot, dict):
            return
        if snapshot.get("state") != "ready":
            return
        reviews = snapshot.get("reviews")
        if not reviews:
            single = snapshot.get("review")
            reviews = [single] if single else []
        fired = self._terminal_fired.setdefault(key, {})
        session_name, _repo = key
        for review in reviews:
            if not isinstance(review, dict):
                continue
            if not _is_review_terminal(review):
                continue
            if not review.get("checks_stable"):
                # Terminal-looking but not yet confirmed stable across
                # two consecutive fetches for this exact head_sha — hold
                # off firing until the next poll re-confirms it.
                continue
            review_id = (
                review.get("review_id")
                or (str(review.get("number")) if review.get("number") else "")
            )
            if not review_id:
                continue
            head_sha = review.get("head_sha") or ""
            if fired.get(review_id) == head_sha:
                continue
            if head_sha and self._has_persisted_terminal_fire(key, review_id, head_sha):
                fired[review_id] = head_sha
                continue
            message = _format_terminal_message(review)
            try:
                await notifier(session_name, message)
            except Exception:
                logger.warning(
                    "worktree_monitor: terminal CrossTalk notifier failed "
                    "for %s/%s review=%s",
                    session_name, _repo, review_id, exc_info=True,
                )
                continue
            fired[review_id] = head_sha
            if head_sha:
                try:
                    await asyncio.to_thread(
                        settings_ops.upsert_by_key,
                        TERMINAL_FIRE_SET_ID,
                        TERMINAL_FIRE_REVISION,
                        _terminal_fire_key(session_name, _repo, review_id, head_sha),
                        {"fired_at": time.time()},
                        org=_store_org(session_name),
                    )
                except Exception:
                    logger.warning(
                        "worktree_monitor: terminal fire ledger write failed "
                        "for %s/%s review=%s",
                        session_name, _repo, review_id, exc_info=True,
                    )

    def _watch_ttl_elapsed(self, key: tuple[str, str], now: float) -> bool:
        """True when the watch-active row's TTL window has lapsed."""
        last = self._source_control_fetched_at.get(key)
        if last is None:
            return True
        return (now - last) >= SOURCE_CONTROL_WATCH_TTL_SECONDS

    def _record_poll(self, key: tuple[str, str], now: float) -> None:
        """Stamp a poll timestamp into the row's sliding-window budget."""
        history = self._poll_history.setdefault(key, deque())
        history.append(now)
        # Trim entries outside the rolling-hour window so the deque
        # length is the count of recent polls.
        cutoff = now - _POLL_WINDOW_SECONDS
        while history and history[0] < cutoff:
            history.popleft()

    def _poll_budget_remaining(self, key: tuple[str, str], now: float) -> int:
        """Polls left in the row's sliding-hour budget (≥ 0)."""
        history = self._poll_history.get(key)
        if history is None:
            return MAX_POLLS_PER_HOUR_PER_ROW
        cutoff = now - _POLL_WINDOW_SECONDS
        recent = sum(1 for t in history if t >= cutoff)
        return max(0, MAX_POLLS_PER_HOUR_PER_ROW - recent)

    def _should_poll_in_background(
        self, key: tuple[str, str], cached: dict | None, now: float,
    ) -> bool:
        """Decide whether to fetch this row in a background tick.

        Two armed-row regimes:

        * :data:`NAG_WHEN_DONE` (auto-bugm6) — smart cadence keyed off
          ``armed_at``. Polls at ``next_poll_delay`` intervals (30s,
          60s, 300s tiers) until the 2-hour cap, regardless of whether
          the cached review is still running. Once the cap elapses
          ``next_poll_delay`` returns ``None`` and the row stops
          polling. The smart cadence's own ceiling replaces the
          flat-budget gate for these rows.
        * :data:`NAG_ALL_CHANGES` — legacy gate: cached running review
          + watch TTL + sliding-hour poll budget.

        Silent rows never poll. Operator-forced refresh callers do not
        consult this — they always fetch.
        """
        mode = self.get_nag_mode(*key)
        if mode == NAG_SILENT:
            return False
        if cached is None:
            return False  # never had a snapshot; an operator refresh has to seed it

        if mode == NAG_WHEN_DONE:
            armed_at = self._armed_at.get(key)
            if armed_at is None:
                # Mode says nag_done but the smart-cadence clock was
                # never armed — defensive fallback so we don't
                # accidentally hammer gh on background ticks.
                return False
            elapsed = now - armed_at
            if elapsed >= NAG_DONE_TIMEOUT_SECONDS:
                return False  # 2h cap reached — disarm via cadence
            # Spec: first poll fires at t=arm+30s; subsequent polls
            # follow ``next_poll_delay`` for the current regime.
            if elapsed < 30:
                return False
            last_fetch = self._source_control_fetched_at.get(key)
            if last_fetch is None or last_fetch < armed_at:
                return True  # first poll since arm
            delay = next_poll_delay(elapsed)
            if delay is None:
                return False
            return (now - last_fetch) >= delay

        # Plural ``reviews`` is the canonical shape post-binding migration;
        # legacy ``review`` (singular) is read as fallback for older cache
        # entries seeded before the migration.
        reviews = cached.get("reviews")
        if not reviews:
            single = cached.get("review")
            reviews = [single] if single else []
        if not any((r and r.get("running")) for r in reviews):
            return False
        if not self._watch_ttl_elapsed(key, now):
            return False
        if self._poll_budget_remaining(key, now) <= 0:
            return False
        return True

    async def _refresh_source_control(
        self,
        rows: list[WorktreeState],
        *,
        force_capabilities: bool = False,
    ) -> None:
        """Fan out source_control fetches for live rows, concurrently.

        Skips a per-row fetch when:
          - the row's cached snapshot is within TTL (and not forced), OR
          - the rate-limit back-off is active (and not forced).

        In both cases the existing snapshot is preserved so the UI
        stays stable; rows that have never been fetched stamp a
        synthesized degraded snapshot so the operator sees the back-off
        explicitly rather than a missing block.
        """
        live_rows = [r for r in rows if r.session_live]
        # Dead rows' snapshots are first-class since discovery/host-mode
        # (auto-rn1dp/jwbgb): carry them forward as long as the worktree
        # still exists — the background tick must never evict what an
        # operator refresh hydrated. Keys whose worktree vanished are
        # dropped (the GC property this rebuild always had).
        dead_carried = {}
        for row in rows:
            if row.session_live:
                continue
            key = (row.session_name, row.repo_name)
            cached = self._source_control_cache.get(key)
            if cached is not None:
                dead_carried[key] = cached
        if not live_rows:
            self._source_control_cache = dead_carried
            self._source_control_fetched_at = {
                k: v for k, v in self._source_control_fetched_at.items()
                if k in dead_carried
            }
            return

        now = time.monotonic()
        backoff_active = (
            not force_capabilities and now < self._capability_backoff_until
        )
        backoff_remaining = max(0, int(self._capability_backoff_until - now))

        # Decide per row: fetch or reuse the cached snapshot.
        #
        # Background ticks (force_capabilities=False) NEVER fetch by
        # default. The only exception is a watch-active row whose
        # cached snapshot shows running checks AND has poll budget
        # left — caught by ``_should_poll_in_background``. Every
        # other path carries the cached snapshot forward unchanged.
        # Operator-forced refreshes ignore all gates (subject only
        # to the rate-limit backoff above).
        rows_to_fetch: list[WorktreeState] = []
        carried: dict[tuple[str, str], dict] = {}
        binding_lookup_rows: list[WorktreeState] = []
        for row in live_rows:
            key = (row.session_name, row.repo_name)
            cached = self._source_control_cache.get(key)
            if backoff_active:
                if cached is not None:
                    carried[key] = cached
                else:
                    carried[key] = _degraded_snapshot(
                        state="degraded",
                        reason=FAILURE_RATE_LIMITED,
                        watch_mode=self.get_nag_mode(*key),
                        details={"backoff_seconds_remaining": backoff_remaining},
                    )
                continue
            if force_capabilities:
                rows_to_fetch.append(row)
                continue
            if self._should_poll_in_background(key, cached, now):
                rows_to_fetch.append(row)
                continue
            if cached is None:
                # Defer the sync sqlite read — batched into one
                # ``to_thread`` hop below instead of one per row on
                # the event loop.
                binding_lookup_rows.append(row)
                continue
            # Default background path: keep the cached snapshot
            # untouched. Unbound rows with no cache stay absent from
            # the snapshot map until an operator refresh seeds them.
            if cached is not None:
                carried[key] = cached

        if binding_lookup_rows:
            bindings_by_key = await asyncio.to_thread(
                _read_bindings_batch, binding_lookup_rows,
            )
            for row in binding_lookup_rows:
                key = (row.session_name, row.repo_name)
                bindings = bindings_by_key.get(key) or []
                if bindings:
                    # Restart resilience: rebuild the visible row from
                    # persistent bindings + review_state cache instead
                    # of forcing the operator to click Refresh after
                    # every dashboard process restart.
                    carried[key] = _compose_bound_snapshot(
                        row,
                        bindings=bindings,
                        watch_mode=self.get_nag_mode(*key),
                    )
                # Unbound rows with no cache stay absent from the
                # snapshot map until an operator refresh seeds them.

        # Fan out only the rows that actually need a fresh fetch.
        # Binding-backed watch rows must go through the REST path once
        # they clear their polling gate; the cache-only binding
        # composition path cannot move review/check state forward on
        # its own. ``nag_done`` uses the smart cadence, ``nag_all``
        # uses the legacy running/TTL/budget gate, and unbound rows
        # stay on the legacy ``_fetch_source_control`` path.
        async def _fetch_for_row(row: WorktreeState):
            row_key = (row.session_name, row.repo_name)
            row_mode = self.get_nag_mode(*row_key)
            bindings = await asyncio.to_thread(_read_bindings, row)
            if bindings and row_mode in (NAG_WHEN_DONE, NAG_ALL_CHANGES):
                snapshot, _rl = await _refresh_bindings_via_rest(
                    row, rows, bindings, watch_mode=row_mode,
                )
                return snapshot
            return await _fetch_source_control(
                row, rows, watch_mode=row_mode,
            )

        results: list = []
        if rows_to_fetch:
            results = await asyncio.gather(
                *(_fetch_for_row(row) for row in rows_to_fetch),
                return_exceptions=True,
            )

        new_cache: dict[tuple[str, str], dict] = {**dead_carried, **carried}
        new_fetched_at: dict[tuple[str, str], float] = {
            k: v for k, v in self._source_control_fetched_at.items()
            if k in carried or k in dead_carried
        }
        rate_limit_seen = False
        terminal_fire_targets: list[tuple[tuple[str, str], dict]] = []
        for row, snapshot in zip(rows_to_fetch, results):
            key = (row.session_name, row.repo_name)
            # Stamp the poll history regardless of outcome so a stuck
            # row that errors repeatedly still consumes its budget
            # rather than retrying forever.
            self._record_poll(key, now)
            if isinstance(snapshot, Exception):
                logger.warning(
                    "worktree_monitor: source_control fetch failed for %s/%s: %s",
                    row.session_name, row.repo_name, snapshot,
                )
                new_cache[key] = _degraded_snapshot(
                    state="degraded",
                    reason="probe_failed",
                    watch_mode=self.get_nag_mode(*key),
                )
                continue
            new_cache[key] = snapshot
            new_fetched_at[key] = now
            # Detect rate-limited responses and arm the back-off so
            # subsequent rows in the same refresh cycle (and the next
            # 30s tick) skip gh entirely.
            if snapshot.get("reason") == FAILURE_RATE_LIMITED:
                rate_limit_seen = True
            else:
                # Defer the actual notifier dispatch until after the
                # cache has been swapped — the helper reads
                # ``self.get_nag_mode`` and ``self._terminal_fired``,
                # which both stay consistent across the swap.
                terminal_fire_targets.append((key, snapshot))

        if rate_limit_seen:
            self._capability_backoff_until = now + RATE_LIMIT_BACKOFF_SECONDS
            logger.warning(
                "worktree_monitor: gh rate-limited; backing off capability "
                "fetches for %ds",
                int(RATE_LIMIT_BACKOFF_SECONDS),
            )
        elif force_capabilities and rows_to_fetch:
            # An operator-forced refresh that ran without seeing
            # rate-limit clears any stale back-off — auth/quota
            # recovered.
            self._capability_backoff_until = 0.0

        self._source_control_cache = new_cache
        self._source_control_fetched_at = new_fetched_at

        for fire_key, fire_snapshot in terminal_fire_targets:
            await self._fire_terminal_transitions(fire_key, fire_snapshot)

    async def start(self, *, wait_seconds: float | None = None) -> None:
        """Start the background loop, whose first turn reads everything.

        Waits for that first read at most *wait_seconds*; None: as long as it
        takes, 0: not at all. Until it is through, :attr:`ready` is False."""
        if self._started:
            return
        self._started = True
        self._read_all = False
        self._read_all_event = asyncio.Event()
        self._lock = asyncio.Lock()
        self._invalidation_event = asyncio.Event()
        began = time.monotonic()
        self._task = asyncio.create_task(self._loop())
        self._invalidation_task = asyncio.create_task(self._invalidation_loop())
        if wait_seconds != 0:
            try:
                await asyncio.wait_for(self._read_all_event.wait(), wait_seconds)
            except asyncio.TimeoutError:
                pass
        logger.info("worktree_monitor: background task started; waited %.1fs for the first read, %s",
                    time.monotonic() - began, "done" if self._read_all else "still reading")

    async def stop(self) -> None:
        """Cancel the polling loop and allow later restart."""
        if not self._started:
            return
        tasks = [self._task, self._invalidation_task, *self._reading.values()]
        for task in tasks:
            if task is None or task.done():
                continue
            try:
                task.cancel()
            except RuntimeError:
                pass
            try:
                await task
            except asyncio.CancelledError:
                pass
            except RuntimeError:
                pass
        self._task = None
        self._invalidation_task = None
        self._invalidation_event = None
        self._read_all_event = None
        self._reading.clear()
        self._pending_invalidations.clear()
        self._full_reconciliation_required = False
        executor = self._invalidation_executor
        self._invalidation_executor = None
        if executor is not None:
            await asyncio.to_thread(
                executor.shutdown, wait=True, cancel_futures=True,
            )
        self._lock = None
        self._started = False
        logger.info("worktree_monitor: background task stopped")

    async def _first_read(self) -> None:
        """Read everything once, trying again until it works: until then the
        list says it is still reading, which is true."""
        began = time.monotonic()
        while not self._read_all:
            try:
                await self.refresh()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("worktree_monitor: initial refresh failed; trying again")
                await asyncio.sleep(min(self._interval_seconds, 5.0))
        logger.info("worktree_monitor: first read of %d worktrees done after %.1fs",
                    len(self._cache), time.monotonic() - began)
        # Existing live worktrees predate this process version; install the
        # same idempotent chained wrappers that mount preparation installs for
        # newly-created sessions. This is off-loop and best-effort.
        hook_rows_by_clone = {
            (row.managed_clone, row.repo_name): row
            for row in self._cache if row.session_live and not row.orphaned
        }
        await asyncio.to_thread(
            lambda: [
                _install_invalidation_hooks(row.worktree_path, row.repo_name)
                for row in hook_rows_by_clone.values()
            ]
        )

    async def _loop(self) -> None:
        await self._first_read()
        while True:
            await asyncio.sleep(self._interval_seconds)
            try:
                await self.refresh()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("worktree_monitor: refresh failed")


worktree_monitor = WorktreeMonitor()
