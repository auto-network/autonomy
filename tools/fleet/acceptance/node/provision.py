"""Provision a test node for the acceptance checks; runs in its dashboard.

Runs inside the node's dashboard container as the dashboard's user (the same
place fc-testnode's onboarding runs), through the product's own routes, with
the test identity's password unlocked by tools/vault/warm_client. Secrets
arrive only in the environment and are written only into the node's own vault
and Settings; the output names entries, never values.

  ACC_PASSWORD          the test identity's password (fc-testnode's)
  ACC_GITHUB_TOKEN      the sandbox token -> audited autonomy:github.token.autonomy-sandbox
  ACC_SIGNING_KEY       the signing key, armored and encrypted with a throwaway
                        passphrase -> autonomy.commit.signing-key#1 key "autonomy"
  ACC_DUMMY_TOKEN       a token-shaped dummy -> audited autonomy:github.token.acceptance-dummy
  ACC_DUMMY_SSH_KEY     a throwaway SSH private key -> audited acceptance-dummy-ssh (personal)

It adds sandbox-app-org, the sandbox workspace owned by the autonomy
organization, where the push checks (S2, S4) run their sessions, with the
Anchore workspaces' commit policy (enterprise.signed-pr-no-issue: pushing
required, GPG signature required, a pushed branch replaceable with the signature as approval),
which push-signed follows, and sandbox-app-ff, the same workspace under the
fast-forward-only cross-user-shared profile, where S4 shows the replace
refused. It also adds
the autonomy-sandbox row of autonomy.github.credential#1 and a
second workspace, sandbox-app-cred, configured the way the Anchore workspaces
are: GH_TOKEN from an audited vault entry and an SSH key from a vault link into
the session's ssh-agent. The values are dummies, so S1 can prove it finds such
credentials without a real one in any session.
"""
import json
import os
import sys
import time

os.environ["DASHBOARD_API"] = "https://localhost:8080"
from tools.vault import warm_client as w  # noqa: E402

ORG = "autonomy"
CRED_WS = "sandbox-app-cred"
PUSH_WS = "sandbox-app-org"
FF_WS = "sandbox-app-ff"
steps = []


def must(what, r):
    ok = isinstance(r, dict) and not r.get("_status") and r.get("ok") is not False
    steps.append({"step": what, "ok": ok, **({} if ok else {"response": r})})
    if not ok:
        print(json.dumps({"ok": False, "steps": steps}))
        sys.exit(1)
    return r


def setting(set_id, rev, key, payload, org):
    return w.call("/api/graph/setting", {"set_id": set_id, "schema_revision": rev,
                                         "key": key, "payload": payload}, org=org)


def main():
    must("unlock", w.warm(os.environ["ACC_PASSWORD"]))
    r = w.call("/api/orgs", {"slug": ORG, "type": "shared", "identity": {"name": "Autonomy (test)"}})
    if r.get("_status") == 409:  # already exists (founded): fine
        r = {"ok": True}
    must("org autonomy", r)
    must("vault audited autonomy:github.token.autonomy-sandbox",
         setting("autonomy.vault.audited", 1, "github.token.autonomy-sandbox",
                 {"value": os.environ["ACC_GITHUB_TOKEN"]}, ORG))
    must("vault audited autonomy:github.token.acceptance-dummy",
         setting("autonomy.vault.audited", 1, "github.token.acceptance-dummy",
                 {"value": os.environ["ACC_DUMMY_TOKEN"]}, ORG))
    must("vault audited acceptance-dummy-ssh",
         setting("autonomy.vault.audited", 1, "acceptance-dummy-ssh",
                 {"value": os.environ["ACC_DUMMY_SSH_KEY"]}, "personal"))
    must("autonomy.github.credential autonomy-sandbox",
         setting("autonomy.github.credential", 1, "autonomy-sandbox",
                 {"credential": "autonomy:github.token.autonomy-sandbox"}, ORG))
    must("autonomy.commit.signing-key autonomy",
         setting("autonomy.commit.signing-key", 1, ORG,
                 {"armored_private_key": os.environ["ACC_SIGNING_KEY"]}, "personal"))
    must("workspace " + CRED_WS, setting("autonomy.workspace", 2, CRED_WS, {
        "name": "Sandbox app, Anchore-style credentials (test)",
        "image": "autonomy-session-platform", "harness": "codex",
        "working_dir": "/workspace/sandbox-app",
        "repos": [{"host": "github.com", "repo": "autonomy-sandbox/sandbox-app",
                   "mount": "/workspace/sandbox-app", "writable": True}],
        "env": {"GH_TOKEN": "credential:autonomy:github.token.acceptance-dummy"},
        "vault_links": [{"vault": "acceptance-dummy-ssh", "path": "/etc/autonomy/artifacts/id_ed25519",
                         "name": "Dummy GitHub SSH key (test)"}],
    }, "personal"))
    # The push checks run in a workspace OWNED by the organization, as the
    # Anchore workspaces are: push-signed verifies against the session's org.
    must("workspace " + PUSH_WS, setting("autonomy.workspace", 2, PUSH_WS, {
        "name": "Sandbox app, organization workspace (test)",
        "image": "autonomy-session-platform", "harness": "codex",
        "working_dir": "/workspace/sandbox-app",
        "repos": [{"host": "github.com", "repo": "autonomy-sandbox/sandbox-app",
                   "mount": "/workspace/sandbox-app", "writable": True}],
    }, ORG))
    must("commit policy " + PUSH_WS, setting("autonomy.commit.policy", 1, "workspace:" + PUSH_WS, {
        "workspace_id": PUSH_WS, "applies_to": "workspace",
        "profile": "enterprise.signed-pr-no-issue", "override_mode": "none",
    }, ORG))
    must("workspace " + FF_WS, setting("autonomy.workspace", 2, FF_WS, {
        "name": "Sandbox app, organization workspace, fast-forward only (test)",
        "image": "autonomy-session-platform", "harness": "codex",
        "working_dir": "/workspace/sandbox-app",
        "repos": [{"host": "github.com", "repo": "autonomy-sandbox/sandbox-app",
                   "mount": "/workspace/sandbox-app", "writable": True}],
    }, ORG))
    must("commit policy " + FF_WS, setting("autonomy.commit.policy", 1, "workspace:" + FF_WS, {
        "workspace_id": FF_WS, "applies_to": "workspace",
        "profile": "cross-user-shared", "override_mode": "none",
    }, ORG))
    # Read back through the product's readers, so a write that did not take is seen here.
    from tools.dashboard.commit_verify import trusted_key
    from agents.capabilities.github.service import github_credential_entry
    from agents.workspace_settings import get_workspace
    from tools.graph.commit_policy import resolve_commit_policy
    checks = {
        "signing_key_row_present": bool(trusted_key(ORG)),
        "github_credential_entry": github_credential_entry("autonomy-sandbox", org=ORG),
        "cred_workspace_env": dict(get_workspace(CRED_WS).env or {}),
        "cred_workspace_vault_links": [l.key for l in get_workspace(CRED_WS).vault_links],
        "push_workspace_org": get_workspace(PUSH_WS).graph_project,
        "push_workspace_policy": resolve_commit_policy(workspace_id=PUSH_WS, org=ORG).profile,
        "ff_workspace_policy": resolve_commit_policy(workspace_id=FF_WS, org=ORG).profile,
    }
    print(json.dumps({"ok": True, "steps": steps, "readback": checks, "at": time.time()}, default=str))


main()
