"""Runs one of these scripts in Chromium. Four at once: a check waits for the page
far longer than it computes, and one after another they took most of an hour.
Every script has a browser session of its own and opens it with ``--new``;
without that agent-browser refuses a second browser beside the first."""
import fcntl
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from tools.test_guard import waiting

#: As many browsers as test_page.py has parts: pytest gives a whole file to one worker.
PLACES = 4
#: The checks that only have to pass.
CHECKS = [
    "card_page", "questions_button", "own_microphone", "card_link", "auto", "auto_note", "auto_opens", "auto_flame", "sections", "rows",
    "overview", "swipe", "glide", "glide_touch", "glide_row", "place", "least_seen", "cards", "sent", "asked", "fits", "foot",
    "overview_phone", "card_talk", "own", "leaves", "document", "document_answers", "document_voice", "document_proposed", "talk", "flip",
    "gone", "replies", "seen", "recheck", "offered", "empty", "silent", "lines", "again", "closed", "last_word", "underway",
    "underway_talk", "locked", "box_owner", "kept_for", "kept_back", "edit", "better", "comments", "comments_more", "comments_spoken",
    "comments_first", "answer_shown", "picked", "inside", "tap_opens", "one_dismiss", "orgs", "first_session", "row", "clear",
    "clear_engine", "send_last", "send_touched", "picture", "final", "quiet", "sign_in", "wide_words", "areas", "look_again", "links",
    "still_loading", "no_answer", "whole_reply", "question_filter", "line_chat", "first_minute", "stopped", "stopped_small", "stopped_wide",
    "card_links", "auto_frame", "control", "signin_refused", "auto_shown", "first_cards",
]


def part(n: int) -> list[str]:
    """The checks of the *n*th file, from 1 to PLACES."""
    return CHECKS[n - 1::PLACES]


@contextmanager
def _place():
    """One of the places, whoever on this computer runs these tests."""
    locks = [open(Path(tempfile.gettempdir()) / f"front-page-browser-tests-{n}.lock", "w") for n in range(PLACES)]
    try:
        with waiting():                 # standing in line isn't the test running
            _take(locks)
        yield
    finally:
        for lock in locks:
            lock.close()


def _take(locks: list) -> None:
    while True:
        for lock in locks:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            return
        time.sleep(0.2)


def run(name: str) -> str:
    with _place():
        r = subprocess.run(["node", str(Path(__file__).parent / f"{name}.cjs")], capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout
