"""backup-all.sh emits run-report.json matching its own accounting.

Runs the real script against a synthetic manifest-complete data root
(auto-yj2wa). The report is what the dashboard reconciler ingests, so
its verdicts, per-store rows, and offsite stamping must be true on both
the success and failure paths — a failed run must report too.
"""
from __future__ import annotations

import json
import os
import sqlite3
import stat
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "tools" / "graph" / "backup-all.sh"


@pytest.fixture
def synthetic(tmp_path):
    from tools.data_paths import STORE_MANIFEST
    root = tmp_path / "data"
    for store in STORE_MANIFEST:
        target = root / store.relative
        if store.kind == "db":
            target.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(target)
            conn.execute("CREATE TABLE t(x)")
            conn.commit()
            conn.close()
        elif store.kind == "file":
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("key material\n")
            target.chmod(0o600)
        else:
            target.mkdir(parents=True, exist_ok=True)
            (target / "payload.txt").write_text("x")
    conn = sqlite3.connect(root / "orgs" / "autonomy.db")
    conn.execute("CREATE TABLE sources(id)")
    conn.commit()
    conn.close()
    beads = root / ".beads"          # also a manifest store since auto-es7ja
    beads.mkdir(exist_ok=True)
    (beads / "metadata.json").write_text(json.dumps({"dolt_database": "auto"}))
    backups = tmp_path / "backups"
    backups.mkdir()
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    dump = fakebin / "mysqldump"
    dump.write_text("#!/usr/bin/env bash\necho '-- dump'\n")
    dump.chmod(dump.stat().st_mode | stat.S_IEXEC)
    return root, backups, fakebin


def _run(root, backups, fakebin):
    env = {**os.environ,
           "AUTONOMY_DATA_ROOT": str(root),
           "AUTONOMY_BACKUP_ROOT": str(backups),
           "PATH": f"{fakebin}:{os.environ['PATH']}"}
    env.pop("BEADS_DIR", None)
    # A store's own variable outranks the data root; the dashboard test
    # conftest exports one per store for its worker (auto-pg8d2).
    from tools.data_paths import STORE_MANIFEST
    for store in STORE_MANIFEST:
        if store.env:
            env.pop(store.env, None)
    return subprocess.run(["bash", str(SCRIPT), "hourly"],
                          capture_output=True, text=True, env=env,
                          timeout=300)


def test_success_report_matches_accounting(synthetic):
    root, backups, fakebin = synthetic
    proc = _run(root, backups, fakebin)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    report = json.loads((root / "backup-reports" / "hourly-latest.json").read_text())
    assert report["verdict"] == "complete"
    assert report["failures"] == []
    # Offsite is unconfigured in the fixture: stamped skipped, never
    # silently "complete".
    assert report["offsite"] == "skipped"
    assert report["exit_code"] == 0
    ok_rows = [row for row in report["stores"] if row["status"] == "ok"]
    dump_rows = [row for row in report["stores"] if row["action"] == "dump"]
    assert report["store_count"] == len(ok_rows) - len(dump_rows)
    assert report["beads_databases"] == len(dump_rows) == 1
    assert report["total_bytes"] == sum(r["bytes"] for r in report["stores"])
    # The report also travels inside the capture dir, beside the marker.
    capture_dirs = [d for d in (backups / "hourly").iterdir() if d.is_dir()]
    assert len(capture_dirs) == 1
    assert json.loads(
        (capture_dirs[0] / "run-report.json").read_text()) == report
    assert (capture_dirs[0] / ".backup-complete").exists()


def test_failed_run_reports_with_reasons(synthetic):
    root, backups, fakebin = synthetic
    (root / "auth.db").unlink()
    proc = _run(root, backups, fakebin)
    assert proc.returncode == 1
    report = json.loads((root / "backup-reports" / "hourly-latest.json").read_text())
    assert report["verdict"] == "failed"
    assert report["exit_code"] == 1
    assert any("auth" in reason for reason in report["failures"])
    auth = [row for row in report["stores"] if row["name"] == "auth"][0]
    assert auth["status"] == "missing"
    # The dir is renamed *-FAILED and carries its report.
    failed_dirs = list((backups / "hourly").glob("*-FAILED"))
    assert len(failed_dirs) == 1
    assert (failed_dirs[0] / "run-report.json").exists()
    assert not (failed_dirs[0] / ".backup-complete").exists()


def test_browser_profiles_are_excluded_from_every_tier(synthetic):
    # Browser profiles hold plaintext site sign-in cookies (auto-0skxh):
    # present or absent, they are never copied and never fail the run.
    import shutil
    root, backups, fakebin = synthetic
    profile = root / "browser-profiles" / "autonomy" / "ws" / "eversource"
    profile.mkdir(parents=True)
    (profile / "Cookies").write_text("session cookie")
    proc = _run(root, backups, fakebin)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    report = json.loads((root / "backup-reports" / "hourly-latest.json").read_text())
    row = [r for r in report["stores"] if r["name"] == "browser_profiles"][0]
    assert (row["action"], row["status"], row["bytes"]) == ("exclude", "excluded", 0)
    capture = [d for d in (backups / "hourly").iterdir() if d.is_dir()][0]
    assert not list(capture.rglob("Cookies"))
    from tools.data_paths import STORE_MANIFEST
    env = {**os.environ, "AUTONOMY_DATA_ROOT": str(root)}
    for store in STORE_MANIFEST:
        if store.env:
            env.pop(store.env, None)
    offsite = subprocess.run(
        ["python3", str(REPO / "tools" / "graph" / "backup_stores.py"), "offsite-data"],
        capture_output=True, text=True, check=True, env=env,
    ).stdout
    assert "browser-profiles" not in offsite

    shutil.rmtree(root / "browser-profiles")
    proc = _run(root, backups, fakebin)
    assert proc.returncode == 0, proc.stdout + proc.stderr


# ── the copy outside: one unreadable file must not end it ─────────────────
# A file only root may read used to end every run before the later parts.

#: What restic 0.16.4 and 0.18.1 wrote for a file and a folder it couldn't read.
RESTIC_SAYS = """error: {root}/agent-runs/one/private/id: open {root}/agent-runs/one/private/id: permission denied
error: {root}/agent-runs/one/private/token: open {root}/agent-runs/one/private/token: permission denied
error: openfile for readdirnames failed: open {root}/session-traces/locked: permission denied
Warning: at least one source file could not be read
"""


@pytest.fixture
def outside(synthetic, tmp_path, monkeypatch):
    """The released credentials, and a restic that writes down how it is
    called and can't read what ``says`` names. ``run`` runs a whole backup."""
    from types import SimpleNamespace

    root, backups, fakebin = synthetic
    released = tmp_path / "keycache" / "backup"
    released.mkdir(parents=True)
    (released / "offsite.env").write_text("BACKUP_PROVIDER=b2\nBACKUP_BUCKET=somewhere\n")
    for name in ("restic-password", "b2-key-id", "b2-application-key"):
        (released / name).write_text("x")
    calls, says = tmp_path / "calls", tmp_path / "says"
    calls.touch()
    (fakebin / "restic").write_text(f"""#!/usr/bin/env bash
echo "$*" >> {calls}
[[ "$*" == *--stdin* ]] && cat > /dev/null
[[ "$1" == stats ]] && echo '{{"total_size": 4096}}'
if [[ "$*" == *kind=data* && -s {says} ]]; then tail -n +2 {says} >&2; exit "$(head -1 {says})"; fi
exit 0
""")
    for name, body in (("rclone", ""), ("crontab", "echo '0 * * * * x'")):
        (fakebin / name).write_text(f"#!/usr/bin/env bash\n{body}\n")
    for name in ("restic", "rclone", "crontab"):
        (fakebin / name).chmod(0o755)
    monkeypatch.setenv("AUTONOMY_KEYCACHE_MOUNT", str(released.parent))
    monkeypatch.setenv("HOME", str(tmp_path))

    def run(code=0, text=""):
        says.write_text(f"{code}\n{text}" if code or text else "")
        calls.write_text("")
        proc = _run(root, backups, fakebin)
        report = json.loads((root / "backup-reports" / "hourly-latest.json").read_text())
        return proc, report, calls.read_text()
    return SimpleNamespace(root=root, run=run)


def test_a_file_that_cant_be_read_leaves_the_copy_incomplete_and_the_rest_goes_on(outside):
    proc, report, calls = outside.run(3, RESTIC_SAYS.format(root=outside.root))
    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert (report["verdict"], report["offsite"], report["exit_code"]) == ("complete", "incomplete", 3)
    assert report["offsite_unread"] == {"files": 3, "folders": [
        {"folder": "agent-runs/one/private", "files": 2}, {"folder": "session-traces", "files": 1}]}
    # the later parts, the thinning out and the size
    for later in ("kind=claude", "kind=git", "kind=crontab", "forget --prune", "stats --json"):
        assert later in calls, later
    assert report["offsite_repo_bytes"] == 4096
    # by folder and number only: what is closed to a backup may be a key
    assert "private/id" not in proc.stdout + proc.stderr + json.dumps(report) and "token" not in proc.stderr
    from tools.dashboard.plugins.backup.entrypoints import schemas as backup
    from tools.graph import schemas
    schemas.validate_payload(backup.RUN_SET_ID, backup.SCHEMA_REVISION,
                             {k: v for k, v in report.items() if k not in ("tier", "stamp")})
    # the next good run is a good run
    proc, report, _ = outside.run()
    assert (proc.returncode, report["offsite"], report["exit_code"]) == (0, "complete", 0)
    assert "offsite_unread" not in report


def test_every_other_error_still_fails(outside):
    for code in (1, 10, 11, 12, 130):
        proc, report, calls = outside.run(code, "Fatal: unable to open repository\n")
        assert (proc.returncode, report["offsite"], report["exit_code"]) == (2, "failed", 2), code
        assert "forget" not in calls and "Fatal: unable to open repository" in proc.stdout


def test_a_word_in_the_log_is_no_skip(outside):
    _, report, _ = outside.run(0, "warning: skipping a socket\n")
    assert report["offsite"] == "complete"



@pytest.mark.parametrize("said, reason", [
    ("cp: error writing '/b/attachments/private-name.png': No space left on device", "No space left on device"),
    ("", "cp ended with 1"),
])
def test_a_full_disk_during_the_daily_copy_fails_the_run(synthetic, monkeypatch, said, reason):
    root, backups, fakebin = synthetic
    (root / "attachments").mkdir()
    cp = fakebin / "cp"
    cp.write_text(f"""#!/bin/bash
/bin/cp "$@"
case "$*" in *attachments*) printf '%s' "{said}{chr(10) if said else ''}" >&2; exit 1;; esac
""")
    cp.chmod(0o755)
    real = subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: real([*argv[:-1], "daily"], **kw))
    proc = _run(root, backups, fakebin)
    report = json.loads((root / "backup-reports" / "daily-latest.json").read_text())
    row = next(row for row in report["stores"] if row["name"] == "attachments")
    assert (proc.returncode, report["verdict"], row["status"]) == (1, "failed", "error")
    assert row["reason"].endswith(reason) and "private-name" not in proc.stdout + proc.stderr


def test_what_people_attached_goes_whole_into_the_daily_copy_only(synthetic, monkeypatch):
    root, backups, fakebin = synthetic
    for name in ("attachments", "uploads"):
        (root / name / "ab").mkdir(parents=True)
        (root / name / "ab" / "picture.png").write_text(name)
    closed = root / "attachments" / "ab" / "closed.png"
    closed.write_text("x")
    closed.chmod(0)

    def run(tier):
        real = subprocess.run
        monkeypatch.setattr(subprocess, "run", lambda argv, **kw: real([*argv[:-1], tier], **kw))
        proc = _run(root, backups, fakebin)
        monkeypatch.undo()
        newest = max((d for d in (backups / tier).iterdir() if d.is_dir()), key=lambda d: d.name)
        return proc, json.loads((root / "backup-reports" / f"{tier}-latest.json").read_text()), newest
    try:
        proc, report, capture = run("daily")
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert [(capture / name / "ab" / "picture.png").read_text() for name in ("attachments", "uploads")] == [
            "attachments", "uploads"]
        rows = {row["name"]: row for row in report["stores"]}
        assert rows["uploads"]["status"] == "ok" and rows["uploads"]["bytes"] > 0
        if os.getuid():  # root reads everything
            assert (rows["attachments"]["status"], rows["attachments"]["reason"]) == (
                "incomplete", "1 file(s) could not be read")
        assert report["verdict"] == "complete"
        proc, report, capture = run("hourly")
        assert not (capture / "attachments").exists() and not (capture / "uploads").exists()
    finally:
        closed.chmod(0o600)
