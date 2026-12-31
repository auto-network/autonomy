"""Every changing route of the dashboard is the operator's own, or it is named
here with why a session may ask for it. A route added later that is neither
makes this red: place it."""
import asyncio
import re

import pytest
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tools.dashboard import route_policy
from tools.dashboard import server as srv
from tools.dashboard.tests.test_what_a_session_may_write import (  # noqa: F401 - ask is a fixture
    ALPHA, MEMBER, OPERATOR, OWN, SAYS, SERVICE, TERMINAL, ask,
)

#: Why a session may, and what it may ask for. The handler still looks at whose
#: thing it is: its own organization's, or one it can see.
SESSIONS_MAY = {
    "knowledge of its organization: notes, comments, tags, beads": """
        POST /api/bead/{id}/approve
        POST /api/beads/bd
        POST /api/graph/attach
        POST /api/graph/bead
        PUT /api/graph/collab/tag-describe/{name}
        PUT /api/graph/collab/tag/{source_id}
        POST /api/graph/comment
        POST /api/graph/comment/integrate
        POST /api/graph/docs
        POST /api/graph/journal
        POST /api/graph/link
        POST /api/graph/note
        POST /api/graph/note/update
        POST /api/graph/note/withdraw
        POST /api/graph/sessions
        POST /api/graph/source/{id}/move
        POST /api/graph/source/{id}/promote
        POST /api/graph/suggestion
        POST /api/graph/suggestion/{id}/{action}
        POST /api/graph/tag/merge
        DELETE /api/graph/tag/{source_id}/{tag_name}
        PUT /api/graph/tag/{source_id}/{tag_name}
        POST /api/graph/thought
        POST /api/graph/thread
        POST /api/graph/thread/action
        POST /api/jira/search
        POST /api/librarians/jobs
    """,
    "its own work, or that of a session it may see, which the handler looks up first": """
        POST /api/agent-actions/dispatch
        POST /api/agent-test/leases
        POST /api/dispatch/cancel/{bead_id}
        POST /api/dispatch/reset/{bead_id}
        POST /api/dispatch/resume/{bead_id}
        POST /api/groups
        DELETE /api/groups/{slug}
        PUT /api/groups/{slug}
        PUT /api/groups/{slug}/board
        POST /api/plugins/testing/durations
        POST /api/plugins/testing/runs
        POST /api/plugins/testing/telemetry
        POST /api/resources/{tmux_name}/refresh
        PUT /api/session-board/layout
        POST /api/session-contributions
        POST /api/session/notify
        POST /api/session/send
        POST /api/session/{project}/{session_id}/send
        POST /api/session/{tmux_name}/background
        PUT /api/session/{tmux_name}/dispatch-nag
        PUT /api/session/{tmux_name}/group
        POST /api/session/{tmux_name}/interrupt
        PUT /api/session/{tmux_name}/label
        PUT /api/session/{tmux_name}/memory
        POST /api/session/{tmux_name}/missing-keys/put-away
        DELETE /api/session/{tmux_name}/nag
        PUT /api/session/{tmux_name}/nag
        POST /api/session/{tmux_name}/request-identity-refresh
        POST /api/session/{tmux_name}/restart
        POST /api/session/{tmux_name}/resume
        POST /api/session/{tmux_name}/retry
        PUT /api/session/{tmux_name}/role
        PUT /api/session/{tmux_name}/topics
        POST /api/session/{tmux_name}/upload
        POST /api/session/{tmux_name}/uploads
        POST /api/summary/session/{tmux_name}/feedback
        POST /api/summary/session/{tmux_name}/render
        POST /api/terminal/{id}/kill
        POST /api/terminal/{id}/rename
        POST /api/terminal/{tmux_name}/input
        POST /api/upload
        POST /api/use/{use}/stop
        POST /api/voiceover/ask
        POST /api/workspaces/local
        DELETE /api/worktrees/branch-fetch/{session}
        POST /api/worktrees/refresh
        POST /api/worktrees/{session}/cleanup
        POST /api/worktrees/{session}/{repo}/cherry-pick
        POST /api/worktrees/{session}/{repo}/commits/{sha}/merge
        POST /api/worktrees/{session}/{repo}/discard
        POST /api/worktrees/{session}/{repo}/fetch-origin
        POST /api/worktrees/{session}/{repo}/gh
        POST /api/worktrees/{session}/{repo}/invalidate
        POST /api/worktrees/{session}/{repo}/merge
        POST /api/worktrees/{session}/{repo}/publish
        POST /api/worktrees/{session}/{repo}/push-signed
        POST /api/worktrees/{session}/{repo}/refresh
        POST /api/worktrees/{session}/{repo}/sync-base
        PUT /api/worktrees/{session}/{repo}/watch
    """,
    "asking the operator: nothing is stored, published or changed before they decide": """
        POST /api/approvals
        POST /api/network/service-reservations
        POST /api/vault/access/{name}
    """,
    "taking back a request of its own; nobody else's is found": """
        POST /api/approvals/{id}/cancel
    """,
    "a new secret, nobody is asked; over a secured one that is there only with the operator's signature": """
        POST /api/identity/vault-settings
    """,
    "its own organization's secrets, nobody is asked: keep or remove an ordinary one; a secured or dashboard-only one is removed by the operator, and a secured one changed with a signature": """
        POST /api/vault/org-seal
        DELETE /api/vault/credential/{set_id}/{name}
    """,
    "its own organization's key into its own session, nobody is asked; a secured one goes another way": """
        POST /api/vault/credential/{set_id}/{name}/deliver
    """,
    "a record of its organization's watched mailbox; one the operator has to read themselves only they close": """
        POST /api/mail-watch/arrivals/{key}/close
    """,
    "pages and missions of its organization": """
        POST /api/design
        POST /api/design-studio/designs/{design_id}/status
        PATCH /api/design-studio/revisions/{revision_id}/metadata
        PUT /api/design-studio/revisions/{revision_id}/metadata
        POST /api/design-studio/revisions/{revision_id}/render
        PUT /api/design-studio/revisions/{revision_id}/thumbnail-artifacts
        POST /api/design/{id}/dismiss
        POST /api/design/{id}/screenshot
        POST /api/design/{id}/submit
        POST /api/mission/chat/{mission_id}/{pillar_id}
        PUT /api/mission/item/{mission_id}/{pillar_id}/{item_id}
        POST /api/mission/item/{mission_id}/{pillar_id}/{item_id}/answer
        POST /api/mission/item/{mission_id}/{pillar_id}/{item_id}/progress
        POST /api/mission/item/{mission_id}/{pillar_id}/{item_id}/reply
        POST /api/mission/item/{mission_id}/{pillar_id}/{item_id}/state
        POST /api/mission/item/{mission_id}/{pillar_id}/{item_id}/work
        POST /api/mission/status/{mission_id}
        POST /api/missions
        POST /api/missions/{mission_id}/asked
        POST /api/missions/{mission_id}/coordinator
        POST /api/missions/{mission_id}/here
        PUT /api/missions/{mission_id}/items/{item_id}
        POST /api/missions/{mission_id}/items/{item_id}/state
        POST /api/missions/{mission_id}/org
        POST /api/missions/{mission_id}/pillars
        POST /api/missions/{mission_id}/questions
        POST /api/missions/{mission_id}/questions/{entry_id}/answer
        POST /api/missions/{mission_id}/questions/{entry_id}/close
        POST /api/missions/{mission_id}/questions/{entry_id}/followup
        POST /api/missions/{mission_id}/questions/{entry_id}/reopen
        POST /api/missions/{mission_id}/questions/{entry_id}/rephrase
        POST /api/missions/{mission_id}/questions/{entry_id}/update
        POST /api/missions/{mission_id}/seen
        POST /api/missions/{mission_id}/site
        POST /api/missions/{mission_id}/site/revisions/{revision_id}/activate
        POST /api/missions/{mission_id}/status
        POST /api/missions/{mission_id}/style
        POST /api/pillars/{pillar_id}/asked
        POST /api/pillars/{pillar_id}/coordinator
        POST /api/pillars/{pillar_id}/here
        PUT /api/pillars/{pillar_id}/items/{item_id}
        POST /api/pillars/{pillar_id}/items/{item_id}/state
        POST /api/pillars/{pillar_id}/last-done
        POST /api/pillars/{pillar_id}/questions
        POST /api/pillars/{pillar_id}/questions/{entry_id}/answer
        POST /api/pillars/{pillar_id}/questions/{entry_id}/close
        POST /api/pillars/{pillar_id}/questions/{entry_id}/followup
        POST /api/pillars/{pillar_id}/questions/{entry_id}/reopen
        POST /api/pillars/{pillar_id}/questions/{entry_id}/rephrase
        POST /api/pillars/{pillar_id}/questions/{entry_id}/update
        POST /api/pillars/{pillar_id}/seen
        POST /api/pillars/{pillar_id}/site
        POST /api/pillars/{pillar_id}/site/revisions/{revision_id}/activate
        POST /api/pillars/{pillar_id}/status
        PUT /api/plugins/voice-notes/notes/{note_id}
        DELETE /api/presence/{surface_id}/{participant_id}
        POST /api/presentations/deck/{design_id}/shown
        POST /api/questions/{entry_id}/anchor
        POST /api/questions/{entry_id}/retire
        DELETE /api/visitor-tokens/{participant_id}
        POST /api/visitor-tokens/{participant_id}/avatar
    """,
    "carries a signature or a proof of the person's own, which the handler checks": """
        POST /api/identity/lock
        POST /api/identity/unlock/approval
        POST /api/identity/unlock/combined
        POST /api/identity/unlock/passkey
        POST /api/identity/unlock/passkey/options
        POST /api/identity/unlock/password
        POST /api/identity/unlock/password/options
        POST /api/network/invite/resolve
        POST /api/network/ledger/admission
        POST /api/network/ledger/claim
        POST /api/network/ledger/claim/{claim_key}/approval
        POST /api/network/ledger/delegate
        POST /api/network/ledger/found
        POST /api/network/ledger/invite
        POST /api/network/ledger/invite/bearer
        POST /api/network/ledger/revoke
        POST /api/network/ledger/role-define
        POST /api/network/ledger/role-grant
        POST /api/network/ledger/role-revoke
        POST /api/network/membership-checkpoint
        POST /api/network/membership-checkpoint/adopt
        POST /api/network/register
        POST /api/network/renew
        POST /api/network/revocations
        POST /api/network/serve-cert
    """,
    "shared folders of its organization, by lease": """
        POST /api/shared-folders/{folder}/commit
        POST /api/shared-folders/{folder}/lease
    """,
    "the page's own reports, bounded, and tokens of their own kind": """
        POST /api/diag/client
        POST /api/diag/eventbus/snapshot
        POST /api/dropbox/enrollments
        POST /api/identity/ceremony-error
        POST /api/mcp/crosstalk/collect
        POST /api/mcp/crosstalk/relay
        POST /api/mcp/crosstalk/resolve
        POST /api/mcp/crosstalk/status
        POST /api/mcp/session/resolve
        POST /api/mcp/session/status
        POST /api/network/unlock-report
        POST /api/voice/diag
        POST /api/voice/trace
        POST /api/web-push/devices/{device_id}/refresh
    """,
}
MAY = {tuple(line.split()) for lines in SESSIONS_MAY.values() for line in lines.split("\n") if line.strip()}
CHANGING = {(method, r.path) for r in srv.routes if isinstance(r, Route) and r.path.startswith("/api/")
            for method in (r.methods or ()) if method not in ("GET", "HEAD")}
#: tests/test_what_a_session_may_write.py asks these, row by row.
SETTINGS = {(m, p) for m, p in CHANGING if p.startswith("/api/graph/setting")}


@pytest.fixture
def door(ask, monkeypatch):
    """A set-up installation with every plugin switched on."""
    from tools.dashboard import unlock_routes
    monkeypatch.delenv("DASHBOARD_AUTH", raising=False)
    monkeypatch.setattr(unlock_routes, "human_auth_enrolled", lambda: True)
    monkeypatch.setattr(srv.plugin_loader, "is_enabled", lambda *_a, **_k: True)
    return lambda who, method, path: ask(who, method, re.sub(r"\{[^}]*\}", "x", path), {})


def test_every_changing_route_has_its_place(door):
    unplaced = []
    for method, path in sorted(CHANGING - MAY - SETTINGS):
        said = [door(who, method, path).status_code for who in (OWN, ALPHA)]
        if not set(said) <= {401, 403}:
            unplaced.append(f"{method} {path}: {said}")
    assert not unplaced, "the operator's own (route_policy.OPERATORS_OWN), or named above with why:\n" + "\n".join(unplaced)


def test_the_lists_name_routes_that_are_there():
    assert len(CHANGING) > 300
    assert not (MAY | route_policy.OPERATORS_OWN) - CHANGING
    assert not MAY & route_policy.OPERATORS_OWN


@pytest.mark.parametrize("who", [OWN, ALPHA, MEMBER, SERVICE], ids=["own-space", "organization", "member", "service"])
def test_what_is_the_operators_no_session_changes(door, who):
    for method, path in sorted(route_policy.OPERATORS_OWN):
        answer = door(who, method, path)
        assert answer.status_code == 403 and SAYS in answer.text, (method, path, answer.status_code, answer.text)


def test_the_operator_goes_on_at_the_page_and_in_a_host_terminal():
    async def handler(_request):
        return JSONResponse({"done": True})
    for method, path in route_policy.OPERATORS_OWN:
        (route,) = route_policy.apply_default_deny([Route(path, handler, methods=[method])])
        for who in (OPERATOR, TERMINAL):
            request = Request({"type": "http", "method": method, "path": path, "headers": [], "query_string": b"", "state": {"api_principal": who}})
            assert asyncio.run(route.endpoint(request)).status_code == 200, (method, path)


@pytest.mark.parametrize("replace", [False, True])
@pytest.mark.parametrize("who", [OWN, ALPHA], ids=["own-space", "organization"])
def test_no_session_puts_a_key_in_another_organizations_place(ask, monkeypatch, who, replace):
    from tools.dashboard import vault_routes
    monkeypatch.setattr(vault_routes.settings_ops, "write_by_key", lambda *_a, **_k: pytest.fail("a key was written"))
    path = "/api/vault/credential/autonomy.vault.audited/mail.password/share"
    answer = ask(who, "POST", path, {"to_org": "beta", "replace": replace})
    assert answer.status_code == 403 and SAYS in answer.text, answer.text
    assert SAYS not in ask(TERMINAL, "POST", path, {"to_org": "beta", "replace": replace}).text


@pytest.mark.parametrize("org", [None, "personal"])
@pytest.mark.parametrize("who", [OWN, ALPHA], ids=["own-space", "organization"])
def test_the_operators_accounts_are_changed_by_no_session(ask, who, org):
    answer = ask(who, "POST", "/api/harness/account", {"harness": "grok", "account_id": "a", "parts": {"auth": "x"}, "org": org})
    assert answer.status_code == 403 and SAYS in answer.text, answer.text
