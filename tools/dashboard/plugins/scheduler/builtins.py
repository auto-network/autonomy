"""The recurring work that already exists outside this plugin, shown
read-only so the operator sees everything that runs in one place
("how many different places in the product do we deal with recurring
tasks", 2026-11-27).

Three sources, each named on the entry it produces:

* **this machine's crontab**, read live (``crontab -l``) when the dashboard
  can: each line, matched to the catalogue entry that documents it;
* **the catalogue** below: every periodic loop, timer and librarian found
  in the code (with the file and line that defines it), and every cron
  line the repository documents for an operator to install;
* **the librarian types** the dispatcher knows (``LIBRARIAN_TYPES``).

Nothing here is enabled, disabled or edited by the plugin: these entries
move into the scheduler one at a time, each by its own change (the
``moves_by`` field names the bead where one exists).
"""
from __future__ import annotations

import re
import shutil
import subprocess

#: Every entry: id, title, category, kind (scheduled | pipeline), when (in
#: words), runs_on, what, defined_at, and optionally cron (the documented
#: line), cron_match (a substring identifying it in a crontab) and moves_by.
CATALOGUE: tuple[dict, ...] = (
    # ── host crontab lines the repository documents ──
    {"id": "backup-hourly", "title": "Hourly backup", "category": "backup",
     "kind": "scheduled", "when": "Every hour, on the hour", "cron": "0 * * * *",
     "cron_match": "backup-all.sh hourly", "runs_on": "the host's crontab",
     "what": "tools/graph/backup-all.sh hourly: captures every store, pushes offsite",
     "defined_at": "tools/graph/backup-all.sh:16 (installed by hand, backup-setup.sh:57)"},
    {"id": "backup-daily", "title": "Daily backup", "category": "backup",
     "kind": "scheduled", "when": "Every day at 03:00", "cron": "0 3 * * *",
     "cron_match": "backup-all.sh daily", "runs_on": "the host's crontab",
     "what": "tools/graph/backup-all.sh daily", "defined_at": "tools/graph/backup-all.sh:17"},
    {"id": "tls-renew", "title": "TLS certificate renewal", "category": "maintenance",
     "kind": "scheduled", "when": "Monthly, the 1st at 03:00", "cron": "0 3 1 * *",
     "cron_match": "renew-tls-cert.sh", "runs_on": "the host's crontab",
     "what": "tools/dashboard/renew-tls-cert.sh", "defined_at": "tools/dashboard/renew-tls-cert.sh:19"},
    {"id": "image-auto-update", "title": "Nightly session image update", "category": "images",
     "kind": "scheduled", "when": "Nightly", "cron_match": "auto-update-image.sh",
     "runs_on": "the host's crontab",
     "what": "agents/auto-update-image.sh: rebuilds session images through refresh",
     "defined_at": "agents/auto-update-image.sh:2"},
    {"id": "graph-sessions-ingest", "title": "Session ingest", "category": "graph",
     "kind": "scheduled", "when": "Every 10 minutes (per the coordinator; no file documents it)",
     "cron_match": "graph sessions --all", "runs_on": "the host's crontab",
     "what": "graph sessions --all: ingests session transcripts into the graph",
     "defined_at": "CLAUDE.md:69 (documented as a manual step only)"},
    {"id": "git-mirror-refresh", "title": "Git mirror refresh", "category": "git",
     "kind": "scheduled", "when": "Every day at 04:17", "cron": "17 4 * * *",
     "cron_match": "git-mirror", "runs_on": "the host's crontab (planned)",
     "what": "graph job run <workspace>:git-mirror: a signed job",
     "defined_at": "tools/git_mirror/refresh.py:32", "moves_by": "auto-7hn16"},
    {"id": "cache-gc", "title": "Expired cache sweep", "category": "maintenance",
     "kind": "scheduled", "when": "Hourly (documented; nothing runs it)",
     "cron_match": "cache-gc", "runs_on": "nothing schedules it today",
     "what": "graph maintenance cache-gc: deletes expired @cache rows",
     "defined_at": "tools/graph/maintenance/cache_gc.py:12"},
    {"id": "registry-backup", "title": "Registry backup", "category": "backup",
     "kind": "scheduled", "when": "Hourly (systemd timer, up to 5 min random delay)",
     "runs_on": "the registry server's systemd",
     "what": "autonomy-registry-backup.service",
     "defined_at": "tools/network/registry/deploy/autonomy-registry-backup.timer:5"},
    # ── periodic duties inside every dashboard ──
    {"id": "harness-usage-poll", "title": "Account usage readings", "category": "accounts",
     "kind": "scheduled", "when": "Every 15 minutes, while the operator is active",
     "runs_on": "one dashboard of the fleet (singular-duty election)",
     "what": "Reads each account's usage windows: the readings the account ranking uses",
     "defined_at": "tools/dashboard/server.py _harness_usage_poller"},
    {"id": "token-ledger", "title": "Token ledger sweep", "category": "accounts",
     "kind": "scheduled", "when": "Every minute; days settled every 30 minutes",
     "runs_on": "every dashboard", "what": "Counts billed calls from transcripts (token_ledger.sweep)",
     "defined_at": "tools/dashboard/server.py _tokens_rollup_poller"},
    {"id": "codex-credential-refresh", "title": "Codex credential refresh", "category": "accounts",
     "kind": "scheduled", "when": "Every 6 hours",
     "runs_on": "one dashboard of the fleet (singular-duty election)",
     "what": "Refreshes Codex OAuth tokens",
     "defined_at": "tools/dashboard/codex_credentials_refresh.py:760"},
    {"id": "image-build-worker", "title": "Session image rebuilds", "category": "images",
     "kind": "pipeline", "when": "When a workspace's provisioning changes, else every 15 minutes",
     "runs_on": "every dashboard", "what": "image_builder.refresh: base and workspace images",
     "defined_at": "tools/dashboard/image_build_worker.py:39"},
    {"id": "software-update", "title": "Software update check", "category": "maintenance",
     "kind": "scheduled", "when": "Every 6 hours by default (at least 30 minutes)",
     "runs_on": "every dashboard", "what": "Fetches origin; installs a fast-forward when allowed",
     "defined_at": "tools/dashboard/software_update.py:493"},
    {"id": "design-lifecycle", "title": "Quiet design archiving", "category": "maintenance",
     "kind": "scheduled", "when": "Every hour", "runs_on": "every dashboard",
     "what": "Archives designs nobody has touched", "defined_at": "tools/dashboard/design_lifecycle.py:32"},
    {"id": "vault-release-sweep", "title": "Vault lease sweep", "category": "infrastructure",
     "kind": "scheduled", "when": "Every 30 seconds", "runs_on": "every dashboard",
     "what": "Closes secret leases of sessions that are gone",
     "defined_at": "tools/dashboard/vault_release_sweeper.py:39"},
    {"id": "fleet-pause-watch", "title": "Unreachable machine watch", "category": "infrastructure",
     "kind": "scheduled", "when": "Every minute", "runs_on": "every dashboard",
     "what": "Reports rostered machines that cannot be found",
     "defined_at": "tools/dashboard/fleet_pause_watch.py:37"},
    {"id": "dispatcher-cycle", "title": "Dispatcher cycle", "category": "dispatch",
     "kind": "scheduled", "when": "Every 60 seconds", "runs_on": "the dispatcher process",
     "what": "Collects finished runs, launches approved beads and queued librarians",
     "defined_at": "agents/dispatcher.py:264"},
    {"id": "agentic-queue-drain", "title": "Agent action queue", "category": "dispatch",
     "kind": "pipeline", "when": "When an action is queued, else every 5 seconds",
     "runs_on": "every dashboard", "what": "Launches QUEUED agent actions into free slots",
     "defined_at": "tools/dashboard/server.py _agentic_queue_drainer"},
)

#: The dispatcher's librarians, as pipelines: what starts each.
LIBRARIANS: dict[str, dict] = {
    "review_report": {
        "title": "Experience reviewer (librarian)",
        "when": "When a bead dispatch finishes DONE",
        "defined_at": "agents/dispatcher.py:3064 (enqueue), LIBRARIAN_TYPES",
    },
    "mission_curate": {
        "title": "Mission curator (librarian)",
        "when": "When asked (POST /api/librarians/jobs); nothing starts it automatically",
        "defined_at": "server.py api_librarian_enqueue, LIBRARIAN_TYPES",
    },
}

_CRON_FIELDS = 5
_DOW = ("Sundays", "Mondays", "Tuesdays", "Wednesdays", "Thursdays", "Fridays", "Saturdays")


def describe_cron(expr: str) -> str:
    """Common five-field cron forms in words; anything else verbatim."""
    parts = expr.split()
    if len(parts) != _CRON_FIELDS:
        return expr
    minute, hour, dom, month, dow = parts
    every = re.fullmatch(r"\*/(\d+)", minute)
    if every and hour == dom == month == dow == "*":
        return f"Every {every.group(1)} minutes"
    if not (minute.isdigit() and month == "*"):
        return f"cron {expr}"
    if hour == "*" and dom == dow == "*":
        return "Every hour" + (f" at :{int(minute):02d}" if int(minute) else ", on the hour")
    if not hour.isdigit():
        return f"cron {expr}"
    at = f"{int(hour):02d}:{int(minute):02d}"
    if dom == "*" and dow == "*":
        return f"Every day at {at}"
    if dom == "*" and dow.isdigit() and 0 <= int(dow) <= 7:
        return f"{_DOW[int(dow) % 7]} at {at}"
    if dow == "*" and dom.isdigit():
        return f"Monthly, day {int(dom)} at {at}"
    return f"cron {expr}"


def parse_crontab(text: str) -> list[dict]:
    """``[{cron, command}]`` for each schedule line (comments, blank lines
    and variable assignments skipped; ``@hourly``-style kept whole)."""
    out = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", line):
            continue
        if line.startswith("@"):
            cron, _, command = line.partition(" ")
        else:
            fields = line.split(None, _CRON_FIELDS)
            if len(fields) <= _CRON_FIELDS:
                continue
            cron, command = " ".join(fields[:_CRON_FIELDS]), fields[_CRON_FIELDS]
        out.append({"cron": cron, "command": command.strip()})
    return out


def read_crontab() -> tuple[str | None, str]:
    """``(text, how)``: this process's user's crontab, or None and why."""
    if shutil.which("crontab") is None:
        return None, "no crontab on this machine's dashboard (it runs in a container)"
    try:
        done = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, f"crontab unreadable: {exc}"
    if done.returncode != 0:
        return "", "no crontab for the dashboard's user"
    return done.stdout, "read live from this machine's crontab"


def _short(command: str) -> str:
    return command if len(command) <= 160 else command[:157] + "..."


def inventory(crontab_text: str | None = None, crontab_how: str = "not read",
              librarian_types=None) -> dict:
    """Every read-only entry, and how the crontab was read."""
    lines = parse_crontab(crontab_text) if crontab_text else []
    claimed: set[int] = set()
    entries: list[dict] = []
    for item in CATALOGUE:
        entry = {**item, "source": "catalogue", "read_only": True}
        match = item.get("cron_match")
        if match and crontab_text is not None:
            hit = next((i for i, ln in enumerate(lines)
                        if i not in claimed and match in ln["command"]), None)
            if hit is not None:
                claimed.add(hit)
                entry["installed"] = {"cron": lines[hit]["cron"],
                                      "command": _short(lines[hit]["command"])}
                entry["when"] = describe_cron(lines[hit]["cron"])
                entry["source"] = "crontab"
            else:
                entry["installed"] = None
        entries.append(entry)
    for i, ln in enumerate(lines):
        if i in claimed:
            continue
        entries.append({
            "id": f"crontab-{i + 1}", "title": _short(ln["command"]).split()[0].rsplit("/", 1)[-1],
            "category": "crontab", "kind": "scheduled", "when": describe_cron(ln["cron"]),
            "runs_on": "the host's crontab", "what": _short(ln["command"]),
            "defined_at": "this machine's crontab only", "source": "crontab",
            "installed": {"cron": ln["cron"], "command": _short(ln["command"])},
            "read_only": True,
        })
    names = list(librarian_types) if librarian_types is not None else list(LIBRARIANS)
    for name in names:
        spec = LIBRARIANS.get(name, {})
        entries.append({
            "id": f"librarian-{name.replace('_', '-')}",
            "title": spec.get("title", f"{name} (librarian)"),
            "category": "librarian", "kind": "pipeline",
            "when": spec.get("when", "When the dispatcher's librarian queue holds a job"),
            "runs_on": "the dispatcher (librarian queue)",
            "what": f"A headless librarian agent, LIBRARIAN_TYPES[{name!r}]",
            "defined_at": spec.get("defined_at", "agents/dispatcher.py LIBRARIAN_TYPES"),
            "source": "dispatcher", "read_only": True,
        })
    return {"entries": entries, "crontab": crontab_how}


def live_librarian_types() -> list[str] | None:
    try:
        from agents.dispatcher import LIBRARIAN_TYPES
        return list(LIBRARIAN_TYPES)
    except Exception:
        return None
