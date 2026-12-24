"""The update helper: one update at a time, then its actions (auto-ytkfd).

Started by ``software_update.start_apply`` in a container of its own, on the
dashboard's image, as ``autonomy``, with the Docker socket, the code volume at
``/app`` and the data volume (graph://2018893a-478 §3.3 steps 1-3).

It takes the update lock (``software_update.lock_path``, an ``flock``),
waiting while another update holds it, so a notify that arrives mid-update is
applied after it: never lost, never run alongside, and no reset happens while
another update's actions run. Holding the lock it fetches the branch tip,
moves to it (``software_update.apply_update``) and runs the change set's
actions. Only the holder writes the phase.

Every Compose command runs from ``/app``, the node's only Compose project
directory, with its ``.env`` and ``docker-compose.override.yml``; the recreate
is ``deploy/recreate.sh``, as ``software_update.RECREATE_COMMAND`` runs it,
with ``--force-recreate``: by itself Compose renews only the services whose
settings or image changed, and the others would go on with the old code.

    python3 -m tools.dashboard.software_update_apply UPDATE_ID [--automatic]
"""

from __future__ import annotations

import fcntl
import subprocess
import sys
import time
from datetime import datetime, timezone

from agents import image_builder
from agents import workspace_manager as wm
from tools.dashboard import software_release
from tools.dashboard import software_update as su

#: The phase in which the platform's managed clones move to the deployed commit.
MANAGED_CLONE = "managed_clone"
#: The phase in which a new release's dashboard starts.
STARTING = "starting"

COMMANDS: dict[str, list[str]] = {
    su.REBUILD_NODE_IMAGE: ["docker", "compose", "build", "dashboard"],
    su.RECREATE: ["sh", "deploy/recreate.sh", "--force-recreate"],
    su.HAND_OVER: ["touch", "--no-create", su.HAND_OVER_FILE],
    su.RESTART_DISPATCHER: ["docker", "compose", "restart", "dispatcher"],
    su.RESTART_DASHBOARD: ["docker", "compose", "restart", "dashboard"],
}


#: How long a dashboard on a new release's image may take until it answers.
ANSWERS_WITHIN_S = 300
NOT_ANSWERING = (
    "The new version was installed, but it doesn't answer. To go back to {was}, run "
    "install-published.sh again with that release's file and --allow-downgrade.")


def fetch_image(image: str, *, runner=subprocess.run) -> None:
    """Fetch a release's *image*; SoftwareUpdateError when it can't be had."""
    result = runner(["docker", "pull", "--quiet", image], capture_output=True, text=True)
    if result.returncode != 0:
        raise su.SoftwareUpdateError(
            f"docker pull {image}: " + (result.stderr or result.stdout).strip()[-1500:])


#: Which Python: its version, and whether it is the free-threaded build.
_WHICH_PYTHON = "import sys, sysconfig; print('%d.%d' % sys.version_info[:2] + ('t' if sysconfig.get_config_var('Py_GIL_DISABLED') else ''))"


def check_base(base: str, *, runner=subprocess.run) -> None:
    """Refuse to build the node's image on another Python than the running
    one: what is installed for one doesn't load in the other, and the node
    would not start. SoftwareUpdateError, before anything is touched."""
    def python_of(*where: str) -> str:
        said = runner(["docker", *where, "-c", _WHICH_PYTHON], capture_output=True, text=True)
        return said.stdout.strip() if said.returncode == 0 else ""

    runs = python_of("exec", su._DASHBOARD_CONTAINER, "python3")
    would = python_of("run", "--rm", "--network", "none", "--entrypoint", "python3", base) if base else ""
    if not runs or not would:
        raise su.SoftwareUpdateError(
            f"The update builds the node's image, and which Python it would have can't be told ({base or 'no base image'}). "
            "Nothing was changed.")
    if runs != would:
        raise su.SoftwareUpdateError(
            f"The update would build the node's image with Python {would}, and it runs {runs}. Nothing was changed. "
            "Set AUTONOMY_BASE_IMAGE in .env to an image with the Python it runs.")


def _answers(*, runner, sleep=time.sleep, clock=time.monotonic) -> bool:
    """Wait until the new dashboard is healthy."""
    end = clock() + ANSWERS_WITHIN_S
    while clock() < end:
        state = runner(["docker", "inspect", "-f", "{{if .State.Health}}{{.State.Health.Status}}{{end}}",
                        su._DASHBOARD_CONTAINER], capture_output=True, text=True)
        if state.returncode == 0 and state.stdout.strip() == "healthy":
            return True
        sleep(5)
    return False


def _go_back(result: dict, span: dict, *, runner) -> None:
    """The services could not be made with the new images: the ones before,
    and their code. Says in the phase whether that worked."""
    why = (su.phase() or {}).get("error", "")
    software_release.set_images(su._REPO_ROOT, result["images_before"])
    su._git("reset", "--hard", result["before"])
    back = runner(COMMANDS[su.RECREATE], cwd=str(su._REPO_ROOT), capture_output=True, text=True)
    worked = back.returncode == 0
    su.record_phase("failed", step=su.RECREATE, went_back=worked,
                    says="The new version could not be started. "
                         + ("The version from before runs again." if worked else "Going back failed as well."),
                    error=(why if worked else f"{why}\nand going back: {(back.stderr or back.stdout).strip()}")[-2000:], **span)


def _installed_tag() -> str:
    """The release this node says it runs, for whoever wants it back."""
    try:
        text = (su._last_update_path().parent.parent / "release" / "installed.env").read_text(encoding="utf-8")
    except OSError:
        return "the release you had"
    return next((line.split("=", 1)[1] for line in text.splitlines() if line.startswith("AUTONOMY_RELEASE_TAG=")),
                "the release you had")


def run(actions: list[str], span: dict, *, runner=subprocess.run, last: str = "done") -> bool:
    """Run *actions* in order from /app, recording each phase; stop at the
    first that fails, recording ``failed`` with its step. Then, every time,
    the session images' refresh (auto-eamj8), its two phases recorded; a
    failed base or workspace build is ``failed`` at its phase. True when all
    ran, and then the phase is *last*."""
    for action in actions:
        su.record_phase(action, **span)
        result = runner(COMMANDS[action], cwd=str(su._REPO_ROOT), capture_output=True, text=True)
        if result.returncode != 0:
            su.record_phase("failed", step=action,
                            error=(result.stderr or result.stdout).strip()[-2000:], **span)
            return False
    # auto-eamj8's staleness check, after the actions, every time
    # (graph://2018893a-478 §3.3 step 2, last row).
    # What waits (auto-r26li) the dashboard's worker builds later.
    results = image_builder.refresh(repo_root=su._REPO_ROOT, background=True,
                                    on_phase=lambda name: su.record_phase(name, **span))
    failed = [r for r in results if r.action in ("failed", "collision")]
    if failed:
        step = image_builder.REFRESH_PHASES[0 if failed[0].workspace_id == "base" else 1]
        su.record_phase("failed", step=step,
                        error="; ".join(f"{r.image}: {r.detail}" for r in failed)[-2000:], **span)
        return False
    su.record_phase(last, **span)
    return True


def update(update_id: str, *, automatic: bool = False, runner=subprocess.run,
           sync_clones=None, sleep=time.sleep) -> bool:
    """One update under the lock: fetch, move to the tip, run the actions."""
    if sync_clones is None:
        sync_clones = wm.sync_platform_clones_to_checkout
    path = su.lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            result = su.apply_update(update_id, automatic=automatic,
                                     fetch_image=lambda image: fetch_image(image, runner=runner),
                                     check_base=lambda base: check_base(base, runner=runner))
        except su.SoftwareUpdateError:
            return False
        if not result["updated"]:
            return True
        span = {"id": update_id, "from": result["from"], "to": result["to"], "actions": result["actions"]}
        # Sessions launched from now on start from the deployed code: the
        # platform's managed clones follow the checkout (auto-7hfrn check 4).
        su.record_phase(MANAGED_CLONE, **span)
        try:
            sync_clones()
        except wm.WorkspaceError as exc:
            su.record_phase("failed", step=MANAGED_CLONE, error=str(exc)[-2000:], **span)
            return False
        release = result.get("release")
        if release is None:
            return run(result["actions"], span, runner=runner)
        was = _installed_tag()
        ran = run(result["actions"], span, runner=runner, last=STARTING)
        if not ran and (su.phase() or {}).get("step") == su.RECREATE:
            _go_back(result, span, runner=runner)
            return False
        # A session image that failed is told as such; the node is the new one all the same.
        if not _answers(runner=runner, sleep=sleep):
            su.record_phase("failed", step=STARTING, error="the dashboard did not become healthy",
                            says=NOT_ANSWERING.format(was=was), **span)
            return False
        software_release.record_installed(su._last_update_path().parent.parent, release,
                                          datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
        if ran:
            su.record_phase("done", **span)
        return ran


def main(argv: list[str]) -> int:
    update_id, *flags = argv
    return 0 if update(update_id, automatic="--automatic" in flags) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
