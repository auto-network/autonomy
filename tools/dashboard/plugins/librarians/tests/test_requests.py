"""From a result to the request in Central, and from the answer to the log file."""
import json
from types import SimpleNamespace

import pytest

from tools.dashboard.approval_kind_registry import build_production_registry
from tools.dashboard.approval_service import ApprovalService, ApprovalServiceError, InMemoryApprovalStore
from tools.dashboard.plugins.librarians import central, passwords, service
from tools.dashboard.plugins.librarians.entrypoints import schemas
from tools.dashboard.plugins.librarians.passwords import redact
from tools.dashboard.plugins.librarians.tests.test_librarians import LINE, SECRET, desk, engine, found, tick  # noqa: F401 -- the fixtures

VALUE = LINE.partition(": ")[2]


@pytest.fixture
def office(desk, monkeypatch):  # noqa: F811
    """The desk with Central behind it."""
    from tools.dashboard.dao import dashboard_db
    desk.approvals = ApprovalService(registry=build_production_registry(runtimes={central.KIND: central.build_approval_runtime()}),
                                     store=InMemoryApprovalStore(), personal_root_resolver=lambda: "a" * 64)
    desk.central = central.Desk(desk.rows, approvals=lambda: desk.approvals, librarians=lambda: (passwords.SECRETS,), machine=lambda: "Alpha",
                                count=desk.runner.count, clock=lambda: desk.now)
    desk.runner.ask_operator, desk.runner.settle = desk.central.raise_for, desk.central.settle
    monkeypatch.setattr(service, "_RUNNER", desk.runner)
    monkeypatch.setattr(service, "_DESK", desk.central)
    desk.end = lambda: dashboard_db.mark_dead("auto-1-here")
    desk.searched = []
    from tools.graph import ops
    monkeypatch.setattr(ops, "redact_sessions", lambda value, word, org=None: desk.searched.append((value, word, org)) or 1)
    desk.coordinator = central.Coordinator(desk=lambda: desk.central, approvals=desk.approvals)

    def decide(approval_id, outcome, decision=None):
        from tools.dashboard.approval_service import HumanApprovalActor
        from tools.dashboard.tests.test_org_role_define_central import DECIDER
        desk.approvals.decide(approval_id, HumanApprovalActor._verified(DECIDER), outcome=outcome, decision=decision or {})
        return desk.coordinator.reconcile_exact(approval_id)
    desk.decide = decide
    tick(desk)
    return desk


def requests(d):
    return sorted({r["request"] for r in found(d).values() if r["request"]})


def review(d, approval_id):
    return d.approvals.status(approval_id).request.payload["safe_review"]


def test_one_result_is_one_request_without_the_secret(office):
    office.said(f"the note says {LINE} and more")
    tick(office)
    [rid] = requests(office)
    got = review(office, rid)
    assert (got["title"], got["yes"], got["no"], got["machine"]) == ("Password found in a session log", "Redact", "Not a password", "Alpha")
    assert dict((f["label"], f["value"]) for f in got["facts"]) == {"Session": "auto-1-here", "Date": "2 January, 03:04 UTC", "Type": "Password", "Found in": "1 session log"}
    assert VALUE not in json.dumps(office.approvals.status(rid).request.payload)
    [key] = found(office)
    assert office.central.shown(key) == "the note says password: [redacted] and more"
    tick(office)
    assert requests(office) == [rid]
    assert central.inbox_text(office.approvals.status(rid))[0] == "Password found in a session log"


def test_redact_takes_every_copy_out_of_the_log_and_moves_nothing(office):
    office.said(f"first {LINE} here")
    office.asked(f"again: {LINE}\n and in quotes \"{VALUE}\"")
    office.said("the end")
    tick(office)
    before = office.log.read_bytes()
    office.end()
    office.decide(requests(office)[0], "granted")
    after = office.log.read_bytes()
    assert len(after) == len(before) and VALUE.encode() in before and VALUE.encode() not in after
    assert [i for i, (a, b) in enumerate(zip(before.split(b"\n"), after.split(b"\n"))) if len(a) != len(b)] == []
    assert all(json.loads(line) for line in after.splitlines()) and b"the end" in after and b"in quotes" in after
    [row] = found(office).values()
    assert (row["state"], row["done"]["state"], row["done"]["words"]) == ("right", "done", "Redacted in 1 session log")
    assert office.central.operator_result(office.approvals.status(row["request"])) == {"state": "done", "words": "Redacted in 1 session log"}
    office.said("new text")
    assert tick(office) == "read" and len(found(office)) == 1       # the position still holds, and the stars are no secret
    [day] = office.rows.of(schemas.DAY_SET_ID).values()
    assert (day["found"], day["right"], day.get("wrong", 0)) == (1, 1, 0)


def test_a_running_sessions_log_is_redacted_when_it_has_ended(office):
    office.said(LINE)
    tick(office)
    office.decide(requests(office)[0], "granted")
    [row] = found(office).values()
    assert row["done"]["state"] == "begun" and VALUE.encode() in office.log.read_bytes()
    assert row["done"]["words"] == "Redacted in the search. 1 session log will be redacted when the session ends."
    assert office.searched == [(VALUE, "[redacted]", row["org"] or "personal")]
    office.end()
    tick(office)                                        # nobody taps again
    [row] = found(office).values()
    assert row["done"]["words"] == "Redacted in 1 session log" and VALUE.encode() not in office.log.read_bytes()


def test_no_password_changes_nothing_and_is_not_asked_again(office):
    office.said(LINE)
    tick(office)
    office.end()
    before = office.log.read_bytes()
    office.decide(requests(office)[0], "declined")
    [row] = found(office).values()
    assert (row["state"], row["done"]["words"]) == ("wrong", "It isn't reported again.") and office.log.read_bytes() == before
    office.said("again " + LINE)
    tick(office)
    assert len(requests(office)) == 1


def test_many_at_once_are_one_request_and_single_ones_can_be_left_out(office):
    values = [f"{word}-lantern-{n}7x" for n, word in enumerate(("copper", "violet", "harbor", "maple", "tunnel"))]
    office.said("\n".join(f"password: {v}" for v in values))
    tick(office)
    [rid] = requests(office)
    got = review(office, rid)
    assert got["title"] == "5 passwords found in session logs" and len(got["items"]) == 5 and not got["facts"]
    office.end()
    keep = got["items"][0]["finding"]
    office.decide(rid, "granted", {"items": [i["finding"] for i in got["items"][1:]]})
    rows = found(office)
    assert rows[keep]["state"] == "wrong" and sorted(r["state"] for r in rows.values()).count("right") == 4
    assert sum(v.encode() in office.log.read_bytes() for v in values) == 1
    assert "4 \u00d7 Redacted in 1 session log" in office.central.operator_result(office.approvals.status(rid))["words"]


@pytest.mark.parametrize("outcome,decision", [("granted", {"items": ["secrets:nothing"]}), ("granted", {"items": []}), ("granted", {"answer": "x"}), ("declined", {"items": ["x"]})])
def test_a_decision_names_only_what_was_asked(office, outcome, decision):
    office.said(LINE)
    tick(office)
    with pytest.raises((ApprovalServiceError, ValueError)):
        office.decide(requests(office)[0], outcome, decision)
    assert [r["state"] for r in found(office).values()] == ["asked"]


def test_an_answer_whose_event_was_missed_is_acted_on_at_the_next_run(office, monkeypatch):
    office.said(LINE)
    tick(office)
    office.end()
    monkeypatch.setattr(office.coordinator, "reconcile_exact", lambda approval_id: None)
    office.decide(requests(office)[0], "granted")
    assert VALUE.encode() in office.log.read_bytes()
    tick(office)
    assert VALUE.encode() not in office.log.read_bytes()


def test_a_log_that_has_changed_is_left_alone(office):
    office.said(LINE)
    tick(office)
    office.end()
    other = office.log.read_bytes().replace(VALUE.encode(), b"x" * len(VALUE))
    office.log.write_bytes(other)
    office.decide(requests(office)[0], "granted")
    [row] = found(office).values()
    assert row["done"]["words"] == "It no longer stood in the session logs" and office.log.read_bytes() == other
    assert office.central.shown(next(iter(found(office)))) == "It no longer stands in the log."


def test_a_request_of_another_computer_is_left_to_it(office):
    office.said(LINE)
    tick(office)
    rid = requests(office)[0]
    office.rows.all = {k: v for k, v in office.rows.all.items() if k[1] != schemas.FINDING_SET_ID}
    office.decide(rid, "granted")
    assert "acts on it" in office.central.operator_result(office.approvals.status(rid))["words"] and VALUE.encode() in office.log.read_bytes()


def test_escaped_and_nested_copies_keep_their_length(tmp_path):
    value = 'Käfer "blau"\\1987'
    path = tmp_path / "x.jsonl"
    inner = json.dumps({"password": value})
    path.write_bytes("\n".join([json.dumps({"a": value}), json.dumps({"a": value}, ensure_ascii=False), json.dumps({"a": inner}), '{"a": "other"}']).encode() + b"\n")
    before = path.read_bytes()
    assert redact.redact_file(path, value) == 3
    after = path.read_bytes()
    assert [len(x) for x in before.splitlines()] == [len(x) for x in after.splitlines()] and b"1987" not in after
    assert all(json.loads(x) for x in after.splitlines()) and redact.redact_file(path, value) == 0


def test_what_the_dialog_reads_is_the_operators_alone(office, monkeypatch):
    from starlette.applications import Starlette
    from starlette.testclient import TestClient

    from tools.dashboard import api_auth, fleet_machines
    from tools.dashboard.plugins.librarians.entrypoints import api
    office.said(f"try {SECRET} there, {LINE}")
    tick(office)
    [key] = found(office)
    monkeypatch.setattr(fleet_machines, "other_machines", lambda: [])
    for kind, status in ((api_auth.ApiPrincipalKind.OPERATOR_COOKIE, 200), (api_auth.ApiPrincipalKind.REMOTE_MACHINE, 200),
                         (api_auth.ApiPrincipalKind.ORG_SESSION, 403), (api_auth.ApiPrincipalKind.LOCAL_SESSION, 403)):
        monkeypatch.setattr(api.api_auth, "principal_from_request", lambda request, kind=kind: SimpleNamespace(kind=kind))
        got = TestClient(Starlette(routes=api.routes)).get(f"/api/librarians/shown/{key}")
        assert got.status_code == status and VALUE not in got.text
    monkeypatch.setattr(api.api_auth, "principal_from_request", lambda request: SimpleNamespace(kind=api_auth.ApiPrincipalKind.OPERATOR_COOKIE))
    assert TestClient(Starlette(routes=api.routes)).get("/api/librarians/shown/secrets:none").status_code == 404
