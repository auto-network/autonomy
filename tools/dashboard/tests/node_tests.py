"""Every node test under tools/dashboard, in one run.

    python3 -m tools.dashboard.tests.node_tests

A node test is a tracked file named ``*.test.js|cjs|mjs`` or ``test_*.js|cjs|mjs``,
wherever it lies. Nobody keeps a list: on 2026-12-23 two lists had 129 and
154 files, and the shorter one had missed the sign-in ceremony's. A file that
uses node's test runner and has another name would run nowhere, so it fails the
run until it is renamed (:func:`unnamed`).

test_node_tests.py runs this, so every pass of the Python tests has it."""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
ROOT = "tools/dashboard"
NAMED = re.compile(r"(?:^|/)test_[^/]*\.(?:js|cjs|mjs)$|\.test\.(?:js|cjs|mjs)$")
RUNNER = re.compile(r"""(?:from\s+|import\s+|require\(\s*)['"]node:test['"]""")
TIMEOUT_S = 180


def scripts(repo: Path = REPO) -> list[str]:
    out = subprocess.run(["git", "-C", str(repo), "ls-files", "-z", "--", ROOT], capture_output=True, text=True, check=True).stdout
    return sorted(f for f in out.split("\0") if f.endswith((".js", ".cjs", ".mjs")) and "/node_modules/" not in f and "/vendor/" not in f)


def tests(files: list[str]) -> list[str]:
    return [f for f in files if NAMED.search(f)]


def unnamed(files: list[str], repo: Path = REPO) -> list[str]:
    """Files that use node's test runner under a name nothing runs."""
    return [f for f in files if not NAMED.search(f) and (repo / f).is_file()
            and RUNNER.search((repo / f).read_text(encoding="utf-8", errors="replace"))]


def run(repo: Path = REPO) -> dict:
    """``{files, tests, passed, failed, unnamed, output}``."""
    all_ = scripts(repo)
    files = tests(all_)
    done = subprocess.run(["node", "--test", "--test-concurrency=4", "--test-reporter=tap", *files], cwd=repo,
                          capture_output=True, text=True, timeout=TIMEOUT_S)
    told = {k: int(n) for k, n in re.findall(r"^# (tests|pass|fail|cancelled) (\d+)$", done.stdout, re.M)}
    return {"files": len(files), "tests": told.get("tests", 0), "passed": told.get("pass", 0),
            "failed": told.get("fail", 0) + told.get("cancelled", 0), "code": done.returncode, "unnamed": unnamed(all_, repo),
            "output": done.stdout + done.stderr}


def failures(output: str) -> str:
    """The failed tests with what each said, without the thousand that passed."""
    out, on = [], False
    for line in output.splitlines():
        if re.match(r"\s*(?:not )?ok \d+", line) or line.startswith("# Subtest"):
            on = line.lstrip().startswith("not ok")
        if on:
            out.append(line)
    return "\n".join(out)[-8000:]


def main() -> int:
    got = run()
    if got["code"] or got["failed"]:
        print(failures(got["output"]) or got["output"][-4000:])
    for f in got["unnamed"]:
        print(f"{f} uses node's test runner, but nothing runs it: name it *.test.mjs or test_*.js")
    print(f"{got['files']} files, {got['tests']} tests: {got['passed']} passed, {got['failed']} failed")
    return 1 if got["code"] or got["failed"] or got["unnamed"] else 0


if __name__ == "__main__":
    sys.exit(main())
