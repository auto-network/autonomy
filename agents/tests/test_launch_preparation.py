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
    monkeypatch.setattr(session_launcher, "_beads_credential_env_args",
                        lambda org: ["-e", f"BEADS_DOLT_SERVER_USER=user-{org}"])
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


@pytest.mark.parametrize("case", sorted(CASES))
def test_a_container_launch_is_unchanged(case, pinned, captured_run, fake_crosstalk):
    got = _launch(case, pinned, captured_run)
    golden = _golden()
    assert case in golden, f"no golden launch recorded for {case}"
    assert got["argv"] == golden[case]["argv"]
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
    data, sha = launch_bundle.build(prep, session_type="container", name=f"auto-1106-{case}",
                                    graph_tags=["microvm", "m1"])
    tar = tarfile.open(fileobj=io.BytesIO(data))
    members = {m.name: tar.extractfile(m).read() for m in tar.getmembers()}
    return prep, data, sha, members


@pytest.mark.parametrize("case", sorted(CASES))
def test_the_bundle_holds_exactly_the_mounted_files_at_their_guest_paths(case, pinned, monkeypatch):
    import hashlib

    tmp, primer, startup = pinned
    prep, data, sha, members = _bundle(case, pinned, monkeypatch)
    assert sha == hashlib.sha256(data).hexdigest()
    shims = sorted(p.name for p in (prep.run_dir / "cap-bin").iterdir())
    expected = {
        "home/agent/.claude/CLAUDE.md", "home/agent/.codex/AGENTS.md", "startup.sh",
        "home/agent/.codex/config.toml", ".autonomy/launch.json",
        *(f"etc/autonomy/cap-bin/{s}" for s in shims),
    }
    assert set(members) == expected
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

    data, _ = launch_bundle.build(prep, session_type="container", name="auto-1106-repo",
                                  add_repository=add)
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
