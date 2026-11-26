"""Board B's in-session probe (auto-atn3m; graph://5fcef92a-617 §7, §8): each
row against fake commands on PATH -- ok, failing, missing and timing out --
the result file's shape, and that the default rows write nothing outside the
output directory."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from tools.parity import probe

#: One fake for every command: prints what the probe needs to see, unless
#: FAKE_MATCH is in "<command> <args>": then FAKE_MODE (fail | timeout).
FAKE = r'''#!/bin/sh
me=${0##*/}
line="$me $*"
echo "$line" >> "$FAKE_LOG"
case "$line" in
  *"$FAKE_MATCH"*)
    if [ -n "$FAKE_MATCH" ]; then
      case "$FAKE_MODE" in
        fail) echo "$me refused: $FAKE_MATCH" >&2; exit 3 ;;
        timeout) exec /bin/sleep 30 ;;
      esac
    fi ;;
esac
case "$line" in
  "bd show auto-aj2uo --json") echo '[{"id": "auto-aj2uo", "title": "Session microVMs M2 E0: parity harness - a probe"}]' ;;
  "gh repo view --json name") echo '{"name": "autonomy"}' ;;
  "graph worktree status") printf 'Worktree: /workspace/repo\nBranch:   session/x -> master\nTarget:   abc (local master)\n' ;;
  *) echo ok ;;
esac
'''
COMMANDS = ("graph", "bd", "gh", "docker", "agent-browser", "agent-test")
#: Each row, and the part of a command line that is its own.
ROW_MATCH = {"graph_api": "graph sessions", "crosstalk_out": "graph crosstalk",
             "share": "graph share", "bd": "bd show", "browser": "agent-browser",
             "gh": "gh repo", "docker": "docker info", "agent_test": "agent-test doctor",
             "vault": "graph vault list", "worktree": "graph worktree"}
ROW_COMMAND = {"graph_api": "graph", "crosstalk_out": "graph", "share": "graph", "bd": "bd",
               "browser": "agent-browser", "gh": "gh", "docker": "docker",
               "agent_test": "agent-test", "vault": "graph", "worktree": "graph"}


@pytest.fixture
def env(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in COMMANDS:
        path = bin_dir / name
        path.write_text(FAKE)
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "CLAUDE.md").write_text(
        "# Developer\n\n- This session runs on **SJC** (machine `571d`).\n")
    repo = tmp_path / "repo"
    repo.mkdir()
    out = tmp_path / "output" / "parity" / "board-b.json"
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "calls.log"))
    monkeypatch.delenv("FAKE_MATCH", raising=False)
    monkeypatch.delenv("FAKE_MODE", raising=False)
    for key, value in {"AUTONOMY_MACHINE": "SJC", "AUTONOMY_HOME_MACHINE": "Home",
                       "AUTONOMY_LAUNCHED_BY": "local", "GRAPH_API": "https://dashboard:8080",
                       "AUTONOMY_SESSION": "auto-probe-1"}.items():
        monkeypatch.setenv(key, value)

    class Env:
        def run(self, *extra, timeout="2"):
            assert probe.main(["--run", "r1", "--driver", "auto-driver", "--out", str(out),
                               "--repo", str(repo), "--timeout", timeout, *extra]) == 0
            return json.loads(out.read_text())

        def calls(self):
            log = tmp_path / "calls.log"
            return log.read_text().splitlines() if log.exists() else []

    e = Env()
    e.tmp, e.bin, e.out, e.repo = tmp_path, bin_dir, out, repo
    return e


def _rows(doc):
    return {r["row"]: r for r in doc["rows"]}


def test_the_result_has_the_specified_shape_and_rows(env):
    doc = env.run()
    assert set(doc) == {"v", "run_id", "session", "rows"}
    assert (doc["v"], doc["run_id"], doc["session"]) == (1, "r1", "auto-probe-1")
    assert [r["row"] for r in doc["rows"]] == list(probe.DEFAULT_ROWS)
    for r in doc["rows"]:
        assert set(r) == {"row", "ok", "value", "rc", "stderr", "ms"}
        assert isinstance(r["ok"], bool) and isinstance(r["ms"], int)


def test_every_default_row_is_ok_against_working_commands(env):
    rows = _rows(env.run())
    assert all(r["ok"] for name, r in rows.items() if name != "crosstalk_in"), rows
    assert rows["primer_facts"]["value"] == {"home_machine": "Home", "launched_by": "local"}
    assert rows["gh"]["value"] == "autonomy"
    assert rows["crosstalk_in"] == {"row": "crosstalk_in", "ok": False, "value": None,
                                    "rc": None, "stderr": probe.TOKEN_PENDING, "ms": 0}
    calls = env.calls()
    assert "graph crosstalk send auto-driver board-b r1 auto-probe-1" in calls
    assert "bd show auto-aj2uo --json" in calls
    assert any(c.startswith("graph share ") and c.endswith("--caption board-b r1") for c in calls)


@pytest.mark.parametrize("name", sorted(ROW_MATCH))
def test_a_failing_command_fails_only_its_row_with_rc_and_stderr(env, monkeypatch, name):
    monkeypatch.setenv("FAKE_MATCH", ROW_MATCH[name])
    monkeypatch.setenv("FAKE_MODE", "fail")
    rows = _rows(env.run())
    assert (rows[name]["ok"], rows[name]["rc"]) == (False, 3)
    assert f"refused: {ROW_MATCH[name]}" in rows[name]["stderr"]
    others = [r for n, r in rows.items() if n not in (name, "crosstalk_in")]
    assert all(r["ok"] for r in others), "the remaining rows still run (D5)"


@pytest.mark.parametrize("name", sorted(ROW_MATCH))
def test_a_missing_command_fails_its_row_and_the_rest_run(env, name):
    (env.bin / ROW_COMMAND[name]).unlink()
    rows = _rows(env.run())
    assert (rows[name]["ok"], rows[name]["rc"]) == (False, 127)
    assert "command not found" in rows[name]["stderr"]
    unaffected = [r for n, r in rows.items()
                  if n != "crosstalk_in" and n in ROW_COMMAND and ROW_COMMAND[n] != ROW_COMMAND[name]]
    assert unaffected and all(r["ok"] for r in unaffected)


@pytest.mark.parametrize("name", sorted(ROW_MATCH))
def test_a_command_that_outlives_its_timeout_fails_its_row(env, monkeypatch, name):
    monkeypatch.setenv("FAKE_MATCH", ROW_MATCH[name])
    monkeypatch.setenv("FAKE_MODE", "timeout")
    rows = _rows(env.run(timeout="0.5"))
    assert (rows[name]["ok"], rows[name]["rc"]) == (False, 124)
    assert "timed out" in rows[name]["stderr"] and rows[name]["ms"] < 5000
    assert all(r["ok"] for n, r in rows.items() if n not in (name, "crosstalk_in"))


def test_the_default_timeout_is_sixty_seconds():
    assert probe.TIMEOUT_S == 60.0


def test_stderr_is_cut_to_400_bytes(env, monkeypatch):
    (env.bin / "docker").write_text("#!/bin/sh\nprintf '%0900d' 0 >&2; exit 1\n")
    rows = _rows(env.run())
    assert len(rows["docker"]["stderr"]) == 400 and rows["docker"]["rc"] == 1


def test_wrong_answers_fail_the_rows_that_check_them(env):
    (env.bin / "bd").write_text("#!/bin/sh\necho '[{\"title\": \"something else\"}]'\n")
    (env.bin / "gh").write_text("#!/bin/sh\necho '{}'\n")
    for name in ("bd", "gh"):
        (env.bin / name).chmod(0o755)
    real = (env.bin / "graph").read_text()
    (env.bin / "graph").write_text(real.replace("Branch:   session/x -> master\\n", ""))
    rows = _rows(env.run())
    assert not rows["bd"]["ok"] and "title is" in rows["bd"]["stderr"]
    assert not rows["gh"]["ok"] and rows["gh"]["value"] is None
    assert not rows["worktree"]["ok"]


def test_primer_facts_names_what_is_missing(env, monkeypatch):
    monkeypatch.delenv("AUTONOMY_HOME_MACHINE")
    (env.tmp / "home" / ".claude" / "CLAUDE.md").write_text("# no machine line\n")
    r = _rows(env.run())["primer_facts"]
    assert not r["ok"] and "AUTONOMY_HOME_MACHINE" in r["stderr"]
    assert "This session runs on" in r["stderr"]


def test_the_token_fills_the_crosstalk_in_row_and_keeps_the_rest(env):
    first = env.run()
    assert probe.main(["--token", "tok-42", "--out", str(env.out)]) == 0
    second = json.loads(env.out.read_text())
    assert _rows(second)["crosstalk_in"] == {"row": "crosstalk_in", "ok": True,
                                             "value": "tok-42", "rc": 0, "stderr": "", "ms": 0}
    assert [r for r in second["rows"] if r["row"] != "crosstalk_in"] == \
        [r for r in first["rows"] if r["row"] != "crosstalk_in"]


def test_a_token_with_no_result_yet_is_refused(env):
    assert probe.main(["--token", "tok", "--out", str(env.out)]) == 2


def test_the_default_rows_write_nothing_outside_the_output_directory(env):
    before = {p for p in env.tmp.rglob("*")}
    env.run()
    written = {p for p in env.tmp.rglob("*")} - before
    output = env.tmp / "output"
    outside = [p for p in written if p != output and output not in p.parents
               and p != env.tmp / "calls.log"]
    assert outside == [], outside
    assert not any(c.split()[0] == "git" or "merge" in c or "vault read" in c
                   for c in env.calls())


def test_live_adds_the_operator_rows(env):
    for name in ("git", "push-signed"):
        path = env.bin / name
        path.write_text(FAKE)
        path.chmod(0o755)
    rows = _rows(env.run("--live", "--vault-item", "board-b-test"))
    assert [r for r in rows][-3:] == list(probe.LIVE_ROWS)
    calls = env.calls()
    assert "graph worktree merge" in calls and "graph vault read board-b-test" in calls
    assert any(c.startswith("push-signed ") for c in calls)
    assert all(rows[n]["ok"] for n in probe.LIVE_ROWS), rows


def test_stderr_is_the_first_400_bytes_not_characters(env):
    (env.bin / "docker").write_text("#!/bin/sh\ni=0\nwhile [ $i -lt 400 ]; do printf 'é' >&2; "
                                    "i=$((i+1)); done\nexit 1\n")
    r = _rows(env.run())["docker"]
    assert r["rc"] == 1 and len(r["stderr"].encode("utf-8")) <= 400
    assert r["stderr"].startswith("é" * 199)


def test_output_that_is_not_utf8_keeps_the_exit_status(env):
    (env.bin / "docker").write_text("#!/bin/sh\nprintf 'bad \\377\\376 bytes' >&2\n"
                                    "printf '\\377' \nexit 5\n")
    r = _rows(env.run())["docker"]
    assert (r["ok"], r["rc"]) == (False, 5) and "bad" in r["stderr"]
    (env.bin / "gh").write_text("#!/bin/sh\nprintf '{\"name\": \"au\\377\"}'\n")
    r = _rows(env.run())["gh"]
    assert r["rc"] == 0 and r["value"] == "au�"
