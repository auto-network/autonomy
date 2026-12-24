"""A task of an organization with a tracker of its own: read there, closed
there, never started twice, and never in Autonomy's own code by mistake."""
import json
import subprocess
import time
from types import SimpleNamespace

import pytest

from agents import compose, finished_tasks
from agents import dispatcher as disp

PLATFORM = "git@github.com:auto-network/autonomy.git"


@pytest.fixture
def trackers(tmp_path, monkeypatch):
    """Two organizations' trackers, one name with a hyphen, and the shared one."""
    dirs = {org: tmp_path / ".beads/orgs" / org for org in ("tool", "tool-library", "shed")}
    monkeypatch.setattr(disp, "DATA_ROOT", tmp_path)
    monkeypatch.setattr(finished_tasks, "PATH", tmp_path / "dispatch-finished.json")
    monkeypatch.setattr(finished_tasks, "_here", {})
    monkeypatch.setattr(finished_tasks, "_unwritten", False)
    disp._bead_prefix_cache.update({"at": time.time() + 3600, "map": dirs})
    yield dirs
    disp._bead_prefix_cache.update({"at": 0.0, "map": {}})


@pytest.mark.parametrize("args,org", [
    (["close", "tool-library-18h", "--reason", "x"], "tool-library"), (["show", "tool-18h"], "tool"), (["update", "shed-1.2", "-s", "open"], "shed"),
    (["show", "auto-18h"], None), (["show", "auto-1", "shed-2"], None), (["set-state", "tool-library-9", "readiness=blocked"], "tool-library"),
    (["show", "tool-"], None), (["query", "status=open"], None)])
def test_an_id_leads_to_its_own_tracker(trackers, args, org):
    assert disp._beads_dir_for_args(args) == trackers.get(org)


class Tracker:
    """bd, with the beads it holds; *deaf*: every change fails."""

    def __init__(self, monkeypatch):
        self.beads, self.deaf, self.calls = {}, False, []
        monkeypatch.setattr(disp, "run_bd", self.run)
        monkeypatch.setattr(disp, "_retry_bd", lambda args, **k: self.run(args, check=True))

    def run(self, args, timeout=15, check=False, beads_dir=None):
        self.calls.append(args)
        if args[0] == "show":
            return json.dumps([self.beads[args[1]]]) if args[1] in self.beads and not self.deaf else ""
        if self.deaf:
            if check:
                raise disp.BdCommandError(args, 1, "not found")
            return ""
        bead = self.beads[args[1]]
        if args[0] == "close":
            bead["status"] = "closed"
        if "--remove-label" in args or args[0] == "set-state":
            bead["labels"] = [l for l in bead["labels"] if l != "readiness:approved"]
        return ""

    def ready(self):
        return [b for b in self.beads.values() if b["status"] == "open" and "readiness:approved" in b["labels"]]


@pytest.fixture
def tracker(trackers, monkeypatch):
    t = Tracker(monkeypatch)
    t.beads["shed-1"] = {"id": "shed-1", "status": "open", "labels": ["readiness:approved"]}
    return t


def _round(tracker):
    return [b["id"] for b in finished_tasks.without_finished(tracker.ready(), still_waits=disp._still_waits, tell_again=disp._tell_again)]


@pytest.mark.parametrize("status", ["DONE", "BLOCKED", disp.AWAITING_LANDING, "NOT_STARTED"])
def test_a_task_that_ended_is_never_started_again_by_itself(tracker, monkeypatch, status):
    now = [1000.0]
    monkeypatch.setattr(finished_tasks.time, "time", lambda: now[0])
    assert _round(tracker) == ["shed-1"]
    tracker.deaf = True                                      # the tracker can't be told
    if status == "NOT_STARTED":
        finished_tasks.hold("shed-1", status, "why")
    else:
        disp.release_bead("shed-1", status, "why")
    for _ in range(5):                                       # round after round, and after a restart: the file says it
        now[0] += 400
        finished_tasks._here.clear()
        assert _round(tracker) == []
    tracker.deaf, asked = False, len(tracker.calls)
    assert _round(tracker) == [] and len(tracker.calls) == asked      # one that is away costs no round its time
    now[0] += 400
    assert _round(tracker) == [] and tracker.ready() == []    # told again, and it took it
    now[0] += 400
    assert _round(tracker) == [] and finished_tasks.held() == {}
    tracker.beads["shed-1"].update(status="open", labels=["readiness:approved"])
    assert _round(tracker) == ["shed-1"]                      # a person asked for it anew


def test_a_failed_task_goes_on_being_tried(tracker):
    disp.release_bead("shed-1", "FAILED", "x")
    assert _round(tracker) == ["shed-1"]


def test_nothing_is_started_while_it_cannot_be_known_what_ended(trackers):
    finished_tasks.PATH.write_text("{")
    with pytest.raises(ValueError):
        finished_tasks.without_finished([{"id": "shed-1"}], still_waits=lambda _b: True, tell_again=lambda *a: None)
    finished_tasks.hold("shed-2", "DONE", "x")
    assert finished_tasks.PATH.read_text() == "{"


def test_a_full_disk_costs_no_second_run(tracker, monkeypatch):
    tracker.beads["shed-2"] = {"id": "shed-2", "status": "open", "labels": ["readiness:approved"]}
    tracker.deaf = True
    full = [True]
    write = finished_tasks.Path.write_text

    def write_text(self, *a, **k):
        if full[0] and self.name.startswith("dispatch-finished"):
            raise OSError(28, "No space left on device")
        return write(self, *a, **k)
    monkeypatch.setattr(finished_tasks.Path, "write_text", write_text)
    disp.release_bead("shed-1", "DONE", "x")
    for _ in range(2):
        with pytest.raises(OSError):                         # the dispatcher starts nothing then
            _round(tracker)
    full[0] = False
    assert _round(tracker) == ["shed-2"]                     # room again: only the other one
    finished_tasks._here.clear()
    assert "shed-1" in finished_tasks.held()


def _workspace(org, *urls, id="w", audience=None):
    return SimpleNamespace(id=id, graph_project=org, audience=audience, repos=[SimpleNamespace(url=u) for u in urls])


@pytest.mark.parametrize("bead,project,runs", [
    ({"_tracker_org": "shed"}, ("shed", "/data/workspace-repos/shed/notes"), False),
    ({"_tracker_org": "shed"}, ("shed", "https://github.com/shed/tools.git"), False),
    ({"_tracker_org": "shed"}, ("shed",), False), ({"_tracker_org": "shed"}, None, False),
    ({"labels": ["org:shed"]}, None, False),                 # the shared tracker changes nothing
    ({"_tracker_org": "autonomy"}, ("autonomy", PLATFORM), True), ({"_tracker_org": "autonomy"}, ("autonomy",), True),
    ({"_tracker_org": "autonomy"}, ("autonomy", "https://github.com/auto-network/website.git"), False),
    ({"labels": ["org:autonomy"]}, None, True), ({"labels": ["dashboard"]}, None, True), ({}, None, True)])
@pytest.mark.parametrize("remote", ["https://github.com/auto-network/autonomy.git", "git@github-autonomy:auto-network/autonomy.git", "https://example.org/mirror.git", None])
def test_only_a_task_that_belongs_there_works_in_autonomys_own_code(tmp_path, monkeypatch, bead, project, runs, remote):
    """A Compose node's checkout may have no remote."""
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    if remote:
        subprocess.run(["git", "remote", "add", "origin", remote], cwd=tmp_path, check=True)
    monkeypatch.setattr(disp, "REPO_ROOT", tmp_path)
    everywhere = {"a": _workspace("autonomy", PLATFORM, id="a"), "s": _workspace("shed", "/data/workspace-repos/shed/notes", id="s"),
                  "p": _workspace("shed", PLATFORM, id="p", audience="group")}
    monkeypatch.setattr(disp, "load_workspaces", lambda: everywhere)
    org = bead.get("_tracker_org") or disp.bead_org(bead.get("labels")) or "personal"
    assert disp.may_change_the_platform(bead, _workspace(*project) if project else None, org) is runs


def test_one_that_is_fenced_off_waits_says_so_once_and_takes_nobodys_turn(tracker, monkeypatch, tmp_path):
    monkeypatch.setattr(disp, "FENCE_WAITS_PATH", tmp_path / "fence.json")
    monkeypatch.setattr(disp, "load_workspaces", dict)
    fenced = ["shed-1"]
    monkeypatch.setattr(disp, "may_change_the_platform", lambda bead, *_a: bead["id"] not in fenced)
    beads = [{"id": "shed-1", "_tracker_org": "shed"}, {"id": "auto-2"}]
    disp._without_fenced(beads, dry_run=True)
    assert not [c for c in tracker.calls if "--append-notes" in c]
    real = disp._waits
    monkeypatch.setattr(disp, "_waits", lambda *a, **k: real(*a, **k, now=at))
    for at in (0.0, 60.0, 90000.0):                          # nobody looked for a day: all places were taken
        assert [b["id"] for b in disp._without_fenced(beads)] == ["auto-2"]
    monkeypatch.setattr(disp, "_waits", real)
    said = [c for c in tracker.calls if "--append-notes" in c]
    assert len(said) == 1 and "its own code" in said[0][-1] and tracker.ready() != []      # still approved
    fenced.clear()                                           # somebody changed a workspace
    assert [b["id"] for b in disp._without_fenced(beads)] == ["shed-1", "auto-2"]
    fenced.append("shed-1")
    disp._without_fenced(beads)
    assert len([c for c in tracker.calls if "--append-notes" in c]) == 2


def test_one_whose_text_cannot_be_read_is_not_started(monkeypatch):
    from tools.dashboard.dao import beads
    asked, failed = [], []
    monkeypatch.setattr(disp, "record_launch_failure", lambda bead, why: failed.append((bead, why)))
    monkeypatch.setattr(beads, "get_bead", lambda bead, org=None: asked.append((bead, org)) or ({"id": bead} if org == "tool-library" else None))
    assert disp._text_is_there({"id": "tool-library-1", "_tracker": "tool-library"}) and not failed
    assert not disp._text_is_there({"id": "tool-library-1", "_tracker": None}) and "can't be read right now" in failed[0][1]
    monkeypatch.setattr(beads, "get_bead", lambda *a, **k: (_ for _ in ()).throw(ConnectionError("away")))
    assert not disp._text_is_there({"id": "tool-library-1", "_tracker": "tool-library"})
    assert asked[0] == ("tool-library-1", "tool-library")


def test_the_prompt_has_the_tasks_own_text_and_its_organizations_notes(tmp_path, monkeypatch):
    from tools.dashboard.dao import beads
    from tools.graph import db as graph_db
    from tools.graph import primer
    task = {"id": "tool-library-1", "title": "Mend the drill", "description": "The red one.", "labels": None}
    monkeypatch.setattr(beads, "get_bead", lambda bead, org=None: task if org == "tool-library" else None)
    asked, notes = {}, SimpleNamespace(close=lambda: asked.update(closed=True))
    monkeypatch.setattr(graph_db, "resolve_caller_db_path", lambda org=None: asked.update(org=org) or tmp_path / "x.db")
    monkeypatch.setattr(graph_db, "GraphDB", lambda _path: notes)

    def collect(bead, **how):
        asked.update(how)
        found = primer._get_bead(bead, how["tracker"])
        return {"bead_id": bead, "bead": {"priority": 1, "status": "open", "acceptance_criteria": "", "design": "", "comments": [], "notes": "", **found}, "provenance": [], "related_notes": [], "pitfalls": [],
                "related_beads": [], "merge_retry": None}
    monkeypatch.setattr(primer, "collect_primer_data", collect)
    said = compose.compose_prompt("tool-library-1", tracker="tool-library", org="tool-library")
    assert "The red one." in said and asked["org"] == "tool-library" and asked["db"] is notes and asked["closed"]
    assert asked["include_related_beads"] is False            # those are looked for in the shared tracker
    with pytest.raises(compose.NoText):
        compose.compose_prompt("tool-library-1")


@pytest.fixture
def three(tmp_path, monkeypatch):
    """The shared tracker, one that uses the shared database, and two of their own."""
    monkeypatch.setattr(disp, "DATA_ROOT", tmp_path)

    def says(org, text):
        place = tmp_path / ".beads" / ("orgs/" + org if org else "")
        place.mkdir(parents=True, exist_ok=True)
        (place / "metadata.json").write_text(text)
    for org, database in ((None, "auto"), ("autonomy", "auto"), ("shed", "shed"), ("garden", "garden")):
        says(org, json.dumps({"dolt_database": database}))
    asked = []

    prefixes = {"autonomy": "auto", None: "auto"}

    def run_bd(args, beads_dir=None, **_k):
        name = beads_dir.name if beads_dir else None
        prefix = prefixes.get(name, name)
        if args[0] == "config":
            return prefix
        asked.append(name)
        return json.dumps([{"id": f"{prefix}-1", "labels": ["readiness:approved", "org:garden"]}])
    monkeypatch.setattr(disp, "run_bd", run_bd)
    disp._bead_prefix_cache.update({"at": 0.0, "map": {}})
    yield SimpleNamespace(says=says, asked=asked, prefixes=prefixes)
    disp._bead_prefix_cache.update({"at": 0.0, "map": {}})


def _whose():
    return {b["id"]: disp.dispatch_org_for_bead(b) for b in disp.get_ready_beads()}


def test_a_task_is_of_the_organization_whose_tracker_it_is_in_whatever_its_label_says(three):
    assert _whose() == {"garden-1": "garden", "shed-1": "shed", "auto-1": "personal"} and three.asked == ["garden", "shed", None]


@pytest.mark.parametrize("says", ['{"Dolt_Database": "shed"}', "{", "[]", '{"dolt_database": ""}', '{"dolt_database": "garden"}', '{"dolt_database": "auto"}'])
def test_a_tracker_that_does_not_say_whose_it_is_gives_no_task(three, says):
    """Its organization writes that file."""
    three.says("shed", says)
    found = _whose()
    assert "shed-1" not in found and set(found.values()) <= {"garden", "personal"}


def test_the_shared_tracker_goes_by_the_label_only_for_one_without_its_own(three):
    of = lambda *labels: disp.dispatch_org_for_bead({"id": "auto-1", "labels": list(labels), "_tracker_org": None})
    assert (of("org:autonomy"), of("org:new"), of("org:shed"), of()) == ("autonomy", "new", "personal", "personal")
    three.says("garden", '{"dolt_database": "shed"}')        # another one can't take that away
    assert of("org:shed") == "personal"


def test_a_workspace_made_meanwhile_counts_in_the_next_round(trackers, monkeypatch):
    """The dispatcher runs for weeks, and nobody tells it of a changed setting."""
    from agents import workspace_settings
    made = {}
    monkeypatch.setattr(workspace_settings, "_load_workspaces_uncached", lambda: (dict(made), True))
    monkeypatch.setattr(disp, "poll_and_collect", lambda _r: None)
    monkeypatch.setattr(disp, "poll_and_collect_librarians", lambda _r: None)
    monkeypatch.setattr(disp, "poll_and_collect_agentic", lambda: None)
    monkeypatch.setattr(disp, "db_is_paused", lambda: False)
    monkeypatch.setattr(disp, "is_label_paused", lambda _l: False)
    monkeypatch.setattr(disp, "get_paused_labels", set)
    monkeypatch.setattr(disp, "get_claimed_beads", set)
    monkeypatch.setattr(disp, "launch_backoff_active", lambda _b: False)
    monkeypatch.setattr(disp, "_is_dashboard_dispatch_paused", lambda: False)
    monkeypatch.setattr(disp.tasks_rest, "resting", lambda: False)
    monkeypatch.setattr(disp, "get_ready_beads", lambda _l: [{"id": "shed-1", "labels": ["org:shed"], "_tracker_org": "shed"}])
    monkeypatch.setattr(disp, "get_consecutive_failures", lambda _b: (0, 0))
    seen = []
    monkeypatch.setattr(disp, "_fenced", lambda _b: None)
    monkeypatch.setattr(disp, "FENCE_WAITS_PATH", finished_tasks.PATH.with_name("fence.json"))
    monkeypatch.setattr(disp, "project_for_bead", lambda _b: seen.append(sorted(disp.load_workspaces())) or None)
    config = disp.DispatcherConfig(dry_run=True)
    disp.dispatch_cycle(config, [], [])
    made["shed"] = _workspace("shed")
    disp.dispatch_cycle(config, [], [])
    workspace_settings.invalidate_caches()
    assert seen == [[], ["shed"]]


@pytest.mark.parametrize("prefix,left", [
    ("garden", {"garden-1", "auto-1"}),                      # another one's name
    ("auto", {"garden-1", "auto-1"}),                        # the shared tracker's
    ("shed-tools", {"garden-1", "auto-1", "shed-tools-1"})])
def test_an_organization_that_takes_anothers_prefix_takes_nothing_with_it(three, prefix, left):
    three.prefixes["shed"] = prefix
    found = {b["id"]: b for b in disp.get_ready_beads()}
    assert set(found) == left
    assert found["garden-1"]["_tracker_org"] == "garden" and found["auto-1"]["_tracker_org"] is None
    for bead in found:                                       # closed where it came from
        home = disp._beads_dir_for_args(["close", bead])
        assert (home.name if home else None) == {"garden-1": "garden", "auto-1": "autonomy", "shed-tools-1": "shed"}[bead]


def test_an_id_that_is_another_ones_is_no_task(three, monkeypatch):
    """The same id in two trackers: folders, files and what has ended go by it."""
    real = disp.run_bd
    monkeypatch.setattr(disp, "run_bd", lambda args, beads_dir=None, **k: real(args, beads_dir=beads_dir) if args[0] == "config" else json.dumps(
        [{"id": "garden-1"}, {"id": "shed-2"}] if beads_dir and beads_dir.name == "shed" else [{"id": "garden-1", "title": "mine"}]
        if beads_dir and beads_dir.name == "garden" else [{"id": "shed-3"}, {"id": "auto-2"}]))
    assert {(b["id"], b.get("title")) for b in disp.get_ready_beads()} == {("garden-1", "mine"), ("shed-2", None), ("auto-2", None)}
