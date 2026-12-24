"""What the operator asked for, and where each stands (OD-132)."""
import subprocess
from types import SimpleNamespace

import pytest

from tools.dashboard import server  # noqa: F401  (server first: its import resets the process's signer)
from tools.dashboard.plugins.summary import asked, asks, runtime
from tools.dashboard.plugins.summary.entrypoints import cli
from tools.dashboard.plugins.summary.tests.test_say import A, p  # noqa: F401  (the page over in-memory stores)

WORDS = "I would like a button to add a photo, and to see what I asked for."


class Repo:
    """A checkout whose branch lands by rebasing, as master does."""

    def __init__(self, path):
        self.path = path
        self("init", "-q", "-b", "master")
        self.commit("base", "one")

    def __call__(self, *args, stdin=None):
        return subprocess.run(["git", "-C", str(self.path), "-c", "user.name=x", "-c", "user.email=x@x", *args], input=stdin,
                              capture_output=True, check=True).stdout

    def commit(self, name, text):
        (self.path / name).parent.mkdir(parents=True, exist_ok=True)
        (self.path / name).write_text(text + "\n")
        self("add", "-A")
        self("commit", "-qm", f"change {name} (OD-{len(text)})")
        return self("rev-parse", "HEAD").decode().strip()

    def link(self, sha):
        return {"id": sha, "patch": self("patch-id", "--stable", stdin=self("show", sha)).decode().split()[0]}

    def land(self, branch):
        self("checkout", "-q", branch)
        self("rebase", "-q", "master")
        self("checkout", "-q", "master")
        self("merge", "-q", "--ff-only", branch)


def running(repo):
    """A dashboard process that starts now."""
    start = repo("rev-parse", "HEAD").decode().strip()
    return asked.Code(git=repo, started=lambda: start)


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "code").mkdir()
    return Repo(tmp_path / "code")


@pytest.fixture
def q(p, repo, monkeypatch):  # noqa: F811
    p.beads, p.code = {"auto-abcde": "open"}, running(repo)
    svc = runtime.asked_service()
    svc.code, svc.clock = p.code, lambda: p.now
    svc.tasks = asked.Tasks(lambda org, ids: {i: p.beads[i] for i in ids if i in p.beads})
    p.reqs = svc
    p.took = lambda line="A button to add a photo", **kw: p.post("took", {"line": line, "words": WORDS, **kw})

    def state(rid):
        svc.refresh_tasks(A)                    # the asks loop came round
        return next(v for v in svc.view(A) if v["id"] == rid)["state"]
    p.state = state

    def card():
        found = [t["asked"] for t in runtime.build_state()["orgs"][0]["topics"] if t.get("asked")]
        return found[0] if found else None
    p.card = card
    return p


def test_it_is_live_only_when_this_process_runs_it_whatever_the_landing_did_to_its_id(q, repo):
    rid = q.took(bead="auto-abcde").json()["id"]
    assert q.state(rid) == "heard"
    q.beads["auto-abcde"] = "in_progress"
    assert q.state(rid) == "making"
    repo("checkout", "-q", "-b", "session")
    link = repo.link(repo.commit("tools/photo.py", "a button"))
    repo("checkout", "-q", "master")
    assert q.post(f"took/{rid}", {"commits": [link]}).json()["state"] == "making"
    q.beads["auto-abcde"] = "closed"
    assert q.state(rid) == "making"                                     # its task is closed; the operator still has nothing
    repo.commit("other", "landed first")
    repo.land("session")
    assert link["id"] not in repo("log", "--format=%H").decode()        # landing gave it a new id
    assert q.state(rid) == "built"                                      # on disk; this process started before it
    assert q.card()["open"][0]["stands"].startswith("Built")
    q.reqs.code = running(repo)                                   # the next process
    assert q.state(rid) == "live" and q.card()["open"] == []


def test_a_page_is_live_as_soon_as_it_lands_and_code_only_in_a_new_process(q, repo):
    """The process starts once and may run for days; pages are read from disk."""
    page = repo.link(repo.commit("tools/dashboard/page.html", "a button"))
    code = repo.link(repo.commit("tools/dashboard/photo.py", "stores it"))
    of_page, of_both = (q.took(line=x, commits=c).json()["id"] for x, c in (("The button", [page]), ("Button and store", [page, code])))
    assert (q.state(of_page), q.state(of_both)) == ("live", "built")
    q.reqs.code = running(repo)
    assert q.state(of_both) == "live"


PAGE = "tools/dashboard/page.html"


def reverted(repo, how, sha):
    """Take *sha* out as people do: by git alone, by hand, or by hand and not exactly."""
    title = repo("log", "-1", "--format=%s", sha).decode().strip()
    repo("revert", "--no-edit", sha)
    if how != "git":
        if how == "not exactly":
            (repo.path / PAGE).write_text((repo.path / PAGE).read_text() + "and a word\n")
            repo("add", "-A")
        title = title.partition(" (")[0]                                # as the real one did
        repo("commit", "-q", "--amend", "-m", f'Revert "{title}"\n\nIt kept dropping out. Back to what was there before {sha[:9]}.')
    return repo("rev-parse", "HEAD").decode().strip()


@pytest.mark.parametrize("how", ["git", "by hand", "not exactly"])
@pytest.mark.parametrize("restarted", [True, False])
def test_what_was_taken_out_again_is_not_live(q, repo, how, restarted):
    """2026-12-23: the microphone box landed, the operator had it taken out,
    and its patch is still in the history of the running code."""
    repo.commit(PAGE, "a page")
    sha = repo.commit(PAGE, "a page with a microphone box")
    rid = q.took(commits=[repo.link(sha)]).json()["id"]
    assert q.state(rid) == "live"
    back = reverted(repo, how, sha)
    if restarted:
        q.reqs.code = running(repo)
    assert q.state(rid) == "undone" and q.card()["open"][0]["stands"] == "Taken out again" and q.card()["today"] == []
    repo("revert", "--no-edit", back)                                   # and in again
    assert q.state(rid) == "live"


def test_the_next_try_counts_after_the_first_was_taken_out(q, repo):
    repo.commit(PAGE, "a page")
    sha = repo.commit(PAGE, "a first box")
    rid = q.took(commits=[repo.link(sha)]).json()["id"]
    reverted(repo, "git", sha)
    assert q.post(f"took/{rid}", {"waits_for": "after the cards fit"}).json()["state"] == "undone"
    assert q.card()["open"][0]["stands"] == "Taken out again \u00b7 after the cards fit"
    assert q.post(f"took/{rid}", {"begun": True}).json()["state"] == "making"
    assert q.post(f"took/{rid}", {"commits": [repo.link(repo.commit(PAGE, "a second box"))]}).json()["state"] == "live"


def test_code_that_was_taken_out_is_not_called_live_while_it_still_runs(q, repo):
    sha = repo.commit("tools/dashboard/photo.py", "stores it")
    q.reqs.code = running(repo)
    rid = q.took(commits=[repo.link(sha)]).json()["id"]
    reverted(repo, "git", sha)
    assert q.state(rid) == "undone"


def test_a_revert_that_names_its_commit_only_in_the_title_is_found(q, repo):
    sha = repo.commit(PAGE, "a page")
    rid = q.took(commits=[repo.link(sha)]).json()["id"]
    repo("revert", "--no-edit", sha)
    repo("commit", "-q", "--amend", "-m", f"Revert the page ({sha[:9]}): it stalls")
    assert q.state(rid) == "undone"


@pytest.mark.parametrize("task", ["open", "in_progress", "blocked", None])
def test_a_first_piece_is_not_the_whole_thing(q, repo, task):
    """2026-12-23: the document editor's first commit was live, a quarter of it."""
    one, two = (repo.link(repo.commit(PAGE, x)) for x in ("a first piece", "a second piece"))
    rid = q.took(bead="auto-abcde", commits=[one]).json()["id"]
    q.beads.pop("auto-abcde") if task is None else q.beads.update({"auto-abcde": task})      # None: the tracker can't say
    assert q.state(rid) == "making" and q.card()["open"][0]["stands"] == "Being built \u00b7 one piece live"
    q.post(f"took/{rid}", {"commits": [two]})
    assert q.card()["open"][0]["stands"] == "Being built \u00b7 2 pieces live"
    q.beads["auto-abcde"] = "closed"
    assert q.state(rid) == "live"


def test_what_is_live_and_only_waits_says_what_for(q, repo):
    """"Being built" of something that is live, and only not tried yet (2026-12-23)."""
    stands = lambda: q.card()["open"][0]["stands"]  # noqa: E731
    one = repo.link(repo.commit(PAGE, "a piece"))
    rid = q.took(bead="auto-abcde", waits_for="after the box").json()["id"]
    q.beads["auto-abcde"] = "open"
    assert q.state(rid) == "heard" and stands() == "Heard \u00b7 after the box"
    q.post(f"took/{rid}", {"commits": [one]})
    assert q.state(rid) == "making" and stands() == "Being built \u00b7 one piece live"           # that wait is over
    q.post(f"took/{rid}", {"waits_for": "not tried on your phone yet"})
    assert q.state(rid) == "making" and stands() == "Live \u00b7 not tried on your phone yet"
    repo("checkout", "-q", "-b", "next")
    two = repo.link(repo.commit(PAGE, "another piece"))
    repo("checkout", "-q", "master")
    q.post(f"took/{rid}", {"commits": [two], "waits_for": "the second key"})
    assert stands() == "Being built \u00b7 one piece live \u00b7 the second key"                 # not every piece is live
    q.post(f"took/{rid}", {"begun": True, "waits_for": "the second key"})
    repo("merge", "-q", "next")
    assert q.state(rid) == "making" and stands() == "Being built \u00b7 2 pieces live \u00b7 the second key"    # it has said that more comes
    q.beads["auto-abcde"] = "closed"
    q.post(f"took/{rid}", {"commits": [two]})
    assert q.state(rid) == "live"


def test_without_a_task_a_commit_finishes_it_unless_it_is_called_a_piece(q, repo):
    one, two = (repo.link(repo.commit(PAGE, x)) for x in ("a first piece", "a second piece"))
    rid = q.took(commits=[one], begun=True).json()["id"]
    assert q.state(rid) == "making" and "one piece live" in q.card()["open"][0]["stands"]
    assert q.post(f"took/{rid}", {"commits": [two]}).json()["state"] == "live"


def test_a_task_that_does_not_exist_is_refused_and_an_unreadable_tracker_is_not(q):
    r = q.took(bead="auto-zzzzz")
    assert r.status_code == 400 and "no task auto-zzzzz" in r.json()["error"]

    def broken(org, ids):
        raise OSError("no tracker")
    q.reqs.tasks = asked.Tasks(broken)
    assert q.took(bead="auto-zzzzz").json()["state"] == "heard"


def test_two_commits_must_both_run_and_a_title_is_no_link(q, repo):
    a = repo.link(repo.commit("a", "first half"))
    repo("checkout", "-q", "-b", "session")
    b = repo.link(repo.commit("b", "second half"))
    repo("checkout", "-q", "master")
    (repo.path / "c").write_text("x\n")
    repo("add", "-A"), repo("commit", "-qm", "change b (OD-11)")        # the same title, another change
    q.reqs.code = running(repo)
    rid = q.took(commits=[a, b]).json()["id"]
    assert q.state(rid) == "making"


def test_a_closed_task_without_a_commit_is_not_called_live(q):
    rid = q.took(bead="auto-abcde").json()["id"]
    q.beads["auto-abcde"] = "closed"
    assert q.state(rid) == "closed" and q.card()["open"][0]["stands"] == "Done, not confirmed as built"


def test_an_unreadable_tracker_or_no_checkout_claims_nothing(q, tmp_path):
    def broken(org, ids):
        raise OSError("no tracker")
    q.reqs.tasks = asked.Tasks(broken)
    rid = q.took(bead="auto-abcde", commits=[{"id": "a" * 40, "patch": "b" * 40}]).json()["id"]
    q.state = lambda rid: next(v for v in q.reqs.view(A) if v["id"] == rid)["state"]
    assert q.state(rid) == "making"

    def none(*args, stdin=None):
        raise subprocess.CalledProcessError(128, "git")
    q.reqs.code = asked.Code(git=none, started=lambda: "a" * 40)
    assert q.state(rid) == "making" and asked.Code(git=none, started=lambda: "").read() == ({}, {}, {})


def test_two_requests_in_one_message_are_two_lines_under_the_reply_and_on_the_card(q, monkeypatch):
    q.submit({"id": "q1", "section": "Desk", "ask": "Should the desk open at nine?", "why": "The key is at the office.", "default": "y",
              "options": [{"id": "y", "label": "Yes", "then": {"title": "Opening"}}, {"id": "n", "label": "No", "then": {"title": "Waiting"}}]})
    q.svc.tick(A)
    topic = runtime.build_state()["orgs"][0]["topics"][0]
    assert q.post("message", {"to": {"ref": "s1@alpha"}, "topic": topic["id"], "text": WORDS}).status_code == 200
    mid = runtime.message_service().view(A)[0][0].rpartition(":")[2]
    assert "--took" in q.out[-1][1]
    told = []
    monkeypatch.setattr(cli, "_api", lambda: lambda how, path, body=None: (q.post(path.partition("/api/summary/")[2], body).json()
                                                                           if how == "POST" else q.get(path.partition("/api/summary/")[2]).json()))
    monkeypatch.setattr("builtins.print", lambda *a, **kw: told.append(" ".join(map(str, a))))
    cli.cmd_ask(SimpleNamespace(words=["reply", mid, "Both are taken."], took=["A button to add a photo", "See what I asked for"]))
    [m] = runtime.build_state()["orgs"][0]["messages"]
    assert [(h["line"], h["stands"]) for h in m["heard"]] == [("A button to add a photo", "Heard"), ("See what I asked for", "Heard")]
    assert {(i["line"], i["words"]) for i in q.card()["open"]} == {("A button to add a photo", WORDS), ("See what I asked for", WORDS)}
    assert q.post("took", {"line": "Something else", "message": mid, "words": "I never said this"}).status_code == 400


def test_a_message_that_asks_for_nothing_gives_no_line(q):
    assert q.card() is None and all("heard" not in m for m in runtime.build_state()["orgs"][0]["messages"])


@pytest.mark.parametrize("change,wrong", [
    ({"line": ""}, "short line"), ({"words": ""}, "--words"), ({"line": "x" * 81}, "80 characters"), ({"line": "Fix auto-ab12c now"}, "bead id"),
    ({"bead": "nonsense; drop"}, "--bead"), ({"commits": [{"id": "abc", "patch": "abc"}]}, "--commit"), ({"waits_for": "y" * 61}, "60 characters")])
def test_what_is_refused_and_why(q, change, wrong):
    r = q.post("took", {"line": "A photo button", "words": WORDS, **change})
    assert r.status_code == 400 and wrong in r.json()["error"] and q.reqs.store.rows(A) == []


def test_only_the_session_that_took_it_or_its_successor_changes_it(q):
    rid = q.took().json()["id"]
    q.who = "s2"
    assert q.post(f"took/{rid}", {"declined": "No."}).status_code == 404 and q.get("took").json()["requests"] == []
    q.reqs.follow = lambda org, ref: "s2@alpha" if ref == "s1@alpha" else ref
    q.reqs.follows = lambda org: q.reqs.follow
    assert q.post(f"took/{rid}", {"waits_for": "after the box"}).json()["state"] == "heard"
    assert q.get("took").json()["requests"][0]["stands"] == "Heard \u00b7 after the box"
    assert q.card()["open"][0]["ref"]["ref"] == "s2@alpha"


def test_one_session_hears_it_and_another_does_it(q):
    q.reqs.known = lambda org, name: {"s2": "s2@beta"}.get(name.partition("@")[0], "")
    rid = q.took(session="s2").json()["id"]
    assert q.card()["open"][0]["ref"]["ref"] == "s2@beta"
    assert q.post(f"took/{rid}", {"begun": True}).json()["state"] == "making"          # the one that named it
    assert q.took(session="nobody").status_code == 400
    q.who = "s3"
    assert q.post(f"took/{rid}", {"declined": "No."}).status_code == 404


def test_a_named_session_is_found_only_when_its_organization_sees_it(monkeypatch):
    seen_by = {A: ["a@Desk", "b@Desk", "b@Home"], "anchore": ["d@Desk"]}
    monkeypatch.setattr(runtime, "live_session_rows", lambda org: [{"ref": r, "title": "x"} for r in seen_by[org]] + [{"ref": "", "title": ""}])
    assert [runtime._running_ref(A, x) for x in ("a", "A@desk", "b", "b@home", "d", "d@Desk", "e", "")] == ["a@Desk", "a@Desk", "", "b@Home", "", "", "", ""]


def test_a_command_reaches_the_route_whole(q, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_api", lambda: lambda how, path, body=None: q.post(path.partition("/api/summary/")[2], body).json())
    import argparse
    parser = argparse.ArgumentParser()
    cli.register(parser.add_subparsers())
    args = parser.parse_args(["ask", "took", "A button to add a photo", "--words", WORDS, "--waits-for", "after the box"])
    args.func(args)
    rid = capsys.readouterr().out.split()[0]
    assert q.card()["open"][0]["stands"] == "Heard \u00b7 after the box"
    with pytest.raises(SystemExit):
        cli.cmd_ask(parser.parse_args(["ask", "took", rid, "--done"]))
    args = parser.parse_args(["ask", "took", rid, "--begun"])
    args.func(args)
    assert q.state(rid) == "making" and "making" in capsys.readouterr().out


def test_a_loaded_line_says_when_they_said_it_and_the_order_is_by_that(q):
    a = q.took(line="Said first", said_at="2026-12-22T23:36:00Z").json()["id"]
    q.took(line="Said second", said_at="2026-12-22T23:50:00Z")
    b = q.took(line="Begun first", said_at="2026-12-22T23:01:00Z", begun=True).json()["id"]
    q.took(line="Begun second", said_at="2026-12-22T23:02:00Z", begun=True)
    assert [i["line"] for i in q.card()["open"]] == ["Begun second", "Begun first", "Said second", "Said first"]
    assert q.card()["open"][-1]["at"] == "2026-12-22T23:36:00Z"
    assert q.post(f"took/{a}", {"said_at": "2027-05-01T00:00:00Z"}).status_code == 400
    assert q.post(f"took/{b}", {"said_at": "yesterday"}).status_code == 400


def test_a_repeated_request_is_shown_once(q):
    first, again = (q.took(line=x).json()["id"] for x in ("The overview on the phone", "Bring the desktop view to the phone"))
    assert q.post(f"took/{again}", {"same_as": again}).status_code == 400 and q.post(f"took/{again}", {"same_as": "ffffffff"}).status_code == 400
    q.post(f"took/{again}", {"same_as": first})
    assert [i["id"] for i in q.card()["open"]] == [first]
    assert q.post(f"took/{first}", {"same_as": again}).status_code == 400       # or neither would show


def test_a_request_can_be_given_to_another_session(q):
    q.reqs.known = lambda org, name: {"s2": "s2@beta"}.get(name, "")
    rid = q.took().json()["id"]
    assert q.post(f"took/{rid}", {"session": "nobody"}).status_code == 400
    q.post(f"took/{rid}", {"session": "s2"})
    assert q.card()["open"][0]["ref"]["ref"] == "s2@beta"


def test_tasks_are_read_where_the_tracker_is(monkeypatch):
    """SJC has no tracker: every linked task was unknown there, and a finished
    request stayed at "one piece live" (2026-12-23)."""
    from tools.dashboard import beads_home, remote_api
    from tools.dashboard.dao import beads as dao_beads
    asked_of, answer = [], [(200, {"tasks": {"auto-abcde": "closed", "auto-other": "open"}}, {})]

    async def call_json(target, method, path, **kw):
        asked_of.append((target, path, kw["query"]))
        return answer[0]
    monkeypatch.setattr(remote_api, "call_json", call_json)
    monkeypatch.setattr(runtime, "_run", lambda coro, timeout: __import__("asyncio").run(coro))
    monkeypatch.setattr(dao_beads, "get_bead_statuses", lambda ids, org: {"auto-abcde": "here"})
    monkeypatch.setattr(beads_home, "elsewhere", lambda org: "home-key")
    assert runtime._read_task_statuses(A, ["auto-abcde"]) == {"auto-abcde": "closed"}
    assert asked_of == [((remote_api.FLEET, "home-key"), "/api/summary/tasks/local", "org=autonomy&ids=auto-abcde")]
    for bad in ((503, {"error": "x"}, {}), (None, None, {"refusal": "unreachable"}), (404, None, {})):
        answer[0] = bad
        with pytest.raises(RuntimeError):
            runtime._read_task_statuses(A, ["auto-abcde"])
    monkeypatch.setattr(beads_home, "elsewhere", lambda org: None)
    assert runtime._read_task_statuses(A, ["auto-abcde"]) == {"auto-abcde": "here"}


def test_the_page_never_waits_for_the_machine_with_the_tracker(q, repo):
    """Away, or hanging: the page is built from what is known, and one task
    nobody has read takes nothing from the others."""
    import threading
    import time
    one, two = (repo.link(repo.commit(PAGE, x)) for x in ("a first page", "a second page"))
    q.reqs.code = running(repo)
    q.beads.update({"auto-abcde": "closed", "auto-fghij": "closed"})
    done, new = q.took(bead="auto-abcde", commits=[one]).json()["id"], q.took(bead="auto-fghij", commits=[two]).json()["id"]
    now, let_go, reads = [0.0], threading.Event(), []

    def hangs(org, ids):
        reads.append(ids)
        let_go.wait(20)
        raise OSError("the other machine is away")
    q.reqs.tasks.read, q.reqs.tasks.clock = hangs, lambda: now[0]
    q.reqs.tasks._known = {(A, "auto-abcde"): (0.0, "closed")}                              # the other was never read here
    loop = threading.Thread(target=lambda: pytest.raises(OSError, q.reqs.refresh_tasks, A), daemon=True)
    loop.start()
    t = time.monotonic()
    for minutes in (0, 14, 16):
        now[0] = minutes * 60.0
        card = q.card()
        states = {i["id"]: i["state"] for part in ("open", "today", "earlier") for i in card[part]}
        assert states == {done: "live" if minutes < 15 else "making", new: "making"}, minutes
    assert time.monotonic() - t < 5 and reads == [["auto-abcde", "auto-fghij"]]             # only the loop asked, once
    let_go.set()
    loop.join(5)


def test_the_loop_reads_new_tasks_and_forgets_one_that_is_gone(q):
    rid = q.took(bead="auto-abcde").json()["id"]
    q.reqs.tasks._known.clear()                                                             # a new process
    q.reqs.refresh_tasks(A)
    assert q.reqs.tasks.known(A, ["auto-abcde"]) == {"auto-abcde": "open"} and rid
    q.beads.clear()
    q.reqs.refresh_tasks(A)
    assert q.reqs.tasks.known(A, ["auto-abcde"]) == {}


def test_only_the_operators_machines_read_task_statuses():
    from tools.dashboard import remote_api
    from tools.dashboard.plugins.summary.entrypoints import api
    assert remote_api.rule_of(api.get_tasks_local).kinds == (remote_api.FLEET,)


def sections(kind="asked"):
    return {t["title"]: t for t in runtime.build_state()["orgs"][0]["topics"] if t.get(kind)}


def with_projects(monkeypatch, **members):
    monkeypatch.setattr(runtime, "page_projects", lambda org: {k: {"name": k.title(), "members": [{"session": s, "last_seen": 1} for s in v]} for k, v in members.items()})
    monkeypatch.setattr(runtime, "run_info", lambda *a: None)
    monkeypatch.setattr(runtime, "_member_ref", lambda rec: "s1@alpha")


def test_sessions_without_a_project_share_one_section_and_none_is_untitled(q, monkeypatch):
    """Several sections called untitled can't be told apart (OD-149)."""
    with_projects(monkeypatch, desk=["s9"])
    for who in ("s1", "s2", "s3"):
        q.who = who
        q.took(line=f"Said to {who}")
    [(title, t)] = sections().items()
    assert title == "Other work" and len(t["asked"]["open"]) == 3 and t["source"] is None
    assert not any("ntitled" in t["title"] + t["label"] for t in runtime.build_state()["orgs"][0]["topics"])


def test_a_request_stands_in_the_section_it_was_said_in(q, monkeypatch):
    with_projects(monkeypatch, desk=["s1"], shed=["s2"], roof=["s4"])
    q.reqs.known = lambda org, name: f"{name}@alpha"
    q.took(line="Named at the desk, done in the shed", session="s2")
    q.who = "s3"                                                        # in no project; the one that does it is
    q.took(line="Named nowhere, done in the shed", session="s2")
    msgs = runtime.message_service()
    sent = msgs.send(A, to="s1@alpha", text=WORDS, place={"kind": "section", "ref": "p-roof", "about": ""}, by="op", machine_tag="tag")
    q.who = "s1"
    q.took(line="Written on the roof", message=sent["id"], words="")
    gone = msgs.send(A, to="s1@alpha", text=WORDS, place={"kind": "section", "ref": "no-longer-there", "about": ""}, by="op", machine_tag="tag")
    q.took(line="Its section is gone", message=gone["id"], words="")
    assert {k: sorted(i["line"] for i in t["asked"]["open"]) for k, t in sections().items()} == {
        "Desk": ["Its section is gone", "Named at the desk, done in the shed"], "Shed": ["Named nowhere, done in the shed"], "Roof": ["Written on the roof"]}


def test_dismissed_until_a_line_is_added_or_changes_state(q, monkeypatch):
    with_projects(monkeypatch, desk=["s1"], shed=["s2"])
    one = q.took(line="One").json()["id"]
    q.took(line="Two")
    at = lambda: sections()["Desk"]["asked"]["at"]  # noqa: E731
    first = at()
    assert q.post("dismiss", {"ask": "asked:p-desk", "at": "something else"}).json() == {"ok": True, "changed": True} and at() == first
    assert q.post("dismiss", {"ask": "asked:p-desk", "at": first}).json() == {"ok": True, "changed": False, "undo_s": asks.UNDO_S}
    assert sections() == {} and "Desk" not in [t["title"] for t in runtime.build_state()["orgs"][0]["topics"]]      # an empty section goes with it
    q.post(f"took/{one}", {"waits_for": "after the box"})                                      # other words are no change
    assert sections() == {}
    q.reqs.known = lambda org, name: f"{name}@alpha"
    with_projects(monkeypatch, shed=["s1", "s2"])                                              # it moves: not new there either
    assert sections() == {}
    q.post(f"took/{one}", {"begun": True})
    assert len(sections()["Shed"]["asked"]["open"]) == 2
    q.post("dismiss", {"ask": "asked:p-shed", "at": sections()["Shed"]["asked"]["at"]})
    assert sections() == {}
    q.took(line="Three")
    assert len(sections()["Shed"]["asked"]["open"]) == 3
    assert q.post("dismiss", {"ask": "asked:p-nowhere", "at": "x"}).status_code == 404


def test_what_became_live_a_moment_before_their_tap_is_not_hidden(q, repo):
    """Their page still showed "Being built" when they dismissed it."""
    repo("checkout", "-q", "-b", "session")
    link = repo.link(repo.commit(PAGE, "a page"))
    repo("checkout", "-q", "master")
    rid = q.took(commits=[link]).json()["id"]
    shown = q.card()["at"]
    assert q.state(rid) == "making"
    repo.land("session")
    assert q.post("dismiss", {"ask": "asked:other-work", "at": shown}).json()["changed"] is True
    assert q.card()["today"][0]["stands"] == "Live"
    assert q.post("dismiss", {"ask": "asked:other-work", "at": q.card()["at"]}).json()["changed"] is False and q.card() is None


def test_old_finished_lines_neither_bring_it_back_nor_dismiss_it():
    line = lambda i, state, since: {"id": i, "state": state, "since": since}  # noqa: E731
    old, new = "2020-01-01T00:00:00Z", "2999-01-01T00:00:00Z"
    seen = {"away:asked:a": "2026-12-23T00:00:00Z/heard"}
    assert runtime.asked_is_away([line("a", "heard", new), line("b", "live", old)], seen)
    assert not runtime.asked_is_away([line("a", "heard", new), line("b", "live", new)], seen)
    assert not runtime.asked_is_away([line("b", "live", old)], seen) and not runtime.asked_is_away([line("a", "heard", new)], None)


def test_a_dismissal_outlives_the_cleaning_of_old_marks_as_long_as_its_line(q):
    rid = q.took().json()["id"]
    book = runtime.seen_book()
    book.store.rows.update({"away:asked:" + rid: "2020-01-01T00:00:00Z/heard", "away:asked:ffffffff": "2020-01-01T00:00:00Z/heard"})
    book.mark("x", "2026-12-23T00:00:00Z")
    runtime.flush_seen()
    assert "away:asked:" + rid in book.store.rows and "away:asked:ffffffff" not in book.store.rows


def test_only_the_operator_dismisses_it(q, monkeypatch):
    from starlette.responses import JSONResponse
    from tools.dashboard.plugins.summary.entrypoints import api
    q.took()
    monkeypatch.setattr(api, "_operator_guard", lambda request: JSONResponse({"error": "operator only"}, status_code=403))
    assert q.post("dismiss", {"ask": "asked:other-work", "at": "x"}).status_code == 403 and q.card()


def test_what_needed_no_code_can_be_done_and_says_what_they_got(q, repo):
    """A request that needed no code was done, and its line stayed at Heard."""
    rid = q.took(line="Update the card").json()["id"]
    assert q.post(f"took/{rid}", {"result": "Your card has the new times"}).json()["state"] == "done"
    assert q.card()["open"] == [] and q.card()["today"][0]["stands"] == "Done \u00b7 Your card has the new times"
    assert q.post(f"took/{rid}", {"begun": True}).json()["state"] == "making"               # there was more to it
    for more in ({"bead": "auto-abcde"}, {"commits": [repo.link(repo.commit(PAGE, "x"))]}):
        other = q.took(**more).json()["id"]
        r = q.post(f"took/{other}", {"result": "It works"})
        assert r.status_code == 400 and "by itself" in r.json()["error"]                    # no way around Live
    assert q.took(result="Fixed in auto-ab12c").status_code == 400 and q.took(result="x" * 91).status_code == 400


def test_wrong_links_can_be_taken_back(q, repo):
    """2026-12-23: a conflicting rebase changed a commit's patch, so the first
    one linked never landed; and a task covered more than was asked."""
    repo("checkout", "-q", "-b", "session")
    first = repo.link(repo.commit(PAGE, "before the rebase"))
    repo("checkout", "-q", "master")
    second = repo.link(repo.commit(PAGE, "after the rebase"))
    rid = q.took(bead="auto-abcde", commits=[first]).json()["id"]
    q.post(f"took/{rid}", {"commits": [second]})
    q.beads["auto-abcde"] = "closed"
    assert q.state(rid) == "making"
    assert q.post(f"took/{rid}", {"instead": True}).status_code == 400 and q.post(f"took/{rid}", {"no_task": True, "bead": "auto-abcde"}).status_code == 400
    q.post(f"took/{rid}", {"commits": [second], "instead": True})
    assert q.state(rid) == "live"
    q.beads["auto-abcde"] = "open"
    assert q.state(rid) == "making"
    assert q.post(f"took/{rid}", {"no_task": True}).json()["state"] == "live"


def test_what_is_no_longer_needed_says_so_and_stays_closed(q):
    """Two machines may run different versions for a while: the one before reads it as not done, and keeps `over`."""
    rid = q.took().json()["id"]
    (key, row), = q.reqs.store.rows(A)
    q.reqs.store.write(A, key, {**row, "declined": "They have a bell now.", "over": True})
    q.took(line="A bench outside")
    assert q.state(rid) == "declined" and [x["line"] for x in q.card()["open"]] == ["A bench outside"]
    assert [x["stands"] for x in q.card()["earlier"]] == ["No longer needed: They have a bell now."]
    r = q.post(f"took/{rid}", {"line": "A bell"})
    assert r.status_code == 400 and "stays closed" in r.json()["error"] and dict(q.reqs.store.rows(A))[key]["over"] is True


def test_bare_for_a_day_is_overdue_and_anything_said_clears_it(q):
    bare, said, done = (q.took(line=x).json() for x in ("One", "Two", "Three"))
    assert "--waits-for" in bare["note"]
    q.post(f"took/{said['id']}", {"waits_for": "after the box"})
    q.post(f"took/{done['id']}", {"declined": "The desk has no camera."})
    assert q.reqs.overdue(A) == []
    q.now += 86400 + 60
    assert [v["line"] for v in q.reqs.overdue(A)] == ["One"]


def test_what_is_live_for_over_a_day_goes_behind_earlier_and_what_is_not_stays(q):
    q.took(line="Still waiting")
    q.post(f"took/{q.took(line='Not this').json()['id']}", {"declined": "The desk has no camera."})
    c = q.card()
    assert ([i["line"] for i in c["open"]], [i["stands"] for i in c["today"]]) == (["Still waiting"], ["Not doing it: The desk has no camera."])
    q.now += 2 * 86400
    c = q.card()
    assert ([i["line"] for i in c["open"]], c["today"], [i["line"] for i in c["earlier"]]) == (["Still waiting"], [], ["Not this"])


def test_the_page_stands_when_the_requests_cannot_be_read(q, monkeypatch):
    def broken(org):
        raise OSError("database is locked")
    monkeypatch.setattr(q.reqs.store, "rows", broken)
    assert runtime.build_state()["orgs"][0]["topics"]


def test_the_command_links_a_commit_by_what_it_changes(repo, monkeypatch, capsys):
    sha = repo.commit("photo", "a button")
    monkeypatch.chdir(repo.path)
    assert cli._patch("HEAD") == repo.link(sha)
    with pytest.raises(SystemExit):
        cli._patch("nonsense")
