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
    (["--runtime=sysbox-runc"], {"runtime:sysbox-runc"}),
    (["-v", "/:/host"], {"folders"}), (["-v", "/var/run/docker.sock:/s"], {"folders"}), (["--mount", "type=bind,src=/var,dst=/v"], {"folders"}),
    (["--mount=type=bind,source=/,target=/v"], {"folders"}), (["-e", "TOKEN"], {"variable:TOKEN"}), (["-e", "EMPTY="], set())])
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
    for whole in (tmp_path, tmp_path / "data", "/"):
        assert _of(sources=[whole]) == {"folders"}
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
    return SimpleNamespace(id="grype", graph_project="anchore", env_from_host=(), recipe=recipe, answers=answers)


def _ask(workspace, *more, script="", image=IMAGE):
    reach.require(workspace, [*PLAIN, *more, *image], [], script)


def test_the_yes_is_for_the_workspace_as_it_is(workspace):
    _ask(workspace)                                                         # nothing asked, nothing read
    with pytest.raises(reach.NeedsTheOperator) as asked:
        _ask(workspace, "--privileged", script="one")
    needs = asked.value
    assert (needs.asker.org, needs.asker.workspace, needs.asked) == ("anchore", "grype", {"all-rights"})
    workspace.answers["anchore", "grype"] = {"may": ["all-rights", "network"], "asked": ["all-rights", "network"], "runs": needs.runs}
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


def test_a_no_and_a_start_for_no_workspace_dont_pass(workspace):
    with pytest.raises(reach.NeedsTheOperator) as asked:
        _ask(workspace, "--privileged")
    workspace.answers["anchore", "grype"] = {"may": [], "asked": ["all-rights"], "runs": asked.value.runs}
    for who in (workspace, None):
        with pytest.raises(reach.NeedsTheOperator):
            _ask(who, "--privileged")


def test_an_answer_that_cant_be_read_is_no_yes(workspace, monkeypatch):
    def fails(*_a):
        raise OSError("the store is away")
    monkeypatch.setattr(reach, "said", fails)
    with pytest.raises(OSError):
        _ask(workspace, "--privileged")
