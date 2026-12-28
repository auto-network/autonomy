"""The full test pass before a landing, as one command.

    python3 -m tools.tests.full_pass start REV [--base MASTER] [--workers 4]
    python3 -m tools.tests.full_pass report [DIR]

``start`` clones REV into a directory of its own and starts agent-test there:
never in a checkout somebody works in, and only what is committed. ``report``
says what the run itself recorded: passed, failed, SKIPPED with names, the node
tests, the highest memory, and what the updater says the landing restarts.

EVERY test file in the repository is in the pass, except those named in
LEFT_OUT with a reason. Nobody keeps a list of what is in: on 2026-12-23 the
list kept by hand had 986 of 1,524 files, and all of tools/network and the
vault were among the others.

The tests run in a network of their own, with nothing in it but themselves
(ALONE): no test can reach the running dashboard, the relay, the registry or
the internet, whatever it was written to do.

That does not hold for sockets that are files: a test can still talk to the
Docker or the tmux it finds. In a session those are the session's own. Do not
run this where docker.sock is a machine's.

No ``graph`` command inside the clone: it creates data/personal.db there, and
the suite's own guard then ends the run red.

A RED TEST means a repair and a new pass. Without a new pass only when all of
this holds, for at most two red tests, and it is then called "whole pass, 1
test repaired afterwards", never green:

1. The pass ran on exactly the code that lands, everything else in it was
   green, and nothing but the repair came after it.
2. The fault is proven to be the test's: reproduced on purpose, failing in the
   same way. Green on a second run proves nothing.
3. The repair changes that one test file, no conftest, harness or helper, and
   takes away or weakens no assertion.
4. The whole file is green on the tip, also with the fault provoked.
5. Both reviewers have read it, and the next pass runs it again.

Never for a test of what is landing, nor for signing, sync, sign-in or the
vault."""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
NAMED = re.compile(r"(?:^|/)test_[^/]*\.py$")

SUMMARY = "tools/dashboard/plugins/summary/tests/"
#: path -> why the pass leaves it out, and who runs it instead.
LEFT_OUT = {
    "tools/dashboard/tests/test_server.py": "no test module: importing it replaces the session monitor's check for the whole process",
    SUMMARY + "test_attached.py": "the front page in a browser: run beside the pass",
    SUMMARY + "test_dictation.py": "the front page in a browser: run beside the pass",
    SUMMARY + "test_opening_card.py": "the front page in a browser: run beside the pass",
    **{SUMMARY + f"test_page_{n}.py": "the front page in a browser: run beside the pass" for n in (2, 3, 4)},
}
#: path -> tests in it that are left out; the file's others are in.
PARTLY = {SUMMARY + name: {"test_in_chromium": "the front page in a browser: run beside the pass"}
          for name in ("test_page.py", "test_undo.py")}

#: path -> why it may give no test. It is asked for all the same, so it runs
#: where it can; where it can't, the report says this.
MAY_GIVE_NONE = {
    "tools/dashboard/tests/test_launching_tile_pw.py": "needs the package playwright and a running dashboard",
    "tools/network/registry/tests/test_dns_differential.py": "needs the package dnspython",
    "tools/network/relaykit/tests/test_aiortc_responder.py": "needs the package aiortc",
    "tools/dashboard/tests/test_session_cards.py": "a script to run by hand, no pytest tests in it",
    "tools/test_guard.py": "the memory guard itself, no test file",
}
#: The runner's own tests: agent-test runs from its installed copy, and beside
#: that pytest can't load the repository's files of the same name. They run
#: with the repository's own runner, as a small second run of the same pass.
RUNNERS = "tools/agent_test/tests/"

#: Stands in for python3: the same user, only the loopback for a network.
ALONE = """#!/bin/sh
exec unshare -Urn sh -c 'python3 -c "
import fcntl, socket, struct
fcntl.ioctl(socket.socket(), 0x8914, struct.pack(\\"16sh\\", b\\"lo\\", 0x41))" && exec unshare -U --map-user=%d --map-group=%d python3 "$@"' sh "$@"
"""
REACHES = """
import socket, sys
for where in (("1.1.1.1", 443), ("8.8.8.8", 53)):
    try:
        socket.create_connection(where, 3); sys.exit("the tests would reach " + where[0])
    except OSError:
        pass
s = socket.create_server(("127.0.0.1", 0)); socket.create_connection(s.getsockname(), 3)
"""


def alone(where: Path) -> Path:
    """The interpreter for the tests, tried: it reaches itself and nothing else."""
    path = where / "python3-alone"
    path.write_text(ALONE % (os.getuid(), os.getgid()))
    path.chmod(0o755)
    tried = subprocess.run([str(path), "-c", REACHES], capture_output=True, text=True, timeout=30)
    if tried.returncode:
        raise SystemExit(f"no pass: the tests can't be kept from the network here: {tried.stderr.strip()[-300:]}")
    return path


def test_files(repo: Path) -> list[str]:
    out = subprocess.run(["git", "-C", str(repo), "ls-files", "-z"], capture_output=True, text=True, check=True).stdout
    return sorted(f for f in out.split("\0") if NAMED.search(f))


def selectors(repo: Path) -> list[str]:
    picked = []
    for f in test_files(repo):
        if f in LEFT_OUT or f.startswith(RUNNERS):
            continue
        if f not in PARTLY:
            picked.append(f)
            continue
        tree = ast.parse((repo / f).read_text(encoding="utf-8"))
        picked += [f"{f}::{n.name}" for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                   and n.name.startswith("test_") and n.name not in PARTLY[f]]
    return picked


def runs(where: Path) -> list[tuple[str, Path, list[str]]]:
    """``(name, clone, runner)`` of the pass's two runs."""
    return [("the pass", where / "repo", ["agent-test"]),
            ("the runner's own tests", where / "runner", [sys.executable, "-m", "tools.agent_test"])]


def start(rev: str, base: str, workers: int) -> int:
    where = Path(tempfile.mkdtemp(prefix="full-pass-"))
    clone, guard = where / "repo", where / "guard"
    guard.mkdir()
    # The base too, by its id: the clone doesn't know this checkout's branches.
    sha, base = (r and subprocess.run(["git", "-C", str(REPO), "rev-parse", f"{r}^{{commit}}"], capture_output=True, text=True, check=True).stdout.strip()
                 for r in (rev, base))
    (where / "pass.json").write_text(json.dumps({"sha": sha, "base": base, "workers": workers}))
    python = alone(where)
    env = {**os.environ, "AUTONOMY_TEST_GUARD_DIR": str(guard), "AUTONOMY_TEST_GUARD_LOG": str(guard / "log.tsv")}
    code = 0
    for name, clone, runner in runs(where):
        # Whole, not --shared: the platform starts nothing from a copy that borrows objects (agents/git_safe.py).
        subprocess.run(["git", "clone", "-q", "--no-checkout", str(REPO), str(clone)], check=True)
        subprocess.run(["git", "-C", str(clone), "checkout", "-q", "--detach", sha], check=True)
        config = clone / "pyproject.toml"
        text, n = re.subn(r'addopts = "-n \d+ ', f'addopts = "-n {workers} ', config.read_text())
        if n != 1:
            print("pyproject.toml has no 'addopts = \"-n N' to set the workers by", file=sys.stderr)
            return 2
        config.write_text(text)
        files = test_files(clone)
        picked = [f for f in files if f.startswith(RUNNERS)] if runner[0] != "agent-test" else selectors(clone)
        done = subprocess.run([*runner, "run", "--python", str(python), "--no-coverage", "--force", *picked], cwd=clone, env=env, capture_output=True, text=True)
        print(f"{sha[:9]}, {name}: {len(picked)} selectors ({len(files)} test files in the repository), {workers} workers")
        print((done.stdout + done.stderr).strip()[-600:])
        code = code or done.returncode
    print(f"When both have ended: python3 -m tools.tests.full_pass report {where}")
    return code


def outcomes(events: Path) -> dict[str, dict[str, str]]:
    """``{passed|failed|skipped: {test: why}}`` as the workers recorded it."""
    found: dict[str, dict[str, str]] = {"passed": {}, "failed": {}, "skipped": {}}
    for path in sorted(events.glob("*.ndjson")):
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                d = json.loads(line)
            except ValueError:
                continue
            what, test = d.get("outcome"), d.get("nodeid")
            if d.get("kind") != "report" or not test or what not in found or what == "passed" and d.get("phase") != "call":
                continue
            errors = [x[2:].strip() for x in str(d.get("longrepr") or "").splitlines() if x.startswith("E ")]
            found[what][test] = errors[0][:200] if errors else ""
    for test in (*found["failed"], *found["skipped"]):
        found["passed"].pop(test, None)
    return found


def unloaded(evidence: Path, selected: list[str]) -> tuple[dict[str, str], list[str]]:
    """Files that were asked for and gave no test: ``(could not be loaded: why, all others)``.

    Neither is in any count: on 2026-12-23 a pass said 0 failed with six files
    pytest had not been able to load."""
    gave = set()
    for path in (evidence / "events").glob("*.ndjson"):
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if '"kind": "collection"' in line:
                gave |= {n.split("::")[0] for n in json.loads(line).get("nodes") or ()}
    log = evidence / "pytest.log"
    text = log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""
    errors = {m[1]: (m[2] or "").strip() for m in re.finditer(r"^ERROR (\S+\.py)(?: - (.*))?$", text, re.M)}
    return errors, sorted({s.split("::")[0] for s in selected} - gave - set(errors))


def report(where: Path) -> int:
    clone, meta, green = where / "repo", json.loads((where / "pass.json").read_text()), True
    print(meta["sha"][:9])
    for name, at, runner in runs(where):
        status = subprocess.run([*runner, "status"], cwd=at, capture_output=True, text=True).stdout.splitlines()
        print(f"{name}: {status[0] if status else 'no run'}")
        evidence = next((Path(line.split(": ", 1)[1]) for line in status if line.startswith("Evidence: ")), None)
        if evidence is None:
            print("\n".join(status[1:3]))
            return 3
        run = json.loads((evidence / "run.json").read_text())
        got = outcomes(evidence / "events")
        errors, silent = unloaded(evidence, run.get("selectors") or [])
        print(f"{len(got['passed'])} passed, {len(got['failed'])} failed, {len(got['skipped'])} skipped, {len(errors)} files not loaded; exit code {run.get('exit_code')}")
        for what, tests in (("NOT LOADED", errors), ("failed", got["failed"]), ("skipped", got["skipped"]), ("gave no test", {f: MAY_GIVE_NONE.get(f, "NOT KNOWN WHY") for f in silent})):
            for test, why in sorted(tests.items()):
                print(f"  {what}: {test}" + (f"\n      {why}" if why else ""))
        green = green and run.get("exit_code") == 0 and bool(got["passed"]) and not got["failed"] and not errors and set(silent) <= set(MAY_GIVE_NONE)
    log = where / "guard" / "log.tsv"
    if log.is_file():
        rows = [line.split("\t") for line in log.read_text().splitlines()]
        print(f"highest memory of a worker: {max((int(r[2]) for r in rows if len(r) == 5), default=0)} MB")
    for stopped in sorted((where / "guard").glob("*.txt")):
        print(f"the guard ended something: {stopped}\n  " + "\n  ".join(stopped.read_text().splitlines()[:2]))
    node = subprocess.run([sys.executable, "-m", "tools.dashboard.tests.node_tests"], cwd=clone, capture_output=True, text=True)
    print("node: " + (node.stdout.strip().splitlines() or ["did not run"])[-1])
    if meta.get("base"):
        said = subprocess.run([sys.executable, "-m", "tools.dashboard.software_update", meta["base"], meta["sha"]], cwd=clone, capture_output=True, text=True)
        print("the updater says: " + (said.stdout.strip() or said.stderr.strip()[-200:]))
    print("not in it:")
    for path, why in LEFT_OUT.items():
        print(f"  {path}: {why}")
    for path, tests in PARTLY.items():
        for name, why in tests.items():
            print(f"  {path}::{name}: {why}")
    green = green and node.returncode == 0
    print("GREEN" if green else "NOT GREEN")
    return 0 if green else 1


def main() -> int:
    p = argparse.ArgumentParser(prog="python3 -m tools.tests.full_pass", description="The full test pass before a landing.")
    sub = p.add_subparsers(dest="verb", required=True)
    s = sub.add_parser("start")
    s.add_argument("rev")
    s.add_argument("--base", default="", help="the master it lands on: the report then says what the updater restarts")
    s.add_argument("--workers", type=int, default=4)
    sub.add_parser("report").add_argument("dir", type=Path)
    a = p.parse_args()
    return start(a.rev, a.base, a.workers) if a.verb == "start" else report(a.dir)


if __name__ == "__main__":
    sys.exit(main())
