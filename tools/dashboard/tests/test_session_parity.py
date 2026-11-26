"""Session parity: a session viewed here and the same session viewed on
another machine answer alike (parity_sim; the operator's rule, 2026-10-04:
"there's no reason why I should even know or care where the session is
running").

ONE test, ONE app boot: every viewer row below runs twice -- once against
``X`` and once against ``X@SJC`` -- and the two answers, and what reached
the session's terminal, must match after the address is normalized away.

The matrix is a scoreboard, not a wish list. A row with ``gap=`` is a known
parity bug and names its bead or punch-list item; it must stay red. When a
fix turns it green the test FAILS until the ``gap=`` is deleted, so the
board never lies in either direction. The board is written as markdown to
``$PARITY_REPORT`` (default /tmp/parity-board.md), one line per row with
the differences seen.

Adding a viewer feature? Add its row here. ``test_every_viewer_call_has_a_row``
fails for a session-scoped API path in the viewer that no row covers.
"""

from __future__ import annotations

import asyncio
import json
import uuid
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from tools.dashboard.tests.parity_sim import (
    PROJECT, SESSION, ParitySim, install_host, route_rule,
)

CORRECTION_ID = "msg-parity-1"


@dataclass(frozen=True)
class Row:
    feature: str
    method: str
    template: str
    body: dict | None = None
    #: A known parity gap: the bead / punch-list item that owns it.
    gap: str | None = None
    #: A multipart body instead of JSON (``{s}`` becomes the address).
    form: dict | None = None
    #: Run before each view: the row changes state, and both views must
    #: start from the same one.
    before: object = None
    #: What the local answer must contain (``(description, predicate)``):
    #: two identically empty answers are "at parity" and still wrong. The
    #: uploads route returned [] on both sides for a day because of this.
    expect: tuple | None = None
    #: The microVM column (graph://11b8d0f1-4b0 §10.1, auto-6r4x0): a runtime
    #: call reaches the session's host; any other is answered here, from the
    #: record. Must agree with the route's own rule.
    runtime: bool = False
    #: A known microVM parity gap: "<bead or milestone>: why".
    vm_gap: str | None = None
    #: A runtime row its route answers here for a microVM session by design,
    #: and the design it is traced to: the copy Home pulled of a shared file
    #: (§2 row 9, auto-hcddq), a relaunch the lifecycle worker makes after
    #: the answer (auto-0f369).
    vm_here: str | None = None
    #: Answer fields that name the session's own filesystem, which for a
    #: microVM session is its guest's.
    vm_location: tuple = ()
    #: A streamed answer (server-sent events): its status is compared, and
    #: the stream closed, as a viewer going away closes it.
    stream: bool = False


# Punch list: graph://3a26a5b9-dc2 t86 (auto-1003-225404), plan of record
# graph://9642ab99-bae.
ROWS = [
    Row("transcript: open", "GET", "/api/session/{p}/{s}/tail?tail_entries=50",
        expect=("transcript entries", lambda j: len(j["entries"]) >= 3)),
    Row("transcript: older page", "GET",
        "/api/session/{p}/{s}/tail?tail_entries=2&before_file=test&before=400"),
    Row("transcript: forward poll", "GET",
        "/api/session/{p}/{s}/tail?after_file=test&after=0"),
    Row("session metadata", "GET", "/api/session/{s}"),
    Row("session metadata (explicit target)", "GET", "/api/session/{n}?{m}",
        expect=("the session", lambda j: j["session_uuid"] == f"uuid-{SESSION}")),
    Row("input: send", "POST", "/api/session/send",
        {"tmux_session": "{s}", "message": "hello from the viewer", "client_id": "c-1"},
        before=lambda: _clear_outbound(),
        runtime=True),
    Row("control: ESC", "POST", "/api/session/{s}/interrupt", {},
        runtime=True),
    Row("control: Ctrl-B", "POST", "/api/session/{s}/background", {},
        runtime=True),
    Row("control: rename label", "PUT", "/api/session/{s}/label", {"label": "renamed"}),
    Row("turn corrections: list", "GET", "/api/session/{s}/turn-corrections"),
    Row("turn corrections: dismiss", "POST",
        f"/api/session/{{s}}/turn-corrections/{CORRECTION_ID}/dismiss",
        {"original_sha256": "0" * 64}, before=lambda: _seed_corrections()),
    Row("attachment / share tile file", "GET", "/api/session/{s}/output/share.txt",
        runtime=True,
        vm_here="§2 row 9 (auto-hcddq): a shared file is served from the copy Home pulled"),
    # auto-1003-222821, 2026-10-04: an HTML file shared on SJC did not open in
    # the operator's viewer on Home. A tile opens by its type (lightbox).
    Row("share tile: an HTML file opens", "GET", "/api/session/{s}/output/poc.html",
        runtime=True,
        vm_here="§2 row 9 (auto-hcddq): a shared file is served from the copy Home pulled"),
    Row("share tile: an image shows", "GET", "/api/session/{s}/output/shot.png",
        runtime=True,
        vm_here="§2 row 9 (auto-hcddq): a shared file is served from the copy Home pulled"),
    Row("turn corrections: list (explicit target)", "GET",
        "/api/session/{n}/turn-corrections?{m}",
        expect=("both seeded corrections", lambda j: len(j["corrections"]) == 2)),
    Row("turn corrections: accept (explicit target)", "POST",
        f"/api/session/{{n}}/turn-corrections/{CORRECTION_ID}-b/accept?{{m}}",
        {"original_sha256": "0" * 64}, before=lambda: _seed_corrections()),
    Row("attachment & share tiles: list", "GET", "/api/session/{s}/uploads",
        expect=("the seeded share row", lambda j: [u["payload"]["filename"] for u in j["uploads"]] == ["share.txt"])),
    Row("attachment & share tiles: list (explicit target)", "GET",
        "/api/session/{n}/uploads?{m}",
        expect=("the seeded share row", lambda j: [u["payload"]["filename"] for u in j["uploads"]] == ["share.txt"])),
    Row("attachment tiles: record after send", "POST", "/api/session/{n}/uploads?{m}",
        {"uploads": [{"filename": "share.txt", "rel_path": "share.txt",
                      "timestamp": "2026-10-04T00:00:00Z"}]}),
    Row("identity refresh", "POST", "/api/session/{s}/request-identity-refresh", {}),
    Row("identity refresh (explicit target)", "POST",
        "/api/session/{n}/request-identity-refresh?{m}", {}),
    Row("composer: attach a file", "POST", "/api/session/{s}/upload",
        form={"file": ("note.txt", b"attached from the viewer\n")},
        before=lambda: _clear_uploads(),
        expect=("the file in the session's run dir",
                lambda j: j["ok"] and j["files"][0]["rel_path"].endswith("note.txt")),
        runtime=True,
        vm_location=("path", "host_path")),
    # Larger than one peer message (256 KiB): the body crosses as chunks on
    # the request's id (graph://9642ab99-bae, streamed request bodies).
    Row("composer: attach a 1 MB screenshot", "POST", "/api/session/{s}/upload",
        form={"file": ("screenshot.png", bytes(range(256)) * 4096)},
        before=lambda: _clear_uploads(),
        expect=("the file in the session's run dir",
                lambda j: j["ok"] and j["files"][0]["size"] == 1048576),
        runtime=True,
        vm_location=("path", "host_path")),
    # The client asks each machine for its own sessions (session-contributions.js).
    Row("Design Studio / mission buttons", "POST", "/api/session-contributions?{m}",
        {"session_ids": ["{n}"]},
        expect=("an entry for the session", lambda j: SESSION in j["sessions"])),
    Row("card: nag on", "PUT", "/api/session/{s}/nag", {"interval": 10}),
    Row("card: nag on (explicit target)", "PUT", "/api/session/{n}/nag?{m}",
        {"enabled": True, "interval": 10}),
    Row("card: nag off (explicit target)", "DELETE", "/api/session/{n}/nag?{m}"),
    # Worktrees: the machine's list (the session's own rows are the
    # worktree tests' content).
    Row("worktree indicator: the session's machine's rows", "GET", "/api/worktrees?{m}"),
    # The session's worktree (_seed_worktree): one commit, one uncommitted
    # edit and an untracked directory, the same in a container's linked
    # worktree and in a VM's guest.
    Row("worktree review: changes", "GET", "/api/worktrees/{s}/autonomy/changes",
        runtime=True,
        expect=("the uncommitted edit and an untracked directory, is_dir false as the "
                "container serializes it",
                lambda j: sorted((f["path"].rstrip("/"), f["is_dir"]) for f in j["files"])
                == [("file.txt", False), ("notes", False)])),
    Row("worktree review: integrated diff", "GET", "/api/worktrees/{s}/autonomy/pr-diff",
        runtime=True,
        expect=("the committed change", lambda j: [f["path"] for f in j["files"]] == ["work.txt"])),
    Row("card: CPU/RAM/disk history (the session's machine's map)", "GET",
        "/api/resources?history=1&{m}"),
    Row("card: refresh disk usage", "POST", "/api/resources/{s}/refresh", {},
        runtime=True,
        vm_here="graph://34c55915-196 §5 Refresh (auto-bspiu): a VM session's refresh asks its host's /api/machine/resources from here",
        # The numbers measure the session's own storage: a VM's are its
        # three zvols, as the host reports them (§5 Disk).
        vm_location=("container_fs", "nested_docker", "run_dir", "jsonl", "total")),
    Row("card: restart", "POST", "/api/session/{s}/restart", {},
        runtime=True,
        vm_gap="auto-0f369: the VM restart answers without the container's attempt count",
        vm_here="auto-0f369 (E4.1): _vm_restart queues the lifecycle worker's restart job, which reaches the host after the answer"),
    Row("card: topics", "PUT", "/api/session/{s}/topics", {"topics": ["a", "b"]}),
    Row("card: role", "PUT", "/api/session/{s}/role", {"role": "builder"}),
    # The terminal (a stream: its status is compared and it is closed).
    Row("viewer: terminal", "GET", "/api/terminal/{s}/stream?rows=40&cols=120",
        runtime=True, stream=True),
    # It stops the session: next to last, before resume ends it anyway.
    Row("card: close (kill)", "POST", "/api/terminal/{s}/kill", {}, runtime=True),
    # Last: it ends the session first. A launch cannot finish in a test, so
    # what is checked is that the session's own machine found it.
    Row("card / viewer: resume an ended session", "POST", "/api/session/{s}/resume", {},
        before=lambda: _end_session(),
        expect=("the session found where it ran",
                lambda j: "unknown session" not in json.dumps(j)),
        runtime=True,
        vm_gap="auto-0f369: an ended VM session resumes (202) where the container's answers 409 here",
        vm_here="auto-0f369 (E4.1): _vm_resume queues the lifecycle worker's resume job, which reaches the host after the answer"),
]


def _end_session() -> None:
    from tools.dashboard.dao import dashboard_db

    dashboard_db.mark_dead(SESSION)


def _session_lookup_facts() -> str:
    """Which database the session lookup read, and what it found."""
    import os

    from tools.dashboard import server
    from tools.dashboard.dao import dashboard_db

    row = server.session_monitor.get_one(SESSION)
    direct = dashboard_db.get_session(SESSION)
    path = (row or {}).get("jsonl_path")
    return (f"lookup facts: DASHBOARD_DB={os.environ.get('DASHBOARD_DB')!r} "
            f"monitor_row={'yes' if row else 'no'} direct_row={'yes' if direct else 'no'} "
            f"jsonl_path={path!r} exists={bool(path) and os.path.exists(path)}")


def _clear_uploads() -> None:
    """A second upload of one name gets a counter; each view uploads fresh."""
    import shutil

    from tools.dashboard import server

    for run in server.AGENT_RUNS_DIR.glob(f"{SESSION}-*"):
        shutil.rmtree(run / ".uploads", ignore_errors=True)


def _clear_outbound() -> None:
    """The same client message id twice is a duplicate by design; each view
    sends it as new."""
    from tools.dashboard import pending_outbound

    pending_outbound.clear_session(SESSION)


def _seed_corrections() -> None:
    """Both corrections pending again (a terminal one is kept by upsert)."""
    from tools.dashboard.dao import dashboard_db

    dashboard_db.delete_turn_corrections_for_session(f"uuid-{SESSION}")
    for message_id, text in ((CORRECTION_ID, "What are the implications?"),
                             (f"{CORRECTION_ID}-b", "And the next one?")):
        dashboard_db.upsert_turn_correction(
            f"uuid-{SESSION}", message_id, original_sha256="0" * 64,
            corrected_text=text, mode="aggressive")


def _seed(sim: ParitySim, monkeypatch, tmp_path: Path) -> None:
    from tools.dashboard import server
    from tools.dashboard.dao import dashboard_db

    runs = tmp_path / "agent-runs"
    (runs / f"{SESSION}-20261004").mkdir(parents=True)
    (runs / f"{SESSION}-20261004" / "share.txt").write_text("a shared file\n")
    (runs / f"{SESSION}-20261004" / "poc.html").write_text("<!doctype html><h1>poc</h1>\n")
    (runs / f"{SESSION}-20261004" / "shot.png").write_bytes(
        b"\x89PNG\r\n\x1a\n" + bytes(32))
    monkeypatch.setattr(server, "AGENT_RUNS_DIR", runs)
    import importlib

    from tools.dashboard import session_upload_settings
    from tools.graph import ops as graph_ops

    # Schemas register on import, and each test's registry isolation drops
    # them again: register the upload schema for this test, whatever ran first.
    try:
        importlib.reload(session_upload_settings)
    except TypeError:
        pass        # still registered: this worker's first test imported it
    graph_ops.add_setting(
        "dashboard.session.upload", 1, str(uuid.uuid4()),
        {"target_session": SESSION, "rel_path": "share.txt", "filename": "share.txt",
         "mime": "text/plain", "size": 14, "timestamp": "2026-10-04T00:00:00Z",
         "alt": "", "caption": "a graph share"}, org="machine", state="raw")
    _seed_corrections()


async def _board(sim: ParitySim) -> list[dict]:
    out = []
    for row in ROWS:
        if row.stream:
            local, remote = await _both_streamed(sim, row)
        else:
            local, remote = await sim.both(row.method, row.template, body=row.body,
                                           form=row.form, before=row.before)
        diffs = sim.differences(local, remote)
        if row.expect is not None:
            what, ok = row.expect
            try:
                good = bool(ok(local.json))
            except Exception:
                good = False
            if not good:
                diffs.insert(0, f"local answer wrong: expected {what}, got "
                                f"{local.body[:120].decode('utf-8', 'replace')}")
        entry = {"row": row, "green": not diffs, "diffs": diffs,
                 "local": local.status, "remote": remote.status}
        if getattr(sim, "vm", None) is not None:
            vm, vm_routing, vm_diffs = await _vm_view(sim, row, local)
            entry.update(vm=vm.status, vm_green=not vm_routing and not vm_diffs,
                         vm_routing=vm_routing, vm_diffs=vm_diffs)
        out.append(entry)
    return out


async def _both_streamed(sim: ParitySim, row: Row) -> tuple:
    """sim.both for a streamed row."""
    out = []
    for where in ("local", "remote"):
        if row.before is not None:
            row.before()
        sim.tmux.log.clear()
        sent = len(sim.calls)
        answer = await _one(sim, row, where)
        answer.effects, answer.crossed = list(sim.tmux.log), (where == "local" or
                                                               len(sim.calls) > sent)
        out.append(answer)
    return out[0], out[1]


async def _vm_view(sim: ParitySim, row: Row, local) -> tuple:
    """The row against the session recorded as a microVM on the simulated
    host (record-derived placement: the same bare address): ``(answer,
    routing differences, answer differences)``. A runtime call must be
    forwarded to the host and nothing else; any other call is answered here;
    nothing may be typed into a terminal on this machine. Those are routing
    differences, which no vm_gap excuses. The answer, and what the guest
    typed into its terminal, must match the local view's."""
    if row.before is not None:
        row.before()
    sim.vm(True)
    sim.tmux.log.clear()
    at_host, elsewhere, typed = len(sim.host.calls), len(sim.calls), sim.host.effects_mark()
    try:
        vm = await _one(sim, row, "vm")
    finally:
        sim.vm(False)
    # A runtime call reaches the host (forwarded as it is, or served from the
    # host's own routes: a worktree's diff from its diff and bundle routes).
    # A kept call is never forwarded: the host never sees its own path, though
    # the route may call the host for what it does (a message delivered
    # through the host's send), which is its effect.
    own = urlsplit(sim.path(row.template, "vm")).path
    reached = len(sim.host.calls) > at_host
    forwarded = any(call[1] == own for call in sim.host.calls[at_host:])
    routing = []
    if row.runtime and not reached and not row.vm_here:
        routing.append("runtime call never reached the host")
    if not row.runtime and forwarded:
        routing.append(f"kept call was forwarded to the host: {sim.host.calls[at_host:]}")
    if len(sim.calls) > elsewhere:
        routing.append(f"left this machine: {sim.calls[elsewhere:]}")
    if sim.tmux.log:
        routing.append(f"typed into a terminal here: {sim.tmux.log}")
    vm.crossed, vm.effects = True, sim.host.effects_since(typed)
    diffs = [d for d in sim.differences(local, vm)
             if not any(re.match(rf"\$(\.\w+|\[\d+\])*\.{f}:", d) for f in row.vm_location)]
    return vm, routing, diffs


async def _one(sim: ParitySim, row: Row, where: str):
    """One view of *row*: a streamed row is opened, its status read, and
    closed (its body is a live stream and is not compared)."""
    if not row.stream:
        return await sim.call(row.method, row.template, where, body=row.body, form=row.form)
    from tools.dashboard.tests.parity_sim import Answer

    stream = await sim.open_stream(row.template, where)
    try:
        return Answer(stream.status, {}, b"")
    finally:
        await stream.close()


def _why(gap, diffs) -> str:
    why = gap or ""
    if diffs:
        why = (why + ": " if why else "") + "; ".join(diffs[:3])
    return why.replace("|", "/")


def _report(board: list[dict]) -> str:
    vm = any("vm_green" in r for r in board)
    lines = ["| | feature | call | local | remote | gap / differences |"
             + (" VM | VM | VM gap / differences |" if vm else ""),
             "|---|---|---|---|---|---|" + ("---|---|---|" if vm else "")]
    for r in board:
        row = r["row"]
        mark = "🟢" if r["green"] else "🔴"
        line = (f"| {mark} | {row.feature} | `{row.method} {row.template}` | "
                f"{r['local']} | {r['remote']} | {_why(row.gap, r['diffs'])} |")
        if "vm_green" in r:
            kind = "runtime" if row.runtime else "kept"
            line += (f" {'🟢' if r['vm_green'] else '🔴'} | {r['vm']} ({kind}) | "
                     f"{_why(row.vm_gap, r['vm_routing'] + r['vm_diffs'])} |")
        lines.append(line)
    green = sum(r["green"] for r in board)
    lines.append(f"\n**{green}/{len(board)} rows at parity.**")
    if vm:
        lines.append(f"**{sum(r['vm_green'] for r in board)}/{len(board)} rows at parity "
                     "for a microVM session.**")
    return "\n".join(lines)


@pytest.fixture
def sim_host(test_app, monkeypatch, tmp_path):
    """The parity simulator with its microVM host (parity_sim.install_host)."""
    sim = ParitySim(test_app, monkeypatch).install()
    _seed(sim, monkeypatch, tmp_path)
    worktree = _seed_worktree(monkeypatch, tmp_path)
    repos = []

    def repos_for(dirs):
        repos.append(_guest_entry(worktree, Path(dirs["home"]) / "repo"))
        return repos

    host = install_host(sim, monkeypatch, tmp_path, repos_for=repos_for)
    _seed_guest_clone(tmp_path, worktree, Path(repos[0]["mount"]))
    try:
        yield sim
    finally:
        host.close()


def _git(cwd, *args) -> str:
    import subprocess

    env = {**os.environ, "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@example.test",
           "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@example.test",
           "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                          check=True, env=env).stdout.strip()


def _seed_worktree(monkeypatch, tmp_path) -> dict:
    """The session's repository, as a container has it: a managed clone of
    its origin and a linked worktree on session/<name> with one commit and
    one uncommitted edit, where the worktree routes read it; and the VM's own
    managed clone (the one its commits are imported into)."""
    import functools

    from agents import workspace_manager as wm
    from tools.dashboard import microvm_worktrees, server

    source, local, vm_clone = (tmp_path / n for n in ("wt-origin", "wt-clone", "wt-clone-vm"))
    worktrees = tmp_path / "worktrees"
    _git(tmp_path, "init", "-q", "-b", "master", str(source))
    for i in range(2):
        (source / "file.txt").write_text(f"v{i}\n")
        _git(source, "add", "file.txt")
        _git(source, "commit", "-q", "-m", f"commit {i}")
    _git(tmp_path, "clone", "-q", str(source), str(local))
    _git(tmp_path, "clone", "-q", str(source), str(vm_clone))
    worktree = worktrees / SESSION / f"autonomy-{SESSION}"
    worktree.parent.mkdir(parents=True)
    _git(local, "worktree", "add", "-q", "-b", f"session/{SESSION}", str(worktree))
    (worktree / "work.txt").write_text("committed\n")
    _git(worktree, "add", "work.txt")
    _git(worktree, "commit", "-q", "-m", "session work")
    (worktree / "file.txt").write_text("edited\n")
    (worktree / "notes").mkdir()                       # an untracked directory
    (worktree / "notes" / "todo.txt").write_text("later\n")
    for name in ("get_session_worktree_dirty_detail", "get_session_worktree_integrated_diff"):
        monkeypatch.setattr(server, name, functools.partial(getattr(wm, name),
                                                            worktrees_dir=worktrees))
    monkeypatch.setattr(microvm_worktrees, "_clone_for", lambda session, repo: vm_clone)
    return {"origin": source, "worktree": worktree}


def _guest_entry(seed: dict, mount: Path) -> dict:
    """launch.json's entry for the session's writable clone in its guest."""
    return {"path": "repos/autonomy.bundle", "ref": "refs/heads/master",
            "base_commit": _git(seed["origin"], "rev-parse", "master"), "mount": str(mount),
            "writable": True, "session_branch": f"session/{SESSION}"}


def _seed_guest_clone(tmp_path, seed: dict, mount: Path) -> None:
    """The same repository in the VM's guest: a clone of the origin at the
    mount, on session/<name> at the worktree's very commit, with the same
    uncommitted edit."""
    _git(tmp_path, "clone", "-q", str(seed["origin"]), str(mount))
    _git(mount, "fetch", "-q", str(seed["worktree"]), f"session/{SESSION}")
    _git(mount, "checkout", "-q", "-b", f"session/{SESSION}", "FETCH_HEAD")
    (mount / "file.txt").write_text("edited\n")
    (mount / "notes").mkdir()
    (mount / "notes" / "todo.txt").write_text("later\n")


def test_session_parity_board(sim_host, test_app, monkeypatch, tmp_path):
    sim = sim_host
    board = asyncio.run(_board(sim))
    report = _report(board)
    Path(os.environ.get("PARITY_REPORT") or "/tmp/parity-board.md").write_text(report + "\n")

    regressed = [r for r in board if not r["green"] and not r["row"].gap]
    if any(r["row"].feature.startswith("transcript") for r in regressed):
        # Seen only under large parallel runs (2026-10-05): the session's own
        # lookup answered "Session not found". Say what the lookup saw.
        report += "\n\n" + _session_lookup_facts()
    fixed = [r for r in board if r["green"] and r["row"].gap]
    problems = [f"REGRESSED {r['row'].feature}: {r['diffs']}" for r in regressed]
    problems += [f"NOW AT PARITY, delete its gap= ({r['row'].gap}): {r['row'].feature}"
                 for r in fixed]
    # The microVM column: routing is never excused; answers follow the
    # board's rules, with vm_gap.
    problems += [f"VM ROUTING {r['row'].feature}: {r['vm_routing']}" for r in board
                 if r["vm_routing"]]
    problems += [f"VM REGRESSED {r['row'].feature}: {r['vm_diffs']}" for r in board
                 if r["vm_diffs"] and not r["row"].vm_gap]
    problems += [f"VM NOW AT PARITY, delete its vm_gap= ({r['row'].vm_gap}): {r['row'].feature}"
                 for r in board if not r["vm_diffs"] and r["row"].vm_gap]
    # Each row's runtime mark is its route's own rule (§10.1).
    for r in board:
        rule = route_rule(test_app, r["row"].method, sim.path(r["row"].template, "local"))
        if bool(getattr(rule, "runtime", False)) != r["row"].runtime:
            problems.append(f"{r['row'].feature}: marked runtime={r['row'].runtime}, but its "
                            f"route's rule says {bool(getattr(rule, 'runtime', False))}")
    assert not problems, "\n".join(problems) + "\n\n" + report


# ── this machine's own address is the local session (da76dfbc0) ─────────

#: Rows a viewer opened by name@<this machine> drives (send, controls, tiles).
OWN_ADDRESS_ROWS = ("transcript: open", "session metadata", "input: send", "control: ESC",
                    "control: rename label", "turn corrections: list",
                    "attachment & share tiles: list", "attachment / share tile file")


def test_this_machines_own_address_is_the_local_session(test_app, monkeypatch, tmp_path):
    """Following a crosstalk sender link from another machine's transcript
    opens a session HERE as name@<this machine>. Every call must answer as
    the local session does, and none may leave the machine."""
    sim = ParitySim(test_app, monkeypatch).install()
    _seed(sim, monkeypatch, tmp_path)
    rows = [r for r in ROWS if r.feature in OWN_ADDRESS_ROWS]
    assert len(rows) == len(OWN_ADDRESS_ROWS)

    async def go():
        problems = []
        for row in rows:
            if row.before:
                row.before()
            sim.tmux.log.clear()
            local = await sim.call(row.method, row.template, "local", body=row.body)
            local.effects = list(sim.tmux.log)
            if row.before:
                row.before()
            sim.tmux.log.clear()
            sent = len(sim.calls)
            own = await sim.call(row.method, row.template, "own", body=row.body)
            own.effects = list(sim.tmux.log)
            if len(sim.calls) > sent:
                problems.append(f"{row.feature}: left the machine for its own address")
            own.crossed = True       # it must NOT cross; checked above
            diffs = sim.differences(local, own)
            diffs = [d for d in diffs if "never reached SJC" not in d]
            problems += [f"{row.feature}: {d}" for d in diffs]
        return problems

    problems = asyncio.run(go())
    assert not problems, "\n".join(problems)


# ── approvals: a commit from a session on another machine is signed here ──


def test_a_commit_from_another_machines_session_is_signed_here(test_app, monkeypatch):
    """Operator, 2026-10-05 and 2026-10-08: a commit-signing request from an
    SJC session must be signable from Home -- Central approvals, and feature
    parity for remote sessions. The request is a Central approval (synced to
    every machine); from Home the operator opens it, sees the diff (read from
    the worktree on SJC), gets the key, and signs. Only the diff crosses; the
    decision is made here and reaches the requester on SJC. The session
    viewer shows the remote session's pending approval as it does a local
    one."""
    import base64
    import contextvars

    from tools.dashboard import api_auth, attention_routes, approval_service
    from tools.dashboard import commit_sign_central as cs
    from tools.dashboard import session_control_client as scc
    from tools.dashboard.approval_http_bridge import (
        ApprovalHttpBridge, ApprovalHttpRegistry, ApprovalWaitHub,
    )
    from tools.dashboard.approval_kind_registry import build_production_registry
    from tools.dashboard.approval_service import (
        ApprovalService, HumanApprovalActor, InMemoryApprovalStore,
    )
    from tools.dashboard.approvals_routes import SIGN_KEY_SET_ID
    from tools.dashboard.tests.parity_sim import SJC_PUB
    from tools.graph import settings_ops

    root = "c" * 64
    sig = "-----BEGIN PGP SIGNATURE-----\n\niQEz\n=abcd\n-----END PGP SIGNATURE-----\n"
    sim = ParitySim(test_app, monkeypatch).install()
    # A call that crossed runs as SJC would.
    there = contextvars.ContextVar("on_sjc", default=False)
    crossing = scc.request_streamed

    async def at_sjc(*args, **kwargs):
        token = there.set(True)
        try:
            return await crossing(*args, **kwargs)
        finally:
            there.reset(token)

    monkeypatch.setattr(scc, "request_streamed", at_sjc)
    destination = lambda: ("S" if there.get() else "H") * 43  # noqa: E731
    registry = build_production_registry(runtimes={cs.KIND: cs.build_approval_runtime(
        destination_resolver=destination, machine_label=lambda: "SJC",
        machine_pub=lambda: SJC_PUB, worktree_for_tree=lambda s, t: "autonomy",
        session_org=lambda s: "autonomy", open_count=lambda r: 0, existing=lambda a: False)})
    approvals = ApprovalService(registry=registry, store=InMemoryApprovalStore(),
                                personal_root_resolver=lambda: root,
                                session_label_resolver=lambda s: s)
    read_on = []

    def diff(session, repo, parent, tree):
        read_on.append("SJC" if there.get() else "Home")
        return {"files": [{"status": "M", "path": "a.py"}], "patch": "diff --git a/a.py b/a.py"}

    desk = cs.CommitSignDesk(approvals=approvals, destination_resolver=destination, diff=diff)
    bridge = ApprovalHttpBridge(
        approvals=approvals,
        registry=ApprovalHttpRegistry(approvals=registry,
                                      adapters={cs.KIND: cs.build_http_adapter(desk)}),
        wait_hub=ApprovalWaitHub())
    previous = attention_routes.configure_runtime(attention_routes.AttentionRouteRuntime(
        approvals=approvals, hub=attention_routes.PrivateAttentionHub(),
        inbox_texts={cs.KIND: cs.inbox_text}, approval_http=bridge,
        operator_result_projectors={cs.KIND: desk.operator_result}, commit_sign_desk=desk))
    monkeypatch.setattr(attention_routes, "resolve_human_approval_actor",
                        lambda request: HumanApprovalActor._verified(root))
    monkeypatch.setattr(approval_service, "resolve_personal_root_public_key", lambda: root)
    real_read = settings_ops.read_set_key

    def read_set_key(set_id, key, **kw):
        if set_id != SIGN_KEY_SET_ID:
            return real_read(set_id, key, **kw)
        # Only SJC holds this organization's key in this test: Home must ask.
        return ({"payload": {"armored_private_key": "-----BEGIN PGP PRIVATE KEY BLOCK-----sjc"}}
                if there.get() else None)

    monkeypatch.setattr(settings_ops, "read_set_key", read_set_key)
    payload = (b"tree " + b"a" * 40 + b"\nparent " + b"b" * 40 +
               b"\nauthor A <a@x> 0 +0000\ncommitter A <a@x> 0 +0000\n\nparity\n")
    requester = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.LOCAL_SESSION, subject=SESSION)
    token = there.set(True)          # the session on SJC asks
    try:
        rid = bridge.create(cs.KIND, requester,
                            {"payload_b64": base64.b64encode(payload).decode()})
    finally:
        there.reset(token)

    async def go():
        out = {}
        before = len(sim.calls)
        out["viewer"] = await sim.call("GET", "/api/session/{s}", "remote")
        out["item"] = await sim.call("GET", f"/api/attention/items/{rid}", "local")
        out["diff"] = await sim.call("GET", f"/api/attention/items/{rid}/commit-sign-diff", "local")
        out["key"] = await sim.call("GET", f"/api/sign-key?attention={rid}", "local")
        crossed = len(sim.calls) - before
        out["decision"] = await sim.call(
            "POST", f"/api/attention/items/{rid}/approval-decision", "local",
            body={"outcome": "granted", "decision": {"signature": sig}},
            headers={"origin": "https://localhost"})
        out["decision_crossed"] = len(sim.calls) - before - crossed
        return out

    try:
        got = asyncio.run(go())
    finally:
        attention_routes.configure_runtime(previous)
    assert got["viewer"].status == 200, got["viewer"]
    assert (got["viewer"].json["pending_approval"] or {}).get("attention_id") == rid, got["viewer"]
    assert got["item"].status == 200, got["item"]
    assert got["item"].json["review"]["application_result"]["state"] == "pending", got["item"]
    assert got["diff"].status == 200 and got["diff"].json["files"][0]["path"] == "a.py", got["diff"]
    assert read_on == ["SJC"], "the diff is read from the worktree on SJC"
    assert got["key"].status == 200 and b"sjc" in got["key"].body, got["key"]
    assert got["decision"].status == 200, got["decision"]
    assert got["decision"].json["resolution"]["outcome"] == "granted"
    assert got["decision_crossed"] == 0, "the decision is made here, not forwarded"
    assert bridge.envelope(rid, requester)["result"] == {"approved": True, "signature": sig}


def test_a_link_requested_on_another_machine_is_published_from_here(test_app, monkeypatch):
    """Operator, 2026-10-08: a share link a session on SJC asks to publish is
    approved, signed and published from Home. The Grant is made here; the
    signing view and the signed envelope cross to SJC, where the request was
    received and the operation runs once."""
    import contextvars

    from tools.dashboard import api_auth, attention_routes
    from tools.dashboard import link_approval_central as links
    from tools.dashboard import session_control_client as scc
    from tools.dashboard.approval_kind_registry import build_production_registry
    from tools.dashboard.approval_service import (
        ApprovalService, HumanApprovalActor, InMemoryApprovalStore,
    )
    from tools.dashboard.tests.parity_sim import SJC_PUB
    from tools.dashboard.tests.test_link_approval_central import (
        REQUEST, MemoryJournal, _central_body, _planner,
    )

    root = "c" * 64
    sim = ParitySim(test_app, monkeypatch).install()
    there = contextvars.ContextVar("on_sjc", default=False)
    crossing = scc.request_streamed

    async def at_sjc(*args, **kwargs):
        token = there.set(True)
        try:
            return await crossing(*args, **kwargs)
        finally:
            there.reset(token)

    monkeypatch.setattr(scc, "request_streamed", at_sjc)
    destination = lambda: ("S" if there.get() else "H") * 43  # noqa: E731
    registry = build_production_registry(runtimes={kind: links.build_approval_runtime(
        kind, destination_resolver=destination, machine_label=lambda: "SJC",
        machine_pub=lambda: SJC_PUB, planner=_planner) for kind in links.KINDS})
    approvals = ApprovalService(registry=registry, store=InMemoryApprovalStore(),
                                personal_root_resolver=lambda: root,
                                session_label_resolver=lambda s: s)
    MemoryJournal.rows = {}
    ran_on = []

    def verify(op, request, staged, body, *, not_before):
        return {"approved": True, **body}, "persona-pub"

    async def execute(key, entry, decision, persona, journal=MemoryJournal):
        ran_on.append("SJC" if there.get() else "Home")
        execution = {"ok": True, "url": "https://relay.test/l/abc"}
        journal.put(key, {**entry, "state": "done", "execution": execution})
        return execution

    desk = links.LinkApprovalDesk(approvals=approvals, destination_resolver=destination,
                                  journal=MemoryJournal, verify=verify, execute=execute,
                                  signing_view=lambda request, staged: {"registry_request": staged})
    previous = attention_routes.configure_runtime(attention_routes.AttentionRouteRuntime(
        approvals=approvals, hub=attention_routes.PrivateAttentionHub(),
        inbox_texts={kind: links.inbox_text for kind in links.KINDS},
        operator_result_projectors={kind: desk.operator_result for kind in links.KINDS},
        link_operation_desk=desk))
    monkeypatch.setattr(attention_routes, "resolve_human_approval_actor",
                        lambda request: HumanApprovalActor._verified(root))
    token = there.set(True)          # the session on SJC asks
    try:
        rid = approvals.create_from_principal(
            "link_publish", api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION,
                                                  subject=SESSION, org="acme"),
            _central_body(REQUEST)).approval_id
    finally:
        there.reset(token)
    origin = {"origin": "https://localhost"}

    async def go():
        out = {"item": await sim.call("GET", f"/api/attention/items/{rid}", "local")}
        before = len(sim.calls)
        out["bootstrap"] = await sim.call(
            "GET", f"/api/attention/items/{rid}/link-operation-bootstrap", "local")
        out["bootstrap_crossed"] = len(sim.calls) - before
        before = len(sim.calls)
        out["grant"] = await sim.call(
            "POST", f"/api/attention/items/{rid}/approval-decision", "local",
            body={"outcome": "granted", "decision": {}}, headers=origin)
        out["grant_crossed"] = len(sim.calls) - before
        before = len(sim.calls)
        out["operate"] = await sim.call(
            "POST", f"/api/attention/items/{rid}/link-operation", "local",
            body={"envelope": {"signed": "x"}}, headers=origin)
        out["operate_crossed"] = len(sim.calls) - before
        return out

    try:
        got = asyncio.run(go())
    finally:
        attention_routes.configure_runtime(previous)
    assert got["item"].json["review"]["application_result"]["state"] == "pending", got["item"]
    assert got["bootstrap"].status == 200 and got["bootstrap_crossed"] == 1, got["bootstrap"]
    assert got["grant"].status == 200 and got["grant_crossed"] == 0, got["grant"]
    assert got["operate"].status == 200, got["operate"]
    assert got["operate"].json["execution"]["ok"] is True
    assert got["operate_crossed"] == 1
    assert ran_on == ["SJC"], "the operation runs once, where the request was received"


def test_only_the_operator_here_may_send_a_decision_there(test_app, monkeypatch):
    """Review of 830dc0efd: the decision is forwarded before its handler, so
    the operator's same-origin mutation guard runs on THIS machine first. A
    host-terminal agent (global authority, not the operator's browser) is
    refused here, and nothing reaches the other machine."""
    import time

    from tools.dashboard import api_auth
    from tools.dashboard.dao import approval_requests

    sim = ParitySim(test_app, monkeypatch).install()
    approval_requests.init_db()
    rid = approval_requests.create(kind="commit_sign", session=SESSION,
                                   created_at=time.time(), request={"repo": "autonomy"})
    agent = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.LOCAL_SESSION, subject="host-x")
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: agent)

    async def go():
        before = len(sim.calls)
        got = await sim.call("POST", f"/api/approvals/{rid}/decision?{{m}}", "remote",
                             body={"signature": "x"}, headers={"origin": "https://localhost"})
        return got, sim.calls[before:]

    got, crossed = asyncio.run(go())
    assert got.status == 403 and "operator authority required" in got.body.decode(), got
    assert crossed == [], "refused before anything was forwarded"


# ── Dropbox: a screenshot reaches whichever machine it was sent to ───────


def _two_dropboxes(sim: ParitySim, monkeypatch, tmp_path: Path):
    """Home and SJC each keep their own dropbox directory: a call that
    crossed to SJC (the loopback) reads SJC's. Returns ``on_sjc(fn)``, which
    runs *fn* as SJC would (to store an item there)."""
    import contextvars

    from tools.dashboard import api_auth, dropbox_routes, remote_api
    from tools.dashboard import session_control_client as scc

    there = contextvars.ContextVar("on_sjc", default=False)
    roots = {False: tmp_path / "home-dropbox", True: tmp_path / "sjc-dropbox"}
    monkeypatch.setattr(dropbox_routes, "_root", lambda: roots[there.get()])
    crossing = scc.request_streamed

    async def at_sjc(*args, **kwargs):
        token = there.set(True)
        try:
            return await crossing(*args, **kwargs)
        finally:
            there.reset(token)

    monkeypatch.setattr(scc, "request_streamed", at_sjc)
    # The reader is an agent session on Home; a crossed call is SJC's
    # dashboard answering Home as a fleet machine.
    real = api_auth.principal_from_request
    agent = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.LOCAL_SESSION, subject="auto-x")
    monkeypatch.setattr(api_auth, "principal_from_request",
                        lambda r: real(r) if r.scope.get(remote_api.SCOPE_KEY) else agent)

    def on_sjc(fn):
        token = there.set(True)
        try:
            return fn()
        finally:
            there.reset(token)

    return on_sjc


def test_a_dropbox_screenshot_is_read_from_another_machine(test_app, monkeypatch, tmp_path):
    """Operator, 2026-10-06: a screenshot sent to the dropbox on one machine
    could not be read by a session on another (graph dropbox list was empty
    on SJC). Each dashboard now lists every fleet machine's items and
    fetches an item from the machine that has it, bytes and receipt intact."""
    import hashlib

    from tools.dashboard import dropbox_routes

    sim = ParitySim(test_app, monkeypatch).install()
    on_sjc = _two_dropboxes(sim, monkeypatch, tmp_path)
    shot = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 64
    there = on_sjc(lambda: dropbox_routes.store_object(
        shot, content_type="image/png", original_filename="iphone-screenshot.png"))
    here = dropbox_routes.store_object(b"\x89PNG\r\n\x1a\nhome", content_type="image/png",
                                       original_filename="home.png")

    async def go():
        before = len(sim.calls)
        listed = await sim.call("GET", "/api/dropbox?limit=5", "local")
        full = await sim.call("GET", f"/api/dropbox/{there['id']}", "local")
        prefix = await sim.call("GET", f"/api/dropbox/{there['id'][:8]}", "local")
        own = await sim.call("GET", f"/api/dropbox/{here['id']}", "local")
        return listed, full, prefix, own, sim.calls[before:]

    listed, full, prefix, own, crossed = asyncio.run(go())
    assert listed.status == 200, listed
    rows = {row["id"]: row for row in listed.json["items"]}
    assert rows[there["id"]]["machine"] == "SJC" and rows[here["id"]]["machine"] == "Home", rows
    assert rows[there["id"]]["sha256"] == there["sha256"]
    assert listed.json["unreachable"] == []
    for got in (full, prefix):
        assert got.status == 200, got
        assert got.body == shot
        assert hashlib.sha256(got.body).hexdigest() == got.headers["x-autonomy-sha256"]
        assert got.headers["x-autonomy-dropbox-id"] == there["id"]
        assert got.headers["content-type"].startswith("image/png")
        assert "iphone-screenshot.png" in got.headers["content-disposition"]
    assert own.status == 200 and own.body.endswith(b"home")
    # One read per machine asked; SJC answers from its own store and never
    # asks on (it would ask Home, and Home it).
    assert [c[3] for c in crossed] == ["/api/dropbox", f"/api/dropbox/{there['id']}",
                                       f"/api/dropbox/{there['id'][:8]}"], crossed


def test_an_unreachable_machine_is_named_not_hidden(test_app, monkeypatch, tmp_path):
    from tools.dashboard import dropbox_routes
    from tools.dashboard.tests import remote_loopback

    sim = ParitySim(test_app, monkeypatch).install()
    _two_dropboxes(sim, monkeypatch, tmp_path)
    here = dropbox_routes.store_object(b"\x89PNG\r\n\x1a\nhome", content_type="image/png",
                                       original_filename=None)
    remote_loopback.refusing(monkeypatch, {"v": 1, "ok": False, "refusal": "machine-unreachable",
                                           "at": "local"})

    async def go():
        return (await sim.call("GET", "/api/dropbox", "local"),
                await sim.call("GET", "/api/dropbox/" + "f" * 32, "local"))

    listed, missing = asyncio.run(go())
    assert [row["id"] for row in listed.json["items"]] == [here["id"]]
    assert listed.json["unreachable"] == ["SJC"]
    assert missing.status == 404


def test_only_a_session_reads_the_fleet_dropbox(test_app, monkeypatch, tmp_path):
    """A caller that may not read this machine's dropbox reads no other
    machine's either: refused here, before anything crosses."""
    from tools.dashboard import api_auth

    sim = ParitySim(test_app, monkeypatch).install()
    _two_dropboxes(sim, monkeypatch, tmp_path)
    nobody = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.COMPATIBILITY)
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: nobody)

    async def go():
        before = len(sim.calls)
        got = (await sim.call("GET", "/api/dropbox", "local"),
               await sim.call("GET", "/api/dropbox/" + "f" * 32, "local"))
        return got, sim.calls[before:]

    (listed, fetched), crossed = asyncio.run(go())
    assert listed.status == 401 and fetched.status == 401
    assert crossed == []


# ── Design Studio: a design lives where its session made it ──────────────


def test_a_design_reads_the_same_from_another_machine(test_app, monkeypatch):
    """The design page loads here and reads its data from the design's
    machine (?machine= -> _machine=, @remote): the revision with its HTML
    variants, and the design's revision list."""
    sim = ParitySim(test_app, monkeypatch).install()

    async def go():
        made = await sim.call("POST", "/api/design", "local", body={
            "title": "Parity design", "description": "made on SJC",
            "variants": [{"id": "main", "html": "<section><h1>parity</h1></section>"}],
            "creator_session_id": SESSION})
        assert made.status == 201, made
        rev = made.json["id"]
        full = await sim.both("GET", f"/api/design/{rev}/full?{{m}}")
        series = await sim.both("GET", f"/api/design-studio/designs/{rev}?{{m}}")
        return full, series

    (lf, rf), (ls, rs) = asyncio.run(go())
    assert lf.status == 200 and "parity" in lf.body.decode()
    assert sim.differences(lf, rf) == []
    assert ls.status == 200 and rs.crossed
    assert sim.differences(ls, rs) == []


# ── live events: the lights, overlays and tiles that arrive by themselves ──


@dataclass(frozen=True)
class EventRow:
    feature: str
    topic: str
    #: The event as SJC publishes it about the session (``{s}`` -> name,
    #: ``{u}`` -> its uuid); None means "the session's real registry row".
    data: object = None
    gap: str | None = None
    #: Fields that name where the event came from on this row only.
    location: frozenset = frozenset()
    #: The event is the far machine's state from before this machine
    #: subscribed (the viewer's dashboard restarted since).
    cached: bool = False


EVENT_ROWS = [
    EventRow("status light, activity, attention, todos (registry row)",
             "session:registry"),
    # Operator, 2026-10-04: every SJC session sorted to the bottom of Home's
    # list. A Home restart resubscribes, and SJC forwards no snapshot.
    EventRow("session row after the viewer's dashboard restarts (sort, lights)",
             "session:registry", cached=True),
    EventRow("transcript: live entries", "session:messages",
             {"session_id": "{s}", "entries": [{"type": "assistant_text", "content": "live"}]}),
    EventRow("turn correction overlay (graph turn-correction)", "session:turn_corrections",
             {"session_id": "{s}", "session_uuid": "{u}",
              "correction": {"target_message_id": "m1", "status": "pending"}}),
    # A real share: `graph share` stores a row under a generated uuid key (the
    # schema enforces it), and the change event names only that key. An
    # earlier version of this row used a made-up "<name>:<id>" key and passed
    # while the operator saw no tile (auto-1003-222821, 2026-10-04).
    EventRow("share tile appears (graph share)", "setting.changed", "SHARE",
             location=frozenset({"session"})),
    EventRow("Design Studio / mission button appears", "session-contributions",
             {"session_id": "{s}"}),
    EventRow("pending approval button", "approval:pending",
             {"id": "ap-1", "kind": "dashboard-access", "session": "{s}"}),
    # Operator, 2026-10-08: a Home viewer of an SJC session kept the approval
    # button after the decision, and never lit the changed-code indicator.
    EventRow("approval button clears on decision", "approval:decided",
             {"id": "ap-1", "kind": "dashboard-access", "session": "{s}"}),
    # One list per machine, republished on Home as session:remote-worktrees.
    EventRow("changed-code indicator (worktree rows)", "worktrees",
             [{"session_name": "{s}", "repo_name": "repo", "is_dirty": True,
               "dirty_count": 2, "commits_ahead": 1}]),
    # Per-session CPU/RAM/disk on cards (auto-1003-225404): one map per
    # machine, republished on Home as session:remote-resources.
    EventRow("card CPU, RAM and disk", "resources",
             {"{s}": {"sampled_at": 1791079000.0, "cpu_pct": 42.5, "mem_bytes": 123456789,
                      "disk_bytes": 1000}}),
    # Last: it ends the session. Its event is the monitor's real terminal card.
    # `id` is location-specific by design: the remote store ends a card by an
    # id carrying @machine (auto-1004-001157, 2026-10-04); tmux_session is
    # what must match.
    EventRow("session ended", "session:ended", "TERMINAL", location=frozenset({"id"})),
]


def _fill(value, name: str, uuid: str):
    import json

    return json.loads(json.dumps(value).replace("{s}", name).replace("{u}", uuid))


async def _event_board(sim: ParitySim) -> list[dict]:
    from tools.dashboard.session_monitor import SessionMonitor
    from tools.dashboard.tests.parity_sim import EventLeg

    registry = SessionMonitor().get_registry()
    row = next(r for r in registry if SESSION in (r.get("tmux_session"), r.get("session_id")))
    uuid = f"uuid-{SESSION}"
    out = []
    for erow in EVENT_ROWS:
        if erow.data == "SHARE":
            data = _share_event()
        elif erow.data == "TERMINAL":
            from tools.dashboard.dao import dashboard_db

            dashboard_db.mark_dead(SESSION)
            data = SessionMonitor().terminal_session_payload(SESSION)
        else:
            data = [row] if erow.data is None else _fill(erow.data, SESSION, uuid)
        got = await EventLeg().cross(erow.topic, data, cached=erow.cached)
        if erow.topic == "session:registry":
            # A Home viewer reads remote rows from session:remote-rows.
            remote = [d["rows"] for t, d in got if t == "session:remote-rows"]
            remote = remote[0] if remote else None
        elif erow.topic == "resources":
            # A Home card reads another machine's map from session:remote-resources.
            remote = next((d["sessions"] for t, d in got
                           if t == "session:remote-resources"), None)
        elif erow.topic == "worktrees":
            # A Home viewer reads another machine's rows from session:remote-worktrees.
            remote = next((rows for t, d in got if t == "session:remote-worktrees"
                           for rows in d["machines"].values()), None)
        else:
            remote = next((d for t, d in got if t == erow.topic), None)
        if remote is None:
            diffs = [f"never reached Home (Home saw {[t for t, _ in got] or 'nothing'})"]
        else:
            diffs = list(_diff_events(sim, data, remote, erow.location))
        out.append({"row": erow, "green": not diffs, "diffs": diffs})
    return out


def _share_event() -> dict:
    """What `graph share` stores and emits: a share row under a generated
    key, and the setting.changed event naming that key (server
    api_session_share -> the Settings change hook)."""
    import importlib
    import uuid as _uuid

    from tools.dashboard import session_upload_settings
    from tools.graph import ops as graph_ops

    try:
        importlib.reload(session_upload_settings)
    except TypeError:
        pass
    key = str(_uuid.uuid4())
    graph_ops.add_setting(
        "dashboard.session.upload", 1, key,
        {"target_session": SESSION, "rel_path": ".attachments/x/poc.html",
         "filename": "poc.html", "mime": "text/html", "size": 7038,
         "timestamp": "2026-10-04T20:50:00Z", "alt": "", "caption": ""},
        org="machine", state="raw")
    return {"set_id": "dashboard.session.upload", "schema_revision": 1, "key": key,
            "org": "machine", "publication_state": "raw", "deprecated": False,
            "operation": "add"}


def _diff_events(sim, local, remote, location=frozenset()):
    from tools.dashboard.tests.parity_sim import _diff

    a, b = sim.normalize(local), sim.normalize(remote)
    if location and isinstance(a, dict) and isinstance(b, dict):
        a = {k: v for k, v in a.items() if k not in location}
        b = {k: v for k, v in b.items() if k not in location}
    return _diff(a, b)


def test_live_event_parity_board(test_app, monkeypatch):
    sim = ParitySim(test_app, monkeypatch).install()
    board = asyncio.run(_event_board(sim))
    lines = ["| | live event | topic | gap / differences |", "|---|---|---|---|"]
    for r in board:
        why = r["row"].gap or ""
        if r["diffs"]:
            why = (why + ": " if why else "") + "; ".join(r["diffs"][:4])
        lines.append(f"| {'🟢' if r['green'] else '🔴'} | {r['row'].feature} | "
                     f"`{r['row'].topic}` | {why.replace('|', '/')} |")
    lines.append(f"\n**{sum(r['green'] for r in board)}/{len(board)} live events at parity.**")
    report = "\n".join(lines)
    Path(os.environ.get("PARITY_EVENTS_REPORT") or "/tmp/parity-events.md").write_text(report + "\n")
    problems = [f"REGRESSED {r['row'].feature}: {r['diffs']}"
                for r in board if not r["green"] and not r["row"].gap]
    problems += [f"NOW AT PARITY, delete its gap= ({r['row'].gap}): {r['row'].feature}"
                 for r in board if r["green"] and r["row"].gap]
    assert not problems, "\n".join(problems) + "\n\n" + report


# ── the viewer cannot grow an uncovered call ──────────────────────────────

STATIC = Path(__file__).resolve().parents[1] / "static" / "js" / "pages"
#: The session viewer and the session cards (list and board).
VIEWER_FILES = [STATIC / "session-viewer.js", STATIC / "sessions.js", STATIC / "sessions-board.js"]
VIEWER = VIEWER_FILES[0]
#: Session-addressed calls the viewer or a card makes that the board does not
#: cover yet, each with why. Shrink this list; never grow it without a reason.
UNCOVERED = {
    "/resume": "card resume pill: Recent rows resume by source id (/api/session/resume)",
    "/dispatch-nag": "card dispatch-nag toggle: not @remote yet",
    "/retry": "setup-failed Retry: not @remote yet (punch-list 6)",
    "/group": "session board group move: membership is a fleet-wide setting; whether a "
              "remote session is keyed name or name@machine is undecided",
}


def test_every_viewer_call_has_a_row():
    """Every session-addressed call in the viewer or a card (/api/session/,
    /api/terminal/, /api/resources/ + the session + a suffix) has a row."""
    found = set()
    for path in VIEWER_FILES:
        found |= set(re.findall(
            r"'/api/(session|terminal|resources)/'\s*\+[^;]*?\+\s*'(/[a-z-]+)",
            path.read_text()))
    covered = {re.sub(r"\{[^}]+\}", "", r.template.split("?")[0]).rstrip("/")
               for r in ROWS}
    missing = sorted(f"/api/{prefix}/<s>{suffix}" for prefix, suffix in found
                     if not any(c.startswith(f"/api/{prefix}/") and
                                (c.endswith(suffix) or f"{suffix}/" in c + "/")
                                for c in covered)
                     and suffix not in UNCOVERED)
    assert not missing, f"viewer or card calls with no parity row: {missing}"
