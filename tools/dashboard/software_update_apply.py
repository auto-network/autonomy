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

from agents import image_builder
from agents import workspace_manager as wm
from tools.dashboard import software_update as su

#: The phase in which the platform's managed clones move to the deployed commit.
MANAGED_CLONE = "managed_clone"

COMMANDS: dict[str, list[str]] = {
    su.REBUILD_NODE_IMAGE: ["docker", "compose", "build", "dashboard"],
    su.RECREATE: ["sh", "deploy/recreate.sh", "--force-recreate"],
    su.HAND_OVER: ["touch", "--no-create", su.HAND_OVER_FILE],
    su.RESTART_DISPATCHER: ["docker", "compose", "restart", "dispatcher"],
    su.RESTART_DASHBOARD: ["docker", "compose", "restart", "dashboard"],
}


def run(actions: list[str], span: dict, *, runner=subprocess.run) -> bool:
    """Run *actions* in order from /app, recording each phase; stop at the
    first that fails, recording ``failed`` with its step. Then, every time,
    the session images' refresh (auto-eamj8), its two phases recorded; a
    failed base or workspace build is ``failed`` at its phase. True when all
    ran."""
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
    su.record_phase("done", **span)
    return True


def update(update_id: str, *, automatic: bool = False, runner=subprocess.run,
           sync_clones=None) -> bool:
    """One update under the lock: fetch, move to the tip, run the actions."""
    if sync_clones is None:
        sync_clones = wm.sync_platform_clones_to_checkout
    path = su.lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            result = su.apply_update(update_id, automatic=automatic)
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
        return run(result["actions"], span, runner=runner)


def main(argv: list[str]) -> int:
    update_id, *flags = argv
    return 0 if update(update_id, automatic="--automatic" in flags) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
