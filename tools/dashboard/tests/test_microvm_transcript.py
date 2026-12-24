"""A microvm session's transcript is copied into its run directory here
(graph://11b8d0f1-4b0 §2 row 8, §10.1 transcript, §11 P11; auto-aqp3g, C3
Home side).

The host's GET /api/session/{s}/transcript is played by a fake that serves
the guest's files from the offsets it is asked for, can drop the stream part
way, and can follow appends live. Until lane 5's S1 fake lands, it is this
module's own.
"""

from __future__ import annotations

import threading
import asyncio
import base64
import json
import os
import time
from pathlib import Path
from urllib.parse import parse_qs

import pytest

from tools.dashboard import microvm_transcript as mt
from tools.dashboard import remote_api, session_presence
from tools.dashboard.dao import dashboard_db
from tools.dashboard.session_lifecycle_worker import STATE_AUTHORITY

HOME = "a0" * 32
HOST = "f3" * 32


#: The session's host as its organization's fold lists it (auto-yhsbs.7):
#: every call to it is in the organization's scope, never the fleet.
ORG_HOST = {"org": "autonomy", "persona_pub": "d3" * 32, "machine_pub": HOST}


@pytest.fixture(autouse=True)
def _org_host(monkeypatch):
    from tools.dashboard import fleet_machines

    monkeypatch.setattr(fleet_machines, "org_hosts",
                        lambda orgs=None: [{**ORG_HOST, "machine_id": "e3" * 32}])
    # Most of these follow VM with no session row: its organization is
    # ORG_HOST's, and the host is looked up in it (fleet_machines.host_target).
    monkeypatch.setattr(fleet_machines, "session_host_target",
                        lambda session, pub: fleet_machines.host_target("autonomy", pub))
VM = "auto-vm"
FILE = "-workspace-repo/0b1c-uuid.jsonl"
SUB = "-workspace-repo/0b1c-uuid/subagents/agent-1.jsonl"


class Pieces:
    def __init__(self, gen):
        self._gen = gen

    def __aiter__(self):
        return self

    async def __anext__(self):
        return await anext(self._gen), False

    async def cancel(self):
        await self._gen.aclose()


class Guest:
    """The guest's transcript files, served by its host's transcript route."""

    def __init__(self, monkeypatch, files: dict[str, bytes], *, piece: int = 7):
        self.files = {k: bytearray(v) for k, v in files.items()}
        self.piece = piece
        self.asked: list[dict] = []
        self.drop_after: int | None = None     # records per stream, then drop
        self.inject: list[dict] = []           # extra records sent first
        self.grew = asyncio.Event()
        self.live = False
        monkeypatch.setattr(remote_api, "call", self._call)

    def append(self, file: str, data: bytes) -> None:
        self.files.setdefault(file, bytearray()).extend(data)
        self.grew.set()

    async def _call(self, target, method, path, *, query="", headers=None, **kw):
        assert target == (remote_api.ORG, ORG_HOST)
        assert (method, path) == ("GET", f"/api/session/{VM}/transcript")
        start = json.loads(parse_qs(query)["from"][0])
        self.asked.append(dict(start))
        inject, self.inject = self.inject, []
        return {"ok": True, "result": {"status": 200,
                                       "headers": {"content-type": "text/event-stream"}}}, \
            Pieces(self._events(dict(start), inject))

    async def _events(self, offsets, inject):
        sent = 0
        for rec in inject:
            yield _event(rec)
        while True:
            for file in sorted(self.files):
                data = self.files[file]
                at = offsets.get(file, 0)
                while at < len(data):
                    if self.drop_after is not None and sent >= self.drop_after:
                        return                       # the connection drops
                    chunk = bytes(data[at:at + self.piece])
                    yield _event({"file": file, "offset": at,
                                  "data_b64": base64.b64encode(chunk).decode()})
                    at += len(chunk)
                    sent += 1
                offsets[file] = at
            if not self.live:
                return
            self.grew.clear()
            await self.grew.wait()


def _event(rec: dict) -> bytes:
    return f"data: {json.dumps(rec)}\n\n".encode()


def _local(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in root.rglob("*") if p.is_file() and not p.name.startswith(".")}


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "agent-runs" / f"{VM}-20261106-230000" / "sessions"
    path.mkdir(parents=True)
    return path


GUEST_FILES = {
    FILE: b'{"type":"user","text":"hello"}\n{"type":"assistant","text":"hi"}\n' * 20,
    SUB: b'{"type":"assistant","text":"sub"}\n' * 9,
}


def test_the_copy_is_byte_identical_after_drops(root, monkeypatch):
    guest = Guest(monkeypatch, GUEST_FILES)
    guest.drop_after = 11                      # every stream drops part way
    for _ in range(100):
        asyncio.run(mt.follow_once(VM, HOST, root))
        if _local(root) == {k: bytes(v) for k, v in guest.files.items()}:
            break
    assert _local(root) == {k: bytes(v) for k, v in guest.files.items()}
    # Each reopening asked from exactly the local lengths it had.
    assert guest.asked[0] == {}
    assert all(set(a) <= set(GUEST_FILES) for a in guest.asked)
    assert len(guest.asked) > 2


CODEX_ROLLOUT = "2026/11/20/rollout-2026-11-20T03-00-00-0199aa00-0000-7000-8000-000000000001.jsonl"
GROK_UPDATES = "%2Fworkspace%2Frepo/0199bb2c-0d1e-7f00-9a00-000000000001/updates.jsonl"


@pytest.mark.parametrize("rel,body,harness", [
    (CODEX_ROLLOUT,
     b'{"timestamp":"2026-11-20T03:00:00Z","type":"session_meta","payload":{"id":'
     b'"0199aa00-0000-7000-8000-000000000001","originator":"codex-tui","cwd":"/workspace/repo"}}\n'
     b'{"timestamp":"2026-11-20T03:00:01Z","type":"response_item","payload":{"type":"message",'
     b'"role":"user","content":[{"type":"input_text","text":"hello"}]}}\n', "codex"),
    (GROK_UPDATES,
     b'{"method":"session/update","params":{"sessionId":"0199bb2c","update":'
     b'{"sessionUpdate":"user_message_chunk","content":{"type":"text","text":"hello"}}}}\n',
     "grok"),
])
def test_a_codex_or_grok_transcript_is_copied_where_its_reader_finds_it(
        root, monkeypatch, rel, body, harness):
    """auto-2uxol.5: the guest streams the named harness's directory, paths
    relative to it; Home's copy under the run directory's sessions/ (where
    a container mounts it) is byte-identical, is the session monitor's
    primary transcript, and reads as that harness's."""
    from tools.dashboard import session_harness, session_monitor

    files = {rel: body}
    if harness == "grok":
        # Grok writes its index beside the transcript; Home's reader needs it
        # (accepted by TRANSCRIPT_LAYOUTS, streamed by the guest).
        files[rel.rsplit("/", 1)[0] + "/summary.json"] = b'{"title":"t","model":"grok-4.6"}\n'
    guest = Guest(monkeypatch, files)
    for _ in range(20):
        # The follower names the session's harness, as _follow does from its row.
        asyncio.run(mt.follow_once(VM, HOST, root, harness=harness))
        if _local(root) == files:
            break
    assert _local(root) == files
    assert session_monitor._find_primary_jsonls(root) == [root / rel]
    assert session_harness._detect_harness_for_path(root / rel).name == harness
    assert guest.asked[0] == {}


def test_a_crlf_framed_stream_is_read(root, monkeypatch):
    """SSE lines may end CRLF; a record boundary is still a boundary."""
    guest = Guest(monkeypatch, {FILE: b'{"n":1}\n{"n":2}\n'})
    real = guest._events

    async def crlf(offsets, inject):
        async for event in real(offsets, inject):
            yield event.replace(b"\n", b"\r\n")

    guest._events = crlf
    asyncio.run(mt.follow_once(VM, HOST, root))
    assert _local(root) == {FILE: b'{"n":1}\n{"n":2}\n'}


def test_the_launchs_own_files_are_not_asked_for(root, monkeypatch):
    (root / ".session_meta.json").write_text("{}")
    guest = Guest(monkeypatch, {FILE: b"x\n"})
    asyncio.run(mt.follow_once(VM, HOST, root))
    assert guest.asked == [{}]
    assert (root / ".session_meta.json").read_text() == "{}"


def test_a_record_past_the_local_length_reopens_from_it(root, monkeypatch):
    guest = Guest(monkeypatch, {FILE: b"0123456789"})
    guest.inject = [{"file": FILE, "offset": 5,
                     "data_b64": base64.b64encode(b"56789").decode()}]
    why = asyncio.run(mt.follow_once(VM, HOST, root))
    assert why.startswith("gap")
    assert not (root / FILE).exists()
    asyncio.run(mt.follow_once(VM, HOST, root))
    assert (root / FILE).read_bytes() == b"0123456789"


@pytest.mark.parametrize("bad", ["../escape.jsonl", "a/../../b.jsonl", "",
                                 "a\\b", "a\x00b", None, 7])
def test_a_path_outside_the_transcript_root_is_never_written(root, monkeypatch, bad):
    guest = Guest(monkeypatch, {})
    guest.inject = [{"file": bad, "offset": 0, "data_b64": base64.b64encode(b"x").decode()}]
    asyncio.run(mt.follow_once(VM, HOST, root))
    outside = [p for p in root.parent.parent.rglob("*")
               if p.is_file() and root not in p.parents]
    assert outside == [] and _local(root) == {}


def test_an_absolute_path_is_never_written(root, monkeypatch, tmp_path):
    """A writable absolute path: written if the refusal failed."""
    target = tmp_path / "outside" / "stolen.jsonl"
    target.parent.mkdir()
    guest = Guest(monkeypatch, {})
    guest.inject = [{"file": str(target), "offset": 0,
                     "data_b64": base64.b64encode(b"x").decode()}]
    asyncio.run(mt.follow_once(VM, HOST, root))
    assert not target.exists() and _local(root) == {}


@pytest.mark.parametrize("bad", [
    {"file": FILE, "offset": 0, "data_b64": "not base64!"},
    {"file": FILE, "offset": -1, "data_b64": base64.b64encode(b"x").decode()},
    {"file": FILE, "offset": "0", "data_b64": base64.b64encode(b"x").decode()},
])
def test_a_malformed_record_writes_nothing_and_reopens(root, monkeypatch, bad):
    guest = Guest(monkeypatch, {FILE: b"0123456789"})
    guest.inject = [bad]
    why = asyncio.run(mt.follow_once(VM, HOST, root))
    assert why.startswith("malformed") and _local(root) == {}
    asyncio.run(mt.follow_once(VM, HOST, root))
    assert _local(root) == {FILE: b"0123456789"}


def test_an_unparsable_event_writes_nothing_and_reopens(root, monkeypatch):
    guest = Guest(monkeypatch, {FILE: b"0123456789"})
    real = guest._events

    async def events(offsets, inject):
        yield b"data: {not json\n\n"
        async for e in real(offsets, inject):
            yield e

    guest._events = events
    why = asyncio.run(mt.follow_once(VM, HOST, root))
    assert why.startswith("malformed") and _local(root) == {}
    guest._events = real
    asyncio.run(mt.follow_once(VM, HOST, root))
    assert _local(root) == {FILE: b"0123456789"}


def test_a_refused_stream_writes_nothing(root, monkeypatch):
    async def refuse(*a, **k):
        return {"ok": False, "refusal": "unreachable"}, None
    monkeypatch.setattr(remote_api, "call", refuse)
    assert asyncio.run(mt.follow_once(VM, HOST, root)) == "refused: unreachable"
    assert _local(root) == {}


# ── the receiver ───────────────────────────────────────────────────────────


@pytest.fixture
def db(tmp_path, monkeypatch):
    if dashboard_db._conn is not None:
        dashboard_db._conn.close()
    dashboard_db._conn = None
    dashboard_db.init_db(tmp_path / "dashboard.db")
    monkeypatch.setattr(STATE_AUTHORITY, "_on_transition", None)
    monkeypatch.setattr(session_presence, "local_machine",
                        lambda: session_presence.LocalMachine(HOME, "machine-home"))
    from tools.dashboard import keyed_supervisor
    monkeypatch.setattr(keyed_supervisor, "RECONNECT_INITIAL_S", 0.01)
    dashboard_db.insert_session(tmux_name=VM, session_type="container", project="p",
                                state="LAUNCHING")
    dashboard_db.set_session_placement(VM, backend="microvm", host_machine_pub=HOST,
                                       grant_id="g")
    yield
    if dashboard_db._conn is not None:
        dashboard_db._conn.close()
    dashboard_db._conn = None


async def _until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.005)
    return False


@pytest.mark.asyncio
async def test_a_new_entry_reaches_the_copy_within_three_seconds(db, root, monkeypatch):
    guest = Guest(monkeypatch, {FILE: b'{"n":1}\n'})
    guest.live = True
    registered = []

    async def register(name, sessions_dir, row):
        registered.append((name, sessions_dir))

    receiver = mt.TranscriptReceiver(root.parent.parent, register=register, poll_s=0.05)
    receiver.start()
    try:
        assert await _until(lambda: (root / FILE).exists()
                            and (root / FILE).read_bytes() == b'{"n":1}\n')
        assert registered == [(VM, root)]       # tailed as a container's sessions/
        written_at = time.monotonic()
        guest.append(FILE, b'{"n":2}\n')
        assert await _until(lambda: (root / FILE).read_bytes().endswith(b'{"n":2}\n'), 3.0)
        assert time.monotonic() - written_at < 3.0
    finally:
        await receiver.stop()


@pytest.mark.asyncio
async def test_the_receiver_resumes_after_a_drop_and_stops_when_the_session_ends(
        db, root, monkeypatch):
    guest = Guest(monkeypatch, GUEST_FILES)
    guest.drop_after = 13
    receiver = mt.TranscriptReceiver(root.parent.parent, poll_s=0.02)
    receiver.start()
    try:
        assert await _until(lambda: _local(root) == {k: bytes(v)
                                                     for k, v in guest.files.items()})
        STATE_AUTHORITY.transition(VM, "ENDED", cause="t")
        assert await _until(lambda: not receiver._tasks)
    finally:
        await receiver.stop()


def test_every_microvm_session_is_followed_even_one_on_this_machine(db):
    """A VM on this machine shares no disk with the dashboard either."""
    dashboard_db.insert_session(tmux_name="auto-own", session_type="container", project="p")
    dashboard_db.set_session_placement("auto-own", backend="microvm", host_machine_pub=HOME,
                                       grant_id="g2")
    dashboard_db.insert_session(tmux_name="auto-c", session_type="container", project="p")
    assert mt.TranscriptReceiver(Path("/nonexistent")).live() == {VM: HOST, "auto-own": HOME}


def test_the_run_directory_is_the_launchs_and_never_a_new_one(tmp_path):
    runs = tmp_path / "agent-runs"
    (runs / f"{VM}-20261106-230000").mkdir(parents=True)
    (runs / f"{VM}-20261106-230500").mkdir()
    os.utime(runs / f"{VM}-20261106-230000", (100, 100))
    os.utime(runs / f"{VM}-20261106-230500", (200, 200))
    assert mt.run_dir_for(VM, runs).name == f"{VM}-20261106-230500"
    # The one rule (session_monitor.current_run_dir): newest by mtime.
    os.utime(runs / f"{VM}-20261106-230500", (1, 1))
    assert mt.run_dir_for(VM, runs).name == f"{VM}-20261106-230000"
    assert mt.run_dir_for("auto-new", runs) is None
    assert not list(runs.glob("auto-new-*"))


def test_a_stray_file_is_never_the_run_directory(tmp_path):
    runs = tmp_path / "agent-runs"
    (runs / f"{VM}-20261106-230000").mkdir(parents=True)
    stray = runs / f"{VM}-20261106-239999.log"
    stray.write_text("not a run directory")
    os.utime(runs / f"{VM}-20261106-230000", (100, 100))
    os.utime(stray, (200, 200))                         # newer, but a file
    assert mt.run_dir_for(VM, runs).name == f"{VM}-20261106-230000"
    stray2 = runs / "auto-only-file-1"
    stray2.write_text("x")
    assert mt.run_dir_for("auto-only-file", runs) is None


@pytest.mark.asyncio
async def test_a_session_with_no_run_directory_is_not_followed(db, tmp_path, monkeypatch):
    guest = Guest(monkeypatch, {FILE: b"x\n"})
    runs = tmp_path / "empty-runs"
    runs.mkdir()
    receiver = mt.TranscriptReceiver(runs, poll_s=0.02)
    receiver.start()
    try:
        await asyncio.sleep(0.2)
        assert guest.asked == [] and VM in receiver._no_run_dir
        assert not list(runs.iterdir())
    finally:
        await receiver.stop()


@pytest.mark.asyncio
async def test_an_ended_session_s_last_bytes_are_copied_before_its_end_steps(
        db, root, monkeypatch):
    """The row ends while the stream is open; the guest writes its last
    bytes after that and only then closes the stream (the host stops the VM
    once it drained). The follower keeps the stream to its close, then runs
    the container path's end steps once (auto-aqp3g L5)."""
    guest = Guest(monkeypatch, {FILE: b'{"n":1}\n'})
    guest.live = True
    finished = []

    async def finish(name, row):
        finished.append((name, row.get("state"), (root / FILE).read_bytes()))

    receiver = mt.TranscriptReceiver(root.parent.parent, finish=finish, poll_s=0.02)
    receiver.start()
    try:
        assert await _until(lambda: (root / FILE).exists())
        STATE_AUTHORITY.transition(VM, "ACTIVE", cause="t")
        STATE_AUTHORITY.transition(VM, "ENDED", cause="t")
        await asyncio.sleep(0.1)                      # several supervisor passes
        assert VM in receiver._tasks and not finished  # still following
        guest.append(FILE, b'{"n":2,"last":true}\n')
        assert await _until(lambda: (root / FILE).read_bytes().endswith(b'"last":true}\n'))
        guest.live = False
        guest.grew.set()                              # the host closes the stream
        assert await _until(lambda: bool(finished))
        assert finished == [(VM, "ENDED", b'{"n":1}\n{"n":2,"last":true}\n')]
        assert await _until(lambda: not receiver._tasks)
        await asyncio.sleep(0.1)
        assert len(finished) == 1                     # never followed again
    finally:
        await receiver.stop()


@pytest.mark.asyncio
async def test_a_lost_connection_after_the_end_is_reopened_not_taken_as_drained(
        db, root, monkeypatch):
    guest = Guest(monkeypatch, {FILE: b'{"n":1}\n'})
    STATE_AUTHORITY.transition(VM, "ENDED", cause="t")
    assert not mt._drained("refused: unreachable")
    assert not mt._drained("lost: reply-timeout")
    assert mt._drained("ended") and mt._drained("status 404")
    # Any other status from the host is not "drained": reopened with backoff.
    assert not mt._drained("status 500") and not mt._drained("status 503")


def test_reconnecting_ends_when_an_attempt_says_done():
    from tools.dashboard import keyed_supervisor as ks

    calls = []

    async def attempt():
        calls.append(1)
        return ks.DONE if len(calls) == 3 else True

    ks_initial = ks.RECONNECT_INITIAL_S
    try:
        ks.RECONNECT_INITIAL_S = 0.001
        asyncio.run(asyncio.wait_for(ks.reconnecting(attempt), 5))
    finally:
        ks.RECONNECT_INITIAL_S = ks_initial
    assert len(calls) == 3


def test_the_end_steps_are_a_container_death_s_minus_the_death(monkeypatch, tmp_path):
    """finish_remote_session on a real SessionMonitor: watches removed, no
    running tools, the final catch-up reads the transcript's trailing bytes
    into the session's graph appender, the tail state dropped."""
    from tools.dashboard import session_monitor as sm

    m = sm.SessionMonitor()
    removed = []
    real_remove = m._remove_watches
    monkeypatch.setattr(m, "_remove_watches",
                        lambda name: (removed.append(name), real_remove(name)))
    transcript = tmp_path / "s.jsonl"
    transcript.write_bytes(b'{"n":1}\n{"n":2}\n{"n":3,"last":true}\n')

    class Appender:
        """The session's GraphAppender, as the catch-up reads into it."""
        source_id = "src-1"
        feeding = threading.Lock()
        file_path = transcript
        graph_ingest_offset = len(b'{"n":1}\n')
        fed: list = []

        def feed_lines(self, lines, *, new_byte_offset):
            self.fed.append((list(lines), new_byte_offset))

        def reset(self):
            raise AssertionError("not truncated")

    appender = Appender()
    m._graph_appenders[VM] = appender

    class Tail:
        pending_tool_ids = {"t1"}

    tail = Tail()
    m._tail_states[VM] = tail
    asyncio.run(m.finish_remote_session(VM, {"jsonl_path": str(transcript)}))
    assert removed == [VM] and tail.pending_tool_ids == set()
    # The catch-up read the bytes past the appender's offset, to the end.
    assert appender.fed == [([b'{"n":2}', b'{"n":3,"last":true}'], transcript.stat().st_size)]
    assert VM not in m._graph_appenders and VM not in m._tail_states



# ── what the guest may write (auto-2uxol.10, §11 P18) ──────────────────────


def _rec(file, offset, data: bytes) -> dict:
    return {"file": file, "offset": offset, "data_b64": base64.b64encode(data).decode()}


@pytest.mark.parametrize("bad", [
    ".session_meta.json", "-workspace-repo/.session_meta.json",
    "-workspace-repo/0b1c-uuid/subagents/.session_meta.json",
    "-workspace-repo/notes.txt", "top.jsonl", "-workspace-repo/memory/MEMORY.md",
])
def test_a_file_outside_the_harness_layout_is_never_written(root, bad):
    assert mt.write_record(root, _rec(bad, 0, b'{"org":"other"}\n')) == 0
    assert not any(p.is_file() for p in root.rglob("*"))


CODEX_FILE = "2026/11/20/rollout-2026-11-20T03-00-00-0199aa00-0000-7000-8000-000000000001.jsonl"
GROK_DIR = "%2Fworkspace%2Frepo/0199bb2c-0d1e-7f00-9a00-000000000001"


@pytest.mark.parametrize("harness, ok, refused", [
    ("codex", [CODEX_FILE, "2026/11/20/rollout-2026-11-20T03-05-00-0199ab.jsonl"],
     [FILE, "2026/11/20/notes.jsonl", "2026/11/rollout-x.jsonl",
      "2026/11/20/.session_meta.json", ".session_meta.json"]),
    ("grok", [f"{GROK_DIR}/updates.jsonl", f"{GROK_DIR}/summary.json"],
     [f"{GROK_DIR}/chat_history.jsonl", f"{GROK_DIR}/events.jsonl",
      "%2Fworkspace%2Frepo/prompt_history.jsonl", FILE,
      f"{GROK_DIR}/.session_meta.json"]),
])
def test_codex_and_grok_write_exactly_their_harness_layout(tmp_path, harness, ok, refused):
    """The layouts agreed with the guest's transcript.follow (auto-2uxol.5):
    a container's sessions/ for that harness, nothing else."""
    for i, file in enumerate(ok + refused):
        root = tmp_path / str(i)
        root.mkdir()
        wrote = mt.write_record(root, _rec(file, 0, b"{}\n"), harness=harness)
        assert wrote == (3 if file in ok else 0), file


def test_claude_files_are_not_written_for_another_harness(root):
    assert mt.write_record(root, _rec(FILE, 0, b"x\n"), harness="codex") == 0


def test_a_record_that_rewrites_held_bytes_is_refused(root):
    # Offset 0 over a longer copy is the file starting over (auto-mz8k8,
    # test_a_record_at_offset_zero_over_a_longer_copy_starts_the_file_over);
    # any other rewind rewrites held bytes.
    assert mt.write_record(root, _rec(FILE, 0, b'{"n":1}\n')) == 8
    with pytest.raises(mt.Malformed):
        mt.write_record(root, _rec(FILE, 4, b'X}\n'))
    assert (root / FILE).read_bytes() == b'{"n":1}\n'
    assert mt.write_record(root, _rec(FILE, 8, b'{"n":2}\n')) == 8


def test_a_copy_past_the_session_disk_stops(root):
    with pytest.raises(mt.TooLarge):
        mt.write_record(root, _rec(FILE, 0, b"x" * 10), room=9)
    assert not (root / FILE).exists()


@pytest.mark.asyncio
async def test_a_stream_past_the_session_disk_fails_the_card_and_stops(db, root, monkeypatch):
    from tools.dashboard import microvm_launch

    guest = Guest(monkeypatch, {FILE: b"x" * 4096})
    guest.live = True
    monkeypatch.setattr(microvm_launch, "SESSION_GIB", 1 / (1024 ** 3) * 1000)  # 1000 bytes
    finished = []

    async def finish(name, row):
        finished.append(name)

    receiver = mt.TranscriptReceiver(root.parent.parent, finish=finish, poll_s=0.02)
    receiver.start()
    try:
        assert await _until(lambda: dashboard_db.get_session(VM)["state"] == "FAILED")
        detail = json.loads(dashboard_db.get_session(VM)["lifecycle_detail"])
        assert detail["reason"].startswith("transcript-copy-too-large")
        assert sum(p.stat().st_size for p in root.rglob("*") if p.is_file()) <= 1000
        assert await _until(lambda: finished == [VM] and not receiver._tasks)
    finally:
        await receiver.stop()


def test_the_run_directory_is_the_session_s_own_never_a_prefix_match(tmp_path):
    from tools.dashboard.session_monitor import current_run_dir

    runs = tmp_path / "agent-runs"
    mine = runs / "auto-X-20261120-030000"
    other = runs / "auto-X-58-20261120-040000"         # newer, and starts with auto-X-
    for d in (mine, other):
        d.mkdir(parents=True)
    os.utime(other, (time.time() + 60, time.time() + 60))
    assert current_run_dir(runs, "auto-X") == mine
    assert current_run_dir(runs, "auto-X-58") == other


def test_a_record_at_offset_zero_over_a_longer_copy_starts_the_file_over(root):
    """auto-mz8k8: the guest follows a truncated or replaced transcript file
    from 0 again, so a record at offset 0 for a file held longer means the
    file starts over: the copy is truncated, then written. A rewind to any
    other offset still rewrites held bytes and is refused."""
    def record(offset, data):
        return {"file": FILE, "offset": offset, "data_b64": base64.b64encode(data).decode()}

    assert mt.write_record(root, record(0, b"0123456789")) == 10
    assert mt.write_record(root, record(0, b"new\n")) == 4
    assert _local(root) == {FILE: b"new\n"}
    with pytest.raises(mt.Malformed):
        mt.write_record(root, record(2, b"xx"))
    assert _local(root) == {FILE: b"new\n"}


def test_a_file_starting_over_counts_only_its_new_length_against_the_limit(root, monkeypatch):
    """auto-mz8k8: under a size limit, a file that starts over (a record at
    offset 0 over a longer copy) counts only its new bytes, not its old ones
    as well: 8 bytes held, a 10-byte limit, and a 6-byte restart fits."""
    assert mt.write_record(root, {"file": FILE, "offset": 0,
                                  "data_b64": base64.b64encode(b"12345678").decode()}) == 8
    guest = Guest(monkeypatch, {})
    guest.inject = [{"file": FILE, "offset": 0, "data_b64": base64.b64encode(b"abcdef").decode()}]
    guest.drop_after = 0
    why = asyncio.run(mt.follow_once(VM, HOST, root, limit=10))
    assert not why.startswith("too"), why
    assert _local(root) == {FILE: b"abcdef"}
