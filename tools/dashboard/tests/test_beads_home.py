"""Beads from a machine without a tracker (operator, 2026-10-05: option 1).

An organization's beads are one Dolt database on one machine, recorded in
``autonomy.beads.tracker-home``. A bead route on any other machine of the
operator's fleet runs on the holding machine (scoped forward), so `graph bead`
and the bead reads work from an SJC session. The parity simulator plays both
machines; a fake `bd` records what ran, and against which tracker.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from tools.dashboard import beads_home
from tools.dashboard.tests.parity_sim import HOME_PUB, SJC_PUB, ParitySim


@pytest.fixture
def sim(test_app, monkeypatch):
    from tools.dashboard import server

    sim = ParitySim(test_app, monkeypatch).install()
    ran = []

    async def fake_json(cmd, *args, empty=None, beads_dir=None, **kw):
        ran.append((tuple(cmd[:2]), str(beads_dir) if beads_dir else None))
        if cmd[:2] == ["bd", "create"]:
            return {"id": "auto-new1", "title": cmd[2]}
        return empty if empty is not None else {"id": cmd[2] if len(cmd) > 2 else None}

    async def fake_run(cmd, timeout=30, stdin_data=None, beads_dir=None):
        ran.append((tuple(cmd[:2]), str(beads_dir) if beads_dir else None))
        if cmd[:2] == ["bd", "create"]:
            return json.dumps({"id": "auto-new1"}), "", 0
        return "[]", "", 0

    monkeypatch.setattr(server, "run_cli_json", fake_json)
    monkeypatch.setattr(server, "run_cli", fake_run)
    sim.ran = ran
    return sim


def _place(monkeypatch, pub):
    monkeypatch.setattr(beads_home, "holder", lambda org: pub)


def test_a_bead_read_runs_where_the_tracker_is(sim, monkeypatch):
    """Home holds no tracker; it is recorded on SJC: the read crosses."""
    _place(monkeypatch, SJC_PUB)

    async def go():
        before = len(sim.calls)
        got = await sim.call("GET", "/api/bead/auto-x1", "local")
        return got, sim.calls[before:]

    got, crossed = asyncio.run(go())
    assert got.status == 200, got
    assert [c[3] for c in crossed] == ["/api/bead/auto-x1"], "the read went to SJC"
    assert ("bd", "show") in [r[0] for r in sim.ran]


def test_graph_bead_creates_where_the_tracker_is(sim, monkeypatch):
    _place(monkeypatch, SJC_PUB)

    async def go():
        before = len(sim.calls)
        got = await sim.call("POST", "/api/graph/bead", "local",
                             body={"title": "filed from SJC", "priority": 2})
        return got, sim.calls[before:]

    got, crossed = asyncio.run(go())
    assert [c[3] for c in crossed] == ["/api/graph/bead"]
    assert ("bd", "create") in [r[0] for r in sim.ran], got


def test_no_forward_when_the_tracker_is_here_or_unrecorded(sim, monkeypatch):
    for pub in (HOME_PUB, None):
        _place(monkeypatch, pub)

        async def go():
            before = len(sim.calls)
            await sim.call("GET", "/api/bead/auto-x1", "local")
            return sim.calls[before:]

        assert asyncio.run(go()) == [], f"holder {pub!r} must run here"


def test_a_forwarded_call_is_never_sent_on(sim, monkeypatch):
    """The receiving machine runs it even if its own record names another
    machine (a stale record must not bounce a call around the fleet)."""
    _place(monkeypatch, SJC_PUB)

    async def go():
        await sim.call("GET", "/api/bead/auto-x1", "local")
        return len([c for c in sim.calls if c[3] == "/api/bead/auto-x1"])

    assert asyncio.run(go()) == 1, "one hop, not a loop"


def test_provisioning_refuses_a_second_tracker(monkeypatch):
    from tools import beads_provision

    monkeypatch.setattr(beads_home, "elsewhere", lambda org: SJC_PUB)
    with pytest.raises(beads_provision.BeadsProvisionError, match="is on machine"):
        beads_provision.beads_dir_for_write("anchore-new-org")


def test_record_is_written_once(monkeypatch):
    rows = {}
    monkeypatch.setattr(beads_home, "_local_pub", lambda: HOME_PUB)
    monkeypatch.setattr(beads_home, "holder", lambda org: rows.get(org))

    from tools.graph import ops as graph_ops

    def add_setting(set_id, rev, key, payload, **kw):
        rows[key] = payload["machine_pub"]
    monkeypatch.setattr(graph_ops, "add_setting", add_setting)
    assert beads_home.record("autonomy", "existing tracker") is True
    assert beads_home.record("autonomy", "existing tracker") is False
    assert rows == {"autonomy": HOME_PUB}


def test_startup_claims_only_trackers_this_machine_holds(monkeypatch, tmp_path):
    """Review of 0017: an organization that merely falls back to the shared
    tracker is not claimed; its own dir, or the shared tracker's own
    organization, is."""
    from types import SimpleNamespace

    from tools import data_paths
    from tools.graph import org_ops

    (tmp_path / ".beads" / "orgs" / "anchore").mkdir(parents=True)
    (tmp_path / ".beads" / "orgs" / "anchore" / "metadata.json").write_text("{}")
    (tmp_path / ".beads" / "metadata.json").write_text("{}")
    monkeypatch.setattr(data_paths, "DATA_ROOT", tmp_path)
    monkeypatch.setattr(beads_home, "_has_tracker_service", lambda: True)
    monkeypatch.setattr(org_ops, "list_orgs", lambda: [SimpleNamespace(slug=s) for s in
                                                       ("autonomy", "anchore", "widgets", "personal")])
    recorded = []
    monkeypatch.setattr(beads_home, "record", lambda org, by: recorded.append(org) or True)
    assert sorted(beads_home.claim_existing()) == ["anchore", "autonomy"]
    assert "widgets" not in recorded


def test_a_machine_without_a_tracker_claims_nothing(monkeypatch):
    monkeypatch.setattr(beads_home, "_has_tracker_service", lambda: False)
    assert beads_home.claim_existing() == []



# ── bd in a session with no tracker: POST /api/beads/bd ──────────────────


@pytest.mark.parametrize("args, ok", [
    (["show", "auto-1", "--json"], True),
    (["close", "auto-1", "-r", "done"], True),
    (["update", "auto-1", "--body-file", "-"], True),
    (["update", "auto-1", "--body-file=-"], True),
    (["update", "auto-1", "--body-file", "/etc/passwd"], False),
    (["comment", "auto-1", "--file=/root/x"], False),
    (["show", "auto-1", "--db", "/tmp/other.db"], False),
    (["list", "-C", "/"], False),
    (["create", "x", "--actor", "operator"], False),
    (["list", "--global"], False),
    (["sql", "select 1"], False),
    (["init"], False),
    ([], False),
    # Review of 2484521a7: what a token denylist missed.
    (["update", "auto-1", "--metadata", "@/etc/passwd"], False),
    (["update", "auto-1", "--metadata=@/etc/passwd"], False),
    (["update", "auto-1", "--set-metadata", "k=@/x"], False),
    (["list", "-C/tmp/x"], False),
    (["update", "auto-1", "--", "--title", "x"], False),
    (["create", "x", "-f", "/etc/passwd"], False),
    (["create", "x", "--graph", "/tmp/g.json"], False),
    (["create", "x", "--repo", "/other"], False),
    (["create", "x", "--force"], False),
    (["create", "x", "--event-actor", "operator"], False),
    (["comments", "add", "auto-1", "-a", "operator", "hi"], False),
    (["comments", "add", "auto-1", "--file", "/etc/passwd"], False),
    (["close", "auto-1", "--reason-file", "/etc/passwd"], False),
    (["dep", "add", "auto-1", "--file", "/x"], False),
    (["show", "auto-1", "--watch"], False),          # unknown here: refused
    (["comment", "auto-1", "@/etc/passwd"], False),
    # What an agent does.
    (["create", "Fix it", "-p", "1", "-l", "org:autonomy", "-d", "desc"], True),
    (["update", "auto-1", "-s", "in_progress", "--add-label", "x"], True),
    (["comments", "add", "auto-1", "looks good"], True),
    (["label", "add", "auto-1", "pillar:relay"], True),
    (["dep", "add", "auto-1", "auto-2"], True),
    (["list", "--json", "-n", "20", "--status=open"], True),
    (["close", "auto-1", "--reason=done", "--json"], True),
])
def test_bd_through_the_dashboard_refuses_what_could_reach_past_the_tracker(args, ok):
    from tools.dashboard import server

    assert (server._bd_args_refusal(args) is None) is ok, args


def test_bd_runs_where_the_tracker_is_as_the_caller(sim, monkeypatch):
    _place(monkeypatch, SJC_PUB)
    from tools.dashboard import server

    ran = []

    async def fake_run(cmd, timeout=30, stdin_data=None, beads_dir=None):
        ran.append((cmd, stdin_data))
        return "closed auto-1\n", "", 0

    monkeypatch.setattr(server, "run_cli", fake_run)

    async def go():
        before = len(sim.calls)
        got = await sim.call("POST", "/api/beads/bd", "local",
                             body={"args": ["close", "auto-1", "-r", "done"]})
        return got, sim.calls[before:]

    got, crossed = asyncio.run(go())
    assert got.status == 200 and got.json == {"stdout": "closed auto-1\n", "stderr": "",
                                              "truncated": False, "rc": 0}
    assert [c[3] for c in crossed] == ["/api/beads/bd"], "ran on the tracker's machine"
    # --actor precedes the caller's arguments (nothing after it can unmake it).
    cmd = ran[0][0]
    assert cmd[0] == "bd" and cmd[1] == "--actor" and cmd[2].startswith("session:"), cmd
    assert cmd[3:] == ["close", "auto-1", "-r", "done"]


def test_the_bd_shim_uses_the_dashboard_when_there_is_no_tracker(tmp_path):
    """tools/beads/bd, run for real: no metadata.json in BEADS_DIR, so the
    command goes to GRAPH_API's /api/beads/bd with the session's token and
    stdin, and bd's output and exit code come back as bd's."""
    import http.server
    import os
    import subprocess
    import threading
    from pathlib import Path

    seen = {}

    class Stub(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            seen["path"] = self.path
            seen["auth"] = self.headers.get("Authorization")
            seen["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            out = json.dumps({"stdout": "auto-1 closed\n", "stderr": "", "rc": 3}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Stub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    shim = Path(__file__).resolve().parents[2] / "beads" / "bd"
    real = tmp_path / "bin" / "bd"
    real.parent.mkdir()
    real.write_text("#!/bin/sh\necho REAL BD RAN; exit 9\n")
    real.chmod(0o755)
    (tmp_path / "beads").mkdir()
    # The bead-writing-guide gate stays in front: this session has read it.
    (tmp_path / ".graph" / "reads").mkdir(parents=True)
    (tmp_path / ".graph" / "reads" / "294ae4a8-read").write_text("")
    env = {**os.environ, "BEADS_DIR": str(tmp_path / "beads"),
           "GRAPH_API": f"http://127.0.0.1:{server.server_address[1]}",
           "CROSSTALK_TOKEN": "tok-123", "PATH": f"{real.parent}:{os.environ['PATH']}",
           "HOME": str(tmp_path)}
    try:
        done = subprocess.run(["bash", str(shim), "update", "auto-1", "--body-file", "-"],
                              input="new body\n", capture_output=True, text=True, env=env,
                              timeout=30)
    finally:
        server.shutdown()
    assert "REAL BD RAN" not in done.stdout, "no tracker here: the real bd is not used"
    assert done.stdout == "auto-1 closed\n" and done.returncode == 3
    assert seen["path"] == "/api/beads/bd" and seen["auth"] == "Bearer tok-123"
    assert seen["body"] == {"args": ["update", "auto-1", "--body-file", "-"],
                            "stdin": "new body\n"}


# ── bd in a VM session (auto-2l9hx): the same broker, through the relay ───────

def _relayed_bd(sim, body):
    """POST /api/beads/bd as a VM session's guest sends it: carried by its
    host's relay (session_relay.dispatch), as the session, with no token."""
    from tools.dashboard import session_relay

    relayed = session_relay.RelayedSession(session="auto-vm-1", org="autonomy",
                                           grant_id="g-vm", host_machine_pub="a3" * 32)

    async def go():
        before = len(sim.calls)
        reply = await session_relay.dispatch(sim.app, {
            "method": "POST", "path": "/api/beads/bd", "query": "",
            "headers": {"content-type": "application/json"}}, relayed,
            _chunks(json.dumps(body).encode()))
        assert not isinstance(reply, dict), reply
        messages = [m async for m in reply]
        record = json.loads(messages[0])
        return record["result"]["status"], json.loads(b"".join(messages[1:])), sim.calls[before:]

    return asyncio.run(go())


async def _chunks(data):
    yield data


def _bd_recorder(monkeypatch):
    from tools.dashboard import server

    ran = []

    async def fake_run(cmd, timeout=30, stdin_data=None, beads_dir=None):
        ran.append((cmd, stdin_data))
        return "commented on auto-1\n", "", 0

    monkeypatch.setattr(server, "run_cli", fake_run)
    return ran


def test_a_vm_sessions_bd_runs_here_as_that_session_when_the_tracker_is_here(
        sim, monkeypatch, tmp_path):
    from tools import beads_provision

    _place(monkeypatch, HOME_PUB)
    trackers = []
    monkeypatch.setattr(beads_provision, "beads_dir_for_write",
                        lambda org: trackers.append(org) or tmp_path)
    ran = _bd_recorder(monkeypatch)
    status, out, crossed = _relayed_bd(sim, {"args": ["comment", "auto-1", "--stdin"],
                                             "stdin": "from the VM\n"})
    assert status == 200 and out["stdout"] == "commented on auto-1\n" and out["rc"] == 0
    assert crossed == []
    (cmd, stdin), = ran
    assert cmd == ["bd", "--actor", "session:auto-vm-1", "comment", "auto-1", "--stdin"]
    assert stdin == "from the VM\n"
    assert trackers == ["autonomy"]                      # the session's organization's tracker


def test_a_vm_sessions_bd_runs_where_the_tracker_is_as_a_containers_does(sim, monkeypatch):
    """The org's tracker is on another machine: the relayed call is forwarded
    there in the session's organization, exactly as a token-bearing
    session's call is (test_bd_runs_where_the_tracker_is_as_the_caller)."""
    _place(monkeypatch, SJC_PUB)
    ran = _bd_recorder(monkeypatch)
    status, out, crossed = _relayed_bd(sim, {"args": ["comment", "auto-1", "--stdin"],
                                             "stdin": "from the VM\n"})
    assert status == 200 and out["rc"] == 0, out
    assert [c[3] for c in crossed] == ["/api/beads/bd"], "ran on the tracker's machine"
    # The actor a token-bearing container session here gets on that path: the
    # forwarding machine's key (cross-machine attribution is auto-95b6j).
    from tools.dashboard.tests.remote_loopback import CALLER_MACHINE

    assert ran[0] == (["bd", "--actor", f"session:{CALLER_MACHINE}", "comment", "auto-1", "--stdin"],
                      "from the VM\n")


def test_the_bd_shim_in_a_vm_session_reaches_the_relay_with_its_stdin(tmp_path):
    """tools/beads/bd in a VM session: no tracker and no token, so the
    command goes to GRAPH_API (the guest's relay) with --stdin's content."""
    import http.server
    import os
    import subprocess
    import threading
    from pathlib import Path

    seen = {}

    class Stub(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            seen["path"] = self.path
            seen["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            out = json.dumps({"stdout": "ok\n", "stderr": "", "rc": 0}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Stub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    shim = Path(__file__).resolve().parents[2] / "beads" / "bd"
    env = {k: v for k, v in os.environ.items() if k not in ("CROSSTALK_TOKEN", "BEADS_DIR")}
    env.update({"AUTONOMY_SESSION_BACKEND": "microvm", "HOME": str(tmp_path),
                "BEADS_DIR": str(tmp_path / "no-tracker"),
                "GRAPH_API": f"http://127.0.0.1:{server.server_address[1]}"})
    try:
        done = subprocess.run(["bash", str(shim), "comment", "auto-1", "--stdin"],
                              input="from the VM\n", capture_output=True, text=True, env=env,
                              timeout=30)
    finally:
        server.shutdown()
    assert done.returncode == 0 and done.stdout == "ok\n", done.stderr
    assert seen["path"] == "/api/beads/bd"
    assert seen["body"] == {"args": ["comment", "auto-1", "--stdin"], "stdin": "from the VM\n"}
