"""agents.image_builder — the Settings-driven workspace image builder.

Contract under test: the image name is f(org, key) and nothing else;
builds are content-hash gated against the machine-homed status row; a
disk Dockerfile beside a provision row is a loud collision, never a
silent precedence; and every outcome writes exactly one of digest/error.
"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from agents import image_builder, workspace_settings
from tools.graph import schemas
from tools.graph.schemas.session_base_image_build import SessionBaseImageBuildV1
from tools.graph.schemas.workspace_image_build import WorkspaceImageBuildV1

SHA_OF = lambda text: __import__("hashlib").sha256(text.encode()).hexdigest()
#: The id FakeDocker gives an image it was told nothing about.
BASE_FEED = "sha256:feed"


class FakeDocker:
    """Records docker invocations; scripted to fail builds on demand. Each
    image reference has an id (``ids``, default ``sha256:feed``); a base
    build gives the four base images new ids, as a changed build does."""

    def __init__(self, fail_build: bool = False, image_missing: bool = False):
        self.calls: list[list[str]] = []
        self.fail_build = fail_build
        #: Workspace images (``<org>/<id>``) absent.
        self.image_missing = image_missing
        self.ids: dict[str, str] = {}
        self.missing: set[str] = set()
        self.fail_base = False
        self.base_builds = 0
        self.needs_gb = 0
        self.built_from: dict[str, str] = {}
        self.sizes: dict[str, int] = {}
        self.build_help = "  -m, --memory bytes   Memory limit"

    def __call__(self, cmd, capture_output, text, timeout=None, cwd=None):
        if cmd[1:] == ["build", "--help"]:
            return SimpleNamespace(returncode=0, stdout=self.build_help, stderr="")
        self.calls.append(cmd)
        if cmd[:3] == image_builder.BASE_BUILD_COMMAND:
            if self.fail_base:
                return SimpleNamespace(returncode=1, stdout="", stderr="apt failed")
            self.base_builds += 1
            for name in image_builder.BASE_IMAGES:
                self.ids[name] = f"sha256:{name}-{self.base_builds}"
                self.missing.discard(name)
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if cmd[1] == "build" and self.needs_gb > next(
                (int(a[9:-1]) for a in cmd if a.startswith("--memory=")), 1000):
            return SimpleNamespace(returncode=137, stdout="Step 2/2 : RUN lake build\n",
                                   stderr="The command returned a non-zero code: 137")
        if cmd[1] == "build" and self.fail_build:
            return SimpleNamespace(returncode=1, stdout="Step 3/9 : RUN git clone x\nfatal: unable to access x\n",
                                   stderr="pull access denied")
        if cmd[1] == "image":
            refs = cmd[5:]
            if any(r in self.missing or (self.image_missing and "/" in r) for r in refs):
                return SimpleNamespace(returncode=1, stdout="",
                                       stderr="No such image")
            if cmd[4] == "{{.Size}}" and self.sizes:
                return SimpleNamespace(returncode=0, stderr="", stdout="".join(
                    f"{self.sizes.get(r, 0)}\n" for r in refs))
            if image_builder.BUILT_FROM in cmd[4]:
                return SimpleNamespace(returncode=0, stderr="", stdout="".join(
                    self.built_from.get(r, "") + "\n" for r in refs))
            out = "".join(self.ids.get(r, "sha256:feed") + "\n" for r in refs)
            return SimpleNamespace(returncode=0, stdout=out, stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")


@pytest.fixture
def stores(monkeypatch):
    """In-memory provision rows + status rows standing in for ops."""
    state = SimpleNamespace(provision={}, status={}, base={})

    state.workspace = {}

    def read_set_key(set_id, key, *, org, peers):
        assert peers == []
        if set_id == workspace_settings.PROVISION_SET_ID:
            payload = state.provision.get((org, key))
        elif set_id == "autonomy.workspace":
            payload = state.workspace.get((org, key))
        elif set_id == image_builder.BASE_BUILD_SET_ID:
            assert org == "machine", "the base row lives in the machine store"
            payload = state.base.get(key)
        else:
            assert set_id == image_builder.IMAGE_BUILD_SET_ID
            assert org == "machine", "status rows live in the machine store"
            payload = state.status.get(key)
        return {"key": key, "payload": payload} if payload else None

    def upsert_by_key(set_id, revision, key, payload, *, org):
        assert org == "machine"
        # As the store does: a row its schema doesn't know is refused.
        schemas.validate_payload(set_id, revision, payload)
        if set_id == image_builder.BASE_BUILD_SET_ID:
            state.base[key] = payload
            return "id-" + key
        assert set_id == image_builder.IMAGE_BUILD_SET_ID
        state.status[key] = payload
        return "id-" + key

    for mod in (workspace_settings.ops, image_builder.ops):
        monkeypatch.setattr(mod, "read_set_key", read_set_key)
    monkeypatch.setattr(image_builder.ops, "upsert_by_key", upsert_by_key)
    # Every recipe is the person's own; whose it is, is asked of real stores
    # in test_image_builder_whose_recipe.py.
    monkeypatch.setattr(image_builder, "not_by_itself", lambda org, workspace_id, dockerfile: state.foreign.get(workspace_id))
    monkeypatch.setattr(image_builder, "_left", {})
    state.foreign = {}
    return state


@pytest.fixture(autouse=True)
def machine(monkeypatch):
    """A machine with room, on which no tests run: ``leases`` and ``disk``
    (total and free GB) are the test's to change."""
    from tools.graph.schemas.agent_test_capacity import LEASE_SET_ID

    state = SimpleNamespace(leases=[], disk=(1000, 900), slept=[])
    real = image_builder.ops.read_set

    def read_set(set_id, **kwargs):
        if set_id == LEASE_SET_ID:
            assert kwargs == {"org": "machine", "peers": []}
            return SimpleNamespace(members=[SimpleNamespace(payload=p) for p in state.leases])
        return real(set_id, **kwargs)

    monkeypatch.setattr(image_builder.ops, "read_set", read_set)
    monkeypatch.setattr(image_builder, "_disk",
                        lambda runner: tuple(n * image_builder._GIB for n in state.disk))
    monkeypatch.setattr(image_builder.time, "sleep", state.slept.append)
    monkeypatch.setattr(image_builder, "half_memory_gb", lambda: 23)
    return state


def test_image_name_is_org_slash_workspace():
    assert image_builder.derive_image_name("anchore", "widgets-ng") \
        == "anchore/widgets-ng"


def test_no_dockerfile_is_a_non_event(stores, tmp_path):
    stores.provision[("autonomy", "dev")] = {"startup_script": "echo hi"}
    assert image_builder.build_workspace(
        "autonomy", "dev", repo_root=tmp_path) is None


def test_build_success_writes_digest_row(stores, tmp_path):
    stores.provision[("anchore", "widgets-ng")] = {"dockerfile": "FROM a"}
    docker = FakeDocker()
    result = image_builder.build_workspace(
        "anchore", "widgets-ng", repo_root=tmp_path, runner=docker)
    assert result.action == "built"
    assert result.image == "anchore/widgets-ng"
    build_cmd = next(c for c in docker.calls if c[1] == "build")
    assert build_cmd[:2] == ["docker", "build"]
    assert "anchore/widgets-ng" in build_cmd
    row = stores.status["anchore:widgets-ng"]
    assert row["digest"] == "sha256:feed"
    assert row["content_hash"] == SHA_OF("FROM a")
    assert "error" not in row


def test_unchanged_recipe_and_base_skip_the_build(stores, tmp_path):
    stores.provision[("anchore", "ng")] = {"dockerfile": "FROM a"}
    stores.status["anchore:ng"] = {
        "content_hash": SHA_OF("FROM a"), "digest": "sha256:old",
        "built_at": "x", "base": BASE_FEED,
    }
    docker = FakeDocker()
    result = image_builder.build_workspace(
        "anchore", "ng", repo_root=tmp_path, runner=docker)
    assert result.action == "skipped"
    assert [c[1] for c in docker.calls] == ["image"]     # the base inspect only


def test_force_rebuilds_unchanged(stores, tmp_path):
    stores.provision[("anchore", "ng")] = {"dockerfile": "FROM a"}
    stores.status["anchore:ng"] = {
        "content_hash": SHA_OF("FROM a"), "digest": "sha256:old",
        "built_at": "x",
    }
    result = image_builder.build_workspace(
        "anchore", "ng", repo_root=tmp_path, force=True, runner=FakeDocker())
    assert result.action == "built"


def test_failed_build_writes_error_row(stores, tmp_path):
    stores.provision[("anchore", "ng")] = {"dockerfile": "FROM nope"}
    result = image_builder.build_workspace(
        "anchore", "ng", repo_root=tmp_path, runner=FakeDocker(fail_build=True))
    assert result.action == "failed"
    row = stores.status["anchore:ng"]
    assert "pull access denied" in row["error"]
    assert "digest" not in row


def test_a_failed_build_removes_its_containers_and_records_the_steps_output(stores, tmp_path):
    stores.provision[("anchore", "ng")] = {"dockerfile": "FROM nope"}
    docker = FakeDocker(fail_build=True)
    image_builder.build_workspace("anchore", "ng", repo_root=tmp_path, runner=docker)
    build = [c for c in docker.calls if c[1] == "build"][0]
    assert "--force-rm" in build
    assert build[build.index("--ulimit") + 1] == image_builder.BUILD_NOFILE
    error = stores.status["anchore:ng"]["error"]
    assert "fatal: unable to access x" in error and "pull access denied" in error


def test_a_failed_build_is_not_retried_until_its_recipe_or_base_changes(stores, tmp_path):
    stores.provision[("anchore", "ng")] = {"dockerfile": "FROM nope"}
    docker = FakeDocker(fail_build=True)
    assert image_builder.build_workspace(
        "anchore", "ng", repo_root=tmp_path, runner=docker).action == "failed"
    again = image_builder.build_workspace("anchore", "ng", repo_root=tmp_path, runner=docker)
    assert again.action == "skipped"
    assert len([c for c in docker.calls if c[1] == "build"]) == 1
    docker.ids["nope"] = "sha256:newbase"            # the base changed
    assert image_builder.build_workspace(
        "anchore", "ng", repo_root=tmp_path, runner=docker).action == "failed"
    stores.provision[("anchore", "ng")] = {"dockerfile": "FROM nope\nRUN true"}
    assert image_builder.build_workspace(
        "anchore", "ng", repo_root=tmp_path, runner=docker).action == "failed"
    assert image_builder.build_workspace(
        "anchore", "ng", repo_root=tmp_path, force=True, runner=docker).action == "failed"
    assert len([c for c in docker.calls if c[1] == "build"]) == 4


def test_a_failed_build_is_retried_once_when_the_build_flags_change(stores, tmp_path, monkeypatch):
    stores.provision[("anchore", "ng")] = {"dockerfile": "FROM nope"}
    docker = FakeDocker(fail_build=True)
    image_builder.build_workspace("anchore", "ng", repo_root=tmp_path, runner=docker)
    monkeypatch.setattr(image_builder, "BUILD_NOFILE", "nofile=2:2")
    assert image_builder.build_workspace(
        "anchore", "ng", repo_root=tmp_path, runner=docker).action == "failed"
    assert image_builder.build_workspace(
        "anchore", "ng", repo_root=tmp_path, runner=docker).action == "skipped"
    assert len([c for c in docker.calls if c[1] == "build"]) == 2


def test_disk_collision_fails_loudly_without_building(stores, tmp_path):
    stores.provision[("anchore", "ng")] = {"dockerfile": "FROM a"}
    disk = tmp_path / "agents" / "projects" / "ng"
    disk.mkdir(parents=True)
    (disk / "Dockerfile").write_text("FROM disk")
    docker = FakeDocker()
    result = image_builder.build_workspace(
        "anchore", "ng", repo_root=tmp_path, runner=docker)
    assert result.action == "collision"
    assert docker.calls == []
    assert "move-then-delete" in stores.status["anchore:ng"]["error"]


def test_personal_dockerfile_shadows_org(stores, tmp_path):
    stores.provision[("anchore", "ng")] = {"dockerfile": "FROM org"}
    stores.provision[("personal", "ng")] = {"dockerfile": "FROM mine"}
    result = image_builder.build_workspace(
        "anchore", "ng", repo_root=tmp_path, runner=FakeDocker())
    assert stores.status["anchore:ng"]["content_hash"] == SHA_OF("FROM mine")
    assert result.action == "built"


def test_built_result_reports_workspace_image_drift(stores, tmp_path):
    stores.provision[("anchore", "ng")] = {"dockerfile": "FROM a"}
    stores.workspace[("anchore", "ng")] = {"image": "autonomy-session-dind"}
    result = image_builder.build_workspace(
        "anchore", "ng", repo_root=tmp_path, runner=FakeDocker())
    assert "DRIFT" in result.detail
    assert "autonomy-session-dind" in result.detail


def test_staleness_none_without_dockerfile(stores):
    stores.provision[("autonomy", "dev")] = {"startup_script": "echo hi"}
    assert image_builder.image_staleness(
        "autonomy", "dev", runner=FakeDocker()) is None


def test_staleness_current_image_is_none(stores):
    stores.provision[("anchore", "ng")] = {"dockerfile": "FROM a"}
    stores.status["anchore:ng"] = {
        "content_hash": SHA_OF("FROM a"), "digest": "sha256:feed",
        "built_at": "x", "base": BASE_FEED,
    }
    assert image_builder.image_staleness(
        "anchore", "ng", runner=FakeDocker()) is None


def test_staleness_reports_changed_dockerfile(stores):
    stores.provision[("anchore", "ng")] = {"dockerfile": "FROM b"}
    stores.status["anchore:ng"] = {
        "content_hash": SHA_OF("FROM a"), "digest": "sha256:feed",
        "built_at": "x",
    }
    assert "changed" in image_builder.image_staleness(
        "anchore", "ng", runner=FakeDocker())


def test_staleness_reports_never_built(stores):
    stores.provision[("anchore", "ng")] = {"dockerfile": "FROM a"}
    assert "changed" in image_builder.image_staleness(
        "anchore", "ng", runner=FakeDocker())


def test_staleness_reports_absent_image(stores):
    stores.provision[("anchore", "ng")] = {"dockerfile": "FROM a"}
    stores.status["anchore:ng"] = {
        "content_hash": SHA_OF("FROM a"), "digest": "sha256:feed",
        "built_at": "x", "base": BASE_FEED,
    }
    docker = FakeDocker(image_missing=True)
    assert "absent" in image_builder.image_staleness("anchore", "ng", runner=docker)


def test_sweep_covers_every_org_row(stores, tmp_path, monkeypatch):
    stores.provision[("autonomy", "a")] = {"dockerfile": "FROM x"}
    stores.provision[("anchore", "b")] = {"dockerfile": "FROM y"}
    stores.provision[("anchore", "c")] = {"startup_script": "no image"}

    def read_set(set_id, *, org, peers):
        assert peers == []
        members = [SimpleNamespace(key=key)
                   for (o, key) in stores.provision if o == org]
        return SimpleNamespace(members=members)

    monkeypatch.setattr(image_builder.ops, "read_set", read_set)
    monkeypatch.setattr(image_builder.cross_org, "list_org_slugs",
                        lambda: ["autonomy", "anchore"])
    results = image_builder.sweep(repo_root=tmp_path, runner=FakeDocker())
    assert sorted(r.image for r in results) == ["anchore/b", "autonomy/a"]


def test_what_is_not_built_by_itself_is_built_at_a_start(orgs, tmp_path, caplog):
    caplog.set_level("INFO")
    orgs.provision.update({("autonomy", "mine"): {"dockerfile": "FROM x"}, ("autonomy", "theirs"): {"dockerfile": "FROM y"},
                           ("autonomy", "none"): {"startup_script": "#!/bin/sh"}})
    orgs.foreign.update(theirs="its recipe is another member's", none="its recipe is another member's")
    docker = FakeDocker()
    for _ in range(3):
        results = {r.workspace_id: r for r in image_builder.sweep(repo_root=tmp_path, runner=docker)}
    assert set(results) == {"mine", "theirs"} and results["theirs"].action == "skipped"
    assert not results["theirs"].tried and "another member's" in results["theirs"].detail
    built = lambda: [c[c.index("-t") + 1] for c in docker.calls if c[1] == "build"]  # noqa: E731
    assert built() == ["autonomy/mine"]
    assert orgs.status.keys() == {"autonomy:mine"}                   # nothing is written of the other
    assert sum("theirs is built when somebody starts it" in r.getMessage() for r in caplog.records) == 1
    assert image_builder.image_staleness("autonomy", "theirs", runner=docker)
    assert image_builder.build_workspace("autonomy", "theirs", repo_root=tmp_path, runner=docker, starting=True).action == "built"
    assert built() == ["autonomy/mine", "autonomy/theirs"]
    orgs.provision[("autonomy", "theirs")] = {"dockerfile": "FROM z"}   # changed since: again only at a start
    image_builder.sweep(repo_root=tmp_path, runner=docker, force=True)
    assert built().count("autonomy/theirs") == 1


# ── the base images (auto-eamj8) ──────────────────────────────────────────

REPO = image_builder.Path(image_builder.__file__).resolve().parent.parent


@pytest.fixture
def repo(tmp_path):
    """A checkout holding the base inputs."""
    for rel in image_builder.BASE_INPUTS:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(f"{rel}\nARG CLAUDE_VERSION=2.1.300\n")
    return tmp_path


def test_the_base_inputs_are_what_build_sh_builds_from():
    import re

    script = (REPO / "agents" / "build.sh").read_text()
    copied = set(re.findall(r'^cp "\$SCRIPT_DIR/([^"]+)" context/', script, re.M))
    dockerfiles = set(re.findall(r'-f "\$SCRIPT_DIR/([^"]+)"', script))
    hashed = re.search(r'^    for file in (.+) "\$@"; do$', script, re.M).group(1).split()
    assert {f"agents/{n}" for n in set(hashed) | dockerfiles} == set(image_builder.BASE_INPUTS)
    from agents.session_launcher import SESSION_RUNTIME_SCRIPTS

    assert copied - set(hashed) == SESSION_RUNTIME_SCRIPTS.keys()
    tags = set(re.findall(r"-t (autonomy-[a-z-]+)", script))
    assert tags == set(image_builder.BASE_IMAGES)


def test_a_machine_never_built_here_builds_its_base_with_build_sh(stores, repo):
    docker = FakeDocker()
    result = image_builder.build_base(repo, runner=docker)
    assert result.action == "built"
    assert image_builder.BASE_BUILD_COMMAND in docker.calls
    row = stores.base["default"]
    assert row["content_hash"] == image_builder.base_inputs_hash(repo)
    assert row["digest"] == image_builder.base_identity(runner=docker) and "error" not in row


def test_unchanged_base_inputs_rebuild_nothing(stores, repo):
    docker = FakeDocker()
    image_builder.build_base(repo, runner=docker)
    docker.calls.clear()
    assert image_builder.build_base(repo, runner=docker).action == "skipped"
    assert image_builder.BASE_BUILD_COMMAND not in [c[:3] for c in docker.calls]


def test_a_pin_change_rebuilds_the_base(stores, repo):
    docker = FakeDocker()
    image_builder.build_base(repo, runner=docker)
    (repo / "agents/Dockerfile").write_text("ARG CLAUDE_VERSION=2.1.325\n")
    assert "base Dockerfiles changed" in image_builder.base_staleness(repo, runner=docker)
    docker.calls.clear()
    assert image_builder.build_base(repo, runner=docker).action == "built"
    assert image_builder.BASE_BUILD_COMMAND in docker.calls


def test_an_absent_base_image_rebuilds_the_base(stores, repo):
    """A new machine has none."""
    docker = FakeDocker()
    image_builder.build_base(repo, runner=docker)
    docker.missing.add("autonomy-session-dind")
    assert "absent" in image_builder.base_staleness(repo, runner=docker)
    assert image_builder.build_base(repo, runner=docker).action == "built"


def test_a_change_of_its_inputs_is_built_at_once_after_a_failure(stores, repo):
    docker = FakeDocker()
    docker.fail_base = True
    result = image_builder.build_base(repo, runner=docker)
    assert result.action == "failed" and "apt failed" in result.detail
    assert "apt failed" in stores.base["default"]["error"]
    assert "digest" not in stores.base["default"]
    # Every later refresh of the same inputs within the day: failed, and no build.
    docker.fail_base = False
    docker.calls.clear()
    again = image_builder.build_base(repo, runner=docker)
    assert again.action == "failed" and "tried again at" in again.detail
    assert image_builder.BASE_BUILD_COMMAND not in [c[:3] for c in docker.calls]
    # A change of its inputs (the fix) is built.
    (repo / "agents/Dockerfile").write_text("fixed\n")
    assert image_builder.build_base(repo, runner=docker).action == "built"


def test_the_base_row_schema_accepts_what_build_base_writes(stores, repo):
    from tools.graph.schemas.session_base_image_build import SessionBaseImageBuildV1

    docker = FakeDocker()
    image_builder.build_base(repo, runner=docker)
    SessionBaseImageBuildV1.validate(stores.base["default"])
    docker.fail_base = True
    (repo / "agents/Dockerfile").write_text("changed")
    image_builder.build_base(repo, runner=docker)
    SessionBaseImageBuildV1.validate(stores.base["default"])


# ── a workspace image on its FROM image (auto-mun9m) ──────────────────────

@pytest.mark.parametrize("dockerfile, ref", [
    ("FROM autonomy-session-platform\nRUN pip install Pillow\n", "autonomy-session-platform"),
    ("# x\nFROM --platform=linux/amd64 ubuntu:24.04 AS build\nRUN make\n"
     "FROM autonomy-session-dind\nCOPY --from=build /x /x\n", "autonomy-session-dind"),
    ("FROM autonomy-session AS base\nFROM base\nRUN true\n", "autonomy-session"),
    ("from autonomy-session\n", "autonomy-session"),
    ("ARG BASE=autonomy-session\nFROM ${BASE}\n", None),
    ("FROM scratch\n", None),
    ("RUN true\n", None),
])
def test_the_from_image_is_the_final_stages(dockerfile, ref):
    assert image_builder.from_image(dockerfile) == ref


def test_a_workspace_build_records_its_from_images_id(stores, tmp_path):
    stores.provision[("anchore", "ng")] = {"dockerfile": "FROM autonomy-session"}
    docker = FakeDocker()
    docker.ids["autonomy-session"] = "sha256:s1"
    image_builder.build_workspace("anchore", "ng", repo_root=tmp_path, runner=docker)
    assert stores.status["anchore:ng"]["base"] == "sha256:s1"


def test_an_unchanged_dockerfile_on_a_changed_base_is_stale_and_rebuilt(stores, tmp_path):
    """auto-mun9m's acceptance: SJC-2's autonomy/autonomy-codex, FROM the
    platform image, rebuilt by the next sweep after the base was, without
    --force; skipped while both are unchanged."""
    stores.provision[("autonomy", "autonomy-codex")] = {
        "dockerfile": "FROM autonomy-session-platform\nRUN pip install Pillow\n"}
    docker = FakeDocker()
    docker.ids["autonomy-session-platform"] = "sha256:codex-0.147.0"
    image_builder.build_workspace("autonomy", "autonomy-codex", repo_root=tmp_path, runner=docker)
    docker.calls.clear()
    assert image_builder.build_workspace(
        "autonomy", "autonomy-codex", repo_root=tmp_path, runner=docker).action == "skipped"
    assert not any(c[1] == "build" for c in docker.calls)
    assert image_builder.image_staleness("autonomy", "autonomy-codex", runner=docker) is None

    docker.ids["autonomy-session-platform"] = "sha256:codex-0.155.1"   # build.sh rebuilt it
    assert "base image changed" in image_builder.image_staleness(
        "autonomy", "autonomy-codex", runner=docker)
    result = image_builder.build_workspace(
        "autonomy", "autonomy-codex", repo_root=tmp_path, runner=docker)
    assert result.action == "built" and any(c[1] == "build" for c in docker.calls)
    assert stores.status["autonomy:autonomy-codex"]["base"] == "sha256:codex-0.155.1"


def test_only_the_workspaces_on_a_changed_base_rebuild(orgs, tmp_path):
    orgs.provision[("autonomy", "plat")] = {"dockerfile": "FROM autonomy-session-platform"}
    orgs.provision[("autonomy", "dind")] = {"dockerfile": "FROM autonomy-session-dind"}
    docker = FakeDocker()
    image_builder.sweep(repo_root=tmp_path, runner=docker)
    docker.ids["autonomy-session-dind"] = "sha256:dind-2"
    results = {r.workspace_id: r.action for r in image_builder.sweep(repo_root=tmp_path,
                                                                     runner=docker)}
    assert results == {"plat": "skipped", "dind": "built"}


def test_a_workspace_row_built_before_this_change_is_stale(stores):
    """A row with no base: the base it was built on is unknown here."""
    stores.provision[("anchore", "ng")] = {"dockerfile": "FROM a"}
    stores.status["anchore:ng"] = {"content_hash": SHA_OF("FROM a"),
                                   "digest": "sha256:feed", "built_at": "x"}
    assert "base image changed" in image_builder.image_staleness(
        "anchore", "ng", runner=FakeDocker())


@pytest.mark.parametrize("dockerfile", ["ARG B=x\nFROM ${B}\n", "FROM gone\n"])
def test_a_build_whose_from_image_id_cannot_be_read_fails(stores, tmp_path, dockerfile):
    stores.provision[("anchore", "ng")] = {"dockerfile": dockerfile}
    docker = FakeDocker()
    docker.missing.add("gone")
    result = image_builder.build_workspace("anchore", "ng", repo_root=tmp_path, runner=docker)
    assert result.action == "failed" and "could not be read" in result.detail
    row = stores.status["anchore:ng"]
    assert "could not be read" in row["error"] and "digest" not in row and "base" not in row


def test_the_workspace_row_schema_accepts_base(stores, tmp_path):
    from tools.graph.schemas.workspace_image_build import WorkspaceImageBuildV1

    stores.provision[("anchore", "ng")] = {"dockerfile": "FROM a"}
    image_builder.build_workspace("anchore", "ng", repo_root=tmp_path, runner=FakeDocker())
    WorkspaceImageBuildV1.validate(stores.status["anchore:ng"])


# ── refresh: the one entry point ──────────────────────────────────────────

@pytest.fixture
def orgs(stores, monkeypatch):
    def read_set(set_id, *, org, peers):
        return SimpleNamespace(members=[SimpleNamespace(key=key)
                                        for (o, key) in stores.provision if o == org])

    monkeypatch.setattr(image_builder.ops, "read_set", read_set)
    monkeypatch.setattr(image_builder.cross_org, "list_org_slugs", lambda: ["autonomy"])
    return stores


def test_refresh_after_a_pin_change_rebuilds_the_base_then_every_workspace(orgs, repo, tmp_path):
    orgs.provision[("autonomy", "a")] = {"dockerfile": "FROM autonomy-session"}
    orgs.provision[("autonomy", "b")] = {"dockerfile": "FROM autonomy-session-dind"}
    docker = FakeDocker()
    lock = tmp_path / "lock" / "refresh.lock"
    image_builder.refresh(repo_root=repo, runner=docker, lock_path=lock)     # first: everything
    (repo / "agents/Dockerfile").write_text("ARG CLAUDE_VERSION=2.1.325\n")
    docker.calls.clear()
    results = image_builder.refresh(repo_root=repo, runner=docker, lock_path=lock)
    assert [(r.workspace_id, r.action) for r in results] == [
        ("base", "built"), ("a", "built"), ("b", "built")]
    builds = [c for c in docker.calls if c[:3] == image_builder.BASE_BUILD_COMMAND or c[1] == "build"]
    assert builds[0][:3] == image_builder.BASE_BUILD_COMMAND and len(builds) == 3


def test_refresh_with_unchanged_inputs_builds_nothing(orgs, repo, tmp_path):
    orgs.provision[("autonomy", "a")] = {"dockerfile": "FROM autonomy-session"}
    docker = FakeDocker()
    lock = tmp_path / "refresh.lock"
    image_builder.refresh(repo_root=repo, runner=docker, lock_path=lock)
    docker.calls.clear()
    results = image_builder.refresh(repo_root=repo, runner=docker, lock_path=lock)
    assert [r.action for r in results] == ["skipped", "skipped"]
    assert [c for c in docker.calls if c[:3] == image_builder.BASE_BUILD_COMMAND or c[1] == "build"] == []


def test_refreshes_run_one_at_a_time(orgs, repo, tmp_path):
    import fcntl
    import threading

    lock = tmp_path / "refresh.lock"
    lock.write_text("")
    done = threading.Event()
    with open(lock, "a") as other:
        fcntl.flock(other, fcntl.LOCK_EX)                 # another process's refresh
        t = threading.Thread(target=lambda: (image_builder.refresh(
            repo_root=repo, runner=FakeDocker(), lock_path=lock), done.set()))
        t.start()
        assert not done.wait(0.3)
    assert done.wait(5)
    t.join()


@pytest.mark.parametrize("actions, rc", [
    (["built", "built", "skipped"], 0),
    (["skipped"], 0),
    (["built", "failed"], 2),
    (["skipped", "collision"], 2),
    (["failed", "skipped"], 1),
    (["waiting"], 1),
    (["built", "waiting"], 2),
])
def test_the_refresh_command_exits_by_what_failed(monkeypatch, capsys, actions, rc):
    """agents/auto-update-image.sh commits its pin bump on 0 and 2."""
    results = [image_builder.BuildResult("", "base", "base", actions[0])] + [
        image_builder.BuildResult("autonomy", f"w{i}", f"autonomy/w{i}", a)
        for i, a in enumerate(actions[1:])]
    monkeypatch.setattr(image_builder, "refresh", lambda *, repo_root: results)
    assert image_builder.main(["--refresh"]) == rc


def test_the_nightly_updater_builds_only_through_refresh():
    script = (REPO / "agents" / "auto-update-image.sh").read_text()
    code = "\n".join(l for l in script.splitlines() if not l.lstrip().startswith("#"))
    assert "python3 -m agents.image_builder --refresh" in code
    assert "build.sh" not in code and "--force" not in code


# ── a machine with no session images tries again (auto-4g2yv) ─────────────

ROOT = image_builder.BASE_IMAGES[0]


class Clock:
    """image_builder's clock, moved by hand."""

    def __init__(self, monkeypatch):
        import datetime as dt

        self.now_ = dt.datetime(2026, 12, 23, 8, 0, tzinfo=dt.timezone.utc)
        clock = self

        class Moved(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return clock.now_
        monkeypatch.setattr(image_builder, "datetime", Moved)

    def forward(self, seconds):
        self.now_ += image_builder.timedelta(seconds=seconds)


def _new_machine():
    docker = FakeDocker()
    docker.fail_base = True
    docker.missing.add(ROOT)
    return docker


def _builds(docker):
    return [c[:3] for c in docker.calls].count(image_builder.BASE_BUILD_COMMAND)


def test_a_new_machine_tries_after_one_five_and_fifteen_minutes_then_every_hour(stores, repo, monkeypatch):
    clock, docker = Clock(monkeypatch), _new_machine()
    image_builder.build_base(repo, runner=docker, again=True)
    assert _builds(docker) == 1
    for tries, wait in enumerate((60, 300, 900, 3600, 3600), start=1):
        assert stores.base["default"]["tries"] == tries
        clock.forward(wait - 1)
        assert "tried again at" in image_builder.build_base(repo, runner=docker).detail
        assert _builds(docker) == tries
        clock.forward(1)
        image_builder.build_base(repo, runner=docker)
        assert _builds(docker) == tries + 1
    # Somebody asks: a new series, at once.
    image_builder.build_base(repo, runner=docker, again=True)
    assert _builds(docker) == 7 and stores.base["default"]["tries"] == 1


def test_a_try_that_succeeds_ends_it(stores, repo, monkeypatch):
    clock, docker = Clock(monkeypatch), _new_machine()
    image_builder.build_base(repo, runner=docker)
    docker.fail_base = False
    clock.forward(60)
    original = docker.__call__

    def builds(*args, **kwargs):
        done = original(*args, **kwargs)
        if args[0][:3] == image_builder.BASE_BUILD_COMMAND:
            docker.missing.clear()
        return done
    assert image_builder.build_base(repo, runner=builds).action == "built"
    row = stores.base["default"]
    assert row["digest"] and not {"error", "tries", "next_try_at"} & set(row)


def test_with_older_images_there_it_is_tried_again_a_day_after_the_last_failure(stores, repo, monkeypatch):
    """auto-u9a6r: one failed download after an update kept a computer on the
    older images for good. A start of the dashboard is no reason to try."""
    clock, docker = Clock(monkeypatch), FakeDocker()
    docker.fail_base = True
    began = clock.now_.isoformat()
    image_builder.build_base(repo, runner=docker, again=True)
    day = image_builder.RENEWAL_RETRY_AFTER_S
    assert day == 24 * 3600
    for tries in (1, 2, 3):
        row = stores.base["default"]
        assert (row["tries"], row["failed_since"]) == (tries, began)
        clock.forward(day - 1)
        for again in (False, True):
            assert "tried again at" in image_builder.build_base(repo, runner=docker, again=again).detail
        assert _builds(docker) == tries
        clock.forward(1)
        image_builder.build_base(repo, runner=docker)
        assert _builds(docker) == tries + 1
    # Somebody asks: at once, and the day counts from there.
    clock.forward(60)
    image_builder.build_base(repo, runner=docker, again=True, asked=True)
    row = stores.base["default"]
    assert _builds(docker) == 5 and row["failed_since"] == began
    assert image_builder.next_base_try(row) == clock.now_ + image_builder.timedelta(seconds=day)
    # It succeeds: nothing is left of it.
    docker.fail_base = False
    clock.forward(day)
    assert image_builder.build_base(repo, runner=docker).action == "built"
    assert not {"error", "tries", "next_try_at", "failed_since"} & set(stores.base["default"])


FULL_PASS = {"expires_at": 9e12, "selector_count": 10 ** 6}


@pytest.mark.parametrize("asked", [True, False], ids=["asked", "due"])
@pytest.mark.parametrize("obstacle, says", [
    ({"disk": (1000, 5)}, "It waits for free disk space: 5 GB are free, and building needs"),
    ({"leases": [FULL_PASS]}, "It waits until the tests running on this computer are done."),
], ids=["disk", "tests"])
def test_a_renewals_try_that_has_to_wait_comes_when_the_way_is_clear(
        stores, repo, machine, monkeypatch, asked, obstacle, says):
    """Somebody's wish was gone with the look that had to wait."""
    clock, docker = Clock(monkeypatch), FakeDocker()
    docker.fail_base = True
    image_builder.build_base(repo, runner=docker)
    clock.forward(60 if asked else image_builder.RENEWAL_RETRY_AFTER_S)
    for name, value in obstacle.items():
        setattr(machine, name, value)
    look = dict(runner=docker, limited=True, background=True)
    waits = image_builder.build_base(repo, again=asked, asked=asked, **look)
    assert waits.action == "waiting" and image_builder.waits_for(waits.detail).startswith(says)
    clock.forward(300)
    assert image_builder.build_base(repo, **look).action == "waiting"
    assert _builds(docker) == 1 and stores.base["default"]["failed_since"]
    machine.disk, machine.leases = (1000, 900), []
    docker.fail_base = False
    clock.forward(300)
    assert image_builder.build_base(repo, **look).action == "built"


def test_a_newer_version_that_fails_too_keeps_since_when(stores, repo, monkeypatch):
    """Since then nothing newer could be prepared; that is what the page says."""
    clock, docker = Clock(monkeypatch), FakeDocker()
    docker.fail_base = True
    image_builder.build_base(repo, runner=docker)
    since = stores.base["default"]["failed_since"]
    clock.forward(3600)
    (repo / "agents/Dockerfile").write_text("a newer version\n")
    image_builder.build_base(repo, runner=docker)
    assert _builds(docker) == 2 and stores.base["default"]["failed_since"] == since
    assert stores.base["default"]["tries"] == 1


def test_when_the_older_images_go_the_new_machines_tries_begin(stores, repo, monkeypatch):
    clock, docker = Clock(monkeypatch), FakeDocker()
    docker.fail_base = True
    image_builder.build_base(repo, runner=docker)
    docker.missing.add(ROOT)
    clock.forward(5)
    image_builder.build_base(repo, runner=docker)
    row = stores.base["default"]
    assert _builds(docker) == 2 and row["tries"] == 1 and "failed_since" not in row
    assert image_builder.next_base_try(row) == clock.now_ + image_builder.timedelta(seconds=60)


def test_images_of_this_version_made_otherwise_end_a_renewals_tries(stores, repo, tmp_path, monkeypatch):
    docker = FakeDocker()
    docker.fail_base = True
    image_builder.build_base(repo, runner=docker)
    monkeypatch.setattr(image_builder, "built_elsewhere", lambda *a, **k: True)
    assert image_builder.build_base(repo, runner=docker).action == "skipped"
    assert stores.base["default"]["digest"] and "failed_since" not in stores.base["default"]


def test_the_page_is_told_of_a_renewal_that_goes_on_failing(stores, repo, tmp_path):
    docker, lock = FakeDocker(), tmp_path / "l" / "lock"
    docker.fail_base = True

    def state():
        return image_builder.base_state(repo, runner=docker, lock_path=lock)
    seen = []

    def building(*args, **kwargs):
        if args[0][:3] == image_builder.BASE_BUILD_COMMAND:
            seen.append(state())
        return docker(*args, **kwargs)
    assert state()["renewal"] is None
    image_builder.build_base(repo, runner=docker)
    row = stores.base["default"]
    assert state()["state"] == "ready", "sessions start on the older images"
    assert state()["renewal"] == {"failed_since": row["failed_since"], "reason": "Building them failed.",
                                  "next_try_at": row["next_try_at"], "trying": False}
    lock.parent.mkdir()
    image_builder.refresh(repo_root=repo, runner=building, lock_path=lock, asked=True)
    assert seen[0]["renewal"]["trying"] is True
    (repo / "agents/Dockerfile").write_text("a newer version\n")
    assert state()["renewal"] is None, "that one has not failed"


def test_an_old_record_of_a_failure_is_tried_again_at_a_start(stores, repo):
    """What a machine stuck since before this change holds."""
    docker = _new_machine()
    stores.base["default"] = {"content_hash": image_builder.base_inputs_hash(repo),
                              "built_at": "2026-12-23T07:40:46+00:00", "error": "boom"}
    assert image_builder.build_base(repo, runner=docker).action == "failed" and _builds(docker) == 0
    image_builder.build_base(repo, runner=docker, again=True)
    assert _builds(docker) == 1


def test_the_failed_row_is_accepted_by_its_schema(stores, repo):
    from tools.graph.schemas.session_base_image_build import SessionBaseImageBuildV1

    older = FakeDocker()
    older.fail_base = True
    for docker in (_new_machine(), older):
        stores.base.clear()
        image_builder.build_base(repo, runner=docker)
        assert stores.base["default"]["next_try_at"]
        assert ("failed_since" in stores.base["default"]) is (docker is older)
        SessionBaseImageBuildV1.validate(stores.base["default"])


def test_the_workspaces_wait_while_a_base_image_is_absent(stores, repo, tmp_path, monkeypatch):
    monkeypatch.setattr(image_builder, "sweep", lambda **_: pytest.fail("built on nothing"))
    results = image_builder.refresh(repo_root=repo, runner=_new_machine(), lock_path=tmp_path / "l" / "lock")
    assert [r.action for r in results] == ["failed"]


def test_what_the_page_is_told(stores, repo, tmp_path, monkeypatch):
    docker, lock = _new_machine(), tmp_path / "l" / "lock"

    def state():
        return image_builder.base_state(repo, runner=docker, lock_path=lock)
    assert state()["state"] == "building"  # nothing tried yet
    image_builder.refresh(repo_root=repo, runner=docker, lock_path=lock)
    failed = state()
    assert failed["state"] == "failed" and failed["next_try_at"] and failed["tries"] == 1
    assert "apt failed" in failed["error_end"] and failed["reason"] == image_builder.NOT_BUILT
    stores.base["default"]["error"] = "x" * 900 + "\nfailed commit on ref \"manifest\""
    assert state()["reason"] == image_builder.NOT_DOWNLOADED and len(state()["error_end"]) == 600

    seen = []

    def building(*args, **kwargs):
        if args[0][:3] == image_builder.BASE_BUILD_COMMAND:
            seen.append(state())
        return docker(*args, **kwargs)
    image_builder.refresh(repo_root=repo, runner=building, lock_path=lock, again=True)
    assert seen[0]["state"] == "building" and seen[0]["started_at"]
    docker.missing.clear()
    assert state() == {"state": "ready", "started_at": None, "step": None, "reason": None,
                       "error_end": None, "next_try_at": None, "tries": 0, "renewal": None}


def test_images_built_by_hand_meanwhile_end_the_tries(stores, repo, tmp_path, monkeypatch):
    """The record stayed due for ever, and the worker looked every second."""
    clock, docker = Clock(monkeypatch), _new_machine()
    image_builder.build_base(repo, runner=docker, again=True)
    docker.missing.clear()
    clock.forward(61)
    assert image_builder.build_base(repo, runner=docker).action == "failed" and _builds(docker) == 1
    row = stores.base["default"]
    assert "apt failed" in row["error"] and not {"tries", "next_try_at"} & set(row)
    assert image_builder.next_base_try(row) is None
    assert image_builder.base_state(repo, runner=docker, lock_path=tmp_path / "lock")["state"] == "ready"


def test_a_session_waits_only_for_the_image_it_needs():
    docker = FakeDocker()
    docker.missing.add("autonomy-session-dind")
    assert image_builder.absent_base("autonomy-session-dind", None, runner=docker) is True
    assert image_builder.absent_base("o/w", "FROM autonomy-session-dind", runner=docker) is True
    for image in ("autonomy-session", "autonomy-session-platform", "autonomy-host-terminal"):
        assert image_builder.absent_base(image, None, runner=docker) is False


def _busy(cmd, **_):
    return SimpleNamespace(returncode=1, stdout="", stderr="Cannot connect to the Docker daemon")


def _late(cmd, timeout=None, **_):
    import subprocess

    raise subprocess.TimeoutExpired(cmd, timeout)


@pytest.mark.parametrize("silent", [_busy, _late])
def test_a_docker_that_does_not_answer_refuses_no_session_and_begins_no_build(
        stores, repo, tmp_path, monkeypatch, silent):
    clock, docker, builds = Clock(monkeypatch), FakeDocker(), []

    def runner(cmd, **kwargs):
        if cmd[:3] == image_builder.BASE_BUILD_COMMAND:
            builds.append(cmd)
        return silent(cmd, **kwargs)
    assert image_builder.absent_base("autonomy-session-platform", None, runner=runner) is False
    # A machine in use, its images built.
    image_builder.build_base(repo, runner=docker)
    assert image_builder.build_base(repo, runner=runner, again=True).action == "skipped"
    assert image_builder.base_state(repo, runner=runner, lock_path=tmp_path / "lock")["state"] == "ready"
    # A new machine whose next try is due.
    stores.base["default"] = {"content_hash": image_builder.base_inputs_hash(repo), "built_at": "x",
                              "error": "boom", "tries": 1, "next_try_at": "2026-12-23T07:00:00+00:00"}
    kept = dict(stores.base["default"])
    assert "did not say" in image_builder.build_base(repo, runner=runner).detail
    assert stores.base["default"] == kept and builds == []


def test_a_first_build_that_failed_because_docker_was_not_there_is_tried_again(stores, repo):
    image_builder.build_base(repo, runner=_busy)
    assert stores.base["default"]["next_try_at"]


def test_a_session_waits_a_few_seconds_at_most_for_docker():
    asked = []

    def runner(cmd, timeout=None, **_):
        asked.append(timeout)
        return SimpleNamespace(returncode=0, stdout="x", stderr="")
    image_builder.absent_base("autonomy-session", None, runner=runner)
    assert asked == [image_builder.SESSION_LOOK_S] and image_builder.SESSION_LOOK_S <= 5


@pytest.mark.parametrize("image,dockerfile,waits", [
    ("autonomy-session", None, True),
    ("autonomy-session:latest", None, True),
    ("anchore/ng", "FROM autonomy-session\nRUN x", True),
    ("anchore/ng", "FROM debian:12", False),
    ("somebody/else:1", None, False),
])
def test_only_a_session_on_a_base_image_waits_for_them(image, dockerfile, waits):
    assert image_builder.absent_base(image, dockerfile, runner=_new_machine()) is waits
    assert image_builder.absent_base(image, dockerfile, runner=FakeDocker()) is False


# ── gentle builds (auto-r26li) ────────────────────────────────────────────

def a_run(**fields):
    return {"expires_at": image_builder.time.time() + 60, "estimated_seconds": 20.0, "selector_count": 3, **fields}


FULL = {"estimated_high_seconds": 3600.0}


@pytest.fixture
def stale(stores, repo, machine, monkeypatch):
    """A machine whose base and two workspace images are there and stale."""
    docker = FakeDocker()
    image_builder.build_base(repo, runner=docker)
    stores.provision.update({("autonomy", "a"): {"dockerfile": "FROM autonomy-session"},
                             ("autonomy", "b"): {"dockerfile": "FROM autonomy-session"}})
    (repo / "agents/Dockerfile").write_text("changed")
    monkeypatch.setattr(image_builder, "sweep", _sweep_of(monkeypatch, ["a", "b"]))
    docker.calls.clear()
    return docker


def _sweep_of(monkeypatch, names):
    real_sweep, inner = image_builder.sweep, image_builder.ops.read_set

    def read_set(set_id, **kwargs):
        if set_id == image_builder.PROVISION_SET_ID:
            return SimpleNamespace(members=[SimpleNamespace(key=n) for n in names])
        return inner(set_id, **kwargs)

    monkeypatch.setattr(image_builder.ops, "read_set", read_set)
    monkeypatch.setattr(image_builder.cross_org, "list_org_slugs", lambda: ["autonomy"])
    return real_sweep


def builds(docker):
    return [c for c in docker.calls if c[0] == "bash" or c[1] == "build"]


def refresh(repo, docker, **kwargs):
    return image_builder.refresh(repo_root=repo, runner=docker, lock_path=repo / "lock", **kwargs)


def test_a_renewal_nobody_waits_for_is_small_and_low_with_a_pause_between_two(stale, repo, machine, caplog):
    caplog.set_level("INFO")
    results = refresh(repo, stale, background=True)
    assert [r.action for r in results] == ["built"] * 3
    base, one, two = builds(stale)
    assert any(a.startswith("--limit=--memory=") for a in base) and "--limit=--cpu-shares=128" in base
    assert f"--pause={image_builder.PAUSE_S}" in base
    for command in (one, two):
        assert any(a.startswith("--memory=") for a in command) and "--cpu-shares=128" in command
    assert machine.slept == [image_builder.PAUSE_S] * 2
    begins = [r.getMessage() for r in caplog.records if "build begins" in r.getMessage()]
    assert len(begins) == 3
    assert "base Dockerfiles changed" in begins[0] and "autonomy-session" in begins[0]
    assert "autonomy/a" in begins[1]


def test_a_new_machine_is_not_slowed_down(stores, repo, machine):
    docker = FakeDocker(image_missing=True)
    docker.missing = set(image_builder.BASE_IMAGES)
    stores.provision[("autonomy", "a")] = {"dockerfile": "FROM autonomy-session"}
    machine.leases = [a_run(**FULL)]
    assert image_builder.build_base(repo, runner=docker, limited=True, background=True).action == "built"
    image_builder.build_workspace("autonomy", "a", repo_root=repo, runner=docker, background=True, pause=20)
    assert len(builds(docker)) == 2 and not machine.slept
    for command in builds(docker):
        assert any("--memory=" in a for a in command)
        assert not any("cpu-shares" in a or "--pause" in a for a in command)


# Only the fields here: a run made while this file is loaded has ended by the
# time a full pass gets to the test.
@pytest.mark.parametrize("fields, waits", [
    (FULL, True), ({"estimated_seconds": 900.0}, True), ({"selector_count": 400}, True),
    ({}, False), ({**FULL, "expires_at": 1.0}, False)])
def test_a_renewal_waits_for_a_full_test_pass_only(stale, repo, machine, fields, waits):
    machine.leases = [a_run(**fields)]
    results = refresh(repo, stale, background=True)
    assert [r.action for r in results] == (["waiting"] if waits else ["built"] * 3)
    assert bool(builds(stale)) != waits
    machine.leases = []
    assert refresh(repo, stale, background=True)[0].action == ("built" if waits else "skipped")


def test_a_pass_that_begins_meanwhile_holds_the_workspaces_left(stale, repo, machine):
    def begins(seconds):
        machine.leases = [a_run(**FULL)]
    image_builder.time.sleep = begins   # undone with the machine fixture's patch
    assert [r.action for r in refresh(repo, stale, background=True)] == ["built", "waiting", "waiting"]


def test_a_started_session_does_not_wait_for_the_tests(stale, repo, machine):
    machine.leases = [a_run(**FULL)]
    result = image_builder.build_workspace("autonomy", "a", repo_root=repo, runner=stale, starting=True)
    assert result.action == "built"
    assert not any("cpu-shares" in a for a in builds(stale)[0])


def test_no_renewal_begins_without_disk_space_for_it(stale, repo, machine):
    machine.disk = (1000, 50)   # 6 to write, a twentieth of the disk to stay
    result, = refresh(repo, stale, background=True)
    assert result.action == "waiting" and result.detail.startswith(image_builder.NO_SPACE)
    assert "50 GB are free" in result.detail and "56 GB" in result.detail
    assert not builds(stale)
    result = image_builder.build_workspace("autonomy", "a", repo_root=repo, runner=stale, starting=True)
    assert result.action == "waiting" and not builds(stale)
    stale.image_missing = True      # nothing to start on
    machine.disk = (1000, 7)
    result = image_builder.build_workspace("autonomy", "a", repo_root=repo, runner=stale, starting=True)
    assert result.action == "failed" and not builds(stale)


def test_a_new_machine_without_disk_space_says_so_and_tries_again(stores, repo, machine):
    docker = FakeDocker()
    docker.missing = set(image_builder.BASE_IMAGES)
    machine.disk = (40, 7)
    assert refresh(repo, docker, background=True)[0].action == "failed"
    assert not builds(docker)
    said = image_builder.base_state(repo, runner=docker, lock_path=repo / "lock")
    assert (said["state"], said["reason"]) == ("failed", image_builder.NO_ROOM)
    assert said["next_try_at"]
    machine.disk = (40, 8)
    assert refresh(repo, docker, background=True, again=True)[0].action == "built"


def test_the_limits_are_in_the_words_of_the_builder_that_is_there():
    docker = FakeDocker()
    assert [a.split("=")[0] for a in image_builder.build_limits(low=True, runner=docker)] == \
        ["--memory", "--memory-swap", "--cpu-shares"]
    docker.build_help = "      --resource stringArray   Resource limits"
    assert "--resource=cpu-shares=128" in image_builder.build_limits(low=True, runner=docker)
    docker.build_help = ""
    assert image_builder.build_limits(low=True, runner=docker) == []


def test_a_killed_step_names_the_memory_limit():
    proc = SimpleNamespace(stdout="Step 2\n", stderr="returned a non-zero code: 137")
    assert "memory limit" in image_builder._failure(proc, 4000)
    proc.stderr = "returned a non-zero code: 1"
    assert "memory limit" not in image_builder._failure(proc, 4000)


def test_build_sh_hands_the_limits_to_every_build_and_pauses_between(tmp_path):
    import os
    import subprocess

    for name in ("docker", "sleep"):
        (tmp_path / name).write_text(f'#!/bin/sh\necho {name} "$@" >> "$SAID"\n')
        (tmp_path / name).chmod(0o755)
    (tmp_path / "agents").mkdir()
    from agents.session_launcher import SESSION_RUNTIME_SCRIPTS

    for rel in (*image_builder.BASE_INPUTS, "agents/build.sh",
                *(f"agents/{name}" for name in SESSION_RUNTIME_SCRIPTS)):
        (tmp_path / rel).write_bytes((REPO / rel).read_bytes())
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "SAID": str(tmp_path / "said")}
    subprocess.run(["bash", "agents/build.sh", "--core-only", "--limit=--memory=2g",
                    "--limit=--cpu-shares=128", "--pause=20"], cwd=tmp_path, env=env, check=True)
    said = [line for line in (tmp_path / "said").read_text().splitlines() if "docker images" not in line]
    assert [line.split()[0] for line in said] == ["docker", "sleep"] * 3 + ["docker"]
    assert all("build --memory=2g --cpu-shares=128 " in line for line in said[::2])
    # Each image says what it is built from, as image_builder reads it.
    assert [line.split("--label autonomy.built-from=")[1].split()[0] for line in said[::2]] \
        == image_builder.image_inputs(tmp_path)
    (tmp_path / "said").unlink()
    subprocess.run(["bash", "agents/build.sh", "--core-only"], cwd=tmp_path, check=True,
                   env={**env, "CLAUDE_VERSION": "2.0.1"})
    labels = [line.split("--label autonomy.built-from=")[1].split()[0]
              for line in (tmp_path / "said").read_text().splitlines() if "--label" in line]
    assert len(labels) == 4 and not set(labels) & set(image_builder.image_inputs(tmp_path))


def test_a_build_killed_at_its_limit_is_tried_once_with_half_of_the_memory(stale, repo, stores):
    def build(**kwargs):
        stale.calls.clear()
        result = image_builder.build_workspace("autonomy", "a", repo_root=repo, runner=stale, **kwargs)
        return result.action, [next(a for a in c if a.startswith("--memory=")) for c in builds(stale)]
    stale.needs_gb = 12
    assert build(background=True) == ("built", ["--memory=8g", "--memory=23g"])
    assert stores.status["autonomy:a"]["memory_gb"] == 23
    assert build(force=True) == ("built", ["--memory=23g"])      # it begins with what it needed
    stale.needs_gb = 40
    assert build(force=True) == ("waiting", ["--memory=23g"])
    assert image_builder.KILLED in stores.status["autonomy:a"]["error"]
    assert build(background=True) == build(starting=True) == ("waiting", [])
    stale.image_missing = True      # nothing to start on: tried, and refused
    assert build(starting=True) == ("failed", ["--memory=23g"])
    WorkspaceImageBuildV1.validate(stores.status["autonomy:a"])


def test_the_pause_does_not_hold_the_images_lock(stale, repo, machine):
    free = []
    image_builder.time.sleep = lambda s: free.append(not image_builder._lock_for("autonomy/a").locked())
    image_builder.build_workspace("autonomy", "a", repo_root=repo, runner=stale, background=True, pause=20)
    assert free == [True] and len(builds(stale)) == 1


def test_tests_that_cannot_be_read_hold_nothing(stale, repo, monkeypatch, caplog):
    inner = image_builder.ops.read_set

    def read_set(set_id, **kwargs):
        if set_id == image_builder.PROVISION_SET_ID:
            return inner(set_id, **kwargs)
        raise OSError("disk")
    monkeypatch.setattr(image_builder.ops, "read_set", read_set)
    assert [r.action for r in refresh(repo, stale, background=True)] == ["built"] * 3
    assert "could not be read" in caplog.text


def test_after_a_day_of_waiting_a_renewal_goes_ahead_once(stale, repo, machine, stores, caplog):
    caplog.set_level("INFO")
    machine.leases = [a_run(**FULL)]
    assert [r.action for r in refresh(repo, stale, background=True)] == ["waiting"]
    row = stores.base["default"]
    SessionBaseImageBuildV1.validate(row)
    since = row["waiting_since"]
    assert refresh(repo, stale, background=True)[0].action == "waiting"
    assert stores.base["default"]["waiting_since"] == since
    row = stores.base["default"]
    row["waiting_since"] = (image_builder.datetime.now(image_builder.timezone.utc)
                            - image_builder.WAIT_AT_MOST).isoformat()
    assert [r.action for r in refresh(repo, stale, background=True)] == ["built"] * 3
    assert "waited for a day" in caplog.text
    assert "waiting_since" not in stores.base["default"]
    (repo / "agents/Dockerfile").write_text("changed again")
    assert [r.action for r in refresh(repo, stale, background=True)] == ["waiting"]


def test_a_need_that_went_away_is_not_overdue_months_later(stale, repo, machine, stores):
    recipe = stores.provision[("autonomy", "a")]
    refresh(repo, stale, background=True)
    machine.leases = [a_run(**FULL)]
    before = (repo / "agents/Dockerfile").read_text()
    (repo / "agents/Dockerfile").write_text("other")
    refresh(repo, stale, background=True)
    (repo / "agents/Dockerfile").write_text(before)
    stores.provision[("autonomy", "a")] = {"dockerfile": "FROM autonomy-session\nRUN x"}
    refresh(repo, stale, background=True)
    stores.provision[("autonomy", "a")] = recipe
    assert "waiting_since" in stores.status["autonomy:a"]
    assert [r.action for r in refresh(repo, stale, background=True)] == ["skipped"] * 3
    assert "waiting_since" not in stores.status["autonomy:a"]
    assert "waiting_since" not in stores.base["default"]


# ── images somebody else built (auto-mkyqp) ───────────────────────────────


def test_images_built_from_this_versions_files_are_not_built_again(stores, repo, caplog):
    """A release's signed images, or an earlier installation's."""
    docker = FakeDocker()
    docker.built_from = dict(zip(image_builder.BASE_IMAGES, image_builder.image_inputs(repo)))
    assert image_builder.base_staleness(repo, runner=docker) is None
    result, = refresh(repo, docker, background=True)
    assert result.action == "skipped" and not builds(docker)
    row = stores.base["default"]
    assert row["content_hash"] == image_builder.base_inputs_hash(repo) and row["digest"]
    docker.built_from = {}      # from now on the record says it
    assert image_builder.build_base(repo, runner=docker).action == "skipped"
    (repo / "agents/Dockerfile.dind").write_text("changed")
    assert image_builder.build_base(repo, runner=docker).action == "built"


@pytest.mark.parametrize("change", ["other files", "one without the label", "one absent"])
def test_images_that_do_not_all_say_so_are_built_as_before(stores, repo, change):
    docker = FakeDocker()
    docker.built_from = dict(zip(image_builder.BASE_IMAGES, image_builder.image_inputs(repo)))
    if change == "other files":
        (repo / "agents/Dockerfile.platform").write_text("changed")
    elif change == "one absent":
        docker.missing.add("autonomy-session-dind")
    else:
        del docker.built_from["autonomy-host-terminal"]
    assert refresh(repo, docker, background=True)[0].action == "built"


def test_images_given_after_a_failed_build_end_the_tries(stores, repo):
    docker = FakeDocker()
    docker.missing, docker.fail_base = set(image_builder.BASE_IMAGES), True
    assert image_builder.build_base(repo, runner=docker).action == "failed"
    docker.missing = set()
    docker.built_from = dict(zip(image_builder.BASE_IMAGES, image_builder.image_inputs(repo)))
    assert image_builder.build_base(repo, runner=docker).action == "skipped"
    assert "error" not in stores.base["default"]


def test_a_variants_change_leaves_the_other_images_labels_alone(repo):
    before = image_builder.image_inputs(repo)
    (repo / "agents/Dockerfile.dind").write_text("changed")
    after = image_builder.image_inputs(repo)
    assert before[:3] == after[:3] and before[3] != after[3]
    (repo / "agents/Dockerfile").write_text("changed")
    assert not set(after) & set(image_builder.image_inputs(repo))


def test_a_machine_with_its_own_record_builds_nothing_because_its_images_have_no_label(stores, repo):
    """Every machine from before the label: its record goes on counting, and
    the label is not even asked for."""
    docker = FakeDocker()
    image_builder.build_base(repo, runner=docker)
    docker.calls.clear()
    assert refresh(repo, docker, background=True)[0].action == "skipped"
    assert not builds(docker) and not any(image_builder.BUILT_FROM in c[4] for c in docker.calls if len(c) > 4)


def test_a_label_only_saves_a_build(stores, repo):
    """It is a claim: whoever can put an image here can write it, as they can
    replace an image the record knows. Trust is install-published.sh's."""
    docker = FakeDocker()
    docker.built_from = dict(zip(image_builder.BASE_IMAGES, image_builder.image_inputs(repo)))
    docker.ids = {name: "sha256:somebody-elses" for name in image_builder.BASE_IMAGES}
    refresh(repo, docker, background=True)
    assert set(stores.base["default"]) == {"content_hash", "built_at", "digest"}    # nothing says signed


# ── a fault of Docker's own store is tried again soon ─────────────────────

LEASE = 'failed to export layer: lease "moby-image-sha256:1b": does not exist'


@pytest.mark.parametrize("said, fault", [
    (LEASE, True),
    ("ERROR: failed to solve: lease \"x1\": not found", True),
    ("failed to commit: rename a b", True),
    ("unable to lease content: lease does not exist: not found", True),
    ("failed commit on ref \"layer-sha256:1\": lease does not exist", True),
    ("failed to export layer: CreateDiff: mount callback failed on /tmp/x", True),
    ("NotFound: content digest sha256:1b2c3d: not found", True),
    ("rename /var/lib/docker/tmp/a /var/lib/docker/image/b: no such file or directory", True),
    (LEASE + ": no space left on device", False),
    ("failed commit on ref \"layer-sha256:1\": unexpected EOF", False),
    ("mv: cannot stat 'x': No such file or directory", False),
    ("E: Package 'x' not found", False),
])
def test_what_counts_as_a_fault_of_dockers_own_store(said, fault):
    assert image_builder.store_fault("Step 3/9 : RUN apt-get update\n" + said) is fault


def _failing(docker, why):
    """*docker*, whose builds fail with ``why[0]`` while there is one."""
    def run(cmd, **kw):
        done = docker(cmd, **kw)
        build = cmd[:3] == image_builder.BASE_BUILD_COMMAND or cmd[1:2] == ["build"] and "--help" not in cmd
        return SimpleNamespace(returncode=1, stdout="", stderr=why[0]) if build and why[0] else done
    return run


def test_with_older_images_there_a_store_fault_is_tried_again_after_a_minute_not_a_day(stores, repo, monkeypatch):
    clock, why = Clock(monkeypatch), [LEASE]
    docker = FakeDocker()
    waits = []
    for _ in range(7):
        assert image_builder.build_base(repo, runner=_failing(docker, why)).action == "failed"
        row = stores.base["default"]
        waits.append((image_builder.next_base_try(row) - clock.now_).total_seconds())
        clock.forward(waits[-1] - 1)
        assert "tried again at" in image_builder.build_base(repo, runner=_failing(docker, why)).detail
        clock.forward(1)
    assert waits == [60, 300, 900, 3600, 10800, 86400, 86400]
    why[0] = "apt failed"  # another failure keeps its day, and begins a new count
    image_builder.build_base(repo, runner=_failing(docker, why))
    assert image_builder.next_base_try(stores.base["default"]) == clock.now_ + image_builder.timedelta(days=1)
    clock.forward(86400)
    why[0] = LEASE
    image_builder.build_base(repo, runner=_failing(docker, why))
    assert image_builder.next_base_try(stores.base["default"]) == clock.now_ + image_builder.timedelta(seconds=60)


def test_a_workspace_build_is_tried_again_by_itself_only_after_a_store_fault(stores, tmp_path, monkeypatch):
    stores.provision[("anchore", "ng")] = {"dockerfile": "FROM a"}
    clock, why, docker = Clock(monkeypatch), [LEASE], FakeDocker()
    build = lambda **kw: image_builder.build_workspace("anchore", "ng", repo_root=tmp_path,
                                                       runner=_failing(docker, why), **kw)
    for wait in image_builder.STORE_RETRY_AFTER_S:
        failed = build()
        assert failed.action == "failed"
        assert image_builder.next_base_try({"next_try_at": failed.again_at}) == clock.now_ + image_builder.timedelta(seconds=wait)
        clock.forward(wait - 1)
        assert (build().action, build().again_at) == ("skipped", failed.again_at)
        clock.forward(1)
    assert build().action == "failed" and not build().again_at  # five times, then no more
    clock.forward(10 ** 6)
    assert build().action == "skipped"
    # a start asks for it: a series is not begun again, but it is built
    why[0] = None
    assert build(starting=True).action == "built"
    assert not {"tries", "next_try_at", "error"} & set(stores.status["anchore:ng"])


def test_a_start_takes_the_failure_of_the_build_it_waited_for(stores, tmp_path):
    """Seen 2026-12-24 on a trial: a build that stood still was awaited, and
    then made a second time for the same start."""
    stores.provision[("anchore", "ng")] = {"dockerfile": "FROM a"}
    docker, began, go, got = FakeDocker(fail_build=True, image_missing=True), threading.Event(), threading.Event(), []

    def slow(cmd, **kw):
        if cmd[1] == "build" and "--help" not in cmd:
            began.set()
            assert go.wait(5)
        return docker(cmd, **kw)
    build = lambda **kw: got.append(image_builder.build_workspace("anchore", "ng", repo_root=tmp_path, runner=slow, **kw))
    first = threading.Thread(target=build)
    first.start()
    assert began.wait(5)
    second = threading.Thread(target=build, kwargs={"starting": True})
    second.start()
    time.sleep(0.2)
    go.set()
    first.join(5), second.join(5)
    assert [r.action for r in got] == ["failed", "failed"] and "pull access denied" in got[1].detail
    assert len([c for c in docker.calls if c[1] == "build"]) == 1
    build(starting=True)  # started again, it is built again
    assert len([c for c in docker.calls if c[1] == "build"]) == 2


def test_large_renewal_waits_for_its_week_and_a_quiet_hour(stale, repo, stores, monkeypatch):
    key = "autonomy:a"
    stale.sizes["autonomy/a"] = 40 * image_builder._GIB
    now = image_builder.datetime.now(image_builder.timezone.utc)
    stores.status[key] = {
        "content_hash": SHA_OF("FROM autonomy-session"),
        "digest": "sha256:old-workspace",
        "base": "sha256:old-base",
        "built_at": (now - image_builder.timedelta(days=6)).isoformat(),
    }
    monkeypatch.setattr(image_builder, "_quiet_for_large_renewal", lambda now: False)

    kwargs = dict(repo_root=repo, runner=stale, background=True)
    result = image_builder.build_workspace("autonomy", "a", **kwargs)
    assert result.detail == image_builder.LARGE_IMAGE_RECENT and result.again_at
    assert not builds(stale)

    stores.status[key]["built_at"] = (now - image_builder.timedelta(days=8)).isoformat()
    result = image_builder.build_workspace("autonomy", "a", **kwargs)
    assert result.detail == image_builder.LARGE_IMAGE_ACTIVE
    assert not builds(stale)

    monkeypatch.setattr(image_builder, "_quiet_for_large_renewal", lambda now: True)
    assert image_builder.build_workspace("autonomy", "a", **kwargs).action == "built"


def test_large_image_start_waits_for_three_times_its_size(stale, repo, machine):
    stale.sizes["autonomy/a"] = 40 * image_builder._GIB
    machine.disk = (1000, 119)
    result = image_builder.build_workspace("autonomy", "a", repo_root=repo, runner=stale, starting=True)
    assert result.action == "waiting"
    assert "120 GB" in result.detail
    assert not builds(stale)

    machine.disk = (1000, 120)
    result = image_builder.build_workspace("autonomy", "a", repo_root=repo, runner=stale, starting=True)
    assert result.action == "built"

@pytest.mark.parametrize("has_build_date", [True, False])
def test_fortnight_old_large_image_can_renew_without_a_quiet_hour(
    stale, repo, stores, machine, monkeypatch, has_build_date,
):
    now = image_builder.datetime.now(image_builder.timezone.utc)
    stores.status["autonomy:a"] = {
        "content_hash": SHA_OF("FROM autonomy-session"),
        "digest": "sha256:old-workspace",
        "base": "sha256:old-base",
        "built_at": (now - image_builder.timedelta(days=15)).isoformat() if has_build_date else "",
    }
    stale.sizes["autonomy/a"] = 40 * image_builder._GIB
    monkeypatch.setattr(image_builder, "_quiet_for_large_renewal", lambda now: pytest.fail("must not wait for quiet"))
    kwargs = dict(repo_root=repo, runner=stale, background=True)

    machine.leases = [{"expires_at": image_builder.time.time() + 100,
                       "selector_count": image_builder.FULL_PASS_SELECTORS}]
    assert "full test pass" in image_builder.build_workspace("autonomy", "a", **kwargs).detail
    machine.leases = []
    machine.disk = (1000, 119)
    assert "120 GB" in image_builder.build_workspace("autonomy", "a", **kwargs).detail
    assert not builds(stale)
    machine.disk = (1000, 120)
    assert image_builder.build_workspace("autonomy", "a", **kwargs).action == "built"


def test_adopt_the_pre_mount_base_images_without_a_build(stores):
    docker = FakeDocker()
    docker.built_from = {
        name: image_builder._LEGACY_IMAGE_INPUTS[digest][-1]
        for name, digest in zip(image_builder.BASE_IMAGES, image_builder.image_inputs(REPO))
    }
    result = image_builder.build_base(REPO, runner=docker)
    assert result.action == "skipped"
    assert image_builder.BASE_BUILD_COMMAND not in docker.calls
    assert stores.base["default"]["content_hash"] == image_builder.base_inputs_hash(REPO)
