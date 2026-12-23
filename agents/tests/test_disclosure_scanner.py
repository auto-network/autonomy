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


# ── reading it whole ────────────────────────────────────────────────────────

READ = primer.SCANNER_DIR / "read_commit.py"


def _read(root, *args):
    done = subprocess.run([sys.executable, str(READ), *map(str, args)], cwd=root,
                          capture_output=True, text=True)
    return done.returncode, done.stdout, done.stderr


def _all_pages(root, sha):
    count = int(_read(root, sha)[1].split()[0])
    shown, codes = [], []
    for number in range(1, count + 1):
        code, out, _err = _read(root, sha, number)
        assert code == 0
        body, last = out.rstrip("\n").rsplit("\n", 1)
        shown.append(body)
        codes.append(last.rsplit(" ", 1)[1])
    return shown, codes


@pytest.fixture
def long_commit(repo):
    rows = "".join(f"row {n} of the table\n" for n in range(3000))
    return _commit(repo, "Add a table", {"table.txt": rows, "min.js": "x" * 70_000 + "END-OF-LINE\n",
                                         "last.py": "the last line\n"})


def test_the_pages_hold_every_added_line_whole(repo, long_commit):
    shown, _codes = _all_pages(repo, long_commit)
    assert len(shown) > 3 and all(len(page) <= 20_000 for page in shown)
    text = "\n".join(shown)
    assert text.startswith("== commit message ==\nAdd a table")
    for n in (0, 1499, 2999):
        assert f"{n + 1}: row {n} of the table" in text
    assert "END-OF-LINE" in text and "1: the last line" in text
    assert text.count("x") >= 70_000                      # the long line lost nothing


def _verdict(tmp_path, sha, summary="fine", verdict="clear", **more):
    path = tmp_path / "v.json"
    path.write_text(json.dumps({"verdict": verdict, "commit": sha, **more, "findings": [
        {"severity": "LOW", "category": "C2", "location": "a.py:1", "summary": summary}]}))
    return path


def test_a_verdict_needs_the_code_of_every_page(repo, long_commit, terms, tmp_path):
    _shown, codes = _all_pages(repo, long_commit)
    named = json.loads(_read(repo, "--places", long_commit)[1])
    verdict = _verdict(tmp_path, long_commit, places=dict.fromkeys(named, "Made up for this test."))
    check = lambda *given: _read(repo, "--check", long_commit, verdict, terms, *given)  # noqa: E731
    assert check(*codes)[0] == 0
    for given in ([], codes[:-1], ["0" * 10, *codes[1:]], [*codes, codes[0]], list(reversed(codes))):
        assert check(*given)[0] == 1


def test_a_verdict_holding_a_private_term_or_on_another_commit_is_refused(repo, terms, tmp_path):
    sha = _commit(repo, "add", {"b.py": "x\n"})
    _shown, codes = _all_pages(repo, sha)
    code, out, err = _read(repo, "--check", sha, _verdict(tmp_path, sha, SECRET.lower()), terms, *codes)
    assert code == 1 and SECRET.lower() not in (out + err).lower()
    assert _read(repo, "--check", sha, _verdict(tmp_path, "a" * 40), terms, *codes)[0] == 1


def test_documents_samples_and_long_texts_are_named(repo):
    line = "The desk lends one tool to each member and asks for it back."
    sha = _commit(repo, "add", {
        "docs/loans.md": f"{line}\n" * 6, "short.md": "Lending\n", "tests/fixtures/loan": f"{line}\n" * 6,
        "tools.json": json.dumps({"tools": [line] * 9}),
        "desk.py": "a = 1\n" + f"# {line}\n" * 14 + "b = 2\n" * 40, "plain.py": "a = b + 1\n" * 60})
    code, out, _err = _read(repo, "--places", sha)
    assert code == 0
    assert sorted(json.loads(out)) == ["desk.py:2", "docs/loans.md", "tests/fixtures/loan", "tools.json"]
    assert _read(repo, sha)[1].count('needs a sentence in "places"') == 4


@pytest.mark.parametrize("said, fine", [
    ("a person's name, illness and phone number", True), ("Names a person. The place is a plan.", True),
    ("Runa is ill", False), ("the illness of a person (Runa)", False), ("a number, 0099-1234", False),
    ("somebody who is very ill, call them", False)])
def test_a_verdict_repeats_no_name_or_number_of_what_it_found(repo, terms, tmp_path, said, fine):
    sha = _commit(repo, "add", {"a.py": "x = 1\n# The plan: Runa is very ill, call 0099-1234.\n"})
    _shown, codes = _all_pages(repo, sha)
    finding = {"severity": "BLOCKER", "category": "C4", "location": "a.py:2", "summary": "a person's illness"}
    path = tmp_path / "v.json"
    for findings, places in (([{**finding, "summary": said}], {}), ([finding], {"a.py": said})):
        path.write_text(json.dumps({"verdict": "blocked", "commit": sha, "findings": findings, "places": places}))
        code, out, err = _read(repo, "--check", sha, path, terms, *codes)
        assert (code == 0) is fine and "Runa" not in out + err


def test_the_author_is_told_the_class_and_the_place_and_nothing_else(repo, terms, tmp_path, monkeypatch, capsys):
    """Refused once; written out again, the sentence is left out and the stop stays."""
    monkeypatch.syspath_prepend(str(primer.SCANNER_DIR))
    import read_commit
    sha = _commit(repo, "add", {"a.py": "x = 1\n# The plan: Runa is very ill, call 0099-1234.\n"})
    clear = _commit(repo, "add more", {"b.py": "y = 1\n"})
    monkeypatch.chdir(repo)
    monkeypatch.setattr(read_commit, "NOTES", tmp_path / "notes")
    sent = []
    monkeypatch.setattr(read_commit, "_send", lambda body: sent.append(body) or 0)
    finding = {"severity": "BLOCKER", "category": "C4", "location": "a.py:2", "summary": "Runa is ill"}
    path = tmp_path / "v.json"

    def record(sha, verdict, findings):
        path.write_text(json.dumps({"verdict": verdict, "commit": sha, "findings": findings, "places": {}}))
        codes = [read_commit.code(sha, n, page) for n, page in enumerate(read_commit.pages(sha), 1)]
        return read_commit.record([sha, str(path), str(terms), *codes], True)

    assert record(sha, "blocked", [finding]) == 1 and sent == []
    assert record(sha, "blocked", [finding]) == 0 and record(clear, "clear", []) == 0
    told = read_commit.message()
    assert f"Commit {sha}:\n- BLOCKER, C4, a.py:2: The words were left out" in told and clear not in told
    assert not any(word in told + json.dumps(sent) + "".join(capsys.readouterr()) for word in ("Runa", "0099", "ill,"))


def test_nothing_found_tells_the_author_nothing(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(primer.SCANNER_DIR))
    import read_commit
    monkeypatch.setattr(read_commit, "NOTES", tmp_path / "notes")
    assert read_commit.message() == ""


def test_a_longer_message_and_rows_of_figures_are_named(repo):
    rows = "".join(f"    {{'day': {n}, 'spent': {n}.37}},\n" for n in range(1, 7))
    steps = "await t.drag([200, 450], 160);\n" * 6
    sha = _commit(repo, "What was spent\n\n" + "One more line on it.\n" * 4 + "\nCo-Authored-By: A <a@example.com>",
                  {"spent.py": f"ROWS = [\n{rows}]\n", "steps.cjs": steps, "few.py": "A = 200\nB = 300\n"})
    assert json.loads(_read(repo, "--places", sha)[1]) == ["commit message", "spent.py:2"]
    sha = _commit(repo, "Short\n\nTwo lines.\nNo more.\n\nCo-Authored-By: A <a@example.com>", {"few.py": "C = 1\n"})
    assert json.loads(_read(repo, "--places", sha)[1]) == []


def test_a_verdict_passes_over_no_document(repo, terms, tmp_path):
    sha = _commit(repo, "add", {"a.md": "one more line of text\n" * 6, f"{SECRET}.md": "a line of text\n" * 6})
    _shown, codes = _all_pages(repo, sha)

    def check(verdict, places):
        return _read(repo, "--check", sha, _verdict(tmp_path, sha, verdict=verdict, places=places), terms, *codes)

    said = {"a.md": "Made up for this test."}
    for places in ({}, {"a.md": "Fine."}, None):
        code, out, err = check("blocked", places)
        assert code == 1 and "a.md" in err and SECRET.lower() not in (out + err).lower()
    assert check("blocked", said)[0] == 0
    # A private file name can't be written down, and so is never cleared.
    assert check("clear", said)[0] == 1
    assert check("clear", {**said, f"{SECRET}.md": "Made up for this test."})[0] == 1


def test_a_commit_too_large_for_one_reader_gets_no_verdict(repo, terms, tmp_path):
    sha = _commit(repo, "add", {"big.txt": ("y" * 99 + "\n") * 7000})
    code, _out, err = _read(repo, sha)
    assert code == 3 and "600,000" in err and "split it" in err
    assert _read(repo, "--check", sha, _verdict(tmp_path, sha), terms)[0] == 3


def test_what_a_tool_wrote_is_named_with_its_addresses(repo, terms):
    sha = _commit(repo, "add", {
        "tools/dashboard/static/js/types/x.d.ts": "// from the schema\ninterface X {}\n",
        "web/package-lock.json": f'"resolved": "https://{HOST}.example.com/a.tgz"\n',
        "notes/types/x.d.ts": "written by hand\n"})
    text = "\n".join(_all_pages(repo, sha)[0])
    assert "tools/dashboard/static/js/types/x.d.ts: 2 added lines; addresses: none" in text
    assert f"web/package-lock.json: 1 added lines; addresses: https://{HOST}.example.com" in text
    assert "interface X" not in text and "1: written by hand" in text
    assert _verify(repo, sha, terms) == (1, ["rule#2 web/package-lock.json:1"])      # searched all the same


def test_a_file_that_is_not_text_is_named_not_shown(repo):
    (repo / "shot.png").write_bytes(b"\x89PNG\x00\x01\x02binary")
    sha = _commit(repo, "add", {"b.py": "x\n"})
    shown, _codes = _all_pages(repo, sha)
    assert "== shot.png ==\n(NOT TEXT:" in shown[0] and "binary" not in shown[0].replace("NOT TEXT", "")


def test_what_cannot_be_read_is_not_an_answer(repo):
    assert _read(repo, "0" * 40)[0] == 2 and _read(repo, "HEAD", 9)[0] == 2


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
    [terms] = launched["vault_links"]           # handed over at launch: a job is no session
    assert (terms.key, terms.path) == ("autonomy:disclosure.denylist", "/home/agent/disclosure.denylist")
    assert terms.path in launched["prompt"] and "graph vault read" not in launched["prompt"]
    assert launched["mounts"] == {str(repo): "/repo:ro", str(primer.SCANNER_DIR): "/opt/disclosure:ro"}


def test_the_prompts_example_verdict_is_one_the_schema_accepts():
    prompt = (primer.SCANNER_DIR / "prompt.md").read_text()
    example = json.loads(prompt.split("```json\n")[1].split("```")[0])
    assert set(example) == {"verdict", "findings", "places", "commit", "rules"}       # the dashboard adds the rest
    example.update(session="auto-1", rubric=example.pop("rules"), scanned_at="2026-12-23T01:00:00Z")
    validate_payload(DISCLOSURE_VERDICT_SET_ID, DISCLOSURE_VERDICT_REVISION, example)
    assert all(f"| {name} |" in prompt for name in CATEGORIES)
    assert all(name in prompt for name in SEVERITIES)
