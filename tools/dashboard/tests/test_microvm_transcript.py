"""A microvm session's transcript is copied into its run directory here
(graph://11b8d0f1-4b0 §2 row 8, §10.1 transcript, §11 P11; auto-aqp3g, C3
Home side).

The host's GET /api/session/{s}/transcript is played by a fake that serves
the guest's files from the offsets it is asked for, can drop the stream part
way, and can follow appends live. Until lane 5's S1 fake lands, it is this
module's own.
"""

from __future__ import annotations

import asyncio
import base64
import json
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
        assert target == (remote_api.FLEET, HOST)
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


@pytest.mark.parametrize("bad", ["../escape.jsonl", "/etc/passwd", "a/../../b.jsonl", "",
                                 "a\\b", "a\x00b", None, 7])
def test_a_path_outside_the_transcript_root_is_never_written(root, monkeypatch, bad):
    guest = Guest(monkeypatch, {})
    guest.inject = [{"file": bad, "offset": 0, "data_b64": base64.b64encode(b"x").decode()}]
    asyncio.run(mt.follow_once(VM, HOST, root))
    outside = [p for p in root.parent.parent.rglob("*")
               if p.is_file() and root not in p.parents]
    assert outside == [] and _local(root) == {}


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
    monkeypatch.setattr(mt, "RECONNECT_INITIAL_S", 0.01)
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


def test_only_microvm_sessions_on_other_machines_are_followed(db):
    dashboard_db.insert_session(tmux_name="auto-own", session_type="container", project="p")
    dashboard_db.set_session_placement("auto-own", backend="microvm", host_machine_pub=HOME,
                                       grant_id="g2")
    dashboard_db.insert_session(tmux_name="auto-c", session_type="container", project="p")
    assert mt.TranscriptReceiver(Path("/nonexistent")).live() == {VM: HOST}


def test_the_run_directory_is_the_launchs(tmp_path):
    runs = tmp_path / "agent-runs"
    (runs / f"{VM}-20261106-230000").mkdir(parents=True)
    (runs / f"{VM}-20261106-230500").mkdir()
    assert mt.run_dir_for(VM, runs).name == f"{VM}-20261106-230500"
    fresh = mt.run_dir_for("auto-new", runs)
    assert fresh.is_dir() and fresh.name.startswith("auto-new-")
