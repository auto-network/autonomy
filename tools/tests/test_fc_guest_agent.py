"""The session guest agent (tools/fleet/firecracker/guest/fc-guest-agent) over
a Unix-socket stand-in for vsock, with the framing of Contract V
(graph://11b8d0f1-4b0 §10.3). Beads auto-dszf4 (B1), auto-vwn8j (B2),
auto-vthxx (B3), auto-2d0ky (B4).

Each test starts the real agent as a subprocess with FC_GUEST_VSOCK_DIR set, so
its vsock ports become <dir>/<port>.sock and its outbound port 6000 goes to
<dir>/host_6000.sock. Needs tmux; the ramfs case needs root (it runs in the
throwaway --privileged container) and otherwise checks the agent fails closed.
"""
from __future__ import annotations

import base64
import hashlib
import io
import tarfile
import json
import os
import pwd
import tempfile
import shutil
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest

from tools.network.idkit import canonical, sealing

REPO = Path(__file__).resolve().parents[2]
AGENT = REPO / "tools/fleet/firecracker/guest/fc-guest-agent"
PURPOSE = "autonomy.session-vm.secret.v1"

pytestmark = pytest.mark.skipif(shutil.which("tmux") is None, reason="needs tmux")


# ── client side of the framing ──────────────────────────────────────────────

#: A guest's /proc/meminfo, as the kernel writes it (MemFree differs from
#: MemAvailable, so a wrong field shows).
MEMINFO = """MemTotal:       16384000 kB
MemFree:         9000000 kB
MemAvailable:   12288000 kB
Buffers:          100000 kB
Cached:          3000000 kB
"""


def send(sock, rec):
    body = canonical.canonical_json(rec)
    sock.sendall(struct.pack(">I", len(body)) + body)


def recv(sock):
    head = _exact(sock, 4)
    if head is None:
        return None
    body = _exact(sock, struct.unpack(">I", head)[0])
    return None if body is None else json.loads(body)


def _exact(sock, n):
    buf = b""
    while len(buf) < n:
        b = sock.recv(n - len(buf))
        if not b:
            return None
        buf += b
    return buf


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Guest:
    """One running agent, with a control connection already open."""

    def __init__(self, tmp: Path, *, wrap_tmux_log: Path | None = None,
                 session_user: dict | None = None, tmux_dir: Path | None = None,
                 extra_env: dict | None = None):
        self.tmp = tmp
        self.vsock = tmp / "vsock"
        self.vsock.mkdir()
        self.output = tmp / "output"
        self.transcripts = tmp / "transcripts"
        self.secrets = tmp / "secrets"
        self.worktree = tmp / "worktree"
        self.root = tmp / "root"
        # Codex's and Grok's transcript roots (auto-2uxol.5).
        self.codex = tmp / "codex-sessions"
        self.grok = tmp / "grok-sessions"
        for d in (self.output, self.transcripts, self.worktree, self.root, self.codex,
                  self.grok):
            d.mkdir()
        self.relay_port = free_port()
        env = {
            **os.environ,
            "FC_GUEST_VSOCK_DIR": str(self.vsock),
            "FC_TMUX_SOCKET": str((tmux_dir or tmp / "tmux") / "tmux.sock"),
            "FC_OUTPUT_DIR": str(self.output),
            "FC_TRANSCRIPT_ROOT": str(self.transcripts),
            "FC_TRANSCRIPT_ROOT_CODEX": str(self.codex),
            "FC_TRANSCRIPT_ROOT_GROK": str(self.grok),
            "FC_SECRETS_DIR": str(self.secrets),
            "FC_WRITABLE_ROOTS": ":".join(map(str, (
                self.output, self.transcripts, self.worktree, self.secrets))),
            "FC_RELAY_BIND": "127.0.0.1",
            "FC_IDKIT_DIR": str(REPO / "tools/network/idkit"),
            "FC_RELAY_PORT": str(self.relay_port),
            "FC_HEARTBEAT_S": "0.3",
            "FC_MEMINFO": str(tmp / "meminfo"),
            "FC_BUNDLE_ROOT": str(tmp / "root"),
            "FC_FOLDER_W": str(tmp / "folder-w"),
            "FC_AGENT_STATE_DIR": str(tmp / "agent-state"),
            **(extra_env or {}),
        }
        (tmp / "meminfo").write_text(MEMINFO)
        if session_user is not None:
            (tmp / "session-user.json").write_text(json.dumps(session_user))
        env["FC_SESSION_USER_FILE"] = str(tmp / "session-user.json")   # absent: the agent's own user
        if wrap_tmux_log is not None:
            bindir = tmp / "bin"
            bindir.mkdir()
            real = shutil.which("tmux")
            (bindir / "tmux").write_text(
                f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{wrap_tmux_log}"\nexec {real} "$@"\n')
            (bindir / "tmux").chmod(0o755)
            env["PATH"] = f"{bindir}:{env['PATH']}"
        self.env = env
        self.proc = subprocess.Popen([sys.executable, str(AGENT)], env=env)
        deadline = time.time() + 10
        while not (self.vsock / "ready").exists():
            assert self.proc.poll() is None, "agent exited at start"
            assert time.time() < deadline, "agent did not become ready"
            time.sleep(0.02)
        self.events: list[dict] = []
        self.replies: dict[str, dict] = {}
        self.cv = threading.Condition()
        self.ctl = self.connect(5000)
        self.hello = recv(self.ctl)
        threading.Thread(target=self._read_control, daemon=True).start()

    def connect(self, port):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(15)
        s.connect(str(self.vsock / f"{port}.sock"))
        return s

    def _read_control(self):
        while True:
            try:
                rec = recv(self.ctl)
            except OSError:
                return
            if rec is None:
                return
            with self.cv:
                if "event" in rec:
                    self.events.append(rec)
                else:
                    self.replies[rec["id"]] = rec
                self.cv.notify_all()

    def call(self, op, body=None, timeout=10):
        rid = uuid.uuid4().hex
        send(self.ctl, {"v": 1, "id": rid, "op": op, "body": body or {}})
        with self.cv:
            assert self.cv.wait_for(lambda: rid in self.replies, timeout), op
            return self.replies.pop(rid)

    def wait_event(self, name, timeout=10):
        with self.cv:
            assert self.cv.wait_for(
                lambda: any(e["event"] == name for e in self.events), timeout), name
            return next(e for e in self.events if e["event"] == name)

    def stream(self, op, body):
        s = self.connect(5001)
        send(s, {"v": 1, "id": uuid.uuid4().hex, "op": op, "body": body})
        return s, recv(s)

    def screen(self):
        r = self.call("term.capture")
        assert r["ok"], r
        return r["result"]

    def wait_screen(self, pred, timeout=10):
        deadline = time.time() + timeout
        while True:
            text = self.screen()["text"]
            if pred(text):
                return text
            assert time.time() < deadline, f"screen never matched:\n{text}"
            time.sleep(0.1)

    def close(self):
        subprocess.run(["tmux", "-S", str(self.tmp / "tmux" / "tmux.sock"),
                        "kill-server"], capture_output=True)
        self.proc.kill()
        self.proc.wait()


@pytest.fixture
def guest(tmp_path):
    g = Guest(tmp_path)
    yield g
    g.close()


def start_cat(g):
    r = g.call("harness.start", {"argv": ["sh", "-c", "echo READY; exec cat"],
                                 "env": {"FC_TEST_VAR": "v1"}})
    assert r["ok"], r
    g.wait_screen(lambda t: "READY" in t)


# ── framing and hello ───────────────────────────────────────────────────────

def test_hello_is_first_and_heartbeats_follow(guest):
    h = guest.hello
    assert h["event"] == "hello"
    assert set(h["body"]) == {"boot_id", "agent_version", "guest_pub"}
    assert len(h["body"]["guest_pub"]) == 64
    hb = guest.wait_event("heartbeat", timeout=3)
    assert hb["seq"] >= 1 and hb["body"]["boot_id"] == h["body"]["boot_id"]


def test_the_heartbeat_carries_memtotal_minus_memavailable(guest):
    hb = guest.wait_event("heartbeat", timeout=3)
    assert hb["body"] == {"boot_id": guest.hello["body"]["boot_id"],
                          "mem_used_bytes": (16384000 - 12288000) * 1024}


@pytest.mark.parametrize("bad", [
    struct.pack(">I", 256 * 1024 + 1) + b"{}",
    struct.pack(">I", 5) + b"{nope",
    struct.pack(">I", 2) + b"[]",
])
def test_oversize_or_unparseable_record_closes_the_connection(guest, bad):
    s = guest.connect(5001)
    s.sendall(bad)
    try:
        assert s.recv(1) == b""
    except ConnectionResetError:
        pass          # closed with our bytes unread: also a close


def test_unknown_op_is_refused(guest):
    r = guest.call("bundle.nonsense")
    assert r["ok"] is False and r["refusal"] == "unknown-op" and r["end"] is True


# ── B1: terminal ────────────────────────────────────────────────────────────

def test_harness_start_runs_argv_in_tmux_and_reports_exit(guest):
    r = guest.call("harness.start",
                   {"argv": ["sh", "-c", 'echo "var=$FC_TEST_VAR"; sleep 1; exit 7'],
                    "env": {"FC_TEST_VAR": "v1"}})
    assert r["ok"], r
    assert guest.wait_event("harness.started")["body"]["pid"] == r["result"]["pid"]
    scr = guest.screen()
    assert "var=v1" in scr["text"] and (scr["rows"], scr["cols"]) == (40, 120)
    assert guest.call("harness.start", {"argv": ["true"]})["refusal"] == "harness-running"
    assert guest.wait_event("harness.exited")["body"] == {"code": 7}
    assert guest.call("term.capture")["refusal"] == "harness-not-running"


def test_a_later_control_connection_replays_the_latest_setup_and_harness_events(guest):
    """§10.3 (P10): on a control connection after the first of a boot, the
    hello is followed by the latest setup.exited, harness.started and
    harness.exited, in the order they happened, and nothing else."""
    assert guest.call("setup.run", {"argv": ["sh", "-c", "exit 2"]})["ok"]
    guest.wait_event("setup.exited")
    assert guest.call("harness.start", {"argv": ["sh", "-c", "sleep 0.5; exit 5"]})["ok"]
    guest.wait_event("harness.exited")
    assert guest.call("harness.start", {"argv": ["sh"]})["ok"]
    with guest.cv:
        assert guest.cv.wait_for(lambda: len(
            [e for e in guest.events if e["event"] == "harness.started"]) == 2, 10)
    started = [e for e in guest.events if e["event"] == "harness.started"]
    again = guest.connect(5000)
    hello = recv(again)
    assert hello["event"] == "hello" and hello["body"]["boot_id"] == guest.hello["body"]["boot_id"]
    replayed = [recv(again) for _ in range(3)]
    assert [r["event"] for r in replayed] == ["setup.exited", "harness.exited", "harness.started"]
    assert replayed[0]["body"]["code"] == 2 and replayed[1]["body"] == {"code": 5}
    assert replayed[2] == started[-1]                 # the latest, as it was sent
    again.settimeout(0.5)
    nxt = recv(again)                                 # only heartbeats after them
    assert nxt is None or nxt["event"] == "heartbeat"
    again.close()


def test_the_first_control_connection_of_a_boot_replays_nothing(tmp_path):
    g = Guest(tmp_path)
    try:
        g.ctl.settimeout(0.5)
        assert g.hello["event"] == "hello"
        time.sleep(0.4)
        with g.cv:
            assert all(e["event"] == "heartbeat" for e in g.events)
    finally:
        g.close()


def test_send_text_uses_tmux_send_sequence_and_dedups_send_id(tmp_path):
    log = tmp_path / "tmux.log"
    g = Guest(tmp_path, wrap_tmux_log=log)
    try:
        start_cat(g)
        log.write_text("")
        r = g.call("term.send_text", {"send_id": "s1", "text": "hello there"})
        assert r["ok"] and r["result"]["delivered"], r
        seq_ops = {"load-buffer", "paste-buffer", "delete-buffer", "send-keys"}
        lines = [ln for ln in log.read_text().splitlines()
                 if ln.split()[2] in seq_ops]     # not the watcher's polls
        calls = [ln.split()[2] for ln in lines]
        assert calls == ["load-buffer", "paste-buffer", "delete-buffer",
                         "send-keys", "send-keys"]
        paste = lines[1]
        assert " -p " in paste           # bracketed paste, as tmux_send
        g.wait_screen(lambda t: t.count("hello there") == 2)  # echo + cat
        again = g.call("term.send_text", {"send_id": "s1", "text": "hello there"})
        assert again["ok"] and again["result"]["duplicate"] is True
        time.sleep(1.0)
        assert g.screen()["text"].count("hello there") == 2   # not typed again
    finally:
        g.close()


def test_keys_and_capture(guest):
    start_cat(guest)
    r = guest.call("term.keys", {"keys": ["x", "y", "z", "Enter"]})
    assert r["ok"], r
    guest.wait_screen(lambda t: t.count("xyz") == 2)
    assert guest.call("term.keys", {"keys": "x"})["refusal"] == "bad-request"


def _read_until(s, pred, timeout=10):
    seen = b""
    deadline = time.time() + timeout
    while not pred(seen):
        assert time.time() < deadline, seen[-500:]
        rec = recv(s)
        assert rec is not None and "data_b64" in rec, rec
        seen += base64.b64decode(rec["data_b64"])
    return seen


def test_attach_is_an_interactive_terminal_with_resize(guest):
    start_cat(guest)
    s, start = guest.stream("term.attach", {"rows": 30, "cols": 100})
    assert start["ok"] and start["end"] is False
    _read_until(s, lambda b: b"READY" in b)
    send(s, {"data_b64": base64.b64encode(b"typed-in\r").decode()})
    _read_until(s, lambda b: b"typed-in" in b)
    guest.wait_screen(lambda t: t.count("typed-in") == 2)
    # The pane is the client's size less tmux's status line.
    assert (guest.screen()["rows"], guest.screen()["cols"]) == (29, 100)
    send(s, {"resize": {"rows": 25, "cols": 90}})
    deadline = time.time() + 5
    while (guest.screen()["rows"], guest.screen()["cols"]) != (24, 90):
        assert time.time() < deadline, guest.screen()
        time.sleep(0.1)
    s.close()      # detaches; the harness keeps running
    time.sleep(0.3)
    assert guest.call("term.capture")["ok"]


def test_read_only_attach_ignores_input(guest):
    start_cat(guest)
    s, start = guest.stream("term.attach", {"rows": 40, "cols": 120, "read_only": True})
    assert start["ok"]
    _read_until(s, lambda b: b"READY" in b)
    send(s, {"data_b64": base64.b64encode(b"sneaky\r").decode()})
    time.sleep(0.8)
    assert "sneaky" not in guest.screen()["text"]
    s.close()


# ── B2: transcript, files, setup ────────────────────────────────────────────

def _collect(s, want_total, timeout=10):
    """Read transcript records until want_total bytes; return per-file bytes."""
    got: dict[str, bytearray] = {}
    starts: dict[str, int] = {}
    n = 0
    deadline = time.time() + timeout
    while n < want_total:
        assert time.time() < deadline, (n, want_total)
        rec = recv(s)
        assert rec is not None and set(rec) == {"file", "offset", "data_b64"}, rec
        buf = got.setdefault(rec["file"], bytearray())
        starts.setdefault(rec["file"], rec["offset"])
        assert rec["offset"] == starts[rec["file"]] + len(buf)   # contiguous
        data = base64.b64decode(rec["data_b64"])
        buf += data
        n += len(data)
    return got, starts


def test_transcript_follow_streams_appends_and_new_files(guest):
    a = guest.transcripts / "-workspace-repo" / "a.jsonl"
    a.parent.mkdir()
    a.write_bytes(b'{"n":1}\n')
    s, start = guest.stream("transcript.follow", {"from": {}})
    assert start["ok"] and start["end"] is False
    got, _ = _collect(s, 8)
    assert got == {"-workspace-repo/a.jsonl": bytearray(b'{"n":1}\n')}
    with a.open("ab") as f:
        f.write(b'{"n":2}\n')
    b = guest.transcripts / "-workspace-repo" / "abc" / "subagents" / "b.jsonl"
    b.parent.mkdir(parents=True)
    b.write_bytes(b"x" * 100_000)            # crosses the chunk size
    got, starts = _collect(s, 8 + 100_000)
    assert got["-workspace-repo/a.jsonl"] == b'{"n":2}\n'
    assert starts["-workspace-repo/a.jsonl"] == 8
    assert bytes(got["-workspace-repo/abc/subagents/b.jsonl"]) == b"x" * 100_000
    s.close()


def _name_harness(guest, name):
    """launch.json as bundle.apply leaves it, naming the session's harness."""
    doc = guest.root / ".autonomy" / "launch.json"
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text(json.dumps({"v": 1, "harness": {"name": name, "argv": ["sh"], "env": {}}}))


@pytest.mark.parametrize("harness,rel", [
    ("codex", "2026/11/20/rollout-2026-11-20T03-00-00-0199aa.jsonl"),
    ("grok", "%2Fworkspace%2Frepo/0199bb2c-0d1e-7f00-9a00-000000000001/updates.jsonl"),
])
def test_transcript_follow_streams_the_named_harnesss_root(guest, harness, rel):
    """auto-2uxol.5: launch.json names codex or grok and transcript.follow
    streams that harness's transcript directory, paths relative to it, as
    a container mounts the run directory's sessions/ there."""
    _name_harness(guest, harness)
    root = {"codex": guest.codex, "grok": guest.grok}[harness]
    path = root / rel
    path.parent.mkdir(parents=True)
    path.write_bytes(b'{"type":"session_meta"}\n')
    (guest.transcripts / "claude-only.jsonl").write_bytes(b"not this harness\n")
    s, start = guest.stream("transcript.follow", {"from": {}})
    assert start["ok"] and start["result"]["root"] == str(root)
    got, _ = _collect(s, 24)
    assert got == {rel: bytearray(b'{"type":"session_meta"}\n')}
    s.close()


def test_the_guests_transcript_roots_are_the_launchers_transcript_mounts():
    """One mapping in two places (the guest image carries no agents/
    package): the guest's per-harness roots are where a container mounts
    each harness's transcript (session_launcher.transcript_dir)."""
    import re as _re

    from agents.session_launcher import transcript_dir

    src = AGENT.read_text()
    table = src[src.index("TRANSCRIPT_ROOTS = {"):src.index("}", src.index("TRANSCRIPT_ROOTS = {"))]
    roots = dict(_re.findall(r'"(\w+)": ENV\.get\("[A-Z_]+", "([^"]+)"\)', table))
    assert roots == {h: transcript_dir(h) for h in ("claude", "codex", "grok")}


def test_only_the_harnesss_transcript_files_are_streamed(guest):
    """What the member's dashboard refuses never travels (its
    TRANSCRIPT_LAYOUTS): Grok's sidecars and prompt history stay in the
    guest; its updates.jsonl and summary.json are streamed."""
    _name_harness(guest, "grok")
    session = guest.grok / "%2Fworkspace%2Frepo" / "0199bb2c"
    session.mkdir(parents=True)
    (session / "updates.jsonl").write_bytes(b"u\n")
    (session / "summary.json").write_bytes(b"{}")
    for side in ("chat_history.jsonl", "events.jsonl", "rewind_points.jsonl", "feedback.jsonl"):
        (session / side).write_bytes(b"sidecar\n")
    (session.parent / "prompt_history.jsonl").write_bytes(b"prompts\n")
    s, _start = guest.stream("transcript.follow", {"from": {}})
    got, _ = _collect(s, 4)
    s.settimeout(1.0)
    try:
        more = recv(s)                        # nothing else arrives
    except (TimeoutError, socket.timeout):
        more = None
    s.close()
    assert set(got) == {"%2Fworkspace%2Frepo/0199bb2c/updates.jsonl",
                        "%2Fworkspace%2Frepo/0199bb2c/summary.json"}
    assert more is None, more


def test_the_guests_layouts_are_the_dashboards():
    """The guest streams exactly what Home's copy accepts: one set of
    patterns in two places (the guest image carries no tools.dashboard)."""
    from tools.dashboard import microvm_transcript

    home = getattr(microvm_transcript, "TRANSCRIPT_LAYOUTS", None)
    if home is None:
        pytest.skip("Home's TRANSCRIPT_LAYOUTS lands with auto-2uxol.10")
    import ast
    import re as _re

    tree = ast.parse(AGENT.read_text())
    node = next(n.value for n in tree.body if isinstance(n, ast.Assign)
                and any(getattr(t, "id", None) == "TRANSCRIPT_LAYOUTS" for t in n.targets))
    guest = eval(compile(ast.Expression(node), "fc-guest-agent", "eval"), {"re": _re})
    assert {h: [p.pattern for p in ps] for h, ps in guest.items()} == \
        {h: [p.pattern for p in ps] for h, ps in home.items()}


def test_a_claude_session_or_one_naming_no_harness_follows_claudes_root(guest):
    (guest.transcripts / "p").mkdir()
    (guest.transcripts / "p" / "s.jsonl").write_bytes(b"{}\n")
    for name in (None, "claude"):
        if name:
            _name_harness(guest, name)
        s, start = guest.stream("transcript.follow", {"from": {}})
        assert start["result"]["root"] == str(guest.transcripts)
        assert _collect(s, 3)[0] == {"p/s.jsonl": bytearray(b"{}\n")}
        s.close()


def test_transcript_follow_from_any_offset_is_identical(guest):
    data = bytes(range(256)) * 600               # 153600 bytes, several chunks
    (guest.transcripts / "p").mkdir()
    (guest.transcripts / "p" / "t.jsonl").write_bytes(data)
    for off in (0, 1, 49151, 49152, 100_000, len(data) - 1, len(data)):
        s, start = guest.stream("transcript.follow", {"from": {"p/t.jsonl": off}})
        assert start["ok"]
        if off < len(data):
            got, starts = _collect(s, len(data) - off)
            assert starts["p/t.jsonl"] == off and bytes(got["p/t.jsonl"]) == data[off:]
        s.close()


def test_transcript_follow_refuses_escaping_paths(guest):
    s, start = guest.stream("transcript.follow", {"from": {"../etc/passwd": 0}})
    assert start["ok"] is False and start["refusal"] == "path-refused"


def _put(guest, path, chunks, end=True, mode=None, size=None):
    body = {"path": str(path),
            "size": sum(len(c) for c in chunks) if size is None else size}
    if mode is not None:
        body["mode"] = mode
    s, start = guest.stream("files.put", body)
    if not start["ok"]:
        return start
    for c in chunks:
        send(s, {"data_b64": base64.b64encode(c).decode()})
    if not end:
        s.close()
        return None
    send(s, {"end": True})
    final = recv(s)
    s.close()
    return final


def test_files_put_is_atomic_and_get_reads_back(guest):
    target = guest.output / "deep" / "share.png"
    s, start = guest.stream("files.put", {"path": str(target), "mode": 0o640,
                                          "size": 70_010})
    assert start["ok"] and start["end"] is False
    send(s, {"data_b64": base64.b64encode(b"A" * 70_000).decode()})
    time.sleep(0.3)
    assert not target.exists()                       # nothing until end
    send(s, {"data_b64": base64.b64encode(b"B" * 10).decode()})
    send(s, {"end": True})
    final = recv(s)
    assert final["ok"] and final["end"] and final["result"] == {"size": 70_010}
    assert target.read_bytes() == b"A" * 70_000 + b"B" * 10
    assert stat.S_IMODE(target.stat().st_mode) == 0o640
    assert not list(target.parent.glob(".put-*"))

    g, start = guest.stream("files.get", {"path": str(target)})
    assert start["ok"] and start["result"] == {"size": 70_010, "mode": 0o640}
    data = b""
    while True:
        rec = recv(g)
        if rec.get("end"):
            break
        data += base64.b64decode(rec["data_b64"])
    assert data == target.read_bytes()


def test_files_put_abandoned_leaves_nothing(guest):
    target = guest.output / "half.bin"
    target.write_bytes(b"old")
    assert _put(guest, target, [b"new-but-partial"], end=False) is None
    time.sleep(0.3)
    assert target.read_bytes() == b"old"
    assert not list(guest.output.glob(".put-*"))


def test_files_put_refused_outside_writable_roots(guest, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (guest.output / "link").symlink_to(outside)
    for path in ("/etc/passwd", outside / "x", guest.output / "link" / "x",
                 guest.output / ".." / "escape"):
        r = _put(guest, path, [b"x"])
        assert r["ok"] is False and r["refusal"] == "path-refused", (path, r)
    assert not (outside / "x").exists()
    assert _put(guest, "relative/path", [b"x"])["refusal"] == "bad-request"


def test_files_get_reads_only_the_output_directory(guest, tmp_path):
    """auto-hcddq: files.get serves the session's output directory, as the
    dashboard's output route serves only the run directory."""
    outside = tmp_path / "elsewhere.txt"
    outside.write_text("not shared")
    (guest.output / "out-link").symlink_to(outside)
    (guest.transcripts / "t.jsonl").write_text("{}")
    for path in ("/etc/passwd", outside, guest.output / "out-link",
                 guest.output / ".." / "elsewhere.txt", guest.transcripts / "t.jsonl"):
        _, start = guest.stream("files.get", {"path": str(path)})
        assert start["ok"] is False and start["refusal"] == "path-refused", (path, start)


def test_files_get_refuses_a_fifo_without_waiting_on_it(guest):
    fifo = guest.output / "pipe"
    os.mkfifo(fifo)
    t0 = time.monotonic()
    _, start = guest.stream("files.get", {"path": str(fifo)})
    assert start["refusal"] == "path-refused" and time.monotonic() - t0 < 2


def test_files_put_never_writes_the_secrets_ramfs(guest):
    guest.secrets.mkdir(exist_ok=True)
    r = _put(guest, guest.secrets / "claude-credentials.json", [b"x"])
    assert (r["ok"], r["refusal"]) == (False, "path-refused")
    assert not (guest.secrets / "claude-credentials.json").exists()


def test_files_put_takes_at_most_the_declared_size(guest):
    """The host declares the size; more bytes than that are refused
    too-large and nothing lands (the session disk is the ceiling)."""
    target = guest.output / ".uploads" / "big.bin"
    r = _put(guest, target, [b"a" * 1000, b"b" * 1000], size=1500)
    assert (r["ok"], r["refusal"]) == (False, "too-large")
    time.sleep(0.2)
    assert not target.exists() and not list((guest.output / ".uploads").glob(".put-*"))
    _, start = guest.stream("files.put", {"path": str(target)})
    assert (start["ok"], start["refusal"]) == (False, "bad-request")    # size is required
    assert _put(guest, target, [b"a" * 1500], size=1500)["result"] == {"size": 1500}


def test_files_get_missing(guest):
    _, start = guest.stream("files.get", {"path": str(guest.output / "nope")})
    assert start["refusal"] == "not-found"


def _bundle(members):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, data, mode in members:
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), mode
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def test_bundle_apply_checks_hash_then_untars_into_guest_paths(guest):
    tar = _bundle([("home/agent/.claude/CLAUDE.md", b"# primer", 0o644),
                   ("workspace/output/.prompt.md", b"hello", 0o644),
                   ("opt/autonomy/bin/shim", b"#!/bin/sh\n", 0o4755)])
    path = guest.output / ".uploads" / "launch-bundle.tar"
    assert _put(guest, path, [tar])["ok"]
    bad = guest.call("bundle.apply", {"path": str(path), "sha256": "0" * 64})
    assert bad["ok"] is False and bad["refusal"] == "bundle-hash-mismatch"
    assert not (guest.root / "home").exists()
    r = guest.call("bundle.apply", {"path": str(path),
                                    "sha256": hashlib.sha256(tar).hexdigest()})
    assert r["ok"] and r["result"] == {"files": 3, "repos": []}, r
    assert (guest.root / "home/agent/.claude/CLAUDE.md").read_bytes() == b"# primer"
    assert (guest.root / "workspace/output/.prompt.md").read_bytes() == b"hello"
    shim = guest.root / "opt/autonomy/bin/shim"
    assert stat.S_IMODE(shim.stat().st_mode) == 0o755      # setuid stripped


def _git(cwd, *args):
    return subprocess.run(["git", "-c", f"safe.directory={cwd}", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


@pytest.fixture
def clone(tmp_path):
    """A managed clone as Home has it: master with history, and work on a
    side branch that is not the base."""
    repo = tmp_path / "managed" / "autonomy.git"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    for i in range(3):
        (repo / "file.txt").write_text(f"v{i}\n")
        _git(repo, "add", "file.txt")
        _git(repo, "commit", "-q", "-m", f"commit {i}")
    _git(repo, "checkout", "-q", "-b", "side")
    (repo / "side.txt").write_text("not on the base\n")
    _git(repo, "add", "side.txt")
    _git(repo, "commit", "-q", "-m", "side work")
    _git(repo, "checkout", "-q", "master")
    return repo


def _launch_with_repo(clone, mount, *, writable=True, owner=None, sha_wrong=False):
    """A launch bundle as Home builds one: launch.json naming the repo, and
    the git bundle Home's own microvm_launch_repo.bundle_repo writes."""
    from tools.dashboard import microvm_launch_repo

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        entry = microvm_launch_repo.bundle_repo(clone, tar, "repos/autonomy.bundle")
        entry.update(mount=str(mount), writable=writable,
                     session_branch="session/auto-vm-1" if writable else None)
        if sha_wrong:
            entry["sha256"] = "0" * 64
        doc = json.dumps({"v": 1, "repos": [entry]}).encode()
        info = tarfile.TarInfo(".autonomy/launch.json")
        info.size, info.mode = len(doc), 0o644
        if owner is not None:
            info.uid = info.gid = owner
        tar.addfile(info, io.BytesIO(doc))
    return buf.getvalue(), entry


def _apply(guest, tar):
    path = guest.output / ".uploads" / "launch-bundle.tar"
    assert _put(guest, path, [tar])["ok"]
    return guest.call("bundle.apply", {"path": str(path),
                                       "sha256": hashlib.sha256(tar).hexdigest()})


def test_bundle_apply_clones_each_repository_onto_its_session_branch(guest, clone):
    """E1 (§10.3): after the untar, each launch.json repo's git bundle is
    cloned at its mount, on its session branch at the base commit, with its
    history and only the base; a second apply leaves the checkout as is."""
    mount = guest.worktree / "repo"
    tar, entry = _launch_with_repo(clone, mount)
    r = _apply(guest, tar)
    assert r["ok"], r
    assert r["result"]["repos"] == [{"mount": str(mount), "cloned": True,
                                     "head": "session/auto-vm-1"}]
    assert _git(mount, "rev-parse", "--abbrev-ref", "HEAD") == "session/auto-vm-1"
    assert _git(mount, "rev-parse", "HEAD") == entry["base_commit"] == _git(clone, "rev-parse",
                                                                             "master")
    assert (mount / "file.txt").read_text() == "v2\n" and not (mount / "side.txt").exists()
    assert _git(mount, "rev-list", "--count", "HEAD") == "3"
    assert _git(mount, "status", "--porcelain") == ""
    (mount / "work.txt").write_text("the session's own work\n")
    again = _apply(guest, tar)
    assert again["result"]["repos"] == [{"mount": str(mount), "cloned": False}]
    assert (mount / "work.txt").exists()


def test_a_read_only_repository_is_detached_at_the_base(guest, clone):
    mount = guest.worktree / "docs"
    tar, entry = _launch_with_repo(clone, mount, writable=False)
    assert _apply(guest, tar)["ok"]
    assert _git(mount, "rev-parse", "--abbrev-ref", "HEAD") == "HEAD"
    assert _git(mount, "rev-parse", "HEAD") == entry["base_commit"]


def test_the_default_roots_admit_any_workspace_checkout_and_still_refuse_the_system(monkeypatch):
    """auto-q8xz1: a session VM runs the agent with its DEFAULT roots
    (fc-init-session sets no FC_WRITABLE_ROOTS), and a workspace's checkout
    is cloned at its declared mount, /workspace/<name> as in the container:
    widgets-ng's /workspace/widgets was refused, only /workspace/repo
    passed. The default is read from the agent itself with the override
    unset; the harness above always sets it, so it never saw the default."""
    import importlib.machinery
    import importlib.util
    monkeypatch.delenv("FC_WRITABLE_ROOTS", raising=False)
    monkeypatch.setenv("FC_IDKIT_DIR", str(REPO / "tools/network/idkit"))
    loader = importlib.machinery.SourceFileLoader("fc_guest_agent_defaults", str(AGENT))
    agent = importlib.util.module_from_spec(
        importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(agent)
    for mount in ("/workspace/widgets", "/workspace/widgets_ng", "/workspace/repo"):
        agent._check_under_roots(os.path.realpath(mount))
    for outside in ("/etc/x", "/usr/local/bin/x", "/root/x", "/workspacex/y"):
        with pytest.raises(agent.Refusal) as refused:
            agent._check_under_roots(os.path.realpath(outside))
        assert "outside the writable roots" in str(refused.value), outside


def test_a_repository_bundle_that_is_not_the_one_named_or_mounted_outside_is_refused(
        guest, clone, tmp_path):
    mount = guest.worktree / "repo"
    r = _apply(guest, _launch_with_repo(clone, mount, sha_wrong=True)[0])
    assert (r["ok"], r["refusal"]) == (False, "bundle-invalid") and not (mount / ".git").exists()
    r = _apply(guest, _launch_with_repo(clone, tmp_path / "elsewhere")[0])
    assert (r["ok"], r["refusal"]) == (False, "path-refused")
    assert not (tmp_path / "elsewhere").exists()


@pytest.mark.skipif(os.geteuid() != 0, reason="chown needs root")
def test_the_clone_is_owned_as_the_bundles_files_are(guest, clone):
    """§10.3: the bundle's files are owned by the session user; so is the
    clone (its owner is launch.json's, as the tar gave it)."""
    mount = guest.worktree / "repo"
    tar, _entry = _launch_with_repo(clone, mount, owner=1234)
    assert _apply(guest, tar)["ok"]
    owners = {os.lstat(os.path.join(root, n)).st_uid
              for root, dirs, files in os.walk(mount) for n in [*dirs, *files]}
    assert owners == {1234} and mount.stat().st_uid == 1234


# ── shutdown (auto-2uxol.3) ─────────────────────────────────────────────────

def test_shutdown_stops_the_harness_syncs_and_ends_the_agent(guest):
    start_cat(guest)
    r = guest.call("shutdown", {"grace_s": 2})
    assert r["ok"] and r["result"] == {"synced": True}, r
    guest.proc.wait(timeout=5)                   # outside a VM the agent exits instead of rebooting
    assert guest.proc.returncode == 0
    tmux = subprocess.run(["tmux", "-S", str(guest.tmp / "tmux" / "tmux.sock"), "has-session", "-t", "main"],
                          capture_output=True)
    assert tmux.returncode != 0                  # the harness's session is gone


# ── the session user (auto-2uxol.2) ───────────────────────────────────────

def _recorded_user():
    """A non-root user when the tests run as root (a throwaway container):
    nobody; otherwise this user, the only one a non-root agent can become."""
    return pwd.getpwnam("nobody") if os.geteuid() == 0 else pwd.getpwuid(os.getuid())


def test_setup_harness_and_attach_run_as_the_recorded_user_with_its_environment(tmp_path):
    pw = _recorded_user()
    # The user must reach the tmux socket and the working directory.
    shared = Path(tempfile.mkdtemp(prefix="fc-agent-user-")); shared.chmod(0o755)
    work = shared / "work"; work.mkdir(); os.chown(work, pw.pw_uid, pw.pw_gid)
    g = Guest(tmp_path, tmux_dir=shared / "tmux", session_user={
        "user": pw.pw_name, "working_dir": str(work),
        "env": ["PATH=/usr/local/bin:/usr/bin:/bin", "IMAGE_VAR=from-image", "OVER=image", "HOME=/wrong"]})
    try:
        show = 'echo "uid=$(id -u) home=$HOME img=$IMAGE_VAR over=$OVER at=$(pwd) path=$PATH"'
        r = g.call("setup.run", {"argv": ["sh", "-c", show], "env": {"OVER": "request"}})
        assert r["ok"], r
        want = (f"uid={pw.pw_uid} home={pw.pw_dir} img=from-image over=request at={work} "
                f"path=/usr/local/bin:/usr/bin:/bin")
        assert g.wait_event("setup.exited")["body"]["log_tail"].strip() == want
        r = g.call("harness.start", {"argv": ["sh", "-c", show + "; exec cat"], "env": {"OVER": "request"}})
        assert r["ok"], r
        g.wait_screen(lambda t: want in t.replace("\n", ""))   # the line wraps at 120 columns
        assert pwd.getpwuid(os.stat(shared / "tmux" / "tmux.sock").st_uid).pw_name == pw.pw_name
        # The pane's uid is shown above by the harness itself (id -u in want),
        # not read from /proc, which a test process may not share.
        assert isinstance(r["result"]["pid"], int) and r["result"]["pid"] > 0
        # The terminal attach is a tmux client running as that user (container
        # parity: a container's attach runs as the container's user).
        s = g.connect(5001)
        send(s, {"v": 1, "id": "a1", "op": "term.attach", "body": {"rows": 24, "cols": 80}})
        assert recv(s)["ok"]
        clients = []
        for _ in range(50):
            clients = subprocess.run(
                ["tmux", "-S", str(shared / "tmux" / "tmux.sock"), "list-clients", "-F", "#{client_uid}"],
                capture_output=True, text=True).stdout.split()
            if clients:
                break
            time.sleep(0.1)
        assert clients == [str(pw.pw_uid)], clients     # tmux's own record of the client's uid
        s.close()
    finally:
        g.close()
        shutil.rmtree(shared, ignore_errors=True)


def test_bundle_files_and_the_directories_it_creates_belong_to_the_recorded_user(tmp_path):
    pw = _recorded_user()
    g = Guest(tmp_path, session_user={"user": pw.pw_name, "env": []})
    try:
        tar = _bundle([("home/agent/.claude/CLAUDE.md", b"# primer", 0o644),
                       (".autonomy/launch.json", b"{}", 0o644)])   # members are uid 0
        path = g.output / ".uploads" / "launch-bundle.tar"
        assert _put(g, path, [tar])["ok"]
        r = g.call("bundle.apply", {"path": str(path), "sha256": hashlib.sha256(tar).hexdigest()})
        assert r["ok"], r
        for p in ("home", "home/agent", "home/agent/.claude", "home/agent/.claude/CLAUDE.md",
                  ".autonomy", ".autonomy/launch.json"):
            st = os.lstat(g.root / p)
            assert (st.st_uid, st.st_gid) == (pw.pw_uid, pw.pw_gid), p
    finally:
        g.close()


def test_bundle_apply_refuses_a_non_tar(guest):
    path = guest.output / ".uploads" / "launch-bundle.tar"
    data = b"not a tar at all" * 100
    assert _put(guest, path, [data])["ok"]
    r = guest.call("bundle.apply", {"path": str(path),
                                    "sha256": hashlib.sha256(data).hexdigest()})
    assert r["refusal"] == "bundle-invalid"


def test_setup_run_emits_exit_code_and_log_tail(guest):
    r = guest.call("setup.run", {"argv": ["sh", "-c", 'echo "setup $X"; exit 3'],
                                 "env": {"X": "ran"}})
    assert r["ok"], r
    ev = guest.wait_event("setup.exited")["body"]
    assert ev["code"] == 3 and "setup ran" in ev["log_tail"]
    assert (guest.output / ".setup-exit").read_text().strip() == "3"
    assert "setup ran" in (guest.output / ".setup.log").read_text()


def test_setup_and_harness_run_in_the_cwd_they_are_given(guest):
    """Note v14 §10.3: setup.run and harness.start take cwd, launch.json's
    working_dir; a relative or missing directory is refused."""
    work = guest.worktree
    r = guest.call("setup.run", {"argv": ["sh", "-c", "pwd"], "cwd": str(work)})
    assert r["ok"], r
    assert guest.wait_event("setup.exited")["body"]["log_tail"].strip() == str(work)
    r = guest.call("harness.start", {"argv": ["sh", "-c", 'echo "at=$(pwd)"; exec cat'],
                                     "cwd": str(work)})
    assert r["ok"], r
    guest.wait_screen(lambda t: f"at={work}" in t)
    for bad in ("relative/dir", str(work / "missing"), 7):
        for op in ("setup.run", "harness.start"):
            assert guest.call(op, {"argv": ["true"], "cwd": bad})["refusal"] == "bad-request"


def test_the_setup_log_tail_is_the_last_20_lines_at_most_1000_characters(guest):
    r = guest.call("setup.run", {"argv": ["sh", "-c",
                                          'i=0; while [ $i -lt 60 ]; do '
                                          'echo "line $i $(printf "%080d" 0)"; i=$((i+1)); done']})
    assert r["ok"], r
    tail = guest.wait_event("setup.exited")["body"]["log_tail"]
    assert len(tail) <= 1000 and len(tail.splitlines()) <= 20
    assert tail.endswith("line 59 " + "0" * 80)


def test_a_refusal_detail_is_at_most_300_characters_and_cancel_is_no_record(guest):
    long_op = "x" * 1000
    r = guest.call(long_op)
    assert r["refusal"] == "unknown-op" and len(r["detail"]) <= 300
    # Contract V has no cancel record (note v15): one is answered as any
    # record with no known op.
    rid = uuid.uuid4().hex
    send(guest.ctl, {"v": 1, "id": rid, "cancel": "something"})
    with guest.cv:
        assert guest.cv.wait_for(lambda: rid in guest.replies, 10)
        assert guest.replies.pop(rid)["refusal"] == "unknown-op"


def test_the_agent_does_not_start_when_the_relay_cannot_listen(tmp_path):
    taken = socket.socket()
    taken.bind(("127.0.0.1", 0))
    taken.listen(1)
    port = taken.getsockname()[1]
    vsock = tmp_path / "vsock"
    vsock.mkdir()
    env = {**os.environ, "FC_GUEST_VSOCK_DIR": str(vsock),
           "FC_IDKIT_DIR": str(REPO / "tools/network/idkit"),
           "FC_RELAY_BIND": "127.0.0.1", "FC_RELAY_PORT": str(port),
           "FC_TMUX_SOCKET": str(tmp_path / "tmux" / "tmux.sock")}
    try:
        proc = subprocess.run([sys.executable, str(AGENT)], env=env, capture_output=True,
                              text=True, timeout=20)
    finally:
        taken.close()
    assert proc.returncode != 0
    assert f"relay cannot listen on 127.0.0.1:{port}" in proc.stderr
    assert not (vsock / "ready").exists()


# ── B3: the relay endpoint ──────────────────────────────────────────────────

def test_relay_forwards_bytes_unread_over_6000(guest):
    host = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    host.bind(str(guest.vsock / "host_6000.sock"))
    host.listen(4)
    received = []

    def fake_host():
        c, _ = host.accept()
        buf = b""
        while not buf.endswith(b"END"):
            buf += c.recv(65536)
        received.append(buf)
        c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        c.close()

    t = threading.Thread(target=fake_host, daemon=True)
    t.start()
    raw = (b"POST /api/x HTTP/1.1\r\nHost: 127.0.0.1:8080\r\n"
           b"Authorization: Bearer forged\r\nX-Autonomy-Session: other\r\n"
           b"\r\n\x00\xffnot-http-at-all END")
    with socket.create_connection(("127.0.0.1", guest.relay_port), timeout=5) as c:
        c.sendall(raw)
        reply = b""
        while True:
            b = c.recv(65536)
            if not b:
                break
            reply += b
    t.join(5)
    assert received == [raw]          # byte for byte: the guest strips nothing
    assert reply.endswith(b"\r\n\r\nok")
    host.close()


def test_relay_answers_503_within_a_second_without_a_host(guest):
    t0 = time.time()
    with socket.create_connection(("127.0.0.1", guest.relay_port), timeout=5) as c:
        c.sendall(b"GET /api/x HTTP/1.1\r\nHost: x\r\n\r\n")
        reply = c.recv(65536)
    assert time.time() - t0 < 1.0
    assert reply.startswith(b"HTTP/1.1 503 ")
    assert json.loads(reply.split(b"\r\n\r\n", 1)[1])["refusal"] == "dashboard-unreachable"


# ── B4: secrets ─────────────────────────────────────────────────────────────

def _sealed(pub, data):
    return base64.b64encode(sealing.seal(data, pub, PURPOSE)).decode()


@pytest.mark.skipif(os.geteuid() != 0, reason="mounting ramfs needs root")
def test_secrets_write_lands_in_ramfs_with_name_uid_mode(guest):
    pub = guest.hello["body"]["guest_pub"]
    r = guest.call("secrets.write", {"name": "claude-credentials.json",
                                     "sealed_b64": _sealed(pub, b"s3cr3t-token"),
                                     "uid": 1000, "mode": 0o400})
    assert r["ok"], r
    path = guest.secrets / "claude-credentials.json"
    st = path.stat()
    assert path.read_bytes() == b"s3cr3t-token"
    assert (st.st_uid, stat.S_IMODE(st.st_mode)) == (1000, 0o400)
    # The directory as agents/secret_ramfs.py leaves a container's: the
    # session user's, 0700.
    d = os.stat(guest.secrets)
    assert (d.st_uid, stat.S_IMODE(d.st_mode)) == (1000, 0o700)
    mounts = Path("/proc/mounts").read_text().splitlines()
    assert any(m.split()[1] == str(guest.secrets) and m.split()[2] == "ramfs"
               for m in mounts)
    assert not list(guest.secrets.glob(".*.tmp"))
    d = guest.call("secrets.destroy", {"name": "claude-credentials.json"})
    assert d["ok"] and d["result"]["removed"] and not path.exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="as root the ramfs mounts")
def test_secrets_write_fails_closed_without_ramfs(guest):
    pub = guest.hello["body"]["guest_pub"]
    r = guest.call("secrets.write", {"name": "k", "sealed_b64": _sealed(pub, b"x"),
                                     "uid": os.getuid(), "mode": 0o600})
    assert r["refusal"] == "secrets-not-ramfs"
    assert not (guest.secrets / "k").exists()


def test_secret_sealed_to_another_key_is_refused(guest):
    _, other_pub = sealing.derive_encapsulation_keypair(os.urandom(32), PURPOSE)
    r = guest.call("secrets.write", {"name": "k", "sealed_b64": _sealed(other_pub, b"x"),
                                     "uid": 0, "mode": 0o600})
    assert r["ok"] is False and r["refusal"] == "guest-key-changed"
    wrong_purpose = base64.b64encode(sealing.seal(
        b"x", guest.hello["body"]["guest_pub"], "some.other.purpose")).decode()
    r = guest.call("secrets.write", {"name": "k", "sealed_b64": wrong_purpose,
                                     "uid": 0, "mode": 0o600})
    assert r["refusal"] == "guest-key-changed"
    assert not (guest.secrets / "k").exists()


@pytest.mark.parametrize("name", ["../x", "a/b", "", ".hidden", "x" * 200])
def test_secret_names_are_plain_file_names(guest, name):
    pub = guest.hello["body"]["guest_pub"]
    r = guest.call("secrets.write", {"name": name, "sealed_b64": _sealed(pub, b"x"),
                                     "uid": 0, "mode": 0o600})
    assert r["refusal"] == "bad-request"


# ── the one-shot exec on 5005 ───────────────────────────────────────────────

def test_one_shot_exec_on_5005(guest):
    s = guest.connect(5005)
    s.sendall(json.dumps({"argv": ["sh", "-c", "echo hi; exit 4"]}).encode() + b"\n")
    out = b""
    while True:
        b = s.recv(65536)
        if not b:
            break
        out += b
    assert out == b"hi\n\n\0FCEXIT 4\n"


# ── E5.2: folder mounts, the writable slot, the commit directory ───────────
# (auto-effaw, graph://e76eed17-f80 §8.2, §8.1.6, T1-T3). The mount-side
# commands are stand-ins on PATH that log their argv and keep a mount table
# in a file, so these run unprivileged; the real mounts are exercised in a VM
# (and below, as root, on loop devices).

FAKE_TOOLS = r'''#!/bin/sh
log="$FAKE_DIR/log"; table="$FAKE_DIR/mounted"; touch "$table"
printf '%s %s\n' "$(basename "$0")" "$*" >> "$log"
last=""; for a in "$@"; do last="$a"; done
case "$(basename "$0")" in
  mount)
    case "$*" in *remount*) [ -e "$FAKE_DIR/busy" ] && { echo busy >&2; exit 32; }; exit 0;; esac
    [ -e "$FAKE_DIR/fail-$(basename "$last")" ] && { echo failed >&2; exit 32; }
    echo "$last" >> "$table";;
  umount)
    [ -e "$FAKE_DIR/busy" ] && { echo "target is busy" >&2; exit 32; }
    grep -vxF "$last" "$table" > "$table.new"; mv "$table.new" "$table";;
  mountpoint) grep -qxF "$last" "$table";;
  resize2fs) :;;
esac
'''


class SlotGuest(Guest):
    def __init__(self, tmp: Path, **kw):
        self.fake = tmp / "fake"
        bindir = tmp / "fakebin"
        for d in (self.fake, bindir):
            d.mkdir()
        for name in ("mount", "umount", "mountpoint", "resize2fs"):
            (bindir / name).write_text(FAKE_TOOLS)
            (bindir / name).chmod(0o755)
        sysblock = tmp / "sys-block"
        for name in ("vda", "vdb", "vdc", "vdd", "vde", "vdf", "loop0"):
            (sysblock / name).mkdir(parents=True)
        self.folder_w = tmp / "folder-w"
        super().__init__(tmp, extra_env={
            "PATH": f"{bindir}:{os.environ['PATH']}", "FAKE_DIR": str(self.fake),
            "FC_SYS_BLOCK": str(sysblock)}, **kw)

    def log(self):
        p = self.fake / "log"
        return p.read_text().splitlines() if p.exists() else []

    def mounted(self):
        p = self.fake / "mounted"
        return p.read_text().split() if p.exists() else []

    def clone(self):
        """What the host's clone holds when the slot mounts: current/."""
        (self.folder_w / "current").mkdir(parents=True)
        (self.folder_w / "current" / "README").write_text("v1")


@pytest.fixture
def slot(tmp_path):
    g = SlotGuest(tmp_path)
    yield g
    g.close()


def _mount_slot(g, **extra):
    work = g.tmp / "work" / "docs"
    body = {"path": str(work), "commit_dir": f"{work}-commit", **extra}
    return work, g.call("slot.mount", body)


def test_folders_mount_mounts_each_drive_read_only_as_squashfs(slot):
    a, b = slot.tmp / "ro" / "a", slot.tmp / "ro" / "b"
    r = slot.call("folders.mount", {"folders": [{"device": "/dev/vdd", "path": str(a)},
                                                {"device": "/dev/vde", "path": str(b)}]})
    assert r["ok"], r
    assert [f["mounted"] for f in r["result"]["folders"]] == [True, True]
    mounts = [line for line in slot.log() if line.startswith("mount ")]
    assert mounts == [f"mount -t squashfs -o ro /dev/vdd {a}",
                      f"mount -t squashfs -o ro /dev/vde {b}"]
    assert a.is_dir() and b.is_dir()
    # Again (a restarted start sequence): nothing is mounted twice.
    r = slot.call("folders.mount", {"folders": [{"device": "/dev/vdd", "path": str(a)}]})
    assert r["result"]["folders"] == [{"path": str(a), "mounted": False}]
    assert len([line for line in slot.log() if line.startswith("mount ")]) == 2


@pytest.mark.parametrize("entry", [
    {"device": "/dev/sda", "path": "/x"},
    {"device": "/etc/passwd", "path": "/x"},
    {"device": "/dev/vdd; rm -rf /", "path": "/x"},
    {"device": "/dev/vdd", "path": "relative"},
    {"device": "/dev/vdd", "path": "/"},
    "nope",
])
def test_folders_mount_refuses_a_device_or_path_the_host_would_not_choose(slot, entry):
    r = slot.call("folders.mount", {"folders": [entry]})
    assert r["ok"] is False and r["refusal"] in ("bad-request", "path-refused"), r
    assert not [line for line in slot.log() if line.startswith("mount ")]


def test_slot_mount_grows_mounts_and_binds_current_and_commit(slot):
    slot.clone()
    work, r = _mount_slot(slot)
    assert r["ok"], r
    res = r["result"]
    assert res["device"] == "/dev/vdf"                 # the last drive is the slot
    assert (res["path"], res["commit_dir"], res["mounted"]) == (str(work), f"{work}-commit", True)
    fw = slot.folder_w
    assert [line for line in slot.log() if not line.startswith("mountpoint")] == [
        f"mount -t ext4 /dev/vdf {fw}",
        "resize2fs /dev/vdf",
        f"mount --bind {fw}/current {work}",
        f"mount --bind {fw}/commit {work}-commit",
    ]
    assert (fw / "commit").is_dir()
    st = os.stat(work)
    assert (st.st_uid, st.st_gid) == (os.getuid(), os.getgid())   # the session user
    # The host's idempotent grant: the same mount, nothing done again.
    _, again = _mount_slot(slot)
    assert again["ok"] and again["result"]["mounted"] is False
    assert again["result"]["mark_ns"] == res["mark_ns"]
    assert len([line for line in slot.log() if line.startswith("mount ")]) == 3
    # Another path while it is mounted is refused.
    r = slot.call("slot.mount", {"path": str(slot.tmp / "other"),
                                 "commit_dir": str(slot.tmp / "other-commit")})
    assert r["refusal"] == "slot-in-use"


def test_slot_mount_takes_the_device_the_host_names(slot):
    slot.clone()
    _, r = _mount_slot(slot, device="/dev/vdd")
    assert r["ok"] and r["result"]["device"] == "/dev/vdd"
    _, r = _mount_slot(slot, device="/dev/vdd")
    assert r["ok"] and r["result"]["mounted"] is False


def test_a_repeated_grant_validates_its_device_too(slot):
    """Review of 082efb6f: the device is checked on every call, also when
    the slot is already mounted, and a repeat naming another drive is not
    answered as if it were the mount there is."""
    slot.clone()
    _, r = _mount_slot(slot, device="/dev/vdd")
    assert r["ok"], r
    _, r = _mount_slot(slot, device="/dev/sda")
    assert r["refusal"] == "bad-request"
    _, r = _mount_slot(slot, device="/dev/vde")
    assert r["refusal"] == "slot-in-use"
    _, r = _mount_slot(slot)                       # naming none: the mount there is
    assert r["ok"] and r["result"]["device"] == "/dev/vdd"


def test_slot_mount_survives_an_agent_restart(slot):
    """The slot record is the agent's file: a restarted agent of the same
    boot answers the host's repeated grant with the mount it already has."""
    slot.clone()
    _, r = _mount_slot(slot)
    slot.proc.kill()
    slot.proc.wait()
    (slot.vsock / "ready").unlink()
    slot.proc = subprocess.Popen([sys.executable, str(AGENT)], env=slot.env)
    deadline = time.time() + 10
    while not (slot.vsock / "ready").exists():
        assert time.time() < deadline, "agent did not restart"
        time.sleep(0.02)
    slot.ctl = slot.connect(5000)
    recv(slot.ctl)
    threading.Thread(target=slot._read_control, daemon=True).start()
    _, again = _mount_slot(slot)
    assert again["ok"] and again["result"]["mounted"] is False
    assert again["result"]["mark_ns"] == r["result"]["mark_ns"]


def test_slot_mount_without_current_is_refused_and_undone(slot):
    slot.folder_w.mkdir()
    _, r = _mount_slot(slot)
    assert r["refusal"] == "slot-invalid"
    assert slot.mounted() == [] and slot.log()[-1] == f"umount {slot.folder_w}"
    assert slot.call("slot.dirty")["refusal"] == "slot-not-mounted"


def test_slot_mount_whose_commit_is_a_symlink_is_refused(slot, tmp_path):
    slot.clone()
    (tmp_path / "elsewhere").mkdir()
    (slot.folder_w / "commit").symlink_to(tmp_path / "elsewhere")
    _, r = _mount_slot(slot)
    assert r["refusal"] == "slot-invalid" and slot.mounted() == []


def test_a_failed_bind_unmounts_what_was_mounted(slot):
    slot.clone()
    (slot.fake / "fail-docs-commit").touch()
    _, r = _mount_slot(slot)
    assert r["refusal"] == "mount-failed"
    assert slot.mounted() == []


@pytest.mark.parametrize("body", [
    {"path": "/tmp/x"},
    {"path": "rel", "commit_dir": "/tmp/y"},
    {"path": "/tmp/x", "commit_dir": "/tmp/x"},
])
def test_slot_mount_refuses_bad_paths(slot, body):
    assert slot.call("slot.mount", body)["refusal"] in ("bad-request", "path-refused")


def test_slot_paths_may_not_be_inside_the_slot(slot):
    r = slot.call("slot.mount", {"path": str(slot.folder_w / "current"),
                                 "commit_dir": str(slot.tmp / "c")})
    assert r["refusal"] == "path-refused"


def test_slot_remount_freezes_and_thaws_the_working_path_alone(slot):
    slot.clone()
    work, _ = _mount_slot(slot)
    for mode in ("ro", "rw"):
        r = slot.call("slot.remount", {"mode": mode})
        assert r["ok"] and r["result"] == {"path": str(work), "mode": mode}
        assert slot.log()[-1] == f"mount -o remount,bind,{mode} {work}"
    assert slot.call("slot.remount", {"mode": "rx"})["refusal"] == "bad-request"
    (slot.fake / "busy").touch()
    assert slot.call("slot.remount", {"mode": "ro"})["refusal"] == "busy"


def test_slot_remount_without_a_slot_is_refused(slot):
    assert slot.call("slot.remount", {"mode": "ro"})["refusal"] == "slot-not-mounted"


def test_slot_unmount_unmounts_commit_working_path_and_slot(slot):
    slot.clone()
    work, _ = _mount_slot(slot)
    (slot.fake / "busy").touch()
    r = slot.call("slot.unmount")
    assert r["refusal"] == "busy"                      # left mounted (T3)
    assert len(slot.mounted()) == 3
    (slot.fake / "busy").unlink()
    r = slot.call("slot.unmount")
    assert r["ok"] and r["result"] == {"unmounted": True}
    assert [line for line in slot.log() if line.startswith("umount")][-3:] == [
        f"umount {work}-commit", f"umount {work}", f"umount {slot.folder_w}"]
    assert slot.mounted() == []
    assert slot.call("slot.unmount")["result"] == {"unmounted": False}


def test_slot_dirty_reports_any_change_after_the_mount(slot):
    slot.clone()
    work, _ = _mount_slot(slot)
    # The fake bind does not bind: the working path is its own directory.
    (work / "sub").mkdir()
    (work / "sub" / "f").write_text("x")
    r = slot.call("slot.dirty")
    assert r["ok"] and r["result"] == {"dirty": True}  # created after the mount


def test_slot_dirty_is_clean_until_something_changes(slot):
    slot.clone()
    work, r = _mount_slot(slot)
    assert slot.call("slot.dirty")["result"] == {"dirty": False}
    time.sleep(0.02)
    (work / "new").write_text("x")
    assert slot.call("slot.dirty")["result"] == {"dirty": True}


def _commit_file(g, name="candidate.delta", data=b"delta-bytes"):
    commit = g.tmp / "folder-w" / "commit"
    commit.mkdir(parents=True, exist_ok=True)
    (commit / name).write_bytes(data)
    return commit / name


def _get_all(g, path):
    s, start = g.stream("files.get", {"path": str(path)})
    if not start["ok"]:
        return start, None
    data = b""
    while True:
        rec = recv(s)
        if rec.get("end"):
            return start, data
        data += base64.b64decode(rec["data_b64"])


def test_files_get_reads_the_commit_directory(guest):
    big = os.urandom(300_000)            # no size cap on the guest side
    f = _commit_file(guest, data=big)
    start, data = _get_all(guest, f)
    assert start["ok"] and start["result"]["size"] == len(big) and data == big


def test_files_get_refuses_outside_the_commit_directory_and_symlinks(guest, tmp_path):
    _commit_file(guest)
    fw = guest.tmp / "folder-w"
    (fw / "current").mkdir()
    (fw / "current" / "secret").write_text("not the candidate")
    (fw / "state.json").write_text("{}")
    outside = tmp_path / "elsewhere.txt"
    outside.write_text("x")
    commit = fw / "commit"
    (commit / "to-current").symlink_to(fw / "current" / "secret")
    (commit / "to-outside").symlink_to(outside)
    (commit / "inner").symlink_to(commit / "candidate.delta")   # even inside
    (commit / "dirlink").symlink_to(commit)
    (commit / "sub").mkdir()
    for path in (fw / "current" / "secret", fw / "state.json",
                 commit / ".." / "state.json", commit / "to-current", commit / "to-outside",
                 commit / "inner", commit / "dirlink" / "candidate.delta", commit / "sub",
                 commit):
        start, _ = _get_all(guest, path)
        assert start["ok"] is False and start["refusal"] == "path-refused", (path, start)


def test_files_get_refuses_a_fifo_in_the_commit_directory(guest):
    commit = guest.tmp / "folder-w" / "commit"
    commit.mkdir(parents=True)
    os.mkfifo(commit / "pipe")
    t0 = time.monotonic()
    start, _ = _get_all(guest, commit / "pipe")
    assert start["refusal"] == "path-refused" and time.monotonic() - t0 < 2


def test_files_put_places_the_base_in_the_commit_directory(guest):
    commit = guest.tmp / "folder-w" / "commit"
    commit.mkdir(parents=True)
    r = _put(guest, commit / "base.bundle", [b"b" * 100_000])
    assert r["ok"] and r["result"] == {"size": 100_000}
    assert (commit / "base.bundle").read_bytes() == b"b" * 100_000
    assert _put(guest, commit / "base.json", [b"{}"])["ok"]


def test_files_put_refuses_the_rest_of_the_slot_and_an_unmounted_commit(guest, tmp_path):
    fw = guest.tmp / "folder-w"
    r = _put(guest, fw / "commit" / "base.json", [b"{}"])
    assert r["refusal"] == "path-refused"              # no slot: nothing is created
    assert not fw.exists()
    (fw / "current").mkdir(parents=True)
    (fw / "commit").mkdir()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (fw / "commit" / "out").symlink_to(outside)
    (fw / "commit" / "f").symlink_to(fw / "current" / "x")
    for path in (fw / "current" / "x", fw / "state.json", fw / "commit" / "out" / "x",
                 fw / "commit" / "f"):
        r = _put(guest, path, [b"x"])
        assert r["ok"] is False and r["refusal"] == "path-refused", (path, r)
    assert not (fw / "current" / "x").exists() and not (outside / "x").exists()


def test_the_default_slot_device_pattern_admits_only_vm_drives(monkeypatch):
    import importlib.machinery
    import importlib.util
    for k in ("FC_DEVICE_RE", "FC_FOLDER_W"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("FC_IDKIT_DIR", str(REPO / "tools/network/idkit"))
    loader = importlib.machinery.SourceFileLoader("fc_guest_agent_slot", str(AGENT))
    agent = importlib.util.module_from_spec(
        importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(agent)
    assert agent.FOLDER_W == "/run/folder-w"
    assert agent.COMMIT_ROOT == "/run/folder-w/commit"
    for ok in ("/dev/vdd", "/dev/vdz", "/dev/vdaa"):
        assert agent._device(ok) == ok
    for bad in ("/dev/sda", "/dev/vd", "/dev/vdd1", "/dev/../dev/vdd", "vdd", None):
        with pytest.raises(agent.Refusal):
            agent._device(bad)
    # Review of 082efb6f: the slot record is root's alone, never in the
    # directory harness.start gives the session user.
    tmux_dir = os.path.dirname(agent.TMUX_SOCKET)
    assert not agent._under(agent.STATE_DIR, tmux_dir)
    assert not agent._under(tmux_dir, agent.STATE_DIR)


@pytest.mark.skipif(os.geteuid() != 0 or shutil.which("mkfs.ext4") is None
                    or shutil.which("mksquashfs") is None,
                    reason="real mounts need root, mkfs.ext4 and mksquashfs")
def test_real_mounts_on_loop_devices(tmp_path):
    """The same ops with the real mount, resize2fs and squashfs, on loop
    devices standing in for the VM's drives."""
    def sh(*argv):
        return subprocess.run(argv, check=True, capture_output=True, text=True).stdout.strip()
    src = tmp_path / "src"
    (src / "current").mkdir(parents=True)
    (src / "current" / "README").write_text("v1")
    img = tmp_path / "slot.img"
    sh("truncate", "-s", "64M", str(img))
    sh("mkfs.ext4", "-q", "-d", str(src), str(img))
    sh("truncate", "-s", "128M", str(img))               # the clone's headroom
    ro_src = tmp_path / "ro-src"
    ro_src.mkdir()
    (ro_src / "doc.txt").write_text("read only")
    sq = tmp_path / "folder.sqfs"
    sh("mksquashfs", str(ro_src), str(sq), "-quiet")
    slot_dev, ro_dev = sh("losetup", "-f", "--show", str(img)), sh("losetup", "-f", "--show", str(sq))
    g = Guest(tmp_path, extra_env={"FC_DEVICE_RE": r"/dev/loop\d+"})
    work = tmp_path / "work" / "docs"
    ro = tmp_path / "ro" / "docs"
    try:
        r = g.call("folders.mount", {"folders": [{"device": ro_dev, "path": str(ro)}]})
        assert r["ok"], r
        assert (ro / "doc.txt").read_text() == "read only"
        with pytest.raises(OSError):
            (ro / "new").write_text("x")
        r = g.call("slot.mount", {"path": str(work), "commit_dir": f"{work}-commit",
                                  "device": slot_dev})
        assert r["ok"], r
        assert (work / "README").read_text() == "v1"
        assert os.statvfs(work).f_blocks * os.statvfs(work).f_frsize > 100 << 20  # grown
        assert g.call("slot.dirty")["result"] == {"dirty": False}
        (work / "new").write_text("x")
        assert g.call("slot.dirty")["result"] == {"dirty": True}
        assert g.call("slot.remount", {"mode": "ro"})["ok"]
        with pytest.raises(OSError):
            (work / "frozen").write_text("x")
        (Path(f"{work}-commit") / "candidate.delta").write_bytes(b"d")   # still writable
        assert g.call("slot.remount", {"mode": "rw"})["ok"]
        (work / "thawed").write_text("x")
        _, data = _get_all(g, tmp_path / "folder-w" / "commit" / "candidate.delta")
        assert data == b"d"
        assert g.call("slot.unmount")["result"] == {"unmounted": True}
        assert not os.path.ismount(work) and not os.path.ismount(tmp_path / "folder-w")
    finally:
        g.close()
        for t in (f"{work}-commit", work, tmp_path / "folder-w", ro):
            subprocess.run(["umount", str(t)], capture_output=True)
        subprocess.run(["losetup", "-d", slot_dev, ro_dev], capture_output=True)


# ── review of 082efb6f (Codex validator) ────────────────────────────────────

def _load_agent(monkeypatch, **env):
    import importlib.machinery
    import importlib.util
    monkeypatch.setenv("FC_IDKIT_DIR", str(REPO / "tools/network/idkit"))
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    loader = importlib.machinery.SourceFileLoader(f"fc_guest_agent_{uuid.uuid4().hex}", str(AGENT))
    agent = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(agent)
    return agent


def test_a_commit_root_that_is_itself_a_symlink_is_refused(guest, tmp_path):
    """1: the old check resolved the commit root and compared against the
    resolved root, so a commit/ replaced by a symlink passed."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "candidate.delta").write_bytes(b"not the slot")
    fw = guest.tmp / "folder-w"
    fw.mkdir()
    (fw / "commit").symlink_to(elsewhere)
    start, _ = _get_all(guest, fw / "commit" / "candidate.delta")
    assert start["refusal"] == "path-refused", start
    r = _put(guest, fw / "commit" / "base.json", [b"{}"])
    assert r["refusal"] == "path-refused", r
    assert not (elsewhere / "base.json").exists()


def test_a_slot_mount_point_that_is_a_symlink_is_refused(guest, tmp_path):
    real = tmp_path / "real-slot"
    (real / "commit").mkdir(parents=True)
    (real / "commit" / "candidate.delta").write_bytes(b"x")
    (guest.tmp / "folder-w").symlink_to(real)
    start, _ = _get_all(guest, guest.tmp / "folder-w" / "commit" / "candidate.delta")
    assert start["refusal"] == "path-refused", start
    assert _put(guest, guest.tmp / "folder-w" / "commit" / "b", [b"x"])["refusal"] == "path-refused"


def test_files_put_refuses_a_symlinked_directory_inside_the_commit_root(guest, tmp_path):
    commit = guest.tmp / "folder-w" / "commit"
    commit.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (commit / "sub").symlink_to(outside)
    r = _put(guest, commit / "sub" / "base.json", [b"{}"])
    assert r["refusal"] == "path-refused", r
    assert not list(outside.iterdir())
    assert _put(guest, commit / "deep" / "er" / "base.json", [b"{}"])["ok"]   # made below the root
    assert (commit / "deep" / "er" / "base.json").read_bytes() == b"{}"


def test_the_commit_directory_is_pinned_by_its_fd_across_a_swap(monkeypatch, tmp_path):
    """1: what is opened is what was walked. The commit root is opened, then
    swapped for a symlink to another directory: the open through the fd
    still reaches the original directory, and a fresh walk is refused."""
    fw = tmp_path / "folder-w"
    (fw / "commit").mkdir(parents=True)
    (fw / "commit" / "candidate.delta").write_bytes(b"the candidate")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "candidate.delta").write_bytes(b"swapped in")
    agent = _load_agent(monkeypatch, FC_FOLDER_W=str(fw))
    dfd = agent._commit_dir_fd([])
    try:
        os.rename(fw / "commit", fw / "commit.old")
        (fw / "commit").symlink_to(outside)
        fd = agent._open_at("candidate.delta", os.O_RDONLY | os.O_NOFOLLOW, dfd, "x")
        with os.fdopen(fd, "rb") as f:
            assert f.read() == b"the candidate"
    finally:
        os.close(dfd)
    with pytest.raises(agent.Refusal) as refused:
        agent._commit_dir_fd([])
    assert refused.value.code == "path-refused"


def test_folders_mount_refuses_a_target_through_a_symlink(slot, tmp_path):
    """2: mount follows a symlinked target component; the check was lexical."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (slot.tmp / "ro").mkdir()
    (slot.tmp / "ro" / "link").symlink_to(elsewhere)
    for target in (slot.tmp / "ro" / "link", slot.tmp / "ro" / "link" / "a"):
        r = slot.call("folders.mount", {"folders": [{"device": "/dev/vdd", "path": str(target)}]})
        assert r["refusal"] == "path-refused", (target, r)
    assert not [line for line in slot.log() if line.startswith("mount ")]
    assert not list(elsewhere.iterdir())


def test_slot_mount_refuses_a_working_path_through_a_symlink(slot, tmp_path):
    slot.clone()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (slot.tmp / "work").symlink_to(elsewhere)
    _, r = _mount_slot(slot)
    assert r["refusal"] == "path-refused", r
    assert slot.mounted() == []


def test_the_slot_record_is_kept_only_in_a_private_directory(monkeypatch, tmp_path):
    """3: a state directory others can write, or a symlink, is refused."""
    state = tmp_path / "state"
    agent = _load_agent(monkeypatch, FC_AGENT_STATE_DIR=str(state))
    agent._write_slot_state({"path": "/w"})
    assert stat.S_IMODE(state.stat().st_mode) == 0o700
    assert agent._slot_state() == {"path": "/w"}
    state.chmod(0o770)
    with pytest.raises(agent.Refusal) as refused:
        agent._slot_state()
    assert refused.value.code == "state-unsafe"
    state.chmod(0o700)
    link = tmp_path / "link"
    link.symlink_to(state)
    agent2 = _load_agent(monkeypatch, FC_AGENT_STATE_DIR=str(link))
    with pytest.raises(agent2.Refusal):
        agent2._slot_state()
    # A slot.json replaced by a symlink is not followed.
    (state / "slot.json").unlink()
    (tmp_path / "forged.json").write_text('{"path": "/forged"}')
    (state / "slot.json").symlink_to(tmp_path / "forged.json")
    with pytest.raises(OSError):
        agent._slot_state()
