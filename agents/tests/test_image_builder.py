"""agents.image_builder — the Settings-driven workspace image builder.

Contract under test: the image name is f(org, key) and nothing else;
builds are content-hash gated against the machine-homed status row; a
disk Dockerfile beside a provision row is a loud collision, never a
silent precedence; and every outcome writes exactly one of digest/error.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from agents import image_builder, workspace_settings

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

    def __call__(self, cmd, capture_output, text, timeout=None, cwd=None):
        self.calls.append(cmd)
        if cmd == image_builder.BASE_BUILD_COMMAND:
            if self.fail_base:
                return SimpleNamespace(returncode=1, stdout="", stderr="apt failed")
            self.base_builds += 1
            for name in image_builder.BASE_IMAGES:
                self.ids[name] = f"sha256:{name}-{self.base_builds}"
                self.missing.discard(name)
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if cmd[1] == "build" and self.fail_build:
            return SimpleNamespace(returncode=1, stdout="Step 3/9 : RUN git clone x\nfatal: unable to access x\n",
                                   stderr="pull access denied")
        if cmd[1] == "image":
            refs = cmd[5:]
            if any(r in self.missing or (self.image_missing and "/" in r) for r in refs):
                return SimpleNamespace(returncode=1, stdout="",
                                       stderr="No such image")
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
        if set_id == image_builder.BASE_BUILD_SET_ID:
            state.base[key] = payload
            return "id-" + key
        assert set_id == image_builder.IMAGE_BUILD_SET_ID
        state.status[key] = payload
        return "id-" + key

    for mod in (workspace_settings.ops, image_builder.ops):
        monkeypatch.setattr(mod, "read_set_key", read_set_key)
    monkeypatch.setattr(image_builder.ops, "upsert_by_key", upsert_by_key)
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
    assert {f"agents/{n}" for n in copied | dockerfiles} == set(image_builder.BASE_INPUTS)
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
    assert image_builder.BASE_BUILD_COMMAND not in docker.calls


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


def test_a_failed_base_build_is_not_retried_until_its_inputs_change(stores, repo):
    docker = FakeDocker()
    docker.fail_base = True
    result = image_builder.build_base(repo, runner=docker)
    assert result.action == "failed" and "apt failed" in result.detail
    assert "apt failed" in stores.base["default"]["error"]
    assert "digest" not in stores.base["default"]
    # Every later refresh of the same inputs: failed, and no build.
    docker.fail_base = False
    docker.calls.clear()
    again = image_builder.build_base(repo, runner=docker)
    assert again.action == "failed" and "not retried" in again.detail
    assert image_builder.BASE_BUILD_COMMAND not in docker.calls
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
    phases = []
    results = image_builder.refresh(repo_root=repo, runner=docker, lock_path=lock,
                                    on_phase=phases.append)
    assert phases == list(image_builder.REFRESH_PHASES)
    assert [(r.workspace_id, r.action) for r in results] == [
        ("base", "built"), ("a", "built"), ("b", "built")]
    builds = [c for c in docker.calls if c == image_builder.BASE_BUILD_COMMAND or c[1] == "build"]
    assert builds[0] == image_builder.BASE_BUILD_COMMAND and len(builds) == 3


def test_refresh_with_unchanged_inputs_builds_nothing(orgs, repo, tmp_path):
    orgs.provision[("autonomy", "a")] = {"dockerfile": "FROM autonomy-session"}
    docker = FakeDocker()
    lock = tmp_path / "refresh.lock"
    image_builder.refresh(repo_root=repo, runner=docker, lock_path=lock)
    docker.calls.clear()
    results = image_builder.refresh(repo_root=repo, runner=docker, lock_path=lock)
    assert [r.action for r in results] == ["skipped", "skipped"]
    assert [c for c in docker.calls if c == image_builder.BASE_BUILD_COMMAND or c[1] == "build"] == []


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
