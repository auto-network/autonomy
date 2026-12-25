"""What a read costs must not grow with everything ever written. Each test
counts the reads or the rows whose signature is checked, and holds the answer
to the one the plain way gives. Real signed Settings, invented rows."""
import pytest

from tools.dashboard import jobs
from tools.dashboard.plugins.summary import runtime
from tools.dashboard.plugins.summary.entrypoints.schemas import MESSAGE_SET_ID, SUCCESSOR_SET_ID
from tools.dashboard.plugins.summary.tests.test_old_cards import ORG, aged, card, iso, org, page  # noqa: F401  (fixtures)


@pytest.fixture
def reads(monkeypatch):
    """[(set, rows whose signature was checked)] since the last clear()."""
    seen, read = [], jobs._read_rows

    def counted(org, set_id, clause, params):  # noqa: F811
        genesis, rows = read(org, set_id, clause, params)
        seen.append((set_id, len(rows)))
        return genesis, rows
    monkeypatch.setattr(jobs, "_read_rows", counted)
    return seen


def times(reads, set_id):
    return sum(1 for s, _n in reads if s == set_id)


def handed_over(old, new, named=False):
    runtime.succession().store.write(ORG, f"{old}@tag", {"ref": f"{old}@alpha", "to": f"{new}@alpha", "tag": "tag", "taken_at": iso(0), "by_name": named})


def test_the_handovers_are_read_once_for_all_messages(page, reads, monkeypatch):  # noqa: F811
    monkeypatch.setattr(runtime, "_COMMENTS", None)         # one of its own, and none left behind
    mail = runtime.message_service()
    for i in range(12):
        place = {"kind": "overview" if i % 3 == 0 else "section", "ref": "x", "about": ""}
        mail.store.write(ORG, f"s{i % 4}@tag:m{i}", {"to": f"s{i % 4}@alpha", "text": "x", "place": place, "at": iso(0), "delivery": "delivered"})
    handed_over("s1", "s2")                                 # taken over: not for the overview
    handed_over("s2", "s9", named=True)
    plain = {k: mail._join(ORG, r, None)["to"] for k, r in mail.store.rows(ORG)}
    assert {"s0@alpha", "s1@alpha", "s3@alpha", "s9@alpha"} == set(plain.values())
    for read in (mail.current, mail.view):
        reads.clear()
        assert {k: r["to"] for k, r in read(ORG)} == plain
        assert times(reads, SUCCESSOR_SET_ID) == 1
    for ask in (lambda: mail.unanswered(ORG, "s9@alpha"), lambda: mail.sent(ORG, "a-number-of-theirs", "x"), lambda: runtime.comment_service().tick(ORG, "@tag:")):
        reads.clear()
        ask()
        assert times(reads, SUCCESSOR_SET_ID) == 1


def test_the_handovers_are_read_once_for_all_requests(page, reads, monkeypatch):  # noqa: F811
    monkeypatch.setattr(runtime, "_ASKED", None)
    svc = runtime.asked_service()
    for i in range(6):
        svc.store.write(ORG, f"s{i}@tag:r{i}", {"session_ref": f"s{i}@alpha", "line": "A box", "words": "a box", "at": iso(0), "updated_at": iso(0)})
    handed_over("s1", "s2")
    reads.clear()
    assert sorted(v["ref"] for v in svc.view(ORG)) == ["s0@alpha", "s2@alpha", "s2@alpha", "s3@alpha", "s4@alpha", "s5@alpha"]
    assert times(reads, SUCCESSOR_SET_ID) == 1


@pytest.fixture
def requests(page, monkeypatch):  # noqa: F811
    """Lines of every kind, new and old, in a store and beside one that leaves nothing out."""
    from tools.dashboard.plugins.summary import asked

    monkeypatch.setattr(runtime, "_ASKED", None)
    svc = runtime.asked_service()
    landed = ({"p-old": iso(50), "p-new": iso(3)}, {"p-waits": iso(40)}, {"p-gone": iso(45)})
    svc.code = type("Code", (), {"read": lambda self: landed})()
    svc.tasks = asked.Tasks(lambda org, ids: {i: "closed" if "closed" in i else "open" for i in ids})  # noqa: F811

    def add(rid, days, updated=None, **more):
        svc.store.write(ORG, f"s1@tag:{rid}", {"session_ref": "s1@alpha", "line": rid, "words": rid, "at": iso(days),
                                               "updated_at": iso(days if updated is None else updated), **more})

    def commits(*patches):
        return [{"id": "c", "patch": p} for p in patches]
    for age, days in (("new", 2), ("old", 60)):
        add(f"{age}-heard", days)
        add(f"{age}-declined", days, declined="no")
        add(f"{age}-done", days, result="yes")
        add(f"{age}-repeats", days, same_as="old-heard")
        add(f"{age}-live", days, commits=commits("p-old"))
        add(f"{age}-live-since-days", days, commits=commits("p-old", "p-new"))
        add(f"{age}-one-piece", days, commits=commits("p-old", "p-other"))
        add(f"{age}-built", days, commits=commits("p-waits"))
        add(f"{age}-taken-out", days, commits=commits("p-gone"))
        add(f"{age}-begun", days, begun=iso(days), commits=commits("p-old"))
        add(f"{age}-task-open", days, bead="x-open", commits=commits("p-old"))
        add(f"{age}-task-closed", days, bead="x-closed", commits=commits("p-old"))
    add("old-declined-today", 60, 0, declined="no")
    add("old-said-of-late", 60, result="yes", said_at=iso(70))
    svc.refresh_tasks(ORG)
    every = runtime._SetStore(svc.store.set_id)             # reads all of them, as it was before
    plain = asked.AskedService(every, code=svc.code, tasks=svc.tasks, message=svc.message, follow=svc.follow)
    return svc, plain, add


def test_finished_requests_are_not_read_and_the_page_says_the_same(requests, reads):
    svc, plain, add = requests
    was = plain.view(ORG)
    left_out = {"old-declined", "old-done", "old-live", "old-said-of-late", "old-task-closed"}
    assert {v["id"] for v in was} == {k.split(":")[1] for k, _r in plain.store.rows(ORG)} - left_out - {"new-repeats", "old-repeats"}
    reads.clear()
    assert svc.view(ORG) == was
    checked = dict(reads)[svc.store.set_id]
    assert checked == len(was) + 1                          # and the one whose task only the tracker knows
    for i in range(20):
        add(f"done{i}", 60, result="yes")
        add(f"live{i}", 60, commits=[{"id": "c", "patch": "p-old"}])
    reads.clear()
    assert svc.view(ORG) == was and dict(reads)[svc.store.set_id] == checked
    reads.clear()
    svc.refresh_tasks(ORG)
    assert dict(reads)[svc.store.set_id] == 4               # those with a task


def test_one_request_is_found_by_its_id_however_old_it_is(requests, reads, monkeypatch):
    svc, plain, _add = requests
    for rid in ("old-done", "new-repeats", "old-live", "none", "done"):
        assert svc.one(ORG, rid) == plain.one(ORG, rid)
    reads.clear()
    assert svc.one(ORG, "old-done") and dict(reads)[svc.store.set_id] == 1
    # The marks of what they put away stay while the line is there.
    from tools.dashboard.plugins.summary import lines, seen
    book = seen.SeenBook(seen.MemorySeenStore())
    monkeypatch.setattr(runtime, "_SEEN", book)
    keep = {runtime.ASKED_AWAY + "old-done": iso(60), lines.AWAY + "old-repeats": iso(60) + "/closed"}
    book.store.rows.update({**keep, runtime.ASKED_AWAY + "none": iso(60)})
    book.mark("s1@tag:q", iso(0))
    reads.clear()
    runtime.flush_seen()
    assert set(book.store.rows) == {*keep, "s1@tag:q"} and dict(reads)[svc.store.set_id] == 2


def test_only_the_newest_overview_of_a_session_is_read(page, reads, org):  # noqa: F811
    from tools.dashboard.plugins.summary import librarian
    from tools.dashboard.plugins.summary.entrypoints.schemas import OVERVIEW_SET_ID
    from tools.graph import settings_ops
    store = librarian.SettingsStore()

    def write(session, rev):
        store.write_revision(ORG, session, {"session": session, "rev": rev, "markdown": f"# {session} {rev}", "sha": "x", "at": iso(0)})
    for session, revs in (("s1", (1, 2, 9, 10, 11)), ("s10", (1, 2)), ("s", (1,))):       # names that begin alike
        for rev in revs:
            write(session, rev)
    # A later row in their name that another member's computer wrote hides nothing.
    org.signer["as"] = org.other.public_hex
    write("s1", 99)
    org.signer["as"] = org.member.public_hex
    for session, last in (("s1", 11), ("s10", 2), ("s", 1), ("nobody", None)):
        revs = store.revisions(ORG, session)
        reads.clear()
        got = store.newest(ORG, session)
        assert got == (revs[-1] if revs else None) and (got or {}).get("rev") == last
        assert sum(n for _s, n in reads) <= 2               # theirs, and the other member's
    reads.clear()
    assert {s: o["rev"] for s, o in runtime.newest_overviews(ORG).items()} == {"s1": 11, "s10": 2, "s": 1}
    assert sum(n for _s, n in reads) == 4

    db = settings_ops._open_read(ORG, OVERVIEW_SET_ID)
    try:
        plan = " ".join(r[3] for r in db.conn.execute(
            f"EXPLAIN QUERY PLAN SELECT * FROM settings WHERE set_id=? AND deprecated=0 AND {runtime._UNDER}", (OVERVIEW_SET_ID, *runtime._under("s1@tag"))))
    finally:
        db.close()
    assert "key>?" in plan and "key<?" in plan               # it goes straight to them


def test_the_live_rings_and_a_sessions_own_cards_leave_the_old_ones_unread(page, reads):  # noqa: F811
    from tools.dashboard.plugins.summary import asks
    from tools.dashboard.plugins.summary.entrypoints.schemas import ANSWER_SET_ID, ASK_SET_ID
    work = {"state": "working", "title": "x", "steps": [], "live_from": {"source": "tests", "ref": {}}}
    card(page, "lit", "answered", 1, work=work)
    card(page, "new", "answered", 1)
    for i in range(10):
        card(page, f"old{i}", "answered", 30, work=work if i % 2 else {"state": "done", "title": "x", "steps": []})
    now = page.clock()
    assert [k for k, r in page.view(ORG) if runtime.on_page(r, now) and asks.card_state(r) == "working"] == ["s1@tag:lit"]
    reads.clear()
    assert [c["key"] for c in runtime.live_cards()] == ["s1@tag:lit"]
    assert dict(reads) == {ASK_SET_ID: 2, ANSWER_SET_ID: 2}

    def put(key, **more):
        page.store.write(ORG, key, {**page.store.get(ORG, "s1@tag:new"), "ask_id": key.split(":")[1], **more})
    put("s2@tag:own")
    put("s2@tag:given", adopted_by="s3")
    put("s3@tag:taken", adopted_by="s2")
    put("s2@other:elsewhere")                               # a session of that name on another computer
    page.answers.write(ORG, "s2@tag:own", {"option": "a", "label": "Yes", "text": "Yes", "at": iso(0), "by": "op"})

    def before(session):                                    # as it was read until now
        return [(k, r) for k, r in page.view(ORG) if (r.get("adopted_by") == session if r.get("adopted_by") else k.startswith(f"{session}@tag:"))]
    for session, cards in (("s1", 12), ("s2", 2), ("s3", 1), ("s", 0)):
        reads.clear()
        got = page.of_session(ORG, f"{session}@tag", session)
        checked = dict(reads)
        assert got == before(session) and len(got) == cards
        assert checked[ASK_SET_ID] <= cards + 1             # and the one it gave away
        assert checked[ANSWER_SET_ID] <= cards


def test_a_pass_reads_the_cards_once_for_all_handovers(page, reads):  # noqa: F811
    from tools.dashboard.plugins.summary.entrypoints.schemas import ASK_SET_ID
    for q in ("early", "late"):
        card(page, q, "shown", 0)
    row = {**page.store.get(ORG, "s1@tag:early"), "history": []}
    page.store.write(ORG, "s1@tag:early", row)
    page.store.write(ORG, "s1@tag:late", {**row, "ask_id": "late", "created_at": "2099-01-01T00:00:00Z"})
    for i in range(2, 12):
        handed_over(f"s{i}", "s99")
    reads.clear()
    runtime.succession().tick(ORG)
    assert times(reads, SUCCESSOR_SET_ID) == 1 and times(reads, ASK_SET_ID) == 1
    handed_over("s1", "s99")                                # its card arrives here after the handover: moved now
    runtime.succession().tick(ORG)
    assert page.store.get(ORG, "s1@tag:early")["session_ref"] == "s99@alpha" != row["session_ref"]
    assert page.store.get(ORG, "s1@tag:late")["session_ref"] == "s1@alpha"          # asked after it: stays its own
    reads.clear()
    runtime.succession().tick(ORG)
    assert times(reads, ASK_SET_ID) == 1


def from_a_later_version(set_id, key, row):
    """A signed row with a field nobody here declares, as sync brings it."""
    import json

    from tools.graph import settings_ops
    from tools.graph.schemas import registry
    cls, was = registry.SCHEMAS[f"{set_id}#1"], None
    was = cls._field_metadata
    cls._field_metadata = {**was, "of_later": {"type": "string", "description": "x"}}
    try:
        settings_ops.upsert_by_key(set_id, 1, key, {**row, "of_later": "x"}, org=ORG)
    finally:
        cls._field_metadata = was
    db = settings_ops._open_read(ORG, set_id)
    try:
        assert "of_later" in json.loads(db.conn.execute("SELECT payload FROM settings WHERE set_id=? AND key=?", (set_id, key)).fetchone()[0])
    finally:
        db.close()


def test_a_message_of_a_later_version_is_delivered_once(page):  # noqa: F811
    mail, sent = runtime.message_service(), []
    mail.deliver, mail.hand = lambda ref, text, cid: sent.append(cid) or True, None
    from_a_later_version(MESSAGE_SET_ID, "s1@tag:m1", {"to": "s1@alpha", "text": "x", "at": iso(0.01), "delivery": "pending"})
    row = mail.store.get(ORG, "s1@tag:m1")
    assert "of_later" not in row and row["attempts"] == 0          # its own fields, with their defaults
    for _ in range(3):
        mail.tick(ORG, "@tag:")
    assert sent == ["message-s1@tag:m1"] and mail.store.get(ORG, "s1@tag:m1")["delivery"] == "delivered"


def test_one_row_that_fails_holds_up_no_other(page, monkeypatch):  # noqa: F811
    from tools.graph import settings_ops
    mail, sent = runtime.message_service(), []
    mail.hand, write = None, mail.store.write
    mail.deliver = lambda ref, text, cid: sent.append(cid) or True
    for i in range(3):
        write(ORG, f"s1@tag:m{i}", {"to": "s1@alpha", "text": "x", "at": iso(0.01), "delivery": "pending"})

    def broken(org, key, row):  # noqa: F811
        if key.endswith("m0"):
            raise ValueError("no")
        write(org, key, row)
    monkeypatch.setattr(mail.store, "write", broken)
    mail.tick(ORG, "@tag:")
    assert sent == [f"message-s1@tag:m{i}" for i in range(3)]
    # The same for the cards.
    seen_ = []
    for q in ("a", "b"):
        card(page, q, "shown", 0)
    monkeypatch.setattr(page, "_advance", lambda org, key, now, told: seen_.append(key) or 1 / 0)
    page.tick(ORG, owner="@tag:")
    assert seen_ == ["s1@tag:a", "s1@tag:b"]
    # Where nothing can be written at all, the pass ends.
    monkeypatch.setattr(mail.store, "ready", lambda org: (_ for _ in ()).throw(settings_ops.SettingsUnsigned(ORG, "", "", "no_signer")))
    for i in range(2):
        write(ORG, f"s1@tag:n{i}", {"to": "s1@alpha", "text": "x", "at": iso(0.01), "delivery": "pending"})
    sent.clear()
    with pytest.raises(settings_ops.SettingsUnsigned):
        mail.tick(ORG, "@tag:")
    assert sent == []


def test_a_reply_finds_its_message_by_the_id_however_many_there_are(page, reads):  # noqa: F811
    mail = runtime.message_service()
    for i in range(12):
        mail.store.write(ORG, f"s1@tag:m{i}", {"to": "s1@alpha", "text": "x", "at": iso(40), "delivery": "delivered"})
        aged(MESSAGE_SET_ID, f"s1@tag:m{i}", 40)
    mail.store.write(ORG, "s1@tag:later", {"to": "s1@alpha", "text": "x", "at": iso(0), "delivery": "delivered", "place": {"kind": "of a later version"}})
    mail.store.write(ORG, "s1@tag:c1", {"to": "s1@alpha", "text": "x", "at": iso(0), "comment": {"until": iso(0), "offered": []}})
    mail.handed(ORG, "s1@far:m99", {"to": "s1@alpha", "text": "x", "at": iso(0)})
    reads.clear()
    assert mail.mine(ORG, "m1", "S1@alpha")[0] == "s1@tag:m1" and dict(reads)[MESSAGE_SET_ID] == 1     # not m10, m11
    assert mail.mine(ORG, "m99", "s1@alpha")[0] == "s1@far:m99"         # its row hasn't synced yet
    assert mail.mine(ORG, "m1", "s2@alpha") is None and mail.mine(ORG, "later", "s1@alpha") is None and mail.mine(ORG, "1", "s1@alpha") is None
    assert mail.mine(ORG, "", "s1@alpha") is None and len(mail._known(ORG)) == 14
    assert mail.comment(ORG, "c1") == "s1@tag:c1" and mail.comment(ORG, "m1") == ""
    assert mail.reply(ORG, "m1", "s1@alpha", "It is done.") == {"status": "ok"}
    assert mail.message(ORG, "s1@tag:m1")["replies"][0]["text"] == "It is done."


def test_what_went_out_and_cannot_be_noted_is_sent_again_after_an_hour_at_most(page, monkeypatch):  # noqa: F811
    import time
    from tools.dashboard.plugins.summary import asks, once
    now, sent = {"t": time.time() + 60}, []        # each try is noted by the real clock, which this one must not lag behind
    mail = runtime.message_service()
    mail.clock = page.clock = lambda: now["t"]
    mail.hand, there = None, {"yes": False}

    def deliver(ref, text, cid):
        sent.append((ref, cid))
        return there["yes"]
    mail.deliver = page.deliver = deliver
    monkeypatch.setattr(asks, "DELIVERY_RETRY_S", 0)
    message, key = "s1@tag:m1", card(page, "q", "shown", 0)
    mail.store.write(ORG, message, {"to": "s1@alpha", "text": "x", "at": iso(0.001), "delivery": "pending"})
    page.answers.write(ORG, key, {"option": "a", "label": "Yes", "text": "Yes", "at": iso(0), "by": "op"})
    page.store.write(ORG, key, {**page.store.get(ORG, key), "history": []})

    def passes(n):
        sent.clear()
        for _ in range(n):
            mail.tick(ORG, "@tag:")
            page.tick(ORG, owner="@tag:")
        return sorted({r for r in sent}), len(sent)
    assert passes(2)[1] == 4                                # nobody is there: tried at every pass, as before
    there["yes"], real = True, (mail.store.write, page.store.write)

    def refused(org, key, row):  # noqa: F811
        raise OSError("disk full")
    monkeypatch.setattr(mail.store, "write", refused)
    monkeypatch.setattr(page.store, "write", refused)
    out, n = passes(4)
    assert n == 2 and [ref for ref, _c in out] == ["s1@alpha"] * 2      # each once, though neither could be noted
    now["t"] += once.AGAIN_S
    assert passes(3)[1] == 2                                # and once more after an hour
    monkeypatch.setattr(mail.store, "write", real[0])
    monkeypatch.setattr(page.store, "write", real[1])
    assert passes(2)[1] == 0                                # now it is noted, and nothing goes out for that
    assert mail.store.get(ORG, message)["delivery"] == page.store.get(ORG, key)["answer"]["delivery"] == "delivered"
    mail.pass_on(ORG, message, "s2@alpha")                  # somebody else gets it: that is another sending
    assert passes(2) == ([("s2@alpha", f"message-{message}")], 1)
