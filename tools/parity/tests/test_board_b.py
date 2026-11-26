"""Board B's driver (auto-u5na6; graph://5fcef92a-617 §7 "Driver", D2, D3):
the merge and gap rules on fixture files, and a run against a fake
dashboard (launch, the run and token messages, polling, crosstalk arrival,
stop). No session is really launched (that is E0.4)."""

from __future__ import annotations

import http.server
import json
import threading
import urllib.parse
from pathlib import Path

import pytest

from tools.parity import board_b, probe

COLUMNS = board_b.COLUMNS


def _doc(session, run_id="r1", **overrides):
    """A probe result with every row green (crosstalk_in carrying *token*)."""
    rows = []
    for name in probe.DEFAULT_ROWS:
        value = {"primer_facts": {"home_machine": "Home", "launched_by": "local"},
                 "gh": "autonomy"}.get(name)
        rows.append(probe.row(name, True, value, 0, ""))
    for name, change in overrides.items():
        rows = [{**r, **change} if r["row"] == name else r for r in rows]
    return {"v": 1, "run_id": run_id, "session": session, "rows": rows}


def _all_green():
    return {col: _doc(f"s-{col}") for col in COLUMNS}


def _cell(table, row, col):
    return table[row][col]


# ── merge and gap rules ─────────────────────────────────────────────────────

def test_every_row_green_in_every_column_has_no_violation(tmp_path):
    out = tmp_path / "board-b.md"
    assert board_b.judge(_all_green(), {}, out, "r1") == 0
    text = out.read_text()
    assert f"**{len(probe.DEFAULT_ROWS)}/{len(probe.DEFAULT_ROWS)} rows at parity.**" in text
    assert "| | row | Home | SJC-2 | VM | gap / differences |" in text


def test_a_red_cell_without_a_gap_is_a_violation_d2(tmp_path):
    results = _all_green()
    results["VM"] = _doc("s-VM", bd={"ok": False, "rc": 69, "stderr": "bd: not available"})
    table = board_b.cells(results)
    assert not _cell(table, "bd", "VM")["ok"] and _cell(table, "bd", "Home")["ok"]
    problems = board_b.violations(table, {})
    assert problems == ["REGRESSED bd [VM]: rc 69: bd: not available"]
    assert board_b.judge(results, {}, tmp_path / "b.md") == 1


def test_a_red_cell_with_its_gap_passes_and_names_the_bead(tmp_path):
    results = _all_green()
    results["VM"] = _doc("s-VM", bd={"ok": False, "rc": 69, "stderr": "no"})
    out = tmp_path / "b.md"
    assert board_b.judge(results, {"bd": {"VM": "auto-2l9hx"}}, out) == 0
    line = next(l for l in out.read_text().splitlines() if "| bd |" in l)
    assert "🔴" in line and "✓ | ✓ | ✗" in line and "VM: auto-2l9hx" in line


def test_a_green_cell_that_keeps_a_gap_is_a_violation_d3(tmp_path):
    problems = board_b.violations(board_b.cells(_all_green()), {"gh": {"VM": "auto-elc3o"}})
    assert problems == ["NOW AT PARITY, delete its gap (auto-elc3o): gh [VM]"]


def test_a_gap_for_another_column_does_not_excuse_this_one():
    results = _all_green()
    results["SJC-2"] = _doc("s-2", docker={"ok": False, "rc": 1, "stderr": "x"})
    problems = board_b.violations(board_b.cells(results), {"docker": {"VM": "auto-x"}})
    assert "REGRESSED docker [SJC-2]: rc 1: x" in problems
    assert "NOW AT PARITY, delete its gap (auto-x): docker [VM]" in problems


def test_a_value_that_differs_from_homes_is_red_in_that_column(tmp_path):
    results = _all_green()
    results["VM"] = _doc("s-VM", primer_facts={"value": {"home_machine": "SJC-3",
                                                         "launched_by": "local"}})
    table = board_b.cells(results)
    assert _cell(table, "primer_facts", "Home")["ok"] and _cell(table, "primer_facts", "SJC-2")["ok"]
    assert not _cell(table, "primer_facts", "VM")["ok"]
    out = tmp_path / "b.md"
    board_b.judge(results, {}, out)
    line = next(l for l in out.read_text().splitlines() if "| primer_facts |" in l)
    assert "values Home=" in line and "'SJC-3'" in line


def test_a_column_with_no_result_is_red_in_every_row_with_its_reason():
    results = {"Home": _doc("s-h"), "SJC-2": _doc("s-2"), "VM": None}
    table = board_b.cells(results, {"VM": "launch refused: 409 host-at-capacity"})
    assert all(not table[r]["VM"]["ok"] for r in probe.DEFAULT_ROWS)
    assert table["bd"]["VM"]["why"] == "launch refused: 409 host-at-capacity"


def test_merge_reads_fixture_files_and_the_gaps_file(tmp_path):
    for col, doc in _all_green().items():
        (tmp_path / f"{col}.json").write_text(json.dumps(doc))
    (tmp_path / "gaps.json").write_text(json.dumps({"worktree": {"VM": "auto-smc8m"}}))
    out = tmp_path / "board-b.md"
    rc = board_b.main(["merge", "--home", str(tmp_path / "Home.json"),
                       "--sjc2", str(tmp_path / "SJC-2.json"), "--vm", str(tmp_path / "VM.json"),
                       "--gaps", str(tmp_path / "gaps.json"), "--out", str(out)])
    assert rc == 1 and "NOW AT PARITY, delete its gap (auto-smc8m): worktree [VM]" in out.read_text()


def test_the_checked_in_gaps_file_is_rows_by_columns():
    # Empty until the real G1 run records its gaps (Pass B cb73: none seeded).
    gaps = board_b.load_gaps(board_b.GAPS)
    assert isinstance(gaps, dict) and set(gaps) <= set(probe.DEFAULT_ROWS)
    assert all(set(by_col) <= set(COLUMNS) and all(str(b).startswith("auto-")
                                                   for b in by_col.values())
               for by_col in gaps.values())


def test_the_driver_rows_and_smallest_vm_match_their_sources():
    from tools.network import session_grant

    assert board_b.ROWS == probe.DEFAULT_ROWS
    assert board_b.SMALLEST_VM == min(session_grant.MACHINE_TYPES,
                                      key=lambda t: (t["vcpu"], t["mem_mib"]))


# ── a run against a fake dashboard ──────────────────────────────────────────

BEARER = "Bearer tok-driver"


class FakeDashboard:
    """The routes the driver calls, with their authentication: CrossTalk
    (send, log) takes the driver session's bearer only; launches, stops and
    output reads take the operator's cookie when *operator_cookie* is set
    (else the bearer). Each launched session plays its agent: on
    ``board-b-run`` it writes its probe result and sends the driver its
    crosstalk_out (a delivered log entry); on ``board-b-token`` it records
    the token as the probe does (ok only when it is the run id)."""

    def __init__(self, refuse=(), never_answer=(), wrong_token=(), never_token=(),
                 operator_cookie=None, bearer_ok_for_operator=False):
        self.refuse, self.never_answer = set(refuse), set(never_answer)
        self.wrong_token, self.never_token = set(wrong_token), set(never_token)
        self.operator_cookie = operator_cookie
        #: The operator routes also take the driver's bearer (a dashboard
        #: that would launch on it): what must not be sent there.
        self.bearer_ok_for_operator = bearer_ok_for_operator
        self.creates, self.sent, self.killed, self.log = [], [], [], []
        self.results: dict[str, dict] = {}
        self.column_of: dict[str, str] = {}
        self.refused_auth = []

    def column(self, body):
        return "VM" if body.get("backend") == "microvm" else (
            "SJC-2" if body.get("machine") else "Home")

    def _authorized(self, kind, headers):
        if kind == "session":
            return headers.get("Authorization") == BEARER
        if self.bearer_ok_for_operator and headers.get("Authorization") == BEARER:
            return True
        if self.operator_cookie:
            return self.operator_cookie in (headers.get("Cookie") or "") \
                and not headers.get("Authorization")
        return headers.get("Authorization") == BEARER

    def handle(self, method, path, body, headers):
        url = urllib.parse.urlparse(path)
        kind = "session" if url.path.startswith("/api/crosstalk/") else "operator"
        if not self._authorized(kind, headers):
            self.refused_auth.append((method, url.path))
            return 401, {"error": "not authorized"}
        if (method, url.path) == ("POST", "/api/session/create"):
            self.creates.append(body)
            col = self.column(body)
            if col in self.refuse:
                return 409, {"error": "host-at-capacity", "refusal": "host-at-capacity"}
            name = f"auto-{col.lower()}"
            self.column_of[name] = col
            return 202, {"tmux_name": name}
        if method == "GET" and url.path.endswith("/output/parity/board-b.json"):
            name = url.path.split("/")[3]
            doc = self.results.get(name)
            return (200, doc) if doc else (404, {"error": "file not found"})
        if (method, url.path) == ("POST", "/api/crosstalk/send"):
            self.sent.append((body["target"], body["message"]))
            name, words = body["target"], body["message"].split()
            col = self.column_of[name]
            if words[0] == "board-b-run" and col not in self.never_answer:
                run_id, driver = words[1], words[2]
                self.results[name] = _doc(name, run_id)
                self.log.append({"sender_session": name, "target_session": driver,
                                 "message": f"board-b {run_id} {name}", "delivered": 1})
            elif words[0] == "board-b-token" and name in self.results \
                    and col not in self.never_token:
                token = "not-it" if col in self.wrong_token else words[1]
                ok = token == self.results[name]["run_id"]
                for r in self.results[name]["rows"]:
                    if r["row"] == "crosstalk_in":
                        r.update(ok=ok, value=token, rc=0 if ok else 1)
            return 200, {"ok": True}
        if method == "GET" and url.path == "/api/crosstalk/log":
            return 200, {"messages": list(self.log)}
        if method == "POST" and url.path.startswith("/api/terminal/") and url.path.endswith("/kill"):
            self.killed.append(url.path.split("/")[3])
            return 200, {"status": "killed"}
        return 404, {"error": "no route"}


@pytest.fixture
def serve():
    servers = []

    def start(fake):
        class Handler(http.server.BaseHTTPRequestHandler):
            def _do(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n)) if n else None
                status, out = fake.handle(self.command, self.path, body, self.headers)
                raw = json.dumps(out).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST = _do

            def log_message(self, *a):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_address[1]}"

    yield start
    for s in servers:
        s.shutdown()


@pytest.fixture(autouse=True)
def driver_bearer(monkeypatch):
    monkeypatch.setenv("CROSSTALK_TOKEN", "tok-driver")


def _run(api, tmp_path, *extra, gaps=None):
    (tmp_path / "gaps.json").write_text(json.dumps(gaps or {}))
    return board_b.main(["run", "--api", api, "--vm-host", "f3" * 32,
                         "--driver", "auto-driver", "--run-id", "r9",
                         "--poll", "0.05", "--column-timeout", "2", "--token-timeout", "1",
                         "--gaps", str(tmp_path / "gaps.json"),
                         "--out", str(tmp_path / "board-b.md"), *extra])


def test_a_run_launches_three_columns_collects_and_stops_them(serve, tmp_path):
    fake = FakeDashboard()
    assert _run(serve(fake), tmp_path) == 0
    home, sjc2, vm = fake.creates
    assert home == {"project": "autonomy-developer", "primer": board_b.PRIMER}
    assert sjc2 == {**home, "machine": "SJC-2"}
    assert vm == {**home, "backend": "microvm", "host": "f3" * 32,
                  "size": {"vcpu": 16, "mem_mib": 16384}}
    for name in ("auto-home", "auto-sjc-2", "auto-vm"):
        msgs = [m for t, m in fake.sent if t == name]
        assert msgs[0] == "board-b-run r9 auto-driver"
        assert "board-b-token r9" in msgs                      # the run id (§7)
    assert sorted(fake.killed) == ["auto-home", "auto-sjc-2", "auto-vm"]
    assert fake.refused_auth == []
    text = (tmp_path / "board-b.md").read_text()
    assert f"**{len(probe.DEFAULT_ROWS)}/{len(probe.DEFAULT_ROWS)} rows at parity.**" in text


def test_a_refused_launch_is_a_red_column_and_the_others_still_run(serve, tmp_path):
    fake = FakeDashboard(refuse={"VM"})
    assert _run(serve(fake), tmp_path) == 1
    text = (tmp_path / "board-b.md").read_text()
    assert "launch refused: 409" in text and "REGRESSED bd [VM]" in text
    assert sorted(fake.killed) == ["auto-home", "auto-sjc-2"]


def test_a_column_that_never_answers_times_out_red(serve, tmp_path):
    fake = FakeDashboard(never_answer={"SJC-2"})
    assert _run(serve(fake), tmp_path) == 1
    text = (tmp_path / "board-b.md").read_text()
    assert "no result within 2s" in text
    runs = [m for t, m in fake.sent if t == "auto-sjc-2"]
    assert runs == ["board-b-run r9 auto-driver"]           # sent once (the handshake)
    assert "auto-sjc-2" in fake.killed


def test_crosstalk_in_counts_only_with_the_token_this_run_sent(serve, tmp_path):
    fake = FakeDashboard(wrong_token={"VM"})
    assert _run(serve(fake), tmp_path) == 1
    assert "REGRESSED crosstalk_in [VM]" in (tmp_path / "board-b.md").read_text()


@pytest.mark.parametrize("entry", [
    None,                                                          # nothing arrived
    {"sender_session": "auto-someone-else", "delivered": 1},       # matching text, another sender
    {"target_session": "auto-other-driver", "delivered": 1},       # sent elsewhere
    {"delivered": 0},                                              # not delivered
    "no-delivered-field",                                          # does not say delivered
])
def test_crosstalk_out_counts_only_a_delivered_entry_from_that_column_to_the_driver(
        serve, tmp_path, entry):
    fake = FakeDashboard()
    real = fake.handle

    def log(method, path, body, headers):
        out = real(method, path, body, headers)
        if path.startswith("/api/crosstalk/log"):
            if entry == "no-delivered-field":
                msgs = [{k: v for k, v in m.items() if k != "delivered"}
                        for m in out[1]["messages"]]
            else:
                msgs = [] if entry is None else [{**m, **entry} for m in out[1]["messages"]]
            return 200, {"messages": msgs}
        return out

    fake.handle = log
    assert _run(serve(fake), tmp_path) == 1
    text = (tmp_path / "board-b.md").read_text()
    assert all(f"REGRESSED crosstalk_out [{col}]" in text for col in COLUMNS)


def test_the_column_deadline_bounds_the_token_wait_too(serve, tmp_path):
    """The first result does not restart the column's clock: a token that
    never comes ends the column at its 2 s bound, not 2 s + the token wait."""
    import time

    fake = FakeDashboard(never_token={"VM"})
    (tmp_path / "gaps.json").write_text("{}")
    start = time.monotonic()
    rc = board_b.main(["run", "--api", serve(fake), "--vm-host", "f3" * 32,
                       "--driver", "auto-driver", "--run-id", "r9", "--poll", "0.05",
                       "--column-timeout", "2", "--token-timeout", "30",
                       "--gaps", str(tmp_path / "gaps.json"), "--out", str(tmp_path / "b.md")])
    assert rc == 1 and time.monotonic() - start < 6
    assert "REGRESSED crosstalk_in [VM]" in (tmp_path / "b.md").read_text()


def test_the_gaps_rule_applies_to_a_run(serve, tmp_path):
    fake = FakeDashboard()
    assert _run(serve(fake), tmp_path, gaps={"gh": {"VM": "auto-elc3o"}}) == 1
    assert "NOW AT PARITY, delete its gap (auto-elc3o): gh [VM]" in \
        (tmp_path / "board-b.md").read_text()


def test_a_cookie_jar_carries_the_operator_calls_and_the_bearer_carries_crosstalk(serve,
                                                                                 tmp_path):
    jar = tmp_path / "jar"
    # As `graph session-auth` writes it (tools/graph/cli.py), but not
    # secure-only: the fake dashboard speaks plain HTTP.
    import time

    jar.write_text("# Netscape HTTP Cookie File\n#HttpOnly_127.0.0.1\tFALSE\t/\tFALSE\t"
                   f"{int(time.time()) + 3600}\tdash\tsid-1\n")
    fake = FakeDashboard(operator_cookie="dash=sid-1")
    assert _run(serve(fake), tmp_path, "--cookie-jar", str(jar)) == 0, \
        (tmp_path / "board-b.md").read_text()
    assert fake.refused_auth == [] and len(fake.creates) == 3 and len(fake.killed) == 3
    assert any(m.startswith("board-b-token") for _t, m in fake.sent)


def test_with_an_operator_cookie_jar_the_launches_never_go_with_the_bearer(serve, tmp_path):
    """The operator calls go with the cookie jar alone: the driver's bearer
    never reaches a launch, even where the dashboard would accept it (with a
    jar whose cookie it refuses, the launches are refused, not made on the
    bearer)."""
    import time

    jar = tmp_path / "jar"
    jar.write_text("# Netscape HTTP Cookie File\n#HttpOnly_127.0.0.1\tFALSE\t/\tFALSE\t"
                   f"{int(time.time()) + 3600}\tdash\tnot-the-session\n")
    fake = FakeDashboard(operator_cookie="dash=sid-1", bearer_ok_for_operator=True)
    assert _run(serve(fake), tmp_path, "--cookie-jar", str(jar)) == 1
    assert ("POST", "/api/session/create") in fake.refused_auth and fake.creates == []
def test_only_the_compared_rows_compare_values_across_columns():
    results = _all_green()
    for col in COLUMNS:
        results[col] = _doc(f"s-{col}", crosstalk_in={"value": f"token-{col}"})
    table = board_b.cells(results)
    assert all(table["crosstalk_in"][col]["ok"] for col in COLUMNS)
    assert board_b.COMPARED == ("primer_facts", "gh")


def test_the_default_primer_is_the_published_board_b_probe_note(serve, tmp_path):
    fake = FakeDashboard()
    (tmp_path / "gaps.json").write_text("{}")
    board_b.main(["run", "--api", serve(fake), "--vm-host", "f3" * 32, "--driver", "auto-driver",
                  "--run-id", "r9", "--poll", "0.05", "--column-timeout", "2",
                  "--token-timeout", "1", "--gaps", str(tmp_path / "gaps.json"),
                  "--out", str(tmp_path / "board-b.md")])
    assert {c["primer"] for c in fake.creates} == {"graph://e33679c6-a0e"}
