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
    "workspace-image-no-download": ("This workspace could not be prepared: something it needs could not be "
                                    "downloaded.", None),
    "workspace-image-no-space": ("This workspace could not be prepared: this computer has too little free "
                                 "disk space.", None),
    "workspace-image-not-built": ("This workspace could not be prepared: building its image failed.", None),
    "workspace-image-stands-still": ("This workspace could not be prepared: building its image stood still. "
                                     "What is done is kept; started again, it goes on from there.", None),
    "wait-not-kept": ("It was still being prepared when the dashboard started anew.", None),
    "image-not-here": ("The image this workspace starts from isn't on this computer, and nothing here "
                       "builds it. Somebody who manages the workspace has to set that right.", None),
    "sandbox-not-here": ("This workspace runs its sessions inside a protection that isn't installed on "
                         "this computer, so it wasn't started. It starts on a computer that has it.", None),
    "tools-not-ready": ("The tools your sessions work with could not be prepared. Start this one "
                        "again in a moment.", None),
    "assistant-ended": ("Its assistant ended as soon as it had started.", None),
    "assistant-none": ("No assistant is signed in on this computer yet. Sign in to one, then start "
                       "this session again.", NEEDS_ASSISTANT),
    "assistant-locked": ("The sign-in to your assistant is in the vault, and the vault is locked. "
                         "Open it with your password, then start this session again.", None),
    "assistant-run-out": ("The sign-in to your assistant has run out. Sign in again, then start "
                          "this session again.", NEEDS_ASSISTANT),
}

#: The person can add the missing secret themselves; the page makes a button of
#: it. What it needs is this and the vault entry: ``secret:<org>:<name>``.
NEEDS_SECRET = "secret:"

#: The person can say yes; the page opens the request. What it needs is this and
#: the request's id in Central.
NEEDS_APPROVAL = "approval:"
#: They declined it: starting it themselves asks them anew.
ASK_AGAIN = "ask-again"

#: kind -> sentence, for a failure that names something: the *about* it was
#: raised with has the organization's name, the secret's, and its vault entry;
#: or what git said, one line that names no command and no secret.
NAMED = {
    "secret-missing": "To fetch its code it needs your \u201c{secret}\u201d for {org}, which isn't in your "
                      "vault yet. Add it, then start this session again.",
    "secret-not-described": "To fetch its code it needs \u201c{secret}\u201d for {org}, which isn't in your "
                            "vault. Somebody who manages {org} has to say first how members add it.",
    "secret-locked": "To fetch its code it needs \u201c{secret}\u201d for {org}, and your vault is locked. "
                     "Open it with your password, then start this session again.",
    "github-no-token-named": "GitHub wants a sign-in for its code, and {org} hasn't said which one to use. "
                             "Somebody who manages {org} has to set that first.",
    "needs-the-operator": "Not started yet. This workspace gets {what}, and that needs your yes.",
    "code-stands-still": "Its code stopped coming: nothing for {seconds} seconds.",
    "code-not-fetched": "Its code couldn't be fetched. Git says: \u201c{said}\u201d.",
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


def told(exc: BaseException) -> dict:
    """The *kind* and *about* of a failure, as the state writer takes them."""
    return {"kind": getattr(exc, "kind", None), "about": getattr(exc, "about", None)}


_REACH = {True: "full rights on this computer", False: "more rights on this computer"}


def _named(kind: str, about: object) -> dict | None:
    names = about if isinstance(about, dict) else {}
    wanted = {part for _, part, _, _ in Formatter().parse(NAMED[kind]) if part}
    if kind == "secret-missing":
        wanted.add("entry")
    if kind == "needs-the-operator":
        what = _REACH[names.get("reach") == "full"]
        if not (isinstance(names.get("approval"), str) and names["approval"]):
            # Said no to before. The person's own start asks again.
            return {"reason": f"Not started. You declined {what.replace(' on this computer', '')} for this workspace.", "needs": ASK_AGAIN}
        return {"reason": NAMED[kind].format(what=what), "needs": NEEDS_APPROVAL + names["approval"]}
    if not all(isinstance(names.get(k), str) and names[k] for k in wanted):
        return None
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
    return {**nothing, "reason": (step or "It didn't start.") + _IN_THE_LOG}
