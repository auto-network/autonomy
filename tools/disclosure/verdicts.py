"""The verdicts of the disclosure scanner: who may write one, and whether a
set of commits may be published (graph://af863e80-ae6 §9.5).

Only the dashboard writes a verdict, only for the scanner job that calls it,
only on a commit of that job, and under the key the job was started with:
nothing the caller says names another change. A session cannot clear its own
commit (review of 2026-12-23).
"""

from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from tools.disclosure.batches import batches
from tools.disclosure.scan_key import scan_key
from tools.graph.schemas.disclosure_verdict import (
    BLOCKING, DISCLOSURE_VERDICT_REVISION, DISCLOSURE_VERDICT_SET_ID)

JOB_TYPE = "disclosure_scan"
_RULES = re.compile(r'"rules": "([0-9.-]+)"')
_RUN_ID = re.compile(rf"librarian-{JOB_TYPE}-([0-9a-f-]{{8}})-\d{{8}}-\d{{6}}")
_PROVENANCE = re.compile(r"^Autonomy-Provenance: autonomy://[0-9a-f]+/([A-Za-z0-9-]+)/\d+\s*$", re.MULTILINE)


def rules_version() -> str:
    """The version of the scanner's rules, as its text names it. Read when
    asked: a new text needs no new dashboard process. It changes when a rule
    does and not when a word does (test_the_rules_have_a_version)."""
    from agents.librarians.disclosure_scanner.primer import SCANNER_DIR

    return _RULES.search((SCANNER_DIR / "prompt.md").read_text(encoding="utf-8"))[1]


class VerdictRefused(Exception):
    """This caller may not record this verdict."""


# ── recording ───────────────────────────────────────────────────────────────


def job_of(holder: str, org: str) -> dict:
    """The payload of the running disclosure_scan job whose container is
    *holder* (its token's session name) in *org*. Raises VerdictRefused."""
    from agents.dispatch_db import _get_conn

    conn = _get_conn()
    try:
        conn.row_factory = sqlite3.Row
        runs = conn.execute(
            "SELECT id FROM dispatch_runs WHERE container_name=? AND kind='librarian' "
            "AND librarian_type=? AND status='RUNNING'", (holder, JOB_TYPE)).fetchall()
        match = _RUN_ID.fullmatch(runs[0]["id"]) if len(runs) == 1 else None
        jobs = conn.execute(
            "SELECT payload FROM librarian_jobs WHERE substr(id, 1, 8)=? AND job_type=? AND status='running'",
            (match[1], JOB_TYPE)).fetchall() if match else []
    finally:
        conn.close()
    payload = json.loads(jobs[0]["payload"]) if len(jobs) == 1 else None
    if not isinstance(payload, dict) or payload.get("org") != org:
        raise VerdictRefused("only a running disclosure scan records a verdict")
    return payload


def _scanners_own(clone: Path, *args: str, given: str | None = None) -> subprocess.CompletedProcess:
    """The scanner's reading script, run here: what a commit holds is found
    the same way for its reader and for the record."""
    from agents.librarians.disclosure_scanner.primer import SCANNER_DIR

    return subprocess.run([sys.executable, str(SCANNER_DIR / "read_commit.py"), *args], cwd=clone,
                          input=given, capture_output=True, text=True, timeout=120)


def _places(clone: Path, sha: str) -> list[str]:
    """What a verdict on *sha* has to say something about (read_commit.places).
    Raises VerdictRefused when that can't be found."""
    found = _scanners_own(clone, "--places", sha)
    if found.returncode != 0:
        raise VerdictRefused("the documents and samples of that commit could not be listed")
    return json.loads(found.stdout)


def _needs_two(places: list[str]) -> bool:
    """Whether a commit with these *places* adds to a document or a sample.
    One reader passes over a copied one now and then (trials of 2026-12-23), so
    two have to clear it; code, and its message, are cleared by one."""
    return any(place != "commit message" and not re.search(r":\d+$", place) for place in places)


def _authors(clone: Path, sha: str, payload: dict) -> list[str]:
    """The sessions that wrote *sha*, by its own trailers. A commit without
    one counts as written by who had it scanned, and for whom."""
    named = _PROVENANCE.findall(_git(clone, "log", "-1", "--format=%B", sha, "--"))
    return list(dict.fromkeys(named or [payload["session"], payload.get("clone_session") or payload["session"]]))


def record(holder: str, org: str, body: dict) -> str:
    """Record the calling job's verdict, *body* ``{commit, codes, verdict,
    findings, places, rules}``. Returns the key. Raises VerdictRefused, or
    SchemaValidationError for a verdict that contradicts its findings."""
    from agents.librarians.disclosure_scanner import primer
    from tools.graph import settings_ops

    if not isinstance(body, dict) or set(body) != {"commit", "codes", "verdict", "findings", "places", "rules"} \
            or not isinstance(body["places"], dict):
        raise VerdictRefused("a verdict is {commit, codes, verdict, findings, places, rules}")
    # A job that was reading when the rules changed judged by the old ones.
    if body["rules"] != (rules := rules_version()):
        raise VerdictRefused("this was judged by other rules than today's; the commit has to be judged again")
    payload, sha, codes = job_of(holder, org), body["commit"], body["codes"]
    keys = {commit["sha"]: commit["key"] for commit in payload["commits"]}
    if not isinstance(sha, str) or sha not in keys:
        raise VerdictRefused("that commit is not one this job judges")
    if not isinstance(codes, list) or not all(isinstance(c, str) and re.fullmatch(r"[0-9a-f]{10}", c) for c in codes):
        raise VerdictRefused("codes are the codes of the commit's pages")
    clone = primer.clone_of(payload)
    if scan_key(clone, sha) != keys[sha]:
        raise VerdictRefused("that commit is no longer the change this job was given")
    if _scanners_own(clone, "--codes", sha, *codes).returncode != 0:
        raise VerdictRefused("a page of that commit was not read")
    # A stop may leave out a file whose name is itself private; its reader's script checks the rest.
    places = _places(clone, sha)
    silent = [place for place in places
              if not isinstance(body["places"].get(place), str) or len(body["places"][place].split()) < 3]
    if silent and body["verdict"] == "clear":
        raise VerdictRefused(f"the verdict says nothing about {', '.join(silent)[:400]}")
    # Whatever its reader wrote, no name, number or quote of what was found is kept.
    clean = _scanners_own(clone, "--cleaned", sha, given=json.dumps(
        {"findings": body["findings"], "places": body["places"]}))
    if clean.returncode != 0:
        raise VerdictRefused("the verdict could not be searched for what it found")
    body = {**body, **json.loads(clean.stdout)}
    # Asked often enough, a judge says yes once. What was stopped stays stopped
    # until the change itself is different, and then its key is too, or until
    # the rules are: a wrong rule must not hold a change for ever.
    before = read([keys[sha]], org).get(keys[sha]) or {}
    if before.get("verdict") == "blocked" and body["verdict"] != "blocked" and not judged_by_older_rules(before) \
            and not before.get("lifted"):
        raise VerdictRefused("this change was stopped before; only a different change, or changed rules, can clear it")
    earlier = [*(before.get("earlier") or []),
               *([{name: before[name] for name in ("verdict", "findings", "rubric", "scanned_at")}]
                 if before and judged_by_older_rules(before) else [])]
    # Two readers are two jobs: one that records twice is still one.
    readers = [] if judged_by_older_rules(before) else before.get("readers") or []
    first_time, readers = holder not in readers, list(dict.fromkeys([*readers, holder]))
    first = {name: before.get(name) or empty for name, empty in (("findings", []), ("places", {}))} \
        if len(readers) == 2 and first_time else before.get("first") if len(readers) > 1 else None
    findings, lifted, kept = body["findings"], None, body["places"]
    if body["verdict"] == "blocked":
        # Sentences about a place that holds something private can give it away in other words.
        kept, first = {}, {**first, "places": {}} if first else first
    if before.get("lifted") and not judged_by_older_rules(before) and body["verdict"] == "clear":
        # The second reader found nothing more: the stop stays on record, and so does who lifted it.
        body, findings, lifted = {**body, "verdict": "blocked"}, [*before["findings"], *findings], before["lifted"]
    settings_ops.upsert_by_key(
        DISCLOSURE_VERDICT_SET_ID, DISCLOSURE_VERDICT_REVISION, keys[sha],
        {"verdict": body["verdict"], "findings": findings, "places": kept, "commit": sha,
         "session": payload["session"], "authors": _authors(clone, sha, payload), "rubric": rules,
         "scanned_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "readers": readers,
         **({"needs_two": True} if _needs_two(places) else {}), **({"first": first} if first else {}),
         **({"lifted": lifted} if lifted else {}),
         **({"earlier": earlier} if earlier else {})}, org=org)
    if first_time and body["verdict"] == "clear" and len(readers) < 2 and _needs_two(places):
        from agents.librarian_db import enqueue

        # The second reader is told nothing of the first.
        enqueue(JOB_TYPE, payload=json.dumps({**payload, "commits": [{"sha": sha, "key": keys[sha]}]}))
    return keys[sha]


def judged_by_older_rules(verdict: dict) -> bool:
    """Whether the rules have a new version since *verdict*. Then it says
    nothing any more: what was stopped may be judged once more, and what was
    cleared has to be. ``graph disclosure scan`` asks for both by itself."""
    return verdict.get("rubric") != rules_version()


def not_judged(verdict: dict | None) -> bool:
    """Whether *verdict* decides nothing yet: there is none, the rules have
    changed since, or one of two readers has still to read."""
    return verdict is None or judged_by_older_rules(verdict) or waits_for_second(verdict)


def waits_for_second(verdict: dict) -> bool:
    """Whether a second reader has still to read what *verdict* would let
    through. A stop waits for nobody; lifted, it lets through what its one
    reader may have passed over elsewhere in the document."""
    return bool(verdict.get("needs_two")) and len(verdict.get("readers") or []) < 2 \
        and (verdict.get("verdict") == "clear" or bool(verdict.get("lifted")))


def cleared(verdict: dict | None) -> bool:
    """Whether *verdict* lets its change be published: today's rules found
    nothing that stops it, or a reviewer read what they found and lifted it."""
    return not not_judged(verdict) and (verdict.get("verdict") == "clear" or bool(verdict.get("lifted")))


def _private_terms(org: str) -> list[re.Pattern[str]]:
    """The words the scanner searches for, opened as for a scanner's job.
    Raises VerdictRefused when they can't be: then nothing unsearched is kept."""
    from agents.dispatcher import librarian_vault_links
    from agents.librarians.disclosure_scanner.verify_commit import CannotSearch, terms_of
    from agents.session_launcher import _vault_link_payloads

    files = _vault_link_payloads(librarian_vault_links(JOB_TYPE, org))[0]
    try:
        return terms_of([line for text in files.values() for line in text.decode("utf-8").split("\n")])
    except CannotSearch:
        raise VerdictRefused("your sentence could not be searched for private words here; nothing was lifted") from None


def lift(by: str, reviewers: list[str], key: str, why: str, org: str) -> None:
    """*by*, one of *reviewers* or the operator, has read what the check
    stopped at *key* and says that it is a false alarm. The stop and its findings
    stay on the record, under their name. No second model does this, and
    nobody does it for a key or a password: that is taken out of the change.
    A document still waits for its second reader (:func:`waits_for_second`)."""
    from tools.graph import settings_ops
    from tools.landing.record import OPERATOR

    if by != OPERATOR and by not in reviewers:
        raise VerdictRefused("only a reviewer or the operator lifts a stop")
    if not isinstance(why, str) or len(why.split()) < 3 or len(why) > 500:
        raise VerdictRefused("say in one sentence, of at most 500 characters, why it is a false alarm")
    verdict = read([key], org).get(key)
    if verdict is None or judged_by_older_rules(verdict) or verdict.get("verdict") != "blocked":
        raise VerdictRefused("today's rules have not stopped that change")
    if by.partition("@")[0] in (verdict.get("authors") or [verdict.get("session")]):
        raise VerdictRefused("nobody lifts a stop of their own change")
    if any(finding["category"] == "C1" for finding in verdict["findings"]):
        raise VerdictRefused("a key or a password is never lifted: take it out of the change")
    if any(term.search(why) for term in _private_terms(org)):
        raise VerdictRefused("your sentence holds a private word; name its class instead")
    settings_ops.upsert_by_key(
        DISCLOSURE_VERDICT_SET_ID, DISCLOSURE_VERDICT_REVISION, key,
        {**verdict, "lifted": {"by": by, "why": why.strip(),
                               "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}}, org=org)


# ── the check before publishing ─────────────────────────────────────────────


def read(keys: list[str], org: str) -> dict[str, dict]:
    """``{key: verdict}`` among *keys*: rows of *org* signed by one of this
    operator's own dashboards, the only ones that count."""
    from tools.dashboard import jobs

    if not keys:
        return {}
    if len(keys) > 500:                         # what one query takes
        return {**read(keys[:500], org), **read(keys[500:], org)}
    genesis, rows = jobs._read_rows(
        org, DISCLOSURE_VERDICT_SET_ID,
        'supersedes IS NULL AND excludes IS NULL AND "key" IN (' + ",".join("?" * len(keys)) + ")", tuple(keys))
    operator = jobs.operator_persona(genesis)
    return {row["key"]: jobs._payload(row) for row, persona, _by_persona in rows
            if operator is not None and persona == operator}


def waiting(org: str) -> set[str]:
    """The keys a pending or running scan already covers."""
    from agents.librarian_db import list_jobs

    keys = set()
    for status in ("pending", "running"):
        for job in list_jobs(status=status, job_type=JOB_TYPE, limit=1000):
            payload = json.loads(job["payload"] or "{}")
            if payload.get("org") == org:
                keys.update(commit["key"] for commit in payload.get("commits") or [])
    return keys


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True).stdout.decode(
        "utf-8", "replace")


def scan(repo: Path, repo_name: str, commits: list[tuple[str, str]], org: str, session: str) -> int:
    """Queue scans of *commits* ``(sha, key)`` that none waits for, one job
    or more for each author's run of them. Returns how many jobs."""
    from agents.librarian_db import enqueue

    covered, stacks = waiting(org), []
    for sha, key in commits:
        if key in covered:
            continue
        covered.add(key)
        named = _PROVENANCE.search(_git(repo, "log", "-1", "--format=%B", sha, "--"))
        author = named[1] if named else session
        if not stacks or stacks[-1][0] != author:
            stacks.append((author, []))
        stacks[-1][1].append((sha, key))
    jobs = [(author, [{"sha": sha, "key": key} for sha, key in batch])
            for author, stack in stacks for batch in batches(repo, stack)]
    for author, stack in jobs:
        enqueue(JOB_TYPE, payload=json.dumps(
            {"session": author, "clone_session": session, "repo": repo_name, "org": org, "commits": stack}))
    return len(jobs)


def unclear(repo: Path, repo_name: str, shas: list[str], org: str, session: str) -> list[str]:
    """Why *shas* may not be published: a line for each finding that stops
    one, and for each that has no verdict yet, whose scan is queued. Empty
    when every one is clear."""
    keys = [(sha, scan_key(repo, sha)) for sha in shas]
    verdicts, lines, missing = read([key for _sha, key in keys], org), [], []
    for sha, key in keys:
        name = f"{sha[:12]} {_git(repo, 'log', '-1', '--format=%s', sha, '--').strip()[:80]}"
        verdict = verdicts.get(key)
        if not_judged(verdict):
            missing.append((sha, key))
            lines.append(f"{name}: not checked for private information yet"
                         + ("" if not verdict else " by today's rules" if judged_by_older_rules(verdict)
                            else " by a second reader") + "; the check is queued, try again")
        elif not cleared(verdict):
            lines += [f"{name}: {finding['severity']} {finding['category']} at {finding['location']}: "
                      f"{finding['summary']}" for finding in verdict.get("findings") or []
                      if finding["severity"] in BLOCKING] or [f"{name}: stopped by its check"]
    if missing:
        scan(repo, repo_name, missing, org, session)
    return lines
