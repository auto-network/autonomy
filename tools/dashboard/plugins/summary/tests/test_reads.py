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
