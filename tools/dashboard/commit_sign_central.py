"""Settings-native ``commit_sign``: the operator signs one commit in the browser.

Git calls agents/commit_sign_shim.sh as its gpg.program; the shim opens a
Central approval with the exact commit bytes (``{"kind": "commit_sign",
"request": {repo, payload_b64}}`` to /api/approvals, bearer-authenticated; the
bridge routes the claimed kind here) and holds for the result (auto-fkhq0.8).
Key custody is unchanged: the review fetches the operator's encrypted key
(/api/sign-key?attention=), decrypts it and signs the exact bytes in the
browser.

- The organization comes from the requesting session's trusted record, and
  the repository must be one of that session's worktrees; nothing in the
  body chooses either.
- A detached signature over a commit is not secret (it ends up in the
  commit), so it rides the Central decision. The operator projections carry
  only a resolution's outcome; the requester receives the signature only
  through the bridge after it is authenticated.
- The approval id derives from the requester and the exact bytes, so the
  shim re-posting the same commit converges; a different payload (git
  re-running a commit stamps a new committer time) is a new request.
- The operator signs from ANY of their machines, wherever the session runs
  (operator, 2026-08-26 and 2026-10-08: Central approvals, feature parity for
  remote sessions). The decision is a synced Setting. The two reads that live
  on the session's machine -- the diff from its worktree, and the encrypted
  key when this machine has none -- are forwarded there
  (attention_routes.api_attention_commit_sign_diff, approvals_routes
  .get_sign_key).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import re
from collections.abc import Mapping
from typing import Any, Callable

from tools.dashboard import api_auth
from tools.dashboard.approval_http_bridge import (
    ApprovalHttpBridgeError,
    ApprovalHttpKindAdapter,
    CanonicalLegacyDecision,
    central_stable_approval_id,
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
from tools.dashboard.dashboard_access_central import _bounded_approval_id
from tools.dashboard.mailbox_central import _requesting_session
from tools.dashboard.vault_open_central import this_machine_label

logger = logging.getLogger(__name__)

KIND = "commit_sign"
APPLICATION_SCOPE = "worktrees"
RENDERER_ID = "approval.commit_sign.review"
CONSUMER_ID = "commit_sign.requester_signature.v1"
#: ApprovalRequestV1's bounds, measured the same way.
_REQUEST_MAX_BYTES = 16384
_SAFE_REVIEW_MAX_BYTES = 8192
#: The raw commit size the request can hold (base64 plus the other fields).
EFFECTIVE_MAX_PAYLOAD_BYTES = 11776
MAX_SIGNATURE_BYTES = 8192
#: Open commit_sign requests one session may have at a time.
MAX_OPEN_PER_REQUESTER = 5
_DESTINATION_DOMAIN = b"dashboard.worktrees.commit-sign-destination.v1"
_SHA_RE = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_ARMOR_RE = re.compile(
    r"^-----BEGIN PGP SIGNATURE-----\n(?:[^\n]*\n)*?-----END PGP SIGNATURE-----\n?$")

PENDING = "pending"
SIGNED = "signed"


class CommitSignError(RuntimeError):
    """A bounded refusal on the operator routes. ``code`` is the public message."""

    def __init__(self, code: str, *, machine: str = "", reason: str = ""):
        self.code = code
        #: For "diff_too_large": "diff too large: N bytes".
        self.reason = reason
        # For "elsewhere": the session's machine (its machine_pub, or its
        # label for a request staged before the pub was recorded), where the
        # route forwards the read.
        self.machine = machine
        super().__init__(code)


def result_destination_id(secret: bytes | None = None) -> str:
    """This Dashboard's opaque identity as the machine holding the worktree."""
    if secret is None:
        from tools.dashboard import unlock_routes
        secret = unlock_routes._session_secret()
    if not isinstance(secret, bytes) or len(secret) < 32:
        raise ValueError("Dashboard session secret is unavailable")
    digest = hmac.new(secret, _DESTINATION_DOMAIN, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def stable_id(principal: api_auth.ApiPrincipal, body: Mapping[str, Any]) -> str:
    """The approval id for this requester signing these exact bytes."""
    requester = canonical_session_requester_id(principal)
    payload = body.get("payload_b64") if isinstance(body, Mapping) else None
    if not isinstance(payload, str):
        raise ValueError("payload_b64 is required")
    digest = hashlib.sha256(b"commit_sign\0" + requester.encode("utf-8") + b"\0"
                            + payload.encode("ascii", "replace")).hexdigest()
    return central_stable_approval_id(KIND, digest)


def parse_commit(payload: bytes) -> dict:
    """The headers and message of a raw commit object; refuses anything else."""
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("the payload is not a UTF-8 commit object") from None
    head, sep, message = text.partition("\n\n")
    headers: dict[str, str] = {}
    parents = []
    for line in head.split("\n"):
        name, _, value = line.partition(" ")
        if name == "parent":
            parents.append(value.strip())
        elif name in ("tree", "author", "committer") and name not in headers:
            headers[name] = value.strip()
    if not sep or not _SHA_RE.fullmatch(headers.get("tree", "")) \
            or not headers.get("author") or not headers.get("committer") \
            or not all(_SHA_RE.fullmatch(p) for p in parents):
        raise ValueError("the payload is not a commit object")
    message = message.replace("\t", "    ")
    lines = message.rstrip("\n").split("\n")
    return {"tree": headers["tree"], "parent": parents[0] if parents else None,
            "author": _CONTROL_RE.sub(" ", headers["author"])[:300],
            "subject": _CONTROL_RE.sub(" ", lines[0])[:300],
            "message_lines": [_CONTROL_RE.sub(" ", line) for line in lines]}


#: How long the planner waits for a VM session's host to locate a tree.
LOCATE_TREE_TIMEOUT_S = 30.0


def _worktree_for_tree(session: str, tree: str) -> str | None:
    """The repository of the requesting session's worktree whose clone holds
    *tree*, or None unless exactly one does.

    git writes the commit's tree object before it calls the signing shim, so
    the worktree is found from the commit itself. Nothing the shim or a git
    config says is consulted: the shim sends only the commit bytes, and the
    session is the request's bearer. A microVM session's clones are in its
    guest, so its host is asked (:func:`_vm_worktree_for_tree`)."""
    from agents import workspace_manager as wm
    from tools.dashboard import tmux_route
    host = tmux_route.runtime_host(session)
    if host is not None:
        return _vm_worktree_for_tree(host, session, tree)
    session_dir = wm.WORKTREES_DIR / session
    if not session_dir.is_dir():
        return None
    hits = []
    for worktree in sorted(session_dir.iterdir()):
        if not (worktree / ".git").exists():
            continue
        rc, _, _ = wm._git_output(["cat-file", "-e", f"{tree}^{{tree}}"], worktree)
        if rc == 0:
            hits.append(wm._logical_repo_name(worktree.name, session))
    return hits[0] if len(hits) == 1 else None


def _vm_locate_tree(host: str, session: str, tree: str) -> dict | None:
    """A microVM session's host answering which of its clones holds *tree*
    (POST /api/worktrees/{session}/locate-tree, auto-zh47m: the guest's
    git.locate_tree), called on the dashboard's loop from a worker thread
    (tmux_send.run_on_loop); None unless the host names exactly one."""
    from tools.dashboard import remote_api, tmux_send

    body = {"tree": tree}

    async def locate():
        return await remote_api.call_json(
            await remote_api.host_target(host, session), "POST",
            f"/api/worktrees/{session}/locate-tree", body, timeout=LOCATE_TREE_TIMEOUT_S)

    status, data, _record = tmux_send.run_on_loop(locate(), None)
    if status != 200 or not isinstance(data, dict) or not data.get("repo"):
        return None
    return data


def _vm_worktree_for_tree(host: str, session: str, tree: str) -> str | None:
    """A microVM session's repository holding *tree* (:func:`_vm_locate_tree`)."""
    located = _vm_locate_tree(host, session, tree)
    return located["repo"] if located else None


def _session_org(session: str) -> str | None:
    from tools.dashboard.dao import dashboard_db
    from tools.dashboard.org_identity import session_org_slug
    return session_org_slug(dashboard_db.get_session(session) or {}) or None


def _open_for_requester(requester_id: str) -> int:
    """How many of the requester's commit_sign requests are still open, from
    one read of the request and resolution sets. Asking status() per request
    cost ~0.07 s each, run before every signing request: a session with 145
    signed commits waited 10.7 s for its next request (2026-12-02)."""
    from tools.dashboard import attention_routes
    approvals = attention_routes.approval_runtime().approvals
    count = 0
    for status in approvals.list_statuses():
        payload = status.request.payload if isinstance(status.request.payload, dict) else {}
        if payload.get("kind") == KIND and status.resolution is None and \
                (payload.get("requester_ref") or {}).get("id") == requester_id:
            count += 1
    return count


def _existing(approval_id: str) -> bool:
    from tools.dashboard import attention_routes
    return attention_routes.approval_runtime().approvals.store.get_request(approval_id) is not None


def _local_machine_pub() -> str:
    from tools.dashboard import remote_api
    try:
        return remote_api._local_pub() or ""
    except Exception:
        return ""


def _fits(value: dict, limit: int) -> bool:
    return len(json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")) <= limit


def build_request_planner(
    *,
    destination_resolver: Callable[[], str] = result_destination_id,
    machine_label: Callable[[], str] = this_machine_label,
    worktree_for_tree: Callable[[str, str], str | None] = _worktree_for_tree,
    session_org: Callable[[str], str | None] = _session_org,
    open_count: Callable[[str], int] = _open_for_requester,
    existing: Callable[[str], bool] = _existing,
    machine_pub: Callable[[], str] = lambda: _local_machine_pub(),
):
    def plan(context: ApprovalPlanningContext, body: Mapping[str, Any]) -> ApprovalRequestPlan:
        try:
            return _plan(context, body)
        except ApprovalRequestRefused:
            raise
        except ValueError as exc:
            # Written for the requester: the shim prints it to git.
            raise ApprovalRequestRefused(str(exc)) from None

    def _plan(context: ApprovalPlanningContext, body: Mapping[str, Any]) -> ApprovalRequestPlan:
        # The commit bytes are the whole request. A shim from before
        # 2026-10-08 also sends ``repo`` (read from a clone-wide git config,
        # so it may name another session's worktree): it is ignored.
        if not isinstance(body, Mapping) or not set(body) <= {"repo", "payload_b64"} \
                or "payload_b64" not in body:
            raise ValueError("commit_sign carries the commit as payload_b64")
        session = _requesting_session(context)
        try:
            payload = base64.b64decode(str(body.get("payload_b64") or ""), validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("payload_b64 is not base64") from None
        if len(payload) > EFFECTIVE_MAX_PAYLOAD_BYTES:
            raise ValueError(f"the commit is over {EFFECTIVE_MAX_PAYLOAD_BYTES} bytes; "
                             "shorten its message")
        commit = parse_commit(payload)
        repo = worktree_for_tree(session, commit["tree"])
        if not repo:
            raise ValueError("this commit is not in a worktree of the requesting session")
        org = session_org(session)
        if not org:
            raise ValueError("the requesting session has no organization to sign for")
        requester_id = str(context.requester_ref.get("id"))
        if not existing(context.approval_id) and open_count(requester_id) >= MAX_OPEN_PER_REQUESTER:
            raise ValueError(f"this session already has {MAX_OPEN_PER_REQUESTER} commits "
                             "waiting to be signed")
        destination = destination_resolver()
        if not isinstance(destination, str) or len(destination) != 43:
            raise ValueError("this Dashboard cannot take signing requests right now")
        machine = machine_label()
        pub = machine_pub()
        # Central strings are bounded at 4096 characters: the exact bytes are
        # frozen as base64 chunks and joined back wherever they are read.
        encoded = base64.b64encode(payload).decode("ascii")
        request = {"repo": repo, "org": org,
                   "payload_chunks": [encoded[i:i + 4096] for i in range(0, len(encoded), 4096)]}
        if not _fits(request, _REQUEST_MAX_BYTES - 512):
            raise ValueError("the commit is too large to sign; shorten its message")
        label = context.requester_ref.get("label") or session
        review = {
            "title": "Sign commit",
            "detail": f"{label} wants a signed commit in {repo}: {commit['subject']}"[:600],
            "requester_label": label,
            "repo": repo,
            "org": org,
            "author": commit["author"],
            "subject": commit["subject"],
            "message_lines": commit["message_lines"],
            "complete": True,
            "tree": commit["tree"],
            "parent": commit["parent"] or "",
            "machine_label": machine,
        }
        while not _fits(review, _SAFE_REVIEW_MAX_BYTES) or any(
                len(line) > 4096 for line in review["message_lines"]):
            kept = review["message_lines"]
            review.update(complete=False,
                          message_lines=[line[:2000] for line in kept[:len(kept) // 2]])
        return ApprovalRequestPlan(
            subject_ref=f"commit-sign:{context.approval_id}",
            safe_review=review,
            request=request,
            staged={"result_destination_id": destination, "machine_label": machine,
                    "machine_pub": pub, "session": session},
        )

    return plan


def _payload(request: Mapping[str, Any]) -> str:
    """The frozen commit bytes, base64 (joined from their chunks)."""
    return "".join(request["payload_chunks"])


def _validate_decision(_context, _request, decision, is_grant) -> dict[str, Any]:
    """The browser sends the armored signature; it is stored as its lines
    (Central strings carry no newlines) and joined back for the requester."""
    if not is_grant:
        if decision:
            raise ValueError("a decline carries no payload")
        return {}
    if set(decision) != {"signature"}:
        raise ValueError("a grant carries exactly the signature")
    signature = decision["signature"]
    if not isinstance(signature, str) or len(signature.encode("utf-8")) > MAX_SIGNATURE_BYTES:
        raise ValueError("the signature is an armored block of at most 8 KB")
    signature = signature.replace("\r\n", "\n")
    if _CONTROL_RE.search(signature) or not _ARMOR_RE.fullmatch(signature):
        raise ValueError("the signature is not an ASCII-armored PGP signature")
    return {"signature_lines": signature.rstrip("\n").split("\n")}


def build_approval_runtime(**planner_options) -> ApprovalKindRuntime:
    return ApprovalKindRuntime(
        request_planner=build_request_planner(**planner_options),
        decision_validator=_validate_decision,
        resolution_consumer_id=CONSUMER_ID,
        result_ref_builder=lambda approval_id, _request, _decision: f"commit-sign:{approval_id}",
    )


def inbox_text(status: ApprovalStatus) -> tuple[str, str | None]:
    """The inbox's title and summary for one approval of this kind."""
    review = status.request.payload.get("safe_review") or {}
    return "Sign commit", f"{review.get('repo') or '?'}: {review.get('subject') or ''}"[:240]


def _vm_managed_clone(session: str, repo: str):
    """The managed clone of the microVM session's repository *repo*: its
    workspace's repo of that name, as its launch bundled it
    (microvm_launch_repo.add_base_bundle)."""
    from agents.workspace_manager import _worktree_basename, ensure_managed_clone
    from agents.workspace_settings import get_workspace
    from tools.dashboard.dao import dashboard_db

    row = dashboard_db.get_session(session) or {}
    workspace = get_workspace(row.get("project") or "", org=_session_org(session))
    url = next((r.url for r in workspace.repos if _worktree_basename(r.url) == repo), None)
    if url is None:
        raise LookupError(f"{session}'s workspace has no repository {repo!r}")
    return ensure_managed_clone(url, org=getattr(workspace, "graph_project", None))


def _vm_tree_bundle(host: str, session: str, repo: str, tree: str) -> bytes | None:
    """The session's commits ahead of its base and the tree *tree*, as its
    guest bundles them (GET /api/worktrees/{s}/{repo}/bundle?tree=, the
    existing bundle path, whose host route bounds it: OUTPUT_MAX_BYTES and
    the transfer deadlines); None when the guest had nothing beyond the
    base. More than that bound is never read here either."""
    from tools.dashboard import remote_api, tmux_send
    from tools.fleet.hostsvc.runtime_api import OUTPUT_MAX_BYTES

    async def fetch():
        record, pieces = await remote_api.call(
            await remote_api.host_target(host, session), "GET",
            f"/api/worktrees/{session}/{repo}/bundle", query=f"tree={tree}",
            timeout=LOCATE_TREE_TIMEOUT_S)
        if not record.get("ok") or pieces is None:
            if pieces is not None:
                await pieces.cancel()
            raise LookupError(f"{session}'s bundle of {repo}: {record.get('refusal')}")
        out = bytearray()
        async for piece, _end in pieces:
            out += piece
            if len(out) > OUTPUT_MAX_BYTES:
                await pieces.cancel()
                raise LookupError(f"{session}'s bundle of {repo} exceeds "
                                  f"{OUTPUT_MAX_BYTES} bytes")
        return int((record.get("result") or {}).get("status") or 502), bytes(out)

    status, data = tmux_send.run_on_loop(fetch(), None)
    if status == 409:
        return None
    if status != 200:
        raise LookupError(f"{session}'s host did not bundle {tree} of {repo}: {status}")
    return data


def _signed(repo, sha: str, session: str) -> bool:
    """Whether commit *sha* verifies against the session's organization's
    commit-signing key (commit_verify, as push_signed checks a branch)."""
    from tools.dashboard import commit_verify
    org = _session_org(session)
    try:
        return bool(org) and commit_verify.verify_commit(repo, sha, org)["ok"]
    except Exception:
        return False


def _diff(session: str, repo: str, parent: str | None, tree: str) -> dict:
    """The commit's change for the review: from the session's worktree here,
    or, for a microVM session, from the objects themselves (auto-5xjcf):
    its guest's bundle, with the commit's tree, fetched beside the managed
    clone (workspace_manager.bundled_tree_diff); the guest's own account of
    the diff (locate-tree's) is never what is shown."""
    from agents import workspace_manager
    from tools.dashboard import tmux_route
    host = tmux_route.runtime_host(session)
    if host is not None:
        from tools.fleet.hostsvc.runtime_api import OUTPUT_MAX_BYTES
        return workspace_manager.bundled_tree_diff(
            _vm_managed_clone(session, repo), _vm_tree_bundle(host, session, repo, tree),
            repo, parent, tree, signed=lambda scratch, sha: _signed(scratch, sha, session),
            max_patch=OUTPUT_MAX_BYTES, deadline_s=LOCATE_TREE_TIMEOUT_S)
    return workspace_manager.sign_request_diff(session, repo, parent, tree)


class CommitSignDesk:
    """The operator side of a commit_sign item, on any of the operator's
    machines. Only the diff is read where the session's worktree is."""

    def __init__(
        self,
        *,
        approvals: ApprovalService,
        destination_resolver: Callable[[], str] = result_destination_id,
        diff: Callable[[str, str, str | None, str], dict] = _diff,
    ) -> None:
        self.approvals = approvals
        self._destination_resolver = destination_resolver
        self._diff = diff

    def _here(self, payload: Mapping[str, Any]) -> bool:
        staged = payload.get("staged")
        destination = staged.get("result_destination_id") if isinstance(staged, Mapping) else None
        try:
            ours = self._destination_resolver()
        except Exception:
            return False
        return isinstance(destination, str) and hmac.compare_digest(destination, ours)

    def operator_result(self, status: ApprovalStatus) -> dict:
        """review.application_result for the renderer. Never the signature.
        A pending commit is signable here whichever machine its session is on."""
        resolution = status.resolution
        if resolution is None:
            state = PENDING
        elif resolution.payload.get("outcome") == "granted":
            state = SIGNED
        else:
            state = str(resolution.payload.get("outcome"))
        return {"state": state,
                "machine_label": (status.request.payload.get("staged") or {}).get("machine_label") or ""}

    @staticmethod
    def requester_result(status: ApprovalStatus) -> dict | None:
        resolution = status.resolution
        if resolution is None or resolution.payload.get("outcome") != "granted":
            return None
        lines = resolution.payload["decision"]["signature_lines"]
        return {"approved": True, "signature": "\n".join(lines) + "\n"}

    def _status(self, approval_id: Any) -> ApprovalStatus:
        try:
            status = self.approvals.status(_bounded_approval_id(approval_id))
        except (ApprovalServiceError, ValueError):
            raise CommitSignError("not_found") from None
        if status.request.payload.get("kind") != KIND:
            raise CommitSignError("not_found")
        return status

    def diff(self, approval_id: Any) -> dict:
        """``{files, patch, payload_b64}`` for the review, from the frozen
        payload's parent and tree. The worktree is on the session's machine:
        anywhere else this raises ``elsewhere`` naming it, and the route
        forwards the read there."""
        status = self._status(approval_id)
        payload = status.request.payload
        staged = payload.get("staged") if isinstance(payload.get("staged"), Mapping) else {}
        if not self._here(payload):
            raise CommitSignError("elsewhere", machine=str(
                staged.get("machine_pub") or staged.get("machine_label") or ""))
        request = payload["request"]
        encoded = _payload(request)
        commit = parse_commit(base64.b64decode(encoded))
        from agents.workspace_manager import DiffTooLarge
        try:
            shown = self._diff(staged["session"], request["repo"],
                               commit["parent"], commit["tree"])
        except DiffTooLarge as exc:
            # Refused, never truncated: an approval covers the whole diff.
            raise CommitSignError("diff_too_large", reason=str(exc)) from None
        except Exception:
            raise CommitSignError("unavailable") from None
        return {"files": shown["files"], "patch": shown["patch"], "payload_b64": encoded}

    def forwarded_diff(self, approval_id: Any, reply: Any) -> dict:
        """:meth:`diff` as the session's machine answered it, shown over THIS
        machine's frozen payload. The approval row is replicated here, so the
        bytes the operator signs are always the local copy; the peer's diff is
        shown only when its ``payload_b64`` is those same bytes, otherwise the
        read is refused (``content_mismatch``) rather than put a diff of one
        commit over a signature of another."""
        status = self._status(approval_id)
        encoded = _payload(status.request.payload["request"])
        if not isinstance(reply, Mapping) or reply.get("payload_b64") != encoded:
            raise CommitSignError("content_mismatch")
        return {"files": reply.get("files"), "patch": reply.get("patch"), "payload_b64": encoded}

    def sign_key_org(self, approval_id: Any) -> str:
        """The organization whose key signs this item, while it is pending."""
        status = self._status(approval_id)
        if status.resolution is not None:
            raise CommitSignError("not_pending")
        return status.request.payload["request"]["org"]

    def session_machine(self, approval_id: Any) -> str:
        """The session's machine (pub, else label) when it is not this one;
        "" when it is this one or unknown."""
        payload = self._status(approval_id).request.payload
        if self._here(payload):
            return ""
        staged = payload.get("staged") if isinstance(payload.get("staged"), Mapping) else {}
        return str(staged.get("machine_pub") or staged.get("machine_label") or "")


def build_http_adapter(desk: CommitSignDesk) -> ApprovalHttpKindAdapter:
    def project_request(payload: Mapping[str, Any]) -> Mapping[str, Any]:
        request = payload.get("request")
        if not isinstance(request, Mapping):
            raise RuntimeError("commit_sign request is unavailable")
        return {"repo": request.get("repo")}

    def map_decision(body: Mapping[str, Any]) -> CanonicalLegacyDecision:
        if body == {"approved": False}:
            return CanonicalLegacyDecision("declined", {})
        raise ApprovalHttpBridgeError("invalid_decision")

    return ApprovalHttpKindAdapter(kind=KIND, request_projector=project_request,
                                   result_projector=desk.requester_result,
                                   legacy_decision_mapper=map_decision,
                                   stable_id_builder=stable_id)


__all__ = [
    "APPLICATION_SCOPE", "CONSUMER_ID", "EFFECTIVE_MAX_PAYLOAD_BYTES", "KIND",
    "MAX_OPEN_PER_REQUESTER", "RENDERER_ID", "CommitSignDesk", "CommitSignError",
    "build_approval_runtime", "build_http_adapter", "inbox_text", "parse_commit", "stable_id",
]
