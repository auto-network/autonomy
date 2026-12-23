#!/usr/bin/env python3
"""Everything one commit makes public, in pages, and the verdict on it.

    read_commit.py <sha>                 how many pages it has
    read_commit.py <sha> <page>          one page
    read_commit.py --record <sha> <verdict.json> <terms-file> <code>...

A page holds whole lines: the message, then each file's added lines with their
numbers. Nothing is cut; a line longer than a page goes on in the next. Only
files that a tool writes (GENERATED, a rule here, never the reader's choice)
are named instead of shown, with every address in them. Each
page ends in a code, and ``--record`` writes the verdict only with the code of
every page, in order: a verdict on a commit that was skimmed is worth nothing
(trial of 2026-12-23). ``--check`` instead of ``--record`` writes nothing. The
dashboard writes it, and asks ``--codes <sha> <code>...``, ``--places <sha>``
and ``--cleaned <sha>`` itself. ``--message`` prints what the author is told.

Exits 1 when it refuses, 2 when it could not read, 3 when the commit is too
large for one reader: it then gets no verdict. Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import ssl
import sys
import urllib.error
import urllib.request
from pathlib import Path

from verify_commit import CannotSearch, _git, added_lines, load_terms

#: What this job was told and has said, in its own container.
NOTES = Path("/tmp/disclosure-scan")
#: Below what a session's shell shows of one command's output (30,000).
PAGE_CHARS = 20_000
MAX_PAGES = 30

#: Files a tool writes from others that are read when they change. The search
#: for private terms still covers them (verify_commit.py). A lock file can hold
#: a private address, so addresses are shown.
GENERATED = re.compile(
    r"tools/dashboard/static/js/types/[^/]+\.d\.ts"
    r"|(?:.*/)?(?:package-lock\.json|yarn\.lock|pnpm-lock\.yaml|poetry\.lock|uv\.lock|go\.sum)")
_ADDRESS = re.compile(r"[a-z+]+://[^\s/\"'<>)]+|git@[^\s\"']+", re.IGNORECASE)


def _lines(sha: str):
    yield "== commit message =="
    yield from _git("log", "-1", "--format=%B", sha, "--").rstrip("\n").split("\n")
    binary = {}
    for row in _git("-c", "core.quotePath=false", "show", "--first-parent", "-m", "--no-renames", "--format=",
                    "--numstat", "-z", sha, "--").split("\0"):
        added, _, rest = row.strip("\n").partition("\t")
        if added == "-":
            binary[rest.partition("\t")[2]] = True
    generated: dict[str, list] = {}
    for path, number, text in added_lines(sha):
        if GENERATED.fullmatch(path):
            seen = generated.setdefault(path, [0, set()])
            if number:
                seen[0] += 1
                seen[1].update(_ADDRESS.findall(text))
            continue
        if number == 0:
            yield ""
            yield f"== {path} =="
            if path in binary:
                yield (f"(NOT TEXT: git show '{sha}:{path}' > /tmp/file, then open /tmp/file and look at it; "
                       "if you cannot, it is a BLOCKER of C7)")
        elif path not in binary:
            yield f"{number}: {text}"
    if generated:
        yield ""
        yield "== written by a tool, not shown =="
    for path, (count, addresses) in sorted(generated.items()):
        yield f"{path}: {count} added lines; addresses: {', '.join(sorted(addresses)) or 'none'}"


#: Documents, samples and data, by name. Vendored texts and generated files too:
#: a line that says "a public licence" costs nothing.
_PROSE = re.compile(r"\.(?:md|txt|rst|html?|json|jsonl|csv|tsv|ya?ml|log|svg|xml|sql)$|(?:^|/)(?:fixtures?|samples?|seeds?)/",
                    re.IGNORECASE)
_WORD = re.compile(r"[A-Za-z\u00c0-\u024f]{2,}")
_FIGURE = re.compile(r"(?<![\w.#-])(?:\d+\.\d+|\d{3,})(?![\w-])")
_TRAILER = re.compile(r"[A-Z][A-Za-z]+(?:-[A-Za-z]+)+: ")
MESSAGE = "commit message"
#: Added lines from which a file by name or a message counts, and lines or
#: characters from which a text, and lines from which figures, inside code do.
FILE_LINES, TEXT_LINES, TEXT_CHARS, FIGURE_LINES = 5, 12, 300, 5


def _reads_like_text(line: str) -> bool:
    """A sentence, or part of one, and not a statement of a program."""
    words = _WORD.findall(line)
    return len(words) >= 5 and sum(map(len, words)) > 0.62 * len(line.replace(" ", ""))


def _has_figures(line: str) -> bool:
    """A row of a table or a recording: a number with decimals or three digits.
    The steps of a browser test are full of them and record nothing."""
    return "await " not in line and _FIGURE.search(line) is not None


def _runs(added: list[tuple[int, str]], wanted, least: int) -> list[int]:
    """The first line of each run of at least *least* lines that are *wanted*.
    One other line, a short or a blank one, doesn't end a run."""
    found, run = [], []
    for number, text in added:
        if wanted(text):
            if run and number > run[-1] + 2:
                found.append(run)
                run = []
            run.append(number)
    return [run[0] for run in [*found, run] if len(run) >= least]


def places(sha: str) -> list[str]:
    """What a verdict has to say something about by name, so that nobody
    passes over it in silence: a longer commit message, each document or sample
    the commit adds or extends, and each long text or run of figures inside
    code, as ``path`` or ``path:line``. The search is plain, and the same for
    the reader and the dashboard; a single line, or figures in fewer rows, rest
    on reading."""
    message = [line for line in _git("show", "-s", "--format=%B", sha).splitlines()
               if line.strip() and not _TRAILER.match(line)]
    found = [MESSAGE] if len(message) >= FILE_LINES or sum(map(len, message)) >= TEXT_CHARS else []
    files: dict[str, list[tuple[int, str]]] = {}
    for path, number, text in added_lines(sha):
        if number and not GENERATED.fullmatch(path):
            files.setdefault(path, []).append((number, text))
    for path, added in sorted(files.items()):
        if _PROSE.search(path):
            if len(added) >= FILE_LINES or sum(len(text) for _n, text in added) >= TEXT_CHARS:
                found.append(path)
            continue
        starts = {*_runs(added, _reads_like_text, TEXT_LINES), *_runs(added, _has_figures, FIGURE_LINES)}
        starts |= {number for number, text in added
                   if len(text) >= TEXT_CHARS and _reads_like_text(text[:TEXT_CHARS])}
        found += [f"{path}:{number}" for number in sorted(starts)]
    return found


def passed_over(sha: str, said) -> list[str]:
    """The places of *sha* that *said*, ``{place: sentence}``, leaves out."""
    said = said if isinstance(said, dict) else {}
    return [place for place in places(sha)
            if not isinstance(said.get(place), str) or len(said[place].split()) < 3]


#: Capitalized words that name nobody.
_PLAIN = frozenset("""A An And Are As At But By For From He Her His I If In Is It Its Mr Mrs Ms My No Not Of On Or Our
She So That The Their Then There These They This To We What When Who With You Your""".split())
_NAME_OR_NUMBER = re.compile(r"[\w.+@:/-]*\d[\w.+@:/-]*|[A-Z\u00c0-\u00de][\w\u00c0-\u024f]+")
_AT_LINES = re.compile(r"(.+?):(\d+)(?:-(\d+))?")
#: So many words in a row that also stand in what was found are a quote.
QUOTE_WORDS = 4
LEFT_OUT = "The words were left out: they repeated what was found."


def _names_and_numbers(text: str) -> set[str]:
    """The words of *text* that could be a private value by themselves:
    capitalized ones, and those of four characters or more with a digit."""
    words = {word.strip(".:/-+@") for word in _NAME_OR_NUMBER.findall(text)}
    return {word for word in words if word not in _PLAIN and not word.isupper()
            and (len(word) >= 4 or not any(c.isdigit() for c in word))}


def _rows_of_words(text: str) -> set[tuple[str, ...]]:
    words = re.findall(r"\w+", text.lower())
    return {tuple(words[n:n + QUOTE_WORDS]) for n in range(len(words) - QUOTE_WORDS + 1)}


def _found(sha: str, findings: list) -> str:
    """What *findings* are about: their lines, or the whole file or message
    when they name no line, or the first."""
    wanted: dict[str, list[tuple[int, int]]] = {}
    texts = []
    for finding in findings:
        location = str(finding.get("location"))
        if location == MESSAGE:
            texts.append(_git("show", "-s", "--format=%B", sha))
            continue
        at = _AT_LINES.fullmatch(location)
        first, last = (int(at[2]), int(at[3] or at[2])) if at else (1, 1)
        wanted.setdefault(at[1] if at else location, []).append((first, last if first > 1 else sys.maxsize))
    texts += [text for path, number, text in added_lines(sha)
              if number and any(first <= number <= last for first, last in wanted.get(path, ()))]
    return "\n".join(texts)


def without_what_it_found(sha: str, verdict: dict) -> dict:
    """*verdict* with every sentence replaced that repeats a name, a number or
    a few words in a row of what it found. A verdict is kept, copied to
    every machine and sent to the author: it says of what class a thing is and
    where, and never which."""
    findings = [f for f in verdict.get("findings") or [] if isinstance(f, dict)]
    found = _found(sha, findings) if findings else ""
    names, rows = _names_and_numbers(found), _rows_of_words(found)

    def kept(sentence):
        return LEFT_OUT if names & _names_and_numbers(str(sentence)) or rows & _rows_of_words(str(sentence)) else sentence

    places = verdict.get("places")
    return {**verdict, "findings": [{**f, "summary": kept(f.get("summary"))} for f in findings],
            "places": {place: kept(said) for place, said in places.items()} if isinstance(places, dict) else {}}


def _note(sha: str, lines: list[str]) -> None:
    """Remember what the author is told about *sha* (:func:`message`)."""
    NOTES.mkdir(exist_ok=True)
    (NOTES / f"{sha}.told").write_text("".join(f"- {line}\n" for line in lines), encoding="utf-8")


def message() -> str:
    """What the author is told, or "": the recorded findings and no other words."""
    told = [(path.stem, path.read_text(encoding="utf-8")) for path in sorted(NOTES.glob("*.told"))]
    told = [f"Commit {sha}:\n{lines}" for sha, lines in told if lines]
    if not told:
        return ""
    return ("The check for private information found something. BLOCKER and MUST-FIX stop a commit from being "
            "published. What stands in a commit's message is taken out by rewriting that commit.\n\n" + "\n".join(told))


def pages(sha: str) -> list[str]:
    out, page, size = [], [], 0
    for line in _lines(sha):
        while True:
            room = PAGE_CHARS - size
            if len(line) + 1 <= room:
                page.append(line)
                size += len(line) + 1
                break
            if len(line) + 1 > PAGE_CHARS and room > 200:       # longer than any page: fill this one
                page.append(line[:room - 40] + " [this line goes on]")
                line = "[the same line] " + line[room - 40:]
            out.append("\n".join(page))
            page, size = [], 0
    out.append("\n".join(page))
    return out


def code(sha: str, number: int, page: str) -> str:
    return hashlib.sha256(f"{sha}\0{number}\0{page}".encode("utf-8", "replace")).hexdigest()[:10]


def _pages(sha: str) -> list[str]:
    sha = _git("rev-parse", "--verify", f"{sha}^{{commit}}").strip()
    found = pages(sha)
    if len(found) > MAX_PAGES:
        print(f"TOO LARGE: it adds about {sum(map(len, found)):,} characters, and one reader takes "
              f"{MAX_PAGES * PAGE_CHARS:,}. Record nothing for it; step 8 tells its author to split it, so that "
              "each commit adds less than that. Put data, samples and vendored files in commits of their own; "
              "a single file that is larger needs a person to read it.", file=sys.stderr)
        if len(sys.argv) == 2:                          # its reader asks, not the dashboard
            _note(sha, ["too large for one reader: split it, or a person reads the file that is"])
        raise SystemExit(3)
    return found


def read_whole(sha: str, codes: list[str]) -> bool:
    wanted = [code(sha, n, page) for n, page in enumerate(_pages(sha), 1)]
    missing = [n for n, right in enumerate(wanted, 1) if n > len(codes) or codes[n - 1] != right]
    if missing or len(codes) != len(wanted):
        print(f"refused: {len(wanted)} page(s), and no right code for {missing or 'more than there are'}. "
              "Read those pages.", file=sys.stderr)
        return False
    return True


def _send(body: dict) -> int:
    """The dashboard records it, for the job this container's token names."""
    request = urllib.request.Request(
        os.environ["GRAPH_API"].rstrip("/") + "/api/disclosure/verdict", method="POST",
        data=json.dumps(body).encode(), headers={
            "Content-Type": "application/json", "Authorization": f"Bearer {os.environ['CROSSTALK_TOKEN']}"})
    context = ssl.create_default_context()      # as the graph command: the node's own address
    context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    try:
        with urllib.request.urlopen(request, timeout=150, context=context):
            print("recorded")
            return 0
    except urllib.error.HTTPError as exc:
        print(f"refused by the dashboard: {exc.read().decode('utf-8', 'replace')[:500]}", file=sys.stderr)
        return 1


def record(argv: list[str], write: bool) -> int:
    sha, verdict_file, terms_file, *codes = argv
    sha = _git("rev-parse", "--verify", f"{sha}^{{commit}}").strip()
    if not read_whole(sha, codes):
        return 1
    with open(verdict_file, encoding="utf-8") as text:
        raw = text.read()
    verdict = json.loads(raw)
    if verdict.get("commit") != sha:
        print("refused: the verdict names another commit", file=sys.stderr)
        return 1
    private = load_terms([terms_file])
    # A file whose name is itself private can't be named; only a stop leaves it out.
    silent = [place for place in passed_over(sha, verdict.get("places"))
              if verdict.get("verdict") != "blocked" or not any(rx.search(place) for rx in private)]
    if silent:
        print(f"refused: the verdict says nothing about {len(silent)} place(s). Look at each again and give it one "
              "sentence in \"places\": " + ", ".join(p for p in silent if not any(rx.search(p) for rx in private)),
              file=sys.stderr)
        return 1
    if any(rx.search(raw) for rx in private):
        print("refused: the verdict holds a private term. Name its class and place instead.", file=sys.stderr)
        return 1
    clean = without_what_it_found(sha, verdict)
    if clean["findings"] != verdict.get("findings") or clean["places"] != (verdict.get("places") or {}):
        NOTES.mkdir(exist_ok=True)
        asked = NOTES / f"{sha}.asked"
        if not write or not asked.exists():
            asked.touch()
            print("refused: a sentence of the verdict repeats a name, a number or some words of what it found. Say only "
                  "of what class it is: \"a person's name and illness\", never which. If it happens again, the "
                  "sentence is left out.", file=sys.stderr)
            return 1
        verdict = clean
    if not write:
        print("the verdict could be recorded")
        return 0
    if _send({**verdict, "codes": codes}):
        return 1
    _note(sha, [f"{f['severity']}, {f['category']}, {f['location']}: {f['summary']}"
                for f in verdict.get("findings") or [] if f["severity"] != "INFO"])
    return 0


def main(argv: list[str]) -> int:
    if argv and argv[0] in ("--record", "--check") and len(argv) >= 4:
        return record(argv[1:], argv[0] == "--record")
    if len(argv) >= 2 and argv[0] == "--codes":
        return 0 if read_whole(_git("rev-parse", "--verify", f"{argv[1]}^{{commit}}").strip(), argv[2:]) else 1
    if len(argv) == 2 and argv[0] == "--cleaned":
        sha = _git("rev-parse", "--verify", f"{argv[1]}^{{commit}}").strip()
        print(json.dumps(without_what_it_found(sha, json.load(sys.stdin))))
        return 0
    if argv == ["--message"]:
        print(message(), end="")
        return 0
    if len(argv) == 2 and argv[0] == "--places":
        print(json.dumps(places(_git("rev-parse", "--verify", f"{argv[1]}^{{commit}}").strip())))
        return 0
    if len(argv) not in (1, 2) or argv[0].startswith("-"):
        print(__doc__, file=sys.stderr)
        return 2
    sha = _git("rev-parse", "--verify", f"{argv[0]}^{{commit}}").strip()
    found = _pages(sha)
    if len(argv) == 1:
        print(f"{len(found)} page(s)")
        for place in places(sha):
            print(f"needs a sentence in \"places\": {place}")
        return 0
    number = int(argv[1])
    if not 1 <= number <= len(found):
        print(f"it has {len(found)} page(s)", file=sys.stderr)
        return 2
    print(found[number - 1])
    print(f"-- end of page {number} of {len(found)} · code {code(sha, number, found[number - 1])}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except CannotSearch as exc:
        print(f"could not read: {exc}", file=sys.stderr)
        sys.exit(2)
    except Exception as exc:  # noqa: BLE001 -- anything else is "could not", never an answer
        print(f"could not read: {type(exc).__name__}", file=sys.stderr)
        sys.exit(2)
