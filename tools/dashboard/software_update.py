"""One-click software update: follow the GitHub origin by fast-forward.

A fleet node runs its dashboard straight out of the checkout at ``_REPO_ROOT``
(the container's ``/app`` bind-mount), and the dashboard hot-reloads code on
file change. So "update the software" is exactly ``git fetch origin`` followed
by ``git reset --hard`` onto the tracked origin branch — the reloader picks the
new code up on its own. This module is the whole mechanism: the git math that
tells a machine how far behind origin it is, and the guarded fast-forward that
performs the update.

The author machine is protected structurally, not by a flag. The desktop where
commits are authored is always AHEAD of origin (it holds commits origin has
not received yet), and a hard reset there would destroy that unpushed work. So
``can_update`` requires ``ahead == 0`` — a pure fast-forward — which no author
machine ever satisfies. A follower node is never ahead, only behind, so it only
ever fast-forwards. The "which machines follow origin" question answers itself
from commit history; there is nothing to configure on a node (the zero-config
deploy goal), and a machine cannot reset away work it has not shipped.

The branch followed is the machine's channel, its row in
``software_update.branch`` (graph://2018893a-478 §3.2; master without one). On ``dev`` the
machine moves to the branch tip even when it is not a descendant of the
current commit: successive publishes from different agents need not share a
line (§3.3 step 1). The refusal of a dirty tree applies on every branch.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import json
import logging
import os
import platform
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

from tools.dashboard import software_release

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent

#: The command that recreates the node's containers from the code volume, its
#: only Compose project directory (deploy/recreate.sh, auto-87pkr). An update
#: that touches deploy/ (entrypoint, compose file, Dockerfile) is fully applied
#: only once it has run; the result names it so nobody recreates from a stale
#: compose file somewhere else on the host.
RECREATE_COMMAND = (
    "docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v autonomy-code:/app "
    "--entrypoint sh \"$(docker inspect -f '{{.Config.Image}}' autonomy-dashboard-1)\" "
    "/app/deploy/recreate.sh"
)

# The remote we follow, and the branch on it. A follower tracks the branch
# named in its software_update.branch row (origin/<branch>) regardless of what it named its own
# local checkout — a node may check its release branch out as "shipped", and
# deriving the ref from the local branch name fetches an origin ref that does
# not exist. The origin is the PUBLIC repo over HTTPS, so a follower pulls with
# no key and no credentials (the SSH remote is only the author machine's push
# path).
_ORIGIN = "origin"

#: Branches whose tip may move to a commit that does not descend from the
#: previous one, so a machine following them moves to the tip regardless.
_MOVING_BRANCHES = frozenset({"dev"})
_PUBLIC_ORIGIN_URL = "https://github.com/auto-network/autonomy.git"

# git commands are bounded so a network or lock hiccup can never wedge the
# request thread. The fetch reaches GitHub, so it gets a real network budget;
# the local rev-list/status calls are near-instant.
_LOCAL_TIMEOUT_S = 5
_FETCH_TIMEOUT_S = 45

# Non-interactive SSH: never prompt for a passphrase or host key, and fail fast
# instead of hanging the fetch when the key or network is unavailable.
_GIT_ENV = {
    "GIT_SSH_COMMAND": "ssh -o BatchMode=yes -o ConnectTimeout=10",
    "GIT_TERMINAL_PROMPT": "0",
}


#: In the menu when an update ended badly and nothing plainer is known. What
#: Docker or git said stands in the phase's ``error``.
NOT_FINISHED = "It could not be finished."


class SoftwareUpdateError(RuntimeError):
    """A git step failed in a way that blocks the update."""


def _git(*args: str, timeout: int = _LOCAL_TIMEOUT_S, check: bool = True) -> str:
    import os

    result = subprocess.run(
        ["git", *args],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=timeout,
        env={**os.environ, **_GIT_ENV},
    )
    if check and result.returncode != 0:
        raise SoftwareUpdateError(
            f"git {' '.join(args)} failed ({result.returncode}): "
            f"{result.stderr.strip() or result.stdout.strip()}"
        )
    return result.stdout


def _ensure_origin() -> None:
    """A node image keeps the public origin (deploy/Dockerfile); a code volume
    seeded before that has none. Add it, so such a node self-heals on its
    first check instead of never seeing an update."""
    if _git("remote", "get-url", _ORIGIN, check=False).strip():
        return
    _git("remote", "add", _ORIGIN, _PUBLIC_ORIGIN_URL)
    logger.info("software_update: added missing origin %s", _PUBLIC_ORIGIN_URL)


def _checked_at() -> str | None:
    """When origin was last fetched: git's own FETCH_HEAD mtime, so the answer
    survives restarts and needs no bookkeeping of ours."""
    try:
        git_dir = _git("rev-parse", "--absolute-git-dir").strip()
        mtime = os.path.getmtime(os.path.join(git_dir, "FETCH_HEAD"))
    except (SoftwareUpdateError, subprocess.SubprocessError, OSError):
        return None
    return datetime.fromtimestamp(mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _last_update_path() -> Path:
    from tools.data_paths import DATA_ROOT

    return Path(DATA_ROOT) / "software-update" / "last-update.json"


def last_update() -> dict[str, Any] | None:
    """The most recent applied update on this machine, or None."""
    try:
        return json.loads(_last_update_path().read_text())
    except (OSError, ValueError):
        return None


def _record_update(record: dict[str, Any]) -> None:
    path = _last_update_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(record))
        tmp.replace(path)
    except OSError:
        logger.warning("software_update: could not record the applied update", exc_info=True)


def _track_branch() -> str:
    """The origin branch this machine follows (``software_update.branch``)."""
    from tools.dashboard.software_update_settings import read_branch

    return read_branch()


def _phase_path() -> Path:
    return _last_update_path().with_name("phase.json")


def lock_path() -> Path:
    """The update lock: one update at a time on this machine (auto-ytkfd)."""
    return _last_update_path().with_name("update.lock")


def phase() -> dict[str, Any] | None:
    """Where the latest update on this machine stands, or None: ``phase`` is
    ``asked``, ``fetching``, an action name, ``done`` or ``failed`` (with ``step`` and
    ``error``) (graph://2018893a-478 §3.3 step 3). Every record carries the
    ``id`` of the update that wrote it."""
    try:
        text = _phase_path().read_text()
    except FileNotFoundError:
        return None
    return json.loads(text)


def record_phase(name: str, **fields: Any) -> None:
    """Record the update's phase beside the last-update record."""
    path = _phase_path()
    record = {"phase": name, "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), **fields}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(record))
    tmp.replace(path)


#: The first phase, written where the update is asked for, before its helper is
#: started: whoever looks at the menu then sees it at once.
ASKED = "asked"
#: The helper is a container, and it takes the lock as its first act. Asked for
#: longer ago than this and nobody holds the lock: it never came.
_COMES_WITHIN_S = 120
#: The phase in which a new release's dashboard, already made, is waited for.
STARTING = "starting"
_SOME_MINUTES = "This can take some minutes; you can go on working."
_AWAY = "Starting the new version. This page may be away for a moment."
#: What a person reads while an update runs, by its phase.
_DOING = {
    ASKED: "Looking for the new version…",
    "fetching": "Looking for the new version…",
    "fetching_image": f"Getting the new version. {_SOME_MINUTES}",
    "managed_clone": "Installing the new version…",
    "going_back": "The new version didn't start. The one before is being brought back.",
    "rebuild_node_image": f"Building the new version. {_SOME_MINUTES}",
    # Of an update that a version before 2027 began.
    "rebuild_base_images": f"Preparing new sessions. {_SOME_MINUTES}",
    "rebuild_workspace_images": f"Preparing new sessions. {_SOME_MINUTES}",
}


def _update_runs() -> bool:
    """Whether an update holds the lock now. One that was killed doesn't."""
    try:
        with open(lock_path()) as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except FileNotFoundError:
        return False
    except BlockingIOError:
        return True
    return False


def _under_way(record: dict[str, Any] | None) -> bool:
    """Whether an update runs, or was asked for just now and its helper is still coming."""
    if _update_runs():
        return True
    if (record or {}).get("phase") != ASKED:
        return False
    asked = datetime.strptime(record["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return abs((datetime.now(timezone.utc) - asked).total_seconds()) < _COMES_WITHIN_S


def _in_words(record: dict[str, Any] | None) -> dict[str, str | None]:
    """``doing``, what the update under way does, and ``went_wrong``, why the
    last one ended without the new version; both None when neither is so."""
    name = (record or {}).get("phase")
    if name in (None, "done", ENDED):
        return {"doing": None, "went_wrong": None}
    if name == "failed":
        return {"doing": None, "went_wrong": record.get("says") or NOT_FINISHED}
    if not _under_way(record):
        return {"doing": None, "went_wrong": "It was cut off before it was through. You can start it again."}
    return {"doing": _DOING.get(name, _AWAY), "went_wrong": None}


def _still_true(status: dict[str, Any]) -> bool:
    """Whether the last update's bad end still says something about this node:
    the code is where that update began and there is something to get, or
    where it went, and its image or its services weren't made. Not once the
    node was updated in another way, or somebody went back by hand from a new
    version that ran and didn't answer: they know."""
    record = status["phase"] or {}
    here = status.get("current")
    step = record.get("step") or record.get("phase")
    if here and here == record.get("from") != record.get("to"):
        by_hand = (record.get("phase"), step) == ("failed", STARTING) and not record.get("went_back")
        return bool(status.get("can_update")) and not by_hand
    return bool(here) and here == record.get("to") and step in (REBUILD_NODE_IMAGE, RECREATE)


def _short(sha: str) -> str:
    return sha[:10]


def _commit_list(rev_range: str, limit: int = 25) -> list[dict[str, str]]:
    """`{sha, subject}` for each commit in ``rev_range`` (newest first)."""
    out = _git(
        "log", f"--max-count={limit}", "--format=%h%x00%s", rev_range,
        check=False,
    )
    commits: list[dict[str, str]] = []
    for line in out.splitlines():
        if "\x00" in line:
            sha, subject = line.split("\x00", 1)
            commits.append({"sha": sha, "subject": subject})
    return commits


#: Why an installation from a release can't be updated now, as its owner reads it.
NOT_FOR_THIS_PROCESSOR = "A new version is out, but not for this computer's processor yet."
WAITS_FOR_A_RELEASE = "A new version is on its way. You can get it when its release is out."


def _this_platform() -> str:
    """This computer's, as a release's file names it (``linux/amd64``)."""
    machine = platform.machine().lower()
    return "linux/" + {"x86_64": "amd64", "aarch64": "arm64"}.get(machine, machine)


def _running_image() -> str | None:
    """The image the running dashboard was made from; None when Docker doesn't say."""
    try:
        said = subprocess.run(["docker", "inspect", "-f", "{{.Config.Image}}", _DASHBOARD_CONTAINER],
                              capture_output=True, text=True, timeout=_LOCAL_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return None
    return said.stdout.strip() or None if said.returncode == 0 else None


def _release_status(current: str, tip: str, moving: bool, origin_ref: str) -> dict[str, Any]:
    """What an installation from a release is offered: ``target``, the commit
    to go to, ``release`` with its images, ``image_due`` when the node isn't set to
    those yet, and ``refusal``, why it can't have them. Empty for a node that
    builds its own image.

    On master it goes from release to release. On a moving branch it follows
    the tip like every node, as long as no new image is needed."""
    if not software_release.from_a_release(_REPO_ROOT):
        return {}
    found = software_release.newest(origin_ref, _git)
    due = found is not None and not software_release.fits(_REPO_ROOT, found, _running_image())
    # With its images there is nothing more to get: right after an installation
    # the code is the images' own commit, one before the file's.
    target = tip if moving else found.commit if due else current
    if not moving and target != current and not _git("rev-list", "--max-count=1", f"{current}..{target}").strip():
        target = current                        # already past it: never back
    refusal = None
    if due and _this_platform() not in found.platforms:
        refusal = NOT_FOR_THIS_PROCESSOR
    # The code to go to, or the code that is here, needs an image no release has.
    elif _NODE_IMAGE_FILES & set(change_set(found.commit if found else current, target)):
        refusal = WAITS_FOR_A_RELEASE
    return {"target": target, "release": found, "image_due": due, "refusal": refusal}


def update_status(*, fetch: bool = True) -> dict[str, Any]:
    """How this machine stands relative to origin.

    ``fetch=True`` refreshes the origin ref first (the accurate answer needs a
    network round-trip); pass ``fetch=False`` for a cheap cached read. Any git
    failure degrades to a status carrying ``error`` rather than raising, so the
    profile dropdown can always render *something*.
    """
    branch = _track_branch()
    origin_ref = f"{_ORIGIN}/{branch}"
    status: dict[str, Any] = {
        "track_branch": branch,
        "origin_ref": origin_ref,
        "fetched": False,
        "error": None,
    }
    if fetch:
        try:
            _ensure_origin()
            # A full refspec: the forced update (+) lets the tracking ref
            # follow a branch moved to an unrelated commit.
            _git("fetch", _ORIGIN, f"+refs/heads/{branch}:refs/remotes/{origin_ref}",
                 timeout=_FETCH_TIMEOUT_S)
            status["fetched"] = True
        except (SoftwareUpdateError, subprocess.SubprocessError, OSError) as exc:
            # Fall through to a cached read: a stale behind-count still beats a
            # blank panel, and the caller sees why the fetch didn't land.
            status["error"] = f"fetch failed: {exc}"

    status["checked_at"] = _checked_at()
    status["last_update"] = last_update()
    status["phase"] = phase()
    words = _in_words(status["phase"])
    status.update(doing=words["doing"], went_wrong=None)
    try:
        current = _git("rev-parse", "HEAD").strip()
        current_subject = _git("log", "-1", "--format=%s").strip()
        # An absent origin ref (never fetched, or a fresh clone) is not an error
        # — it just means "nothing to compare against yet".
        origin_present = _git(
            "rev-parse", "--verify", "--quiet", origin_ref, check=False,
        ).strip()
        dirty = bool(_git("status", "--porcelain", "--untracked-files=no").strip())
    except (SoftwareUpdateError, subprocess.SubprocessError, OSError) as exc:
        status["error"] = status["error"] or str(exc)
        status.update(current=None, ahead=0, behind=0, dirty=False,
                      can_update=False, mode="unknown")
        return status

    status.update(
        current=_short(current),
        current_subject=current_subject,
        dirty=dirty,
    )

    if not origin_present:
        status.update(ahead=0, behind=0, can_update=False, mode="unknown",
                      origin_commit=None)
        return status

    moving = branch in _MOVING_BRANCHES
    released = _release_status(current, origin_present, moving, origin_ref)
    target = released.get("target", origin_present)
    ahead = int(_git("rev-list", "--count", f"{origin_ref}..HEAD").strip() or "0")
    behind = int(_git("rev-list", "--count", f"HEAD..{target}").strip() or "0")
    # Does the update touch deploy/ (entrypoint, compose, Dockerfile)? Those
    # need a container recreate, not just a code hot-reload — surface it so the
    # UI can tell the operator a plain update won't fully apply.
    deploy_changed = bool(_git(
        "diff", "--name-only", f"HEAD..{target}", "--", "deploy/",
        check=False,
    ).strip())

    image_due, refusal = released.get("image_due", False), released.get("refusal")
    # At its place, and with the image that belongs there.
    at_tip = current == target and not image_due
    status.update(
        origin_commit=_short(target),
        origin_subject=(_commit_list(f"HEAD..{target}", limit=1)[:1] or
                        [{"subject": ""}])[0].get("subject", ""),
        ahead=ahead,
        behind=behind,
        # A pure fast-forward: behind, not ahead, clean tree. An author machine
        # (ahead > 0) never qualifies — the guardrail is git history itself.
        # On a moving branch: any tip other than this commit, clean tree.
        # From a release: also when only its image is still to come.
        can_update=bool((not at_tip if moving else (behind > 0 or image_due) and ahead == 0)
                        and not dirty and not refusal),
        release=released["release"].tag if released.get("release") else None,
        refusal=refusal,
        # Shown by the page that stands open when nothing answers any more.
        way_back=software_release.WAY_BACK_LINES if released else None,
        # This release was started here and is due again, so the version from
        # before came back, by the updater or by hand: only a person takes it again.
        came_back_from=(status["phase"] or {}).get("release") if released.get("image_due") else None,
        mode="author" if ahead > 0 and not moving else "follower",
        at_tip=at_tip,
        incoming=_commit_list(f"HEAD..{target}"),
        deploy_changed=deploy_changed,
    )
    if _still_true(status):
        status["went_wrong"] = words["went_wrong"]
    return status


@contextlib.contextmanager
def _asking():
    """One at a time looks whether an update runs and writes that one is asked for."""
    path = lock_path().with_name("asked.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def perform_update(*, automatic: bool = False, waits: bool = False) -> dict[str, Any]:
    """Start an update of this checkout onto its branch's tip.

    Refuses, at once, what the guards refuse on the cached origin ref (a dirty
    tree; on master, an author machine ahead of origin). Otherwise starts the
    update helper (:func:`start_apply`) and returns: the fetch, the reset and
    the change set's actions run there, one update at a time
    (:func:`apply_update`), and each phase is recorded (:func:`phase`). The
    first, ``asked``, is recorded here, before the helper is started; when it
    can't be started, ``failed``.

    While an update runs, a person who asks again starts nothing and gets the
    id of the one that runs. An *automatic* one, and one that *waits* (the
    word from another machine that there is something new), starts its helper
    all the same, which waits for its turn; the phase stays the running one's.
    """
    waits = waits or automatic

    def runs_already(record: dict[str, Any] | None) -> dict[str, Any]:
        return {"updated": False, "started": True, "id": (record or {}).get("id"),
                "reason": "An update is under way already."}

    # Before the guards: they judge a checkout the running one may have moved.
    if not waits and _under_way(record := phase()):
        return runs_already(record)
    status = update_status(fetch=False)
    _guard(status)
    update_id = uuid.uuid4().hex
    with _asking():
        if not _under_way(record := phase()):
            record_phase(ASKED, id=update_id, **{"from": status.get("current")})
        elif not waits:
            return runs_already(record)
    try:
        start_apply(update_id, automatic=automatic)
    except SoftwareUpdateError as exc:
        with _asking():
            if (phase() or {}).get("id") != update_id:
                raise                           # another one runs, and the phase is its own
            record_phase("failed", step=ASKED, error=str(exc)[-2000:], id=update_id,
                         says="It could not be started. Nothing was changed.", **{"from": status.get("current")})
        logger.warning("software_update: %s", exc)
        raise SoftwareUpdateError("The update could not be started. Nothing was changed.") from exc
    return {"updated": False, "started": True, "id": update_id,
            "reason": "Update started; its progress shows as the update phase."}


def apply_update(update_id: str, *, automatic: bool = False,
                 fetch_image: Callable[[str], None] | None = None,
                 check_base: Callable[[str], None] | None = None) -> dict[str, Any]:
    """Move this checkout onto its branch's tip, under the update lock (run by
    the update helper, tools/dashboard/software_update_apply). Re-verifies the
    guards under a fresh fetch, then ``reset --hard``. Refuses anything that is
    not a clean fast-forward so it can never destroy unshipped local work. On a
    moving branch (``dev``) it moves to the tip from any clean checkout.

    Returns the applied range and the change set's ``actions``
    (:func:`actions_for`); ``deploy_changed`` and ``recreate_command`` as
    before. Records ``fetching``, ``failed`` at ``fetching`` on a refusal, and
    ``done`` when already at the tip, each with *update_id*.

    An installation from a release gets its images from the release's file:
    *fetch_image* fetches each BEFORE the code moves, raising
    SoftwareUpdateError when it can't. ``images_before`` is what ``.env`` said
    until now, for the way back.
    """
    began = {"id": update_id, "from": _short(_git("rev-parse", "HEAD").strip())}
    record_phase("fetching", **began)
    status: dict[str, Any] = {}
    try:
        status = update_status(fetch=True)
        if status.get("error") and not status.get("fetched"):
            raise SoftwareUpdateError(status["error"])
        _guard(status)
    except SoftwareUpdateError as exc:
        record_phase("failed", step="fetching", error=str(exc), says=status.get("refusal"), **began)
        raise
    if status.get("at_tip", True):
        record_phase("done", id=update_id,
                     **{"from": status.get("current"), "to": status.get("current"), "actions": []})
        return {
            "updated": False,
            "reason": "already up to date",
            "from": status.get("current"),
            "to": status.get("current"),
            "count": 0,
            "commits": [],
            "deploy_changed": False,
            "actions": [],
        }

    before = _git("rev-parse", "HEAD").strip()
    incoming = status.get("incoming", [])
    deploy_changed = status.get("deploy_changed", False)
    moving = status["track_branch"] in _MOVING_BRANCHES
    released = _release_status(before, _git("rev-parse", status["origin_ref"]).strip(), moving, status["origin_ref"])
    release = released["release"] if released.get("image_due") else None
    if release is not None:
        record_phase(FETCH_IMAGE, **began)
        try:
            for image in release.images.values():
                fetch_image(image)
        except SoftwareUpdateError as exc:
            record_phase("failed", step=FETCH_IMAGE, error=str(exc)[-2000:],
                         says="It could not be fetched. Nothing was changed.", **began)
            raise
    target = released.get("target", status["origin_ref"])
    if check_base is not None and release is None and REBUILD_NODE_IMAGE in actions_for(change_set(before, target)):
        try:
            check_base(_base_image(target))
        except SoftwareUpdateError as exc:
            record_phase("failed", step=REBUILD_NODE_IMAGE, error=str(exc)[-2000:], says=str(exc)[-600:], **began)
            raise
    _git("reset", "--hard", target)
    after = _git("rev-parse", "HEAD").strip()
    actions, images_before = actions_for(change_set(before, after)), {}
    if release is not None:
        runs = _running_image()
        images_before = software_release.set_images(_REPO_ROOT, release.images)
        if runs and "@sha256:" in runs:         # .env may name the new one since an update that was cut off
            images_before[software_release.NODE_IMAGE] = runs
        actions = [RECREATE]                    # with the new image every service is new
    _record_update({
        "automatic": automatic,
        "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "from": _short(before),
        "to": _short(after),
        "count": status.get("behind", 0),
    })
    return {
        "updated": True,
        "from": _short(before),
        "to": _short(after),
        "count": status.get("behind", 0),
        "commits": incoming,
        "deploy_changed": deploy_changed,
        "recreate_command": RECREATE_COMMAND if deploy_changed else None,
        "actions": actions,
        "release": release,
        "images_before": images_before,
        "before": before,
    }


def _base_image(commit: str) -> str:
    """The image *commit*'s node image is built on here: ``.env`` names it, or
    the Dockerfile does."""
    named = software_release.env_values(_REPO_ROOT).get("AUTONOMY_BASE_IMAGE")
    if named:
        return named
    recipe = _git("show", f"{commit}:deploy/Dockerfile", check=False)
    return next((line.split("=", 1)[1].strip() for line in recipe.splitlines() if line.startswith("ARG BASE_IMAGE=")), "")


def _guard(status: dict[str, Any]) -> None:
    """Raise SoftwareUpdateError where *status* must not be reset."""
    if status.get("refusal"):
        raise SoftwareUpdateError(status["refusal"])
    if status.get("dirty"):
        raise SoftwareUpdateError(
            "working tree has uncommitted changes; refusing to reset")
    moving = status["track_branch"] in _MOVING_BRANCHES
    if not moving and (status.get("mode") == "author" or status.get("ahead", 0) > 0):
        raise SoftwareUpdateError(
            f"this machine is {status.get('ahead', 0)} commit(s) ahead of "
            f"{status['origin_ref']} (an author machine); refusing hard reset")


#: The update helper (auto-ytkfd). An update outlives the dashboard worker: a
#: reset touching the reload directories replaces the worker within 15-180 s,
#: a node image build takes minutes, and two actions stop the dashboard
#: container itself. So it runs in a container of its own, the
#: RECREATE_COMMAND pattern: the dashboard's image, the Docker socket, the
#: code volume at /app (the node's only Compose project directory) and the
#: data volume, where the lock and the phase live. It runs as ``autonomy``,
#: the code volume's owner (a root git rewrites the tree as root), in the
#: socket's group.
_DASHBOARD_CONTAINER = "autonomy-dashboard-1"
_DOCKER_SOCKET = "/var/run/docker.sock"


def apply_command(image: str, socket_gid: int, update_id: str, *, automatic: bool) -> list[str]:
    return [
        "docker", "run", "-d", "--rm",
        "--user", "autonomy", "--group-add", str(socket_gid),
        "-v", f"{_DOCKER_SOCKET}:{_DOCKER_SOCKET}",
        "-v", "autonomy-code:/app", "-v", "autonomy-data:/app/data",
        "-e", "AUTONOMY_DATA_ROOT=/app/data", "-w", "/app",
        "--entrypoint", "python3", image,
        "-m", "tools.dashboard.software_update_apply", update_id,
        *(["--automatic"] if automatic else []),
    ]


def _socket_gid() -> int:
    return os.stat(_DOCKER_SOCKET).st_gid


def start_apply(update_id: str, *, automatic: bool = False) -> None:
    """Start the update helper; SoftwareUpdateError when it cannot start."""
    inspect = subprocess.run(
        ["docker", "inspect", "-f", "{{.Config.Image}}", _DASHBOARD_CONTAINER],
        capture_output=True, text=True,
    )
    started = inspect
    if inspect.returncode == 0:
        started = subprocess.run(
            apply_command(inspect.stdout.strip(), _socket_gid(), update_id, automatic=automatic),
            capture_output=True, text=True,
        )
    if started.returncode != 0:
        raise SoftwareUpdateError(
            f"could not start the update: {(started.stderr or started.stdout).strip()}")


# ── The change set and what it requires (graph://2018893a-478 §3.3 step 2) ──
# A fixed table, no judgement (R11, R12). Each action is one of these names,
# returned in the order they run.

#: The phase in which a release's images come, before anything is touched.
FETCH_IMAGE = "fetching_image"
#: The last phase of an update that somebody took over by hand.
ENDED = "ended"
REBUILD_NODE_IMAGE = "rebuild_node_image"
RECREATE = "recreate"
HAND_OVER = "hand_over"
RESTART_DISPATCHER = "restart_dispatcher"
RESTART_DASHBOARD = "restart_dashboard"
ACTION_ORDER = (REBUILD_NODE_IMAGE, RECREATE, HAND_OVER, RESTART_DISPATCHER, RESTART_DASHBOARD)

#: The directories the dashboard hot-reloads (deploy/serve.sh --reload-dir).
_RELOAD_DIRS = ("tools/dashboard/", "tools/graph/", "tools/network/", "tools/vault/", "agents/",
                "tools/summaryview/", "tools/disclosure/", "tools/landing/")
_NODE_IMAGE_FILES = frozenset({
    "deploy/Dockerfile", "deploy/requirements.txt", "deploy/requirements.webrtc.txt",
})
_DASHBOARD_RESTART_FILES = frozenset({"deploy/serve.sh", "deploy/entrypoint.sh"})
#: What deploy/serve.sh runs once, before the dashboard, from outside the
#: reload directories: the volume's migration. A new worker never runs it.
_START_ONLY = ("tools/portability.py", "tools/init/")
#: Touched to ask the reloader for a hand-over: a file it watches.
HAND_OVER_FILE = "tools/dashboard/server.py"


def _only_tests_load(path: str) -> bool:
    """Whether a Python file is there for tests alone: in a ``tests``
    directory, or named as pytest names its own. No running service has it."""
    name = path.rpartition("/")[2]
    return "/tests/" in path or name == "conftest.py" or (name.startswith("test_") and name.endswith(".py"))


def actions_for(paths: list[str]) -> list[str]:
    """The actions a change set of repository *paths* requires, in run order.

    - under the reload directories (and ``tools/dashboard/static/``): none,
      the dashboard hot-reloads;
    - a file only tests load, wherever it is: none;
    - any other ``.py`` under ``agents/``: restart the dispatcher,
      which runs ``python3 -m agents.dispatcher`` with no reload;
    - any other ``.py`` under ``tools/`` outside the reload directories: a
      hand-over. The new worker is a fresh interpreter, so it has the new
      file; but the reloader neither notices that file nor waits for it when
      another one starts the worker first, so a watched file is touched once
      the whole change set is on disk (tried with uvicorn 0.44 and watchfiles
      1.3, 2026-12-23);
    - what runs only when the container starts (``tools/portability.py``,
      ``tools/init/``, ``deploy/serve.sh``, ``deploy/entrypoint.sh``):
      restart the dashboard;
    - ``docker-compose.yml``: ``deploy/recreate.sh``;
    - ``deploy/Dockerfile``, ``deploy/requirements.txt``,
      ``deploy/requirements.webrtc.txt``: rebuild the node image, then
      ``deploy/recreate.sh``;
    - anything else: none.

    An update's recreate makes every service anew, changed or not (but not
    the terminals while a session is at work in them), so a change set that
    recreates restarts neither the dispatcher nor the dashboard after it: each
    starts once, and a migration at the dashboard's start isn't cut off by a
    second one.
    """
    needed: set[str] = set()
    for path in paths:
        if _only_tests_load(path):
            continue
        if path.endswith(".py") and path.startswith("agents/"):
            needed.add(RESTART_DISPATCHER)
        elif path in _DASHBOARD_RESTART_FILES or (path.endswith(".py") and path.startswith(_START_ONLY)):
            needed.add(RESTART_DASHBOARD)
        elif path.endswith(".py") and path.startswith("tools/") and not path.startswith(_RELOAD_DIRS):
            needed.add(HAND_OVER)
        elif path == "docker-compose.yml":
            needed.add(RECREATE)
        elif path in _NODE_IMAGE_FILES:
            needed.update((REBUILD_NODE_IMAGE, RECREATE))
    if RECREATE in needed:
        needed -= {HAND_OVER, RESTART_DISPATCHER, RESTART_DASHBOARD}
    if RESTART_DASHBOARD in needed:
        needed.discard(HAND_OVER)
    return [action for action in ACTION_ORDER if action in needed]


def change_set(old: str, new: str) -> list[str]:
    """The repository paths that differ between commits *old* and *new*."""
    return [line for line in _git("diff", "--name-only", old, new).splitlines() if line]


def needs_new_process(path: str) -> bool:
    """Whether a changed repository *path* reaches the dashboard only through
    a new process: the Python it imports, and a plugin's manifest, which it
    reads at start. The reload watches only Python, so a changed manifest
    waits until someone restarts the dashboard. Pages, scripts and styles are
    read from disk at each request. Tests and the graph command-line tool are never
    imported by it (deploy/serve.sh excludes them from the reload)."""
    if path.startswith("tools/dashboard/plugins/") and path.endswith("/plugin.yaml"):
        return True
    return (path.endswith(".py") and path.startswith(("tools/", "agents/"))
            and not _only_tests_load(path) and path != "tools/graph/cli.py")


def announcement(paths: list[str]) -> str:
    """What a machine that follows ``dev`` does when it takes *paths*, in the
    words a landing is announced with before it happens."""
    actions = actions_for(paths)
    if RECREATE in actions:
        said = "full restart of every service, but not of the terminals while a session is at work"
    elif RESTART_DASHBOARD in actions:
        said = "full restart, about 2 minutes"
    elif any(needs_new_process(path) for path in paths):
        said = "hand-over"
    else:
        said = "no restart"
    from agents.image_builder import BASE_INPUTS

    causes = [path for path in paths if {RECREATE, RESTART_DASHBOARD} & set(actions_for([path]))]
    images = [path for path in paths if path in BASE_INPUTS]
    return (said + ("; the dispatcher restarts" if RESTART_DISPATCHER in actions else "")
            + (f" (because of {', '.join(causes)})" if causes else "")
            + (f"; ALL SESSION IMAGES are built anew, within a day; new sessions start on the present ones until then (because of {', '.join(images)})" if images else ""))


def running_against_checkout(started_on: str) -> dict[str, Any]:
    """Whether a process that started on commit *started_on* serves what the
    checkout holds now: ``{checkout, live, waiting_for}``, the last the
    changed files that need a new process. ``live`` is None when git cannot
    say."""
    try:
        checkout = _git("rev-parse", "HEAD").strip()
        waiting = [path for path in change_set(started_on, checkout) if needs_new_process(path)]
    except (SoftwareUpdateError, subprocess.SubprocessError, OSError):
        return {"checkout": None, "live": None, "waiting_for": []}
    return {"checkout": checkout, "live": not waiting, "waiting_for": waiting[:20]}


#: How often the poller re-reads the preference. Checks themselves run every
#: ``interval_minutes``; this only bounds how soon a changed preference acts.
POLL_TICK_S = 60


async def run_poller(
    publish: Callable[[dict[str, Any]], Awaitable[None]],
    *,
    read_preference: Callable[[], dict[str, Any]] | None = None,
    status_fn: Callable[..., dict[str, Any]] = update_status,
    update_fn: Callable[..., dict[str, Any]] = perform_update,
    phase_fn: Callable[[], dict[str, Any] | None] = phase,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    clock: Callable[[], float] = time.monotonic,
    tick_s: float = POLL_TICK_S,
) -> None:
    """The scheduled check (graph://89d3c8df-544 §6, driver S7).

    While ``auto_check`` is on, fetch origin once per ``interval_minutes``;
    with ``auto_install`` also on, apply an available fast-forward right away
    (no idle check: the dashboard hot-reloads and sessions keep running).
    ``publish`` receives ``{behind, can_update, ...}`` when ``behind`` changes,
    and, for an automatic install, ``installed`` once its phase reaches
    ``done`` or ``failed`` (with its step) once it fails (R13: the result is
    reported when the work is done). With ``auto_check`` off nothing is fetched.
    """
    if read_preference is None:
        from tools.dashboard.software_update_settings import read_preference as _read

        read_preference = _read
    last_fetch: float | None = None
    last_behind: int | None = None
    awaiting: str | None = None     # the id of the automatic update under way
    while True:
        try:
            if awaiting is not None:
                current = await asyncio.to_thread(phase_fn)
                if current and current.get("id") == awaiting and current.get("phase") == ENDED:
                    awaiting = None
                elif current and current.get("id") == awaiting and current.get("phase") in ("done", "failed"):
                    awaiting = None
                    status = await asyncio.to_thread(status_fn, fetch=False)
                    last_behind = status.get("behind")
                    outcome = "installed" if current["phase"] == "done" else "failed"
                    logger.info("software_update: automatic update %s: %s", outcome, current)
                    await publish({"behind": status.get("behind"), "can_update": status.get("can_update"),
                                   outcome: current})
            pref = await asyncio.to_thread(read_preference)
            interval_s = max(int(pref.get("interval_minutes") or 360), 30) * 60
            if pref.get("auto_check") and (last_fetch is None or clock() - last_fetch >= interval_s):
                last_fetch = clock()
                status = await asyncio.to_thread(status_fn, fetch=True)
                tried = status.get("release") and status.get("came_back_from") == status["release"]
                if pref.get("auto_install") and status.get("can_update") and awaiting is None and not tried:
                    try:
                        result = await asyncio.to_thread(update_fn, automatic=True)
                    except SoftwareUpdateError as exc:
                        logger.warning("software_update: automatic install refused: %s", exc)
                    else:
                        logger.info("software_update: automatic update %s started", result["id"])
                        awaiting = result["id"]
                        await sleep(tick_s)
                        continue
                behind = status.get("behind")
                if behind != last_behind:
                    last_behind = behind
                    await publish({"behind": behind, "can_update": status.get("can_update")})
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("software_update: poller tick failed")
        await sleep(tick_s)


if __name__ == "__main__":
    # python3 -m tools.dashboard.software_update OLD NEW
    print(announcement(change_set(*sys.argv[1:3])))
