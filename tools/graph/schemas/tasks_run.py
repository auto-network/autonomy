"""``autonomy.machine.tasks-run#1``: this computer goes on with tasks that the
dispatcher starts by itself, while they rest in this version
(agents/tasks_rest.py). No row, and they rest.

The operator writes it in a host terminal::

    graph set add autonomy.machine.tasks-run#1 --key default --org machine --inline '{"run": true}'

Kept on the machine: it is about this one. A session can't write it; no
schema says that one may.
"""

from __future__ import annotations

from .registry import SettingSchema, field, home, publication_band, singleton

SET_ID = "autonomy.machine.tasks-run"
SCHEMA_REVISION = 1
KEY = "default"

SYNOPSIS = {
    "summary": "Whether this computer goes on with tasks the dispatcher starts by itself, while they rest in this version",
    "nouns": ["dispatched tasks", "tasks rest", "bead dispatch"],
    "related_set_ids": ["autonomy.dispatch.limits#1"],
}


@publication_band(max="raw")
@home("machine")
@singleton(key=KEY)
class TasksRunV1(SettingSchema):
    set_id = SET_ID
    schema_revision = SCHEMA_REVISION

    run: bool = field(required=True, description="True: tasks run here as before this version")
