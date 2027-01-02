"""Container launches are unchanged by the launch-preparation extraction
(auto-tyscf): for a fixed workspace and session, the docker run argv, its
env and the content of every file it mounts equal what master's
launch_session produced, for a Claude and a Codex workspace.

The expectation is a golden record taken from master's code before the
extraction (``golden/launch_preparation.json``, committed; a missing one
fails). Everything that varies by
machine or by run is pinned or normalized: the home directory, the node
topology, the clock, the session token, and the temporary, repository and
data paths.
"""

from __future__ import annotations

import json
from datetime import datetime as _real_datetime
from datetime import timezone
from pathlib import Path

import pytest

from agents import mount_plan, session_launcher
from agents.tests.test_session_launcher import (  # noqa: F401 - autouse fixtures
    captured_run, fake_crosstalk, neutralize_launch_preflight, platform_snapshot,
    signin_deliveries,
)

GOLDEN = Path(__file__).parent / "golden" / "launch_preparation.json"
FROZEN = _real_datetime(2026, 11, 6, 23, 0, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _the_operator_said_yes(monkeypatch):
    """What a start is asked about is tests/test_machine_reach.py's."""
    from agents import machine_reach
    monkeypatch.setattr(machine_reach, "require", lambda *_, **__: None)


class _FrozenDatetime(_real_datetime):
    @classmethod
    def now(cls, tz=None):
        return FROZEN if tz is not None else FROZEN.replace(tzinfo=None)


@pytest.fixture
def pinned(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".codex" / "skills").mkdir(parents=True)
    (home / ".codex" / "config.toml").write_text('model = "gpt-5.6-sol"\n')
    monkeypatch.setenv("HOME", str(home))
    # The data root (beads tracker, uploads) and the tracker credentials are
    # this machine's; pin them so the record holds on any machine.
    data = tmp_path / "data"
    (data / ".beads" / "orgs" / "autonomy").mkdir(parents=True)
    (data / ".beads" / "orgs" / "autonomy" / "metadata.json").write_text("{}")
    monkeypatch.setattr(session_launcher, "DATA_ROOT", data)
    # The beads tracker resolves through its store variable (resolve_store).
    monkeypatch.setenv("BEADS_DIR", str(data / ".beads"))
    monkeypatch.setattr(session_launcher, "_beads_credential_env_args",
                        lambda org: ["-e", f"BEADS_DOLT_SERVER_USER=user-{org}"])
    monkeypatch.setattr(session_launcher, "_beads_credential_secret_env",
                        lambda org: {"BEADS_DOLT_PASSWORD": f"pw-{org}"})
    monkeypatch.setattr(session_launcher, "datetime", _FrozenDatetime)
    monkeypatch.setattr(session_launcher.secrets, "token_urlsafe", lambda n=32: "TOKEN")
    monkeypatch.setattr(mount_plan, "discover_topology",
                        lambda: mount_plan.NodeTopology(is_host_process=True))
    monkeypatch.setattr(session_launcher, "_resolve_credentials",
                        lambda **kw: {"type": "token", "token": "tok-xyz"})
    monkeypatch.setattr(session_launcher, "_resolve_credential",
                        lambda key, group_id=None: f"resolved-{key}")
    from tools.graph import harness_credentials
    monkeypatch.setattr(harness_credentials, "signins_via_dashboard", lambda: False)
    monkeypatch.setattr(session_launcher, "choose", lambda harness, **kw: (None, None))
    from agents import session_memory
    monkeypatch.setattr(session_memory, "resolve",
                        lambda *_a: session_memory.Limit(12288, "machine"))
    primer = tmp_path / "CLAUDE.md"
    primer.write_text("# primer\n")
    startup = tmp_path / "startup.sh"
    startup.write_text("#!/bin/sh\necho setup\n")
    return tmp_path, primer, startup


def _normalize(value: str, tmp: Path) -> str:
    return value.replace(str(tmp), "<TMP>")


def _mounted_files(cmd: list[str], tmp: Path) -> dict[str, str]:
    """The content of every mounted file the launch wrote (under tmp)."""
    out = {}
    for i, arg in enumerate(cmd):
        spec = None
        if arg == "-v":
            spec = cmd[i + 1].split(":", 1)[0]
        elif arg == "--mount":
            parts = dict(p.split("=", 1) for p in cmd[i + 1].split(",") if "=" in p)
            spec = parts.get("src") or parts.get("source")
        if spec and spec.startswith(str(tmp)):
            path = Path(spec)
            if path.is_file():
                out[_normalize(spec, tmp)] = _normalize(path.read_text(), tmp)
            elif path.is_dir():
                for f in sorted(p for p in path.rglob("*") if p.is_file()):
                    out[_normalize(str(f), tmp)] = _normalize(f.read_text(), tmp)
    return out


CASES = {
    "claude": dict(harness="claude", model=None, initial_message=None),
    "codex": dict(harness="codex", model="gpt-5.6-sol", initial_message="hello"),
}


def _launch(case: str, pinned, captured_run) -> dict:
    tmp, primer, startup = pinned
    run_dir = tmp / f"run-{case}"
    result = session_launcher.launch_session(
        session_type="container", name=f"auto-1106-{case}", prompt=None, detach=True,
        image="autonomy/autonomy-developer", working_dir="/workspace/repo",
        metadata={"org": "autonomy", "graph_tags": ["microvm", "m1"]},
        output_dir=str(run_dir), global_claude_md=primer, startup_script=startup,
        extra_env={"LITERAL": "plain", "SECRET": "credential:autonomy:test.key"},
        **CASES[case],
    )
    assert result == "fake-container-id"
    cmd = captured_run[-1]
    return {"argv": [_normalize(a, tmp) for a in cmd], "files": _mounted_files(cmd, tmp)}


def _golden() -> dict:
    return json.loads(GOLDEN.read_text()) if GOLDEN.exists() else {}


def _without_runtime_scripts(argv):
    for filename, target in session_launcher.SESSION_RUNTIME_SCRIPTS.items():
        mount = f"{session_launcher.REPO_ROOT / 'agents' / filename}:{target}:ro"
        index = argv.index(mount)
        assert argv[index - 1] == "-v"
        del argv[index - 1:index + 1]
    return argv


@pytest.mark.parametrize("case", sorted(CASES))
def test_a_container_launch_is_unchanged(case, pinned, captured_run, fake_crosstalk):
    got = _launch(case, pinned, captured_run)
    golden = _golden()
    assert case in golden, f"no golden launch recorded for {case}"
    assert _without_runtime_scripts(got["argv"]) == golden[case]["argv"]
    assert got["files"] == golden[case]["files"]


# ── the microVM launch bundle, from the same preparation ─────────────


def _bundle(case, pinned, monkeypatch):
    import io
    import tarfile

    from agents import launch_bundle
    from tools.dashboard.dao import auth_db

    def no_token(*a, **kw):
        raise AssertionError("a bundle launch mints no session token")

    monkeypatch.setattr(auth_db, "insert_token", no_token)
    tmp, primer, startup = pinned
    prep = session_launcher.prepare_launch(
        session_type="container", name=f"auto-1106-{case}", prompt=None, detach=True,
        image="autonomy/autonomy-developer", working_dir="/workspace/repo",
        metadata={"org": "autonomy", "graph_tags": ["microvm", "m1"]},
        output_dir=str(tmp / f"vm-{case}"), global_claude_md=primer, startup_script=startup,
        extra_env={"LITERAL": "plain", "SECRET": "credential:autonomy:test.key"},
        **CASES[case],
    )
    assert prep is not None
    out = io.BytesIO()
    sha = launch_bundle.build(prep, out, session_type="container", name=f"auto-1106-{case}",
                              graph_tags=["microvm", "m1"])
    data = out.getvalue()
    tar = tarfile.open(fileobj=io.BytesIO(data))
    members = {m.name: tar.extractfile(m).read() for m in tar.getmembers()}
    return prep, data, sha, members


@pytest.mark.parametrize("case", sorted(CASES))
def test_the_bundle_holds_exactly_the_mounted_files_at_their_guest_paths(case, pinned, monkeypatch):
    import hashlib

    tmp, primer, startup = pinned
    prep, data, sha, members = _bundle(case, pinned, monkeypatch)
    assert sha == hashlib.sha256(data).hexdigest()
    for filename, target in session_launcher.SESSION_RUNTIME_SCRIPTS.items():
        assert members[target.lstrip("/")] == (session_launcher.REPO_ROOT / "agents" / filename).read_bytes()
    shims = sorted(p.name for p in (prep.run_dir / "cap-bin").iterdir())
    expected = {
        "home/agent/.claude/CLAUDE.md", "home/agent/.codex/AGENTS.md", "startup.sh",
        "home/agent/.codex/config.toml", ".autonomy/launch.json",
        *(f"etc/autonomy/cap-bin/{s}" for s in shims),
        *(target.lstrip("/") for target in session_launcher.SESSION_RUNTIME_SCRIPTS.values()),
        *(["etc/autonomy/first-message.md"] if case == "codex" else []),
    }
    assert set(members) == expected
    assert members.get("etc/autonomy/first-message.md", b"hello") == b"hello"
    assert members["home/agent/.claude/CLAUDE.md"] == primer.read_bytes()
    assert members["startup.sh"] == startup.read_bytes()
    # Excluded: the session disk and transcripts, the tracker and its masks,
    # the platform snapshot and the uploads view (none of their dests).
    assert not any(m.startswith(("workspace/", "data/", "home/agent/.claude/projects",
                                 "home/agent/.codex/sessions")) for m in members)


@pytest.mark.parametrize("case", sorted(CASES))
def test_the_bundle_carries_no_secret_and_names_the_commands(case, pinned, monkeypatch):
    monkeypatch.setattr(session_launcher.secrets, "token_urlsafe",
                        lambda n=32: "session-token-7f3a9c")
    prep, data, _sha, members = _bundle(case, pinned, monkeypatch)
    # No secret VALUE anywhere in the tar: the session token (none is
    # minted), the Claude token credential, a vault-resolved env value, the
    # tracker's SQL credential. (Shim scripts name $CROSSTALK_TOKEN; that is
    # code reading the variable, not a value.)
    for secret in (b"session-token-7f3a9c", b"tok-xyz", b"resolved-autonomy:test.key",
                   b"user-autonomy"):
        assert secret not in data
    doc = json.loads(members[".autonomy/launch.json"])
    env = doc["harness"]["env"]
    assert not {"CROSSTALK_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "BEADS_DOLT_SERVER_USER",
                "SECRET"} & set(env)
    assert doc["v"] == 1 and doc["working_dir"] == "/workspace/repo"
    assert env["GRAPH_API"] == "http://127.0.0.1:8080"
    assert env["AUTONOMY_SESSION"] == f"auto-1106-{case}" and env["LITERAL"] == "plain"
    # auto-2uxol.4: the graph CLI in the VM sends no session token.
    assert env["AUTONOMY_SESSION_BACKEND"] == "microvm"
    # auto-2uxol.5: the guest follows the named harness's transcripts.
    assert doc["harness"]["name"] == case
    assert env["GRAPH_TAGS"] == "microvm,m1" and "SECRET" not in env
    assert doc["setup"] == {"argv": ["/startup.sh"], "env": env}
    # The credential binding arrives sealed as env.SECRET; the argv prefix
    # waits for it and exports it, as a carried launch's does in a container.
    assert prep.credential_env == ["SECRET"]
    assert prep.signins == {}
    assert doc["harness"]["argv"][:-len(prep.command)] == [
        "sh", "-c",
        'n=0; f="/run/secrets/env.SECRET"; while [ ! -s "$f" ] && [ "$n" -lt 1200 ]; do '
        'sleep 0.1; n=$((n+1)); done; if [ -s "$f" ]; then SECRET="$(cat "$f")"; '
        'export SECRET; else echo "autonomy: SECRET was not delivered" >&2; fi; '
        'exec "$@"',
        "autonomy-signin"]
    assert "env.SECRET" in " ".join(doc["harness"]["argv"])
    # The harness argv is the container's, after the image: identical command.
    assert doc["harness"]["argv"][-len(prep.command):] == prep.command
    container = _golden()[case]["argv"]
    assert container[-len(prep.command):] == prep.command


def test_only_a_resolved_credential_binding_is_awaited(pinned, monkeypatch):
    """The VM waits for exactly the env.<NAME> files the container would
    have carried as env vars: an unresolved binding is dropped by both."""
    monkeypatch.setattr(session_launcher, "_resolve_credential",
                        lambda key, group_id=None: None if key == "autonomy:cold.key"
                        else f"resolved-{key}")
    tmp, primer, startup = pinned
    prep = session_launcher.prepare_launch(
        session_type="container", name="auto-1106-cold", prompt=None, detach=True,
        image="autonomy/autonomy-developer", metadata={"org": "autonomy"},
        output_dir=str(tmp / "vm-cold"), global_claude_md=primer, startup_script=startup,
        extra_env={"SECRET": "credential:autonomy:test.key",
                   "COLD": "credential:autonomy:cold.key", "LITERAL": "plain"},
        harness="claude")
    assert prep.credential_env == ["SECRET"]
    from agents import launch_bundle

    argv = " ".join(launch_bundle.launch_json(prep, session_type="container",
                                              name="auto-1106-cold")["harness"]["argv"])
    assert "env.SECRET" in argv and "env.COLD" not in argv


def test_the_repositories_the_hook_adds_are_named_in_launch_json(pinned, monkeypatch):
    import io
    import tarfile

    from agents import launch_bundle

    tmp, primer, startup = pinned
    prep = session_launcher.prepare_launch(
        session_type="container", name="auto-1106-repo", prompt=None, detach=True,
        image="autonomy/autonomy-developer", metadata={"org": "autonomy"},
        output_dir=str(tmp / "vm-repo"), global_claude_md=primer, harness="claude")
    repos = [{"mount": "/workspace/repo", "writable": True, "path": "repos/repo.bundle",
              "sha256": "ab", "size": 4, "ref": "master", "base_commit": "c0",
              "session_branch": "session/auto-1106-repo"}]

    def add(tar):
        launch_bundle._add(tar, "repos/repo.bundle", b"pack", 0o644)
        return {"repos": repos}

    out = io.BytesIO()
    launch_bundle.build(prep, out, session_type="container", name="auto-1106-repo",
                        add_repository=add)
    data = out.getvalue()
    tar = tarfile.open(fileobj=io.BytesIO(data))
    assert tar.extractfile("repos/repo.bundle").read() == b"pack"
    assert json.loads(tar.extractfile(".autonomy/launch.json").read())["repos"] == repos


def test_a_mount_the_bundle_cannot_carry_is_a_typed_refusal(pinned, tmp_path):
    """Exactly the mounted files: a source that is neither a file nor a
    directory refuses the bundle rather than leaving the file out."""
    import socket as _socket

    from agents import launch_bundle

    tmp, primer, _startup = pinned
    prep = session_launcher.prepare_launch(
        session_type="container", name="auto-1106-sock", prompt=None, detach=True,
        image="autonomy/autonomy-developer", metadata={"org": "autonomy"},
        output_dir=str(tmp / "vm-sock"), global_claude_md=primer, harness="claude")
    sock_path = tmp / "s.sock"
    server = _socket.socket(_socket.AF_UNIX)
    server.bind(str(sock_path))
    try:
        from agents.mount_plan import mount_spec

        prep.plan.set(mount_spec(sock_path, "/home/agent/odd.sock"))
        with pytest.raises(launch_bundle.BundleError) as exc:
            launch_bundle.bundle_files(prep)
        assert exc.value.code == "bundle-source-unusable"
        assert "/home/agent/odd.sock" in str(exc.value)
    finally:
        server.close()


# ── no plaintext credential and no untracked package file in the bundle ──
# (auto-tyscf review items 2 and 3; register P4; R-MID)


def _package_checkout(tmp: Path) -> Path:
    """A git checkout with a capability package: tracked files, and an
    untracked host_install output beside them."""
    import subprocess

    root = tmp / "checkout"
    pkg = root / "agents" / "capabilities" / "diagram"
    (pkg / "tools").mkdir(parents=True)
    (pkg / "SKILL.md").write_text("# skill\n")
    (pkg / "render.mjs").write_text("// render\n")
    (pkg / "tools" / "diagram-render").write_text("#!/bin/sh\n")
    (pkg / "tools" / "diagram-render").chmod(0o755)
    (pkg / ".gitignore").write_text("node_modules/\n")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    (pkg / "node_modules" / "puppeteer").mkdir(parents=True)
    (pkg / "node_modules" / "puppeteer" / "index.js").write_text("big\n")
    return root


def _diagram_capability(**kw):
    from agents.workspace_settings import CapabilityToolTarget, MaterializedCapability

    return MaterializedCapability(
        contract="diagram", contract_version=1, implementation="autonomy/diagram",
        implementation_version=1, delivery_mode="mounted_tools",
        package_root="agents/capabilities/diagram",
        mount_target="/opt/autonomy/capabilities/autonomy-diagram",
        tool_paths=("agents/capabilities/diagram/tools",),
        tool_target=CapabilityToolTarget(
            source="agents/capabilities/diagram/tools", target="/opt/diagram-tools",
            expose_commands=("diagram-render",)),
        **kw)


def _vm_bundle(prep):
    import io
    import tarfile

    from agents import launch_bundle

    out = io.BytesIO()
    launch_bundle.build(prep, out, session_type="terminal", name=prep.run_dir.name)
    data = out.getvalue()
    tar = tarfile.open(fileobj=io.BytesIO(data))
    doc = json.loads(tar.extractfile(".autonomy/launch.json").read())
    return data, {m.name for m in tar.getmembers()}, doc


def test_host_env_and_machine_read_capability_values_travel_sealed(pinned, monkeypatch):
    """env_from_host values and capability bindings read from this machine
    or the vault are secret entries: out of launch.json and the tar, named
    in credential_env (delivered sealed as env.<NAME>). A literal is not."""
    tmp, primer, _startup = pinned
    monkeypatch.setattr(session_launcher, "REPO_ROOT", _package_checkout(tmp))
    monkeypatch.setenv("CAP_HOST_VALUE", "cap-host-plaintext")
    cap = _diagram_capability(env_bindings={
        "CAP_FROM_HOST": "host:CAP_HOST_VALUE", "CAP_FROM_VAULT": "credential:autonomy:cap.key",
        "CAP_LITERAL": "plain-literal"})
    monkeypatch.setattr(session_launcher, "_resolve_env_source",
                        lambda name, source: {"host:CAP_HOST_VALUE": "cap-host-plaintext",
                                              "credential:autonomy:cap.key": "cap-vault-plaintext"
                                              }.get(source, source))
    prep = session_launcher.prepare_launch(
        session_type="terminal", name="auto-1120-sealed", prompt=None, detach=False,
        image="autonomy/autonomy-developer", metadata={"org": "autonomy"},
        output_dir=str(tmp / "vm-sealed"), global_claude_md=primer, harness="claude",
        extra_env={"HOST_TOKEN": "host-plaintext", "LITERAL": "plain"},
        host_env_names=frozenset({"HOST_TOKEN"}), capabilities=[cap])
    assert prep is not None
    assert set(prep.credential_env) == {"HOST_TOKEN", "CAP_FROM_HOST", "CAP_FROM_VAULT"}
    data, _names, doc = _vm_bundle(prep)
    for plaintext in (b"host-plaintext", b"cap-host-plaintext", b"cap-vault-plaintext"):
        assert plaintext not in data
    env = doc["harness"]["env"]
    assert (env["LITERAL"], env["CAP_LITERAL"]) == ("plain", "plain-literal")
    assert not {"HOST_TOKEN", "CAP_FROM_HOST", "CAP_FROM_VAULT"} & set(env)
    # The argv prefix waits for each as its sealed env.<NAME> file.
    joined = " ".join(doc["harness"]["argv"])
    for name in ("HOST_TOKEN", "CAP_FROM_HOST", "CAP_FROM_VAULT"):
        assert f"env.{name}" in joined


def test_a_capability_package_contributes_only_its_tracked_files(pinned, monkeypatch):
    tmp, primer, _startup = pinned
    monkeypatch.setattr(session_launcher, "REPO_ROOT", _package_checkout(tmp))
    prep = session_launcher.prepare_launch(
        session_type="terminal", name="auto-1120-pkg", prompt=None, detach=False,
        image="autonomy/autonomy-developer", metadata={"org": "autonomy"},
        output_dir=str(tmp / "vm-pkg"), global_claude_md=primer, harness="claude",
        capabilities=[_diagram_capability()])
    assert prep is not None
    _data, names, _doc = _vm_bundle(prep)
    root = "opt/autonomy/capabilities/autonomy-diagram"
    assert {n for n in names if n.startswith(root + "/")} == {
        f"{root}/.gitignore", f"{root}/SKILL.md", f"{root}/render.mjs",
        f"{root}/tools/diagram-render"}
    assert "opt/diagram-tools/diagram-render" in names
    assert not any("node_modules" in n for n in names)
    # The shim the launcher writes for the exposed command still travels.
    assert any(n.endswith("/diagram-render") and not n.startswith(("opt/",)) for n in names)


def test_a_package_git_cannot_list_refuses_the_bundle(pinned, monkeypatch):
    from agents import launch_bundle

    tmp, primer, _startup = pinned
    checkout = _package_checkout(tmp)
    import shutil

    shutil.rmtree(checkout / ".git")
    monkeypatch.setattr(session_launcher, "REPO_ROOT", checkout)
    prep = session_launcher.prepare_launch(
        session_type="terminal", name="auto-1120-nogit", prompt=None, detach=False,
        image="autonomy/autonomy-developer", metadata={"org": "autonomy"},
        output_dir=str(tmp / "vm-nogit"), global_claude_md=primer, harness="claude",
        capabilities=[_diagram_capability()])
    with pytest.raises(launch_bundle.BundleError):
        launch_bundle.bundle_files(prep)


def test_the_bundle_is_written_to_its_file_as_it_is_built(pinned, monkeypatch):
    """Streamed, not assembled in memory: build writes into the file it is
    given, in pieces, and never reads a mounted file whole."""
    import hashlib
    from pathlib import Path as _Path

    from agents import launch_bundle

    tmp, primer, _startup = pinned
    prep = session_launcher.prepare_launch(
        session_type="terminal", name="auto-1120-stream", prompt=None, detach=False,
        image="autonomy/autonomy-developer", metadata={"org": "autonomy"},
        output_dir=str(tmp / "vm-stream"), global_claude_md=primer, harness="claude")
    monkeypatch.setattr(_Path, "read_bytes",
                        lambda self: (_ for _ in ()).throw(AssertionError("read whole")))
    writes = []

    class Sink:
        def __init__(self):
            self.data = bytearray()

        def write(self, b):
            writes.append(len(b))
            self.data += b
            return len(b)

    sink = Sink()
    sha = launch_bundle.build(prep, sink, session_type="terminal", name="auto-1120-stream")
    assert sha == hashlib.sha256(bytes(sink.data)).hexdigest()
    assert len(writes) > 1 and max(writes) <= 64 * 1024


def test_a_command_override_replaces_only_the_harness_command(pinned, captured_run, fake_crosstalk):
    """A job's launch (auto-9grfd): the same container as a session of the
    workspace (mounts, env, token), the definition's argv run instead of the
    harness, and nothing else about the argv changed."""
    tmp, primer, startup = pinned
    argv = ["python3", "tools/git_mirror/refresh.py", "--once"]
    result = session_launcher.launch_session(
        session_type="container", name="auto-1106-claude", prompt=None, detach=True,
        image="autonomy/autonomy-developer", working_dir="/workspace/repo",
        metadata={"org": "autonomy", "graph_tags": ["microvm", "m1"]},
        output_dir=str(tmp / "run-claude"), global_claude_md=primer, startup_script=startup,
        extra_env={"LITERAL": "plain", "SECRET": "credential:autonomy:test.key"},
        command=argv, **CASES["claude"],
    )
    assert result == "fake-container-id"
    got = [_normalize(a, tmp) for a in captured_run[-1]]
    golden = _golden()["claude"]["argv"]
    harness = golden[-4:]
    assert harness[:3] == ["claude", "--dangerously-skip-permissions", "--model"]
    assert _without_runtime_scripts(got) == golden[:-4] + argv


def test_a_repository_cloned_from_the_hosts_mirror_is_synced_before_the_harness(pinned):
    """auto-ojwpp: a writable repository the guest clones from the host's
    copy of its mirror (any version) runs `graph worktree sync` in its mount,
    as the session, before the harness execs; a bundled one does not."""
    import subprocess

    from agents import launch_bundle

    tmp, primer, startup = pinned
    prep = session_launcher.prepare_launch(
        session_type="container", name="auto-1106-sync", prompt=None, detach=True,
        image="autonomy/autonomy-developer", metadata={"org": "autonomy"},
        output_dir=str(tmp / "vm-sync"), global_claude_md=primer, harness="claude")
    mirrored = {"mirror": "/shared/m/repo.git", "mount": "/workspace/repo", "writable": True,
                "session_branch": "session/auto-1106-sync"}
    bundled = {"path": "repos/other.bundle", "mount": "/workspace/other", "writable": True,
               "session_branch": "session/auto-1106-sync", "base_commit": "c" * 40}
    argv = launch_bundle.launch_json(prep, session_type="container", name="auto-1106-sync",
                                     repos=[mirrored, bundled])["harness"]["argv"]
    assert argv[0:2] == ["sh", "-c"] and argv[3] == "worktree-sync"
    assert "(cd /workspace/repo && " in argv[2] and "graph worktree sync" in argv[2]
    assert f">>{launch_bundle.STARTUP_SYNC_LOG} 2>&1" in argv[2]
    assert argv[4:] == launch_bundle.launch_json(
        prep, session_type="container", name="auto-1106-sync", repos=[bundled])["harness"]["argv"]
    # Run as the guest runs it: a refused sync still starts the harness.
    fake = tmp / "bin"
    fake.mkdir()
    (fake / "graph").write_text("#!/bin/sh\necho \"sync in $(pwd)\"; exit 1\n")
    (fake / "graph").chmod(0o755)
    mount = tmp / "workspace-repo"
    mount.mkdir()
    log = tmp / "startup-sync.log"
    script = (argv[2].replace("/workspace/repo", str(mount))
              .replace(launch_bundle.STARTUP_SYNC_LOG, str(log)))
    out = subprocess.run(["sh", "-c", script, "worktree-sync", "echo", "harness started"],
                         capture_output=True, text=True,
                         env={"PATH": f"{fake}:/usr/bin:/bin"}).stdout
    assert out.splitlines() == ["harness started"]
    # The sync's output and exit status are kept, not lost in the harness's terminal.
    kept = log.read_text().splitlines()
    assert kept[0].startswith("== ") and kept[0].endswith(f"graph worktree sync {mount}")
    assert kept[1:] == [f"sync in {mount}", "exit=1"]


def test_no_repository_from_a_mirror_means_no_startup_sync():
    from agents import launch_bundle

    assert launch_bundle.startup_sync_prefix(None) == []
    assert launch_bundle.startup_sync_prefix([{"mirror": "/m.git", "mount": "/r",
                                               "session_branch": None}]) == []   # read-only
