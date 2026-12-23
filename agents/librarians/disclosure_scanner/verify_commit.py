#!/usr/bin/env python3
"""Search one commit, or one file, for the private terms.

    verify_commit.py <sha> <terms-file>...
    verify_commit.py --text <file> <terms-file>...

Run in the repository. Reads the commit's message and the lines it adds. A
terms file has one term a line: plain text, ``old==>new`` (its left side), or
``regex:<python re>``; blank lines and ``#`` lines are skipped. Plain text
matches in capitals or small letters alike; a regex matches as written.

Prints ``rule#<n> <path>:<line>`` or ``rule#<n> commit-message`` for each hit:
the rule's number in the files, counted together, NEVER the text it matched.
Exits 1 when there is a hit, 2 when it could not search. Standard library
only: it runs in a container without this repository's packages.
"""

from __future__ import annotations

import re
import subprocess
import sys

_HUNK = re.compile(r"^@@ -\S+ \+(\d+)")


class CannotSearch(Exception):
    """The search did not happen, which must never read as an answer."""


def load_terms(paths: list[str]) -> list[re.Pattern[str]]:
    lines: list[str] = []
    for path in paths:
        with open(path, encoding="utf-8") as text:
            lines += text.read().split("\n")
    return terms_of(lines)


def terms_of(lines: list[str]) -> list[re.Pattern[str]]:
    terms = []
    for line in lines:
        if not line.strip() or line.startswith("#"):
            continue
        term = line.split("==>", 1)[0]
        try:
            terms.append(re.compile(term[6:]) if term.startswith("regex:")
                         else re.compile(re.escape(term), re.IGNORECASE))
        except re.error:
            # The message names the rule by number: the term is private.
            raise CannotSearch(f"rule#{len(terms) + 1} is not a valid regular expression") from None
    if not terms:
        raise CannotSearch("the terms files hold no terms")
    return terms


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, check=True).stdout.decode("utf-8", "replace")


def added_lines(sha: str):
    """``(path, line number, text)`` of every line *sha* adds, and of every
    path it adds or changes (line 0: a file's name is published too)."""
    diff = _git("-c", "core.quotePath=false", "show", "--first-parent", "-m", "--no-ext-diff", "--no-textconv",
                "--no-color", "--no-renames", "--text", "--format=", "--unified=0",
                "--src-prefix=a/", "--dst-prefix=b/", sha, "--")
    path, number, left = "", 0, 0
    for line in diff.split("\n"):
        # Inside a hunk every line is content, whatever it looks like.
        if left > 0 and line.startswith("+"):
            yield path, number, line[1:]
            number, left = number + 1, left - 1
            continue
        if line.startswith("diff --git "):
            left = 0
        elif left <= 0 and line.startswith("+++ "):
            path = line[4:].rstrip("\t").removeprefix("b/")
            if path != "/dev/null":
                yield path, 0, path
        elif line.startswith("@@ "):
            number = int(_HUNK.match(line)[1])
            count = line.split(" +", 1)[1].split(" ", 1)[0].partition(",")[2]
            left = int(count) if count else 1


def main(argv: list[str]) -> int:
    if len(argv) < 2 or (argv[0] == "--text" and len(argv) < 3):
        print(__doc__, file=sys.stderr)
        return 2
    hits = []
    if argv[0] == "--text":
        terms = load_terms(argv[2:])
        with open(argv[1], encoding="utf-8", errors="replace") as text:
            for number, line in enumerate(text, 1):
                hits += [f"rule#{n} {argv[1]}:{number}" for n, rx in enumerate(terms, 1) if rx.search(line)]
    else:
        terms = load_terms(argv[1:])
        message = _git("log", "-1", "--format=%B", argv[0], "--")
        hits += [f"rule#{n} commit-message" for n, rx in enumerate(terms, 1) if rx.search(message)]
        for path, number, line in added_lines(argv[0]):
            # A path that itself matches is named by its commit, not repeated.
            shown = "a file's name" if number == 0 else f"{path}:{number}"
            if any(rx.search(path) for rx in terms):
                shown = f"a file's name, line {number}" if number else shown
            hits += [f"rule#{n} {shown}" for n, rx in enumerate(terms, 1) if rx.search(line)]
    print("\n".join(hits) if hits else "no private term found")
    return 1 if hits else 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except CannotSearch as exc:
        print(f"could not search: {exc}", file=sys.stderr)
        sys.exit(2)
    except Exception as exc:  # noqa: BLE001 -- a crash exits 1, which means a hit
        print(f"could not search: {type(exc).__name__}", file=sys.stderr)
        sys.exit(2)
