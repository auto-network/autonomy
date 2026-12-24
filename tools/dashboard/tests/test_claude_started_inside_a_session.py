"""A ``claude`` started inside a session is not the session's next transcript.

It writes ``<uuid>.jsonl`` beside the session's own and names its starter in the
first record (Claude Code 2.1). On 2026-12-23 a test that called every route
started ``claude -p ok`` this way, and the viewer followed "Not logged in"
instead of the session. Since 2.1.355 it names no starter; its messages say
``"entrypoint": "sdk-cli"``, those of a Claude on a screen ``"cli"``.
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


# ── without a named starter (Claude Code 2.1.355, recorded 2026-12-24) ──

def _said(way: str, text: str, ts: str, role: str = "user") -> str:
    return json.dumps({"type": role, "timestamp": ts, "entrypoint": way, "version": "2.1.355",
                       "message": {"role": role, "content": [{"type": "text", "text": text}]}})


def _program(me: str, ts: str = "2026-12-24T22:50:00.000Z", way: str = "sdk-cli") -> list[str]:
    return [json.dumps({"type": "api-request-route", "provider": "anthropic", "credential": "none", "sessionId": me}),
            json.dumps({"type": "queue-operation", "operation": "enqueue", "timestamp": ts, "sessionId": me, "content": "ok"}),
            _said(way, "ok", ts), _said(way, "Not logged in - Please run /login", ts, "assistant")]


def _screen(me: str, *texts: str, ts: str = "2026-12-24T22:40:00.000Z") -> str:
    return "\n".join([json.dumps({"type": "mode", "mode": "normal", "sessionId": me}), *(_said("cli", t, ts) for t in texts)]) + "\n"


@pytest.fixture
def screen(linked, monkeypatch):
    from tools.dashboard import session_monitor
    monkeypatch.setattr(session_monitor, "_entrypoints", {})
    monkeypatch.setattr(session_monitor, "_went_on", {})
    linked.own.write_text(_screen(OWN, "before"))
    return linked


@FOLDERS
@pytest.mark.parametrize("way", ["sdk-cli", "sdk-py", "sdk-ts"])
@pytest.mark.asyncio
async def test_a_run_by_a_program_doesnt_take_the_view_of_a_screen(screen, where, way):
    mon = await _watching(screen)
    path = _folder(screen, where) / f"{INNER}.jsonl"
    records = _program(INNER, way=way)
    path.write_text("\n".join(records[:2]) + "\n")                       # its first message isn't written yet
    mon.observe_rollout(NAME, path, source="IN_CREATE", create_event=True)
    await _settle(mon)
    assert screen.at() == str(screen.own)
    path.write_text("\n".join(records) + "\n")
    mon._classify_and_step(mon._tracks[(NAME, str(path))])
    await _settle(mon)
    assert screen.at() == str(screen.own)
    assert screen.sm._find_primary_jsonls(screen.folder.parent) == [screen.own]


@FOLDERS
@pytest.mark.asyncio
async def test_a_session_that_hangs_on_such_a_run_finds_back_by_itself(screen, where):
    folder = _folder(screen, where)
    for me, ts in ((INNER, "2026-12-24T22:50:00.000Z"), (DEEPER, "2026-12-24T22:54:00.000Z")):
        (folder / f"{me}.jsonl").write_text("\n".join(_program(me, ts)) + "\n")
    for me in (OWN, INNER, DEEPER):
        screen.db.update_jsonl_link(NAME, session_uuid=me, jsonl_path=str((screen.folder if me == OWN else folder) / f"{me}.jsonl"), file_offset=0)
    with screen.own.open("a") as f:
        f.write(_said("cli", "missed", "2026-12-24T22:51:00.000Z", "assistant") + "\n")
    mon = screen.make_monitor()
    for _ in range(2):
        await mon.reconciliation_tick()
        await _settle(mon)
        assert screen.at() == str(screen.own) and screen.bus.message_texts(NAME) == ["missed"]


@pytest.mark.asyncio
async def test_the_sessions_own_next_file_is_taken_at_once(screen):
    mon = await _watching(screen)
    path = screen.folder / f"{NEXT}.jsonl"
    path.write_text(json.dumps({"type": "mode", "mode": "normal", "sessionId": NEXT}) + "\n")   # after /clear, no message yet
    mon.observe_rollout(NAME, path, source="IN_CREATE", create_event=True)
    await _settle(mon)
    assert screen.at() == str(path)
    inner = screen.folder / f"{INNER}.jsonl"
    path.write_text(_screen(NEXT, "after /clear"))
    inner.write_text("\n".join(_program(INNER)) + "\n")
    mon.observe_rollout(NAME, inner, source="IN_CREATE", create_event=True)
    await _settle(mon)
    assert screen.at() == str(path)                                       # the latest of its own, not the first


@pytest.mark.parametrize("own, new", [("sdk-cli", "sdk-cli"), ("sdk-cli", "cli"), (None, "sdk-cli"), (None, None)])
@pytest.mark.asyncio
async def test_a_task_and_a_claude_that_says_nothing_of_it_go_as_before(screen, own, new):
    """A task is such a run itself; an older Claude writes no entrypoint."""
    def text(way, me):
        return ("\n".join(_program(me, way=way)) if way else _claude_line(f"text of {me}")) + "\n"
    screen.own.write_text(text(own, OWN))
    mon = await _watching(screen)
    path = screen.folder / f"{NEXT}.jsonl"
    path.write_text(text(new, NEXT))
    mon.observe_rollout(NAME, path, source="IN_CREATE", create_event=True)
    await _settle(mon)
    assert screen.at() == str(path)
    assert set(screen.sm._find_primary_jsonls(screen.folder.parent)) == (
        {path} if new == "cli" else {screen.own, path})


@pytest.mark.parametrize("way", ["cli", None])
def test_a_transcript_is_opened_for_it_once(tmp_path, monkeypatch, way):
    """The look runs for every session at every round."""
    from tools.dashboard import session_monitor
    monkeypatch.setattr(session_monitor, "_entrypoints", {})
    path, opened, whole = tmp_path / f"{OWN}.jsonl", [], session_monitor.open_session_file
    monkeypatch.setattr(session_monitor, "open_session_file", lambda p, *a, **k: opened.append(p) or whole(p, *a, **k))
    path.write_text(json.dumps({"type": "mode"}) + "\n")
    assert session_monitor._claude_entrypoint(path) is None and len(opened) == 1     # no message yet: asked again
    with path.open("a") as f:
        f.write((_said(way, "first", "2026-12-24T22:40:00.000Z") if way else _claude_line("first")) + "\n")
    assert {session_monitor._claude_entrypoint(path) for _ in range(10)} == {way} and len(opened) == 2


@pytest.mark.parametrize("inner", [lambda: "\n".join(_program(INNER)) + "\n", lambda: _inner_text(OWN, INNER)], ids=["by a program", "names its starter"])
def test_what_an_inner_run_said_stands_in_nobodys_conversation(screen, inner):
    """Also not in one that hung on it before, and is read from its start anew."""
    from tools.dashboard import server

    before, after = screen.folder / f"{DEEPER}.jsonl", screen.folder / f"{NEXT}.jsonl"
    before.write_text(_screen(DEEPER, "the day before"))
    after.write_text(_screen(NEXT, "after /clear"))
    (screen.folder / f"{INNER}.jsonl").write_text(inner())

    def shown(linked, *uuids):
        return [stem for stem, _ in server._session_chain_files({"session_uuids": json.dumps(uuids)}, linked)]
    assert shown(screen.own, DEEPER, OWN, INNER) == [DEEPER, OWN]           # it found back
    assert shown(after, DEEPER, OWN, INNER, NEXT) == [DEEPER, OWN, NEXT]    # and went on


def test_a_tasks_own_files_all_stay(screen):
    from tools.dashboard import server

    for me in (OWN, NEXT):
        (screen.folder / f"{me}.jsonl").write_text("\n".join(_program(me)) + "\n")
    assert [stem for stem, _ in server._session_chain_files({"session_uuids": json.dumps([OWN, NEXT])}, screen.folder / f"{NEXT}.jsonl")] == [OWN, NEXT]


def test_a_session_that_ended_on_an_inner_run_is_resumed_with_its_own(screen, monkeypatch):
    from tools.dashboard import server, session_monitor

    inner = screen.folder / f"{INNER}.jsonl"
    inner.write_text("\n".join(_program(INNER)) + "\n")
    for me, path in ((OWN, screen.own), (INNER, inner)):
        screen.db.update_jsonl_link(NAME, session_uuid=me, jsonl_path=str(path), file_offset=0)
    row = {**screen.db.get_session(NAME), "project": ""}
    config, refused = server._build_session_relaunch_config(row, attempt=1, event_loop=None)
    assert refused is None and (config["resume_uuid"], config["jsonl_path"]) == (OWN, str(screen.own))
    assert screen.at() == str(screen.own)
    again = screen.db.get_session(NAME)
    assert session_monitor.back_to_its_own(again) is again                  # nothing to do a second time


@pytest.mark.parametrize("names_its_starter", [False, True])
@pytest.mark.asyncio
async def test_an_inner_run_that_the_person_went_on_with_is_theirs(screen, names_its_starter):
    """Before this was known, Resume opened the inner run for them: their words
    of since then stand there, and the Claude that runs writes there."""
    from tools.dashboard import server, session_monitor

    inner = screen.folder / f"{INNER}.jsonl"
    begun = _inner_text(OWN, INNER).rstrip() if names_its_starter else "\n".join(_program(INNER))
    begun = begun.replace('"type": "assistant", "message"', '"type": "assistant", "entrypoint": "sdk-cli", "message"')
    inner.write_text(begun + "\n" + _said("cli", "where were we?", "2026-12-24T23:10:00.000Z") + "\n")
    for me, path in ((OWN, screen.own), (INNER, inner)):
        screen.db.update_jsonl_link(NAME, session_uuid=me, jsonl_path=str(path), file_offset=0)
    mon = screen.make_monitor()
    await mon.reconciliation_tick()
    await _settle(mon)
    assert screen.at() == str(inner)
    row = screen.db.get_session(NAME)
    assert session_monitor.back_to_its_own(row) is row                      # and is what Resume goes on with
    assert [stem for stem, _ in server._session_chain_files(row, inner)] == [OWN, INNER]

    other = screen.folder / f"{DEEPER}.jsonl"                               # a new inner run beside it
    other.write_text("\n".join(_program(DEEPER)) + "\n")
    mon.observe_rollout(NAME, other, source="IN_CREATE", create_event=True)
    await _settle(mon)
    assert screen.at() == str(inner)


def test_of_a_growing_file_each_part_is_read_once(tmp_path, monkeypatch):
    """A task writes one such file for its whole life."""
    from tools.dashboard import session_monitor
    for kept in ("_entrypoints", "_went_on"):
        monkeypatch.setattr(session_monitor, kept, {})
    path, parts, whole = tmp_path / f"{INNER}.jsonl", [], session_monitor.open_session_file

    class Counted:
        def __init__(self, f):
            self.f = f
        def __enter__(self):
            return self
        def __exit__(self, *_exc):
            self.f.close()
        def seek(self, at):
            self.f.seek(at)
        def __iter__(self):
            for line in self.f:
                parts.append(line)
                yield line
    path.write_text("\n".join(_program(INNER)) + "\n")
    assert session_monitor._claude_entrypoint(path) == "sdk-cli"
    monkeypatch.setattr(session_monitor, "open_session_file", lambda p, *a, **k: Counted(whole(p, *a, **k)))
    for n in range(10):
        with path.open("a") as f:
            f.write(_said("sdk-cli", f"part {n}", "2026-12-24T23:00:00.000Z") + "\n")
        assert all(session_monitor._is_a_program(path) for _ in range(3))
    assert b"".join(parts) == path.read_bytes()                             # every line, once

    with path.open("a") as f:                                               # half a line isn't lost
        f.write(_said("cli", "mine", "2026-12-24T23:10:00.000Z")[:40])
    assert session_monitor._is_a_program(path)
    with path.open("a") as f:
        f.write(_said("cli", "mine", "2026-12-24T23:10:00.000Z")[40:] + "\n")
    assert not session_monitor._is_a_program(path) and session_monitor._is_of_a_screen(path)
    seen = len(parts)
    assert session_monitor._is_of_a_screen(path) and len(parts) == seen
