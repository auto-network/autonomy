"""Fleet diagnostic report — what state is this node actually in, right now.

Built 2026-08-22 during the SJC acceptance demo, after repeatedly having to
answer "did it sync / does it know who it is / is serving actually up" by
hand: SSH in, grep raw logs, run one-off scripts, and re-derive facts that
were already computed somewhere in the real code. This script collects those
same facts through the SAME functions the dashboard itself uses (never a
re-guess of the logic), so its answer matches what the live system believes.

Run it INSIDE the dashboard container, as the app user (anywhere else it
refuses up front and names this command -- auto-2a69z):
    docker exec -u autonomy -e CROSSTALK_TOKEN autonomy-dashboard-1 \
        python3 -m tools.network.fleet_doctor [--json]

Only there are the stores, the dependencies and the running dashboard all in
reach: from the host terminal a section crashed on a missing module, and a
session container holds no fleet data at all. ``-e CROSSTALK_TOKEN`` passes
the host terminal's bearer, which the running dashboard's /api/fleet/status
accepts as the local operator; without it the live sections read UNKNOWN.

KNOWN LIMITATION, stated up front rather than faked: some state (whether
ConnectorFleetRuntime.scheduler is actually configured inside a *running*
connector subprocess) lives only in that subprocess's memory. A fresh
process like this one cannot see it directly -- this script infers serving
health from external, durable evidence instead (is the subprocess alive,
what does its own log say, does the org it's serving match the org that
SHOULD be serving) and says so plainly rather than guessing.

SCOPE, operator directive (2026-08-25): this is a diagnostic tool, not a
regression suite. Add a check here when an ERROR STATE has real odds of
recurring in production -- a class of failure this file's own checks would
have caught faster than manual log-grepping (the deprecate-orphans-its-own-
catalog-address bug this same night is the model case: a real trigger/
resolver mismatch, not a one-off). Do NOT add a check just because a bug was
found and fixed once with no plausible recurrence path -- that belongs in a
regression test near the code it protects, not here. Every check in this
file should answer a question an operator or another agent might still need
to ask tomorrow.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path


_QUIET = False  # set True in main() for --json: report data still collected, nothing printed but the JSON

#: How recently a connector's own log must have been written for its tail to
#: describe the CURRENT state. Older than this and the tail is history: the
#: connector is still up (its pid was just listed), it simply has not logged
#: lately, so an alarming tail is not evidence of a live fault.
_CONNECTOR_LOG_FRESH_S = 30 * 60.0
#: A peer with no successful pull for this long is WARN, whatever its last
#: result said: the fleet page's 'away' threshold (plugins/fleet/page.js),
#: shared rather than re-chosen. An undiscoverable peer is never attempted,
#: so its last result stays "success" while its age grows (SJC-2,
#: 2026-11-02: "[ok] ... started 43m ago").
PULL_STALE_S = 5 * 60
#: A persona write floor this far behind the newest write this store holds
#: is a fault (fleet_sync_scheduler.PERSONA_FLOOR_BEHIND_S): a difference
#: of positions, as compare_frontiers measures between machines, never an
#: age against the clock (an old floor on a quiet scope is correct).
PERSONA_FLOOR_BEHIND_S = 600


def _observe(path) -> "sqlite3.Connection":
    """Read-only connection for a live database, chosen eyes-open.

    Deliberately NOT immutable=1: immutable ignores the WAL, and a live
    dashboard's long-lived connections keep real state in the WAL for long
    stretches — an immutable doctor would chronically misreport a healthy
    machine as empty. The doctor runs outside the dashboard's quiescence
    gate, so a reading can race a concurrent writer; check_sync_data says
    readings may be unstable instead of pretending the risk away.
    """
    import sqlite3

    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def _section(title: str) -> None:
    if not _QUIET:
        print(f"\n== {title} ==")


def _line(label: str, value, *, warn: bool = False, fail: bool = False) -> None:
    if _QUIET:
        return
    mark = "FAIL" if fail else ("WARN" if warn else "ok  ")
    print(f"  [{mark}] {label}: {value}")


def _age(ns, now_ns: int) -> str:
    """'never' or a compact age; a fact with no time on it reads as current."""
    try:
        ns = int(ns or 0)
    except (TypeError, ValueError):
        ns = 0
    if ns <= 0:
        return "never"
    s = max(0, (now_ns - ns) // 1_000_000_000)
    if s < 120:
        return f"{s}s ago"
    if s < 7200:
        return f"{s // 60}m ago"
    if s < 172800:
        return f"{s // 3600}h ago"
    return f"{s // 86400}d ago"


def _detail(text: str) -> None:
    if not _QUIET:
        print(text)


# ── decisive verdict (read this first) ──────────────────────────────────

def check_verdict(report: dict, api_base: str | None = None,
                  api_token: str | None = None, *, org: str | None = None) -> None:
    """The one line to read before any of the sections below. Same probes,
    same answer, as GET /api/fleet/status -- see fleet_verdict.py. Built
    2026-08-23 specifically so "is it working, and if not why" stops
    requiring an SSH-in-and-grep cycle; run this first, always.

    ASKED of the running dashboard (auto-2a69z). Computed here, in a fresh
    process, the registry/discovery facts do not exist -- they live in the
    dashboard's memory -- so SJC-2's 403 could never reach the top line and
    a stale ComfyUI-only file took it instead. When the dashboard cannot be
    asked the verdict is UNKNOWN, with the reason -- never a partial answer
    computed here."""
    verdict, err = None, "no --api"
    if api_base:
        path = "/api/fleet/status" + (f"?org={org}" if org else "")
        verdict, err = _api_get(api_base, path, api_token)
    if not isinstance(verdict, dict) or "top_line" not in verdict:
        err = err or "malformed reply"
        verdict = {"top_line": "UNKNOWN", "asked_dashboard": {"error": err}}
    else:
        verdict["asked_dashboard"] = {"api": api_base}
    report["verdict"] = verdict
    if _QUIET:
        return
    top = verdict["top_line"]
    if verdict["asked_dashboard"].get("error"):
        print(f"\nVERDICT: {top} -- could not ask the running dashboard: {err}")
    else:
        print(f"\nVERDICT: {top}")
    if verdict.get("action"):
        print(f"  {verdict['action']}")
    cv, dv = verdict.get("connector_version") or {}, verdict.get("dashboard_version") or {}
    if cv.get("status") == "stale":
        print(f"  connector is running {cv.get('process_commit')}, disk has {cv.get('disk_commit')} -- reload it")
    if dv.get("status") == "stale":
        print(f"  this dashboard process is running {dv.get('process_commit')}, disk has {dv.get('disk_commit')} -- reload it")
    counts = (verdict.get("data") or {}).get("counts")
    if counts:
        print(f"  local data: {counts}")
    listener = (verdict.get("direct") or {}).get("listener_verdict") or {}
    status = listener.get("status")
    _line(
        "direct listener", listener.get("detail", "not evaluated"),
        fail=status == "fail", warn=status not in ("ok", "fail"),
    )


# ── discovery, as the running dashboard holds it ─────────────────────────

def _clock(at) -> str:
    if not isinstance(at, (int, float)):
        return "never"
    return time.strftime("%H:%M:%SZ", time.gmtime(at)) + f" ({_fmt_age(at)})"


def _failure(result: dict) -> str:
    if result.get("http_status") is not None:
        return f"HTTP {result['http_status']}: {result.get('body')}"
    return str(result.get("error"))


def check_discovery(report: dict) -> None:
    """Registry discovery, as the RUNNING dashboard holds it (auto-2a69z):
    this machine's last announce and lookup -- time, peers resolved, the
    full error with the registry's response body -- and every rostered peer
    it cannot find, with since when. Read from the verdict the dashboard
    answered; this process has no discovery state of its own."""
    _section("Discovery (asked of the running dashboard)")
    verdict = report.get("verdict") or {}
    discovery = verdict.get("discovery") or {}
    asked = verdict.get("asked_dashboard") or {}
    if asked.get("error") or not discovery.get("available"):
        why = asked.get("error") or "the dashboard holds no reachability cache (not armed)"
        report["discovery"] = {"error": why}
        _line("discovery", f"UNKNOWN -- {why}", warn=True)
        return
    report["discovery"] = discovery
    state = discovery.get("state") or {}
    refusal = discovery.get("refusal")
    cred = state.get("cred") or {}
    _line("credential", f"{cred.get('state', 'not evaluated')}: {cred.get('detail', '')}",
          fail=bool(refusal and refusal.get("step") == "credential"))
    announce = state.get("announce")
    if announce is None:
        _line("last announce", "not attempted", warn=True)
    elif announce.get("ok"):
        _line("last announce", f"ok at {_clock(announce.get('at'))} addrs={announce.get('addrs')}")
    else:
        _line("last announce",
              f"FAILED at {_clock(announce.get('at'))}: {_failure(announce)}", fail=True)
    lookup = state.get("lookup")
    if lookup is None:
        _line("last lookup", "not attempted", warn=True)
    else:
        resolved = f"resolved {lookup.get('resolved')} of {lookup.get('of')} roster peer(s)"
        errors = lookup.get("errors") or {}
        if lookup.get("ok"):
            _line("last lookup", f"ok at {_clock(lookup.get('at'))}, {resolved}",
                  warn=lookup.get("resolved") != lookup.get("of"))
        else:
            _line("last lookup", f"FAILED at {_clock(lookup.get('at'))}, {resolved}"
                  + ("" if errors else f": {_failure(lookup)}"), fail=True)
        for pub, failure in sorted(errors.items()):
            _detail(f"        {pub[:12]}: {_failure(failure)}")
    undiscoverable = discovery.get("undiscoverable") or {}
    paused = discovery.get("paused_peers") or {}
    if not undiscoverable:
        _line("rostered peers not discoverable", "none")
    for pub, entry in sorted(undiscoverable.items()):
        said = paused.get(pub)
        text = said["text"] if said else (
            f"{pub[:12]} not discoverable since {_clock(entry.get('since'))}")
        _line("peer", f"{text} ({entry.get('misses')} miss(es))",
              fail=bool(said), warn=not said)


# ── identity + designation ──────────────────────────────────────────────

def _machine_identity_cross_check() -> tuple[str | None, list[str]]:
    """Read the machine-identity row directly off disk from every path the
    real resolver could mean, rather than trusting only the winner it picks.

    Derives the two candidate paths the SAME way tools.graph.db._org_db_path
    does (via _orgs_dir()), so this works unmodified on the host and inside
    a container with a differently-nested data/orgs layout -- never a
    hardcoded DATA_ROOT-relative guess.

    Found live 2026-08-22: resolve_local_store_path() (tools.data_paths,
    what _org_db_path("machine") delegates to) picks between the local
    store's new home (orgs_dir.parent/"machine.db") and its legacy home
    (orgs_dir/"machine.db") purely by whether the NEW-HOME FILE EXISTS --
    not whether the row being looked up is actually in it. The new home
    here is a large, actively-written file (schema registry, harness
    bootstrap, ...) -- migration is clearly underway -- but the
    machine-identity row specifically, written once at enrollment and never
    touched again, was never copied over, so it's still only in the legacy
    file. Once ANYTHING writes to the new home the resolver treats the
    whole local store as relocated and stops looking at the legacy file at
    all, silently orphaning every row that hasn't itself been rewritten
    since. This is a partial-migration bug, not a wrong-path one -- report
    both files' contents so it's visible instead of silently trusting
    whichever the resolver happens to pick.
    """
    import sqlite3
    from tools.graph.db import _orgs_dir

    orgs_dir = _orgs_dir()
    candidates = [orgs_dir.parent / "machine.db", orgs_dir / "machine.db"]
    found_in: list[str] = []
    machine_id = None
    for path in candidates:
        if not path.exists():
            continue
        try:
            conn = _observe(path)
            row = conn.execute(
                "SELECT payload FROM settings WHERE set_id='autonomy.machine.identity'"
            ).fetchone()
            if row:
                found_in.append(str(path))
                machine_id = json.loads(row[0]).get("machine_id", machine_id)
        except sqlite3.OperationalError:
            continue
    return machine_id, found_in


def check_identity(report: dict) -> None:
    _section("Identity & tunnel designation")
    try:
        from tools.network import machine_boot, fleet_tunnel_server
        from tools.graph.db import _org_db_path

        local_id = machine_boot.machine_id(org="machine")
        disk_id, disk_paths = _machine_identity_cross_check()
        resolver_path = str(_org_db_path("machine"))
        if local_id is None and disk_id is not None:
            _line(
                "machine_boot.machine_id() vs direct disk read",
                f"PARTIAL MIGRATION -- the local store's resolved home "
                f"({resolver_path}) exists and is actively written (schema "
                "registry, harness bootstrap, ...), so the resolver treats "
                "the machine local store as fully relocated there -- but "
                "the machine-identity row itself, written once at "
                "enrollment and never touched since, was never copied over "
                f"and is still only on disk at {disk_paths}. Any process "
                "asking through the normal resolver gets nothing; the live "
                "dashboard likely still answers correctly only because it "
                "cached machine_id in memory back when it WAS reachable. "
                f"Using the disk value ({disk_id[:16]}...) for the rest of "
                "this report.",
                warn=True,
            )
            local_id = disk_id
        elif disk_id is not None and disk_id != local_id:
            _line(
                "machine_boot.machine_id() vs direct disk read",
                f"DISAGREE -- resolver says {local_id!r}, disk says {disk_id!r}",
                fail=True,
            )
        root_pub = fleet_tunnel_server._personal_root_pub()
        state = fleet_tunnel_server.state()
        report["local_machine_id"] = local_id
        report["personal_root_pub"] = root_pub
        report["tunnel_state"] = {
            "allowed": state.allowed,
            "managed": state.managed,
            "reason": state.reason,
            "selected_machine_id": state.selected_machine_id,
            "local_machine_id": state.local_machine_id,
            "active_machine_count": state.active_machine_count,
        }
        _line("local machine_id", local_id or "(none -- not yet enrolled)",
              warn=local_id is None)
        _line("personal root pub",
              root_pub or "(not readable from THIS process -- the vault is warm "
                          "only inside the running worker; see 'Live worker state')",
              warn=root_pub is None)
        is_selected = (
            state.selected_machine_id is not None
            and state.selected_machine_id == local_id
        )
        # NOT a serving fact (auto-clune.7): this flag elects ONE machine for
        # fleet-singleton housekeeping (credential/usage refresh, settings
        # signing), never who may serve the tunnel. Reported, never warned --
        # a machine that is not the elected owner is normal, not a problem.
        # Serving is answered by "Serving readiness/liveness" sections below.
        _line(
            "single-owner housekeeping election (does NOT gate serving)",
            f"allowed={state.allowed} managed={state.managed} "
            f"reason={state.reason!r} active_machines={state.active_machine_count}",
        )
        _line(
            "this machine is the elected housekeeping owner",
            is_selected,
        )
        report["is_selected_server"] = is_selected
    except Exception as exc:
        _line("identity check", f"FAILED to run: {exc!r}", fail=True)
        report["identity_error"] = repr(exc)


def check_local_store_migration(report: dict) -> None:
    """The 'machine'/'personal' local stores may live at either the new
    home (data/<name>.db) or the legacy home (data/orgs/<name>.db); the
    resolver falls back to whichever it finds. But it decides "has this
    store been migrated?" purely by whether the new-home FILE EXISTS, not
    whether it's actually complete -- so a new home created by ordinary
    use (any write at all) permanently shadows a legacy file that still
    holds real, un-copied rows.

    Caught live 2026-08-22: machine.db's new home existed, and 194 rows
    -- including a live credential reference -- were stranded in the old
    file and invisible to every reader through the normal resolver. This
    check catches that class of bug directly: whenever BOTH homes exist
    for a local store, diff every settings row between them instead of
    trusting either one blindly.
    """
    _section("Local store migration completeness")
    try:
        from tools.graph.db import _orgs_dir
        import sqlite3

        orgs_dir = _orgs_dir()
        for name in ("machine", "personal"):
            target = orgs_dir.parent / f"{name}.db"
            legacy = orgs_dir / f"{name}.db"
            if not (target.exists() and legacy.exists()):
                continue  # single copy, either location -- nothing to compare

            def _keys(path: Path) -> set[tuple[str, str]]:
                conn = _observe(path)
                try:
                    return {
                        (r[0], r[1])
                        for r in conn.execute("SELECT set_id, key FROM settings").fetchall()
                    }
                except sqlite3.OperationalError:
                    return set()

            legacy_keys, target_keys = _keys(legacy), _keys(target)
            stranded = legacy_keys - target_keys
            report[f"{name}_local_store_stranded_rows"] = len(stranded)
            if stranded:
                _line(
                    f"{name}: rows stranded in legacy, invisible to the resolver",
                    f"{len(stranded)} row(s) exist only at {legacy}, e.g. "
                    f"{sorted(stranded)[:3]}. The resolver prefers {target} purely "
                    "because it exists, not because it's complete. Merge before "
                    "removing the legacy file -- a plain 'mv' per the DEPLOY.md "
                    "runbook would clobber the target's own content instead.",
                    fail=True,
                )
            else:
                _line(
                    f"{name}: legacy/new content",
                    "identical -- legacy file is redundant and safe to remove",
                )
    except Exception as exc:
        _line("local-store migration check", f"FAILED to run: {exc!r}", fail=True)


# ── roster ───────────────────────────────────────────────────────────────

def _roster_entry_setting_id(machine_pub: str) -> str | None:
    """The Settings row id backing one roster entry -- what
    --kick-roster-entry actually needs to target a removal. The row's
    KEY is a hash of the entry's content, not machine_pub itself, so
    this matches by scanning each row's payload directly."""
    import sqlite3
    from tools.graph.db import _org_db_path

    conn = _observe(_org_db_path("personal"))
    rows = conn.execute(
        "SELECT id, payload FROM settings WHERE set_id='autonomy.fleet.roster'"
    ).fetchall()
    for setting_id, payload in rows:
        if machine_pub in payload:
            return setting_id
    return None


def check_roster(report: dict) -> None:
    _section("Fleet roster (personal.db, org=None)")
    try:
        from tools.network import fleet_roster

        entries = tuple(fleet_roster.load_entries(org=None))
        root_pub = report.get("personal_root_pub")
        active = (
            fleet_roster.resolve(entries, anchor_root_pub=root_pub)
            if root_pub else {}
        )
        report["roster_raw_entry_count"] = len(entries)
        report["roster_active_count"] = len(active)
        _line("raw entries stored", len(entries))
        _line("active (resolved) members", len(active))
        # active is keyed by machine_pub (fleet_roster.resolve's own contract),
        # NOT machine_id -- compare against entry.machine_id, not the dict key.
        report["roster_entries"] = []
        for machine_pub, entry in sorted(active.items()):
            marker = " <- this machine" if entry.machine_id == report.get("local_machine_id") else ""
            entry_id = _roster_entry_setting_id(machine_pub)
            report["roster_entries"].append({
                "machine_id": entry.machine_id, "machine_pub": machine_pub,
                "setting_id": entry_id, "issued_at": entry.issued_at,
            })
            _detail(
                f"        machine_id={entry.machine_id[:16]}...  seq={entry.seq}  "
                f"kick-with: --kick-roster-entry {entry_id}{marker}"
            )
        if len(entries) != len(active):
            _line(
                "stale/kicked entries present",
                f"{len(entries) - len(active)} raw entr{'y' if len(entries)-len(active)==1 else 'ies'} "
                "not in the active set (dead tombstones or superseded -- harmless unless you expect them gone)",
                warn=True,
            )
    except Exception as exc:
        _line("roster check", f"FAILED to run: {exc!r}", fail=True)
        report["roster_error"] = repr(exc)


# ── connector subprocesses ──────────────────────────────────────────────

class ProcessScanUnavailable(RuntimeError):
    """The process table could not be read, so nothing can be concluded."""


def _running_connectors() -> dict[str, dict]:
    """org_uuid -> {pid, graph_org} for every live link_serving connector.

    Reads /proc directly rather than shelling ``ps``. The autonomy node image
    carries no ``ps`` binary, so the old implementation returned {} on every
    containerized node -- which is every node -- and a failed scan was
    indistinguishable from "no connectors are running". Downstream that
    inverted the serving verdict: home had FIVE live connectors while --json
    reported none and the human output printed "expected to be serving but
    isn't" for three organizations, all false (auto-kqpfw, found by
    host-0906-222509 on 2026-09-08).

    Raises ProcessScanUnavailable when /proc cannot be read at all, so a
    caller reports that it could not look instead of reporting an absence.
    """
    proc = Path("/proc")
    if not proc.is_dir():
        raise ProcessScanUnavailable("/proc is not available on this system")
    found: dict[str, dict] = {}
    seen_any = False
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
        except (OSError, PermissionError):
            continue
        seen_any = True
        if not raw:
            continue
        argv = [part for part in raw.decode("utf-8", "replace").split("\0") if part]
        line = " ".join(argv)
        if "tools.dashboard.link_serving" not in line or "--org" not in argv:
            continue
        try:
            org = argv[argv.index("--org") + 1]
        except (ValueError, IndexError):
            continue
        graph_org = None
        if "--graph-org" in argv:
            try:
                graph_org = argv[argv.index("--graph-org") + 1]
            except IndexError:
                graph_org = None
        found[org] = {"pid": int(entry.name), "graph_org": graph_org}
    if not seen_any:
        raise ProcessScanUnavailable("no readable process entries under /proc")
    return found


def check_serving_readiness(report: dict) -> None:
    """Should each scope's connector even be running -- not just 'is one
    running right now'. check_connectors only ever sees what already
    exists; a scope that has NEVER been provisioned (no serve-cert, no
    binding) looks identical to one that's merely down, unless something
    checks readiness directly.

    Caught live 2026-08-22/23: the personal/scopeless sync scope (org=None)
    -- the one SJC's fleet_relay_sync actually needs -- had zero
    autonomy.network.serve-cert rows and zero autonomy.network.binding
    rows in personal.db. Nothing was ever provisioned for it, so every
    connector-status check kept reporting on the wrong scopes (the
    organizations) while the one that mattered was silently never attempted.

    Deliberately does NOT call link_serving_supervisor.ensure() -- that
    function has real side effects (it can stop a live connector as part
    of reconciling it), which a diagnostic must never risk. This only
    calls the read-only half: serve_cert_state() and the live-grant
    check it gates on.
    """
    _section("Serving readiness per scope (should this be running at all)")
    try:
        import time
        from tools.dashboard import link_serving_supervisor as sup
        from tools.graph import org_ops

        running = report.get("running_connectors", {})
        scan_blind = bool(report.get("process_scan_unavailable"))
        now = time.time()
        # THE SERVING-ELIGIBILITY GATE, and it must come before any other
        # verdict. Since auto-clune.7 activated at 46eed6d5, EVERY authorized
        # machine runs its own connector; a machine is ineligible only when it
        # is mid-join, holds no personal root, or is absent from the active
        # roster. The gate exists because without it the doctor invented a
        # cause ("expected to be serving but isn't ... check the watchdog")
        # for a machine that was behaving correctly, which cost about an hour
        # on 2026-09-08.
        try:
            from tools.network import fleet_tunnel_server
            # DESIGNATION NO LONGER DECIDES SERVING (auto-clune.7). This gate
            # was added to stop the doctor fabricating a cause on a machine
            # that correctly ran no connector, and it read `state().allowed`
            # because at the time that WAS the serving rule. It is not any
            # more, and a check that outlives its premise does not become
            # harmless -- it becomes the same defect pointed the other way.
            # Witnessed on sjc-2 minutes after the rollout: three connectors
            # listed as running, and two lines below, "not serving by design:
            # this machine is not the selected tunnel server, so it correctly
            # runs no connector".
            #
            # `state().allowed` is still the right question for SINGLE-OWNER
            # reporting (credential refresh, usage maintenance) and is still
            # reported as such above. It is the wrong question for serving.
            may_serve = bool(fleet_tunnel_server.tunnel_serving_permitted()[0])
        except Exception as exc:
            # Say we could not look. Never assume designated: that reinstates
            # exactly the false FAIL this gate exists to remove.
            may_serve = None
            _line(
                "serving eligibility",
                f"UNREADABLE ({exc!r}) -- serving verdicts below are "
                "suppressed, not passed",
                warn=True,
            )
        # The serving scopes are what the supervisor reconciles: the personal
        # store once, by name, then each organization. Listing the inventory
        # here instead produced two rows for the personal store.
        try:
            scopes: list[tuple[str, str]] = [
                (scope, scope) for scope in sup._discover_startup_orgs()]
        except Exception:
            scopes = [("personal", "personal")]

        for label, org in scopes:
            try:
                cert_state = sup.serve_cert_state(org, now=now)
                has_grant = sup._has_live_grant(org, now)
            except Exception as exc:
                _line(f"{label}: readiness check", f"FAILED to run: {exc!r}", fail=True)
                continue
            eligible_by_credentials = cert_state["status"] == "ok" and has_grant
            if may_serve is None:
                _line(
                    f"{label}: serving readiness",
                    f"cert={cert_state['status']} live_grant={has_grant}; "
                    "serving eligibility unreadable, so whether this machine "
                    "SHOULD serve is unknown -- not a fault",
                    warn=True,
                )
                continue
            if not may_serve:
                # Not a warning and not a failure: this machine is refused for
                # a SAFETY reason (mid-join, roster unreadable, not rostered,
                # no durable identity...). Designation alone no longer lands
                # here, which is the whole point of auto-clune.7.
                _line(
                    f"{label}: not serving by design",
                    f"cert={cert_state['status']} live_grant={has_grant} -- "
                    "this machine is not eligible to serve, so it correctly "
                    "runs no connector",
                )
                continue
            should_run = eligible_by_credentials
            # Every connector names its store on its command line
            # (--graph-org personal|<slug>); the scope IS that name.
            is_running = any(info.get("graph_org") == org for info in running.values())
            if should_run and not is_running and scan_blind:
                # The scan could not read the process table, so "not running"
                # is not a finding (auto-kqpfw).
                _line(
                    f"{label}: should be serving; cannot confirm",
                    "process scan unavailable -- not a fault, just unknown",
                    warn=True,
                )
                continue
            if should_run and not is_running:
                _line(
                    f"{label}: expected to be serving but isn't",
                    f"cert={cert_state['status']} live_grant={has_grant} -- "
                    "eligible per its own credentials, but no matching connector "
                    "process is up; check the watchdog / restart timing",
                    fail=True,
                )
            elif not should_run:
                _line(
                    f"{label}: not eligible to serve",
                    f"cert={cert_state['status']} live_grant={has_grant}"
                    + ("" if cert_state["status"] == "ok" else " -- never provisioned (no serve-cert)"),
                    warn=(cert_state["status"] != "ok"),
                )
            else:
                # Confirmed live 2026-08-23: "eligible and running" alone
                # was not enough. A connector can be up, have a real tunnel,
                # AND its serve-cert/grant checked out fine, while its
                # in-memory fleet-runtime scheduler is still never
                # configured (only a genuine unlock's POST /api/fleet/runtime
                # sets it, and it does not survive the connector's own
                # restart). That state is invisible from anything checked
                # above -- it needed a direct, live query against the exact
                # running process (connector-status) to actually confirm.
                configured_note = ""
                unreadable: Exception | None = None
                serving_now = None
                try:
                    status = sup.control(org, "connector-status", {})
                    configured = status.get("fleet_runtime_configured")
                    # The connector's own connected event: the relay accepted
                    # its hello and the tunnel is live. Everything above this
                    # point tests whether the PROCESS exists
                    # (_running_connectors scans /proc), and a connector
                    # looping on a refused hello is process-present and
                    # tunnel-absent -- indistinguishable in the old output.
                    # Home spent 00:31-01:50 on 2026-09-10 in exactly that
                    # state, its three org connectors replaced every 60s while
                    # the relay refused every hello with "SignatureError: hop
                    # 1". This reply was already being fetched; only
                    # fleet_runtime_configured was read out of it.
                    serving_now = status.get("serving")
                    if serving_now is False:
                        _line(
                            f"{label}: serving readiness",
                            "connector process is up and eligible, but its tunnel "
                            "is NOT established (connector-status serving=False) -- "
                            "the relay is refusing or has not yet accepted its "
                            "hello; check the connector's own log for the refusal, "
                            "and expect this transiently for ~60s after a restart",
                            fail=True,
                        )
                        continue
                    if configured is False and org != "personal":
                        # Only the PERSONAL tunnel is ever armed for Fleet
                        # sync. activate_local_runtime publishes the runtime
                        # credential with org=None on purpose -- the fleet is
                        # anchored on the personal root, so a shared org's
                        # connector is never configured and never should be.
                        # Reporting that as a failure printed three red FAIL
                        # lines next to the one green line that matters, and
                        # sent the operator hunting a fault that cannot exist.
                        _line(
                            f"{label}: serving readiness",
                            "connector is up and eligible; fleet_runtime_configured"
                            "=False is expected for an org scope, which does not "
                            "serve Fleet sync",
                        )
                        continue
                    if configured is False:
                        _line(
                            f"{label}: serving readiness",
                            "connector is up and eligible, but "
                            "fleet_runtime_configured=False -- every sync pull will "
                            "refuse with 'serving machine is locked for Fleet sync' "
                            "until an unlock configures it",
                            fail=True,
                        )
                        continue
                    elif configured is True:
                        configured_note = ", fleet_runtime_configured=True"
                except Exception as exc:
                    unreadable = exc
                if unreadable is not None:
                    # COULD NOT LOOK IS NOT A PASS. This branch used to
                    # `pass` and fall straight into "eligible and running",
                    # so a refused socket, a missing .ctl or a timeout --
                    # every one of which a connector with no live tunnel is
                    # likely to produce -- printed the same green line as a
                    # connector that answered. That is the failure this file
                    # already refuses to make 200 lines below, where
                    # _running_connectors raises ProcessScanUnavailable so
                    # "could not look" and "nothing is there" stay
                    # distinguishable (auto-kqpfw). Same discipline here.
                    _line(
                        f"{label}: serving readiness",
                        "eligible, process is up, but connector-status is "
                        f"UNREADABLE ({unreadable!r}) -- this line rests on a "
                        "/proc entry alone; whether the tunnel is actually "
                        "serving is UNKNOWN, not confirmed",
                        warn=True,
                    )
                    continue
                serving_note = ", serving=True" if serving_now else ""
                _line(
                    f"{label}: serving readiness",
                    f"eligible and running{configured_note}{serving_note}",
                )
    except Exception as exc:
        _line("serving readiness check", f"FAILED to run: {exc!r}", fail=True)


def check_connectors(report: dict) -> None:
    _section("Serving connector subprocesses")
    try:
        connectors = _running_connectors()
    except ProcessScanUnavailable as exc:
        # Could not look is not the same as nothing is there. Say which,
        # and mark the report so every downstream serving conclusion knows
        # it is unfounded rather than negative (auto-kqpfw).
        report["running_connectors"] = {}
        report["process_scan_unavailable"] = str(exc)
        _line(
            "connector subprocesses",
            f"UNKNOWN -- process scan unavailable: {exc}. Serving conclusions "
            "below are not evidence of absence.",
            warn=True,
        )
        return
    report["running_connectors"] = connectors
    report.pop("process_scan_unavailable", None)
    if not connectors:
        _line("connector subprocesses", "NONE running", warn=True)
    for org_uuid, info in connectors.items():
        tunnel_text = ""
        scope = info.get("graph_org")
        if scope:
            try:
                from tools.dashboard import link_serving_supervisor as sup
                status = sup.control(scope, "connector-status", {}, timeout=3.0)
                tunnel_text = (
                    f" {'SERVING' if status.get('serving') else 'NOT serving'}; "
                    + _tunnel_summary(status.get("tunnel"))
                )
            except Exception as exc:  # noqa: BLE001
                tunnel_text = f" control probe failed: {exc}"
        _line(
            f"connector for org {org_uuid[:8]}...",
            f"pid={info['pid']} graph-org={info['graph_org']}{tunnel_text}",
            warn=("NOT serving" in tunnel_text or "failed" in tunnel_text),
        )
        # Tail that connector's own log for recent trouble, if we can find it.
        try:
            from tools.data_paths import DATA_ROOT

            net_dir = DATA_ROOT / "network"
            matches = list(net_dir.glob(f"serve-{org_uuid}-*.log"))
            if matches:
                # By MTIME, not by name. Each serve-cert rotation opens a new
                # log whose suffix is a key hash, so name order is arbitrary
                # with respect to time: on 2026-09-08 sorted()[-1] picked a
                # log last written 11 days earlier, whose tail was 5/5 4409,
                # and reported it as "recent tunnel churn" while the live log
                # had none. A stale log read as current is a fabricated
                # verdict of exactly the kind this file exists to avoid.
                log_path = max(matches, key=lambda p: p.stat().st_mtime)
                age_s = max(0.0, time.time() - log_path.stat().st_mtime)
                tail = log_path.read_text(errors="replace").splitlines()[-5:]
                recent_4409 = sum(1 for l in tail if "close_code=4409" in l)
                if recent_4409 and age_s <= _CONNECTOR_LOG_FRESH_S:
                    _line(
                        f"  recent tunnel churn ({org_uuid[:8]}...)",
                        f"{recent_4409}/5 of last lines are 4409 (CLOSE_REPLACED) -- "
                        "another peer may be fighting for this org's serving slot",
                        warn=True,
                    )
                elif recent_4409:
                    # Say the age rather than the alarm: the connector is up
                    # (we just listed its pid) but its newest log is cold, so
                    # the churn is history, not a live fault.
                    _line(
                        f"  tunnel churn ({org_uuid[:8]}...) is HISTORICAL",
                        f"{recent_4409}/5 of last lines are 4409, but the newest "
                        f"connector log was last written {age_s / 3600:.1f}h ago "
                        "-- not evidence of current churn",
                    )
        except Exception:
            pass


def check_org_resolution(report: dict) -> None:
    """The exact bug class that broke tonight's demo: does the org a fresh
    Fleet-serving publish would target actually have a connector running?"""
    _section("Org-resolution sanity (the bug that broke tonight)")
    try:
        from tools.graph.schemas.dashboard_shell import shell_default_org

        default_org_slug = shell_default_org()
        report["shell_default_org"] = default_org_slug
        _line("shell_default_org() resolves to", default_org_slug)

        running = report.get("running_connectors", {})
        scan_blind = bool(report.get("process_scan_unavailable"))
        # Map the default org's slug -> its org_uuid so we can compare against
        # the (org_uuid-keyed) running-connector set.
        from tools.graph.db import _org_db_path
        import sqlite3

        default_org_uuid = None
        try:
            path = _org_db_path(default_org_slug)
            if path.exists():
                conn = _observe(path)
                row = conn.execute(
                    "SELECT payload FROM settings WHERE set_id='autonomy.network.binding' LIMIT 1"
                ).fetchone()
                if row:
                    default_org_uuid = json.loads(row[0]).get("org_uuid")
        except Exception:
            pass

        if default_org_uuid is None:
            _line(
                "default org's registry binding",
                "not found -- cannot confirm whether a connector exists for it",
                warn=True,
            )
        elif default_org_uuid in running:
            _line(
                "connector for shell_default_org",
                f"RUNNING ({default_org_uuid[:8]}...) -- fleet-serving publish would succeed",
            )
        else:
            _line(
                "connector for shell_default_org",
                f"NOT RUNNING ({default_org_uuid[:8]}...) -- "
                "publish_connector_runtime falls back to this org and WILL FAIL "
                "with TunnelUnavailable unless it's passed an explicit org=",
                fail=True,
            )
            if running:
                alt = ", ".join(o[:8] + "..." for o in running)
                _detail(f"        orgs that DO have a live connector: {alt}")
    except Exception as exc:
        _line("org-resolution check", f"FAILED to run: {exc!r}", fail=True)


# ── sync data ────────────────────────────────────────────────────────────

def check_sync_data(report: dict) -> None:
    _section("Personal-DB sync state")
    try:
        from tools.graph.db import _org_db_path
        import sqlite3

        path = _org_db_path("personal")
        report["personal_db_path"] = str(path)
        if not path.exists():
            _line("personal.db", "does not exist", fail=True)
            return
        size = path.stat().st_size
        _line("personal.db size", f"{size:,} bytes")
        report["personal_db_bytes"] = size
        conn = _observe(path)
        conn.row_factory = None
        for table in ("thoughts", "sources", "fleet_sync_catalog"):
            try:
                n = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                _line(f"  {table} rows", n)
                report[f"{table}_rows"] = n
            except sqlite3.OperationalError:
                _line(f"  {table} rows", "table does not exist", warn=True)
        try:
            triggers = conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='trigger' "
                "AND name LIKE 'fleet_sync_%'"
            ).fetchone()[0]
            _line(
                "fleet_sync capture triggers active",
                bool(triggers),
                warn=not triggers,
            )
            report["fleet_sync_triggers_active"] = bool(triggers)
        except sqlite3.OperationalError:
            pass
    except Exception as exc:
        _line("sync-data check", f"FAILED to run: {exc!r}", fail=True)
    # Every synchronized scope beyond personal, named with its own state so
    # a paused or lagging organization is visible at a glance.
    try:
        from tools.network.fleet_sync_scheduler import discover_org_sync_scopes

        from tools.graph.db import is_followed_org

        scopes = {
            slug: path for slug, path in discover_org_sync_scopes().items()
            if not is_followed_org(slug)  # followed mirrors get their own section
        }
        report["org_sync_scopes"] = sorted(scopes)
        if scopes:
            _section("Organization sync scopes")
        for slug, org_path in sorted(scopes.items()):
            if not org_path.exists():
                _line(f"scope {slug}", "database missing", warn=True)
                continue
            with _observe(org_path) as org_conn:
                try:
                    catalog_rows = org_conn.execute(
                        "SELECT COUNT(*) FROM fleet_sync_catalog"
                    ).fetchone()[0]
                    # Report the quarantine BY REASON. A bare backlog count
                    # says a row did not land but not why, which is how an
                    # unmergeable row sat behind a plausible-looking number
                    # while it blocked a whole scope (2026-09-08).
                    reasons = (
                        org_conn.execute(
                            "SELECT reason, COUNT(*) FROM fleet_sync_quarantine "
                            "GROUP BY reason ORDER BY COUNT(*) DESC"
                        ).fetchall()
                        if org_conn.execute(
                            "SELECT 1 FROM sqlite_master "
                            "WHERE name='fleet_sync_quarantine'"
                        ).fetchone() else []
                    )
                    backlog = sum(int(count) for _reason, count in reasons)
                    detail = ", ".join(
                        f"{count} {reason}" for reason, count in reasons
                    ) or "none"
                    # Attachments waiting on bytes are the STEADY STATE
                    # while blob transfer is unwired, so they are not a
                    # warning. Everything else is a row that will never land
                    # on its own and needs a human.
                    stuck = sum(
                        int(count) for reason, count in reasons
                        if reason != "attachment_bytes_unavailable"
                    )
                    _line(
                        f"scope {slug}",
                        f"{catalog_rows} catalog rows, "
                        f"{backlog} quarantined ({detail})",
                        warn=stuck > 0,
                    )
                except sqlite3.OperationalError:
                    _line(
                        f"scope {slug}",
                        "writers not yet activated (first sync pending)",
                        warn=True,
                    )
    except Exception as exc:
        _line("org-scope check", f"FAILED to run: {exc!r}", warn=True)
    check_followed_scopes(report)
    check_sync_traffic(report)


def check_followed_scopes(report: dict) -> None:
    """One line per followed-org mirror (design of record graph://5f2f5a49-00d
    §10.4): its public row count, cursor and last pull outcome. A followed
    mirror is a read-only cache another org's public surface is pulled into over
    a credential-free org:follow link, so it is reported apart from the fleet
    and org sync scopes above."""
    import sqlite3

    try:
        from tools.graph.db import _org_db_path, is_followed_org
        from tools.network.fleet_sync import follow_mirror
        from tools.network.fleet_sync_scheduler import discover_org_sync_scopes

        scopes = discover_org_sync_scopes()
        followed = sorted(
            slug for slug in scopes if is_followed_org(slug)
        )
        report["followed_scopes"] = followed
        if not followed:
            return
        _section("Followed organizations")
        for slug in followed:
            path = _org_db_path(slug)
            if not Path(path).exists():
                _line(f"follow {slug}", "mirror missing", warn=True)
                continue
            with _observe(path) as conn:
                cur = follow_mirror.read_follow_cursor(conn)
                status = follow_mirror.read_follow_status(conn)
                try:
                    rows = conn.execute(
                        "SELECT COUNT(*) FROM sources WHERE publication_state "
                        "IN ('published','canonical')"
                    ).fetchone()[0]
                except sqlite3.OperationalError:
                    rows = "?"
                outcome = (status or {}).get("outcome") or "never pulled"
                cursor = cur[1] if cur else None
                warn = outcome not in ("ok", "never pulled")
                _line(
                    f"follow {slug}",
                    f"{rows} public rows, cursor {cursor}, last: {outcome}",
                    warn=warn,
                )
    except Exception as exc:
        _line("follow-scope check", f"FAILED to run: {exc!r}", warn=True)


def check_sync_traffic(report: dict) -> None:
    """Per-channel pull telemetry, WITH TIMES. SJC 2026-09-17: every org
    channel printed "last success, EMPTY" and read as current while the last
    attempt was 32 h old; the timestamp was in the row and never printed."""
    import time as _time

    now_ns = _time.time_ns()
    # Per-channel traffic: which path carried each peer's sync, with bytes,
    # so "is direct actually being used" is answerable at a glance.
    try:
        from tools.network import fleet_sync_telemetry

        rows = [
            row for row in fleet_sync_telemetry.read_channel_rows()
            if row["direction"] == "pull"
        ]
        empty_scopes: list[str] = []
        if rows:
            _section("Per-channel sync traffic (pull)")
        by_peer: dict[str, list[dict]] = {}
        for row in rows:
            by_peer.setdefault(row["peer"], []).append(row)
        for peer, peer_rows in sorted(by_peer.items()):
            newest_ns = max(
                (int(r["payload"].get("last_success_at_ns") or 0) for r in peer_rows),
                default=0,
            )
            stale = (now_ns - newest_ns) / 1e9 >= PULL_STALE_S
            _line(
                f"{peer[:12]} newest successful pull",
                _age(newest_ns, now_ns)
                + (f" -- no successful pull in {PULL_STALE_S // 60}m or more, "
                   "whatever the last result says" if stale else ""),
                warn=stale,
            )
            freshest = max(
                (r for r in peer_rows
                 if r["payload"].get("last_outcome") == "success"),
                key=lambda r: r["payload"].get("last_success_at_ns") or 0,
                default=None,
            )
            for row in sorted(
                peer_rows, key=lambda r: (r["scope"], r["channel"])
            ):
                payload = row["payload"]
                marker = (
                    "  <- carried last sync" if row is freshest else ""
                )
                outcome = payload.get("last_outcome", "?")
                got = int(payload.get("last_bytes_received", 0) or 0)
                frames = int(payload.get("last_mutation_frames", 0) or 0)
                # A pull that completed the handshake and carried no content
                # is stated as a FACT, not a fault. On an idle scope it is the
                # correct outcome. It only becomes evidence of a fault when a
                # peer is known to hold newer writes, and this machine cannot
                # know that -- fleet_sync_report decides it by comparing
                # frontiers. Calling it success hides it; calling it a warning
                # cries wolf on every quiet scope.
                empty = (
                    outcome == "success" and frames == 0
                    and got <= EMPTY_PULL_BYTES
                )
                if empty:
                    outcome = "success, EMPTY (handshake only, no data moved)"
                failed = payload.get("last_outcome") not in (None, "success")
                error = payload.get("last_error_code") or ""
                _line(
                    f"{peer[:12]} {row['scope']}/{row['channel']}",
                    f"last {outcome}, "
                    f"started {_age(payload.get('last_started_at_ns'), now_ns)}, "
                    f"last success {_age(payload.get('last_success_at_ns'), now_ns)}, "
                    f"last {got:,}B in/"
                    f"{payload.get('last_bytes_sent', 0):,}B out, "
                    f"total {payload.get('total_bytes_received', 0):,}B in"
                    + (f", error {error}" if failed and error else "")
                    + f"{marker}",
                    warn=failed,
                )
                if empty:
                    empty_scopes.append(f"{row['scope']}/{row['channel']}")
        report["per_channel_pull_rows"] = len(rows)
        report["empty_pull_channels"] = empty_scopes
        if empty_scopes:
            _detail(
                "        EMPTY means the server agreed there was nothing past "
                "the position this machine claimed. On an idle scope that is "
                "correct. It is a fault ONLY if a peer holds newer writes, "
                "which one machine cannot know -- run fleet_sync_report to "
                "compare frontiers and decide."
            )
    except Exception as exc:
        _line("per-channel check", f"FAILED to run: {exc!r}", warn=True)


#: A pull carrying no mutation frames and at most this many bytes moved no
#: data: it is a handshake and a done frame. Measured live at 418-420 bytes.
EMPTY_PULL_BYTES = 2048


def check_sync_frontiers(report: dict) -> None:
    """How far behind is this machine, per scope, per origin — the question
    nobody could answer when the graph fell a day and a half stale.

    A scope's frontier is the newest write this machine holds FROM EACH
    ORIGIN. ``fleet_sync_transactions`` records one row per applied
    transaction with its origin and the origin's own timestamp, so the newest
    timestamp per origin is exactly "how current am I with that machine".
    Its age against the wall clock is the lag, and lag is the thing a person
    actually wants: rows exist, counts match, and the data is still stale.

    Also reports the newest THOUGHT and SOURCE in the store, because that is
    the demonstration this exists for — a session's thoughts captured on one
    machine appearing on another within seconds. A frontier that is current
    while thoughts are old means something upstream of sync stopped feeding
    it, which is a different fault and should not be diagnosed as sync lag.

    One machine cannot say whether its lag is acceptable; it does not know
    what its peers have written. tools/network/fleet_sync_report compares
    frontiers across machines and turns lag into a verdict.
    """
    _section("Sync frontiers (how current is this machine, per origin)")
    frontiers: dict = {}
    report["sync_frontiers"] = frontiers
    try:
        import sqlite3
        import time as _time

        from tools.graph.db import _org_db_path, _orgs_dir

        now_ns = _time.time_ns()
        candidates = [("personal", Path(_org_db_path("personal")))]
        orgs_dir = _orgs_dir()
        if orgs_dir.is_dir():
            for path in sorted(orgs_dir.glob("*.db")):
                if path.stem not in ("personal", "machine"):
                    candidates.append((path.stem, path))
        for slug, path in candidates:
            if not path.exists():
                continue
            conn = _observe(path)
            entry: dict = {}
            try:
                tables = {
                    str(r[0]) for r in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }
                if {"fleet_sync_transactions", "fleet_sync_origins"} <= tables:
                    entry["origins"] = [
                        {
                            "origin": str(r[0]),
                            "newest_ns": int(r[1]),
                            "age_s": max(0, (now_ns - int(r[1])) // 1_000_000_000),
                            "transactions": int(r[2]),
                        }
                        for r in conn.execute(
                            "SELECT o.incarnation, MAX(t.timestamp_ns), COUNT(*) "
                            "FROM fleet_sync_transactions t "
                            "JOIN fleet_sync_origins o ON o.id=t.origin_id "
                            "GROUP BY o.incarnation ORDER BY o.incarnation"
                        )
                    ]
                    # The contiguous-prefix cursor (graph://d9153c5a-76e O-G):
                    # the position this store can HONESTLY claim per origin.
                    # It equals MAX unless a transaction above it is
                    # unresolved (incomplete groups, or a quarantined row
                    # nothing drains). A store that predates the cursor
                    # table shows none.
                    if "fleet_sync_origin_cursor" in tables:
                        cursors = {
                            str(r[0]): int(r[1]) for r in conn.execute(
                                "SELECT o.incarnation, c.timestamp_ns "
                                "FROM fleet_sync_origin_cursor c "
                                "JOIN fleet_sync_origins o ON o.id=c.origin_id"
                            )
                        }
                        unresolved = {
                            str(r[0]): int(r[1]) for r in conn.execute(
                                "SELECT o.incarnation, COUNT(*) FROM fleet_sync_transactions t "
                                "JOIN fleet_sync_origins o ON o.id=t.origin_id "
                                "LEFT JOIN fleet_sync_origin_cursor c ON c.origin_id=t.origin_id "
                                "WHERE c.origin_id IS NULL OR t.timestamp_ns>c.timestamp_ns "
                                "OR (t.timestamp_ns=c.timestamp_ns AND t.transaction_id>c.transaction_id) "
                                "GROUP BY o.incarnation"
                            )
                        }
                        for origin in entry["origins"]:
                            origin["cursor_ns"] = cursors.get(origin["origin"])
                            origin["unresolved"] = unresolved.get(origin["origin"], 0)
                    # Write floors (auto-mmwgu): the origin's signed promise
                    # that nothing will be written at or below write_floor_ns. Its
                    # age is how long ago that origin was last known online,
                    # which "newest write" cannot tell.
                    if "fleet_sync_quarantine" in tables:
                        held_rows = {
                            str(r[0]): int(r[1]) for r in conn.execute(
                                "SELECT origin, COUNT(*) FROM fleet_sync_quarantine "
                                "WHERE reason IN ('fk_orphan','secondary_identity_conflict') "
                                "AND origin IS NOT NULL GROUP BY origin"
                            )
                        }
                        for origin in entry["origins"]:
                            origin["undrained"] = held_rows.get(origin["origin"], 0)
                    if "fleet_sync_machine_write_floors" in tables:
                        held = {
                            str(r[0]): int(r[1]) for r in conn.execute(
                                "SELECT o.incarnation, c.write_floor_ns "
                                "FROM fleet_sync_machine_write_floors c "
                                "JOIN fleet_sync_origins o ON o.id=c.origin_id"
                            )
                        }
                        for origin in entry["origins"]:
                            origin["write_floor_ns"] = held.get(origin["origin"])
                    # Persona frontiers (auto-xs9hz): each persona write floor this
                    # store holds and whether this store covers it, which is
                    # what its connector advertises to the relay. "Behind on
                    # which persona" is this line.
                    if "fleet_sync_persona_write_floors" in tables:
                        held_positions = {
                            origin["origin"]: max(
                                int(origin.get("cursor_ns") or 0), int(origin.get("write_floor_ns") or 0),
                            ) for origin in entry["origins"]
                        }
                        personas = []
                        for persona, record_json in conn.execute(
                            "SELECT persona, record FROM fleet_sync_persona_write_floors"
                        ):
                            try:
                                record = json.loads(record_json)
                            except (TypeError, ValueError):
                                continue
                            machines = record.get("machines") or {}
                            behind_on = sorted(
                                machine for machine, position in machines.items()
                                if held_positions.get(machine, -1) < int(position)
                            )
                            floor_ns = int(record.get("write_floor_ns", 0))
                            personas.append({
                                "persona": str(persona), "write_floor_ns": floor_ns,
                                "machines": len(machines), "behind_on": behind_on,
                                # The floor IS the minimum position: the machine(s)
                                # at it are what pins a floor that stops moving.
                                "pinned_by": sorted(
                                    machine for machine, position in machines.items()
                                    if int(position) == floor_ns
                                ),
                            })
                        entry["personas"] = personas
                else:
                    entry["origins"] = None  # sync never activated here
                for table, column in (("thoughts", "created_at"),
                                      ("sources", "ingested_at")):
                    if table not in tables:
                        continue
                    row = conn.execute(
                        f'SELECT COUNT(*), MAX("{column}") FROM "{table}"'
                    ).fetchone()
                    entry[table] = {"rows": int(row[0] or 0), "newest": row[1]}
            except sqlite3.Error as exc:
                entry["error"] = repr(exc)
            finally:
                conn.close()
            frontiers[slug] = entry

            origins = entry.get("origins")
            if origins is None:
                _line(f"scope {slug}", "fleet sync not activated here", warn=True)
                continue
            if not origins:
                _line(f"scope {slug}", "no transactions from any origin yet", warn=True)
                continue
            for origin in origins:
                age = origin["age_s"]
                human = (
                    f"{age}s" if age < 120
                    else f"{age // 60}m" if age < 7200
                    else f"{age // 3600}h" if age < 172800
                    else f"{age // 86400}d"
                )
                # The cursor state prints on EVERY origin, healthy or not, so
                # a reader can see the claim was checked rather than infer
                # health from an absent warning (host validation of
                # auto-85jlk could not find the line on a converged fleet).
                cursor_ns = origin.get("cursor_ns")
                behind = False
                if cursor_ns is None:
                    cursor = "; cursor not yet seeded (store predates the cursor)"
                elif cursor_ns < origin["newest_ns"]:
                    lag = max(0, (origin["newest_ns"] - cursor_ns) // 1_000_000_000)
                    behind = True
                    cursor = (
                        f"; CURSOR {lag}s behind MAX, {origin.get('unresolved', 0)} "
                        "unresolved transaction(s) hold it"
                    )
                else:
                    cursor = "; cursor at MAX, 0 unresolved"
                write_floor_ns = origin.get("write_floor_ns")
                if write_floor_ns is not None:
                    floor_age = max(0, (now_ns - write_floor_ns) // 1_000_000_000)
                    cursor += f"; write floor {floor_age}s old"
                else:
                    cursor += "; no write floor held"
                undrained = int(origin.get("undrained") or 0)
                if undrained:
                    behind = True
                    cursor += f"; {undrained} quarantined row(s) undrained"
                _line(
                    f"  {slug} <- {origin['origin'][:12]}",
                    f"newest write {human} old, {origin['transactions']} txn(s){cursor}",
                    warn=age >= 3600 or behind,
                )
            newest_held = max((int(o["newest_ns"]) for o in (origins or [])), default=0)
            for persona in entry.get("personas") or []:
                floor_age = max(0, (now_ns - persona["write_floor_ns"]) // 1_000_000_000)
                if persona["behind_on"]:
                    names = ", ".join(m[:12] for m in persona["behind_on"])
                    verdict = f"NOT covered: behind on machine(s) {names}"
                else:
                    verdict = "covered (advertised to the relay)"
                # The floor against the newest write this store holds: the
                # same comparison compare_frontiers makes between machines.
                # A floor far behind the writes held here is the fault Home
                # carried for five days (auto-mmwgu): one roster machine's
                # position stopped moving while others kept writing, and
                # nothing the persona wrote since is claimable by this member
                # (share links close 4431). A quiet scope's floor is old and
                # behind nothing.
                behind_s = max(0, (newest_held - persona["write_floor_ns"]) // 1_000_000_000)
                persona["behind_s"] = behind_s
                behind = behind_s > PERSONA_FLOOR_BEHIND_S
                if behind:
                    names = ", ".join(m[:12] for m in persona.get("pinned_by") or []) or "?"
                    verdict += (f"; BEHIND: {behind_s}s behind the newest write held here, pinned by "
                                f"roster machine(s) {names}")
                _line(
                    f"  {slug} persona {persona['persona'][:12]}",
                    f"write floor {floor_age}s old over {persona['machines']} machine(s); {verdict}",
                    warn=bool(persona["behind_on"]) or behind,
                )
            newest_thought = (entry.get("thoughts") or {}).get("newest")
            if newest_thought:
                _line(f"  {slug} newest thought", str(newest_thought))
    except Exception as exc:
        _line("sync frontier check", f"FAILED to run: {exc!r}", fail=True)


def check_sync_internals(report: dict) -> None:
    """Dump the engine's own state for each scope: what this machine would
    SEND on its next pull, and what it has agreed with each peer.

    An empty pull -- success, handshake only, no data -- means the server
    agreed there was nothing past the position this machine claimed. So the
    claim is the evidence. Without it, an empty pull is indistinguishable
    from a healthy idle one and there is nothing to reason about, which is
    how four scopes stayed a day behind while every check read green.

    Per scope: the compatibility digest (a mismatch pauses that scope), the
    per-origin watermark map the puller sends, the resume breadcrumb trail,
    and the peer-state rows. All read-only.
    """
    _section("Sync engine internals (what this machine claims, per scope)")
    internals: dict = {}
    report["sync_internals"] = internals
    try:
        import sqlite3

        from tools.graph.db import _org_db_path, _orgs_dir
        from tools.network.fleet_sync_scheduler import SQLiteFleetSyncStore

        candidates = [("personal", Path(_org_db_path("personal")))]
        orgs_dir = _orgs_dir()
        if orgs_dir.is_dir():
            for path in sorted(orgs_dir.glob("*.db")):
                if path.stem not in ("personal", "machine"):
                    candidates.append((path.stem, path))
        for slug, path in candidates:
            if not path.exists():
                continue
            entry: dict = {"path": str(path)}
            internals[slug] = entry
            try:
                store = SQLiteFleetSyncStore(path)
                entry["compatibility_digest"] = store.compatibility_digest()
                entry["watermarks"] = {
                    origin: int(ts) for origin, ts in
                    (store.origin_watermarks() or {}).items()
                }
                entry["has_state"] = bool(store.has_state())
                # Diagnostics report TRUE state, so watermarks above are the
                # real map, never the gated one. Surface the bootstrap phase
                # beside it: while this is not "complete", the store
                # deliberately publishes {} to peers, and without this line
                # that suppression looks like a fault.
                try:
                    from tools.network.fleet_sync.sweep_receive import (
                        read_bootstrap,
                    )
                    conn, _ = store._open()
                    try:
                        bootstrap = read_bootstrap(conn)
                    finally:
                        conn.close()
                    entry["bootstrap_phase"] = (
                        bootstrap.phase.value if bootstrap else "none"
                    )
                    entry["advertises_frontier"] = (
                        bootstrap is None or bootstrap.phase.value == "complete"
                    )
                except Exception as bootstrap_exc:
                    entry["bootstrap_phase"] = f"unreadable: {bootstrap_exc!r}"
            except Exception as exc:
                entry["error"] = repr(exc)
                _line(f"scope {slug}", f"unreadable: {exc!r}", warn=True)
                continue
            conn = _observe(path)
            try:
                tables = {
                    str(r[0]) for r in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }
                if "fleet_sync_peer_state" in tables:
                    entry["peer_state"] = [
                        {
                            "peer": str(r[0])[:16],
                            "epoch": str(r[1])[:12],
                            "last_success_ns": int(r[2] or 0),
                            "peer_watermark": r[3],
                            "local_watermark": r[4],
                            "last_error": r[5],
                        }
                        for r in conn.execute(
                            "SELECT machine_public_key,roster_epoch,last_success_ns,"
                            "peer_watermark,local_watermark,"
                            "last_error_code FROM fleet_sync_peer_state"
                        )
                    ]
            except sqlite3.Error as exc:
                entry["peer_state_error"] = repr(exc)
            finally:
                conn.close()
            marks = entry.get("watermarks") or {}
            _line(
                f"scope {slug}",
                f"compat={entry['compatibility_digest'][:12]} "
                f"has_state={entry['has_state']} "
                f"watermarks={len(marks)} origin(s)",
            )
            for origin, ts in sorted(marks.items()):
                _detail(f"        claims through {origin[:12]} @ {ts}")
            for peer in entry.get("peer_state", []):
                _detail(
                    f"        peer {peer['peer']} epoch={peer['epoch']} "
                    f"local_wm={peer['local_watermark']} "
                    f"err={peer['last_error'] or '-'}"
                )
    except Exception as exc:
        _line("sync internals", f"FAILED to run: {exc!r}", fail=True)


def check_org_sync(report: dict) -> None:
    """Per-scope evidence for whether organization data is actually MOVING.

    Every other section here reports what is present. This one reports what
    corresponds and what crossed, because the failures this system actually
    has are correspondence failures — two things that should match with
    nothing asserting they do — and they are invisible from a single side.

    Per scope it collects, and puts in ``report["org_sync"]``:

    * ``ledger_events`` / ``published`` / ``captured`` — the authority events
      this store holds (its live ``autonomy.org.ledger-event`` rows; the
      field keeps its pre-Settings name for older reports), how many rows of
      that set exist including superseded ones, and how many of those rows
      the catalog covers. Rows without catalog coverage can never
      cross no matter how many pulls run.
    * ``row_ids`` — the row uuid per event key. A settings row's frame carries
      every column including ``id``, and materialization matches on the
      logical address, so a row bearing ANOTHER machine's uuid is one this
      machine RECEIVED. Counting rows cannot tell delivery from a local
      migration; comparing uuids across machines can, which is the whole
      reason this is collected rather than summarized.
    * ``peers`` — per peer: last outcome, cumulative bytes in, and the newest
      success. Cumulative, so identical totals between two runs mean nothing
      moved.

    The verdict is deliberately NOT computed here: one machine cannot know
    whether it should have received something. tools/network/fleet_sync_report
    compares the collected reports across machines and decides.
    """
    _section("Org sync evidence (what corresponds, and what crossed)")
    collected: dict = {}
    report["org_sync"] = collected
    try:
        import sqlite3

        from tools.graph.db import _org_db_path, _orgs_dir
        from tools.network.ledger.settings_bridge import SET_ID, read_event_wires

        candidates = [("personal", Path(_org_db_path("personal")))]
        orgs_dir = _orgs_dir()
        if orgs_dir.is_dir():
            for path in sorted(orgs_dir.glob("*.db")):
                if path.stem not in ("personal", "machine"):
                    candidates.append((path.stem, path))
        for slug, path in candidates:
            if not path.exists():
                continue
            entry: dict = {"path": str(path)}
            collected[slug] = entry
            conn = _observe(path)
            try:
                tables = {
                    str(row[0]) for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }
                # Events ARE these Settings rows; the pre-Settings
                # ledger_events table is retired and always counted 0.
                entry["ledger_events"] = (
                    len(read_event_wires(conn)) if "settings" in tables else None
                )
                rows = conn.execute(
                    'SELECT "key", id FROM settings WHERE set_id=?', (SET_ID,)
                ).fetchall() if "settings" in tables else []
                entry["published"] = len(rows)
                entry["row_ids"] = {str(k): str(v) for k, v in rows}
                if "fleet_sync_catalog" in tables:
                    entry["captured"] = int(conn.execute(
                        "SELECT COUNT(*) FROM fleet_sync_catalog "
                        "WHERE instr(address, CAST(? AS BLOB)) > 0",
                        (SET_ID.encode(),),
                    ).fetchone()[0])
                else:
                    entry["captured"] = None  # writers not active: cannot judge
                if "fleet_sync_peer_state" in tables:
                    entry["peers"] = [
                        {
                            "machine": str(r[0])[:16],
                            "last_success_ns": int(r[1] or 0),
                            "bytes_received": int(r[2] or 0),
                        }
                        for r in conn.execute(
                            "SELECT machine_public_key,last_success_ns,"
                            "bytes_received "
                            "FROM fleet_sync_peer_state"
                        )
                    ]
                else:
                    entry["peers"] = []
            finally:
                conn.close()
            captured = entry["captured"]
            published = entry["published"]
            events = entry["ledger_events"]
            if events is None and not published:
                _line(f"scope {slug}", "no ledger, no rows")
                continue
            note = f"{events if events is not None else 0} event(s), {published} row(s)"
            if captured is None:
                _line(f"scope {slug}", f"{note}, fleet writers NOT active", warn=True)
            elif published and captured < published:
                _line(
                    f"scope {slug}",
                    f"{note}, only {captured} captured -- the uncaptured rows "
                    "can never cross",
                    fail=True,
                )
            else:
                _line(f"scope {slug}", f"{note}, {captured} captured")
    except Exception as exc:
        _line("org-sync evidence", f"FAILED to run: {exc!r}", fail=True)


def check_catalog_canary(report: dict) -> None:
    """Cheap, approximate signal for whether this store can serve its rows.

    Found live 2026-08-23, hours into diagnosing a totally silent Fleet-sync
    failure: a row the catalog does not track is invisible to everything
    that reads through the catalog -- including a bootstrap sweep, which
    then delivers a keyspace that silently omits it. The trigger is
    fleet_sync_catalog's live-row count not matching the actual row count
    across the replicated tables -- a real, versioned mismatch, not a
    phantom, caused here by rows bootstrapped before an earlier SQLite
    RETURNING-on-upsert fix landed. That failure is invisible anywhere
    except the SERVING CONNECTOR's own log file (never dashboard.log, never
    surfaced to the operator), and only fires mid-sync, so it cost hours to
    even locate.

    This does NOT call the real, authoritative check
    (MutationCatalog._verify_catalog_integrity) -- that does a full scan of
    the whole catalog AND every live row, the same expensive operation
    behind an earlier live freeze bug tonight (fixed by gating it out of
    the hot path). This is instead a handful of cheap COUNT(*) queries: a
    canary, not a guarantee. A mismatch here means "go run
    --verify-catalog to confirm and see the real numbers"; a match here is
    reassuring but not a full proof the way --verify-catalog is.
    """
    _section("Fleet-sync catalog canary (approximate -- see --verify-catalog for the real check)")
    try:
        import sqlite3
        from tools.graph.db import _org_db_path
        from tools.network.fleet_sync.policies import TABLE_POLICIES, PolicyKind

        path = _org_db_path("personal")
        if not path.exists():
            _line("personal.db", "does not exist", warn=True)
            return
        conn = _observe(path)
        try:
            tracked_live = conn.execute(
                "SELECT COUNT(*) FROM fleet_sync_catalog WHERE tombstone=0"
            ).fetchone()[0]
        except sqlite3.OperationalError:
            _line("fleet_sync_catalog", "table does not exist -- sync not yet activated", warn=True)
            return
        real_total = 0
        for table, policy in TABLE_POLICIES.items():
            if policy.kind in (PolicyKind.LOCAL, PolicyKind.DERIVED):
                continue
            try:
                real_total += conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            except sqlite3.OperationalError:
                continue
        report["catalog_tracked_live"] = tracked_live
        report["catalog_real_total_approx"] = real_total
        if tracked_live == real_total:
            _line(
                "tracked_live vs real row count",
                f"{tracked_live:,} == {real_total:,} -- consistent (approximate check; "
                "not a full proof)",
            )
        else:
            _line(
                "tracked_live vs real row count",
                f"{tracked_live:,} != {real_total:,} -- MISMATCH. Rows the catalog "
                "does not track are omitted from everything that reads through it, "
                "including a bootstrap sweep, with nothing said in the operator's view. "
                "Run --verify-catalog for the authoritative "
                "check and exact discrepancy before assuming this is real -- this canary "
                "isn't watermark-aware and can false-positive on rows mutated concurrently "
                "with this scan.",
                warn=True,
            )
    except Exception as exc:
        _line("catalog canary", f"FAILED to run: {exc!r}", fail=True)


def verify_catalog(*, org: str = "personal") -> dict:
    """The REAL, authoritative catalog-integrity check
    (MutationCatalog._verify_catalog_integrity) -- a full scan of the whole
    fleet_sync_catalog table plus every live row across every replicated
    table. Slow on a large personal.db (this is the same operation behind
    an earlier live freeze bug, deliberately never run automatically) --
    only invoke this explicitly, when the canary above raised a real
    question worth paying for a definitive answer.
    """
    import sqlite3
    from tools.graph.db import _org_db_path
    from tools.network.fleet_sync.catalog import MutationCatalog

    _section("Catalog integrity (authoritative, full scan -- this may take a while)")
    path = _org_db_path(org)
    if not path.exists():
        _line(f"{org}.db", "does not exist", fail=True)
        return {"ok": False}
    conn = _observe(path)
    try:
        origin_incarnation = conn.execute(
            "SELECT origin_incarnation FROM fleet_sync_state"
        ).fetchone()
    except sqlite3.OperationalError:
        _line("fleet_sync_state", "table does not exist -- sync not yet activated", fail=True)
        return {"ok": False}
    if origin_incarnation is None:
        _line("fleet_sync_state", "no row -- sync not yet activated", fail=True)
        return {"ok": False}
    catalog = MutationCatalog(conn, origin_incarnation[0])
    try:
        live_rows, catalog_rows = catalog._verify_catalog_integrity()
    except Exception as exc:
        _line(
            "integrity check",
            f"FAILED: {exc!r} -- the exact failure text here is the "
            "authoritative answer",
            fail=True,
        )
        return {"ok": False, "error": repr(exc)}
    _line("live rows (real tables)", live_rows)
    _line("catalog rows (all, including tombstones)", catalog_rows)
    _line("integrity check", "passed -- every live row has winner metadata, every catalog row decodes and names a replicated table")
    return {"ok": True, "live_rows": live_rows, "catalog_rows": catalog_rows}


def repair_catalog(*, org: str = "personal", dry_run: bool = True) -> dict:
    """Run the two known Fleet-sync catalog reconciliation passes, real code
    (``MutationCatalog._repair_deprecated_settings_tombstones`` and
    ``._bootstrap_existing_rows``), not a re-derivation of their logic.

    Repairs the exact self-inconsistent case a retired base Setting can leave
    behind (a non-tombstone catalog winner whose journal frame carries
    ``deprecated=1`` -- see ``graph://da0ab997-b3e``), then bootstraps
    deterministic winner metadata for any live row the catalog has never
    recorded at all.

    Dry-run by default (the CLI's ``--yes`` flips it): both passes run for
    real inside one transaction -- their own progress bookkeeping needs real
    writes to iterate correctly, so a dry run cannot skip writing and still
    detect accurately -- and the transaction is rolled back instead of
    committed. Byte-identical detection either way; only whether it lands
    differs. A conflict either pass would raise on (a live row whose address
    the catalog already marks tombstoned) aborts the whole transaction --
    nothing partial is ever left in place.
    """
    import sqlite3
    from tools.graph.db import _org_db_path
    from tools.network.fleet_sync.catalog import MutationCatalog

    _section("Catalog reconciliation" + (" (dry run)" if dry_run else ""))
    path = _org_db_path(org)
    if not path.exists():
        _line(f"{org}.db", "does not exist", fail=True)
        return {"ok": False}
    conn = _observe(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    try:
        origin_incarnation = conn.execute(
            "SELECT origin_incarnation FROM fleet_sync_state"
        ).fetchone()
    except sqlite3.OperationalError:
        _line("fleet_sync_state", "table does not exist -- sync not yet activated", fail=True)
        return {"ok": False}
    if origin_incarnation is None:
        _line("fleet_sync_state", "no row -- sync not yet activated", fail=True)
        return {"ok": False}
    catalog = MutationCatalog(conn, origin_incarnation[0])

    conn.execute("BEGIN IMMEDIATE")
    try:
        repaired = catalog._repair_deprecated_settings_tombstones()
        bootstrapped = catalog._bootstrap_existing_rows()
    except Exception as exc:
        conn.rollback()
        conn.close()
        _line(
            "reconciliation",
            f"FAILED and rolled back: {exc!r} -- nothing written",
            fail=True,
        )
        return {"ok": False, "error": repr(exc)}

    verb = "would repair" if dry_run else "repaired"
    _line(f"{verb} (retired base -> proper tombstone)", repaired)
    verb = "would bootstrap" if dry_run else "bootstrapped"
    _line(f"{verb} (untracked live row -> winner metadata)", bootstrapped)

    if dry_run:
        conn.rollback()
        _line("dry run", "nothing written -- pass --yes to actually repair")
    else:
        conn.commit()
        _line("committed", f"{repaired + bootstrapped} catalog row(s) changed")
    conn.close()
    return {"ok": True, "repaired": repaired, "bootstrapped": bootstrapped, "dry_run": dry_run}


# ── recent errors ────────────────────────────────────────────────────────

def check_recent_errors(report: dict, *, tail_lines: int = 4000) -> None:
    _section(f"Recent Fleet-related errors (last {tail_lines} log lines per source)")
    try:
        from tools.data_paths import DATA_ROOT

        # NOTE some of these are one-sided: 'fleet server hello envelope is
        # malformed' is raised by fleet_relay_sync's PULLING side (the
        # machine dialing IN, e.g. a newly-enrolled member reaching for
        # home) -- it will never appear in the log of the machine being
        # dialed. Run this script on whichever side is actually failing,
        # not just on 'home', or this pattern silently never matches.
        patterns = [
            "TunnelUnavailable", "WatermarkError", "FleetRelaySyncError",
            "fleet server hello envelope is malformed",
            "serving machine is locked for Fleet sync",
            # Provisioning-ceremony failures during an unlock -- these are
            # request/response events, not persistent state, so this is the
            # only place fleet_doctor can see them at all. Caught live
            # 2026-08-23: a second unlock's registration retry 502'd because
            # post_register treats any non-201 registry response (including
            # 409 "already registered") as a hard failure -- state-at-rest
            # checks elsewhere in this script had no way to see that.
            "POST /api/network/register 5",
            "POST /api/network/serve-cert 5",
            "post_serve_cert:",
            # Deep, connector-log-only errors invisible to every other
            # check -- this class of gap is why this function reads
            # connector logs at all.
            "AlphaError",
            "fleet relay sync stream failed", "fleet relay sync request refused",
        ]

        def _scan(label: str, log_path: Path) -> None:
            if not log_path.exists():
                # "Not found" used to be the end of it, so on every
                # containerized node -- which is every node -- this section
                # scanned nothing and printed a shrug. The dashboard logs to
                # stdout in a container, so the file genuinely does not
                # exist and the errors are all in the container's log
                # stream. Say plainly that this check DID NOT LOOK, and how
                # to look, rather than implying there was nothing to find.
                _line(
                    label,
                    "NOT SCANNED -- no such file. In a container the "
                    "dashboard logs to stdout; this check saw nothing and "
                    "proves nothing. Use: docker logs <container> | "
                    "grep -E 'fleet sync|Error'",
                    warn=True,
                )
                report.setdefault("unscanned_log_sources", []).append(str(log_path))
                return
            lines = log_path.read_text(errors="replace").splitlines()[-tail_lines:]
            counts: dict[str, int] = {}
            last_seen: dict[str, str] = {}
            for line in lines:
                for pat in patterns:
                    if pat in line:
                        counts[pat] = counts.get(pat, 0) + 1
                        last_seen[pat] = line.strip()[:160]
            if not counts:
                _line(f"{label}: errors in recent log window", "none found")
            for pat, n in counts.items():
                _line(f"{label}: {pat!r}", f"{n}x -- last: {last_seen[pat]}", warn=True)
            report.setdefault("recent_error_counts", {})[label] = counts

        _scan("dashboard.log", DATA_ROOT / "dashboard.log")
        # A connector subprocess is a SEPARATE long-running process with its
        # own log file (data/network/serve-<org_uuid>-<pub>.log) -- every
        # deep exception tonight (the scheduler-config gap, the catalog
        # AlphaError) only ever showed up there, never in dashboard.log.
        # check_connectors already discovers these paths; do the same scan
        # here instead of leaving connector logs as a manual-grep-only spot.
        net_dir = DATA_ROOT / "network"
        for org_uuid, info in report.get("running_connectors", {}).items():
            matches = sorted(net_dir.glob(f"serve-{org_uuid}-*.log"))
            if matches:
                _scan(f"connector log ({org_uuid[:8]}...)", matches[-1])
    except Exception as exc:
        _line("recent-errors check", f"FAILED to run: {exc!r}", fail=True)


# ── reset: clear a stuck fleet:join invite chain ────────────────────────

def _find_stale_fleet_join_state() -> dict:
    """Locate every row tied to the current fleet:join invite target.

    Three independent stores each cache a piece of "publish a Fleet
    invite": the enrollment-invite record (machine.db,
    fleet_enrollment_invites), the link-grant that makes the connector
    eligible to serve it (settings, autonomy.network.link-grant, in
    whichever local org last published it), and the link-operation
    journal entry the UI's "awaiting_signature" state resurfaces the
    newest of (settings, autonomy.machine.link-operation, op=publish;
    since auto-fkhq0.10a every publish is recorded there, the operator's
    own and an approved Central request alike). None of these expire
    or get cleared on their own -- discovered live 2026-08-23 doing this
    exact cleanup by hand three times in one session, because a stuck
    target_uuid/token in any ONE of them silently reproduces the same
    stale link on every subsequent publish attempt.

    ``target_uuid`` for the generic fleet:join target is deterministic
    (the same value every time, by design -- it names "the" public
    join target, not a specific invite), so there is normally at most
    one enrollment-invite row; this reports whatever exists rather than
    assuming exactly one.
    """
    import sqlite3
    from tools.graph.db import _org_db_path
    from tools.graph import org_ops
    from tools.dashboard import link_operations

    found = {"enrollment_invites": [], "link_grants": [], "link_operations": []}

    machine_path = _org_db_path("machine")
    if machine_path.exists():
        conn = _observe(machine_path)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT target_uuid, active, created_at FROM fleet_enrollment_invites"
            ).fetchall()
            found["enrollment_invites"] = [
                {"target_uuid": r["target_uuid"], "active": bool(r["active"]),
                 "created_at": r["created_at"], "db_path": str(machine_path)}
                for r in rows
            ]
        except sqlite3.OperationalError:
            pass

    org_slugs: list[str] = []
    try:
        org_slugs.extend(ref.slug for ref in org_ops.list_orgs())
    except Exception:
        pass
    for slug in dict.fromkeys(org_slugs):  # de-dup, keep order
        path = _org_db_path(slug)
        if not path.exists():
            continue
        conn = _observe(path)
        try:
            rows = conn.execute(
                "SELECT id, key, payload FROM settings "
                "WHERE set_id='autonomy.network.link-grant'"
            ).fetchall()
        except sqlite3.OperationalError:
            continue
        for row_id, key, payload in rows:
            try:
                p = json.loads(payload)
            except Exception:
                continue
            if p.get("target_type") == "fleet:join":
                found["link_grants"].append({
                    "id": row_id, "key": key, "org": slug,
                    "target_uuid": p.get("target_uuid"),
                })

    try:
        for key, entry in link_operations.Journal.entries():
            req = entry.get("request") or {}
            if entry.get("op") == "publish" and req.get("target_type") == "fleet:join":
                found["link_operations"].append({
                    "id": key, "created_at": entry.get("prepared_at"),
                    "state": entry.get("state"),
                    "org": req.get("org"), "target_uuid": req.get("target_uuid"),
                })
    except Exception:
        pass

    return found


def clear_stale_fleet_join(*, dry_run: bool = True) -> dict:
    """Clear every stored piece of the current fleet:join invite chain.

    Dry-run by default: reports what it would remove without touching
    anything. Pass dry_run=False (the CLI's --yes) to actually delete.
    Removes across all three stores found by _find_stale_fleet_join_state
    -- clearing only one leaves the other two ready to resurface the
    same stale link on the next publish attempt, which is exactly what
    happened twice live before this existed.
    """
    from tools.graph.db import _org_db_path

    found = _find_stale_fleet_join_state()
    total = sum(len(v) for v in found.values())
    _section("Clear stale fleet:join invite state")
    if total == 0:
        _line("nothing found", "no enrollment-invite, link-grant, or link-operation "
              "rows are tied to a fleet:join target -- nothing to clear")
        return found

    for item in found["enrollment_invites"]:
        _line(
            "enrollment invite" + ("" if dry_run else " -- REMOVING"),
            f"target_uuid={item['target_uuid']} active={item['active']} "
            f"(machine.db)",
        )
    for item in found["link_grants"]:
        _line(
            "link-grant" + ("" if dry_run else " -- REMOVING"),
            f"org={item['org']} key={item['key']} target_uuid={item['target_uuid']}",
        )
    for item in found["link_operations"]:
        _line(
            "link-operation journal entry" + ("" if dry_run else " -- REMOVING"),
            f"id={item['id']} state={item['state']} org={item['org']} "
            f"target_uuid={item['target_uuid']}",
        )

    if dry_run:
        _line("dry run", f"{total} row(s) found, none removed -- pass --yes to actually clear")
        return found

    machine_path = _org_db_path("machine")
    conn = _observe(machine_path)
    conn.execute("DELETE FROM fleet_enrollment_invites")
    conn.commit()
    conn.close()

    for item in found["link_grants"]:
        subprocess.run(
            ["graph", "set", "remove", item["id"], "--org", item["org"]],
            check=False, capture_output=True, text=True,
        )

    if found["link_operations"]:
        from tools.dashboard import link_operations
        for item in found["link_operations"]:
            link_operations.Journal.delete(item["id"])

    _line("cleared", f"{total} row(s) removed -- next publish will mint a genuinely fresh invite")
    return found


def kick_roster_entry(setting_id: str, *, dry_run: bool = True) -> dict:
    """Remove ONE named roster entry, by the Settings id check_roster
    prints next to it (--kick-roster-entry <id>).

    Deliberately narrow and explicit -- a machine_id/entry the operator
    names, not an auto-detected "this looks stale" guess. Staleness
    isn't decidable from the data alone (a disconnected-but-real machine
    looks identical to a wiped-and-never-returning one), so this stays a
    targeted tool, not a "clean everything" button. This is a raw
    removal of the row (matching tonight's precedent), not a signed
    root-authored KICK tombstone -- fine for clearing dead debris, but
    not the cryptographically proper way to retire a still-real machine
    from a fleet with other live members watching the roster.
    """
    import sqlite3
    from tools.graph.db import _org_db_path

    conn = _observe(_org_db_path("personal"))
    row = conn.execute(
        "SELECT payload FROM settings WHERE set_id='autonomy.fleet.roster' AND id=?",
        (setting_id,),
    ).fetchone()
    _section("Kick one roster entry")
    if row is None:
        _line("not found", f"no autonomy.fleet.roster row with id={setting_id}", fail=True)
        return {"found": False}
    _line(
        "entry" + ("" if dry_run else " -- REMOVING"),
        f"id={setting_id} payload={row[0][:200]}",
    )
    if dry_run:
        _line("dry run", "not removed -- pass --yes to actually remove")
        return {"found": True, "removed": False}
    result = subprocess.run(
        ["graph", "set", "remove", setting_id, "--org", "personal"],
        check=False, capture_output=True, text=True,
    )
    ok = result.returncode == 0
    _line("removed" if ok else "removal failed", result.stdout.strip() or result.stderr.strip(), fail=not ok)
    return {"found": True, "removed": ok}


# ── the running worker (ask it; do not guess from this process) ────────────


def _api_get(base: str, path: str, token: str | None, *, timeout: float = 8.0):
    """GET ``base + path`` from the running dashboard. ``(payload, error)``."""
    import ssl
    import urllib.error
    import urllib.request

    url = base.rstrip("/") + path
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    context = ssl.create_default_context()
    # The dashboard serves a self-signed certificate on loopback/tailnet.
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=context) as resp:
            return json.loads(resp.read().decode("utf-8")), None
    except urllib.error.HTTPError as exc:
        return None, f"HTTP {exc.code} from {url}"
    except Exception as exc:  # noqa: BLE001 — the report says why, never raises
        return None, f"{type(exc).__name__}: {exc} ({url})"


def _fmt_age(at) -> str:
    if not isinstance(at, (int, float)):
        return "never"
    delta = time.time() - float(at)
    if delta < 90:
        return f"{delta:.0f}s ago"
    if delta < 3600:
        return f"{delta / 60:.0f}m ago"
    return f"{delta / 3600:.1f}h ago"


def _tunnel_summary(tunnel) -> str:
    """One line for a connector's tunnel state (connector-status ``tunnel``)."""
    if not isinstance(tunnel, dict):
        return "tunnel state not reported (connector predates it)"
    if tunnel.get("connected_since") is not None:
        text = f"connected since {_fmt_age(tunnel['connected_since'])}"
        failure = tunnel.get("last_channel_failure")
        if failure:
            code = failure.get("close_code")
            text += (f"; {tunnel.get('channel_failures')} viewer channel(s) failed, last "
                     f"{_fmt_age(failure.get('at'))} on link {failure.get('token_prefix')}..."
                     + (f" (close {code})" if code is not None else "")
                     + f": {failure.get('error')}")
        return text
    last = tunnel.get("last_disconnect") or {}
    parts = [f"DOWN; last served {_fmt_age(tunnel.get('last_served_at'))}"]
    attempts = tunnel.get("reconnect_attempts")
    if attempts:
        parts.append(f"{attempts} failed reconnect(s) since")
    if last:
        code = last.get("close_code")
        lived = last.get("lived_s")
        parts.append(
            "last disconnect "
            + ("never served" if lived is None else f"after {lived:.0f}s")
            + (f", close_code={code}" if code is not None else "")
            + (f", reason={last.get('reason')!r}" if last.get("reason") else "")
            + (f", {last.get('error')}" if last.get("error") else "")
        )
    if tunnel.get("next_retry_at") is not None:
        wait = float(tunnel["next_retry_at"]) - time.time()
        parts.append("retrying now" if wait <= 0 else f"next retry in {wait:.0f}s")
    return "; ".join(parts)


def check_live_worker(report: dict, api_base: str, api_token: str | None) -> None:
    """What the RUNNING dashboard worker holds, asked of it over HTTP.

    The vault is warm only inside the process that unlocked it. Every
    diagnostic that read it from its own process — this one included —
    reported "cold" as fact, and the operator had to explain, each time,
    that this is not how the vault is checked. So this section never
    inspects the vault itself: it asks ``/api/vault/status`` and
    ``/api/vault/organizations`` and prints what the worker says. When the
    worker cannot be asked, the answer is UNKNOWN with the reason, never
    "cold".
    """
    _section(f"Live worker state (asked of the running dashboard at {api_base})")
    status, err = _api_get(api_base, "/api/vault/status", api_token)
    if err or not isinstance(status, dict):
        report["live_worker"] = {"error": err or "malformed reply"}
        _line(
            "running worker",
            f"UNKNOWN -- could not ask it: {err or 'malformed reply'}. Nothing "
            "below this line about the vault is knowable from this process. "
            "Point --api at the dashboard this node runs (GRAPH_API) and pass "
            "--api-token: the route requires the operator's CrossTalk token "
            "(CROSSTALK_TOKEN in a host session) or a browser session.",
            warn=True,
        )
        return
    _line("running worker pid", status.get("pid"))
    warm = status.get("audited_delegate_warm")
    _line("personal audited delegate (in the worker)",
          "WARM" if warm else "cold -- a human unlock is needed", warn=not warm)
    detail, err = _api_get(api_base, "/api/vault/organizations", api_token)
    if err or not isinstance(detail, dict):
        report["live_worker"] = {"pid": status.get("pid"), "warm": warm, "error": err}
        _line("per-organization state", f"UNKNOWN -- {err or 'malformed reply'}", warn=True)
        return
    report["live_worker"] = detail
    _line("personal generation keys open (in the worker)",
          detail.get("personal_generation_keys_open"))
    for org in detail.get("organizations", []):
        slug = org.get("org")
        if slug != "personal":
            gen = org.get("generation_keys") or {}
            recorded, open_ = gen.get("recorded"), gen.get("open_in_worker")
            gen_text = ("unreadable" if recorded is None
                        else f"{open_}/{recorded} open in the worker")
            keys_bad = recorded and not open_
            _line(f"{slug}: organization generation keys", gen_text, warn=bool(keys_bad))
            _line(f"{slug}: organization KEM key held in the worker",
                  org.get("organization_kem_key_held"),
                  warn=not org.get("organization_kem_key_held"))
            delegate = org.get("delegate") or {}
            _line(f"{slug}: storage delegate", delegate.get("status", "missing"),
                  warn=delegate.get("status") != "ready")
            org_sync = org.get("org_sync")
            if org_sync and org_sync.get("certificate"):
                cert = org_sync["certificate"]
                expires = cert.get("not_after")
                days = ("" if not isinstance(expires, (int, float))
                        else f", expires in {int((expires - time.time()) // 86400)}d")
                _line(
                    f"{slug}: org sync channel",
                    f"held: persona {str(cert.get('persona') or '')[:12]} via serving key "
                    f"{str(cert.get('child_pub') or '')[:12]}{days}; key "
                    f"{'held' if org_sync.get('key_held') else 'MISSING'}",
                    warn=not org_sync.get("key_held"),
                )
            else:
                _line(
                    f"{slug}: org sync channel",
                    "NOT held: no fleet:sync certificate installed in the worker; "
                    "the persona write floor cannot seal and nothing is advertised to the relay",
                    warn=True,
                )
            membership = org.get("membership") or {}
            _line(f"{slug}: membership commitment",
                  ("capable" + (f" ({membership.get('members')} members"
                                f"{', this persona is a member' if membership.get('in_member_set') else ''})"
                                if membership.get("members") is not None else ""))
                  if membership.get("capable") else f"NOT capable -- {membership.get('detail')}",
                  warn=not membership.get("capable"))
        cert = org.get("serve_cert")
        _line(f"{slug}: serve-cert", cert, warn=cert != "ok")
        connector = org.get("connector") or {}
        if not connector.get("reachable"):
            exits = connector.get("launch_exits") or {}
            if connector.get("state") in ("unarmed", "launch-failing") or exits.get("count"):
                cache = connector.get("cache_present")
                cache_text = ("key file ABSENT" if cache is False
                              else "key file present" if cache else "key file unknown")
                _line(
                    f"{slug}: connector",
                    f"{str(connector.get('state') or 'launch-failing').upper()}: "
                    f"{exits.get('count', '?')} launch(es) exited before serving "
                    f"since {_fmt_age(exits.get('since'))} "
                    f"(last exit code {exits.get('last_exit_code')}); {cache_text}"
                    + (" -- the dashboard has not armed this scope; an unlock or "
                       "runtime re-arm writes the file" if cache is False else ""),
                    fail=True,
                )
                continue
            _line(f"{slug}: connector", f"not reachable -- {connector.get('detail')}", warn=True)
            continue
        _line(f"{slug}: connector",
              f"{'SERVING' if connector.get('serving') else 'NOT serving'}; "
              f"{_tunnel_summary(connector.get('tunnel'))}; "
              f"armed={connector.get('fleet_runtime_configured')} "
              f"boot={str(connector.get('boot_commit') or '?')[:12]} "
              f"streams={connector.get('active_streams')}",
              fail=not connector.get("serving"))


# ── serving liveness: does a published link actually serve, per org ───────


def _probe_candidates(scope: str, now: float) -> list[dict]:
    """Live grants in *scope*'s cache that carry a channel key: what an
    end-to-end probe can be pointed at."""
    from tools.dashboard import link_serving
    from tools.graph import settings_ops
    from tools.graph.schemas.network_identity import (
        NETWORK_LINK_GRANT_REVISION, NETWORK_LINK_GRANT_SET_ID,
    )

    out = []
    try:
        members = settings_ops.read_owned_set(
            NETWORK_LINK_GRANT_SET_ID, org=scope,
            target_revision=NETWORK_LINK_GRANT_REVISION,
        ).members
    except Exception:
        return out
    from tools.dashboard.link_approvals import is_published_grant
    # Every published grant with a channel key is a candidate, invites included
    # (review of c5e6272a): a live, non-expired invite on a dead tunnel IS a
    # serving failure and must be probed, and an invite-only org must still get
    # a serving check. The lifecycle distinction (expired/revoked) is drawn at
    # probe time from the relay's close code, not pre-filtered away by type.
    for member in members:
        if not is_published_grant(member.payload):
            continue  # no token to dial: in flight or a failed publish
        grant = link_serving._grant_valid(member.payload, member.key, now)
        if grant is not None and grant.get("channel_pub"):
            out.append(grant)
    return out


def check_serving_liveness(report: dict) -> None:
    """For every serving scope: does one of its published links actually
    serve, end to end, right now -- the same probe a publish runs, printed
    with its verdict and reason instead of discarded. This is the question
    "why won't this link serve" answered in one line.
    """
    _section("Serving liveness per scope (end-to-end probe of a published link)")
    import asyncio

    from tools.dashboard import link_serving_supervisor as sup
    from tools.dashboard.link_approvals import _load_binding
    from tools.dashboard.link_probe import probe_link, registry_to_relay_ws

    now = time.time()
    results: dict = {}
    for scope in sup._discover_startup_orgs():
        try:
            cert = sup.serve_cert_state(scope, now=now).get("status", "missing")
        except Exception as exc:  # noqa: BLE001
            _line(f"{scope}: serving liveness", f"serve-cert unreadable: {exc!r}", warn=True)
            continue
        if cert == "missing":
            continue  # never provisioned to serve: a quiet fact, not a fault
        candidates = _probe_candidates(scope, now)
        if not candidates:
            _line(f"{scope}: serving liveness",
                  "no published link with a channel key to probe (not a fault)")
            results[scope] = {"probed": False}
            continue
        binding, binding_error = _load_binding(scope)
        if binding_error or not binding:
            _line(f"{scope}: serving liveness",
                  f"cannot probe: {binding_error or 'no registry binding'}", warn=True)
            results[scope] = {"probed": False, "detail": binding_error}
            continue
        from tools.network.relaykit.close_codes import (
            CLOSE_LINK_EXPIRED, CLOSE_LINK_REVOKED,
        )

        def _recorded_expiry_past(grant: dict) -> bool:
            """True only when the grant's OWN recorded expiry (meta.ttl over
            issued_at) is in the past -- the link's lifecycle. A relay 404 on a
            grant that is NOT past its recorded expiry is a real serving fault
            (content not cached/revoked), not a lapse."""
            import calendar
            from tools.dashboard import link_serving
            meta = grant.get("meta") or {}
            ttl = meta.get("ttl")
            issued_at = grant.get("issued_at")
            if not isinstance(ttl, int) or ttl <= 0 or not isinstance(issued_at, str):
                return False
            try:
                issued = calendar.timegm(time.strptime(issued_at, link_serving._ISO_FORMAT))
            except ValueError:
                return False
            return now >= issued + ttl

        # Probe candidates until one is LIVE or a genuine serving FAILURE. A link
        # refused for its OWN lifecycle -- relay close 4422 (expired) / 4423
        # (revoked), or a 404 whose grant is past its recorded expiry -- is
        # "lapsed": skipped, reported only if nothing else gives a real signal.
        # So an expired invite never hides a dead tunnel behind it, and a 404 on
        # a still-valid grant stays a FAILURE (review of c5e6272a: a 404 means
        # "handshake succeeded, token resolves to nothing: not cached, revoked,
        # or expired" -- "not cached" on a live grant is a real fault).
        verdict = None        # (kind, grant, result); kind in {"live","fail"}
        lapsed_seen = None    # (grant, result): a lifecycle lapse, fallback only
        for grant in candidates:
            try:
                result = asyncio.run(probe_link(
                    relay_url=registry_to_relay_ws(binding["registry_url"]),
                    token=grant["token"],
                    link_pub=grant["channel_pub"],
                    org_uuid=binding["org_uuid"],
                    operation=("context"
                               if grant.get("target_type") in ("org:join", "org:follow")
                               else "head"),
                ))
            except Exception as exc:  # noqa: BLE001
                result = {"live": False, "status": None,
                          "detail": f"the serving probe could not run: {exc!r}"}
            if result.get("live"):
                verdict = ("live", grant, result)
                break
            lapsed = (result.get("close_code") in (CLOSE_LINK_EXPIRED, CLOSE_LINK_REVOKED)
                      or (result.get("status") == 404 and _recorded_expiry_past(grant)))
            if lapsed:
                if lapsed_seen is None:
                    lapsed_seen = (grant, result)
                continue
            verdict = ("fail", grant, result)
            break
        if verdict is None:          # every candidate lapsed
            verdict = ("lapsed", lapsed_seen[0], lapsed_seen[1])
        kind, grant, result = verdict
        results[scope] = {"probed": True, **result, "token_prefix": grant["token"][:8]}
        if kind == "live":
            _line(
                f"{scope}: serving liveness",
                f"LIVE (link {grant['token'][:8]}..., {len(candidates)} live "
                f"grant(s), status={result.get('status')}): {result.get('detail')}",
            )
        elif kind == "lapsed":
            _line(
                f"{scope}: serving liveness",
                f"NOT EXERCISED (every probe-able link has expired or been revoked "
                f"at the relay -- link lifecycle, not a serving fault; serving itself "
                f"was not tested; last link {grant['token'][:8]}...): "
                f"{result.get('detail')}",
            )
        else:  # fail
            detail = result.get("detail")
            if result.get("status") == 404:
                detail = f"tunnel up, content not served -- {detail}"
            _line(
                f"{scope}: serving liveness",
                f"NOT LIVE (link {grant['token'][:8]}..., {len(candidates)} live "
                f"grant(s), status={result.get('status')}): {detail}",
                fail=True,
            )
            # The connector's own account of its tunnel, beside the verdict,
            # so the reason is on the same screen as the failure.
            try:
                status = sup.control(scope, "connector-status", {}, timeout=3.0)
                _line(f"{scope}: connector tunnel", _tunnel_summary(status.get("tunnel")),
                      warn=True)
            except Exception as exc:  # noqa: BLE001
                _line(f"{scope}: connector tunnel", f"not reachable -- {exc}", warn=True)
    report["serving_liveness"] = results


def _run_remote(ssh_target: str, remote_cmd: str, forwarded_args: list[str]) -> int:
    """Re-invoke this same script on a remote node over SSH and relay its
    output, instead of duplicating any diagnostic logic for a second
    environment.

    ssh_target is a full destination string, whatever `ssh <that string>`
    would accept verbatim (host, user@host, or -p/-i flags folded in --
    e.g. "-i ~/.ssh/sjc -p 1226 operator@203.0.113.10"). remote_cmd is the
    command prefix that runs Python in the right place on that node --
    a bare venv host uses ".venv/bin/python3 -m tools.network.fleet_doctor";
    a containerized node (SJC's actual shape tonight) needs
    "docker exec autonomy-shipped-dashboard-1 python3 -m tools.network.fleet_doctor".
    fleet_doctor does not guess this -- it's supplied by the caller, who
    knows the target's actual deployment shape.
    """
    ssh_argv = ["ssh"] + ssh_target.split()
    remote_argv = remote_cmd.split() + forwarded_args
    full_cmd = ssh_argv + [subprocess.list2cmdline(remote_argv)]
    result = subprocess.run(full_cmd)
    return result.returncode


#: The one supported environment's app user (deploy/Dockerfile, compose).
_APP_USER = "autonomy"
_DEFAULT_CONTAINER = "autonomy-dashboard-1"


def _environment_problem() -> str | None:
    """Why this process is not the dashboard container's app user, or None.

    Every marker is a fact about where this runs, never a guess about the
    fleet: a session container (AUTONOMY_SESSION) holds no fleet data; only
    the dashboard service is given AUTONOMY_HOST_DATA_ROOT (compose); the
    stores are the app user's; and the host terminal's venv lacks modules
    the sections import (2026-11-02: ModuleNotFoundError websockets).
    """
    session = os.environ.get("AUTONOMY_SESSION")
    if session:
        return f"this is session {session}'s container, which holds no fleet data"
    if "AUTONOMY_HOST_DATA_ROOT" not in os.environ:
        return "this is not the dashboard container"
    try:
        import pwd

        user = pwd.getpwuid(os.geteuid()).pw_name
    except Exception:
        user = None
    if user != _APP_USER:
        return f"running as {user or 'an unknown user'}, not the app user {_APP_USER}"
    try:
        import websockets  # noqa: F401
    except ImportError:
        return "module websockets is not installed here"
    return None


def _dashboard_container() -> str:
    """The compose dashboard container's name when docker can say, else the
    standard name -- only ever used to print the command to run."""
    try:
        out = subprocess.run(
            ["docker", "ps", "--filter", "label=com.docker.compose.service=dashboard",
             "--format", "{{.Names}}"],
            capture_output=True, text=True, timeout=5,
        ).stdout.split()
    except Exception:
        out = []
    return out[0] if len(out) == 1 else _DEFAULT_CONTAINER


def _supported_command() -> str:
    return (f"docker exec -u {_APP_USER} -e CROSSTALK_TOKEN {_dashboard_container()} "
            "python3 -m tools.network.fleet_doctor")


def main() -> int:
    global _QUIET
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="emit the collected report as JSON instead of text")
    parser.add_argument(
        "--api", default=os.environ.get("GRAPH_API") or "https://localhost:8080",
        help="the RUNNING dashboard to ask for live worker state (vault warmth, "
             "held keys, connector status) -- the vault is only warm inside that "
             "process, so nothing about it is read from this one "
             "(default: $GRAPH_API, else https://localhost:8080)",
    )
    parser.add_argument(
        "--api-token", default=os.environ.get("CROSSTALK_TOKEN"),
        help="bearer for --api when its routes require one (default: $CROSSTALK_TOKEN)",
    )
    parser.add_argument(
        "--clear-stale-invite", action="store_true",
        help="clear the stuck fleet:join invite/grant/publish-record chain "
             "(dry run unless --yes is also given)",
    )
    parser.add_argument(
        "--kick-roster-entry", metavar="SETTING_ID",
        help="remove one named roster entry by the Settings id check_roster "
             "prints next to it (dry run unless --yes is also given)",
    )
    parser.add_argument("--yes", action="store_true", help="actually act with --clear-stale-invite/--kick-roster-entry/--repair-catalog (default is dry run)")
    parser.add_argument(
        "--ssh", metavar="DESTINATION",
        help="run this same diagnostic on a remote node instead of locally -- "
             "everything else you pass still applies, just executed there. "
             "e.g. --ssh '-i ~/.ssh/sjc -p 1226 operator@203.0.113.10'",
    )
    parser.add_argument(
        "--remote-cmd",
        default=f"docker exec -u {_APP_USER} {_DEFAULT_CONTAINER} python3 -m tools.network.fleet_doctor",
        help="command prefix to run on the remote node with --ssh (default: the "
             "standard dashboard container as the app user)",
    )
    parser.add_argument(
        "--verify-catalog", action="store_true",
        help="run the REAL, authoritative Fleet-sync catalog integrity check "
             "(full scan -- slow on a large personal.db, deliberately not part "
             "of the default report; run this when the canary in the default "
             "report raises a real question)",
    )
    parser.add_argument(
        "--repair-catalog", action="store_true",
        help="run the two known Fleet-sync catalog reconciliation passes "
             "(retired-base tombstone repair + untracked-live-row bootstrap) "
             "(dry run unless --yes is also given)",
    )
    args = parser.parse_args()
    _QUIET = args.json

    # --ssh only launches the doctor elsewhere; everything else must run in
    # the one environment whose answer is true. Refuse before any section.
    problem = None if args.ssh else _environment_problem()
    if problem:
        print(f"fleet_doctor refuses: {problem}. Run instead: {_supported_command()}",
              file=sys.stderr)
        return 2

    if args.ssh:
        forwarded = []
        if args.json:
            forwarded.append("--json")
        if args.clear_stale_invite:
            forwarded.append("--clear-stale-invite")
        if args.kick_roster_entry:
            forwarded += ["--kick-roster-entry", args.kick_roster_entry]
        if args.verify_catalog:
            forwarded.append("--verify-catalog")
        if args.repair_catalog:
            forwarded.append("--repair-catalog")
        if args.yes:
            forwarded.append("--yes")
        # The remote node's own dashboard is the one to ask; forward an
        # explicit --api only (the default resolves there, not here).
        if "--api" in sys.argv:
            forwarded += ["--api", args.api]
        return _run_remote(args.ssh, args.remote_cmd, forwarded)

    if args.clear_stale_invite:
        clear_stale_fleet_join(dry_run=not args.yes)
        return 0
    if args.kick_roster_entry:
        kick_roster_entry(args.kick_roster_entry, dry_run=not args.yes)
        return 0
    if args.verify_catalog:
        verify_catalog()
        return 0
    if args.repair_catalog:
        repair_catalog(dry_run=not args.yes)
        return 0

    report: dict = {}
    if not args.json:
        print("Fleet diagnostic report")
        print("=" * 60)

    check_verdict(report, args.api, args.api_token)
    check_discovery(report)
    check_identity(report)
    check_local_store_migration(report)
    check_roster(report)
    check_connectors(report)
    check_live_worker(report, args.api, args.api_token)
    check_serving_readiness(report)
    check_serving_liveness(report)
    check_org_resolution(report)
    check_sync_data(report)
    check_sync_frontiers(report)
    check_sync_internals(report)
    check_org_sync(report)
    check_catalog_canary(report)
    check_recent_errors(report)

    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        print("\n" + "=" * 60)
    return 0


if __name__ == "__main__":
    sys.exit(main())
