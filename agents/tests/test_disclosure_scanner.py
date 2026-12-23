"""The disclosure scanner: its term search, and what a job may judge
(auto-0vdr1; graph://af863e80-ae6 §9.3). Every term here is invented."""
from __future__ import annotations

import json
import subprocess
import sys

import pytest

from agents import dispatcher
from agents.librarians.disclosure_scanner import primer
from tools.disclosure.scan_key import scan_key
from tools.graph.schemas.disclosure_verdict import (
    CATEGORIES, DISCLOSURE_VERDICT_REVISION, DISCLOSURE_VERDICT_SET_ID, SEVERITIES)
from tools.graph.schemas.registry import validate_payload

VERIFY = primer.SCANNER_DIR / "verify_commit.py"
SECRET, HOST = "Zanzibar Widgets", "quokka-07"


def _git(repo, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t",
         "-c", "commit.gpgsign=false", *args],
        capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "-b", "master", str(root)], check=True)
    _commit(root, "base", {"a.py": "one\ntwo\nthree\n"})
    return root


@pytest.fixture
def terms(tmp_path):
    path = tmp_path / "terms"
    path.write_text(f"# invented\n\n{SECRET}==>Widgets\nregex:quokka-\\d+\n")
    return path


def _commit(root, message, files):
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "--allow-empty", "-m", message)
    return _git(root, "rev-parse", "HEAD")


def _verify(root, *args):
    done = subprocess.run([sys.executable, "-I", str(VERIFY), *map(str, args)], cwd=root,
                          capture_output=True, text=True)
    said = (done.stdout + done.stderr).lower()
    assert SECRET.lower() not in said and HOST not in said
    return done.returncode, done.stdout.split("\n")[:-1]


def test_hits_name_the_rule_and_the_place_never_the_term(repo, terms):
    sha = _commit(repo, f"Add the {SECRET} page", {"a.py": f"one\ntwo\nx = '{HOST}'\nthree\n"})
    assert _verify(repo, sha, terms) == (1, ["rule#1 commit-message", "rule#2 a.py:3"])


def test_only_what_the_commit_adds_is_searched(repo, terms):
    _commit(repo, "before", {"old.py": f"{SECRET}\nkeep\n"})
    sha = _commit(repo, "after", {"old.py": "keep\nnew\n"})
    assert _verify(repo, sha, terms) == (0, ["no private term found"])


def test_a_private_file_name_is_found_and_not_repeated(repo, terms):
    sha = _commit(repo, "add", {f"{HOST}.txt": f"{SECRET}\n"})
    assert _verify(repo, sha, terms) == (
        1, ["rule#2 a file's name", "rule#1 a file's name, line 1"])


def test_content_that_looks_like_a_diff_is_still_searched(repo, terms):
    sha = _commit(repo, "add", {"p.txt": f"++ b/other\n@@ -1 +1 @@\ndiff --git a/x b/x\n{HOST}\n"})
    assert _verify(repo, sha, terms) == (1, ["rule#2 p.txt:4"])


def test_the_machines_git_settings_hide_nothing(repo, terms):
    _git(repo, "config", "diff.noprefix", "true")
    _git(repo, "config", "color.ui", "always")
    (repo / ".gitattributes").write_text("*.dat binary\n")
    sha = _commit(repo, "add", {"blob.dat": f"{HOST}\n"})
    assert _verify(repo, sha, terms) == (1, ["rule#2 blob.dat:1"])


def test_a_text_file_can_be_searched(repo, terms, tmp_path):
    report = tmp_path / "v.json"
    report.write_text(f"fine\n{SECRET}\n")
    assert _verify(repo, "--text", report, terms) == (1, [f"rule#1 {report}:2"])


@pytest.mark.parametrize("content", [b"", b"# only a comment\n", b"regex:quokka-(\n", b"\xff\xfe\n"],
                         ids=["empty", "comments", "bad regex", "not text"])
@pytest.mark.parametrize("what", [["HEAD"], ["--text", "a.py"]])
def test_terms_it_cannot_use_are_neither_clean_nor_a_hit(repo, tmp_path, content, what):
    bad = tmp_path / "bad"
    bad.write_bytes(content)
    assert _verify(repo, *what, bad) == (2, [])


def test_what_it_cannot_read_is_neither_clean_nor_a_hit(repo, terms, tmp_path):
    assert _verify(repo, "0" * 40, terms) == (2, [])
    assert _verify(repo, "HEAD", tmp_path / "absent") == (2, [])
    assert _verify(repo, "--text", tmp_path / "absent", terms) == (2, [])
    assert _verify(tmp_path, "HEAD", terms) == (2, [])      # no repository here
    assert _verify(repo)[0] == 2


def test_plain_terms_match_in_any_case_and_a_regex_as_written(repo, terms):
    sha = _commit(repo, "add", {"zanzibar widgets.py": f"{SECRET.upper()}\nQUOKKA-07\n"})
    assert _verify(repo, sha, terms) == (1, ["rule#1 a file's name", "rule#1 a file's name, line 1"])


# ── the job ─────────────────────────────────────────────────────────────────


@pytest.fixture
def job(repo, monkeypatch):
    sha = _commit(repo, "a change", {"b.py": "x\n"})
    monkeypatch.setattr(primer, "clone_of", lambda _values: repo)
    second = _commit(repo, "another", {"c.py": "y\n"})
    return {"session": "auto-0101-000000", "repo": "autonomy", "org": "autonomy",
            "commits": [{"sha": s, "key": scan_key(repo, s)} for s in (sha, second)]}


def test_the_prompt_names_each_commit_with_its_own_key(job):
    prompt = dispatcher._build_librarian_prompt("disclosure_scan", job)
    for number, commit in enumerate(job["commits"], 1):
        assert f"{number}. Commit `{commit['sha']}`, verdict key `{commit['key']}`" in prompt
    assert job["session"] in prompt


@pytest.mark.parametrize("name", ["session", "repo", "org", "commits"])
def test_a_missing_field_is_refused(job, name):
    with pytest.raises(ValueError, match=name):
        primer.build_primer({**job, name: " "})


@pytest.mark.parametrize("change", [{"session": "x; rm -rf /"}, {"repo": "../other"}, {"commits": []}])
def test_a_job_it_cannot_trust_is_refused(job, change):
    with pytest.raises(ValueError):
        primer.build_primer({**job, **change})


@pytest.mark.parametrize("change", [
    {"key": "a" * 40 + "." + "b" * 64}, {"sha": "0" * 40}, {"sha": "HEAD"}, {"extra": "x"}])
def test_one_commit_that_is_not_its_change_refuses_the_whole_job(job, change):
    commits = [job["commits"][0], {**job["commits"][1], **change}]
    with pytest.raises(ValueError):
        primer.build_primer({**job, "commits": commits})


def test_a_stack_too_long_for_one_job_is_refused(job):
    with pytest.raises(ValueError, match="1 to 20"):
        primer.build_primer({**job, "commits": job["commits"][:1] * 21})


def test_the_container_reads_the_clone_and_runs_the_named_model(job, repo, monkeypatch):
    launched = {}
    monkeypatch.setattr(dispatcher, "launch_session", lambda **kw: launched.update(kw) or "c" * 64)
    monkeypatch.setattr(dispatcher, "_workspace_for_graph_project", lambda _org: None)
    assert dispatcher.start_librarian({"id": "j" * 12, "job_type": "disclosure_scan",
                                       "payload": json.dumps(job)})
    assert launched["model"] == dispatcher.MODEL_ALIASES["sonnet-5"]
    assert launched["harness"] == "claude"
    assert launched["mounts"] == {str(repo): "/repo:ro", str(primer.SCANNER_DIR): "/opt/disclosure:ro"}


def test_the_prompts_example_verdict_is_one_the_schema_accepts():
    prompt = (primer.SCANNER_DIR / "prompt.md").read_text()
    example = json.loads(prompt.split("```json\n")[1].split("```")[0])
    validate_payload(DISCLOSURE_VERDICT_SET_ID, DISCLOSURE_VERDICT_REVISION, example)
    assert all(f"| {name} |" in prompt for name in CATEGORIES)
    assert all(name in prompt for name in SEVERITIES)
