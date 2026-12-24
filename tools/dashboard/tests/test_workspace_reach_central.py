"""The operator's yes to what a workspace gets of the machine: who is asked
about what, how often, and where the answer lies."""
import json
from types import SimpleNamespace

import pytest

from agents import machine_reach
from tools.dashboard import workspace_reach_central as reach
from tools.dashboard.approval_kind_registry import build_production_registry
from tools.dashboard.approval_service import ApprovalService, HumanApprovalActor, InMemoryApprovalStore
from tools.graph import settings_ops
from tools.graph.db import GraphDB


def _workspace(name="goose", org="acme", runtime="privileged", **kw):
    return SimpleNamespace(**{"id": name, "name": name, "graph_project": org, "image": f"{org}/{name}", "session_runtime": runtime,
                              "network_host": False, "env_from_host": (), "host_root_mount_reason": None, **kw})


@pytest.fixture
def world(tmp_path, monkeypatch):
    """One machine; ``world.machine(name)`` is another of the operator's, with a store of its own and the same approvals."""
    from agents import mount_plan, workspace_settings
    from tools import data_paths

    for name in ("GRAPH_DB", "GRAPH_API", "GRAPH_ORG"):
        monkeypatch.delenv(name, raising=False)
    spaces = {("acme", "goose"): _workspace(), ("acme", "swan"): _workspace("swan"), ("autonomy", "plain"): _workspace("plain", "autonomy", "standard")}
    recipe = {"dockerfile": "FROM a", "startup_script": "go"}
    monkeypatch.setattr(workspace_settings, "resolve_provision", lambda _id, org: recipe)
    monkeypatch.setattr(workspace_settings, "load_workspaces", lambda: {w.id: w for w in spaces.values()})

    def get(name, org=None):
        return spaces[org, name]
    monkeypatch.setattr(workspace_settings, "get_workspace", get)
    monkeypatch.setattr(mount_plan, "discover_topology", lambda: SimpleNamespace(is_host_process=False, network="autonomy"))
    monkeypatch.setattr(reach, "_machines", lambda: ("SJC", ["Home"]))
    store = InMemoryApprovalStore()
    service = ApprovalService(registry=build_production_registry(runtimes={reach.KIND: reach.build_approval_runtime()}), store=store,
                              personal_root_resolver=lambda: "a" * 64)
    monkeypatch.setattr(reach, "_approvals", lambda: service)
    monkeypatch.setattr(reach, "_taken_in", False)
    desk = reach.WorkspaceReachDesk(approvals=service)

    def machine(name):
        root = tmp_path / name
        (root / "orgs").mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(root / "orgs"))
        monkeypatch.setattr(data_paths, "DATA_ROOT", root)
        GraphDB.close_all_pooled()
        reach._taken_in = False                                             # its dashboard has just started

    def answer(approval, *allowed):
        actor = _actor()
        service.decide(approval, actor, outcome="granted" if allowed else "declined", decision={"allowed": sorted(allowed)} if allowed else {})
        desk.materialize(service.status(approval))
    machine("sjc")
    yield SimpleNamespace(spaces=spaces, recipe=recipe, service=service, desk=desk, machine=machine, answer=answer,
                          open=lambda: [s for s in service.list_statuses() if s.state == "open"])
    GraphDB.close_all_pooled()


def _actor():
    return HumanApprovalActor._verified(decider_ref="a" * 64)


def _start(world, name="goose", org="acme", script="go"):
    w = world.spaces[org, name]
    from agents.session_launcher import docker_runtime_args
    machine_reach.require(w, ["docker", "run", *docker_runtime_args(w.session_runtime), w.image, "sh"], [], script)


def _held_back(world, by_person=False, **kw):
    with pytest.raises(machine_reach.NeedsTheOperator) as held:
        _start(world, **kw)
    return reach.ask_for(held.value, by_person=by_person)


def test_a_start_asks_once_and_goes_on_after_the_yes(world):
    _start(world, "plain", "autonomy")
    asked = _held_back(world)
    assert asked and _held_back(world) == asked and _held_back(world, script="") == asked and len(world.open()) == 1
    review = world.open()[0].request.payload["safe_review"]
    (row,) = review["workspaces"]
    assert (row["org"], row["workspace"], row["name"], row["has"]) == ("acme", "goose", "goose", ["all-rights"]) and row["org_name"]
    world.answer(asked, "acme:goose")
    _start(world)
    _start(world, script="")                                                # a task has no start script
    assert _held_back(world, name="swan") != asked


@pytest.mark.parametrize("change", ["image", "recipe", "script"])
def test_another_image_recipe_or_script_asks_again_and_nothing_else_does(world, change):
    world.answer(_held_back(world), "acme:goose")
    w = world.spaces["acme", "goose"]
    w.name, w.model = "Another name", "another"
    _start(world)
    if change == "image":
        w.image = "acme/other"
    else:
        world.recipe["dockerfile" if change == "recipe" else "startup_script"] = "changed"
    assert machine_reach.stands(w) is None                                  # that is no "no" to it
    again = _held_back(world, script=world.recipe["startup_script"])
    assert again is not None and len(world.open()) == 1


def test_more_rights_ask_and_fewer_ask_nothing(world):
    """Under Sysbox a session has no more rights over the computer than an ordinary one."""
    w = world.spaces["acme", "goose"]
    for less in ("standard", "sysbox"):
        w.session_runtime = less
        assert machine_reach.stands(w) is True
        _start(world)
    assert world.open() == []
    w.session_runtime = "privileged"                                        # from either to all rights: asked
    assert machine_reach.stands(w) is None
    world.answer(_held_back(world), "acme:goose")
    _start(world)
    w.session_runtime = "sysbox"                                            # and back: nothing to ask
    assert machine_reach.stands(w) is True
    _start(world)
    assert world.open() == []


def test_after_a_no_only_a_person_asks_again(world):
    world.answer(_held_back(world))
    assert machine_reach.stands(world.spaces["acme", "goose"]) is False
    assert _held_back(world) is None and world.open() == []
    assert _held_back(world, by_person=True) is not None and len(world.open()) == 1


def test_the_list_is_asked_once_in_the_life_of_an_installation(world, tmp_path):
    from tools import data_paths
    reach.ask_for_the_waiting()
    (asked,) = world.open()
    assert asked.request.payload["safe_review"]["first"] and [w["workspace"] for w in asked.request.payload["safe_review"]["workspaces"]] == ["goose", "swan"]
    assert _held_back(world) == asked.request.approval_id
    world.answer(asked.request.approval_id, "acme:swan")
    _start(world, "swan")
    assert _held_back(world) is None
    world.spaces["new", "later"] = _workspace("later", "new")
    reach.ask_for_the_waiting()
    assert world.open() == []                                               # joined later: asked when somebody starts it
    (data_paths.DATA_ROOT / reach.WAITS_FILE).write_text(json.dumps(["new:later", "gone:away", 5]))
    reach.ask_for_the_waiting()
    assert [w["workspace"] for w in world.open()[0].request.payload["safe_review"]["workspaces"]] == ["later"]


def test_a_new_installation_is_asked_nothing(world):
    for key in list(world.spaces):
        if key[1] != "plain":
            del world.spaces[key]
    reach.ask_for_the_waiting()
    world.spaces["acme", "goose"] = _workspace()
    reach.ask_for_the_waiting()
    assert world.open() == []


def test_each_machine_writes_its_own_and_only_for_the_same_workspace(world):
    asked = _held_back(world)
    world.answer(asked, "acme:goose")
    world.machine("home")
    assert machine_reach.said("acme", "goose") is None
    world.recipe["dockerfile"] = "FROM another"
    world.desk.materialize(world.service.status(asked))
    assert machine_reach.said("acme", "goose") is None
    world.recipe["dockerfile"] = "FROM a"
    world.desk.materialize(world.service.status(asked))
    _start(world)


def test_a_yes_to_a_folder_counts_where_it_was_asked_and_the_rest_on_both(world, monkeypatch):
    from agents import workspace_manager
    folders = ["/srv/files"]
    monkeypatch.setattr(workspace_manager, "folders_of_this_machine", lambda _w: folders)
    asked = _held_back(world)
    world.answer(asked, "acme:goose")
    _start(world)
    world.machine("home")
    monkeypatch.setattr(reach, "_machines", lambda: ("Home", ["SJC"]))
    folders.clear()
    world.desk.materialize(world.service.status(asked))
    _start(world)                                                           # all rights: said for both
    assert machine_reach.said("acme", "goose")["may"] == ["all-rights"]
    folders.append("/srv/files")                                            # the same path, another computer's folder
    again = _held_back(world)
    assert again not in (None, asked)
    world.answer(again, "acme:goose")
    _start(world)


def test_an_older_answer_doesnt_come_back(world):
    first = _held_back(world)
    world.answer(first, "acme:goose")
    row = machine_reach.said("acme", "goose")
    settings_ops.upsert_by_key("autonomy.machine.workspace-reach", 1, "acme:goose", {**row, "may": [], "said_at": "2999-01-01T00:00:00+00:00"}, org="machine")
    world.desk.materialize(world.service.status(first))
    assert machine_reach.said("acme", "goose")["may"] == []


@pytest.mark.parametrize("decision", [{}, {"allowed": []}, {"allowed": ["acme:swan"]}, {"allowed": ["acme:goose", "x:y"]}, {"allowed": ["acme:goose"], "more": 1}])
def test_a_yes_is_for_what_was_asked(world, decision):
    from tools.dashboard.approval_service import ApprovalServiceError
    with pytest.raises(ApprovalServiceError):
        world.service.decide(_held_back(world), _actor(), outcome="granted", decision=decision)


def test_no_settings_call_writes_the_yes(world):
    payload = {"may": ["all-rights"], "asked": ["all-rights"], "runs": "-:-:-", "said_at": "x", "approval_id": "x"}
    with settings_ops.generic_write(), pytest.raises(settings_ops.ProtectedSettingError):
        settings_ops.add_setting("autonomy.machine.workspace-reach", 1, "acme:goose", payload, org="machine", state="raw")


def test_before_anybody_has_set_the_machine_up_nothing_is_asked_nor_forgotten(world, monkeypatch):
    from tools.dashboard.approval_service import ApprovalServiceError

    def nobody(*_a, **_k):
        raise ApprovalServiceError("not_configured")
    monkeypatch.setattr(world.service, "create_from_producer", nobody)
    reach.ask_for_the_waiting()
    assert settings_ops.read_set_member("autonomy.machine.workspace-reach-asked", "default", org="machine") is None


def test_a_start_that_waits_says_so_and_leads_to_the_request(world):
    from tools.dashboard import launch_failures
    from tools.dashboard import server as srv

    with pytest.raises(machine_reach.NeedsTheOperator) as held:
        _start(world)
    told = launch_failures.told(srv._asks_the_operator(held.value, SimpleNamespace(config={})))
    (asked,) = world.open()
    row = {"lifecycle_detail": json.dumps({"kind": told["kind"], "about": told["about"], "failed_phase": "launching"})}
    shown = launch_failures.shown(row, "FAILED")
    assert shown["reason"] == "Not started yet. This workspace gets full rights on this computer, and that needs your yes."
    assert shown["needs"] == "approval:" + asked.request.approval_id
    world.answer(asked.request.approval_id)
    told = launch_failures.told(srv._asks_the_operator(held.value, SimpleNamespace(config={"by_person": False})))
    row = {"lifecycle_detail": json.dumps({"kind": told["kind"], "about": told["about"], "failed_phase": "launching"})}
    shown = launch_failures.shown(row, "FAILED")
    assert (shown["reason"], shown["needs"]) == ("Not started. You declined full rights for this workspace.", "ask-again")


def test_a_queued_run_waits_and_opens_the_request(world):
    from tools.dashboard import server as srv

    w = world.spaces["acme", "goose"]
    assert srv._operator_allows(w) is None and srv._operator_allows(w) is None
    (asked,) = world.open()
    world.answer(asked.request.approval_id, "acme:goose")
    assert srv._operator_allows(w) is True and srv._operator_allows(world.spaces["autonomy", "plain"]) is True


@pytest.mark.parametrize("kind, person", [("operator_cookie", True), ("remote_machine", True), ("local_session", False), ("org_session", False),
                                          ("remote_member", False), ("compatibility", False)])
def test_only_the_operators_own_start_is_a_persons(monkeypatch, kind, person):
    from tools.dashboard import api_auth
    from tools.dashboard import server as srv

    monkeypatch.setattr(api_auth, "principal_from_request", lambda _r: api_auth.ApiPrincipal(api_auth.ApiPrincipalKind(kind), subject="x", org="o"))
    config = {}
    assert srv._host_start_refused(object(), config) is None and config == {"by_person": person}
    assert srv._by_person(None) is False


def test_a_start_in_a_vm_asks_only_for_what_is_packed_of_the_machine(world, monkeypatch):
    """Its Docker and its rights are the VM's own."""
    w = world.spaces["acme", "goose"]
    machine_reach.require(w, ["docker", "run", w.image], [], "go")
    w.env_from_host = ("TOKEN",)
    with pytest.raises(machine_reach.NeedsTheOperator) as held:
        machine_reach.require(w, ["docker", "run", w.image], [], "go")
    world.answer(reach.ask_for(held.value, by_person=False), "acme:goose")
    machine_reach.require(w, ["docker", "run", w.image], [], "go")
    assert _held_back(world) is not None                                    # in a container it is more


def test_a_machine_that_learns_of_it_after_the_answer_asks_nothing(world):
    """Answered on one of them while the other was away, or still ran the version before."""
    reach.ask_for_the_waiting()
    (asked,) = world.open()
    world.answer(asked.request.approval_id, "acme:goose")
    world.machine("home")
    reach.ask_for_the_waiting()
    assert world.open() == []
    _start(world)
    assert _held_back(world, name="swan") is None                           # that one they left out


def test_what_was_answered_just_before_a_stop_is_written_after_the_start(world):
    asked = _held_back(world)
    world.service.decide(asked, _actor(), outcome="granted", decision={"allowed": ["acme:goose"]})
    assert machine_reach.said("acme", "goose") is None
    assert _held_back(world) == asked and world.open() == []                # taken in by the start itself: started again, it runs
    _start(world)


def test_a_queued_run_ends_with_the_reason_after_a_no(world, monkeypatch):
    import asyncio

    from agents import dispatch_db
    from tools.dashboard import server as srv

    world.answer(_held_back(world))
    assert srv._operator_allows(world.spaces["acme", "goose"]) is False
    ended = []
    monkeypatch.setattr(dispatch_db, "record_dispatch_failure", lambda run, **kw: ended.append((run, kw["reason"])))
    monkeypatch.setitem(srv._pending_agentic_launches, "run-1", {})
    asyncio.run(srv._end_declined_run("run-1"))
    assert ended == [("run-1", "Not started: you declined the rights of its workspace on this computer.")] and "run-1" not in srv._pending_agentic_launches


# ── an organization's mail servers, in the same request ──

@pytest.fixture
def mailbox(monkeypatch):
    from tools.graph import cross_org
    servers = {"acme": {"mailbox:mail.password@imap.example.com:993", "mailbox:mail.password@smtp.example.com:465"}}
    monkeypatch.setattr(reach, "_servers_here", lambda org: frozenset(servers.get(org, ())))
    monkeypatch.setattr(cross_org, "list_org_slugs", lambda **_: ["acme", "autonomy"])
    return servers


def test_many_tries_for_mail_are_one_request(world, mailbox):
    asked = reach.ask_for_mailbox("acme")
    assert asked and {reach.ask_for_mailbox("acme") for _ in range(5)} == {asked} and len(world.open()) == 1
    assert reach.ask_for_mailbox("autonomy") is None                       # it has none
    assert not machine_reach.mailbox_may("acme", mailbox["acme"])
    world.answer(asked, "acme:@mailbox")
    assert machine_reach.mailbox_may("acme", mailbox["acme"]) and world.open() == []
    mailbox["acme"] = {"mailbox:mail.password@imap.example.org:993"}    # whoever changed it
    assert not machine_reach.mailbox_may("acme", mailbox["acme"])
    again = reach.ask_for_mailbox("acme")
    assert again not in (None, asked)
    world.answer(again)
    assert reach.ask_for_mailbox("acme") is None and world.open() == []


def test_a_yes_to_servers_that_changed_meanwhile_is_none(world, mailbox):
    asked = reach.ask_for_mailbox("acme")
    mailbox["acme"] = {"mailbox:mail.password@imap.example.org:993"}
    world.answer(asked, "acme:@mailbox")
    assert not machine_reach.mailbox_may("acme", mailbox["acme"])


def test_the_list_at_the_update_names_the_mail_too(world, mailbox):
    reach.ask_for_the_waiting()
    (only,) = world.open()
    assert [w["workspace"] for w in only.request.payload["safe_review"]["workspaces"]] == ["@mailbox", "goose", "swan"]
    assert only.request.payload["safe_review"]["first"] is True


def test_a_workspace_that_nobody_gets_doesnt_stop_the_list(world, mailbox):
    bad = SimpleNamespace(implementation="acme/x", package_root="data", tool_target=None, env_bindings={}, secret_file_bindings={})
    world.spaces["acme", "swan"].capabilities = (bad,)
    reach.ask_for_the_waiting()
    assert [w["workspace"] for w in world.open()[0].request.payload["safe_review"]["workspaces"]] == ["@mailbox", "goose"]
    assert machine_reach.stands(world.spaces["acme", "swan"]) is True   # the start itself says why
    with pytest.raises(machine_reach.NotGiven):
        _start(world, "swan")


def test_a_key_of_the_operators_own_is_asked_for_by_name(world):
    plain = world.spaces["autonomy", "plain"]
    plain.env = {"XAI_API_KEY": "credential:grok.api-key", "OTHER": "credential:autonomy:x"}
    asked = _held_back(world, name="plain", org="autonomy")
    assert world.open()[0].request.payload["safe_review"]["workspaces"][0]["has"] == ["key:grok.api-key"]
    world.answer(asked, "autonomy:plain")
    _start(world, "plain", "autonomy")
    plain.env["XAI_API_KEY"] = "credential:another"
    assert _held_back(world, name="plain", org="autonomy") != asked


def test_the_mailbox_itself_waits_for_the_yes_and_asks_once(world, monkeypatch):
    """The mailbox's own code against this gate: several tries are one request,
    and no vault entry is opened before the yes, after a no, or for a server
    that was changed since."""
    import os

    from agents.capabilities.mailbox.backend import api
    from tools.graph import ops as graph_ops

    for name in [n for n in os.environ if n.startswith("MAILBOX_")]:
        monkeypatch.delenv(name)
    config = {"imap_host": "IMAP.example.com", "smtp_host": "smtp.example.com", "username": "bot@example.com",
              "password_vault_key": "mail.password"}
    read_set, read_set_key, opened = graph_ops.read_set, settings_ops.read_set_key, []
    monkeypatch.setattr(graph_ops, "read_set", lambda set_id, **kw: SimpleNamespace(members=[SimpleNamespace(
        payload={"contract": "mailbox", "broker_config": config})]) if set_id == "autonomy.org.capability.install" else read_set(set_id, **kw))

    def vault(set_id, key, **kw):
        if set_id != "autonomy.vault.audited":
            return read_set_key(set_id, key, **kw)
        opened.append(key)
        return {"payload": {"value": "secret"}, "vault_error": None}
    monkeypatch.setattr(settings_ops, "read_set_key", vault)

    def tries(sentence):
        for ask in (api.MailboxConfig.resolve, api.require_allowed, api.MailboxConfig.resolve):
            with pytest.raises(api.MailboxError, match=sentence):
                ask("acme")
        assert opened == []

    tries("wait for the operator's yes")
    (only,) = world.open()
    (row,) = only.request.payload["safe_review"]["workspaces"]
    assert row["has"] == ["mailbox:mail.password@imap.example.com:993", "mailbox:mail.password@smtp.example.com:587"]
    world.answer(only.request.approval_id, "acme:@mailbox")
    assert api.MailboxConfig.resolve("acme").password == "secret" and opened == ["acme:mail.password"]

    opened.clear()
    config["smtp_host"] = "smtp.example.org"
    tries("wait for the operator's yes")
    (again,) = world.open()
    world.answer(again.request.approval_id)
    tries("the operator said no")
    assert world.open() == []


@pytest.mark.parametrize("bad", [{"env_from_host": ("A-B",)}, {"session_runtime": "a b"}, {"id": ""}, {"env": {"A": "credential:a\nb"}}])
def test_one_that_cant_be_shown_doesnt_keep_the_others_from_being_asked(world, mailbox, bad, monkeypatch):
    from agents import session_launcher
    monkeypatch.setattr(session_launcher, "docker_runtime_args", lambda r: ["--privileged"] if r == "privileged" else [f"--runtime={r}"] if r != "standard" else [])
    odd = _workspace("odd", **{k: v for k, v in bad.items() if k != "id"})
    odd.id = bad.get("id", "odd")
    world.spaces["acme", "odd"] = odd
    reach.ask_for_the_waiting()
    assert [w["workspace"] for w in world.open()[0].request.payload["safe_review"]["workspaces"]] == ["@mailbox", "goose", "swan"]
    if odd.id:
        with pytest.raises(machine_reach.NotGiven, match="can't be shown"):
            machine_reach.foreseen(odd)


# ── a request that can't be right any more ──

def _open_ids(world):
    return {s.request.approval_id for s in world.open()}


def test_a_newer_request_takes_the_outdated_one_back(world):
    old = _held_back(world)
    world.recipe["dockerfile"] = "FROM another"
    new = _held_back(world)
    assert _open_ids(world) == {new} and new != old
    world.answer(new, "acme:goose")
    _start(world)


def test_one_that_asks_for_more_takes_the_lesser_back_and_not_the_other_way_round(world):
    from tools.dashboard.workspace_reach_central import ask, item_for
    goose = world.spaces["acme", "goose"]
    _, runs = machine_reach.foreseen(goose)
    less = ask([item_for(goose, {"network"}, runs)])
    more = ask([item_for(goose, {"network", "all-rights"}, runs)])
    assert _open_ids(world) == {more} != {less}
    other = ask([item_for(goose, {"network"}, runs)])
    assert _open_ids(world) == {more, other}


def test_a_list_stays_while_anything_in_it_is_still_open(world):
    reach.ask_for_the_waiting()
    (first,) = _open_ids(world)
    world.spaces["acme", "goose"].image = "acme/another"
    new = _held_back(world)
    assert _open_ids(world) == {first, new}                                 # the other workspace waits for it


def test_another_computers_request_stays(world, monkeypatch):
    old = _held_back(world)
    world.machine("home")
    monkeypatch.setattr(reach, "_machines", lambda: ("Home", ["SJC"]))
    world.recipe["dockerfile"] = "FROM another"
    new = _held_back(world)
    assert _open_ids(world) == {old, new}


def test_two_computers_nobody_has_named_are_two_and_say_no_id(world, monkeypatch):
    """The request says "an unnamed computer"; which one it came from is still told apart."""
    import socket
    from tools.dashboard import vault_open_central
    monkeypatch.setattr(vault_open_central, "_given_name", lambda: "")
    host = ["41d36c6fc256"]
    monkeypatch.setattr(socket, "gethostname", lambda: host[0])
    monkeypatch.setattr(reach, "_machines", lambda: (vault_open_central.this_machine_itself(), []))
    old = _held_back(world)
    world.machine("home")
    host[0] = "9f02845b64ca"
    world.recipe["dockerfile"] = "FROM another"
    second = _held_back(world)
    assert _open_ids(world) == {old, second}                                # the other computer's stays
    world.recipe["dockerfile"] = "FROM a-third"
    third = _held_back(world)
    assert _open_ids(world) == {old, third}                                 # its own outdated one goes
    for status in world.open():
        review = status.request.payload["safe_review"]
        assert review["machine"] == "an unnamed computer"
        assert "41d36c6fc256" not in str(review) and "9f02845b64ca" not in str(review)


def test_changed_mail_servers_take_the_old_question_back(world, mailbox):
    old = reach.ask_for_mailbox("acme")
    mailbox["acme"] = {"mailbox:mail.password@imap.example.org:993"}
    new = reach.ask_for_mailbox("acme")
    assert _open_ids(world) == {new} != {old}
