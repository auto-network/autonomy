"""The S2 signature gate, through the product's verifier (auto-qbowq).

Runs inside a test node's dashboard container. ACC_BUNDLE_B64 holds a git
bundle of the S2 matrix (self-contained); argv: base-sha matrix-branch
[case=branch=expected-reason ...]. Verifies base..matrix with
tools.dashboard.commit_verify.verify_range against the "autonomy" org's
registered key, and the tip of each case branch with verify_commit, and
prints the verdicts beside the expected ones.
"""
import base64
import json
import os
import subprocess
import sys
import tempfile

from tools.dashboard import commit_verify as cv

base, matrix, cases = sys.argv[1], sys.argv[2], sys.argv[3:]
with tempfile.TemporaryDirectory(prefix="acc-s2-") as d:
    open(f"{d}/m.bundle", "wb").write(base64.b64decode(os.environ["ACC_BUNDLE_B64"]))
    subprocess.run(["git", "init", "-q", "--bare", f"{d}/r.git"], check=True)
    subprocess.run(["git", "-C", f"{d}/r.git", "fetch", "-q", f"{d}/m.bundle", "refs/heads/*:refs/heads/*"],
                   check=True)
    repo = f"{d}/r.git"
    rng = cv.verify_range(repo, base, matrix, "autonomy")
    subjects = {r["sha"]: subprocess.run(["git", "-C", repo, "log", "-1", "--format=%s", r["sha"]],
                                         capture_output=True, text=True).stdout.strip() for r in rng}
    per_case = []
    for spec in cases:
        case, branch, want = spec.split("=")
        r = cv.verify_commit(repo, branch, "autonomy")
        per_case.append({"case": case, "branch": branch, "expected": want, **r,
                         "pass": r["reason"] == want})
print(json.dumps({"verify_range": [{**r, "subject": subjects[r["sha"]]} for r in rng],
                  "verify_commit": per_case,
                  "sqv": subprocess.run(["sqv", "--version"], capture_output=True, text=True).stdout.strip()}))
