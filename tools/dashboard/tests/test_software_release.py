"""An installation made from a release is offered the next release, and gets
its finished image (seen on 24 December 2026: the update tried to build an
image named by digest, failed after the code had moved, and said "up to date")."""

from __future__ import annotations

import fcntl
import json

import pytest

from tools.dashboard import software_release as rel
from tools.dashboard import software_update as su
from tools.dashboard import software_update_apply as apply_mod
from tools.dashboard.tests.test_software_update import _commit, _git, _Proc, fleet  # noqa: F401 -- the fixture

OLD, NEW = "ghcr.io/x/node@sha256:" + "a" * 64, "ghcr.io/x/node@sha256:" + "b" * 64
OLD_GATE, NEW_GATE = "ghcr.io/x/gate@sha256:" + "c" * 64, "ghcr.io/x/gate@sha256:" + "d" * 64
HERE = "linux/amd64"


def _file(node, gate, platforms="linux/amd64 linux/arm64", tag="t", way_back=""):
    return (f"AUTONOMY_IMAGE_LOCK_VERSION=1\nAUTONOMY_RELEASE_TAG={tag}\n"
            + (f"AUTONOMY_PLATFORMS={platforms}\n" if platforms else "")
            + (f"AUTONOMY_WAY_BACK={way_back}\n" if way_back else "")
            + f"AUTONOMY_NODE_IMAGE={node}\nAUTONOMY_SERVICE_GATEWAY_IMAGE={gate}\n")


@pytest.fixture
def node(fleet, monkeypatch):  # noqa: F811
    """A node installed from release one; ``push`` adds to its master."""
    monkeypatch.setattr(su, "_this_platform", lambda: HERE)
    checkout, seed = fleet["checkout"], fleet["seed"]
    (seed / "deploy" / "releases").mkdir(parents=True)
    (seed / ".gitignore").write_text(".env\n")
    _git(seed, "add", ".gitignore")

    def push(name, text):
        _commit(seed, name, text)
        _git(seed, "push", "-q", str(fleet["origin"]), "master")
        return _git(seed, "rev-parse", "HEAD").strip()

    push("deploy/Dockerfile", "FROM one\n")
    push("deploy/releases/2026.12.27-one.env", _file(OLD, OLD_GATE, tag="2026.12.27-one"))
    _git(checkout, "pull", "-q")
    env = checkout / ".env"
    env.write_text(f"# mine\nDASHBOARD_PORT=127.0.0.1:8080\nAUTONOMY_IMAGE={OLD}\nAUTONOMY_SERVICE_GATEWAY_IMAGE={OLD_GATE}\n")
    env.chmod(0o600)
    monkeypatch.setattr(su, "_last_update_path", lambda: fleet["tmp"] / "data" / "software-update" / "last-update.json")
    running = {"image": OLD}
    monkeypatch.setattr(su, "_running_image", lambda: running["image"])
    return {**fleet, "push": push, "env": env, "running": running}


def _next_release(node):
    node["push"]("deploy/Dockerfile", "FROM two\n")
    return node["push"]("deploy/releases/2026.12.29-two.env", _file(NEW, NEW_GATE, tag="2026.12.29-two"))


def _head(node):
    return _git(node["checkout"], "rev-parse", "HEAD").strip()


def _update(node, answer=lambda cmd: _Proc()):
    """One update; what docker was asked, with the code and .env at that moment."""
    asked = []

    def runner(cmd, **_kw):
        asked.append((cmd, _head(node), NEW in node["env"].read_text()))
        reply = answer(cmd)
        if cmd[0] == "sh" and reply.returncode == 0:
            node["running"]["image"] = rel.env_values(node["checkout"])["AUTONOMY_IMAGE"]
        return _Proc(stdout=f"{node['running']['image']} 0 healthy\n") if reply.returncode == 0 and not reply.stdout and cmd[1:2] == ["inspect"] else reply

    done = apply_mod.update("t", runner=runner, sync_clones=lambda: None, sleep=lambda _s: None)
    return done, asked


def test_it_is_offered_the_release_and_not_what_came_after_it(node):
    assert su.update_status(fetch=True)["can_update"] is False
    node["push"]("tools.py", "between releases\n")
    status = su.update_status(fetch=True)
    assert (status["can_update"], status["at_tip"], status["behind"]) == (False, True, 0)
    brought_it = _next_release(node)
    node["push"]("later.py", "not released\n")
    status = su.update_status(fetch=True)
    assert status["can_update"] and status["release"] == "2026.12.29-two" and status["refusal"] is None
    assert brought_it.startswith(status["origin_commit"])


def test_right_after_an_installation_nothing_is_offered(node):
    """The installed code is the images' own commit; the release's file came one later."""
    _git(node["checkout"], "reset", "-q", "--hard", "HEAD~1")
    assert not (node["checkout"] / "deploy" / "releases").exists()
    status = su.update_status(fetch=True)
    assert (status["can_update"], status["behind"], status["at_tip"], status["refusal"]) == (False, 0, True, None)
    _next_release(node)
    assert su.update_status(fetch=True)["release"] == "2026.12.29-two"


def test_an_update_cut_off_before_the_services_were_made_is_not_up_to_date(node):
    """Code and settings are the new release's; what runs is still the old one."""
    before, target = _head(node), _next_release(node)
    _git(node["checkout"], "pull", "-q")
    rel.set_images(node["checkout"], {"AUTONOMY_IMAGE": NEW, "AUTONOMY_SERVICE_GATEWAY_IMAGE": NEW_GATE})
    status = su.update_status(fetch=True)
    assert (status["can_update"], status["at_tip"]) == (True, False)
    tries = []

    def answer(cmd):
        if cmd[0] == "sh":
            tries.append(rel.env_values(node["checkout"])["AUTONOMY_IMAGE"])
            return _Proc(1 if len(tries) == 1 else 0)
        return _Proc()

    assert not _update(node, answer)[0] and tries == [NEW, OLD]        # the way back is what still ran
    node["running"]["image"] = OLD
    done, _asked = _update(node)
    assert done and su.update_status(fetch=False)["at_tip"] is True and _head(node) == target != before


@pytest.mark.parametrize("name, says", [
    ("fetching", "Looking for"), (su.FETCH_IMAGE, "some minutes"), (apply_mod.STARTING, "away for a moment"),
    (apply_mod.MANAGED_CLONE, "Installing"), (apply_mod.GOING_BACK, "being brought back"), (su.RECREATE, "away for a moment"), (su.HAND_OVER, "away for a moment"),
    *((phase, "Preparing new sessions") for phase in ("rebuild_base_images", "rebuild_workspace_images"))])
def test_the_menu_has_words_for_every_phase(node, name, says):
    _next_release(node)
    su.update_status(fetch=True)
    here = _head(node)[:10]
    su.record_phase(name, id="t", **{"from": here})
    with open(su.lock_path(), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        status = su.update_status(fetch=False)
        assert says in status["doing"] and status["went_wrong"] is None
    status = su.update_status(fetch=False)              # killed: nobody holds the lock any more
    assert status["doing"] is None and "start it again" in status["went_wrong"]


def test_an_update_that_ended_badly_or_was_cut_off_is_said(node):
    _next_release(node)
    su.update_status(fetch=True)
    here = _head(node)[:10]
    su.record_phase("failed", id="t", step=su.FETCH_IMAGE, error="x", says="Nothing was changed.", **{"from": here})
    assert su.update_status(fetch=False)["went_wrong"] == "Nothing was changed."
    su.record_phase("failed", id="t", step=su.RECREATE, error="Error response from daemon", **{"from": here})
    assert su.update_status(fetch=False)["went_wrong"] == su.NOT_FINISHED
    su.record_phase("done", id="t")
    status = su.update_status(fetch=False)
    assert (status["doing"], status["went_wrong"]) == (None, None)


@pytest.mark.parametrize("step, places, said", [
    (su.FETCH_IMAGE, {}, False),                                    # from before a phase said where it began
    (su.FETCH_IMAGE, {"from": "0123456789"}, False),                # the code is another by now
    (su.RECREATE, {"from": "0123456789", "to": "9876543210"}, False),
    (su.FETCH_IMAGE, {"from": "here"}, False),                      # nothing to get any more
    (su.RECREATE, {"from": "0123456789", "to": "here"}, True),      # the code went there, its services didn't
])
def test_an_old_bad_end_is_said_only_while_it_is_true(node, step, places, said):
    here = _head(node)[:10]
    su.record_phase("failed", id="t", step=step, says="long ago", **{k: here if v == "here" else v for k, v in places.items()})
    assert (su.update_status(fetch=True)["went_wrong"] == "long ago") is said


def test_the_image_is_there_before_the_code_moves_and_nothing_is_built(node):
    before, target = _head(node), _next_release(node)
    done, asked = _update(node)
    assert done and _head(node) == target
    pulls = [(cmd[-1], head, new) for cmd, head, new in asked if cmd[1] == "pull"]
    assert pulls == [(NEW, before, False), (NEW_GATE, before, False)]
    assert not any("build" in cmd for cmd, *_ in asked)
    assert ["sh", "deploy/recreate.sh", "--force-recreate"] in [cmd for cmd, *_ in asked]
    text = node["env"].read_text()
    assert text == (f"# mine\nDASHBOARD_PORT=127.0.0.1:8080\nAUTONOMY_IMAGE={NEW}\n"
                    f"AUTONOMY_SERVICE_GATEWAY_IMAGE={NEW_GATE}\n")
    assert node["env"].stat().st_mode & 0o777 == 0o600
    installed = (node["tmp"] / "data" / "release" / "installed.env").read_text()
    assert NEW in installed and "AUTONOMY_INSTALLED_AT=" in installed
    status = su.update_status(fetch=False)
    assert (status["can_update"], status["at_tip"], status["phase"]["phase"]) == (False, True, "done")


def test_an_image_that_cannot_be_fetched_changes_nothing(node):
    before, env = _head(node), node["env"].read_text()
    _next_release(node)
    done, _asked = _update(node, lambda cmd: _Proc(1, stderr="no such host") if cmd[1] == "pull" else _Proc())
    assert not done and _head(node) == before and node["env"].read_text() == env
    phase = su.phase()
    assert (phase["phase"], phase["step"]) == ("failed", su.FETCH_IMAGE) and "no such host" in phase["error"]
    status = su.update_status(fetch=False)
    assert status["went_wrong"] == "It could not be fetched. Nothing was changed."      # no word of Docker's
    assert status["can_update"] is True                                # and it can be tried again


def test_a_state_that_cannot_be_read_is_recorded_as_a_bad_end(node, monkeypatch):
    def unreadable(**_kw):
        raise su.SoftwareUpdateError("git diff failed (128)")

    monkeypatch.setattr(su, "update_status", unreadable)
    done, asked = _update(node)
    assert not done and asked == []
    assert (su.phase()["phase"], su.phase()["step"], su.phase()["error"]) == ("failed", "fetching", "git diff failed (128)")


def test_one_caught_half_way_is_offered_it_again_and_gets_out(node):
    """The code is the new release's, the image still the old one's."""
    target = _next_release(node)
    _git(node["checkout"], "pull", "-q")
    status = su.update_status(fetch=True)
    assert _head(node) == target and status["can_update"] is True and status["at_tip"] is False
    done, asked = _update(node)
    assert done and _head(node) == target and NEW in node["env"].read_text()
    assert su.update_status(fetch=False)["at_tip"] is True


def test_code_that_needs_an_image_no_release_has_is_not_called_up_to_date(node):
    node["push"]("deploy/Dockerfile", "FROM two\n")
    _git(node["checkout"], "pull", "-q")
    status = su.update_status(fetch=True)
    assert (status["can_update"], status["refusal"]) == (False, su.WAITS_FOR_A_RELEASE)
    before = _head(node)
    done, asked = _update(node)
    assert not done and asked == [] and _head(node) == before
    assert su.phase()["error"] == su.WAITS_FOR_A_RELEASE


def test_a_release_for_other_processors_is_told_and_not_taken(node):
    node["push"]("deploy/releases/2026.12.29-two.env", _file(NEW, NEW_GATE, "linux/arm64"))
    status = su.update_status(fetch=True)
    assert (status["can_update"], status["refusal"]) == (False, su.NOT_FOR_THIS_PROCESSOR)
    done, asked = _update(node)
    assert not done and asked == []


def test_a_file_from_before_processors_were_named_is_never_offered(node):
    node["push"]("deploy/releases/2027.01.01-old-form.env", _file(NEW, NEW_GATE, platforms=""))
    assert su.update_status(fetch=True)["can_update"] is False


def test_the_file_that_came_last_counts_whatever_its_name(node):
    node["push"]("deploy/releases/2026.12.29-two.env", _file(OLD_GATE, OLD, tag="2026.12.29-two"))
    node["push"]("deploy/releases/2026.12.29-two.2.env", _file(NEW, NEW_GATE, tag="2026.12.29-two.2"))
    assert su.update_status(fetch=True)["release"] == "2026.12.29-two.2"


def test_services_that_cannot_be_made_bring_the_version_before_back(node):
    before, env = _head(node), node["env"].read_text()
    _next_release(node)
    tries = []

    def answer(cmd):
        if cmd[0] == "sh":
            tries.append(NEW in node["env"].read_text())
            return _Proc(1 if len(tries) == 1 else 0, stderr="port is taken")
        return _Proc()

    done, _asked = _update(node, answer)
    assert not done and tries == [True, False]
    assert _head(node) == before and node["env"].read_text() == env
    phase = su.phase()
    assert phase["phase"] == "failed" and phase["went_back"] is True
    assert phase["says"].endswith("The version from before runs again.") and "port is taken" in phase["error"]
    assert su.update_status(fetch=False)["went_wrong"] == phase["says"]


def test_a_new_version_that_does_not_answer_says_how_to_go_back(node, monkeypatch):
    monkeypatch.setattr(apply_mod, "ANSWERS_WITHIN_S", 0.05)
    rel.record_installed(node["tmp"] / "data", rel.newest("origin/master", su._git), "2026-12-27T20:00:00Z")
    _next_release(node)
    done, _asked = _update(node, lambda cmd: _Proc(1) if cmd[1:2] == ["inspect"] else _Proc())
    phase = su.phase()
    assert not done and phase["step"] == apply_mod.STARTING
    assert "2026.12.27-one" in phase["says"] and "--allow-downgrade" in phase["says"]
    assert "data" not in phase["says"]                 # the new version may have changed it
    assert "2026.12.27-one" in (node["tmp"] / "data" / "release" / "installed.env").read_text()


@pytest.mark.parametrize("ended, said", [
    ({"step": apply_mod.STARTING}, False),                          # somebody went back by hand: they know
    ({"step": apply_mod.STARTING, "went_back": True}, True),        # the updater did: that is news
    ({"step": su.FETCH_IMAGE}, True),                               # it never got that far
])
def test_whoever_went_back_by_hand_isnt_told_to_go_back(node, ended, said):
    here = _head(node)[:10]
    _next_release(node)
    su.record_phase("failed", id="t", says="long ago", **{"from": here, "to": "0123456789"}, **ended)
    status = su.update_status(fetch=True)
    assert (status["went_wrong"] == "long ago") is said and status["can_update"]


def _crashing(way_back, node):
    """Release two starts and ends again and again; one came before it."""
    rel.record_installed(node["tmp"] / "data", rel.newest("origin/master", su._git), "2026-12-27T20:00:00Z")
    node["push"]("deploy/Dockerfile", "FROM two\n")
    node["push"]("deploy/releases/2026.12.29-two.env", _file(NEW, NEW_GATE, tag="2026.12.29-two", way_back=way_back))
    starts = iter(range(100))
    return lambda cmd: _Proc(stdout=f"{NEW} {next(starts)} starting\n") if cmd[1:2] == ["inspect"] else _Proc()


def test_a_version_that_crashes_is_taken_back_where_that_was_tried(node):
    before, env = _head(node), node["env"].read_text()
    done, asked = _update(node, _crashing("2026.12.20-x 2026.12.27-one", node))
    assert not done and _head(node) == before and node["env"].read_text() == env
    assert len([cmd for cmd, *_ in asked if cmd[1:2] == ["inspect"]]) == apply_mod.CRASHED_AFTER + 1
    status = su.update_status(fetch=False)
    assert status["went_wrong"].endswith("The version from before runs again.")
    assert (status["can_update"], status["came_back_from"], status["release"]) == (True, "2026.12.29-two", "2026.12.29-two")


@pytest.mark.parametrize("way_back", ["", "2026.12.20-x"])
def test_without_a_tried_way_back_it_stays_and_says_how(node, way_back):
    done, asked = _update(node, _crashing(way_back, node))
    assert not done and NEW in node["env"].read_text()
    assert len([1 for cmd, *_ in asked if cmd[0] == "sh"]) == 1
    assert su.phase()["step"] == apply_mod.STARTING and "--allow-downgrade" in su.phase()["says"]


def test_a_slow_computer_is_waited_for(node):
    _next_release(node)
    looks = iter(["0 starting"] * 200 + ["0 unhealthy"] * 20 + ["2 starting", "2 healthy"])
    done, _asked = _update(node, lambda cmd: _Proc(stdout=f"{NEW} {next(looks)}\n") if cmd[1:2] == ["inspect"] else _Proc())
    assert done and next(looks, None) is None


@pytest.mark.parametrize("by_hand", [f"{OLD} 0 healthy", f"{OLD} 5 starting"])
def test_whoever_went_back_by_hand_meanwhile_is_left_alone(node, by_hand):
    """The page shows the way back after six minutes, and the updater waits longer."""
    rel.record_installed(node["tmp"] / "data", rel.newest("origin/master", su._git), "2026-12-27T20:00:00Z")
    installed = node["tmp"] / "data" / "release" / "installed.env"
    was = installed.read_text()
    node["push"]("deploy/Dockerfile", "FROM two\n")
    node["push"]("deploy/releases/2026.12.29-two.env",
                 _file(NEW, NEW_GATE, tag="2026.12.29-two", way_back="2026.12.27-one"))
    looks = iter([_Proc(stdout=f"{NEW} 0 starting\n"), _Proc(1, stderr="No such object"), _Proc(stdout=by_hand + "\n")])
    done, asked = _update(node, lambda cmd: next(looks) if cmd[1:2] == ["inspect"] else _Proc())
    assert not done and installed.read_text() == was
    assert len([1 for cmd, *_ in asked if cmd[0] == "sh"]) == 1        # nothing was brought back over it
    status = su.update_status(fetch=False)
    assert (status["phase"]["phase"], status["doing"], status["went_wrong"]) == (su.ENDED, None, None)


def _by_itself(node):
    """Whether the automatic way starts an update now."""
    import asyncio

    started = []

    async def run():
        async def publish(_payload):
            pass

        async def sleep(_seconds):
            raise asyncio.CancelledError                    # one look is enough

        await su.run_poller(publish, read_preference=lambda: {"auto_check": True, "auto_install": True},
                            update_fn=lambda **kw: started.append(kw) or {"id": "x"}, phase_fn=lambda: None, sleep=sleep)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(run())
    return bool(started)


def test_what_came_back_is_not_installed_again_by_itself(node):
    _update(node, _crashing("2026.12.27-one", node))
    assert not _by_itself(node)


@pytest.mark.parametrize("ended", ["crashed", "still waited for", "answered"])
def test_what_somebody_went_back_from_by_hand_isnt_either(node, ended):
    before, env = _head(node), node["env"].read_text()
    crashing = _crashing("", node)
    says = {"crashed": crashing, "still waited for": lambda cmd: _Proc(stdout=f"{OLD} 0 healthy\n"),
            "answered": lambda cmd: _Proc(stdout=f"{NEW} 0 healthy\n")}[ended]
    _update(node, lambda cmd: says(cmd) if cmd[1:2] == ["inspect"] else _Proc())
    assert su.phase()["phase"] == {"crashed": "failed", "still waited for": su.ENDED, "answered": "done"}[ended]
    node["running"]["image"] = NEW
    assert not _by_itself(node)                             # it is there: nothing to get

    su._git("reset", "-q", "--hard", before)                # install-published.sh with the file from before
    node["env"].write_text(env)
    node["running"]["image"] = OLD
    status = su.update_status(fetch=True)
    assert (status["can_update"], status["release"]) == (True, "2026.12.29-two")        # the button stays
    assert not _by_itself(node)

    node["push"]("deploy/Dockerfile", "FROM three\n")
    node["push"]("deploy/releases/2026.12.30-three.env", _file(NEW.replace("b" * 8, "c" * 8), NEW_GATE, tag="2026.12.30-three"))
    assert _by_itself(node)                                 # the next one is another


def test_what_couldnt_be_fetched_is_tried_again_by_itself(node):
    _next_release(node)
    _update(node, lambda cmd: _Proc(1, stderr="no route") if cmd[1:2] == ["pull"] else _Proc())
    assert su.phase()["phase"] == "failed" and _by_itself(node)


def test_the_page_holds_the_way_back_as_the_readme_says_it(node):
    lines = su.update_status(fetch=False)["way_back"]
    assert lines.count("\n") == 2 and "before.env" in lines
    node["env"].write_text("")
    assert su.update_status(fetch=False)["way_back"] is None


def test_on_a_moving_branch_it_follows_until_a_new_image_is_needed(node, monkeypatch):
    seed = node["seed"]
    _git(seed, "checkout", "-q", "-b", "dev")
    _commit(seed, "daily.py", "1\n")
    _git(seed, "push", "-q", str(node["origin"]), "dev")
    node["branch"]["name"] = "dev"
    assert su.update_status(fetch=True)["can_update"] is True
    _commit(seed, "deploy/Dockerfile", "FROM daily\n")
    _git(seed, "push", "-q", str(node["origin"]), "dev")
    status = su.update_status(fetch=True)
    assert (status["can_update"], status["refusal"]) == (False, su.WAITS_FOR_A_RELEASE)


def test_a_node_that_builds_its_own_image_is_not_a_release(node):
    node["env"].write_text("DASHBOARD_PORT=8080\n")
    node["push"]("deploy/Dockerfile", "FROM two\n")
    status = su.update_status(fetch=True)
    assert status["can_update"] is True and status["release"] is None and status["refusal"] is None
    assert json.dumps(status)                                          # the page gets it as JSON
