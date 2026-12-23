"""Which secrets a dispatched bead's container is handed, and which never
(auto-sp5wy; the rules of auto-1222-231329 and auto-1222-192551)."""
from __future__ import annotations

import json
from dataclasses import replace

import pytest

from agents import dispatch_db, dispatcher, run_secrets, session_launcher as sl
from agents.workspace_settings import VaultLink, WorkspaceV1
from tools.graph import harness_credentials as hv, settings_ops

LINK = VaultLink(key="widgets:license", vault="license", path="/home/agent/license")
SHOP = WorkspaceV1(id="shop", name="shop", description="", image="i", graph_project="widgets", dispatch_labels=("shop",),
                   vault_links=(LINK,), env={"TOKEN": "credential:widgets:token", "MODE": "fast"})


@pytest.fixture
def world(monkeypatch, tmp_path):
    """Organization widgets with its own tracker, and the shared one; ``bead``
    is what the trackers hold, ``vault`` what opens."""
    class World:
        bead = {"id": "wid-1", "status": "open", "labels": ["shop", "readiness:approved", "org:widgets"]}
        vault = {"widgets:license": "SECRET-L", "widgets:token": "SECRET-T"}
        workspaces = {"shop": SHOP}
        groups: list = []

    home = tmp_path / "widgets"
    monkeypatch.setattr(dispatcher, "_exclusive_bead_trackers", lambda: {"widgets": home})
    monkeypatch.setattr(dispatcher, "_beads_dir_for_args", lambda args: home if args[1].startswith("wid-") else None)
    monkeypatch.setattr(dispatcher, "run_bd", lambda args, **k: json.dumps([World.bead]) if World.bead else "")
    monkeypatch.setattr(dispatcher, "load_workspaces", lambda: World.workspaces)
    monkeypatch.setattr(sl, "_resolve_credential",
                        lambda key, group_id=None: World.groups.append(group_id) or World.vault.get(key))
    monkeypatch.setattr(sl, "_is_container", lambda cid, name: bool(name.fullmatch(cid)))
    monkeypatch.setattr(settings_ops, "_vault_key_holder", object())
    monkeypatch.setattr(hv, "_vault_open_here", lambda: True)
    monkeypatch.setattr(run_secrets, "_machine", lambda: "SJC")
    World.groups = []
    return World


def test_a_bead_is_handed_every_secret_its_workspace_names(world):
    assert run_secrets.for_bead("wid-1", "shop") == {"vault.license": b"SECRET-L", "env.TOKEN": b"SECRET-T"}
    assert run_secrets.check("wid-1", "shop") == {"files": ["env.TOKEN", "vault.license"]}


def _refused(world, said, bead="wid-1", workspace="shop"):
    reply = run_secrets.check(bead, workspace)
    assert said in reply.get("refused", ""), reply
    assert "SECRET" not in json.dumps(reply) and world.groups == []         # and nothing was opened


def test_a_bead_in_the_shared_database_gets_none(world):
    world.bead = {**world.bead, "id": "auto-1"}
    _refused(world, "database that organizations share", bead="auto-1")


def test_the_label_of_another_organization_does_not_count(world):
    """Its tracker says widgets, its label gadgets: it is widgets' bead, so it
    can't reach gadgets' workspace, which has the same dispatch label."""
    world.workspaces = {"theirs": replace(SHOP, id="theirs", graph_project="gadgets"), "shop": SHOP}
    world.bead = {**world.bead, "labels": ["shop", "readiness:approved", "org:gadgets"]}
    _refused(world, "not in theirs", workspace="theirs")
    assert "files" in run_secrets.check("wid-1", "shop")


def test_a_bead_relabelled_after_its_start_gets_neither_workspaces_secrets(world):
    world.workspaces = {"shop": SHOP, "vault": replace(SHOP, id="vault", dispatch_labels=("vault",))}
    world.bead = {**world.bead, "labels": ["vault", "readiness:approved"]}
    _refused(world, "belongs in the workspace vault, not in shop")


@pytest.mark.parametrize("change", [{"status": "closed"}, {"labels": ["shop"]}, {"status": "blocked"}])
def test_a_bead_that_is_closed_or_not_approved_gets_none(world, change):
    world.bead = {**world.bead, **change}
    _refused(world, "not approved")


def test_a_running_bead_still_gets_its_own(world):
    world.bead = {**world.bead, "status": "in_progress", "labels": ["shop"]}
    assert "files" in run_secrets.check("wid-1", "shop")


@pytest.mark.parametrize("bead", ["", "--help", "wid-1; rm", "WID-1"])
def test_what_is_no_beads_id_never_reaches_the_tracker(world, bead):
    _refused(world, "not a task's id", bead=bead)


def test_a_private_groups_workspace_opens_its_secrets_as_that_group(world):
    world.workspaces = {"shop": replace(SHOP, audience="group-7")}
    run_secrets.for_bead("wid-1", "shop")
    assert world.groups == ["group-7", "group-7"]


@pytest.mark.parametrize("missing", ["widgets:license", "widgets:token"])
def test_a_secret_that_is_not_there_is_named_with_its_workspace_and_machine(world, missing):
    world.vault = {k: v for k, v in world.vault.items() if k != missing}
    said = run_secrets.check("wid-1", "shop")["refused"]
    assert missing in said and "shop" in said and "SJC" in said and "SECRET" not in said


@pytest.mark.parametrize("closed", ["holder", "key", "tracker"])
def test_a_vault_that_is_closed_or_a_tracker_that_is_away_only_waits(world, monkeypatch, closed):
    if closed == "holder":
        monkeypatch.setattr(settings_ops, "_vault_key_holder", None)
    elif closed == "key":
        monkeypatch.setattr(hv, "_vault_open_here", lambda: False)
    else:
        world.bead = None
    assert list(run_secrets.check("wid-1", "shop")) == ["waits"]


@pytest.mark.parametrize("container", ["agent-wid-2-7", "agent-wid-1", "librarian-x-7-wid-1", "agent-wid-10-7"])
def test_another_runs_container_gets_nothing(world, container):
    with pytest.raises(run_secrets.Refused, match="not that of wid-1"):
        run_secrets.for_container("wid-1", "shop", container)
    assert world.groups == []
    assert run_secrets.for_container("wid-1", "shop", "agent-wid-1-7")


# ── the dispatcher: what each answer does to the bead ───────────────────────


@pytest.fixture
def ask(world, monkeypatch, tmp_path):
    monkeypatch.setattr(dispatch_db, "DB_PATH", tmp_path / "dispatch.db")
    dispatch_db.init_db()
    calls = []
    monkeypatch.setattr(hv, "signins_via_dashboard", lambda: True)
    monkeypatch.setattr(dispatcher, "run_bd", lambda args, **k: calls.append(args) or "")

    def answer(reply, workspace=SHOP):
        def request(bead_id, workspace_id):
            if isinstance(reply, Exception):
                raise reply
            return reply
        monkeypatch.setattr(hv, "request_bead_secrets", request)
        return dispatcher._secrets_are_there("wid-1", workspace, "i"), calls, _runs()

    return answer


def _runs():
    conn = dispatch_db._get_conn()
    try:
        return conn.execute("SELECT status, failure_class, reason, org FROM dispatch_runs").fetchall()
    finally:
        conn.close()


def test_with_its_secrets_it_starts(ask):
    assert ask({"files": ["vault.license"]}) == (True, [], [])


@pytest.mark.parametrize("reply", [{"waits": "the vault is not open"}, {}, RuntimeError("HTTP 502"), OSError("refused")])
def test_a_wait_counts_against_nothing(ask, reply):
    assert ask(reply) == (False, [], [])                        # still approved, no run, no attempt


def test_a_missing_secret_is_one_failed_run_of_the_setup_and_no_second_try(ask):
    started, calls, runs = ask({"refused": "the workspace shop needs widgets:license"})
    assert not started
    [(status, kind, reason, org)] = runs
    assert (status, kind, org) == ("FAILED", "setup", "widgets") and "widgets:license" in reason
    [blocked] = calls
    assert blocked[:3] == ["set-state", "wid-1", "readiness=blocked"] and "widgets:license" in blocked[-1]
    assert dispatch_db.get_consecutive_failures("wid-1") == (0, 0)      # not the work's failure


@pytest.mark.parametrize("workspace", [None, replace(SHOP, vault_links=(), env={"MODE": "fast"})])
def test_a_workspace_without_secrets_asks_nobody(ask, workspace):
    assert ask(AssertionError("asked"), workspace) == (True, [], [])
