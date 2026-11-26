#!/usr/bin/env python3
"""Board B's driver (design graph://5fcef92a-617 §7 "Driver"; bead auto-u5na6,
E0.3). Run on Home, in a session that can reach its dashboard ($GRAPH_API).

    board_b.py run --vm-host <serving key> [--remote-machine SJC-2] ...
    board_b.py merge --home a.json --sjc2 b.json --vm c.json [--out board-b.md]

``run``:
1. launches three sessions through POST /api/session/create, project
   autonomy-developer, primer the "Board B probe" note (tools/parity/
   primer.md): local on Home; ``machine`` SJC-2; ``backend: microvm`` on the
   VM host at the smallest machine type;
2. sends each ``board-b-run <run_id> <driver>`` by CrossTalk (again every
   minute until its result appears), polls
   GET /api/session/<name>/output/parity/board-b.json every 10 s, then sends
   ``board-b-token <run_id>`` and re-reads until its crosstalk_in row carries
   it (at most 120 s); 10 min per column bound all of it;
3. checks each crosstalk_out arrived (a delivered CrossTalk entry from that
   column's session to the driver, ``board-b <run_id> <session>``), merges the three results into board-b.md
   in Board A's format, and applies tools/parity/gaps.json
   (``{row: {column: bead}}``): a cell that is red without a gap, or green
   with one, is a violation (D2, D3) and the exit status is 1;
4. stops the three sessions.

``merge`` does step 3 from result files. Stdlib only.

The static primer note cannot carry a run's id and driver session, and a
container create accepts no rendered primer text, so the note tells the
agent to wait for the ``board-b-run`` message (step 2).
"""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import secrets
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
COLUMNS = ("Home", "SJC-2", "VM")
GAPS = HERE / "gaps.json"
OUT = Path("/workspace/output/parity/board-b.md")
RESULT_PATH = "parity/board-b.json"
PROJECT = "autonomy-developer"
#: The "Board B probe" note (tools/parity/primer.md, published).
PRIMER = "graph://e33679c6-a0e"
#: The smallest machine type a VM is granted (tools/network/session_grant.MACHINE_TYPES).
SMALLEST_VM = {"vcpu": 16, "mem_mib": 16384}
POLL_S = 10.0
COLUMN_TIMEOUT_S = 600.0
TOKEN_TIMEOUT_S = 120.0
RUN_RESEND_S = 60.0
#: The probe's rows, in its order (tools/parity/probe.py DEFAULT_ROWS).
ROWS = ("primer_facts", "graph_api", "crosstalk_out", "crosstalk_in", "share", "bd",
        "browser", "gh", "docker", "agent_test", "vault", "worktree")
#: The rows whose value §7 compares across columns (home machine and
#: launcher; the repository name). Others' values are per column (a token).
COMPARED = ("primer_facts", "gh")


# ---- merge and gap rules (pure; unit-tested on fixture files) ----------------

def cells(results: dict, missing: dict | None = None) -> dict:
    """``{row: {column: {ok, value, why}}}`` from ``{column: result doc or
    None}``. A column with no result is red in every row, its reason from
    *missing* (``{column: why}``) when given. In a COMPARED row, a value that
    differs from Home's is red in that column."""
    out = {}
    names = list(ROWS) + sorted({r.get("row") for doc in results.values() if doc
                                 for r in doc.get("rows") or [] if r.get("row") not in ROWS})
    for name in names:
        by_col = {}
        for col in COLUMNS:
            doc = results.get(col)
            if not doc:
                by_col[col] = {"ok": False, "value": None,
                               "why": (missing or {}).get(col) or "no result"}
                continue
            r = next((r for r in doc.get("rows") or [] if r.get("row") == name), None)
            if r is None:
                by_col[col] = {"ok": False, "value": None, "why": "row missing"}
                continue
            why = "" if r.get("ok") else (f"rc {r.get('rc')}: " if r.get("rc") is not None
                                          else "") + (r.get("stderr") or "failed")
            by_col[col] = {"ok": bool(r.get("ok")), "value": r.get("value"), "why": why.strip()}
        home = by_col["Home"]["value"]
        for col in (COLUMNS[1:] if name in COMPARED else ()):
            c = by_col[col]
            if c["ok"] and by_col["Home"]["ok"] and c["value"] != home:
                c["ok"], c["why"] = False, f"value {c['value']!r} differs from Home's {home!r}"
        out[name] = by_col
    return out


def violations(table: dict, gaps: dict) -> list[str]:
    """D2: a red cell without a gap for that column. D3: a green cell that
    still carries one (delete the gap)."""
    out = []
    for name, by_col in table.items():
        for col, c in by_col.items():
            gap = (gaps.get(name) or {}).get(col)
            if not c["ok"] and not gap:
                out.append(f"REGRESSED {name} [{col}]: {c['why'] or 'red'}")
            elif c["ok"] and gap:
                out.append(f"NOW AT PARITY, delete its gap ({gap}): {name} [{col}]")
    return out


def report(table: dict, gaps: dict, run_id: str = "") -> str:
    """Board A's format: one row per probe row, a column per placement."""
    lines = ([f"# Board B {run_id}".rstrip(), ""] +
             ["| | row | " + " | ".join(COLUMNS) + " | gap / differences |",
              "|---|---|" + "---|" * len(COLUMNS) + "---|"])
    green = 0
    for name, by_col in table.items():
        row_green = all(c["ok"] for c in by_col.values())
        green += row_green
        notes = [f"{col}: {gaps[name][col]}" for col in COLUMNS if (gaps.get(name) or {}).get(col)]
        notes += [f"{col}: {c['why']}" for col, c in by_col.items() if c["why"]]
        values = {col: c["value"] for col, c in by_col.items() if c["value"] is not None}
        if name in COMPARED and len({json.dumps(v, sort_keys=True) for v in values.values()}) > 1:
            notes.append("values " + ", ".join(f"{col}={v!r}" for col, v in values.items()))
        lines.append(f"| {'🟢' if row_green else '🔴'} | {name} | "
                     + " | ".join("✓" if by_col[col]["ok"] else "✗" for col in COLUMNS)
                     + f" | {'; '.join(notes).replace('|', '/')[:600]} |")
    lines.append(f"\n**{green}/{len(table)} rows at parity.**")
    return "\n".join(lines) + "\n"


def load_gaps(path: Path) -> dict:
    try:
        gaps = json.loads(Path(path).read_text())
    except FileNotFoundError:
        return {}
    if not isinstance(gaps, dict) or not all(isinstance(v, dict) for v in gaps.values()):
        raise ValueError(f"{path}: gaps are {{row: {{column: bead}}}}")
    return gaps


def judge(results: dict, gaps: dict, out: Path, run_id: str = "",
          missing: dict | None = None) -> int:
    table = cells(results, missing)
    text = report(table, gaps, run_id)
    problems = violations(table, gaps)
    if problems:
        text += "\n" + "\n".join(f"- {p}" for p in problems) + "\n"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)
    print(text)
    return 1 if problems else 0


# ---- the dashboard ---------------------------------------------------------------

class Dashboard:
    """The dashboard's API as this session reaches it. CrossTalk goes as the
    driver session (its bearer: the send and log routes authenticate a
    session); launches, stops and output reads go with the operator's
    dashboard session when one is given (a `graph session-auth` cookie jar:
    the machine and microvm launches need operator authority), else the
    bearer."""

    def __init__(self, api: str, token: str = "", cookie_jar: str | None = None):
        self.api = api.rstrip("/")
        https = urllib.request.HTTPSHandler(context=ssl._create_unverified_context())
        self.token = token
        self.session = urllib.request.build_opener(https)
        self.operator = None
        if cookie_jar:
            jar = http.cookiejar.MozillaCookieJar(cookie_jar)
            jar.load(ignore_discard=True, ignore_expires=True)
            self.operator = urllib.request.build_opener(
                https, urllib.request.HTTPCookieProcessor(jar))

    def call(self, method: str, path: str, body=None, timeout: float = 60.0,
             operator: bool = False):
        """``(status, parsed JSON or bytes)``; status None when unreachable."""
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.api + path, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        opener = self.operator if operator and self.operator is not None else self.session
        if opener is self.session and self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        try:
            with opener.open(req, timeout=max(1.0, timeout)) as resp:
                status, raw = resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            status, raw = exc.code, exc.read()
        except (urllib.error.URLError, OSError) as exc:
            return None, str(exc).encode()
        try:
            return status, json.loads(raw)
        except ValueError:
            return status, raw

    def create(self, body: dict):
        return self.call("POST", "/api/session/create", body, operator=True)

    def result(self, name: str, timeout: float = 60.0):
        status, doc = self.call("GET", f"/api/session/{urllib.parse.quote(name)}/output/"
                                       f"{RESULT_PATH}", timeout=timeout, operator=True)
        return doc if status == 200 and isinstance(doc, dict) else None

    def send(self, target: str, message: str, timeout: float = 60.0) -> bool:
        status, _ = self.call("POST", "/api/crosstalk/send",
                              {"target": target, "message": message}, timeout=timeout)
        return status is not None and 200 <= status < 300

    def messages(self, session: str):
        status, doc = self.call("GET", "/api/crosstalk/log?" + urllib.parse.urlencode(
            {"session": session, "since": "1h", "limit": 500}))
        return (doc or {}).get("messages") or [] if status == 200 and isinstance(doc, dict) else []

    def kill(self, name: str) -> bool:
        status, _ = self.call("POST", f"/api/terminal/{urllib.parse.quote(name)}/kill", {},
                              operator=True)
        return status is not None and 200 <= status < 300


def delivered_from(messages, session: str, driver: str, text: str) -> bool:
    """Whether the CrossTalk log holds *text* sent by *session* (by its
    name, bare or as name@machine) to *driver*, marked delivered (an entry
    that does not say so is not)."""
    for m in messages:
        sender = str(m.get("sender_session") or "")
        if (m.get("message") == text and m.get("target_session") == driver
                and sender.split("@", 1)[0] == session and m.get("delivered")):
            return True
    return False


# ---- the run ----------------------------------------------------------------------

def launch_bodies(args) -> dict:
    base = {"project": args.project, "primer": args.primer}
    return {"Home": dict(base),
            "SJC-2": {**base, "machine": args.remote_machine},
            "VM": {**base, "backend": "microvm", "host": args.vm_host, "size": dict(SMALLEST_VM)}}


def run(args, dash: Dashboard, clock=time.monotonic, sleep=time.sleep) -> int:
    run_id = args.run_id or secrets.token_hex(6)
    driver = args.driver
    sessions, results, launch_errors = {}, {}, {}
    for col, body in launch_bodies(args).items():
        status, reply = dash.create(body)
        name = (reply.get("address") or reply.get("tmux_name")) if isinstance(reply, dict) else None
        if status is None or not 200 <= status < 300 or not name:
            launch_errors[col] = f"launch refused: {status} {reply!r}"[:400]
            print(f"board-b {run_id}: {col} not launched: {launch_errors[col]}", file=sys.stderr)
            continue
        sessions[col] = name
    try:
        # The token is the run id (§7: board-b-token <run_id>); the probe
        # marks its row ok only when it matches.
        pending = set(sessions)
        sent_run: dict[str, float] = {}
        token_sent: dict[str, float] = {}
        # One hard bound per column, the result, the token wait and every
        # call within it.
        deadline = {col: clock() + args.column_timeout for col in sessions}
        while pending:
            for col in sorted(pending):
                name = sessions[col]
                left = deadline[col] - clock()
                if left <= 0:
                    pending.discard(col)
                    continue
                doc = dash.result(name, timeout=min(60.0, left))
                fresh = doc if doc and doc.get("run_id") == run_id else None
                now = clock()
                if fresh is None:
                    if now - sent_run.get(col, -1e9) >= args.resend and now < deadline[col]:
                        dash.send(name, f"board-b-run {run_id} {driver}",
                                  timeout=min(60.0, deadline[col] - now))
                        sent_run[col] = now
                    continue
                results[col] = fresh
                if col not in token_sent and now < deadline[col]:
                    dash.send(name, f"board-b-token {run_id}",
                              timeout=min(60.0, deadline[col] - now))
                    token_sent[col] = now
                got = next((r for r in fresh.get("rows") or [] if r.get("row") == "crosstalk_in"),
                           {})
                if got.get("ok") and got.get("value") == run_id \
                        or now >= token_sent.get(col, now) + args.token_timeout:
                    pending.discard(col)
            if pending:
                sleep(args.poll)
        # The token row counts only with this run's token.
        for col, doc in results.items():
            for r in doc.get("rows") or []:
                if r.get("row") == "crosstalk_in" and not (r.get("ok") and r.get("value") == run_id):
                    r.update(ok=False, stderr=r.get("stderr") or f"token {run_id} not recorded")
        # crosstalk_out counts only from a delivered entry from that column's
        # session to the driver.
        log = dash.messages(driver)
        for col, doc in results.items():
            text = f"board-b {run_id} {doc.get('session')}"
            for r in doc.get("rows") or []:
                if r.get("row") == "crosstalk_out" and r.get("ok") and not delivered_from(
                        log, sessions[col], driver, text):
                    r.update(ok=False, stderr=f"no delivered {text!r} from {sessions[col]}")
    finally:
        for col, name in sessions.items():
            if not args.keep and not dash.kill(name):
                print(f"board-b {run_id}: could not stop {col} ({name})", file=sys.stderr)
    out_dir = Path(args.out).parent
    for col, doc in results.items():
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / f"board-b-{col}.json").write_text(json.dumps(doc, indent=1))
    missing = {col: launch_errors.get(col) or f"no result within {args.column_timeout:g}s"
               for col in COLUMNS if col not in results}
    return judge({col: results.get(col) for col in COLUMNS}, load_gaps(args.gaps),
                 Path(args.out), run_id, missing)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="launch three columns, collect, compare, stop")
    r.add_argument("--vm-host", required=True, help="the Firecracker host's serving key")
    r.add_argument("--remote-machine", default="SJC-2")
    r.add_argument("--project", default=PROJECT)
    r.add_argument("--primer", default=PRIMER, help="graph:// of the 'Board B probe' note")
    r.add_argument("--driver", default=os.environ.get("AUTONOMY_SESSION", ""))
    r.add_argument("--run-id", default=None)
    r.add_argument("--api", default=os.environ.get("GRAPH_API", "https://localhost:8080"))
    r.add_argument("--cookie-jar", default=None,
                   help="an operator dashboard session (graph session-auth --jar)")
    r.add_argument("--poll", type=float, default=POLL_S)
    r.add_argument("--column-timeout", type=float, default=COLUMN_TIMEOUT_S)
    r.add_argument("--token-timeout", type=float, default=TOKEN_TIMEOUT_S)
    r.add_argument("--resend", type=float, default=RUN_RESEND_S)
    r.add_argument("--keep", action="store_true", help="leave the sessions running")
    m = sub.add_parser("merge", help="judge three result files")
    for col, flag in zip(COLUMNS, ("--home", "--sjc2", "--vm")):
        m.add_argument(flag, type=Path, default=None, help=f"the {col} column's board-b.json")
    for p in (r, m):
        p.add_argument("--gaps", type=Path, default=GAPS)
        p.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args(argv)
    if args.cmd == "merge":
        results = {col: json.loads(path.read_text()) if path else None
                   for col, path in zip(COLUMNS, (args.home, args.sjc2, args.vm))}
        return judge(results, load_gaps(args.gaps), args.out)
    if not args.driver:
        ap.error("--driver (or AUTONOMY_SESSION) names the session results come back to")
    dash = Dashboard(args.api, os.environ.get("CROSSTALK_TOKEN", ""), args.cookie_jar)
    return run(args, dash)


if __name__ == "__main__":
    sys.exit(main())
