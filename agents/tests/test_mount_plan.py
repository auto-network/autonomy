"""Unit tests for the mount_plan module (bead auto-vm8qh acceptance criteria).
Criterion 1 (byte-identical golden argv) lives in test_session_launcher.py."""
import os
import sys
import pytest
from agents import mount_plan as mp


def _spec(source, container_spec, origin=mp.Origin.HOST, required=True):
    return mp.MountSpec(source=source, container_spec=container_spec,
                        origin=origin, required=required)


# ── criterion 6: ONE mutator; override wins & moves to end; fill never overrides ──
def test_single_mutator_override_wins_and_moves_to_end():
    plan = mp.MountPlan()
    plan.set(_spec("/a", "/dest"))
    plan.set(_spec("/b/other", "/other"))
    plan.set(_spec("/b", "/dest:ro"))                       # replace=True (default)
    assert [s.dest for s in plan.specs()] == ["/other", "/dest"]
    d = [s for s in plan.specs() if s.dest == "/dest"][0]
    assert d.source == "/b" and d.container_spec == "/dest:ro"

def test_single_mutator_fill_if_absent_does_not_override_caller():
    plan = mp.MountPlan()
    plan.set(_spec("/caller", "/dest"))                     # caller override
    plan.set(_spec("/capability", "/dest"), replace=False)  # fill -> skipped
    assert [s.source for s in plan.specs()] == ["/caller"]

def test_only_one_mutation_api():
    assert not hasattr(mp.MountPlan, "setdefault")


# ── finding 1: origin is DERIVED from the source path, never hand-labelled ──
def test_classify_origin_is_path_derived():
    assert mp._DATA_ROOT is not None
    # a platform worktree/clone under DATA_ROOT must be NODE (else it fabricates)
    assert mp.classify_origin(os.path.join(str(mp._DATA_ROOT), "worktrees", "s", "r")) is mp.Origin.NODE
    assert mp.classify_origin(os.path.join(str(mp._REPO_ROOT), "agents", "x")) is mp.Origin.NODE
    assert mp.classify_origin("/dev/null") is mp.Origin.DEVICE
    assert mp.classify_origin("/opt/vendor/vuln-diff") is mp.Origin.HOST

def test_mount_spec_factory_derives_origin():
    s = mp.mount_spec(os.path.join(str(mp._DATA_ROOT), "worktrees", "x"), "/workspace/x")
    assert s.origin is mp.Origin.NODE


# ── socket refusal over the FULL plan (incl. appended specs) ──
def test_socket_refused_over_full_plan():
    topo = mp.NodeTopology(is_host_process=True)
    plan = mp.MountPlan()
    plan.set(_spec("/ok", "/data/ok"))
    plan.set(_spec("/var/run/docker.sock", "/startup.sock"))
    with pytest.raises(mp.SocketMountRefused):
        mp.mount_args(plan, topo)


# ── criterion 4: resolve() never touches the filesystem for NODE-origin ──
def test_resolve_node_origin_never_touches_filesystem(monkeypatch):
    """A NODE-origin path names a volume, not a local file, so resolving one
    on a machine where that path does not exist must still work.

    The probes RECORD and delegate; they do not raise. ``os.stat`` and
    ``os.path.exists`` are process-global, and in an xdist worker they are
    called by machinery that is not this test -- pytest's own reporting, the
    execnet channel, coverage. A raise from inside one of those killed the
    worker outright: the item never reported and the whole run ended in
    INTERNALERROR (`assert not crashitem`), which reads as a harness fault
    rather than a test failure. Recording proves the same property and names
    the caller when it fails.
    """
    touches = []

    def _record(name, real):
        def probe(*args, **kwargs):
            caller = sys._getframe(1)
            if caller.f_globals.get("__name__") == mp.__name__:
                touches.append(f"{name}{args!r} from {mp.__name__}:{caller.f_lineno}")
            return real(*args, **kwargs)
        return probe

    monkeypatch.setattr(os.path, "exists", _record("os.path.exists", os.path.exists))
    monkeypatch.setattr(os, "stat", _record("os.stat", os.stat))
    monkeypatch.setattr(os.path, "isdir", _record("os.path.isdir", os.path.isdir))
    topo = mp.NodeTopology(
        is_host_process=False,
        volumes=(mp.NodeVolume(name="autonomy-state", mount_point="/app/data"),),
    )
    r = mp.resolve(_spec("/app/data/.beads", "/data/.beads", origin=mp.Origin.NODE), topo)
    assert r.volume == "autonomy-state" and r.subpath == ".beads"
    assert touches == [], "resolve touched the filesystem: " + "; ".join(touches)


# ── deepest node root wins (/app/data before /app) ──
def test_resolve_picks_deepest_node_root():
    topo = mp.NodeTopology(
        is_host_process=False,
        volumes=(mp.NodeVolume(name="autonomy-code", mount_point="/app"),
                 mp.NodeVolume(name="autonomy-state", mount_point="/app/data")),
    )
    r = mp.resolve(_spec("/app/data/agent-runs/x", "/workspace/output", origin=mp.Origin.NODE), topo)
    assert r.volume == "autonomy-state" and r.subpath == "agent-runs/x"


# ── criterion 5 (rewritten per ruling B): Docker 25/API 1.45 floor, NO fallback ──
def test_emit_volume_subpath_when_supported():
    topo = mp.NodeTopology(
        is_host_process=False, volume_subpath=True,
        volumes=(mp.NodeVolume(name="autonomy-state", mount_point="/app/data"),),
    )
    plan = mp.MountPlan()
    plan.set(_spec("/app/data/agent-runs/x", "/workspace/output", origin=mp.Origin.NODE))
    assert mp.mount_args(plan, topo) == [
        "--mount",
        "type=volume,src=autonomy-state,dst=/workspace/output,volume-subpath=agent-runs/x",
    ]


def test_emit_volume_nocopy_for_a_read_only_file_over_an_image_file():
    spec = mp.MountSpec("/app/agents/session-entrypoint.sh", "/usr/local/bin/autonomy-entrypoint.sh:ro",
                        mp.Origin.NODE, volume_nocopy=True)
    volume = mp.NodeVolume("autonomy-code", "/app", "/var/lib/docker/volumes/autonomy-code/_data")
    topo = mp.NodeTopology(is_host_process=False, volumes=(volume,))
    resolved = mp.resolve(spec, topo)
    assert mp.emit(resolved, topo) == [
        "--mount",
        "type=volume,src=autonomy-code,dst=/usr/local/bin/autonomy-entrypoint.sh,"
        "volume-subpath=agents/session-entrypoint.sh,volume-nocopy,readonly",
    ]
    older_topo = mp.NodeTopology(is_host_process=False, volumes=(volume,), volume_subpath=False)
    assert mp.emit(mp.resolve(spec, older_topo), older_topo) == [
        "--mount",
        "type=bind,src=/var/lib/docker/volumes/autonomy-code/_data/agents/session-entrypoint.sh,"
        "dst=/usr/local/bin/autonomy-entrypoint.sh,readonly",
    ]

def test_pre_1_45_host_path_bind_fallback():
    """Pre-1.45: bind the SPECIFIC subpath by the volume's cached host path —
    exposes only that subdir, never the whole volume (and no --mount type=volume)."""
    topo = mp.NodeTopology(
        is_host_process=False, volume_subpath=False,
        volumes=(mp.NodeVolume(
            name="autonomy-state", mount_point="/app/data",
            host_source="/var/lib/docker/volumes/autonomy-state/_data"),),
    )
    plan = mp.MountPlan()
    plan.set(_spec("/app/data/.beads", "/data/.beads:ro", origin=mp.Origin.NODE))
    args = mp.mount_args(plan, topo)
    # --mount type=bind, NOT -v: the daemon REFUSES a missing source (verified on
    # sjc-2), so the fallback cannot fabricate an empty dir the way -v would — the
    # no-fabrication contract that makes it equivalent to volume-subpath.
    assert args == [
        "--mount",
        "type=bind,src=/var/lib/docker/volumes/autonomy-state/_data/.beads,"
        "dst=/data/.beads,readonly",
    ]
    assert "-v" not in args                       # never the fabricating -v
    assert "type=volume" not in " ".join(args)    # never a whole-volume mount

def test_pre_1_45_refuses_only_when_host_path_unknown():
    """Refusal is the EDGE (no host Source to build the safe fallback from), never
    a whole-volume mount. No MountArgs/whole-volume code path exists."""
    topo = mp.NodeTopology(
        is_host_process=False, volume_subpath=False,
        volumes=(mp.NodeVolume(name="autonomy-state", mount_point="/app/data"),),  # host_source=""
    )
    plan = mp.MountPlan()
    plan.set(_spec("/app/data/.beads", "/data/.beads", origin=mp.Origin.NODE))
    with pytest.raises(mp.VolumeSubpathUnsupported):
        mp.mount_args(plan, topo)
    assert not hasattr(mp, "MountArgs")


# ── criterion 7: Path.home() is a NODE-scoped root ──
def test_classify_origin_home_is_node():
    import pathlib
    assert mp.classify_origin(str(pathlib.Path.home() / ".codex" / "skills")) is mp.Origin.NODE


# ── topology discovered once, cached (a live node's mounts can't change) ──
def test_topology_discovered_once_and_cached(monkeypatch):
    mp.reset_topology_cache()
    calls = []
    def fake():
        calls.append(1)
        return mp.NodeTopology(is_host_process=True)
    monkeypatch.setattr(mp, "_discover_topology_uncached", fake)
    mp.discover_topology(); mp.discover_topology(); mp.discover_topology()
    assert len(calls) == 1
    mp.reset_topology_cache()


def test_optional_tool_home_mount_resolves_to_volume_on_containerized_node():
    """auto-vm8qh criterion 7: a Codex skills mount under Path.home() classifies
    NODE and resolves to the home volume on a containerized node — NOT raw -v that
    would fabricate an empty host path."""
    import pathlib
    home = str(pathlib.Path.home())
    topo = mp.NodeTopology(
        is_host_process=False,
        volumes=(mp.NodeVolume("autonomy-home", home,
                               host_source="/var/lib/docker/volumes/autonomy-home/_data"),),
    )
    s = mp.mount_spec(home + "/.codex/skills", "/home/agent/.codex/skills:ro")
    assert s.origin is mp.Origin.NODE
    r = mp.resolve(s, topo)
    assert r.volume == "autonomy-home" and r.host_source is None and r.subpath == ".codex/skills"


# ── auto-fteke: strict-bind provenance is DECLARED, never inferred by path ────
def test_bind_refuse_missing_spec_emits_mount_bind_not_v():
    """A container_spec marked BindRefuseMissing emits --mount type=bind
    (refuse-missing), never -v — regardless of the source path's spelling."""
    topo = mp.NodeTopology(is_host_process=False, volume_subpath=True)
    plan = mp.MountPlan()
    plan.set(mp.mount_spec(
        "/tmp/daemon-host-source/anchore/license.yaml",
        mp.BindRefuseMissing("/etc/x:ro")))
    args = mp.mount_args(plan, topo, {"/tmp/daemon-host-source/anchore/license.yaml"})
    assert args == [
        "--mount",
        "type=bind,src=/tmp/daemon-host-source/anchore/license.yaml,dst=/etc/x,"
        "bind-propagation=rslave,readonly",
    ]
    assert "-v" not in args


def test_plain_container_spec_stays_byte_identical_v():
    """An ordinary (non-workspace) caller mount stays byte-identical -v."""
    topo = mp.NodeTopology(is_host_process=False)
    plan = mp.MountPlan()
    plan.set(mp.mount_spec("/opt/vendor/thing", "/opt/thing:ro"))
    assert mp.mount_args(plan, topo) == ["-v", "/opt/vendor/thing:/opt/thing:ro"]


def test_marker_rides_dict_update_and_is_read_by_mount_spec(tmp_path):
    """The str marker survives dict.update() (the server.py merge pattern) and is
    picked up by mount_spec — provenance follows the value, not the path."""
    merged: dict = {}
    merged.update({"/src/a": mp.BindRefuseMissing("/dst/a:ro")})
    merged.update({"/src/b": "/dst/b:ro"})   # a plain caller mount
    topo = mp.NodeTopology(is_host_process=True)
    plan = mp.MountPlan()
    for h, spec in merged.items():
        plan.set(mp.mount_spec(h, spec))
    args = mp.mount_args(plan, topo, {"/src/a"})
    assert "--mount" in args and (
        "type=bind,src=/src/a,dst=/dst/a,bind-propagation=rslave,readonly" in args)
    assert "-v" in args and "/src/b:/dst/b:ro" in args


def test_coincidental_node_frame_symlink_at_source_cannot_flip_emission(tmp_path):
    """A host-frame Source is never filesystem-resolved in the node frame: even a
    real node-local symlink AT the source path can't change --mount type=bind,
    because the property is declared on the spec, not inferred from the path."""
    # a genuine node-frame symlink at the (coincidental) source path
    (tmp_path / "daemon-host-source" / "anchore").mkdir(parents=True)
    (tmp_path / "node-only-other").mkdir()
    (tmp_path / "daemon-host-source" / "anchore" / "x").symlink_to(tmp_path / "node-only-other")
    topo = mp.NodeTopology(is_host_process=False)
    plan = mp.MountPlan()
    src = str(tmp_path / "daemon-host-source" / "anchore" / "x")
    plan.set(mp.mount_spec(src, mp.BindRefuseMissing("/opt/x:ro")))
    args = mp.mount_args(plan, topo)
    assert args[0] == "--mount" and args[1].startswith("type=bind,")
    assert "-v" not in args


@pytest.mark.parametrize("root_attr", ["_DATA_ROOT", "_REPO_ROOT"])
def test_workspace_marker_forces_host_bind_despite_node_root_collision(monkeypatch, root_attr):
    """The translated daemon-host source STRING may lexically fall under a node
    root (a custom docker data-root under /app/data). Without forcing Origin.HOST
    on the marker, mount_spec would classify NODE, resolve would map it to the
    autonomy-data volume and emit type=volume, dropping the strict bind. The
    marker must force a literal host bind regardless of the collision."""
    monkeypatch.setattr(mp, root_attr, "/app/data")
    topo = mp.NodeTopology(
        is_host_process=False, volume_subpath=True,
        volumes=(mp.NodeVolume("autonomy-data", "/app/data", host_source="/hostdata"),
                 mp.NodeVolume("autonomy-orgs", "/app/orgs",
                     host_source="/app/data/docker/volumes/autonomy-orgs/_data")))
    src = "/app/data/docker/volumes/autonomy-orgs/_data/anchore/x"
    plan = mp.MountPlan()
    plan.set(mp.mount_spec(src, mp.BindRefuseMissing("/opt/x:ro")))
    args = mp.mount_args(plan, topo, {src})
    joined = " ".join(args)
    assert args == ["--mount",
                    f"type=bind,src={src},dst=/opt/x,bind-propagation=rslave,readonly"]
    assert "type=volume" not in joined and "autonomy-data" not in joined
    assert "-v" not in args


# ── host-terminal carve-out (auto-wmsp9, graph://89d3c8df-544 S4) ──
def test_socket_carve_out_is_off_by_default():
    assert mp.MountPlan().allow_docker_socket is False


def test_plan_with_carve_out_emits_the_socket_bind_once():
    topo = mp.NodeTopology(is_host_process=False, network="autonomy_default")
    plan = mp.MountPlan(allow_docker_socket=True)
    plan.set(mp.mount_spec("/var/run/docker.sock", "/var/run/docker.sock"))
    argv = mp.mount_args(plan, topo)
    assert argv == ["-v", "/var/run/docker.sock:/var/run/docker.sock"]


def test_carve_out_is_code_only():
    """No Setting can reach the carve-out: the only non-test source line that
    enables it is the launcher's host_terminal keyword, and no Settings schema
    declares a field of either name."""
    import pathlib
    import re

    root = pathlib.Path(mp._REPO_ROOT)
    setters = []
    for sub in ("agents", "tools"):
        for path in (root / sub).rglob("*.py"):
            if "tests" in path.parts or path.name.startswith("test_"):
                continue
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if re.search(r"allow_docker_socket\s*=(?!=)", line) and "def " not in line:
                    setters.append((str(path.relative_to(root)), line.strip()))
    assert sorted(setters) == sorted([
        ("agents/mount_plan.py", "self.allow_docker_socket = allow_docker_socket"),
        ("agents/session_launcher.py", "plan = MountPlan(allow_docker_socket=allow_docker_socket)"),
        ("agents/session_launcher.py", "allow_docker_socket=host_terminal,"),
    ]), setters

    # The workspace Setting schemas refuse unknown fields, so a replicated
    # autonomy.workspace row cannot carry either name.
    from tools.graph.schemas.workspace import WorkspaceV1, WorkspaceV2
    for schema in (WorkspaceV1, WorkspaceV2):
        fields = set(schema._required) | set(schema._optional_types)
        assert "image" in fields
        assert not fields & {"host_terminal", "allow_docker_socket"}



def test_private_bind_emits_no_propagation_workspace_bind_keeps_rslave():
    """A workspace bind whose source mount propagates keeps rslave (NFS
    remounts reach it live); the host terminal's read-only home is a
    PrivateBind and never propagates, even on a propagating mount."""
    topo = mp.NodeTopology(is_host_process=False)
    plan = mp.MountPlan()
    plan.set(mp.mount_spec("/root", mp.PrivateBind("/host-home:ro")))
    plan.set(mp.mount_spec("/srv/ws", mp.BindRefuseMissing("/workspace/ws")))
    assert mp.propagation_sources(plan, topo) == ["/srv/ws"]
    assert mp.mount_args(plan, topo, {"/root", "/srv/ws"}) == [
        "--mount", "type=bind,src=/root,dst=/host-home,readonly",
        "--mount", "type=bind,src=/srv/ws,dst=/workspace/ws,bind-propagation=rslave",
    ]


def test_workspace_bind_on_a_private_mount_is_emitted_without_rslave():
    """auto-b0326: docker refuses rslave on a private source mount ("path X is
    mounted on / but it is not a shared or slave mount", every source on a
    stock WSL2 node). A source the daemon-frame probe did not find
    propagating, or an unrunnable probe (empty set), binds private."""
    topo = mp.NodeTopology(is_host_process=False)
    plan = mp.MountPlan()
    plan.set(mp.mount_spec("/home/tester/ws", mp.BindRefuseMissing("/workspace/ws:ro")))
    plan.set(mp.mount_spec("/mnt/nas/data", mp.BindRefuseMissing("/data")))
    assert mp.mount_args(plan, topo, {"/mnt/nas/data"}) == [
        "--mount", "type=bind,src=/home/tester/ws,dst=/workspace/ws,readonly",
        "--mount", "type=bind,src=/mnt/nas/data,dst=/data,bind-propagation=rslave",
    ]
    assert "bind-propagation" not in " ".join(mp.mount_args(plan, topo))


# ── the node's primary network is its Compose network, never the lease network ──
def test_primary_network_is_the_dashboard_alias_network_not_the_lease_network(monkeypatch):
    """auto-czoc0 review: the dashboard also joins autonomy_leases, which sorts
    before autonomy_default in docker's inspect map. Sessions must still launch
    on the network where the node carries its ``dashboard`` alias."""
    import json
    import subprocess

    networks = {  # docker serializes the map with sorted keys
        "autonomy_leases": {"Aliases": [], "DNSNames": ["dashboard-1", "abc123"], "GwPriority": -1},
        "autonomy_default": {"Aliases": ["dashboard"],
                             "DNSNames": ["dashboard-1", "dashboard", "abc123"], "GwPriority": 0},
    }

    def fake_run(argv, **kwargs):
        fmt = argv[argv.index("--format") + 1]
        payload = networks if "Networks" in fmt else []
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr(mp.subprocess, "run", fake_run)
    monkeypatch.setattr(mp, "_own_container_id", lambda: "abc123")
    mp.reset_topology_cache()
    try:
        assert mp._own_primary_network("abc123") == "autonomy_default"
        assert mp.discover_topology().network == "autonomy_default"
        # With no alias anywhere, the lease network is still never chosen.
        for endpoint in networks.values():
            endpoint["Aliases"], endpoint["DNSNames"] = [], []
        assert mp._own_primary_network("abc123") == "autonomy_default"
        del networks["autonomy_default"]
        assert mp._own_primary_network("abc123") == ""
    finally:
        mp.reset_topology_cache()
