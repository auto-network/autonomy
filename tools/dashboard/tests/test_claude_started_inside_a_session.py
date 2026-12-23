"""A ``claude`` started inside a session is not the session's next transcript.

It writes ``<uuid>.jsonl`` beside the session's own and names its starter in the
first record (Claude Code 2.1). On 2026-12-23 a test that called every route
started ``claude -p ok`` this way, and the viewer followed "Not logged in"
instead of the session.
"""
from __future__ import annotations

import json

import pytest

from tools.dashboard.tests.test_rollout_ingestion import _claude_line, _db_row, _settle, env  # noqa: F401

pytest.importorskip("inotify_simple")

NAME, OWN = "auto-1", "aaaaaaaa-0000-0000-0000-000000000000"
INNER, DEEPER, NEXT = (f"{c * 8}-0000-0000-0000-000000000000" for c in "bcd")


def _started_by(starter: str, me: str) -> str:
    return json.dumps({"type": "derived-from", "v": 1, "sessionId": me, "sessions": [
        {"type": "claude_code_session", "id": starter, "via": "subprocess", "started": me}]})


def _inner_text(starter: str, me: str, ts: str = "2026-12-23T00:54:15.296Z") -> str:
    return "\n".join([_started_by(starter, me),
                      json.dumps({"type": "queue-operation", "operation": "enqueue", "timestamp": ts, "sessionId": me, "content": "ok"}),
                      _claude_line("Not logged in - Please run /login", ts=ts)]) + "\n"


@pytest.fixture
def linked(env):  # noqa: F811
    folder = env.tmp_path / NAME / "sessions" / "-workspace-repo"
    env.make_session(NAME, folder)
    own = folder / f"{OWN}.jsonl"
    own.write_text(json.dumps({"type": "mode", "mode": "normal", "sessionId": OWN}) + "\n"
                   + _claude_line("before", ts="2026-12-23T00:40:00.000Z") + "\n")
    env.folder, env.own, env.at = folder, own, lambda: _db_row(env.db_path, NAME)["jsonl_path"]
    return env


async def _watching(env):  # noqa: F811
    mon = env.make_monitor()
    mon.observe_rollout(NAME, env.own, source="reconciliation")
    await _settle(mon)
    assert env.at() == str(env.own)
    return mon


#: Claude keeps a transcript under the folder it was started in.
FOLDERS = pytest.mark.parametrize("where", ["-workspace-repo", "-tmp-cp"])


def _folder(env, where):  # noqa: F811
    (env.folder.parent / where).mkdir(exist_ok=True)
    return env.folder.parent / where


@FOLDERS
@pytest.mark.asyncio
async def test_an_inner_run_and_one_inside_it_do_not_take_the_view(linked, where):
    mon = await _watching(linked)
    for starter, me in ((OWN, INNER), (INNER, DEEPER)):
        path = _folder(linked, where) / f"{me}.jsonl"
        path.write_text(_inner_text(starter, me))
        mon.observe_rollout(NAME, path, source="IN_CREATE", create_event=True)
        await _settle(mon)
        assert linked.at() == str(linked.own)
    assert linked.sm._find_primary_jsonls(linked.folder.parent) == [linked.own]


@pytest.mark.parametrize("inner", [True, False])
@pytest.mark.asyncio
async def test_a_new_file_waits_for_its_first_record(linked, inner):
    """It is created empty and written a moment later."""
    mon = await _watching(linked)
    path = linked.folder / f"{INNER}.jsonl"
    path.touch()
    mon.observe_rollout(NAME, path, source="IN_CREATE", create_event=True)
    await _settle(mon)
    assert linked.at() == str(linked.own)
    path.write_text(_inner_text(OWN, INNER) if inner else _claude_line("after /clear") + "\n")
    track = mon._tracks[(NAME, str(path))]
    assert track.wd is not None                 # its own modify watch asks again
    mon._classify_and_step(track)
    await _settle(mon)
    assert linked.at() == str(linked.own if inner else path)


@FOLDERS
@pytest.mark.asyncio
async def test_a_session_already_on_an_inner_run_returns_and_shows_what_was_missed(linked, where):
    folder = _folder(linked, where)
    for me, ts in ((INNER, "2026-12-23T00:50:00.000Z"), (DEEPER, "2026-12-23T00:54:00.000Z")):
        (folder / f"{me}.jsonl").write_text(_inner_text(OWN, me, ts))
    wrong = folder / f"{DEEPER}.jsonl"
    for me in (OWN, INNER, DEEPER):
        linked.db.update_jsonl_link(NAME, session_uuid=me, jsonl_path=str((linked.folder if me == OWN else folder) / f"{me}.jsonl"), file_offset=0)
    with linked.own.open("a") as f:
        f.write(_claude_line("missed", ts="2026-12-23T00:51:00.000Z") + "\n")
    assert linked.at() == str(wrong)
    mon = linked.make_monitor()                 # as after a restart: nothing remembered
    await mon.reconciliation_tick()
    await _settle(mon)
    assert linked.at() == str(linked.own)
    assert linked.bus.message_texts(NAME) == ["missed"]     # not "before" a second time
    await mon.reconciliation_tick()
    await _settle(mon)
    assert linked.at() == str(linked.own) and linked.bus.message_texts(NAME) == ["missed"]


@pytest.mark.asyncio
async def test_a_separate_session_started_from_another_keeps_its_own_file(linked):
    """Its transcript names a starter that is not one of its own."""
    path = linked.folder / f"{NEXT}.jsonl"
    path.write_text(_inner_text(OWN, NEXT))
    linked.db.update_jsonl_link(NAME, session_uuid=NEXT, jsonl_path=str(path), file_offset=0)
    mon = linked.make_monitor()
    mon.observe_rollout(NAME, path, source="reconciliation")
    await _settle(mon)
    assert linked.at() == str(path)
