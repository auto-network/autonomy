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
#: base_identity of FakeDocker's base images.
BASE_FEED = SHA_OF("sha256:feed\n")


class FakeDocker:
    """Records docker invocations; scripted to fail builds on demand."""

    def __init__(self, fail_build: bool = False, image_missing: bool = False):
        self.calls: list[list[str]] = []
        self.fail_build = fail_build
        self.image_missing = image_missing
        #: What ``docker image inspect`` of the base images answers.
        self.base_ids = "sha256:feed\n"
        self.fail_base = False
        self.base_builds = 0

    def __call__(self, cmd, capture_output, text, timeout=None, cwd=None):
        self.calls.append(cmd)
        if cmd == image_builder.BASE_BUILD_COMMAND:
            if self.fail_base:
                return SimpleNamespace(returncode=1, stdout="", stderr="apt failed")
            self.base_builds += 1                        # a changed build: new ids
            self.base_ids = f"sha256:new{self.base_builds}\n"
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if cmd[1:4] == ["image", "inspect", "--format"] and cmd[5:] == list(image_builder.BASE_IMAGES):
            if self.base_ids is None:
                return SimpleNamespace(returncode=1, stdout="", stderr="No such image")
            return SimpleNamespace(returncode=0, stdout=self.base_ids, stderr="")
        if cmd[1] == "build" and self.fail_build:
            return SimpleNamespace(returncode=1, stdout="",
                                   stderr="pull access denied")
        if cmd[1] == "image":
            if self.image_missing:
                return SimpleNamespace(returncode=1, stdout="",
                                       stderr="No such image")
            return SimpleNamespace(returncode=0, stdout="sha256:feed\n",
                                   stderr="")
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
    build_cmd = docker.calls[0]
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
        "built_at": "x",
    }
    docker = FakeDocker(image_missing=True)
    docker.base_ids = None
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
    assert row["digest"] == SHA_OF("sha256:new1\n") and "error" not in row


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
    docker = FakeDocker()
    image_builder.build_base(repo, runner=docker)
    docker.base_ids = None
    assert "absent" in image_builder.base_staleness(repo, runner=docker)


def test_a_failed_base_build_records_the_error_and_is_retried(stores, repo):
    docker = FakeDocker()
    docker.fail_base = True
    result = image_builder.build_base(repo, runner=docker)
    assert result.action == "failed" and "apt failed" in result.detail
    assert "apt failed" in stores.base["default"]["error"]
    assert "digest" not in stores.base["default"]
    docker.fail_base = False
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


# ── a workspace image on its base ─────────────────────────────────────────

def test_a_workspace_build_records_its_base(stores, tmp_path):
    stores.provision[("anchore", "ng")] = {"dockerfile": "FROM autonomy-session"}
    image_builder.build_workspace("anchore", "ng", repo_root=tmp_path, runner=FakeDocker())
    assert stores.status["anchore:ng"]["base"] == BASE_FEED


def test_a_workspace_image_on_an_older_base_is_stale_and_rebuilt(stores, tmp_path):
    stores.provision[("anchore", "ng")] = {"dockerfile": "FROM autonomy-session"}
    docker = FakeDocker()
    image_builder.build_workspace("anchore", "ng", repo_root=tmp_path, runner=docker)
    assert image_builder.image_staleness("anchore", "ng", runner=docker) is None
    docker.base_ids = "sha256:new\n"                 # the base was rebuilt
    assert "base images changed" in image_builder.image_staleness(
        "anchore", "ng", runner=docker)
    docker.calls.clear()
    result = image_builder.build_workspace("anchore", "ng", repo_root=tmp_path, runner=docker)
    assert result.action == "built" and any(c[1] == "build" for c in docker.calls)
    assert stores.status["anchore:ng"]["base"] == SHA_OF("sha256:new\n")


def test_a_workspace_row_built_before_this_change_is_stale(stores):
    """A row with no base: the base it was built on is unknown here."""
    stores.provision[("anchore", "ng")] = {"dockerfile": "FROM a"}
    stores.status["anchore:ng"] = {"content_hash": SHA_OF("FROM a"),
                                   "digest": "sha256:feed", "built_at": "x"}
    assert "base images changed" in image_builder.image_staleness(
        "anchore", "ng", runner=FakeDocker())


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
