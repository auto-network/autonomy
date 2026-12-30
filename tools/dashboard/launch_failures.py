"""What a person is told about a session that did not start.

The place that fails names a KIND; the sentence comes from the table here.
The raw reason (``lifecycle_detail.reason``) can hold a launch command with a
workspace's keys, or whatever stood on a terminal. It is for this machine's
operator and log, and is never shown, sent or searched for words.
"""

from __future__ import annotations

import json
import subprocess
from string import Formatter

#: The person has to sign in to an assistant first; the page makes a link of it.
NEEDS_ASSISTANT = "assistant-sign-in"

_TRY_LATER = " Retrying now. Start this session again later."

#: kind -> (sentence, what it needs of the person)
KINDS: dict[str, tuple[str, str | None]] = {
    "images-preparing": ("Sessions are still being prepared. Start this session again later.", None),
    "images-no-download": ("Couldn't prepare sessions: a download failed." + _TRY_LATER, None),
    "images-no-space": ("Couldn't prepare sessions: not enough free disk space. Free some space, "
                        "then start this session again.", None),
    "images-not-built": ("Couldn't prepare sessions: the build failed." + _TRY_LATER, None),
    "images-nobody": ("Sessions were not being prepared." + _TRY_LATER, None),
    "workspace-image-no-download": ("Couldn't prepare the workspace: a download failed.", None),
    "workspace-image-no-space": ("Couldn't prepare the workspace: not enough free disk space.", None),
    "workspace-image-not-built": ("Couldn't prepare the workspace: the image build failed.", None),
    "workspace-image-stands-still": ("Couldn't prepare the workspace: the image build stalled. Start the "
                                     "session again to continue the build.", None),
    "wait-not-kept": ("Preparation was interrupted by a restart of the dashboard.", None),
    "image-not-here": ("The workspace image is missing on this computer. Ask a manager of the "
                       "workspace to provide it.", None),
    "sandbox-not-here": ("This workspace requires a sandbox that isn't installed on this computer. "
                         "Start the session on another computer.", None),
    "tools-not-ready": ("Couldn't prepare the session tools. Start this session again.", None),
    "first-message-too-long": ("The first message is too long for Codex: 128 KB at most. Shorten it, or put "
                               "it in a note and name the note.", None),
    "assistant-ended": ("The assistant stopped right after its start.", None),
    "assistant-none": ("No assistant is signed in on this computer. Sign in to an assistant, then "
                       "start this session again.", NEEDS_ASSISTANT),
    "assistant-locked": ("Vault locked. Unlock the vault, then start this session again.", None),
    "assistant-run-out": ("Assistant sign-in expired. Sign in again, then start this session again.", NEEDS_ASSISTANT),
}

#: The person can add the missing secret themselves; the page makes a button of
#: it. What it needs is this and the vault entry: ``secret:<org>:<name>``.
NEEDS_SECRET = "secret:"
#: The person decides how far they trust the organization; its short name follows.
NEEDS_ACCESS = "workspace-access:"

#: kind -> sentence, for a failure that names something: the *about* it was
#: raised with has the organization's name, the secret's, and its vault entry;
#: or what git said, one line that names no command and no secret.
NAMED = {
    "secret-missing": "Missing in your vault: \u201c{secret}\u201d for {org}, needed to fetch the code. "
                      "Add it, then start this session again.",
    "secret-not-described": "Missing in your vault: \u201c{secret}\u201d for {org}, needed to fetch the code. "
                            "Ask a manager of {org} how to add it.",
    "secret-locked": "Vault locked. \u201c{secret}\u201d for {org} is needed to fetch the code. "
                     "Unlock the vault, then start this session again.",
    "github-no-token-named": "GitHub requires a sign-in for this code. Ask a manager of {org} to choose "
                             "one.",
    "trust-unknown": "Couldn't verify {organization}. Try again.",
    "not-trusted": "{workspace} needs full trust in {organization}.",
    "code-stands-still": "Fetching the code stalled: no data for {seconds} seconds.",
    "code-not-fetched": "Couldn't fetch the code. Git: \u201c{said}\u201d.",
}

_IN_THE_LOG = " Details are in the dashboard log."
#: the step it failed in -> sentence, for every failure without a kind
PHASES = {
    "requested": "Couldn't start the session.",
    "preparing": "Couldn't create the session folder.",
    "building_image": "Couldn't build the workspace image.",
    "launching": "Couldn't start the container.",
    "setup": "The workspace setup didn't finish.",
    "waiting_ready": "The assistant took too long to start.",
    "confirming_trust": "The assistant took too long to start.",
    "composer_ready": "The assistant took too long to start.",
    "injecting": "Couldn't deliver the first message.",
}


class LaunchFailure(RuntimeError):
    """A failure with a kind of its own, and its sentence as the text."""

    def __init__(self, kind: str):
        super().__init__(KINDS[kind][0])
        self.kind = kind


def told(exc: BaseException) -> dict:
    """The *kind* and *about* of a failure, as the state writer takes them."""
    return {"kind": getattr(exc, "kind", None), "about": getattr(exc, "about", None)}


def _named(kind: str, about: object) -> dict | None:
    names = about if isinstance(about, dict) else {}
    wanted = {part for _, part, _, _ in Formatter().parse(NAMED[kind]) if part}
    if kind == "secret-missing":
        wanted.add("entry")
    if not all(isinstance(names.get(k), str) and names[k] for k in wanted):
        return None
    if kind in ("not-trusted", "trust-unknown"):
        from tools.dashboard.org_identity import resolve_org_identity
        shown = resolve_org_identity(names["organization"]).get("name") or names["organization"]
        return {"reason": NAMED[kind].format(**{**names, "organization": shown}),
                "needs": NEEDS_ACCESS + names["organization"] if kind == "not-trusted" else None}
    return {"reason": NAMED[kind].format(**names),
            "needs": NEEDS_SECRET + names["entry"] if kind == "secret-missing" else None}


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
    """``{"reason", "needs", "start_again"}`` for the page, the list and the
    broadcast, the first two None where there is nothing to say. *start_again*:
    it failed, and what was chosen for it is known, so another try is the same. *state* is the row's own. An ENDED
    row's reason is the dashboard's own words (set_state's *end_reason*)."""
    from tools.dashboard.dao import dashboard_db

    nothing = {"reason": None, "needs": None,
               "start_again": state == "FAILED" and dashboard_db.launch_choices(row) is not None}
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
        return {**nothing, "reason": sentence, "needs": needs}
    if isinstance(kind, str) and kind in NAMED and (said := _named(kind, detail.get("about"))):
        return {**nothing, **said}
    step = PHASES.get(phase) if isinstance(phase, str) else None
    return {**nothing, "reason": (step or "Couldn't start the session.") + _IN_THE_LOG}
