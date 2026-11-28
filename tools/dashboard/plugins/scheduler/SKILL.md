# Scheduler (the `scheduler` plugin)

Skill revision: **2026-11-28.1** — first release. The live copy is always
at `GET /api/plugins/scheduler/skill`.

One sentence explains the product: **everything that recurs, in one
place: scheduled tasks run on a schedule, pipelines run on an event, each
exactly once, on the host and account it was given, and only after the
operator enabled it.** The decision note is `graph://<decision-note>`;
the plan of record it narrows is `graph://8ecaf8ed-131`.

## The model

A **task** (`scheduler.task`, org-homed, keyed by a slug like
`release-manager-weekly`) has:

- a **trigger**: when it runs.
  - `{"kind":"schedule","days":["mon"],"at":["09:00"],"tz":"America/Los_Angeles"}`
    or `{"kind":"schedule","every_min":360}`, optional `grace_min`
    (default 60). This makes it a **scheduled task**.
  - `{"kind":"event","event":"run_finished","filter":{"status":"DONE","action_prefix":"bead"}}`.
    This makes it a **pipeline**. The events are `run_finished` (a
    headless run reaches a terminal status: filter `action_prefix`,
    `status`, `org`), `session_ended` (filter `project`) and
    `setting_changed` (filter `set_id`, required, and `key_prefix`).
- a **target**: what it runs. There are two kinds, and each is an existing
  thing the plugin starts:
  - `{"type":"agent_action","action":"<dashboard.agent-actions key>","input":"text"}`
    is a headless agent, started exactly as `POST /api/agent-actions/dispatch`
    starts one. The action's template receives `input` and the scheduler's
    context (task, run id, and for pipelines the event, marked untrusted)
    as `{custom_input}`.
  - `{"type":"job","job":"<workspace>:<name>"}` is a deterministic command
    in a container (`autonomy.job.definition`, signed by the operator),
    started exactly as `graph job run` starts one.
- an **account** (agent actions only): `"pool"` (the default) lets the
  launcher's headroom ranking pick the account closest to losing unused
  capacity at its reset. An account id names one account, and the run is
  refused if that account is not usable on the host.
- a **host**, set when the task is enabled: one of the operator's own
  machines. Only that machine fires it.
- a free-text **category**, which the page groups by.

**Enabling** (`scheduler.enable`) is the operator's act in the browser. It
pins exactly the definition they saw. Anyone may disable. Both acts are
kept in the task's history, with who did them.

A **run** (`scheduler.run`, kept seven days) is the audit record. It holds
the slot or event that started it, the host, the pinned definition's hash,
who enabled that definition, the dispatch run or job run it started, the
account chosen and why, and how it ended: `succeeded`, `failed`, `missed`
(past its grace, or a slot that overlapped a running one) or `refused`.

## Rules

- **Exactly once:** a slot is recorded on the host before its run is
  created, run ids are deterministic, and only the enabled host fires.
  A restart never fires a slot twice. A slot missed while the host was down
  is recorded as missed, and only the newest slot inside the grace period
  runs.
- **Pipelines never skip events.** Every matching event gets its own run.
  A pipeline sees only its own organization's events.
- **Edits do not change what runs.** After you edit an enabled task, the
  enabled version keeps running. The page shows "Change waiting for
  review" with the fields that changed, until the operator enables the new
  version.
- `scheduler.enable`, `scheduler.run` and `scheduler.fire-state` are
  route-owned. `graph set add` on them is refused.

## Playbook: an agent adding or changing a task

1. Write the JSON (above) and save it:
   `graph scheduler put <id> task.json` (or `-` for stdin). The reply says
   whether it is enabled, whether your change is waiting, and any
   **problems**: a missing action, or an unsigned job.
2. Tell the operator in chat what you wrote and why. They enable it at
   `/scheduler#task=<id>`. `graph scheduler enable <id>` prints that link;
   it does not enable.
3. For a job target, the job definition must exist and be signed by the
   operator (`graph set add autonomy.job.definition#1 --key <ws>:<name>`
   from the host terminal). The task shows the problem until it is.
4. Check what happened with `graph scheduler show <id>` (history and
   runs) or `graph scheduler runs <id>`.

## Playbook: moving an existing recurring job here

The page's "Already running elsewhere" section lists, read-only:

- every host crontab line;
- every periodic loop in the dashboard and the dispatcher;
- every librarian.

Each entry names the file that defines it. To move one, write the
equivalent task (usually a `job` target for a crontab script, or an
`agent_action` for a librarian). Once the operator enables it, remove the
old schedule in the same change, then update the catalogue in
`builtins.py`.

## Verbs

```bash
graph scheduler list [--builtins] [--json]
graph scheduler show <id> [--json]
graph scheduler put <id> <file|->
graph scheduler rm <id>              # disabled tasks only
graph scheduler enable <id>          # prints where the operator enables it
graph scheduler disable <id>
graph scheduler runs <id> [--limit N]
```

## HTTP surface

```text
GET    /api/scheduler/overview              tasks, read-only entries, events, machines
GET    /api/scheduler/builtins
GET    /api/scheduler/tasks/{id}            view, history, newest 50 runs
PUT    /api/scheduler/tasks/{id}            the definition (route stamps the writer)
DELETE /api/scheduler/tasks/{id}            refused while enabled
POST   /api/scheduler/tasks/{id}/enable     {host?, task_sha256?}; operator's browser only
POST   /api/scheduler/tasks/{id}/disable
GET    /api/scheduler/tasks/{id}/runs
```
