"""Settings-native ``github_write``: one consequential gh command, approved by
the member, run once (auto-kwb7h; design graph://96a69f45-524, F4).

The gh broker (gh_broker.py) runs reads and routine pull-request writes
directly. A gated write -- merge, close, approve, rerun, workflow dispatch,
ref and repository-settings changes, contents PUT, fork/sync/create, gist,
comment deletion, anything unclassified -- is opened here instead, by the
broker route for the session's forwarded command (or by the session itself
through /api/approvals); the session waits on GET /api/approvals/<id>?wait=
as the jira tools do.

- The planner re-runs the broker's classification and scoping for the
  requesting session (proven from the frozen requester identity, never from
  the body), and refuses what is not a gated write. It freezes exactly what
  will run: the effective argv (placeholders resolved, the worktree's branch
  named), the repository (GH_REPO), the token's owner, the session and the
  org. Files the command names are staged on this machine
  (``data/github-write-staging``, quota-bounded, jira_central.Staging) and
  the request carries their sha256; the review shows each file's name, size,
  hash and its first lines.
- The review shows the command line plainly and its target repository.
- Execution happens once, on the accepting machine (the session's, which
  holds the staged files and the token), when the Grant reaches it: the
  machine-homed ``autonomy.machine.github-write`` row is claimed before gh
  starts. A claim left by a stopped process becomes ``unknown`` and is not
  retried (the write may have reached GitHub).
- Decline and cancel never call GitHub. The request does not expire
  (approval_kind_registry), as jira_write.

Mirrors jira_central.py and serve_publish_central.py (planner, inbox text,
journal, HTTP adapter, coordinator).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import shlex
import threading
import time
from collections.abc import Mapping
from typing import Any, Callable

from tools.dashboard import api_auth
from tools.dashboard import gh_broker
from tools.dashboard.approval_http_bridge import (
    ApprovalHttpBridgeError,
    ApprovalHttpKindAdapter,
    CanonicalLegacyDecision,
)
from tools.dashboard.approval_kind_registry import (
    ApprovalKindRuntime,
    ApprovalPlanningContext,
    ApprovalRequestPlan,
)
from tools.dashboard.approval_service import (
    ApprovalRequestRefused,
    ApprovalService,
    ApprovalServiceError,
    ApprovalStatus,
    canonical_session_requester_id,
)
from tools.dashboard.dashboard_access_central import (
    DashboardAccessCoordinator,
    _bounded_approval_id,
)
from tools.dashboard.jira_central import JiraWriteError, Staging
from tools.dashboard.mailbox_central import _requesting_session
from tools.dashboard.vault_open_central import this_machine_label
from tools.graph import settings_ops
from tools.graph.schemas.github_write import GITHUB_WRITE_REVISION, GITHUB_WRITE_SET_ID

logger = logging.getLogger(__name__)

KIND = "github_write"
APPLICATION_SCOPE = "github"
RENDERER_ID = "approval.github_write.review"
CONSUMER_ID = "github_write.local_execute.v1"
_DESTINATION_DOMAIN = b"dashboard.github.write-destination.v1"
_BODY_FIELDS = {"repo", "argv", "files", "cwd", "toplevel"}
_REQUEST_MAX_BYTES = 15000
_SAFE_REVIEW_MAX_BYTES = 8192
_FILE_PREVIEW_LINES = 40

PENDING = "pending"
AWAITING = "awaiting_execution"
DONE = "done"
FAILED = "failed"
UNKNOWN = "unknown"
ELSEWHERE = "elsewhere"


def result_destination_id(secret: bytes | None = None) -> str:
    """This Dashboard's opaque identity as the machine that runs the command."""
    if secret is None:
        from tools.dashboard import unlock_routes
        secret = unlock_routes._session_secret()
    if not isinstance(secret, bytes) or len(secret) < 32:
        raise ValueError("Dashboard session secret is unavailable")
    digest = hmac.new(secret, _DESTINATION_DOMAIN, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def _staging_root():
    from pathlib import Path
    from tools.data_paths import DATA_ROOT
    return Path(DATA_ROOT) / "github-write-staging"


def _fits(value: dict, limit: int) -> bool:
    return len(json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")) <= limit


def _preview(data: bytes) -> tuple[list[str], bool]:
    """The first lines of a text file as the review shows them, and whether
    that is all of it; a binary file shows none."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return [], False
    if any(c in text for c in "\x00\x1b"):
        return [], False
    lines = text.replace("\r\n", "\n").replace("\t", "    ").rstrip("\n").split("\n")
    shown = [line[:300] for line in lines[:_FILE_PREVIEW_LINES]]
    return shown, shown == lines


def _decode_files(raw: Any) -> dict[str, bytes]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping) or not all(isinstance(k, str) and isinstance(v, str)
                                               for k, v in raw.items()):
        raise ValueError("files maps each file the command names to its base64 content")
    try:
        return {k: base64.b64decode(v, validate=True) for k, v in raw.items()}
    except (binascii.Error, ValueError):
        raise ValueError("a file's content is not base64") from None


#: Each approval's title, a fixed string per command (operator, 2026-11-02).
TITLES = {
    "pr merge": "Merge a pull request",
    "pr close": "Close a pull request",
    "pr review": "Approve a pull request",
    "workflow run": "Run a GitHub workflow",
    "run rerun": "Run a GitHub workflow",
}
COMMAND_TITLE = "Run a GitHub command"
_PR_COMMANDS = ("pr merge", "pr close", "pr review")


def title_for(command: Any) -> str:
    return TITLES.get(command, COMMAND_TITLE)


def _pr_number(positionals: list[str]) -> int | None:
    """The pull request a ``gh pr`` command names: ``412``, ``#412`` or its URL."""
    if not positionals:
        return None
    first = positionals[0].strip()
    tail = first.rstrip("/").rsplit("/pull/", 1)[-1] if "/pull/" in first else first.lstrip("#")
    return int(tail) if tail.isdigit() else None


def _flag_value(args: list[str], *names: str) -> str | None:
    for i, arg in enumerate(args):
        for name in names:
            if arg == name and i + 1 < len(args):
                return args[i + 1]
            if arg.startswith(name + "="):
                return arg.split("=", 1)[1]
    return None


def fetch_pr_title(slug: str, number: int, *, owner: str, org: str) -> str | None:
    """The pull request's title from GitHub, read with the owner's token;
    ``None`` on any failure (the review then names the number only)."""
    import urllib.request

    try:
        token = _token_for(owner, org=org)
        req = urllib.request.Request(
            f"https://api.github.com/repos/{slug}/pulls/{int(number)}",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                     "User-Agent": "autonomy-dashboard"})
        with urllib.request.urlopen(req, timeout=5) as response:
            title = json.loads(response.read(1 << 20)).get("title")
    except Exception:  # noqa: BLE001 - shown by number instead
        logger.debug("github_write: pull request title unavailable", exc_info=True)
        return None
    return title[:300] if isinstance(title, str) and title else None


def _subject(pp: gh_broker.Prepared, fetch_title: Callable[..., str | None]) -> dict[str, Any]:
    """What the dialog's fields show for the command's subject: the pull
    request (number and title) or the workflow (name and ref)."""
    positionals = list(pp.parsed.positionals)
    if pp.shown in _PR_COMMANDS:
        number = _pr_number(positionals)
        if number is None:
            return {}
        try:
            title = fetch_title(pp.slug, number, owner=pp.owner, org=pp.org)
        except Exception:  # noqa: BLE001 - shown by number instead
            title = None
        return {"pr": {"number": number, "title": title if isinstance(title, str) else None}}
    if pp.shown == "workflow run" and positionals:
        return {"workflow": {"name": positionals[0], "ref": _flag_value(pp.args, "--ref", "-r")}}
    if pp.shown == "run rerun" and positionals:
        return {"workflow": {"name": "run " + positionals[0], "ref": None}}
    return {}


def build_request_planner(
    *,
    destination_resolver: Callable[[], str] = result_destination_id,
    machine_label: Callable[[], str] = this_machine_label,
    staging: Staging | None = None,
    prepare: Callable[..., gh_broker.Prepared] = gh_broker.prepare,
    fetch_title: Callable[..., str | None] | None = None,
):
    store = staging or Staging(_staging_root)

    def plan(context: ApprovalPlanningContext, body: Mapping[str, Any]) -> ApprovalRequestPlan:
        try:
            return _plan(context, body)
        except ApprovalRequestRefused:
            raise
        except gh_broker.Refused as exc:
            raise ApprovalRequestRefused(str(exc)) from None
        except ValueError as exc:
            # Written for the requester: the gh shim prints it.
            raise ApprovalRequestRefused(str(exc)) from None

    def _plan(context: ApprovalPlanningContext, body: Mapping[str, Any]) -> ApprovalRequestPlan:
        if not isinstance(body, Mapping) or not {"repo", "argv"} <= set(body) <= _BODY_FIELDS:
            raise ValueError("github_write carries repo and argv, optionally files, cwd "
                             "and toplevel")
        argv = body["argv"]
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
            raise ValueError("argv is the gh command's arguments")
        if not isinstance(body["repo"], str):
            raise ValueError("repo names the session's worktree")
        session = _requesting_session(context)
        files = _decode_files(body.get("files"))
        pp = prepare(session, body["repo"], argv, files=files,
                     cwd=body.get("cwd"), toplevel=body.get("toplevel"))
        if pp.tier != "gated_write":
            raise ValueError(f"`gh {pp.shown}` needs no approval ({pp.tier}); run it directly")
        if context.requester_principal_kind == "org_session" and context.requester_org != pp.org:
            raise ValueError("an organization session acts only in its own organization")
        command_line = shlex.join(["gh", *pp.args])
        destination = destination_resolver()
        if not isinstance(destination, str) or len(destination) != 43:
            raise ValueError("this Dashboard cannot run GitHub writes right now")
        machine = machine_label()
        label = context.requester_ref.get("label") or session
        file_meta = [{"name": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                     for name, data in files.items()]
        request: dict[str, Any] = {
            "session": session, "repo": pp.repo, "org": pp.org, "slug": pp.slug,
            "owner": pp.owner, "argv": pp.args, "command": pp.shown, "files": file_meta,
        }
        if files:
            blob = json.dumps({k: base64.b64encode(v).decode() for k, v in files.items()},
                              sort_keys=True).encode("utf-8")
            request["files_sha256"] = store.put(context.approval_id,
                                                str(context.requester_ref.get("id")), blob)
        if not _fits(request, _REQUEST_MAX_BYTES):
            raise ValueError("the command is too large to review: put long text in a file")
        previews = []
        for meta in file_meta:
            lines, complete = _preview(files[meta["name"]])
            previews.append({**meta, "lines": lines, "complete": complete})
        review = {
            "title": title_for(pp.shown),
            "detail": f"{label} wants to run `gh {pp.shown}` on {pp.slug}.",
            "requester_label": label,
            "machine_label": machine,
            "session": session,
            "org": pp.org,
            "repository": pp.slug,
            "command": pp.shown,
            "command_line": command_line,
            "files": previews,
            **_subject(pp, fetch_title or fetch_pr_title),
        }
        while not _fits(review, _SAFE_REVIEW_MAX_BYTES) and any(f["lines"] for f in review["files"]):
            for f in review["files"]:
                if f["lines"]:
                    f["lines"] = f["lines"][:len(f["lines"]) // 2]
                    f["complete"] = False
        if not _fits(review, _SAFE_REVIEW_MAX_BYTES):
            raise ValueError("the request is too large to review")
        return ApprovalRequestPlan(
            subject_ref=f"github-write:{context.approval_id}",
            safe_review=review,
            request=request,
            staged={"result_destination_id": destination, "machine_label": machine},
        )

    return plan


def _validate_decision(_context, _request, decision, _is_grant) -> dict[str, Any]:
    if decision:
        raise ValueError("github_write decisions carry no payload")
    return {}


def build_approval_runtime(**planner_options) -> ApprovalKindRuntime:
    return ApprovalKindRuntime(
        request_planner=build_request_planner(**planner_options),
        decision_validator=_validate_decision,
        resolution_consumer_id=CONSUMER_ID,
        result_ref_builder=lambda approval_id, _request, _decision: f"github-write:{approval_id}",
    )


def inbox_text(status: ApprovalStatus) -> tuple[str, str | None]:
    """The inbox's title and summary for one approval of this kind."""
    review = status.request.payload.get("safe_review") or {}
    return title_for(review.get("command")), (f"{review.get('requester_label') or 'A session'}: "
                            f"gh {review.get('command') or '?'} ({review.get('repository') or '?'})")


# ── execution ────────────────────────────────────────────────────────


def _journal(approval_id: str) -> dict | None:
    row = settings_ops.read_set_key(GITHUB_WRITE_SET_ID, approval_id, org="machine", peers=[])
    payload = (row or {}).get("payload")
    return dict(payload) if isinstance(payload, dict) else None


def _record(approval_id: str, payload: dict) -> None:
    settings_ops.write_by_key(GITHUB_WRITE_SET_ID, GITHUB_WRITE_REVISION, approval_id,
                              {k: v for k, v in payload.items() if v is not None},
                              org="machine")


def _token_for(owner: str, *, org: str) -> str:
    from agents.capabilities.github.service import github_token_for_owner
    return github_token_for_owner(owner, org=org)


class GithubWriteDesk:
    """Opens a session's gated write, and runs a granted one once, on the
    machine that accepted it."""

    _lock = threading.Lock()
    # Commands running in this process; a "claimed" row not in flight here
    # was left by another process.
    _inflight: set = set()

    def __init__(
        self,
        *,
        approvals: ApprovalService,
        destination_resolver: Callable[[], str] = result_destination_id,
        staging: Staging | None = None,
        token_for: Callable[..., str] = _token_for,
        execute: Callable[..., tuple] = gh_broker.execute,
        journal: Callable[[str], dict | None] = _journal,
        record: Callable[[str, dict], None] = _record,
        owner: Callable[[], tuple[int, str | None]] | None = None,
        owner_alive: Callable[[Mapping[str, Any]], bool] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        from tools.dashboard import mcp_crosstalk_central as liveness
        self._owner = owner or liveness._owner
        self._owner_alive = owner_alive or liveness._owner_alive
        self.approvals = approvals
        self._destination_resolver = destination_resolver
        self.staging = staging or Staging(_staging_root)
        self._token_for = token_for
        self._execute = execute
        self._journal = journal
        self._record = record
        self._clock = clock

    # ── the request ──

    def open(self, principal: api_auth.ApiPrincipal, body: Mapping[str, Any]) -> dict:
        """``{"id", "command", "repository"}`` of a new approval for this
        request. Raises gh_broker.Refused with the planner's reason."""
        try:
            canonical_session_requester_id(principal)
        except ApprovalServiceError:
            raise gh_broker.Refused("a gated write is requested by the session itself, on "
                                    "its own dashboard") from None
        try:
            record = self.approvals.create_from_principal(KIND, principal, dict(body))
        except ApprovalServiceError as exc:
            detail = getattr(exc, "public_detail", None) or exc.code
            raise gh_broker.Refused(f"the approval could not be opened: {detail}") from None
        return self._ticket(record.approval_id, record.payload)

    def _ticket(self, approval_id: str, payload: Mapping[str, Any]) -> dict:
        expires = payload.get("expires_at")
        review = payload.get("safe_review") or {}
        ticket = {"id": approval_id, "command": review.get("command_line") or "",
                  "repository": review.get("repository") or ""}
        if isinstance(expires, (int, float)):
            ticket["expires_in_s"] = max(0, int(expires - self._clock()))
        return ticket

    # ── the state ──

    def _here(self, payload: Mapping[str, Any]) -> bool:
        staged = payload.get("staged")
        destination = staged.get("result_destination_id") if isinstance(staged, Mapping) else None
        try:
            ours = self._destination_resolver()
        except Exception:
            return False
        return isinstance(destination, str) and hmac.compare_digest(destination, ours)

    def state(self, status: ApprovalStatus) -> tuple[str, dict]:
        payload = status.request.payload
        if payload.get("kind") != KIND:
            raise ValueError("not a github_write approval")
        resolution = status.resolution
        if resolution is None:
            # Any of the member's dashboards decides; the session's machine runs it.
            return PENDING, {}
        if resolution.payload.get("outcome") != "granted":
            return str(resolution.payload.get("outcome")), {}
        if not self._here(payload):
            return ELSEWHERE, {}
        row = self._journal(status.request.approval_id)
        if row is not None and row.get("state") in (DONE, FAILED, UNKNOWN):
            return row["state"], row
        return AWAITING, row or {}

    def operator_result(self, status: ApprovalStatus) -> dict:
        state, row = self.state(status)
        result: dict[str, Any] = {
            "state": state,
            "machine_label": (status.request.payload.get("staged") or {}).get("machine_label") or "",
        }
        if row.get("error"):
            result["reason"] = str(row["error"])[:500]
        if state == DONE:
            result["exit_code"] = row.get("exit_code")
            if row.get("exit_code"):
                result["reason"] = str(row.get("stderr") or "")[-500:]
        return result

    def requester_result(self, status: ApprovalStatus) -> dict | None:
        state, row = self.state(status)
        if state == DONE:
            return {"approved": True, "execution": {
                "ok": row.get("exit_code") == 0, "exit_code": row.get("exit_code"),
                "stdout_b64": row.get("stdout_b64") or "", "stderr": row.get("stderr") or ""}}
        if state in (FAILED, UNKNOWN):
            return {"approved": True, "execution": {"ok": False, "error": row.get("error") or state}}
        return None

    # ── the run ──

    def _files(self, approval_id: str, request: Mapping[str, Any]) -> dict[str, bytes]:
        digest = request.get("files_sha256")
        if not digest:
            return {}
        blob = json.loads(self.staging.get(approval_id, digest))
        return {k: base64.b64decode(v) for k, v in blob.items()}

    def materialize(self, status: ApprovalStatus) -> bool:
        payload = status.request.payload
        resolution = status.resolution
        if payload.get("kind") != KIND or resolution is None \
                or resolution.payload.get("outcome") != "granted" or not self._here(payload):
            return False
        approval_id = status.request.approval_id
        request = payload["request"]
        # Check-then-write under an in-process lock: once-only assumes one
        # dashboard process per machine, as jira_central does.
        with self._lock:
            if approval_id in self._inflight:
                return True
            existing = self._journal(approval_id)
            if existing is not None:
                if existing.get("state") == "claimed" and not self._owner_alive(existing):
                    # The process stopped between the claim and the outcome:
                    # gh may have reached GitHub, so it is not run again.
                    self._record(approval_id, {**existing, "state": UNKNOWN,
                                               "finished_at": self._clock(),
                                               "owner_pid": None, "owner_start": None,
                                               "error": "the run was interrupted; it may or may "
                                                        "not have reached GitHub and was not "
                                                        "retried"})
                return True
            pid, start = self._owner()
            self._record(approval_id, {"state": "claimed", "claimed_at": self._clock(),
                                       "owner_pid": pid, "owner_start": start})
            self._inflight.add(approval_id)
        outcome: dict[str, Any]
        try:
            files = self._files(approval_id, request)
            token = self._token_for(request["owner"], org=request["org"])
            code, out, err, timed_out = self._execute(
                list(request["argv"]), files=files, slug=request["slug"], token=token,
                timeout=gh_broker.WRITE_TIMEOUT_S)
            if timed_out:
                err += f"{gh_broker.PREFIX}: stopped after {gh_broker.WRITE_TIMEOUT_S} s\n"
                code = 124
            outcome = {"state": DONE, "exit_code": code,
                       "stdout_b64": base64.b64encode(out).decode(), "stderr": err}
            logger.info("github_write: WRITE %s ran gh %s on %s for %s (org %s, %s's token) "
                        "-> rc=%s", approval_id, request.get("command"), request["slug"],
                        request["session"], request["org"], request["owner"], code)
        except JiraWriteError as exc:
            outcome = {"state": FAILED, "error": f"the staged files are unusable ({exc.code})"}
        except Exception as exc:  # never leave a claim without an outcome
            from agents.capabilities.github.service import GithubCredentialError
            if isinstance(exc, GithubCredentialError):
                outcome = {"state": FAILED, "error": str(exc)[:1000]}
            else:
                logger.warning("github_write: %s failed (%s)", approval_id, type(exc).__name__)
                outcome = {"state": FAILED, "error": type(exc).__name__}
        with self._lock:
            try:
                claim = self._journal(approval_id) or {}
                merged = {**claim, **outcome, "finished_at": self._clock(),
                          "owner_pid": None, "owner_start": None}
                self._record(approval_id, merged)
            finally:
                self._inflight.discard(approval_id)
        return True

    def forget_settled(self) -> None:
        """Delete staged files no run will read again: a request declined,
        canceled or expired, or granted and already run."""
        for approval_id in self.staging.approval_ids():
            try:
                status = self.approvals.status(_bounded_approval_id(approval_id))
            except ApprovalServiceError as exc:
                if exc.code == "not_found":
                    self.staging.remove(approval_id)
                continue
            except ValueError:
                continue
            resolution = status.resolution
            if resolution is None:
                continue
            if resolution.payload.get("outcome") != "granted" or \
                    self.state(status)[0] in (DONE, FAILED, UNKNOWN):
                self.staging.remove(approval_id)


def build_http_adapter(
    desk: GithubWriteDesk,
    *,
    reconcile: Callable[[str], ApprovalStatus | None] | None = None,
) -> ApprovalHttpKindAdapter:
    def project_request(payload: Mapping[str, Any]) -> Mapping[str, Any]:
        request = payload.get("request")
        if not isinstance(request, Mapping):
            raise RuntimeError("github_write request is unavailable")
        return {k: request[k] for k in ("repo", "slug", "command", "argv", "org") if k in request}

    def map_decision(body: Mapping[str, Any]) -> CanonicalLegacyDecision:
        if body == {"approved": False}:
            return CanonicalLegacyDecision("declined", {})
        if body == {"approved": True}:
            return CanonicalLegacyDecision("granted", {})
        raise ApprovalHttpBridgeError("invalid_decision")

    def project_result(status: ApprovalStatus) -> Mapping[str, Any] | None:
        if reconcile is not None:
            refreshed = reconcile(status.request.approval_id)
            if refreshed is not None:
                status = refreshed
        return desk.requester_result(status)

    return ApprovalHttpKindAdapter(kind=KIND, request_projector=project_request,
                                   result_projector=project_result,
                                   legacy_decision_mapper=map_decision)


class GithubWriteCoordinator(DashboardAccessCoordinator):
    """Runs a granted ``github_write`` on the accepting machine when its
    decision arrives."""

    def __init__(self, *, desk: GithubWriteDesk, **kwargs) -> None:
        super().__init__(consumer=None, **kwargs)
        self.desk = desk

    def reconcile_exact(self, approval_id: str) -> ApprovalStatus | None:
        try:
            status = self.approvals.status(_bounded_approval_id(approval_id))
        except ApprovalServiceError as exc:
            if exc.code == "not_found":
                return None
            raise
        if status.request.payload.get("kind") != KIND:
            return None
        if status.resolution is not None:
            self.desk.materialize(status)
        self.desk.forget_settled()
        return status


__all__ = [
    "APPLICATION_SCOPE", "CONSUMER_ID", "KIND", "RENDERER_ID",
    "GithubWriteCoordinator", "GithubWriteDesk", "build_approval_runtime",
    "build_http_adapter", "inbox_text", "result_destination_id",
]
