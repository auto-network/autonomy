"""What a person is told about a session that did not start.

The place that fails names a KIND; the sentence comes from the table here.
The raw reason (``lifecycle_detail.reason``) can hold a launch command with a
workspace's keys, or whatever stood on a terminal. It is for this machine's
operator and log, and is never shown, sent or searched for words.
"""

from __future__ import annotations

import json
import subprocess

#: The person has to sign in to an assistant first; the page makes a link of it.
NEEDS_ASSISTANT = "assistant-sign-in"

_TRY_LATER = " It is being tried again now, which takes about ten minutes. Start this one again then."

#: kind -> (sentence, what it needs of the person)
KINDS: dict[str, tuple[str, str | None]] = {
    "images-preparing": ("Your sessions are still being prepared. The first time takes about ten "
                         "minutes. Start this one again then.", None),
    "images-no-download": ("Your sessions could not be prepared: something they need could not be "
                           "downloaded." + _TRY_LATER, None),
    "images-no-space": ("Your sessions could not be prepared: this computer has too little free disk "
                        "space. Free some, then start this session again.", None),
    "images-not-built": ("Your sessions could not be prepared: building them failed." + _TRY_LATER, None),
    "images-nobody": ("Nothing was preparing your sessions." + _TRY_LATER, None),
    "tools-not-ready": ("The tools your sessions work with could not be prepared. Start this one "
                        "again in a moment.", None),
    "assistant-none": ("No assistant is signed in on this computer yet. Sign in to one, then start "
                       "this session again.", NEEDS_ASSISTANT),
    "assistant-locked": ("The sign-in to your assistant is in the vault, and the vault is locked. "
                         "Open it with your password, then start this session again.", None),
    "assistant-run-out": ("The sign-in to your assistant has run out. Sign in again, then start "
                          "this session again.", NEEDS_ASSISTANT),
}

_IN_THE_LOG = " The details are in the dashboard's log."
#: the step it failed in -> sentence, for every failure without a kind
PHASES = {
    "requested": "It could not be started.",
    "preparing": "Setting up its folder failed.",
    "building_image": "Its workspace's image could not be built.",
    "launching": "Its container didn't start.",
    "setup": "Its setup didn't finish.",
    "waiting_ready": "Its assistant didn't get ready in time.",
    "confirming_trust": "Its assistant didn't get ready in time.",
    "composer_ready": "Its assistant didn't get ready in time.",
    "injecting": "Its first message didn't reach the assistant.",
}


class LaunchFailure(RuntimeError):
    """A failure with a kind of its own, and its sentence as the text."""

    def __init__(self, kind: str):
        super().__init__(KINDS[kind][0])
        self.kind = kind


def raw_reason(exc: BaseException) -> str:
    """The reason the row and the log keep. A command that failed or took too
    long is not in it: its arguments carry the workspace's variables."""
    if isinstance(exc, LaunchFailure):
        return str(exc)
    if isinstance(exc, subprocess.TimeoutExpired):
        return f"TimeoutExpired: a command took longer than {exc.timeout:g} s"
    if isinstance(exc, subprocess.CalledProcessError):
        return f"CalledProcessError: a command ended with {exc.returncode}"
    return f"{type(exc).__name__}: {exc}"


def shown(row: dict, state: str) -> dict:
    """``{"reason", "needs"}`` for the page, the list and the broadcast, each
    None where there is nothing to say. *state* is the row's own. An ENDED
    row's reason is the dashboard's own words (set_state's *end_reason*)."""
    nothing = {"reason": None, "needs": None}
    if state not in ("ENDED", "FAILED"):
        return nothing
    try:
        detail = json.loads(row.get("lifecycle_detail") or "{}")
    except (TypeError, ValueError):
        detail = {}
    if not isinstance(detail, dict):
        detail = {}
    if state == "ENDED":
        own = detail.get("reason")
        return {**nothing, "reason": own if isinstance(own, str) and own else None}
    kind, phase = detail.get("kind"), detail.get("failed_phase")
    if isinstance(kind, str) and kind in KINDS:
        sentence, needs = KINDS[kind]
        return {"reason": sentence, "needs": needs}
    step = PHASES.get(phase) if isinstance(phase, str) else None
    return {**nothing, "reason": (step or "It didn't start.") + _IN_THE_LOG}
