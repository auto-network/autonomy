"""Tasks the dispatcher starts by itself rest in this version.

Nobody can release one, and one that was released before isn't started. The
small jobs, the actions on a note, a design or a task, and sessions go on.

An operator who needs them on one computer until they are rebuilt says so
there, in a host terminal (``autonomy.machine.tasks-run``). They then run as
before this version.
"""

import logging

logger = logging.getLogger(__name__)

SENTENCE = "Tasks can't run by themselves in this version. Start a session for it."


def resting() -> bool:
    """Whether they rest on this computer; also when that can't be read."""
    try:
        from tools.graph import settings_ops
        from tools.graph.schemas.tasks_run import KEY, SET_ID

        row = settings_ops.read_set_member(SET_ID, KEY, org="machine")
        return (getattr(row, "payload", None) or {}).get("run") is not True
    except Exception:  # noqa: BLE001 - not known, so they rest
        logger.warning("can't tell whether tasks may run here", exc_info=True)
        return True
