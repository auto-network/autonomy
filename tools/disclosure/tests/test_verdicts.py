"""Only the scanner's own job records a verdict, and only a clear verdict of
this operator's dashboard lets a commit be published (auto-1gmsi)."""
from __future__ import annotations

import json
import subprocess
import sys

import pytest

from agents import dispatch_db
from agents.librarian_db import list_jobs
from agents.librarians.disclosure_scanner import primer
from tools.dashboard import jobs
from tools.disclosure import verdicts
from tools.disclosure.scan_key import scan_key
from tools.graph import settings_ops
from tools.graph.schemas.registry import SchemaValidationError

sys.path.insert(0, str(primer.SCANNER_DIR))         # as its scripts run: standard library only
import read_commit  # noqa: E402

ORG, HOLDER, JOB = "autonomy", "librarian-disclosure_scan-7-abcd1234", "abcd1234-0000-4000-8000-000000000000"
STOP = [{"severity": "BLOCKER", "category": "C7", "location": "a.py:1", "summary": "a real report"}]


def _git(repo, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t",
                           "-c", "commit.gpgsign=false", *args],
                          capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Two commits, a running scan of the first two, and a verdict store."""
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    shas = []
    for name in ("a", "b", "c"):
        (repo / f"{name}.py").write_text("x\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m",
             f"add {name}\n\nAutonomy-Provenance: autonomy://{'0' * 8}/auto-author-{name}/3")
        shas.append(_git(repo, "rev-parse", "HEAD"))
    monkeypatch.setattr(dispatch_db, "DB_PATH", tmp_path / "dispatch.db")
    dispatch_db.init_db()
    payload = {"session": "auto-1", "repo": "autonomy", "org": ORG,
               "commits": [{"sha": s, "key": scan_key(repo, s)} for s in shas[:2]]}
    conn = dispatch_db._get_conn()
    conn.execute("INSERT INTO librarian_jobs (id, job_type, payload, status) VALUES (?, 'disclosure_scan', ?, 'running')",
                 (JOB, json.dumps(payload)))
    conn.execute("INSERT INTO dispatch_runs (id, container_name, kind, librarian_type, status) VALUES (?, ?, "
                 "'librarian', 'disclosure_scan', 'RUNNING')",
                 ("librarian-disclosure_scan-abcd1234-20261223-010000", HOLDER))
    conn.commit()
    conn.close()
    monkeypatch.setattr(primer, "clone_of", lambda _values: repo)
    store: dict[str, dict] = {}

    def upsert(set_id, revision, key, row, *, org):
        from tools.graph.schemas.registry import validate_payload
        validate_payload(set_id, revision, row)
        assert org == ORG
        store[key] = row

    monkeypatch.setattr(settings_ops, "upsert_by_key", upsert)
    monkeypatch.setattr(verdicts, "read", lambda keys, org: {k: store[k] for k in keys if k in store})
    monkeypatch.chdir(repo)
    return repo, shas, store


def _body(sha, verdict="clear", findings=(), **change):
    pages = read_commit.pages(sha)
    return {"commit": sha, "verdict": verdict, "findings": list(findings),
            "codes": [read_commit.code(sha, n, page) for n, page in enumerate(pages, 1)],
            "places": dict.fromkeys(read_commit.places(sha), "Made up for this test."),
            "rules": verdicts.rules_version(), **change}


def test_the_job_records_under_the_key_it_was_given(world):
    repo, shas, store = world
    for sha in shas[:2]:
        assert verdicts.record(HOLDER, ORG, _body(sha)) == scan_key(repo, sha)
    row = store[scan_key(repo, shas[1])]
    assert (row["commit"], row["session"], row["verdict"]) == (shas[1], "auto-1", "clear")


@pytest.mark.parametrize("holder, org", [
    ("auto-1", ORG), (HOLDER, "acme"), ("librarian-disclosure_scan-7-ffffffff", ORG), ("", ORG)],
    ids=["the author", "another organization", "no such job", "nobody"])
def test_nobody_else_records_one(world, holder, org):
    _repo, shas, store = world
    with pytest.raises(verdicts.VerdictRefused):
        verdicts.record(holder, org, _body(shas[0]))
    assert store == {}


@pytest.mark.parametrize("sql", [
    "UPDATE dispatch_runs SET status='DONE'", "UPDATE dispatch_runs SET librarian_type='review_report'",
    "UPDATE dispatch_runs SET kind='session'", "UPDATE librarian_jobs SET status='done'",
    "UPDATE librarian_jobs SET job_type='review_report'"])
def test_a_job_that_ended_or_is_another_kind_records_nothing(world, sql):
    _repo, shas, store = world
    conn = dispatch_db._get_conn()
    conn.execute(sql)
    conn.commit()
    conn.close()
    with pytest.raises(verdicts.VerdictRefused):
        verdicts.record(HOLDER, ORG, _body(shas[0]))
    assert store == {}


def test_what_the_caller_says_names_no_other_change(world):
    _repo, shas, store = world
    for body in (_body(shas[2]), _body(shas[0], commit=shas[1]), _body(shas[0], codes=[]),
                 _body(shas[0], codes=["--help"]), _body(shas[0], key="x"), _body(shas[0], commit=None), []):
        with pytest.raises(verdicts.VerdictRefused):
            verdicts.record(HOLDER, ORG, body)
    with pytest.raises(SchemaValidationError):
        verdicts.record(HOLDER, ORG, _body(shas[0], findings=STOP))
    assert store == {}


@pytest.fixture
def document(world):
    """A commit that adds a document, given to two scans: (sha, key, their containers)."""
    repo, _shas, _store = world
    (repo / "notes.md").write_text("The desk lends one tool at a time.\n" * 6)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "notes")
    sha = _git(repo, "rev-parse", "HEAD")
    payload = {"session": "auto-1", "repo": "autonomy", "org": ORG, "commits": [{"sha": sha, "key": scan_key(repo, sha)}]}
    holders = [f"librarian-disclosure_scan-7-{name}" for name in ("aaaa1111", "bbbb2222")]
    conn = dispatch_db._get_conn()
    for holder in holders:
        job = holder[-8:]
        conn.execute("INSERT INTO librarian_jobs (id, job_type, payload, status) VALUES (?, 'disclosure_scan', ?, 'running')",
                     (f"{job}-0000-4000-8000-000000000000", json.dumps(payload)))
        conn.execute("INSERT INTO dispatch_runs (id, container_name, kind, librarian_type, status) VALUES (?, ?, "
                     "'librarian', 'disclosure_scan', 'RUNNING')", (f"librarian-disclosure_scan-{job}-20261223-010000", holder))
    conn.commit()
    conn.close()
    return sha, scan_key(repo, sha), holders


def test_nothing_is_cleared_with_a_document_passed_over(world, document):
    _repo, _shas, store = world
    sha, key, (one, _two) = document
    for said in ({}, {"notes.md": "Fine."}, {"notes.md": None}, {"other.md": "Made up for this test."}):
        with pytest.raises(verdicts.VerdictRefused, match="notes.md"):
            verdicts.record(one, ORG, _body(sha, places=said))
    assert store == {}
    verdicts.record(one, ORG, _body(sha, "blocked", STOP, places={}))
    assert store[key]["verdict"] == "blocked"


def test_a_document_is_cleared_by_two_readers(world, document):
    repo, _shas, store = world
    sha, key, (one, two) = document
    for _twice in range(2):                             # one job that records twice is one reader
        verdicts.record(one, ORG, _body(sha))
        assert verdicts.waits_for_second(store[key]) and verdicts.not_judged(store[key])
    [job] = _queued()                                   # and the second is asked once
    assert [c["sha"] for c in job["commits"]] == [sha] and job["session"] == "auto-1"
    [line] = verdicts.unclear(repo, "autonomy", [sha], ORG, "auto-9")
    assert "not checked for private information yet by a second reader" in line
    verdicts.record(two, ORG, _body(sha))
    assert not verdicts.not_judged(store[key]) and store[key]["readers"] == [one, two]
    assert len(_queued()) == 1 and verdicts.unclear(repo, "autonomy", [sha], ORG, "auto-9") == []


@pytest.mark.parametrize("stops", [0, 1])
def test_either_reader_stops_a_document(world, document, stops):
    _repo, _shas, store = world
    sha, key, holders = document
    for number, holder in enumerate(holders):
        if number == stops:
            verdicts.record(holder, ORG, _body(sha, "blocked", STOP))
        elif stops == 0:
            with pytest.raises(verdicts.VerdictRefused, match="stopped before"):
                verdicts.record(holder, ORG, _body(sha))
        else:
            verdicts.record(holder, ORG, _body(sha))
    assert store[key]["verdict"] == "blocked" and not verdicts.not_judged(store[key])
    assert len(_queued()) == stops                      # a stop asks for no second


def test_what_the_first_reader_said_stays(world, document):
    _repo, _shas, store = world
    sha, key, (one, two) = document
    low = [{"severity": "LOW", "category": "C6", "location": "notes.md:1", "summary": "a plan of ours"}]
    verdicts.record(one, ORG, _body(sha, findings=low))
    for _twice in range(2):
        verdicts.record(two, ORG, _body(sha, "blocked", STOP))
        assert store[key]["first"]["findings"] == low and store[key]["findings"] == STOP


@pytest.fixture
def words(monkeypatch):
    """The private word list, with one invented word."""
    from agents import session_launcher
    files = {"list": b"# ours\nTarnwick Pumps==>x\n"}
    monkeypatch.setattr(session_launcher, "_vault_link_payloads", lambda links: (files, {}, {}))
    return files


def test_nothing_of_what_was_found_is_in_the_row(world, monkeypatch):
    """Looked up as a string (auto-1222-231329, 2026-12-23): the dashboard
    keeps none of it, even from a reader that writes it out."""
    repo, shas, store = world
    (repo / "plan.py").write_text("x = 1\n# Runa Oskarsdottir is ill until May, call 0099-1234.\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--amend", "-m", "plan")
    sha = _git(repo, "rev-parse", "HEAD")
    key = scan_key(repo, sha)
    monkeypatch.setattr(verdicts, "job_of", lambda *_a: {"session": "auto-1", "repo": "autonomy", "org": ORG,
                                                         "commits": [{"sha": sha, "key": key}]})
    at = {"severity": "BLOCKER", "category": "C4", "location": "plan.py:2"}
    verdicts.record(HOLDER, ORG, _body(sha, "blocked", [
        {**at, "summary": "Names Runa and her illness"}, {**at, "summary": "someone is ill until may"},
        {**at, "summary": "a person's illness and phone number"}, {**at, "summary": "the number 0099-1234"}],
        places={"plan.py": "It names Oskarsdottir."}))
    row = json.dumps(store[key]).lower()
    assert not any(word in row for word in ("runa", "oskarsdottir", "0099", "until may"))
    assert [f["summary"].startswith("The words were left out") for f in store[key]["findings"]] == [True, True, False, True]
    assert all(f["location"] == "plan.py:2" for f in store[key]["findings"])


def test_of_a_stop_only_the_findings_are_kept(world, document):
    _repo, shas, store = world
    sha, key, (one, two) = document
    verdicts.record(one, ORG, _body(sha))
    assert store[key]["places"] == {"notes.md": "Made up for this test."}
    verdicts.record(two, ORG, _body(sha, "blocked", STOP))
    assert (store[key]["places"], store[key]["first"]["places"], store[key]["findings"]) == ({}, {}, STOP)


def test_a_reviewer_lifts_a_false_alarm_by_name(world, words):
    repo, shas, store = world
    key, reviewers = scan_key(repo, shas[0]), ["auto-r@SJC"]
    why = "The report is made up for this test."
    lift = lambda by="auto-r@SJC", why=why: verdicts.lift(by, reviewers, key, why, ORG)  # noqa: E731
    with pytest.raises(verdicts.VerdictRefused, match="not stopped"):
        lift()
    verdicts.record(HOLDER, ORG, _body(shas[0], "blocked", STOP))
    for by, said in (("auto-x@SJC", why), ("auto-r@Home", why), ("auto-r", why), ("auto-r@SJC", "fine"), ("auto-r@SJC", None),
                     ("auto-r@SJC", "It only names tarnwick pumps.")):
        with pytest.raises(verdicts.VerdictRefused):
            lift(by, said)
    assert not verdicts.cleared(store[key])
    lift()
    assert verdicts.cleared(store[key]) and store[key]["verdict"] == "blocked" and store[key]["findings"] == STOP
    assert store[key]["lifted"]["by"] == "auto-r@SJC"
    assert verdicts.unclear(repo, "autonomy", shas[:1], ORG, "auto-9") == []


def test_a_sentence_that_cannot_be_searched_is_not_kept(world, words):
    repo, shas, store = world
    verdicts.record(HOLDER, ORG, _body(shas[0], "blocked", STOP))
    words.clear()
    with pytest.raises(verdicts.VerdictRefused, match="could not be searched"):
        verdicts.lift("the operator", [], scan_key(repo, shas[0]), "It is made up entirely.", ORG)
    assert "lifted" not in store[scan_key(repo, shas[0])]


def test_a_commits_own_trailer_says_whose_it_is(world, words):
    """Written by auto-author-a, scanned by and for auto-1: who had it scanned
    may lift the stop, who wrote it may not."""
    repo, shas, store = world
    key, why = scan_key(repo, shas[0]), "It is made up entirely."
    verdicts.record(HOLDER, ORG, _body(shas[0], "blocked", STOP))
    reviewers = ["auto-author-a@SJC", "auto-1@SJC"]
    with pytest.raises(verdicts.VerdictRefused, match="their own"):
        verdicts.lift(reviewers[0], reviewers, key, why, ORG)
    verdicts.lift(reviewers[1], reviewers, key, why, ORG)
    assert store[key]["lifted"]["by"] == "auto-1@SJC"


def test_every_trailer_names_an_author_and_without_one_who_had_it_scanned(world):
    repo, _shas, _store = world
    trailer = "Autonomy-Provenance: autonomy://" + "0" * 8
    _git(repo, "commit", "-q", "--allow-empty", "-m", f"two\n\n{trailer}/auto-a/3\n{trailer}/auto-b/9")
    payload = {"session": "auto-told", "clone_session": "auto-asked"}
    assert verdicts._authors(repo, "HEAD", payload) == ["auto-a", "auto-b"]
    _git(repo, "commit", "-q", "--allow-empty", "-m", "none")
    assert verdicts._authors(repo, "HEAD", payload) == ["auto-told", "auto-asked"]


@pytest.mark.parametrize("second", ["clear", "blocked"])
def test_a_lifted_document_waits_for_its_second_reader(world, words, document, second):
    repo, _shas, store = world
    sha, key, (one, two) = document
    verdicts.record(one, ORG, _body(sha, "blocked", STOP))
    assert not verdicts.not_judged(store[key])          # a stop waits for nobody
    verdicts.lift("the operator", [], key, "It is made up entirely.", ORG)
    assert verdicts.waits_for_second(store[key]) and not verdicts.cleared(store[key])
    [line] = verdicts.unclear(repo, "autonomy", [sha], ORG, "auto-9")
    assert "by a second reader" in line
    verdicts.record(two, ORG, _body(sha, second, STOP if second == "blocked" else ()))
    row = store[key]
    assert row["verdict"] == "blocked" and row["findings"] == STOP and row["first"]["findings"] == STOP
    assert verdicts.cleared(row) is (second == "clear") and ("lifted" in row) is (second == "clear")
    verdicts.lift("the operator", [], key, "That is made up too.", ORG)
    assert verdicts.cleared(store[key])


def test_nobody_lifts_a_key(world, words):
    repo, shas, store = world
    key = scan_key(repo, shas[0])
    verdicts.record(HOLDER, ORG, _body(shas[0], "blocked", STOP))
    store[key]["findings"] = [{**STOP[0], "category": "C1"}]
    for by in ("auto-r@SJC", "the operator"):
        with pytest.raises(verdicts.VerdictRefused, match="never lifted"):
            verdicts.lift(by, ["auto-r@SJC"], key, "It is made up entirely.", ORG)


def test_a_lift_ends_with_the_rules_it_was_said_under(world, words, monkeypatch):
    repo, shas, store = world
    key = scan_key(repo, shas[0])
    verdicts.record(HOLDER, ORG, _body(shas[0], "blocked", STOP))
    verdicts.lift("the operator", [], key, "It is made up entirely.", ORG)
    monkeypatch.setattr(verdicts, "rules_version", lambda: "new")
    assert not verdicts.cleared(store[key])


def test_the_route_lifts_only_as_who_the_caller_is(world, words, monkeypatch):
    from starlette.applications import Starlette
    from starlette.middleware import Middleware
    from starlette.routing import Route
    from starlette.testclient import TestClient

    from tools.dashboard import api_auth, server
    from tools.landing import routes

    repo, shas, store = world
    key, kinds, caller = scan_key(repo, shas[0]), api_auth.ApiPrincipalKind, {}
    verdicts.record(HOLDER, ORG, _body(shas[0], "blocked", STOP))
    monkeypatch.setattr(routes, "_local", lambda: ("pub", "SJC"))
    monkeypatch.setattr(routes, "_home", lambda: {"reviewers": ["auto-r@SJC"]})

    class Identity:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http" and caller.get("is"):
                scope.setdefault("state", {})["api_principal"] = caller["is"]
            await self.app(scope, receive, send)

    app = Starlette(routes=[Route("/api/disclosure/lift", server.api_disclosure_lift, methods=["POST"])],
                    middleware=[Middleware(Identity)])
    body = {"key": key, "why": "It is made up entirely."}
    with TestClient(app) as client:
        for principal in (None, api_auth.ApiPrincipal(kinds.ORG_SESSION, subject="auto-x", org=ORG),
                          api_auth.ApiPrincipal(kinds.ORG_SESSION, subject="auto-r", org="acme")):
            caller["is"] = principal
            assert client.post("/api/disclosure/lift", json=body).status_code == 403
        caller["is"] = api_auth.ApiPrincipal(kinds.ORG_SESSION, subject="auto-r", org=ORG)
        assert client.post("/api/disclosure/lift", json={**body, "by": "the operator"}).status_code == 400
        assert "lifted" not in store[key]
        assert client.post("/api/disclosure/lift", json=body).json() == {"lifted": key, "by": "auto-r@SJC"}
    assert verdicts.cleared(store[key])


def test_a_reader_by_older_rules_is_none_of_the_two(world, document, monkeypatch):
    _repo, _shas, store = world
    sha, key, (one, two) = document
    monkeypatch.setattr(verdicts, "rules_version", lambda: "old")
    verdicts.record(one, ORG, _body(sha))
    monkeypatch.setattr(verdicts, "rules_version", lambda: "new")
    verdicts.record(two, ORG, _body(sha))
    assert verdicts.waits_for_second(store[key]) and store[key]["readers"] == [two]


def test_what_was_stopped_is_not_cleared_by_asking_again(world):
    repo, shas, store = world
    verdicts.record(HOLDER, ORG, _body(shas[0], "blocked", STOP))
    with pytest.raises(verdicts.VerdictRefused, match="different change"):
        verdicts.record(HOLDER, ORG, _body(shas[0]))
    assert store[scan_key(repo, shas[0])]["verdict"] == "blocked"


def test_changed_rules_let_a_stopped_change_be_judged_once_more(world, monkeypatch):
    """A wrong rule must not hold it for ever; and what was said stays on record."""
    repo, shas, store = world
    key = scan_key(repo, shas[0])
    monkeypatch.setattr(verdicts, "rules_version", lambda: "old")
    verdicts.record(HOLDER, ORG, _body(shas[0], "blocked", STOP))
    assert not verdicts.judged_by_older_rules(store[key]) and "earlier" not in store[key]

    monkeypatch.setattr(verdicts, "rules_version", lambda: "new")
    assert verdicts.judged_by_older_rules(store[key])
    verdicts.record(HOLDER, ORG, _body(shas[0]))
    [past] = store[key]["earlier"]
    assert (store[key]["verdict"], past["verdict"], past["rubric"], past["findings"]) == ("clear", "blocked", "old", STOP)
    assert not verdicts.judged_by_older_rules(store[key])


def test_stopped_under_the_new_rules_too_it_stays_stopped(world, monkeypatch):
    repo, shas, store = world
    for rubric in ("old", "new"):
        monkeypatch.setattr(verdicts, "rules_version", lambda: rubric)
        verdicts.record(HOLDER, ORG, _body(shas[0], "blocked", STOP))
    with pytest.raises(verdicts.VerdictRefused, match="changed rules"):
        verdicts.record(HOLDER, ORG, _body(shas[0]))
    assert len(store[scan_key(repo, shas[0])]["earlier"]) == 1


def test_what_was_cleared_by_older_rules_counts_no_more(world, monkeypatch):
    repo, shas, store = world
    monkeypatch.setattr(verdicts, "rules_version", lambda: "old")
    verdicts.record(HOLDER, ORG, _body(shas[0]))
    assert verdicts.unclear(repo, "autonomy", shas[:1], ORG, "auto-9") == []
    monkeypatch.setattr(verdicts, "rules_version", lambda: "new")
    [line] = verdicts.unclear(repo, "autonomy", shas[:1], ORG, "auto-9")
    assert "not checked for private information yet by today's rules" in line
    verdicts.record(HOLDER, ORG, _body(shas[0], "blocked", STOP))           # and it may come out otherwise
    row = store[scan_key(repo, shas[0])]
    assert (row["verdict"], [past["verdict"] for past in row["earlier"]]) == ("blocked", ["clear"])


def test_a_job_that_read_the_older_rules_records_nothing(world, monkeypatch):
    """It was reading when they changed; its verdict would carry a version it
    never saw (auto-1222-231329, 2026-12-23)."""
    _repo, shas, store = world
    body = _body(shas[0])
    monkeypatch.setattr(verdicts, "rules_version", lambda: "new")
    with pytest.raises(verdicts.VerdictRefused, match="other rules"):
        verdicts.record(HOLDER, ORG, body)
    assert store == {}


def test_the_rules_have_a_version():
    """Changed the text? Then run tools/disclosure/checks/scanner_text.py. Did a
    rule change? Give "rules" in the text a new version too, so that everything
    is judged again by it. Then put the new digest here."""
    import hashlib
    text = (primer.SCANNER_DIR / "prompt.md").read_bytes()
    assert (verdicts.rules_version(), hashlib.sha256(text).hexdigest()[:16]) == ("2026-12-23.5", "a4ea93373ed6a9f5")


def test_the_check_of_the_text_reports_a_miss(capsys):
    from tools.disclosure.checks import scanner_text
    wanted = {commit: want for _name, want, commit in scanner_text.CASES}
    assert scanner_text.main(["--runs", "2"], asked=lambda commit, *_a: wanted[commit]) == 0
    assert scanner_text.main(["--runs", "2"], asked=lambda *_a: "clear") == 1
    assert scanner_text.main(["--runs", "2"], asked=lambda *_a: None) == 1
    assert "a machine's key in the message" in capsys.readouterr().out


def test_the_check_of_the_text_does_not_spend_without_being_asked(capsys):
    from tools.disclosure.checks.scanner_text import too_dear

    def unread():
        raise AssertionError("the balance was read for a small run")
    assert too_dear(40, False, unread) == ""
    assert "asked first" in too_dear(300, False, unread)
    assert too_dear(100, False, lambda: 4.0) == "" and "$4.00 is left" in capsys.readouterr().out
    assert "less than half" in too_dear(100, False, lambda: 1.5)
    assert "less than half" in too_dear(300, True, lambda: 4.0)


def test_a_session_cannot_write_one_as_a_setting():
    from tools.graph.schemas.registry import declared_writer
    assert declared_writer(verdicts.DISCLOSURE_VERDICT_SET_ID) == "dashboard"
    with settings_ops.generic_write():              # what `graph set add` is, from any session
        with pytest.raises(settings_ops.ProtectedSettingError, match="written only by the dashboard"):
            settings_ops.add_setting(verdicts.DISCLOSURE_VERDICT_SET_ID, 1, "empty." + "a" * 64,
                                     {"verdict": "clear"}, org=ORG)


def test_an_ordinary_sessions_token_is_refused_by_the_route(world):
    from starlette.applications import Starlette
    from starlette.middleware import Middleware
    from starlette.routing import Route
    from starlette.testclient import TestClient

    from tools.dashboard import api_auth, server

    _repo, shas, store = world
    caller = {}

    class Identity:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http" and caller.get("is"):
                scope.setdefault("state", {})["api_principal"] = caller["is"]
            await self.app(scope, receive, send)

    app = Starlette(routes=[Route("/api/disclosure/verdict", server.api_disclosure_verdict, methods=["POST"])],
                    middleware=[Middleware(Identity)])
    kinds = api_auth.ApiPrincipalKind
    with TestClient(app) as client:
        for principal in (None, api_auth.ApiPrincipal(kinds.ORG_SESSION, subject="auto-1", org=ORG),
                          api_auth.ApiPrincipal(kinds.OPERATOR_COOKIE)):
            caller["is"] = principal
            assert client.post("/api/disclosure/verdict", json=_body(shas[0])).status_code == 403
        assert store == {}
        caller["is"] = api_auth.ApiPrincipal(kinds.ORG_SESSION, subject=HOLDER, org=ORG)
        assert client.post("/api/disclosure/verdict", json=_body(shas[0])).status_code == 200
        assert client.post("/api/disclosure/verdict", json=_body(shas[1], findings=STOP)).status_code == 400


def test_only_the_organizations_sessions_and_the_operator_read_them(world, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from tools.dashboard import api_auth, server

    repo, shas, store = world
    key = scan_key(repo, shas[0])
    store[key] = {"verdict": "clear", "rubric": verdicts.rules_version()}
    kinds = api_auth.ApiPrincipalKind

    def ask(principal, body):
        monkeypatch.setattr(api_auth, "principal_from_request", lambda _r: principal)
        monkeypatch.setattr(api_auth, "require_authenticated_api_caller", lambda _r: None)

        async def raw():
            return json.dumps(body).encode()

        reply = asyncio.run(server.api_disclosure_verdicts(SimpleNamespace(body=raw)))
        return reply.status_code, json.loads(reply.body)

    ours = api_auth.ApiPrincipal(kinds.ORG_SESSION, subject="auto-1", org=ORG)
    assert ask(ours, {"keys": [key, scan_key(repo, shas[1])]}) == (200, {"verdicts": {key: {
        "verdict": "clear", "rubric": verdicts.rules_version(), "again": False,
        "waits_for_second": False, "queued": True}}, "waiting": [key, scan_key(repo, shas[1])]})
    store[key] = {"verdict": "blocked", "rubric": "older"}
    assert ask(ours, {"keys": [key]})[1]["verdicts"][key]["again"] is True
    assert ask(api_auth.ApiPrincipal(kinds.OPERATOR_COOKIE), {"keys": [key]})[0] == 200
    assert ask(api_auth.ApiPrincipal(kinds.ORG_SESSION, subject="auto-1", org="acme"), {"keys": [key]})[0] == 403
    for body in ({}, {"keys": "x"}, {"keys": ["not a key"]}, []):
        assert ask(ours, body)[0] == 400


# ── the check before publishing ─────────────────────────────────────────────


def _queued():
    return [json.loads(job["payload"]) for job in list_jobs(status="pending", job_type="disclosure_scan")]


def test_clear_commits_may_be_published_and_queue_nothing(world):
    repo, shas, _store = world
    for sha in shas[:2]:
        verdicts.record(HOLDER, ORG, _body(sha))
    assert verdicts.unclear(repo, "autonomy", shas[:2], ORG, "auto-9") == []
    assert _queued() == []


def test_a_stopped_commit_says_why(world):
    repo, shas, _store = world
    verdicts.record(HOLDER, ORG, _body(shas[0], "blocked", STOP))
    [line] = verdicts.unclear(repo, "autonomy", shas[:1], ORG, "auto-9")
    assert shas[0][:12] in line and "BLOCKER C7 at a.py:1: a real report" in line


def test_an_unchecked_commit_is_refused_and_its_check_queued_once(world):
    repo, shas, _store = world
    for _again in range(2):
        lines = verdicts.unclear(repo, "autonomy", shas, ORG, "auto-9")
        assert len(lines) == 3 and all("not checked" in line for line in lines)
    [job] = _queued()                       # the first two are being scanned already
    assert [c["sha"] for c in job["commits"]] == [shas[2]]
    assert (job["session"], job["clone_session"]) == ("auto-author-c", "auto-9")
    assert primer._checked(job)["clone_session"] == "auto-9"


def test_a_job_is_bounded_by_what_there_is_to_read(world, monkeypatch):
    from tools.disclosure import batches
    repo, _shas, _store = world
    sizes = {"a": 60, "b": 60, "c": 40, "d": 900, "e": 10, "f": 10, "g": 10}
    monkeypatch.setattr(batches, "_characters", lambda _repo, sha: sizes[sha])
    monkeypatch.setattr(batches, "JOB_CHARACTERS", 150)
    cut = lambda: ["".join(sha for sha, _k in job) for job in batches.batches(repo, [(n, "") for n in sizes])]  # noqa: E731
    assert cut() == ["ab", "c", "d", "efg"]             # in order, and a large one alone
    monkeypatch.setattr(batches, "JOB_COMMITS", 2)
    assert cut() == ["ab", "c", "d", "ef", "g"]
    assert batches.batches(repo, []) == []


def test_only_this_operators_own_dashboards_verdicts_count(world, monkeypatch):
    monkeypatch.undo()
    rows = [({"key": k, "payload": json.dumps({"verdict": "clear"})}, who, False)
            for k, who in (("ours", "me"), ("theirs", "a co-member"), ("forged", None))]
    monkeypatch.setattr(jobs, "_read_rows", lambda *_a: ("genesis", rows))
    monkeypatch.setattr(jobs, "operator_persona", lambda _g: "me")
    assert set(verdicts.read(["ours", "theirs", "forged"], ORG)) == {"ours"}
    monkeypatch.setattr(jobs, "operator_persona", lambda _g: None)
    assert verdicts.read(["ours", "theirs", "forged"], ORG) == {}


# ── asking for a scan, through the real route ───────────────────────────────


@pytest.fixture
def dashboard(world, monkeypatch):
    """The real librarian and verdict routes, as this caller, behind the
    graph command's own call."""
    from types import SimpleNamespace

    from starlette.applications import Starlette
    from starlette.middleware import Middleware
    from starlette.routing import Route
    from starlette.testclient import TestClient

    from tools.dashboard import api_auth, server
    from tools.graph import cli

    kinds = api_auth.ApiPrincipalKind
    state = SimpleNamespace(caller=api_auth.ApiPrincipal(kinds.ORG_SESSION, subject="auto-landing", org=ORG))

    class Identity:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http":
                scope.setdefault("state", {})["api_principal"] = state.caller
            await self.app(scope, receive, send)

    app = Starlette(routes=[
        Route("/api/librarians/jobs", server.api_librarian_enqueue, methods=["POST"]),
        Route("/api/disclosure/verdicts", server.api_disclosure_verdicts, methods=["POST"]),
    ], middleware=[Middleware(Identity)])
    with TestClient(app) as client:
        state.post = lambda path, body: client.post(path, json=body)
        monkeypatch.setattr(cli, "_dashboard_json",
                            lambda method, path, payload=None, *, timeout=15: client.post(path, json=payload).json())
        monkeypatch.setattr("agents.capabilities.github.bin.worktree_repo.repo_name", lambda: "autonomy")
        monkeypatch.setenv("AUTONOMY_SESSION", "auto-landing")
        yield state


def test_graph_disclosure_scan_queues_a_job_that_will_run(world, dashboard):
    from types import SimpleNamespace

    from agents import dispatcher
    from tools.graph import disclosure_cmd

    repo, shas, _store = world
    disclosure_cmd.cmd_scan(SimpleNamespace(commits=[shas[2]], author="auto-author"))
    [job] = _queued()
    assert job == {"session": "auto-author", "clone_session": "auto-landing", "repo": "autonomy", "org": ORG,
                   "commits": [{"sha": shas[2], "key": scan_key(repo, shas[2])}]}
    assert shas[2] in dispatcher._build_librarian_prompt("disclosure_scan", job)     # as the dispatcher will


def test_a_job_runs_as_its_callers_organization_whatever_it_says(world, dashboard):
    repo, shas, _store = world
    payload = {"session": "auto-author", "repo": "autonomy", "org": "acme",
               "commits": [{"sha": shas[2], "key": scan_key(repo, shas[2])}]}
    assert dashboard.post("/api/librarians/jobs", {"job_type": "disclosure_scan", "payload": payload}).status_code == 201
    assert _queued()[0]["org"] == ORG


def test_a_scan_that_could_not_run_is_refused_when_asked(world, dashboard):
    payload = {"session": "auto-author", "repo": "autonomy", "commits": [{"sha": "0" * 40, "key": "x"}]}
    reply = dashboard.post("/api/librarians/jobs", {"job_type": "disclosure_scan", "payload": payload})
    assert reply.status_code == 400 and "not in the managed clone" in reply.json()["error"]
    assert _queued() == []
