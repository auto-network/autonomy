"""Guards for the one-click software update (follow-origin fast-forward).

The point of these tests is the safety property: ``apply_update`` must NEVER
``reset --hard`` away work that origin does not have. The guard is git history
itself — an author machine is always ahead of origin — so the tests build real
tiny git repos and assert the follower fast-forwards while the author and a
dirty tree are refused.
"""

from __future__ import annotations

import asyncio
import fcntl
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tools.dashboard import software_update as su


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True,
    ).stdout


def _identity(cwd: Path) -> None:
    # Local, hermetic identity — and never sign: a global commit.gpgsign=true
    # would otherwise fail these throwaway commits with "gpg failed to sign".
    _git(cwd, "config", "user.email", "t@t")
    _git(cwd, "config", "user.name", "t")
    _git(cwd, "config", "commit.gpgsign", "false")


def _commit(cwd: Path, name: str, text: str) -> None:
    (cwd / name).write_text(text)
    _git(cwd, "add", name)
    _git(cwd, "commit", "-q", "-m", f"add {name}")


@pytest.fixture
def fleet(tmp_path: Path, monkeypatch):
    """A bare 'origin' with 3 commits, plus a checkout the tests reposition."""
    # The session images' refresh after the actions (auto-eamj8) is its own
    # tests' subject (test_session_image_refresh below).
    monkeypatch.setattr(apply_mod.image_builder, "refresh", lambda **kw: [])
    origin = tmp_path / "origin.git"
    seed = tmp_path / "seed"
    _git(tmp_path, "init", "-q", "-b", "master", str(seed))
    _identity(seed)
    for i in range(3):
        _commit(seed, f"f{i}.txt", str(i))
    _git(tmp_path, "clone", "-q", "--bare", str(seed), str(origin))

    checkout = tmp_path / "checkout"
    _git(tmp_path, "clone", "-q", str(origin), str(checkout))
    _identity(checkout)
    # Point the module at this checkout and disable the network fetch (the bare
    # origin is local; a fetch of a local remote is fine, but keep it explicit).
    monkeypatch.setattr(su, "_REPO_ROOT", checkout)
    # The applied-update record lives under DATA_ROOT; keep it in the test tree.
    monkeypatch.setattr(su, "_last_update_path", lambda: tmp_path / "last-update.json")
    # The branch followed comes from the preference; the tests set it here.
    branch = {"name": "master"}
    monkeypatch.setattr(su, "_track_branch", lambda: branch["name"])
    return {"origin": origin, "checkout": checkout, "tmp": tmp_path, "seed": seed, "branch": branch}


def test_follower_fast_forwards(fleet):
    checkout = fleet["checkout"]
    _git(checkout, "reset", "--hard", "-q", "HEAD~2")   # 2 behind, clean

    status = su.update_status(fetch=True)
    assert status["mode"] == "follower"
    assert status["behind"] == 2 and status["ahead"] == 0
    assert status["can_update"] is True

    result = su.apply_update("t")
    assert result["updated"] is True
    assert result["count"] == 2
    assert su.update_status(fetch=False)["behind"] == 0


def test_an_update_that_changes_deploy_names_the_recreate_command(fleet):
    """auto-87pkr: a deploy/ change is applied only by a recreate, and the one
    that uses the compose file the code ships with is the volume's own."""
    seed = fleet["tmp"] / "seed"
    (seed / "deploy").mkdir()
    _commit(seed, "deploy/recreate.sh", "docker compose up -d --no-build\n")
    _git(seed, "push", "-q", str(fleet["origin"]), "master")

    result = su.apply_update("t")
    assert result["deploy_changed"] is True
    assert "/app/deploy/recreate.sh" in result["recreate_command"]
    assert "-v autonomy-code:/app" in result["recreate_command"]

    _commit(seed, "f9.txt", "9")
    _git(seed, "push", "-q", str(fleet["origin"]), "master")
    result = su.apply_update("t")
    assert result["deploy_changed"] is False
    assert result["recreate_command"] is None


def test_author_is_refused(fleet):
    checkout = fleet["checkout"]
    _commit(checkout, "local.txt", "unshipped")          # 1 ahead, clean

    status = su.update_status(fetch=True)
    assert status["mode"] == "author"
    assert status["ahead"] == 1
    assert status["can_update"] is False

    with pytest.raises(su.SoftwareUpdateError):
        su.apply_update("t")


def test_dirty_tree_is_refused(fleet):
    checkout = fleet["checkout"]
    _git(checkout, "reset", "--hard", "-q", "HEAD~1")     # behind, but…
    (checkout / "f0.txt").write_text("edited but uncommitted")

    status = su.update_status(fetch=True)
    assert status["dirty"] is True
    assert status["can_update"] is False
    with pytest.raises(su.SoftwareUpdateError):
        su.apply_update("t")


def test_up_to_date_is_a_noop(fleet):
    status = su.update_status(fetch=True)
    assert status["behind"] == 0
    result = su.apply_update("t")
    assert result["updated"] is False



# ── The node keeps its public origin; the preference and the poller ────────
# (auto-2uj1b, graph://89d3c8df-544 §6 and driver S7; operator decision
# 2026-09-27: "check and notify" plus "install when available").


from tools.dashboard import software_update_settings as prefs  # noqa: E402
from tools.graph.schemas import SchemaValidationError  # noqa: E402


def test_a_checkout_without_origin_gets_the_public_remote(fleet, monkeypatch):
    checkout = fleet["checkout"]
    _git(checkout, "remote", "remove", "origin")
    # The "public" URL is the local bare origin, so the fetch stays hermetic.
    monkeypatch.setattr(su, "_PUBLIC_ORIGIN_URL", str(fleet["origin"]))
    _git(checkout, "reset", "--hard", "-q", "HEAD~1")

    status = su.update_status(fetch=True)

    assert _git(checkout, "remote", "get-url", "origin").strip() == str(fleet["origin"])
    assert status["fetched"] is True and status["behind"] == 1
    assert status["checked_at"]  # FETCH_HEAD now exists


def test_an_applied_update_is_recorded_with_how_it_happened(fleet):
    _git(fleet["checkout"], "reset", "--hard", "-q", "HEAD~2")
    result = su.apply_update("t", automatic=True)
    record = su.last_update()
    assert record["automatic"] is True
    assert (record["from"], record["to"], record["count"]) == (result["from"], result["to"], 2)
    assert su.update_status(fetch=False)["last_update"] == record


def test_preference_defaults_and_bounds():
    assert prefs.resolve(None) == {"auto_check": True, "auto_install": False, "interval_minutes": 360}
    # Install without check is not an operator choice.
    assert prefs.resolve({"auto_check": False, "auto_install": True})["auto_install"] is False
    prefs.SoftwareUpdatePreferenceV1.validate({"auto_check": True, "auto_install": True, "interval_minutes": 30})
    with pytest.raises(SchemaValidationError):
        prefs.SoftwareUpdatePreferenceV1.validate({"interval_minutes": 29})
    with pytest.raises(SchemaValidationError):
        prefs.SoftwareUpdatePreferenceV1.validate({"auto_check": "yes"})


class _Sim:
    """A simulated day for the poller: a clock, and a sleep that advances it."""

    def __init__(self, seconds: float):
        self.now = 0.0
        self.end = seconds

    def clock(self) -> float:
        return self.now

    async def sleep(self, s: float) -> None:
        self.now += s
        if self.now >= self.end:
            raise asyncio.CancelledError


def _run(pref, statuses, *, update=None, seconds=24 * 3600):
    sim = _Sim(seconds)
    fetches, published, installs = [], [], []

    def status_fn(*, fetch):
        if fetch:
            fetches.append(sim.now)
        return statuses(len(fetches), fetch)

    def update_fn(*, automatic):
        installs.append(automatic)
        return update or {"updated": True, "from": "a", "to": "b", "count": 1}

    async def publish(payload):
        published.append(payload)

    try:
        asyncio.run(su.run_poller(
            publish, read_preference=lambda: pref, status_fn=status_fn,
            update_fn=update_fn, sleep=sim.sleep, clock=sim.clock,
        ))
    except asyncio.CancelledError:
        pass
    return fetches, published, installs


def test_with_checks_off_nothing_is_fetched_all_day():
    fetches, published, installs = _run(
        {"auto_check": False, "auto_install": False, "interval_minutes": 360},
        lambda n, fetch: {"behind": 0, "can_update": False},
    )
    assert fetches == [] and published == [] and installs == []


def test_with_checks_on_one_fetch_per_interval():
    fetches, _, _ = _run(
        {"auto_check": True, "auto_install": False, "interval_minutes": 360},
        lambda n, fetch: {"behind": 0, "can_update": False},
    )
    assert len(fetches) == 4  # 24 h / 6 h
    assert all(b - a >= 360 * 60 for a, b in zip(fetches, fetches[1:]))


def test_the_event_fires_only_when_behind_changes():
    behind = {1: 0, 2: 0, 3: 2, 4: 2}
    _, published, installs = _run(
        {"auto_check": True, "auto_install": False, "interval_minutes": 360},
        lambda n, fetch: {"behind": behind[n], "can_update": behind[n] > 0},
    )
    assert [p["behind"] for p in published] == [0, 2]
    assert installs == []


def _run_install(phases, *, seconds=3600):
    """The poller with auto-install on, one update available, and *phases*
    (one phase record per tick, the last repeating) as phase.json reads."""
    sim = _Sim(seconds)
    published, installs, reads = [], [], []

    def status_fn(*, fetch):
        return {"behind": 0 if installs else 3, "can_update": not installs}

    def update_fn(*, automatic):
        installs.append(automatic)
        return {"updated": False, "started": True, "id": "u1"}

    def phase_fn():
        reads.append(sim.now)
        return phases[min(len(reads) - 1, len(phases) - 1)]

    async def publish(payload):
        published.append((sim.now, payload))

    try:
        asyncio.run(su.run_poller(
            publish, read_preference=lambda: {"auto_check": True, "auto_install": True, "interval_minutes": 30},
            status_fn=status_fn, update_fn=update_fn, phase_fn=phase_fn, sleep=sim.sleep, clock=sim.clock,
        ))
    except asyncio.CancelledError:
        pass
    return published, installs


def test_the_install_notice_waits_for_done():
    earlier = {"id": "u0", "phase": "done"}
    published, installs = _run_install([
        earlier,                                   # another update's record: not ours
        {"id": "u1", "phase": "fetching"},
        {"id": "u1", "phase": su.RESTART_DISPATCHER},
        {"id": "u1", "phase": "done", "to": "b"},
    ])
    assert installs == [True]
    notices = [(t, p) for t, p in published if "installed" in p or "failed" in p]
    assert len(notices) == 1
    at, notice = notices[0]
    assert notice["installed"] == {"id": "u1", "phase": "done", "to": "b"}
    assert at >= 3 * su.POLL_TICK_S             # not before the phase reached done
    assert not any("installed" in p for t, p in published if t < at)


def test_a_failed_automatic_update_reports_failed_with_its_step():
    failed = {"id": "u1", "phase": "failed", "step": su.REBUILD_NODE_IMAGE, "error": "build failed"}
    published, _ = _run_install([{"id": "u1", "phase": su.REBUILD_NODE_IMAGE}, failed])
    notices = [p for _, p in published if "installed" in p or "failed" in p]
    assert notices == [{"behind": 0, "can_update": False, "failed": failed}]


def test_a_malformed_phase_record_surfaces(fleet):
    path = fleet["tmp"] / "phase.json"
    path.write_text("{not json")
    with pytest.raises(ValueError):
        su.phase()


# ── Routes: the preference and the preference-carrying update status ────────

class _Req:
    def __init__(self, method="GET", body=None, query=None):
        self.method = method
        self._body = body
        self.query_params = query or {}

    async def json(self):
        return self._body


def _server(monkeypatch, *, operator=True):
    from tools.dashboard import server
    from tools.dashboard.server import api_auth

    monkeypatch.setattr(api_auth, "require_authenticated_api_caller", lambda r: None)
    monkeypatch.setattr(
        api_auth, "require_global_api_authority",
        (lambda r: None) if operator else (lambda r: server.JSONResponse({"error": "no"}, status_code=403)),
    )
    return server


def test_update_status_carries_the_preference(monkeypatch):
    import json as _json

    server = _server(monkeypatch)
    monkeypatch.setattr(su, "update_status", lambda *, fetch: {"behind": 0, "can_update": False, "fetched": fetch})
    monkeypatch.setattr(prefs, "read_preference",
                        lambda: {"auto_check": False, "auto_install": False, "interval_minutes": 360})
    resp = asyncio.run(server.api_software_update_status(_Req(query={"fetch": "0"})))
    body = _json.loads(resp.body)
    assert body["fetched"] is False  # ?fetch=0 never reaches GitHub
    assert body["auto_check"] is False and body["auto_install"] is False


def test_preference_put_is_the_operators_and_validates(monkeypatch):
    import json as _json

    written = []
    monkeypatch.setattr(prefs, "write_preference", lambda body: written.append(body) or prefs.resolve(body))
    server = _server(monkeypatch, operator=False)
    assert asyncio.run(server.api_software_preference(_Req("PUT", {"auto_install": True}))).status_code == 403
    assert written == []

    server = _server(monkeypatch, operator=True)
    resp = asyncio.run(server.api_software_preference(_Req("PUT", {"auto_check": True, "auto_install": True})))
    assert resp.status_code == 200 and _json.loads(resp.body)["auto_install"] is True

    def refuse(body):
        raise SchemaValidationError("'interval_minutes' must be an integer >= 30")

    monkeypatch.setattr(prefs, "write_preference", refuse)
    assert asyncio.run(server.api_software_preference(_Req("PUT", {"interval_minutes": 5}))).status_code == 400


# ── The preference actually takes effect (S7 witness, 2026-09-28) ───────────
# read_set_key returns a dict row; read_preference read an attribute off it
# and silently returned the defaults, so a saved interval never applied.

def test_read_preference_uses_the_stored_row(monkeypatch):
    import tools.graph.settings_ops as settings_ops

    def fake_read_set_key(set_id, key, *, org, peers=None):
        assert (set_id, key, org) == (prefs.SOFTWARE_UPDATE_PREFERENCE_SET_ID, "__default__", "personal")
        return {"key": key, "payload": {"auto_check": True, "auto_install": True, "interval_minutes": 30}}

    monkeypatch.setattr(settings_ops, "read_set_key", fake_read_set_key)
    assert prefs.read_preference() == {"auto_check": True, "auto_install": True, "interval_minutes": 30}


def test_a_saved_preference_reads_back(tmp_path, monkeypatch):
    """Round trip through the real personal Settings store."""
    from tools.graph.db import GraphDB

    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_API", raising=False)
    GraphDB.close_all_pooled()
    try:
        GraphDB.create_org_db("personal").close()
        saved = prefs.write_preference({"interval_minutes": 30})
        assert saved["interval_minutes"] == 30
        assert prefs.read_preference() == {"auto_check": True, "auto_install": False, "interval_minutes": 30}
        prefs.write_preference({"auto_install": True})
        assert prefs.read_preference()["auto_install"] is True
        assert prefs.read_preference()["interval_minutes"] == 30
    finally:
        GraphDB.close_all_pooled()


# ── The branch a machine follows, and the move on dev (auto-0ibmn) ─────────
# graph://2018893a-478 §3.2 and §3.3 step 1.

HOME_ID, SJC2_ID = "a" * 64, "b" * 64


def test_the_branch_row_is_keyed_by_machine_id_and_names_a_branch():
    prefs.SoftwareUpdateBranchV1.validate({"branch": "dev"})
    prefs.SoftwareUpdateBranchV1.validate_member_key(SJC2_ID)
    for bad in ({"branch": ""}, {"branch": 3}, {}):
        with pytest.raises(SchemaValidationError):
            prefs.SoftwareUpdateBranchV1.validate(bad)
    for bad_key in ("__default__", "SJC-2", "A" * 64):
        with pytest.raises(SchemaValidationError):
            prefs.SoftwareUpdateBranchV1.validate_member_key(bad_key)
    assert "branch" not in prefs.DEFAULTS  # not in the singleton preference


def test_this_machine_id_is_machine_boots(monkeypatch):
    from tools.network import machine_boot

    monkeypatch.setattr(machine_boot, "machine_id", lambda **kw: SJC2_ID)
    assert prefs._this_machine_id() == SJC2_ID


def test_a_machine_with_no_row_follows_master(monkeypatch):
    import tools.graph.settings_ops as settings_ops

    monkeypatch.setattr(prefs, "_this_machine_id", lambda: HOME_ID)
    monkeypatch.setattr(settings_ops, "read_set_key", lambda *a, **k: None)
    assert prefs.read_branch() == "master"
    monkeypatch.setattr(prefs, "_this_machine_id", lambda: None)
    assert prefs.read_branch() == "master"


def test_a_machine_reads_its_own_row(monkeypatch):
    import tools.graph.settings_ops as settings_ops

    def fake_read_set_key(set_id, key, *, org, peers=None):
        assert (set_id, org) == ("software_update.branch", "personal")
        return {"key": key, "payload": {"branch": "dev"}} if key == SJC2_ID else None

    monkeypatch.setattr(settings_ops, "read_set_key", fake_read_set_key)
    monkeypatch.setattr(prefs, "_this_machine_id", lambda: SJC2_ID)
    assert prefs.read_branch() == "dev"
    assert su._track_branch() == "dev"


def test_sjc2s_row_leaves_home_on_master(tmp_path, monkeypatch):
    """Round trip through the real personal Settings store: a row written for
    SJC-2 (from Home) moves SJC-2 to dev; Home, with no row, stays on master."""
    from tools.graph import settings_ops
    from tools.graph.db import GraphDB

    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_API", raising=False)
    GraphDB.close_all_pooled()
    try:
        GraphDB.create_org_db("personal").close()
        settings_ops.write_by_key(prefs.SOFTWARE_UPDATE_BRANCH_SET_ID, prefs.BRANCH_SCHEMA_REVISION,
                                  SJC2_ID, {"branch": "dev"}, org="personal")
        monkeypatch.setattr(prefs, "_this_machine_id", lambda: SJC2_ID)
        assert prefs.read_branch() == "dev"
        monkeypatch.setattr(prefs, "_this_machine_id", lambda: HOME_ID)
        assert prefs.read_branch() == "master"
    finally:
        GraphDB.close_all_pooled()


def _publish_dev(fleet, *, base: str, name: str) -> str:
    """Point origin's ``dev`` at a new commit on top of *base* (force)."""
    seed = fleet["seed"]
    _git(seed, "checkout", "-q", "-B", "dev", base)
    _commit(seed, name, name)
    _git(seed, "push", "-q", "-f", str(fleet["origin"]), "dev")
    return _git(seed, "rev-parse", "HEAD").strip()


def test_a_machine_follows_the_branch_its_preference_names(fleet):
    tip = _publish_dev(fleet, base="master", name="d1.txt")
    fleet["branch"]["name"] = "dev"

    status = su.update_status(fetch=True)
    assert status["track_branch"] == "dev" and status["origin_ref"] == "origin/dev"
    assert status["behind"] == 1 and status["can_update"] is True

    result = su.apply_update("t")
    assert result["updated"] is True
    assert _git(fleet["checkout"], "rev-parse", "HEAD").strip() == tip
    assert su.apply_update("t")["updated"] is False  # at the tip


def test_on_dev_the_machine_moves_to_a_tip_that_is_not_a_descendant(fleet):
    fleet["branch"]["name"] = "dev"
    _publish_dev(fleet, base="master", name="agent-a.txt")
    su.apply_update("t")

    # Another agent publishes from master~1: dev no longer contains HEAD.
    tip = _publish_dev(fleet, base="master~1", name="agent-b.txt")
    status = su.update_status(fetch=True)
    assert status["ahead"] > 0 and status["behind"] > 0
    assert status["mode"] == "follower" and status["can_update"] is True

    result = su.apply_update("t")
    assert result["updated"] is True
    assert _git(fleet["checkout"], "rev-parse", "HEAD").strip() == tip
    assert su.update_status(fetch=False)["at_tip"] is True


def test_on_dev_a_dirty_tree_is_still_refused(fleet):
    fleet["branch"]["name"] = "dev"
    _publish_dev(fleet, base="master~1", name="d1.txt")
    (fleet["checkout"] / "f0.txt").write_text("edited but uncommitted")

    assert su.update_status(fetch=True)["can_update"] is False
    with pytest.raises(su.SoftwareUpdateError):
        su.apply_update("t")


def test_the_update_route_is_callable_over_the_fleet_connection():
    from tools.dashboard import remote_api, server

    assert server.api_software_update.__remote__.kinds == (remote_api.FLEET,)


# ── The change set maps to actions through a fixed table (auto-ytkfd) ──────
# graph://2018893a-478 §3.3 step 2: one test per table row.

@pytest.mark.parametrize("path", [
    "tools/dashboard/server.py", "tools/graph/settings_ops.py", "tools/network/relaykit/x.py",
    "tools/vault/store.py", "tools/dashboard/tests/test_x.py", "tools/graph/cli.py",
    "tools/summaryview/renderers.py",
])
def test_reload_directories_need_no_action(path):
    assert su.actions_for([path]) == []


def test_static_files_need_no_action():
    assert su.actions_for(["tools/dashboard/static/app.js", "tools/dashboard/static/x.css"]) == []


def test_python_under_agents_restarts_the_dispatcher():
    assert su.actions_for(["agents/dispatcher.py"]) == [su.RESTART_DISPATCHER]
    assert su.actions_for(["agents/shared/launch_plan.py"]) == [su.RESTART_DISPATCHER]
    assert su.actions_for(["agents/tests/test_dispatcher.py"]) == []
    assert su.actions_for(["agents/Dockerfile"]) == []


@pytest.mark.parametrize("path", [
    "tools/portability.py", "tools/init/first_run.py", "deploy/serve.sh", "deploy/entrypoint.sh",
])
def test_what_runs_only_at_the_containers_start_restarts_the_dashboard(path):
    assert su.actions_for([path]) == [su.RESTART_DASHBOARD]


@pytest.mark.parametrize("paths", [
    ["tools/data_paths.py"], ["tools/data_paths.py", "tools/dashboard/session_monitor.py"]])
def test_code_the_reloader_does_not_watch_is_a_hand_over(paths):
    """Alone nothing would start; beside a watched file the new worker could
    start before this one is on disk. A touch after the whole set covers both."""
    assert su.actions_for(paths) == [su.HAND_OVER]
    assert su.announcement(paths) == "hand-over"


def test_what_the_start_runs_from_outside_the_reload_directories_is_known():
    """serve.sh runs it once; a hand-over would never run it again."""
    import re
    from pathlib import Path
    serve = (Path(su.__file__).resolve().parents[2] / "deploy" / "serve.sh").read_text()
    ran = {m.replace(".", "/") for m in re.findall(r"python3 -m (tools\.[\w.]+)", serve)}
    outside = {f"{m}.py" for m in ran if not f"{m}.py".startswith(su._RELOAD_DIRS)}
    assert outside == {"tools/portability.py"}
    assert all(path.startswith(su._START_ONLY) for path in outside)


@pytest.mark.parametrize("path", [
    "tools/test_guard.py", "tools/tests/test_test_guard.py", "tools/mcp_relay/tests/helper.py", "tools/conftest.py",
    "agents/tests/test_dispatcher.py", "conftest.py",
])
def test_a_file_only_tests_load_restarts_nothing(path):
    assert su.actions_for([path]) == [] and not su.needs_new_process(path)
    assert su.announcement([path]) == "no restart"


def test_no_running_code_imports_a_file_that_only_tests_load():
    """What makes that rule true: such a file would change without the process
    that runs it ever taking it up."""
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]

    def imported(path):
        """The repository files *path* may import, as dotted names say them."""
        package = path.relative_to(root).parent.parts
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = ".".join(package[:len(package) - node.level + 1]) if node.level else ""
                module = ".".join(part for part in (base, node.module) if part)
                names = [module, *(f"{module}.{alias.name}" for alias in node.names)]
            else:
                continue
            for name in names:
                file = root.joinpath(*name.split(".")).with_suffix(".py")
                if name.startswith(("tools.", "agents.")) and file.is_file():
                    yield file.relative_to(root).as_posix()

    files = [f for top in ("tools", "agents") for f in (root / top).rglob("*.py") if "node_modules" not in f.parts]
    running = [f for f in files if not su._only_tests_load(f.relative_to(root).as_posix())]
    wrong = {f.relative_to(root).as_posix(): bad for f in running
             if (bad := sorted({i for i in imported(f) if su._only_tests_load(i)}))}
    assert len(running) > 300 and not wrong, wrong


@pytest.mark.parametrize("paths, said", [
    (["tools/dashboard/static/app.js", "README.md"], "no restart"),
    (["tools/dashboard/server.py", "tools/test_guard.py"], "hand-over"),
    (["tools/dashboard/server.py", "agents/dispatcher.py"], "hand-over; the dispatcher restarts"),
    (["tools/dashboard/server.py", "tools/portability.py"], "full restart, about 2 minutes (because of tools/portability.py)"),
    (["docker-compose.yml", "agents/x.py"],
     "full restart of every service, but not of the terminals while a session is at work (because of docker-compose.yml)"),
    (["agents/Dockerfile", "README.md"], "no restart; ALL SESSION IMAGES are built anew, within a day; new sessions start on the present ones until then (because of agents/Dockerfile)"),
])
def test_a_landing_is_announced_from_the_same_table(paths, said):
    assert su.announcement(paths) == said


def test_the_compose_file_recreates():
    assert su.actions_for(["docker-compose.yml"]) == [su.RECREATE]


@pytest.mark.parametrize("path", [
    "deploy/Dockerfile", "deploy/requirements.txt", "deploy/requirements.webrtc.txt",
])
def test_node_image_inputs_rebuild_then_recreate(path):
    assert su.actions_for([path]) == [su.REBUILD_NODE_IMAGE, su.RECREATE]


def test_anything_else_needs_no_action():
    assert su.actions_for(["README.md", "musings/x.md", "deploy/recreate.sh"]) == []


def test_a_change_set_runs_each_action_once_in_order():
    paths = ["agents/dispatcher.py", "agents/x.py", "tools/data_paths.py", "deploy/serve.sh"]
    assert su.actions_for(paths) == [su.RESTART_DISPATCHER, su.RESTART_DASHBOARD]
    assert su.actions_for(paths[:3]) == [su.HAND_OVER, su.RESTART_DISPATCHER]
    paths = ["docker-compose.yml", "deploy/Dockerfile", "deploy/requirements.txt"]
    assert su.actions_for(paths) == [su.REBUILD_NODE_IMAGE, su.RECREATE]


def test_the_change_set_is_git_diff_name_only(fleet):
    checkout = fleet["checkout"]
    old = _git(checkout, "rev-parse", "HEAD~2").strip()
    new = _git(checkout, "rev-parse", "HEAD").strip()
    assert su.change_set(old, new) == ["f1.txt", "f2.txt"]


def test_a_recreate_skips_the_restarts_after_it_because_it_renews_every_service():
    """Compose alone renews only what changed: a dispatcher whose settings are
    the same would go on with the old code."""
    assert su.actions_for(["docker-compose.yml", "agents/x.py", "deploy/serve.sh"]) == [su.RECREATE]
    assert "--force-recreate" in apply_mod.COMMANDS[su.RECREATE]


# ── The phase, the helper and one update at a time (auto-ytkfd) ───────────

from tools.dashboard import software_update_apply as apply_mod  # noqa: E402


class _Proc:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


def _ok(cmd, **kw):
    return _Proc()


def _push(fleet, name, text="# changed\n"):
    seed = fleet["seed"]
    (seed / name).parent.mkdir(parents=True, exist_ok=True)
    _commit(seed, name, text)
    _git(seed, "push", "-q", str(fleet["origin"]), "master")


def test_an_update_with_no_actions_records_done(fleet):
    _push(fleet, "README.md")
    ran = []
    assert apply_mod.update("t", runner=lambda cmd, **kw: ran.append(cmd) or _Proc()) is True
    assert ran == []
    phase = su.update_status(fetch=False)["phase"]
    assert phase["phase"] == "done" and phase["actions"] == []
    assert _git(fleet["checkout"], "rev-parse", "--short=10", "HEAD").strip() == phase["to"]


def test_a_refused_update_records_failed_at_fetching(fleet):
    _push(fleet, "f9.txt")
    (fleet["checkout"] / "f0.txt").write_text("edited but uncommitted")
    assert apply_mod.update("t", runner=_ok) is False
    phase = su.phase()
    assert phase["phase"] == "failed" and phase["step"] == "fetching"
    assert "uncommitted" in phase["error"]


def test_an_agents_change_restarts_the_dispatcher_from_the_code_volume(fleet):
    _push(fleet, "agents/dispatcher.py")
    seen = []

    def runner(cmd, *, cwd, **kw):
        seen.append((cmd, cwd, su.phase()["phase"]))
        return _Proc()

    assert apply_mod.update("t", runner=runner) is True
    assert seen == [(["docker", "compose", "restart", "dispatcher"], str(fleet["checkout"]),
                     su.RESTART_DISPATCHER)]
    assert su.phase()["phase"] == "done" and su.phase()["actions"] == [su.RESTART_DISPATCHER]


def test_the_helper_runs_each_action_in_order_and_records_its_phase(fleet):
    seen = []

    def runner(cmd, *, cwd, **kw):
        seen.append((cmd, su.phase()["phase"]))
        return _Proc()

    actions = [su.REBUILD_NODE_IMAGE, su.RECREATE]
    assert apply_mod.run(actions, {"from": "a", "to": "b", "actions": actions}, runner=runner)
    assert seen == [(["docker", "compose", "build", "dashboard"], su.REBUILD_NODE_IMAGE),
                    (["sh", "deploy/recreate.sh", "--force-recreate"], su.RECREATE)]
    assert su.phase()["phase"] == "done"
    assert apply_mod.COMMANDS[su.RESTART_DISPATCHER] == ["docker", "compose", "restart", "dispatcher"]
    assert apply_mod.COMMANDS[su.RESTART_DASHBOARD] == ["docker", "compose", "restart", "dashboard"]


def test_the_helper_stops_at_a_failed_action_and_records_the_step(fleet):
    ran = []

    def runner(cmd, **kw):
        ran.append(cmd)
        return _Proc(1, stderr="build failed") if cmd[2] == "build" else _Proc()

    actions = [su.REBUILD_NODE_IMAGE, su.RECREATE]
    assert apply_mod.run(actions, {"from": "a", "to": "b", "actions": actions}, runner=runner) is False
    assert len(ran) == 1
    phase = su.phase()
    assert (phase["phase"], phase["step"], phase["error"]) == ("failed", su.REBUILD_NODE_IMAGE, "build failed")


def test_a_notify_during_a_running_update_is_applied_after_it(fleet):
    """A second update waits on the lock while the first runs its actions: no
    reset under them, nothing written to the phase, then it moves to the new tip."""
    import threading

    _push(fleet, "agents/dispatcher.py")
    first_tip = _git(fleet["seed"], "rev-parse", "HEAD").strip()
    in_action, release = threading.Event(), threading.Event()
    seen = {}

    def first_runner(cmd, **kw):
        in_action.set()
        release.wait(10)
        seen["head_during_actions"] = _git(fleet["checkout"], "rev-parse", "HEAD").strip()
        seen["phase_during_actions"] = su.phase()["phase"]
        return _Proc()

    first = threading.Thread(target=lambda: apply_mod.update("t", runner=first_runner))
    first.start()
    assert in_action.wait(10)

    _push(fleet, "agents/x.py")          # published while the first update runs
    second_tip = _git(fleet["seed"], "rev-parse", "HEAD").strip()
    second_done = threading.Event()
    second = threading.Thread(target=lambda: (apply_mod.update("t", runner=_ok), second_done.set()))
    second.start()
    assert not second_done.wait(0.5)     # waiting on the lock, not alongside
    release.set()
    first.join(10)
    second.join(10)

    assert seen["head_during_actions"] == first_tip
    assert seen["phase_during_actions"] == su.RESTART_DISPATCHER
    assert _git(fleet["checkout"], "rev-parse", "HEAD").strip() == second_tip
    phase = su.phase()
    assert phase["phase"] == "done" and phase["actions"] == [su.RESTART_DISPATCHER]


# ── The route starts the helper; it refuses what the guards refuse ─────────

def test_perform_update_starts_the_helper_as_the_code_volumes_owner(fleet, monkeypatch):
    _git(fleet["checkout"], "reset", "--hard", "-q", "HEAD~1")
    calls = []
    real_run = subprocess.run

    def fake_run(cmd, **kw):
        if cmd[0] == "git":
            return real_run(cmd, **kw)
        calls.append(cmd)
        return _Proc(stdout="autonomy-node:local\n" if cmd[1] == "inspect" else "cid\n")

    monkeypatch.setattr(su.subprocess, "run", fake_run)
    monkeypatch.setattr(su, "_socket_gid", lambda: 991)
    result = su.perform_update(automatic=True)

    assert result["started"] is True and result["updated"] is False and result["id"]
    inspect, run = calls
    assert inspect == ["docker", "inspect", "-f", "{{.Config.Image}}", "autonomy-dashboard-1"]
    assert run[:4] == ["docker", "run", "-d", "--rm"]
    assert run[run.index("--user") + 1] == "autonomy" and run[run.index("--group-add") + 1] == "991"
    for mount in ("/var/run/docker.sock:/var/run/docker.sock", "autonomy-code:/app", "autonomy-data:/app/data"):
        assert mount in run
    assert run[run.index("--entrypoint") + 1:] == [
        "python3", "autonomy-node:local", "-m", "tools.dashboard.software_update_apply",
        result["id"], "--automatic",
    ]
    # Nothing moved: that is the helper's, under the lock. That it was asked for shows already.
    status = su.update_status(fetch=False)
    assert status["behind"] == 1 and (status["phase"]["phase"], status["phase"]["id"]) == (su.ASKED, result["id"])


def test_perform_update_refuses_a_dirty_tree_without_starting_the_helper(fleet, monkeypatch):
    monkeypatch.setattr(su, "start_apply", lambda **kw: pytest.fail("no helper for a refused update"))
    (fleet["checkout"] / "f0.txt").write_text("edited but uncommitted")
    with pytest.raises(su.SoftwareUpdateError):
        su.perform_update()


@pytest.fixture
def behind(fleet, monkeypatch):
    """One update to get, and a helper that is only counted."""
    _git(fleet["checkout"], "reset", "--hard", "-q", "HEAD~1")
    started = []
    monkeypatch.setattr(su, "start_apply", lambda update_id, automatic=False: started.append(update_id))
    return {**fleet, "started": started}


def _as_asked(seconds_ago):
    record = su.phase()
    at = datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)
    su.record_phase(su.ASKED, **{**{k: v for k, v in record.items() if k != "phase"}, "at": at.strftime("%Y-%m-%dT%H:%M:%SZ")})


def test_the_menu_shows_an_update_from_the_tap_on(behind, monkeypatch):
    """SEEN: the menu, asked between the tap and the helper's first word, offered
    the same update again and never looked any more."""
    seen = []
    monkeypatch.setattr(su, "start_apply", lambda update_id, automatic=False: seen.append(su.update_status(fetch=False)["doing"]))
    result = su.perform_update()
    status = su.update_status(fetch=False)
    assert seen == [status["doing"]] and "Looking for" in status["doing"] and status["went_wrong"] is None
    # The helper takes over under the same id, to the end.
    assert apply_mod.update(result["id"], runner=_ok)
    status = su.update_status(fetch=False)
    assert (status["phase"]["phase"], status["phase"]["id"]) == ("done", result["id"])
    assert (status["doing"], status["went_wrong"], status["at_tip"]) == (None, None, True)


def test_a_helper_that_never_comes_is_said_after_a_while(behind):
    su.perform_update()
    _as_asked(su._COMES_WITHIN_S - 10)
    assert su.update_status(fetch=False)["doing"]
    _as_asked(su._COMES_WITHIN_S + 10)
    status = su.update_status(fetch=False)
    assert status["doing"] is None and "start it again" in status["went_wrong"] and status["can_update"]
    assert su.perform_update()["id"] == behind["started"][1]                # and it can be
    # Come late, but come: whoever holds the lock is under way, whatever the clock says.
    _as_asked(su._COMES_WITHIN_S + 10)
    with open(su.lock_path(), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert su.update_status(fetch=False)["doing"]


def test_an_update_that_cannot_be_started_says_so_in_the_menu(behind, monkeypatch):
    def broken(update_id, automatic=False):
        raise su.SoftwareUpdateError("could not start the update: no such container")

    monkeypatch.setattr(su, "start_apply", broken)
    with pytest.raises(su.SoftwareUpdateError, match="could not be started. Nothing was changed"):
        su.perform_update()
    status = su.update_status(fetch=False)
    assert (status["doing"], status["went_wrong"]) == (None, "It could not be started. Nothing was changed.")
    assert status["can_update"] and "no such container" in status["phase"]["error"]


def test_a_second_tap_starts_nothing(behind):
    """Also from another device, and while the first one's helper is still coming."""
    first = su.perform_update()
    again = su.perform_update()
    assert again["started"] and again["id"] == first["id"] and behind["started"] == [first["id"]]
    with open(su.lock_path(), "a") as lock:                                   # it came and works
        fcntl.flock(lock, fcntl.LOCK_EX)
        su.record_phase(su.RECREATE, id=first["id"])
        before = su.phase()
        (behind["checkout"] / "f0.txt").write_text("the running one is just writing it")
        assert su.perform_update()["id"] == first["id"]
        assert su.phase() == before and behind["started"] == [first["id"]]


def test_two_taps_in_the_same_moment_start_one_update(behind):
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(6) as pool:
        ids = {result["id"] for result in pool.map(lambda _: su.perform_update(), range(6))}
    assert behind["started"] == list(ids) and len(ids) == 1


@pytest.mark.parametrize("how", ["waits", "automatic"])
def test_one_that_waits_its_turn_writes_nothing_over_the_running_one(behind, how, monkeypatch):
    with open(su.lock_path(), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        su.record_phase(su.RECREATE, id="runs")
        before = su.phase()
        result = su.perform_update(**{how: True})
        assert result["id"] != "runs" and behind["started"] == [result["id"]] and su.phase() == before
        monkeypatch.setattr(su, "start_apply", lambda *a, **kw: (_ for _ in ()).throw(su.SoftwareUpdateError("no")))
        with pytest.raises(su.SoftwareUpdateError):
            su.perform_update(**{how: True})
        assert su.phase() == before


@pytest.mark.parametrize("remote", [False, True])
def test_only_a_person_s_own_tap_is_answered_by_the_running_one(monkeypatch, remote):
    from starlette.requests import Request
    from tools.dashboard import remote_api, server

    asked = []
    monkeypatch.setattr(server.api_auth, "require_authenticated_api_caller", lambda request: None)
    monkeypatch.setattr(su, "perform_update", lambda **kw: asked.append(kw) or {"started": True, "id": "t"})
    scope = {"type": "http", "method": "POST", "path": "/api/software/update", "headers": [],
             **({remote_api.SCOPE_KEY: {"kind": remote_api.FLEET}} if remote else {})}
    handler = getattr(server.api_software_update, "__wrapped__", server.api_software_update)
    assert asyncio.run(handler(Request(scope))).status_code == 200
    assert asked == [{"waits": remote}]


def test_a_helper_that_cannot_start_is_an_error(fleet, monkeypatch):
    monkeypatch.setattr(su.subprocess, "run", lambda cmd, **kw: _Proc(1, stderr="no such container"))
    with pytest.raises(su.SoftwareUpdateError, match="no such container"):
        su.start_apply("t")


# ── the session images' refresh after every update (auto-eamj8) ──────────

def _refresh(monkeypatch, results, seen):
    from agents.image_builder import REFRESH_PHASES

    def refresh(*, repo_root, on_phase, background):
        for name in REFRESH_PHASES:
            on_phase(name)
            seen.append(su.phase()["phase"])
        return results

    monkeypatch.setattr(apply_mod.image_builder, "refresh", refresh)


def test_session_image_refresh_runs_after_the_actions_and_records_its_phases(fleet, monkeypatch):
    from agents.image_builder import BuildResult

    seen = []
    _refresh(monkeypatch, [BuildResult("", "base", "autonomy-session,…", "built"),
                           BuildResult("autonomy", "dev", "autonomy/dev", "skipped")], seen)
    actions = [su.RESTART_DISPATCHER]
    assert apply_mod.run(actions, {"id": "t", "from": "a", "to": "b", "actions": actions},
                         runner=_ok) is True
    assert seen == ["rebuild_base_images", "rebuild_workspace_images"]
    assert su.phase()["phase"] == "done"


@pytest.mark.parametrize("failed, step", [
    (("", "base", "autonomy-session,…", "failed", "apt failed"), "rebuild_base_images"),
    (("autonomy", "dev", "autonomy/dev", "failed", "pull access denied"), "rebuild_workspace_images"),
])
def test_session_image_refresh_failure_is_the_updates_failed_step(fleet, monkeypatch, failed, step):
    from agents.image_builder import BuildResult

    _refresh(monkeypatch, [BuildResult(*failed)], [])
    assert apply_mod.run([], {"id": "t", "from": "a", "to": "b", "actions": []}, runner=_ok) is False
    phase = su.phase()
    assert (phase["phase"], phase["step"]) == ("failed", step)
    assert failed[2] in phase["error"] and failed[4] in phase["error"]


# ── The platform's managed clones follow the deployed commit (auto-7hfrn check 4) ──

@pytest.fixture
def platform(tmp_path, monkeypatch):
    """A platform checkout (detached at a commit no branch names) and a
    repos dir holding a managed clone of it and one of another repository."""
    from agents import workspace_manager as wm

    upstream = tmp_path / "upstream.git"
    seed = tmp_path / "pseed"
    _git(tmp_path, "init", "-q", "-b", "master", str(seed))
    _identity(seed)
    _commit(seed, "a.txt", "a")
    _git(tmp_path, "clone", "-q", "--bare", str(seed), str(upstream))
    url = "https://github.com/auto-network/autonomy.git"

    checkout = tmp_path / "app"
    _git(tmp_path, "clone", "-q", str(upstream), str(checkout))
    _identity(checkout)
    _git(checkout, "remote", "set-url", "origin", url)
    _git(checkout, "checkout", "-q", "--detach")
    _commit(checkout, "deployed.txt", "dev")                 # HEAD: on no branch
    deployed = _git(checkout, "rev-parse", "HEAD").strip()

    repos = tmp_path / "repos"
    clone = repos / "github-autonomy" / "auto-network" / "autonomy.git"
    other = repos / "github-autonomy" / "acme" / "app.git"
    # SJC-2's shapes (2026-11-29): the checkout follows the https URL, the
    # clone's origin is the SSH alias.
    for path, origin in ((clone, "git@github-autonomy:auto-network/autonomy.git"),
                         (other, "git@github-autonomy:acme/app.git")):
        _git(tmp_path, "clone", "-q", "--bare", str(upstream), str(path))
        _git(path, "remote", "set-url", "origin", origin)
    monkeypatch.setattr(wm, "REPO_ROOT", checkout)
    monkeypatch.setattr(wm, "REPOS_DIR", repos)
    wm._platform_identity_memo.clear()
    wm._clone_target_repo_memo.clear()
    yield {"wm": wm, "repos": repos, "clone": clone, "other": other, "deployed": deployed}
    wm._platform_identity_memo.clear()
    wm._clone_target_repo_memo.clear()


def test_the_platform_clone_moves_to_the_deployed_commit_with_its_marker(platform):
    wm, clone, other = platform["wm"], platform["clone"], platform["other"]
    before_other = _git(other, "rev-parse", "master").strip()
    moved = wm.sync_platform_clones_to_checkout(repos_dir=platform["repos"])
    assert moved == [(clone, "master", platform["deployed"])]
    assert _git(clone, "rev-parse", "master").strip() == platform["deployed"]
    assert _git(clone, "rev-parse", "refs/dashboard/synced-source/master").strip() == platform["deployed"]
    assert _git(other, "rev-parse", "master").strip() == before_other   # not the platform's


def test_a_launch_keeps_the_synced_clone_on_the_deployed_commit(platform):
    """The launch-time refresh preserves a branch that carries its synced-source marker."""
    wm, clone = platform["wm"], platform["clone"]
    wm.sync_platform_clones_to_checkout(repos_dir=platform["repos"])
    _git(clone, "update-ref", "refs/remotes/origin/master", _git(clone, "rev-parse", "master~1").strip())
    wm._refresh_local_branch_from_remote(clone, "master")
    assert _git(clone, "rev-parse", "master").strip() == platform["deployed"]


def test_the_update_moves_the_clones_before_its_actions_and_records_the_phase(fleet):
    seed = fleet["seed"]
    (seed / "agents").mkdir()
    _commit(seed, "agents/dispatcher.py", "# changed\n")
    _git(seed, "push", "-q", str(fleet["origin"]), "master")
    order = []

    def sync_clones():
        order.append(("sync", su.phase()["phase"]))

    def runner(cmd, **kw):
        order.append(("action", su.phase()["phase"]))
        return type("P", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    from tools.dashboard import software_update_apply as apply_mod

    assert apply_mod.update("t", runner=runner, sync_clones=sync_clones) is True
    assert order == [("sync", "managed_clone"), ("action", su.RESTART_DISPATCHER)]
    assert su.phase()["phase"] == "done"


def test_a_clone_that_cannot_move_fails_the_update_at_that_step(fleet):
    from agents import workspace_manager as wm
    from tools.dashboard import software_update_apply as apply_mod

    seed = fleet["seed"]
    (seed / "agents").mkdir()
    _commit(seed, "agents/dispatcher.py", "# changed\n")
    _git(seed, "push", "-q", str(fleet["origin"]), "master")
    ran = []

    def broken():
        raise wm.WorkspaceError("git fetch /app HEAD:refs/tmp_sync failed")

    assert apply_mod.update("t", runner=lambda cmd, **kw: ran.append(cmd), sync_clones=broken) is False
    phase = su.phase()
    assert (phase["phase"], phase["step"]) == ("failed", "managed_clone") and ran == []


def test_the_hand_over_touches_a_watched_file_and_leaves_the_checkout_clean(fleet):
    """The helper's own command, in a checkout: a new modification time, the
    same content, nothing for the next update to refuse."""
    import os
    import subprocess
    from tools.dashboard import software_update_apply as apply_mod
    checkout = fleet["checkout"]
    assert apply_mod.COMMANDS[su.HAND_OVER][-1].startswith(su._RELOAD_DIRS)
    os.utime(checkout / "f1.txt", (1, 1))
    subprocess.run([*apply_mod.COMMANDS[su.HAND_OVER][:-1], "f1.txt"], cwd=checkout, check=True)
    assert (checkout / "f1.txt").stat().st_mtime > 1
    assert _git(checkout, "status", "--porcelain").strip() == ""


def test_serve_sh_watches_every_reload_directory():
    """actions_for() skips a restart only for directories serve.sh actually
    hot-reloads; the two lists must agree, or a change is never picked up."""
    from pathlib import Path
    serve = (Path(__file__).resolve().parents[3] / "deploy" / "serve.sh").read_text()
    for d in su._RELOAD_DIRS:
        assert f"--reload-dir {d.rstrip('/')}" in serve, d


# ── The Python a node's image is built with ────────────────────────────────

@pytest.mark.parametrize("env, asked, runs, would, moves", [
    ("", "python:3.12-slim", "3.12", "3.12", True),
    ("AUTONOMY_BASE_IMAGE=mine:3.14t\n", "mine:3.14t", "3.14t", "3.14t", True),
    ("", "python:3.12-slim", "3.14t", "3.12", False),       # .env lost its line: it would not start
    ("", "python:3.12-slim", "3.12", "", False),            # it can't be told
])
def test_the_node_is_not_rebuilt_on_another_python(fleet, env, asked, runs, would, moves):
    (fleet["seed"] / "deploy").mkdir()
    _push(fleet, "deploy/Dockerfile", "ARG BASE_IMAGE=python:3.12-slim\nFROM ${BASE_IMAGE}\n")
    (fleet["checkout"] / ".env").write_text(env)
    before, ran = _git(fleet["checkout"], "rev-parse", "HEAD"), []

    def runner(cmd, **_kw):
        ran.append(cmd)
        if cmd[1] == "exec":
            return _Proc(stdout=runs + "\n")
        if cmd[1] == "run":
            assert cmd[cmd.index("--entrypoint") + 2] == asked
            return _Proc(stdout=would + "\n") if would else _Proc(1)
        return _Proc()

    assert apply_mod.update("t", runner=runner, sync_clones=lambda: None) is moves
    assert (_git(fleet["checkout"], "rev-parse", "HEAD") != before) is moves
    assert (["docker", "compose", "build", "dashboard"] in ran) is moves
    if not moves:
        assert su.phase()["step"] == su.REBUILD_NODE_IMAGE and "Nothing was changed" in su.phase()["error"]
