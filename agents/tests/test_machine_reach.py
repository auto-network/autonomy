"""What a start gets of the machine, read from the finished command."""
from types import SimpleNamespace

import pytest

from agents import machine_reach as reach

PLAIN = ["docker", "run", "-d", "--init", "--name", "auto-1", "--memory", "8g", "--memory-swap", "8g", "--network", "autonomy_default",
         "-e", "A=--privileged", "--mount", "type=volume,src=autonomy-data,dst=/data/.beads,volume-subpath=.beads",
         "--mount", "type=bind,source=/var/lib/docker/volumes/autonomy-orgs/_data/alpha/x,target=/x,bind-propagation=rslave",
         "-v", "/dev/null:/data/.beads/.beads-credential-key:ro", "-w", "/workspace/repo", "--entrypoint", "sh"]
IMAGE = ["autonomy-session-platform", "-c", "docker run --privileged -v /:/host x"]


def _of(*more, sources=(), names=()):
    return reach.reach_of([*PLAIN, *more, *IMAGE], sources, names)


def test_what_every_session_gets_asks_nothing():
    assert _of() == frozenset() and _of("--privileged=false", "--network=none", "--add-host=a:b", "--tmpfs", "/s:uid=1") == frozenset()


@pytest.mark.parametrize("more, found", [
    (["--privileged"], {"all-rights"}), (["--privileged=true"], {"all-rights"}),
    (["--network=host"], {"network"}), (["--network", "host"], {"network"}), (["--net=container:x"], {"network"}),
    (["--runtime=sysbox-runc"], set()), (["--runtime", "sysbox-runc"], set()), (["--runtime=runc"], set()),
    (["--runtime=kata"], {"runtime:kata"}),
    (["-v", "/:/host"], {"folders", "all-rights"}), (["-v", "/var/run/docker.sock:/s"], {"all-rights"}), (["-v", "/var/lib:/v"], {"folders"}),
    (["--mount=type=bind,source=/,target=/v"], {"folders", "all-rights"}), (["-e", "TOKEN"], {"variable:TOKEN"}), (["-e", "EMPTY="], set())])
def test_what_reaches_past_the_container_is_found(more, found):
    assert _of(*more) == found and all(map(reach.is_reach, found))


@pytest.mark.parametrize("unknown", [["--cap-add=SYS_ADMIN"], ["--device", "/dev/sda"], ["--pid", "host"], ["--pid=host"],
                                     ["--security-opt=seccomp=unconfined"], ["--an-option-from-next-year"], ["-P"], ["--env", "TOKEN"], ["--env-file=/x"]])
@pytest.mark.parametrize("before, after", [([], []), (["--privileged"], []), ([], ["--privileged"]), ([], ["-v", "/:/host"]),
                                           ([], ["--mount", "type=bind,src=/,dst=/h"]), ([], ["--network=host"])])
def test_with_an_option_nobody_has_looked_at_nothing_is_started(workspace, before, unknown, after):
    """What stands behind it can't be told, so no yes covers it."""
    with pytest.raises(reach.UnknownOption, match=unknown[0].partition("=")[0]):
        _of(*before, *unknown, *after)
    with pytest.raises(reach.UnknownOption):
        _ask(workspace, *before, *unknown, *after)


def test_the_installations_own_folders_are_found_behind_a_volume(monkeypatch, tmp_path):
    from tools import data_paths
    monkeypatch.setattr(data_paths, "DATA_ROOT", tmp_path / "data")
    for whole in (tmp_path, tmp_path / "data"):
        assert _of(sources=[whole]) == {"folders"}
    assert _of(sources=["/"]) == {"folders", "all-rights"}
    assert _of(sources=[tmp_path / "data" / "agent-runs" / "auto-1", "/dev/null"]) == frozenset()


def test_a_variable_of_the_dashboards_own_is_named():
    assert _of(names=["TOKEN"]) == {"variable:TOKEN"}


@pytest.fixture
def workspace(monkeypatch):
    from agents import workspace_settings
    recipe = {"dockerfile": "FROM a"}
    monkeypatch.setattr(workspace_settings, "resolve_provision", lambda _id, org: recipe)
    answers = {}
    monkeypatch.setattr(reach, "said", lambda org, name: answers.get((org, name)))
    return SimpleNamespace(id="goose", graph_project="acme", env_from_host=(), recipe=recipe, answers=answers)


def _ask(workspace, *more, script="", image=IMAGE, mounts=(), **kw):
    reach.require(workspace, [*PLAIN, *more, *image], mounts, script, **kw)


def test_the_yes_is_for_the_workspace_as_it_is(workspace):
    _ask(workspace)                                                         # nothing asked, nothing read
    with pytest.raises(reach.NeedsTheOperator) as asked:
        _ask(workspace, "--privileged", script="one")
    needs = asked.value
    assert (needs.asker.org, needs.asker.workspace, needs.asked) == ("acme", "goose", {"all-rights"})
    workspace.answers["acme", "goose"] = {"may": ["all-rights", "network"], "asked": ["all-rights", "network"], "runs": needs.runs}
    _ask(workspace, "--privileged", script="one")
    _ask(workspace, "--network=host", script="one")                         # less than all of it
    for more in ({"script": "two"}, {"script": "one", "image": ["another", "sh"]}):
        with pytest.raises(reach.NeedsTheOperator):
            _ask(workspace, "--privileged", **more)
    with pytest.raises(reach.NeedsTheOperator):
        _ask(workspace, "--privileged", "--runtime=other", script="one")
    workspace.recipe["dockerfile"] = "FROM b"
    with pytest.raises(reach.NeedsTheOperator):
        _ask(workspace, "--privileged", script="one")


def test_sysbox_gives_no_more_rights_over_the_computer_than_an_ordinary_session_so_it_asks_nothing(workspace):
    # Sysbox reaches past the container for nothing of the machine.
    assert reach.reach_of([*PLAIN, "--runtime=sysbox-runc", *IMAGE]) == frozenset()
    # So the workspace starts under it with no yes at all.
    _ask(workspace, "--runtime=sysbox-runc", script="one")
    # The same workspace must still ask when it wants privileged — more, not less.
    with pytest.raises(reach.NeedsTheOperator) as asked:
        _ask(workspace, "--privileged", script="one")
    assert asked.value.asked == {"all-rights"}
    workspace.answers["acme", "goose"] = {"may": ["all-rights"], "asked": ["all-rights"], "runs": asked.value.runs}
    _ask(workspace, "--privileged", script="one")
    _ask(workspace, "--runtime=sysbox-runc", script="one")      # falling back to no more rights than ordinary needs no fresh yes
    with pytest.raises(reach.NeedsTheOperator):                 # an unknown runtime is asked about
        _ask(workspace, "--runtime=kata", script="one")


def test_a_no_and_a_start_for_no_workspace_dont_pass(workspace):
    with pytest.raises(reach.NeedsTheOperator) as asked:
        _ask(workspace, "--privileged")
    workspace.answers["acme", "goose"] = {"may": [], "asked": ["all-rights"], "runs": asked.value.runs}
    for who in (workspace, None):
        with pytest.raises(reach.NeedsTheOperator):
            _ask(who, "--privileged")


def test_an_answer_that_cant_be_read_is_no_yes(workspace, monkeypatch):
    def fails(*_a):
        raise OSError("the store is away")
    monkeypatch.setattr(reach, "said", fails)
    with pytest.raises(OSError):
        _ask(workspace, "--privileged")


# ── what a row gives by a name ──

def _cap(**kw):
    return SimpleNamespace(**{"implementation": "alpha/x", "package_root": "agents/capabilities/jira", "tool_target": None,
                              "env_bindings": {}, "secret_file_bindings": {}, **kw})


@pytest.mark.parametrize("org, env, found", [
    ("acme", {"A": "credential:acme:token", "B": "file:///x", "C": "host:8080"}, set()),
    ("acme", {"A": "credential:grok.api-key"}, {"key:grok.api-key"}),
    ("acme", {"A": "credential:autonomy:token"}, {"key:autonomy:token"}),
    ("personal", {"A": "credential:grok.api-key"}, set()),
    ("personal", {"A": "credential:acme:token"}, {"key:acme:token"}),
    (None, {"A": "credential:acme:token"}, {"key:acme:token"})])
def test_a_key_that_isnt_the_organizations_is_asked_for_by_name(org, env, found):
    assert reach.by_name(org, env) == found
    assert reach.by_name(org, None, [_cap(env_bindings={k: v for k, v in env.items() if v.startswith("credential:")})]) == found
    links = [SimpleNamespace(key=v.removeprefix("credential:")) for v in env.values() if v.startswith("credential:")]
    assert reach.by_name(org, links=links) == found


def test_a_capability_that_names_a_value_of_the_dashboards_own_asks_too():
    assert reach.by_name("acme", None, [_cap(env_bindings={"A": "host:TOKEN"})]) == {"variable:TOKEN"}


@pytest.mark.parametrize("name", ["credential:a\nb", "credential:" + "a" * 300, "credential:<b>"])
def test_what_cant_be_shown_as_it_is_isnt_started(name):
    with pytest.raises(reach.NotGiven):
        reach.by_name("acme", {"A": name})


@pytest.mark.parametrize("cap", [
    _cap(secret_file_bindings={"/run/x": "/etc/x"}), _cap(env_bindings={"A": "file:/etc/x:A"}), _cap(package_root="data"),
    _cap(package_root="agents/capabilities/jira/../../.."), _cap(package_root="agents/capabilities"), _cap(package_root="agents/capabilities/"), _cap(package_root="agents/capabilities/./x"),
    _cap(tool_target=SimpleNamespace(source="data/orgs", target="/opt/x"))])
def test_a_file_or_folder_that_no_package_of_ours_names_is_given_to_nobody(workspace, cap):
    from agents import session_launcher

    for refused in (lambda: _ask(workspace, capabilities=[cap]), lambda: session_launcher._capability_mounts([cap])):
        with pytest.raises(reach.NotGiven, match="alpha/x"):
            refused()


def test_every_package_that_is_shipped_is_given():
    import json
    from pathlib import Path

    manifests = list((Path(reach.__file__).parent / "capabilities").glob("*/manifest.json"))
    assert len(manifests) >= 7
    for manifest in manifests:
        said = json.loads(manifest.read_text())
        target = said.get("tool_target")
        reach.refuse_the_unused([_cap(package_root=said["package_root"], tool_target=SimpleNamespace(**target) if target else None)])


def _mount(source, spec="/w"):
    from agents.mount_plan import mount_spec
    return mount_spec(source, spec)


def test_only_what_the_launcher_chose_is_mounted_without_a_word(workspace, monkeypatch):
    from agents import workspace_manager
    given = []
    monkeypatch.setattr(workspace_manager, "folders_of_this_machine", lambda _w: given)
    _ask(workspace, mounts=[_mount(reach.Ours("/data/agent-runs/x"))])
    with pytest.raises(reach.NotGiven, match="/w"):
        _ask(workspace, mounts=[_mount("/data/agent-runs/another")])
    given.append("/srv/files")
    with pytest.raises(reach.NeedsTheOperator) as held:
        _ask(workspace, mounts=[_mount("/srv/files")])
    assert held.value.asked == {"folder:/srv/files"}
    workspace.answers["acme", "goose"] = {"may": ["folder:/srv/files"], "asked": ["folder:/srv/files"], "runs": held.value.runs}
    _ask(workspace, mounts=[_mount("/srv/files")])
    given[:] = ["/srv/other"]
    with pytest.raises(reach.NeedsTheOperator):
        _ask(workspace, mounts=[_mount("/srv/other")])


def test_a_folder_of_the_machines_own_list_is_what_its_link_leads_to(monkeypatch, tmp_path):
    from agents import mount_plan, workspace_manager
    from tools.graph import ops
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    monkeypatch.setattr(ops, "read_set_key", lambda _set, key, **_: {"payload": {"path": str(tmp_path / "link")}} if key == "acme:files" else None)
    monkeypatch.setattr(mount_plan, "discover_topology", lambda: SimpleNamespace(is_host_process=True))
    payload = dict(visibility="machine", machine_id=None, shared_folder=None, subpath=None, container_path="/w", required=True, kind="dir", mode="rw")

    def ws(**kw):
        return SimpleNamespace(graph_project="acme", mounts={"goose:files": SimpleNamespace(payload=SimpleNamespace(**{**payload, **kw}), org="acme", state="raw")})
    assert workspace_manager.folders_of_this_machine(ws()) == [str(tmp_path / "real")]
    assert workspace_manager.folders_of_this_machine(ws(shared_folder="x")) == workspace_manager.folders_of_this_machine(ws(subpath="x")) == []
    mounts = {reach.Ours(tmp_path / "real"): "/ours:ro"}
    workspace_manager._apply_workspace_mount_settings(ws(), mounts)
    (source,) = mounts
    assert source == str(tmp_path / "real") and not _mount(source).ours


def test_the_real_row_has_what_is_looked_at():
    from dataclasses import fields

    from agents.workspace_settings import MaterializedCapability, WorkspaceV1
    assert {"graph_project", "env", "capabilities", "vault_links", "mounts", "env_from_host"} <= {f.name for f in fields(WorkspaceV1)}
    assert {"implementation", "package_root", "tool_target", "env_bindings", "secret_file_bindings"} <= {f.name for f in fields(MaterializedCapability)}


def test_a_mail_password_goes_only_where_the_operator_said(monkeypatch):
    server, other = "mailbox:mail.password@imap.example.com:993", "mailbox:mail.password@imap.example.org:993"
    assert reach.is_reach(server) and not reach.is_reach("mailbox:a@b") and not reach.is_reach("mailbox:a@h:1@x:2")
    answers = {}
    monkeypatch.setattr(reach, "said", lambda org, name: answers.get((org, name)))
    assert reach.mailbox_may("alpha", [server]) is False
    answers["alpha", reach.MAILBOX] = {"may": [server], "asked": [server], "runs": reach.mark("", "", "")}
    assert reach.mailbox_may("alpha", [server]) is True
    assert not any(reach.mailbox_may(*asked) for asked in (("alpha", [server, other]), ("alpha", [other]), ("alpha", []), ("beta", [server])))


def test_keys_that_a_member_brings_along_are_not_the_operators(workspace):
    workspace.env = {"A": "credential:grok.api-key"}
    with pytest.raises(reach.NeedsTheOperator):
        _ask(workspace)
    _ask(workspace, carried=True)
