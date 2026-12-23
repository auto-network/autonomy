"""Hosts rebuild a workspace's golden beside the old one when its inputs
change (auto-ioidh; design graph://11b8d0f1-4b0 §6.7).

The pool is a fake zfs holding datasets, their snapshots in creation order,
their properties and each @base's clones; the build inside a builder VM
(golden_build.build) is the test's, writing the built golden as _install
does, since the real one needs a VM (the SJC-3 check builds for real).
"""

from __future__ import annotations

import json
import subprocess

import pytest

from tools.fleet.hostsvc import golden_build, golden_refresh
from tools.fleet.hostsvc.golden_refresh import GOLDEN_ROOT, GoldenRefresh, current_golden

ORG_A, ORG_B = "a1" * 32, "b2" * 32
RECIPE = "FROM autonomy-session-platform\nRUN echo v1\n"


class Pool:
    """zfs over a dict: list (snapshots by creation), get, set, create,
    destroy -r; clones of a snapshot are set by the test."""

    def __init__(self):
        self.order: list[str] = []          # snapshots, in creation order
        self.datasets: set[str] = set()
        self.props: dict[tuple[str, str], str] = {}
        self.clones: dict[str, str] = {}

    def make(self, name: str, inputs: str | None = None):
        self.datasets.add(name)
        self.order.append(f"{name}@base")
        if inputs:
            self.props[(name, golden_refresh.INPUTS_PROPERTY)] = inputs

    def __call__(self, argv, check=True):
        def done(rc=0, out=""):
            if check and rc:
                raise subprocess.CalledProcessError(rc, argv)
            return subprocess.CompletedProcess(argv, rc, out, "")

        if argv[0] != "zfs":
            return done()
        verb = argv[1]
        if verb == "list":
            root = argv[-1]
            snaps = [s for s in self.order if s.startswith(root + "/")]
            return done(0 if snaps or root in self.datasets else 1, "\n".join(snaps))
        if verb == "get":
            prop, target = argv[-2], argv[-1]
            if prop == "clones":
                return done(0, self.clones.get(target, ""))
            return done(0, self.props.get((target, prop), "-"))
        if verb == "set":
            key, value = argv[2].split("=", 1)
            self.props[(argv[3], key)] = value
        elif verb == "create":
            self.datasets.add(argv[-1])
        elif verb == "destroy":
            target = argv[-1]
            self.datasets.discard(target)
            self.order = [s for s in self.order if not s.startswith(target + "@")]
        return done()


class Life:
    def __init__(self, pool):
        self.run = pool


@pytest.fixture
def host(tmp_path):
    pool = Pool()
    recipes = {ORG_A: [("dev", RECIPE)], ORG_B: []}
    builds, base = [], {"answer": {"ok": True, "builder": "session-builder-aaaaaaaaaaaa",
                                   "layer": "a" * 64}}

    def build(life, recipe, image_ref, *, name, builder, say):
        builds.append((name, builder, recipe.decode()))
        if base.get("fail_build"):
            raise golden_build.BuildFailed("the build exited 1", "ERROR: step 3/5 failed")
        pool.make(f"{GOLDEN_ROOT}/{name}")
        return {"golden": f"{GOLDEN_ROOT}/{name}", "image_id": "sha256:" + "0" * 64}

    refresh = GoldenRefresh(Life(pool), state_dir=str(tmp_path), recipes=lambda g: recipes[g],
                            run_base=lambda: base["answer"], build=build, clock=lambda: 1.0,
                            say=lambda m: None)
    return refresh, pool, recipes, builds, base


def test_a_recipe_change_builds_a_new_golden_beside_the_old_one_and_starts_take_the_newest(host):
    refresh, pool, recipes, builds, _base = host
    first = refresh.refresh([ORG_A])
    old = first["workspaces"][f"{ORG_A}/dev"]["golden"]
    assert first["phase"] == "done" and current_golden(pool, ORG_A, "dev") == old
    pool.clones[f"{GOLDEN_ROOT}/{old}@base"] = "data/fc/session/run/fcs-7/root"  # a running VM
    recipes[ORG_A] = [("dev", RECIPE + "RUN echo v2\n")]
    second = refresh.refresh([ORG_A])
    new = second["workspaces"][f"{ORG_A}/dev"]["golden"]
    assert new != old and second["workspaces"][f"{ORG_A}/dev"]["replaced"] == old
    assert current_golden(pool, ORG_A, "dev") == new                  # new starts clone it
    assert f"{GOLDEN_ROOT}/{old}@base" in pool.order                    # the running VM's stays
    assert len(builds) == 2 and builds[1][2].endswith("RUN echo v2\n")


def test_a_guest_agent_change_alone_rebuilds_nothing(host):
    """The guest agent, idkit and session init are on the guest drive, not in
    a golden: a new builder (whose name covers them) is not new inputs."""
    refresh, pool, _recipes, builds, base = host
    refresh.refresh([ORG_A])
    refresh.refresh([ORG_A])
    assert len(builds) == 1                                             # nothing changed
    base["answer"] = {**base["answer"], "builder": "session-builder-bbbbbbbbbbbb"}
    refresh.refresh([ORG_A])
    assert len(builds) == 1


def test_a_new_base_image_or_session_layer_rebuilds_with_the_newest_builder(host):
    refresh, pool, _recipes, builds, base = host
    refresh.refresh([ORG_A])
    base["answer"] = {"ok": True, "builder": "session-builder-bbbbbbbbbbbb", "layer": "b" * 64}
    refresh.refresh([ORG_A])
    assert len(builds) == 2 and builds[1][1] == "session-builder-bbbbbbbbbbbb"


def test_the_session_layer_is_the_base_images_and_the_session_targets_files(tmp_path):
    guest = tmp_path / "guest"
    guest.mkdir()
    for name in ("Dockerfile", "fc-init-stub", "fc-guest-agent"):
        (guest / name).write_text(f"{name} v1\n")
    one = golden_refresh.session_layer("1" * 64, str(guest))
    (guest / "fc-guest-agent").write_text("fc-guest-agent v2\n")          # on the drive
    assert golden_refresh.session_layer("1" * 64, str(guest)) == one
    assert golden_refresh.session_layer("2" * 64, str(guest)) != one     # new base images
    (guest / "fc-init-stub").write_text("fc-init-stub v2\n")
    assert golden_refresh.session_layer("1" * 64, str(guest)) != one


def test_an_old_golden_goes_once_no_clone_depends_on_it(host):
    refresh, pool, recipes, _builds, _base = host
    old = refresh.refresh([ORG_A])["workspaces"][f"{ORG_A}/dev"]["golden"]
    pool.clones[f"{GOLDEN_ROOT}/{old}@base"] = "data/fc/session/run/fcs-7/root"
    recipes[ORG_A] = [("dev", RECIPE + "RUN echo v2\n")]
    refresh.refresh([ORG_A])
    assert f"{GOLDEN_ROOT}/{old}@base" in pool.order
    pool.clones.pop(f"{GOLDEN_ROOT}/{old}@base")                        # the VM stopped
    refresh.refresh([ORG_A])
    assert f"{GOLDEN_ROOT}/{old}@base" not in pool.order
    assert len([s for s in pool.order if f"/{ORG_A}/dev-" in s]) == 1


def test_a_failed_build_leaves_the_old_golden_in_use_and_is_not_retried(host):
    refresh, pool, recipes, builds, base = host
    old = refresh.refresh([ORG_A])["workspaces"][f"{ORG_A}/dev"]["golden"]
    recipes[ORG_A] = [("dev", RECIPE + "RUN false\n")]
    base["fail_build"] = True
    state = refresh.refresh([ORG_A])
    row = state["workspaces"][f"{ORG_A}/dev"]
    assert row["golden"] == old and row["log_tail"] == "ERROR: step 3/5 failed"
    assert current_golden(pool, ORG_A, "dev") == old
    refresh.refresh([ORG_A])
    assert len(builds) == 2                                             # not retried
    assert json.loads((refresh.state_dir and open(f"{refresh.state_dir}/golden.json").read())
                      )["workspaces"][f"{ORG_A}/dev"]["error"] == "the build exited 1"


def test_two_organizations_same_named_workspaces_coexist(host):
    refresh, pool, recipes, _builds, _base = host
    recipes[ORG_B] = [("dev", RECIPE + "# org b\n")]
    state = refresh.refresh([ORG_A, ORG_B])
    a, b = (state["workspaces"][f"{g}/dev"]["golden"] for g in (ORG_A, ORG_B))
    assert a.startswith(f"{ORG_A}/dev-") and b.startswith(f"{ORG_B}/dev-")
    assert current_golden(pool, ORG_A, "dev") == a and current_golden(pool, ORG_B, "dev") == b


def test_a_failed_base_build_builds_no_golden_and_is_reported(host):
    refresh, _pool, _recipes, builds, base = host
    base["answer"] = {"ok": False, "error": "the base images did not build", "log_tail": "boom"}
    state = refresh.refresh([ORG_A])
    assert state["phase"] == "failed" and state["base"]["log_tail"] == "boom" and builds == []


def test_a_start_clones_the_newest_version_else_the_image_named_golden(tmp_path):
    from tools.fleet.hostsvc import session_api
    from tools.fleet.hostsvc.tests.test_session_api import FakeLife, capacity_for

    pool = Pool()
    life = FakeLife()
    life.run = pool
    service = session_api.SessionService(life, host_machine_pub="ab" * 32, state_dir=str(tmp_path),
                                         capacity=capacity_for(tmp_path))
    grant = {"org": ORG_A, "image": "acme/dev"}
    assert service.golden(grant) == "dev"                               # no version yet
    pool.make(f"{GOLDEN_ROOT}/{ORG_A}/dev-{'1' * 12}")
    pool.make(f"{GOLDEN_ROOT}/{ORG_A}/dev-{'2' * 12}")
    pool.make(f"{GOLDEN_ROOT}/{ORG_B}/dev-{'3' * 12}")
    assert service.golden(grant) == f"{ORG_A}/dev-{'2' * 12}"


def test_arrivals_refresh_the_organizations_holding_the_row_one_pass_at_a_time():
    """OnArrival: only provision rows (or a gap) start a pass, for the served
    organizations holding the key; arrivals during a pass join the next."""
    from types import SimpleNamespace as Address

    passes, spawned = [], []

    class Refresh:
        def refresh(self, orgs):
            passes.append(orgs)
            return {"phase": "done", "carried": []}

    on = golden_refresh.OnArrival(Refresh(), lambda: [ORG_A, ORG_B],
                                  holds=lambda g, key: (g, key) == (ORG_B, "dev"),
                                  spawn=spawned.append)
    row = Address(set_id=golden_refresh.PROVISION_SET_ID, key="dev")
    on([Address(set_id="autonomy.other", key="dev")])
    on([Address(set_id=golden_refresh.PROVISION_SET_ID, key="gone")])   # a removed row
    assert spawned == []
    on([row])
    on([], gap=True)                                                    # while the first pass waits
    assert len(spawned) == 1
    spawned[0]()
    assert passes == [[ORG_A, ORG_B]]
    on([row])
    assert len(spawned) == 2


def test_carried_organizations_get_another_pass_without_a_new_arrival():
    from types import SimpleNamespace as Address

    passes, answers = [], [{"carried": [ORG_A]}, {"carried": []}]

    class Refresh:
        def refresh(self, orgs):
            passes.append(orgs)
            return answers.pop(0)

    on = golden_refresh.OnArrival(Refresh(), lambda: [ORG_A, ORG_B], holds=lambda g, k: True,
                                  spawn=lambda fn: fn())
    on([Address(set_id=golden_refresh.PROVISION_SET_ID, key="dev")])
    assert passes == [[ORG_A, ORG_B], [ORG_A]]


def test_each_organization_gets_one_build_per_pass_and_the_rest_is_carried(host):
    """One organization's changing recipes cannot keep another's stale."""
    refresh, pool, recipes, builds, _base = host
    recipes[ORG_A] = [("api", RECIPE + "# api\n"), ("dev", RECIPE)]
    recipes[ORG_B] = [("dev", RECIPE + "# org b\n")]
    first = refresh.refresh([ORG_A, ORG_B])
    assert [b[0].split("-")[0] for b in builds] == [f"{ORG_A}/api", f"{ORG_B}/dev"]
    assert first["carried"] == [ORG_A] and first["orgs"][ORG_A]["carried"] == ["dev"]
    assert current_golden(pool, ORG_A, "dev") is None
    second = refresh.refresh(first["carried"])
    assert second["carried"] == [] and current_golden(pool, ORG_A, "dev") is not None
    assert len(builds) == 3


def test_one_organizations_failure_is_recorded_and_the_others_build(host):
    refresh, pool, recipes, _builds, _base = host
    recipes[ORG_B] = [("dev", RECIPE + "# org b\n")]
    real = refresh.recipes

    def recipes_of(genesis):
        if genesis == ORG_A:
            raise OSError("the organization's store is unreadable")
        return real(genesis)

    refresh.recipes = recipes_of
    state = refresh.refresh([ORG_A, ORG_B])
    assert state["phase"] == "done"
    assert state["orgs"][ORG_A]["error"] == "OSError: the organization's store is unreadable"
    assert current_golden(pool, ORG_B, "dev") is not None and "error" not in state["orgs"][ORG_B]


class HostCommands:
    """The host as image_builder's runner sees it: docker and build.sh, then
    fc-golden-builder."""

    def __init__(self):
        self.calls, self.built, self.fail = [], False, False

    def __call__(self, argv, *, cwd=None, capture_output=True, text=True, timeout=None):
        from agents import image_builder

        self.calls.append((list(argv), cwd))
        if argv[:3] == ["docker", "image", "inspect"]:
            return subprocess.CompletedProcess(argv, 0 if self.built else 1,
                                               "sha256:" + "1" * 64, "")
        if list(argv) == image_builder.BASE_BUILD_COMMAND:
            self.built = not self.fail
            return subprocess.CompletedProcess(argv, 1 if self.fail else 0, "",
                                               "apt failed" if self.fail else "")
        if list(argv) == [golden_refresh.BUILDER]:
            return subprocess.CompletedProcess(
                argv, 0, "bases: " + "5" * 64 + "\n"
                "golden: data/fc/golden/session-builder-abc123abc123@base\n", "")
        raise AssertionError(argv)


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """A host checkout holding the base inputs, and a machine store of its own."""
    from agents import image_builder

    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "fleet" / "orgs"))
    root = tmp_path / "checkout"
    for rel in image_builder.BASE_INPUTS:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(f"{rel} v1\n")
    guest = tmp_path / "guest"                                # the installed guest tree
    guest.mkdir()
    for name in golden_refresh.SESSION_LAYER_FILES:
        (guest / name).write_text(f"{name} v1\n")
    monkeypatch.setattr(golden_refresh, "GUEST_DIR", str(guest))
    return root


def test_the_base_phase_is_image_builders_on_the_host_then_the_builder(checkout, tmp_path):
    from agents import image_builder

    host = HostCommands()
    refresh = GoldenRefresh(Life(Pool()), state_dir=str(tmp_path / "state"), host=host,
                            checkout=str(checkout))
    assert refresh._run_base() == {"ok": True, "builder": "session-builder-abc123abc123",
                                   "layer": golden_refresh.session_layer("5" * 64)}
    assert (image_builder.BASE_BUILD_COMMAND, str(checkout)) in host.calls  # in the checkout
    record = image_builder._base_row()                                     # the machine store's
    assert record["content_hash"] == image_builder.base_inputs_hash(checkout) and record["digest"]
    host.calls.clear()
    refresh._run_base()
    assert (image_builder.BASE_BUILD_COMMAND, str(checkout)) not in host.calls


def test_a_failed_base_build_is_reported_and_not_retried(checkout, tmp_path):
    from agents import image_builder

    host = HostCommands()
    host.fail = True
    refresh = GoldenRefresh(Life(Pool()), state_dir=str(tmp_path / "state"), host=host,
                            checkout=str(checkout))
    out = refresh._run_base()
    assert out["ok"] is False and "apt failed" in out["log_tail"]
    host.calls.clear()
    assert refresh._run_base()["ok"] is False
    # Not retried; it only looks whether somebody else built them meanwhile.
    assert [c[:3] for c, _ in host.calls] == [["docker", "image", "inspect"]]


def test_the_builders_name_is_read_whether_it_was_built_or_found():
    assert golden_refresh.builder_name("exists: data/fc/golden/session-builder-0123456789ab@base\n") \
        == "session-builder-0123456789ab"
    assert golden_refresh.builder_name("no golden here") is None
