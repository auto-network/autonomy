"""Tokens plugin routes: the operator's spend, fleet-wide.

A session's calls are recorded only on the machine it ran on, so the summary
asks every active machine of the operator's fleet for its own ledger
(``/api/tokens/local``, a fleet remote route) and merges the answers. A
machine that does not answer is listed unreachable, never silently left out.

Spend is the operator's own data across every organization, so every route
serves only a caller with global authority (the operator's browser, a host
session, another of the operator's machines); an organization-bound caller is
refused rather than shown a part of it.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from datetime import datetime, timezone
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tools.dashboard import remote_api
from tools.dashboard.api_auth import principal_from_request
from tools.dashboard.dao.dashboard_db import USAGE_COMPONENTS
from tools.dashboard.plugins.tokens import history, hours, ledger_read, plan, running, week, work

logger = logging.getLogger(__name__)

#: The windows the screen offers: (seconds back from now, bucket seconds).
#: "today" starts at 00:00 UTC; every window is in UTC.
RANGES = {
    "today": (None, 3600),
    "48h": (2 * 86400, 3600),
    "7d": (7 * 86400, 86400),
    "30d": (30 * 86400, 86400),
    "90d": (90 * 86400, 86400),
}
DEFAULT_RANGE = "30d"

#: How long the summary waits for one machine before listing it unreachable.
PEER_TIMEOUT_S = 8.0

_COUNTS = (*USAGE_COMPONENTS, "calls")


def _refuse_unless_operator(request: Request) -> JSONResponse | None:
    if principal_from_request(request).global_authority:
        return None
    return JSONResponse({"error": "token spend is visible to the operator only"},
                        status_code=403)


def _window(request: Request) -> tuple[float, float, int, str] | JSONResponse:
    name = request.query_params.get("range") or DEFAULT_RANGE
    if name not in RANGES:
        return JSONResponse({"error": f"range must be one of {', '.join(RANGES)}"},
                            status_code=400)
    back, bucket = RANGES[name]
    until = time.time()
    if back is None:
        since = (int(until) // 86400) * 86400
    else:
        # Start on a bucket boundary so the first bar is whole.
        since = (int(until - back) // bucket) * bucket
    override = request.query_params.get("bucket")
    if override is not None:
        if override not in ("3600", "86400"):
            return JSONResponse({"error": "bucket must be 3600 or 86400"}, status_code=400)
        bucket = int(override)
    return float(since), until, bucket, name


def _filters(request: Request) -> tuple[str | None, str | None]:
    return (request.query_params.get("account") or None,
            request.query_params.get("session") or None)


@remote_api.remote(remote_api.FLEET)
async def get_local(request: Request) -> JSONResponse:
    """GET /api/tokens/local?since=&until=&bucket=&account=&session= --
    this machine's ledger for the window."""
    refused = _refuse_unless_operator(request)
    if refused is not None:
        return refused
    try:
        since = float(request.query_params["since"])
        until = float(request.query_params["until"])
        bucket = int(request.query_params["bucket"])
        paid_at = _paid_at_of(request.query_params.get("paid_at"))
    except (KeyError, ValueError, TypeError, AttributeError):
        return JSONResponse({"error": "since, until and bucket are required numbers"},
                            status_code=400)
    if bucket < 60 or until <= since:
        return JSONResponse({"error": "bucket must be at least 60 s and until after since"},
                            status_code=400)
    account, session = _filters(request)
    from tools.dashboard.dao import dashboard_db

    def read():
        return ledger_read.summarize(dashboard_db.get_conn(), since=since, until=until,
                                     bucket=bucket, account=account, session=session, paid_at=paid_at)
    return JSONResponse(await asyncio.to_thread(read))


def _add(into: dict[str, int], part: dict[str, Any]) -> None:
    for name in _COUNTS:
        into[name] = into.get(name, 0) + int(part.get(name) or 0)


def _merge_keyed(lists: list[list[dict]], key_fields: tuple[str, ...]) -> list[dict]:
    merged: dict[tuple, dict] = {}
    for rows in lists:
        for row in rows:
            key = tuple(row.get(f) for f in key_fields)
            into = merged.setdefault(key, {f: row.get(f) for f in key_fields})
            for extra in ("harness",):
                if row.get(extra) and not into.get(extra):
                    into[extra] = row[extra]
            _add(into, row)
    return list(merged.values())


def _merge_uses(answers: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    """Each kind of work across the machines. Every field but its name is a
    number that adds up. A machine still running older code sends none."""
    merged: dict[Any, dict[str, Any]] = {}
    for m in answers:
        for row in (m["data"].get(kind) or {}).get("by_use") or ():
            into = merged.setdefault(row.get("use"), {"use": row.get("use")})
            for name, value in row.items():
                if name != "use":
                    into[name] = into.get(name, 0) + value
    return list(merged.values())


def kinds_of_call(answers: list[dict[str, Any]]) -> dict[str, Any]:
    """``plan``, ``api`` and ``local``, each on its own terms: a share of what
    the plans used (always an estimate), dollars, and time. No field adds one
    to another."""
    plan = _merge_uses(answers, "plan")
    whole = sum(row.get("weight") or 0.0 for row in plan)
    for row in plan:
        weight = row.pop("weight", 0.0)
        row["share"] = round(weight / whole, 4) if whole else None
    api, local = _merge_uses(answers, "api"), _merge_uses(answers, "local")
    for row in local:
        row["minutes"] = round((row.get("duration_ms") or 0) / 60000, 1)
    calls = lambda rows: sum(row.get("calls") or 0 for row in rows)
    return {
        "plan": {"by_use": sorted(plan, key=lambda r: r["share"] or 0, reverse=True), "calls": calls(plan),
                 "estimated": True, "unweighted": sum(r.get("unweighted") or 0 for r in plan)},
        "api": {"by_use": sorted(api, key=lambda r: r.get("cost_usd") or 0, reverse=True), "calls": calls(api),
                "cost_usd": sum(r.get("cost_usd") or 0.0 for r in api),
                "cost_unknown": sum(r.get("cost_unknown") or 0 for r in api)},
        "local": {"by_use": sorted(local, key=lambda r: r.get("duration_ms") or 0, reverse=True),
                  "calls": calls(local), "duration_ms": sum(r.get("duration_ms") or 0 for r in local)},
    }


def merge(machines: list[dict[str, Any]]) -> dict[str, Any]:
    """One fleet view from each reachable machine's ``summarize`` answer.
    Each machine's sessions and refusals carry its label."""
    answers = [m for m in machines if m.get("data")]
    totals: dict[str, int] = {}
    for m in answers:
        _add(totals, m["data"]["totals"])
    totals["sessions"] = sum(int(m["data"]["totals"].get("sessions") or 0) for m in answers)
    sessions = sorted(
        ({**s, "machine": m["label"], "machine_pub": m["machine_pub"]}
         for m in answers for s in m["data"]["sessions"]),
        key=lambda s: s.get("output_tokens") or 0, reverse=True,
    )[:ledger_read.TOP_SESSIONS]
    limits = sorted(
        ({**l, "machine": m["label"]} for m in answers for l in m["data"]["limits"]),
        key=lambda l: l["at"],
    )
    buckets = sorted(_merge_keyed([m["data"]["buckets"] for m in answers], ("t", "account")),
                     key=lambda b: (b["t"], b["account"] or ""))

    def by(field: str) -> list[dict]:
        rows = _merge_keyed([m["data"][field] for m in answers], ("key",))
        # A session runs on one machine, so per-machine counts add up.
        for row in rows:
            row["sessions"] = sum(int(r.get("sessions") or 0) for m in answers
                                  for r in m["data"][field] if r.get("key") == row["key"])
        return sorted(rows, key=lambda r: r.get("output_tokens") or 0, reverse=True)

    return {
        "totals": totals, "buckets": buckets, "by_account": by("by_account"),
        "by_org": by("by_org"), "by_model": by("by_model"), "sessions": sessions,
        "limits": limits,
        **kinds_of_call(answers),
        "account_history": sorted(
            (h for m in answers for h in m["data"].get("account_history") or ()),
            key=lambda h: h["since"]),
        "machines": [{"label": m["label"], "machine_pub": m["machine_pub"],
                      "local": m["local"], "reachable": m.get("data") is not None,
                      "error": m.get("error"),
                      "health": (m.get("data") or {}).get("health")} for m in machines],
    }


async def _machines() -> list[dict[str, Any]]:
    """This machine, then every other active roster machine. One that has
    joined no fleet has no key yet, and is alone."""
    from tools.dashboard import fleet_machines
    local, roster, names, _last = await asyncio.to_thread(fleet_machines._context)
    if local is None:
        return [{"machine_pub": "", "local": True, "label": "This machine"}]
    out = [{"machine_pub": local.machine_pub, "local": True,
            "label": fleet_machines._label(local.machine_pub, roster, names)}]
    out += [{"machine_pub": pub, "local": False,
             "label": fleet_machines._label(pub, roster, names)}
            for pub in sorted(roster) if pub != local.machine_pub]
    return out


async def _ask(machine: dict, params: dict[str, Any]) -> dict:
    if machine["local"]:
        from tools.dashboard.dao import dashboard_db

        def read():
            return ledger_read.summarize(dashboard_db.get_conn(), **params)
        return {**machine, "data": await asyncio.to_thread(read)}
    return await _ask_peer(machine, "/api/tokens/local", {**params, "paid_at": json.dumps(params["paid_at"])})


async def _ask_peer(machine: dict, path: str, params: dict[str, Any], body: dict[str, Any] | None = None) -> dict:
    from urllib.parse import urlencode
    query = urlencode({k: v for k, v in params.items() if v is not None})
    try:
        status, data, record = await asyncio.wait_for(remote_api.call_json(
            (remote_api.FLEET, machine["machine_pub"]), *(("GET", path) if body is None else ("POST", path, body)),
            query=query, timeout=PEER_TIMEOUT_S), PEER_TIMEOUT_S + 1)
    except asyncio.TimeoutError:
        return {**machine, "data": None, "error": "timed out"}
    if status != 200 or not isinstance(data, dict):
        error = (record or {}).get("refusal") if status is None else (
            (data or {}).get("error") if isinstance(data, dict) else f"HTTP {status}")
        return {**machine, "data": None, "error": str(error)}
    return {**machine, "data": data}


def _accounts() -> dict[str, dict[str, Any]]:
    """Each account's alias and harness, and its provider's own usage
    reading: weekly used_percent and when it resets."""
    from agents import session_launcher
    from tools.graph import harness_credentials as hv
    out: dict[str, dict[str, Any]] = {}
    for harness in ("claude", "codex"):
        try:
            accounts = hv.list_public(harness)
        except Exception:
            logger.exception("tokens: listing %s accounts failed", harness)
            accounts = []
        for acct in accounts:
            out[acct.id] = {"account": acct.id, "alias": acct.get("alias"), "harness": harness}
        for reading in session_launcher._usage_rows(harness):
            acct_id = reading.get("account_id")
            if acct_id not in out:
                continue
            windows = reading.get("windows") or {}
            weekly = windows.get("long") if isinstance(windows.get("long"), dict) else None
            out[acct_id]["reading"] = {
                "key": f"{harness}:{reading.get('identity_id') or acct_id}",
                "updated_at": reading.get("updated_at"),
                "weekly_used_percent": (weekly or {}).get("used_percent"),
                "weekly_resets_at": (weekly or {}).get("resets_at"),
                "weekly_fell_at": (weekly or {}).get("fell_at"),
                "weekly_fell_to": (weekly or {}).get("fell_to"),
            }
    return out


def _paid_at() -> dict[str, float]:
    from tools.dashboard.billing import accounts as paid
    try:
        return paid.read_at()
    except Exception:  # noqa: BLE001 — the rest of the page still shows
        logger.warning("tokens: the dollar accounts could not be read", exc_info=True)
        return {}


def _paid(recorded: list[dict[str, Any] | None]) -> list[dict[str, Any]]:
    from tools.dashboard.billing import accounts as paid
    try:
        return paid.shown(recorded)
    except Exception:  # noqa: BLE001
        logger.warning("tokens: the dollar accounts could not be read", exc_info=True)
        return []


def _paid_at_of(text: str | None) -> dict[str, float] | None:
    return {str(k): float(v) for k, v in json.loads(text).items()} if text else None


async def get_summary(request: Request) -> JSONResponse:
    """GET /api/tokens/summary?range=&account=&session= -- the fleet's spend."""
    refused = _refuse_unless_operator(request)
    if refused is not None:
        return refused
    window = _window(request)
    if isinstance(window, JSONResponse):
        return window
    since, until, bucket, name = window
    account, session = _filters(request)
    body = await _summary(since, until, bucket, account, session)
    body.update({"range": name, "since": since, "until": until, "bucket": bucket,
                 "account": account, "session": session})
    return JSONResponse(body)


async def _summary(since: float, until: float, bucket: int, account: str | None = None,
                   session: str | None = None) -> dict[str, Any]:
    params = {"paid_at": await asyncio.to_thread(_paid_at), "since": since, "until": until, "bucket": bucket,
              "account": account, "session": session}
    machines = await asyncio.gather(*(_ask(m, params) for m in await _machines()))
    body = merge(list(machines))
    body["paid"] = await asyncio.to_thread(_paid, [(m.get("data") or {}).get("recorded") for m in machines])
    body["accounts"] = await asyncio.to_thread(_accounts)
    return body


async def _running_here(now: float) -> dict[str, Any]:
    here, approved = await asyncio.gather(asyncio.to_thread(running.local, now), running.approved())
    return {**here, "approved": approved}


@remote_api.remote(remote_api.FLEET)
async def get_running_local(request: Request) -> JSONResponse:
    """GET /api/tokens/running/local?at= -- this machine's part of what is
    running, as of the asking machine's clock, so that the hours line up."""
    refused = _refuse_unless_operator(request)
    if refused is not None:
        return refused
    try:
        now = float(request.query_params["at"])
    except (KeyError, ValueError):
        return JSONResponse({"error": "at is a required number"}, status_code=400)
    return JSONResponse(await _running_here(now))


async def get_running(request: Request) -> JSONResponse:
    """GET /api/tokens/running -- what runs now and where, the last and the
    coming hours, what is lined up and what started most today."""
    refused = _refuse_unless_operator(request)
    if refused is not None:
        return refused
    return JSONResponse(await _running(time.time()))


async def _running(now: float) -> dict[str, Any]:
    async def ask(machine: dict) -> dict:
        if machine["local"]:
            try:
                return {**machine, "data": await _running_here(now)}
            except Exception as exc:  # noqa: BLE001 — as a machine that did not answer: the others still show
                logger.exception("tokens: what runs here could not be read")
                return {**machine, "data": None, "error": type(exc).__name__}
        return await _ask_peer(machine, "/api/tokens/running/local", {"at": now})
    return running.merge(list(await asyncio.gather(*(ask(m) for m in await _machines()))), now=now)


def _uses() -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Every use with its limits and stops, and the names of the agent actions
    among them, as their organizations store them."""
    from agents import use_gate
    from tools.graph import ops as graph_ops
    rows, names = use_gate.overview(), {}
    for org in sorted({r["org"] for r in rows}):
        try:
            for m in graph_ops.read_set("dashboard.agent-actions", org=org, peers=[]).members:
                if isinstance(m.payload, dict) and m.payload.get("label"):
                    names.setdefault(m.key, str(m.payload["label"]))
        except Exception:  # noqa: BLE001 — the use then goes by its key
            logger.warning("tokens: the agent actions of an organization could not be read", exc_info=True)
    return rows, names


def _plain(use: str, names: dict[str, str]) -> str:
    """What people read for a kind of work: its action's label, the one we gave
    it, or, for one that has neither yet, its key in plain words."""
    from agents import use_gate
    said = names.get(use) or use_gate.label_for(use)
    return said if said != use else use.rpartition(".")[2].replace("_", " ").replace("-", " ").strip().capitalize() or use


def _week_here(bounds: list[float], readings: dict[str, tuple[float, float]], paid_at: dict[str, float] | None) -> dict[str, Any]:
    from tools.dashboard.dao import dashboard_db
    return week.local(dashboard_db.get_conn(), bounds=bounds, readings=readings, now=time.time(), paid_at=paid_at)


@remote_api.remote(remote_api.FLEET)
async def get_week_local(request: Request) -> JSONResponse:
    """GET /api/tokens/week/local?days=&readings=&paid_at= -- this machine's part of the seven days."""
    refused = _refuse_unless_operator(request)
    if refused is not None:
        return refused
    q = request.query_params
    try:
        bounds = week.bounds_of(q.get("days") or "")
        readings = {str(k): (float(a), float(b)) for k, (a, b) in json.loads(q.get("readings") or "{}").items()}
        paid_at = _paid_at_of(q.get("paid_at"))
    except (ValueError, TypeError, AttributeError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse(await asyncio.to_thread(_week_here, bounds, readings, paid_at))


def _settled(now: float) -> list[tuple[str, str, list[dict[str, Any]]]] | None:
    try:
        return history.settled(history.months_of(datetime.fromtimestamp(now, timezone.utc).date()))
    except Exception:  # noqa: BLE001 — the seven days still show
        logger.exception("tokens: the settled days could not be read")
        return None


def _machine_ids(pubs: set[str]) -> set[str]:
    from tools.dashboard import session_presence
    roster = session_presence._active_roster() or {} if pubs else {}
    return {roster[pub] for pub in pubs if pub in roster}


async def get_screen(request: Request) -> JSONResponse:
    """GET /api/tokens/screen?days= -- the Spend screen's view state. *days*
    are the operator's own eight midnights around the last seven days (week.py,
    running.py, history.py). A part nobody could read is None."""
    refused = _refuse_unless_operator(request)
    if refused is not None:
        return refused
    try:
        bounds = week.bounds_of(request.query_params.get("days") or "")
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    now = time.time()
    accounts, paid_at, (uses, names), machines, what_runs, rows = await asyncio.gather(
        asyncio.to_thread(_accounts), asyncio.to_thread(_paid_at), asyncio.to_thread(_uses), _machines(), _running(now), asyncio.to_thread(_settled, now))
    readings = week.readings_of(accounts, now)

    async def ask(machine: dict) -> dict:
        if not machine["local"]:
            return await _ask_peer(machine, "/api/tokens/week/local", {
                "days": ",".join(f"{b:.0f}" for b in bounds), "readings": json.dumps(readings), "paid_at": json.dumps(paid_at)})
        try:
            return {**machine, "data": await asyncio.to_thread(_week_here, bounds, readings, paid_at)}
        except Exception as exc:  # noqa: BLE001 — as a machine that did not answer: the others still show
            logger.exception("tokens: the seven days here could not be read")
            return {**machine, "data": None, "error": type(exc).__name__}
    asked = await asyncio.gather(*(ask(m) for m in machines))
    answers = [m for m in asked if m.get("data")]
    label_of = lambda use: _plain(use, names)
    silent = await asyncio.to_thread(_machine_ids, {m["machine_pub"] for m in asked if not m.get("data")})
    if silent and rows is None:         # then nobody knows what they did, and no share could be right
        readings = {}
    days = week.build(answers, bounds=bounds, accounts=accounts if readings else {a: {**x, "reading": None} for a, x in accounts.items()}, label_of=label_of,
                      absent=week.settled_work(rows or (), machines=silent, readings=readings),
                      controls=week.controls_of(uses, label_of=label_of, machine=next(m["label"] for m in machines if m["local"])))
    size, known = days.pop("week"), days.pop("sizes")
    results = await asyncio.to_thread(_librarian_results, bounds) if days["local"] else {}
    days["local"] = [{**row, **({"results": results[row["id"]]} if row["id"] in results else {})} for row in days["local"]]
    running_on = {m["label"] for m in what_runs["machines"] if m["reachable"]}
    return JSONResponse({
        "at": now, "machines": [{"label": m["label"], "missing": [part for part, there in (("days", m.get("data")), ("working", m["label"] in running_on)) if not there]} for m in asked],
        "left": week.left(answers, accounts=accounts), "accounts": await asyncio.to_thread(_paid, [(m.get("data") or {}).get("recorded") for m in asked]),
        **days, "working": what_runs["by_kind"],
        "history": None if rows is None else history.build(rows, today=datetime.fromtimestamp(now, timezone.utc).date(), week=size, sizes=known,
                                                          plan_of=lambda account: (accounts.get(account) or {}).get("alias"))})


def _librarian_results(bounds: list[float]) -> dict[str, list[dict[str, int]]]:
    """How often each librarian was right; the page stands without it."""
    from tools.dashboard.plugins.librarians import days
    try:
        return days.results_here(bounds)
    except Exception:  # noqa: BLE001
        logger.warning("tokens: the librarians' results could not be read", exc_info=True)
        return {}


def _plan_here(account: str, begins: float, read_at: float, now: float) -> dict[str, Any]:
    from tools.dashboard.dao import dashboard_db
    return plan.local(dashboard_db.get_conn(), account, begins=begins, read_at=read_at, now=now)


@remote_api.remote(remote_api.FLEET)
async def get_plan_local(request: Request) -> JSONResponse:
    """GET /api/tokens/plan/local?account=&begins=&read_at= -- this machine's part of one plan's page."""
    refused = _refuse_unless_operator(request)
    if refused is not None:
        return refused
    q = request.query_params
    try:
        begins, read_at = float(q["begins"]), float(q["read_at"])
    except (KeyError, ValueError):
        begins = read_at = float("nan")
    if not q.get("account") or not math.isfinite(begins) or not math.isfinite(read_at):
        return JSONResponse({"error": "account, begins and read_at are needed"}, status_code=400)
    return JSONResponse(await asyncio.to_thread(_plan_here, q["account"], begins, read_at, time.time()))


def _work_window(request: Request) -> tuple[str, float, float] | JSONResponse:
    from agents import use_gate
    q = request.query_params
    try:
        since, until = float(q["since"]), float(q["until"])
    except (KeyError, ValueError):
        since = until = float("nan")
    if not use_gate.USE_RE.fullmatch(q.get("use") or "") or not (math.isfinite(since) and math.isfinite(until) and 0 < until - since <= 31 * 86400):
        return JSONResponse({"error": "use, since and until are needed, at most 31 days apart"}, status_code=400)
    return q["use"], since, until


@remote_api.remote(remote_api.FLEET)
async def get_work_local(request: Request) -> JSONResponse:
    """GET /api/tokens/work/local?use=&since=&until=&machine_pub= -- what this machine started of it."""
    refused = _refuse_unless_operator(request)
    if refused is not None:
        return refused
    asked = _work_window(request)
    if isinstance(asked, JSONResponse):
        return asked
    use, since, until = asked
    return JSONResponse(await asyncio.to_thread(
        lambda: work.local(use, since=since, until=until, machine_pub=request.query_params.get("machine_pub") or "")))


async def get_work(request: Request) -> JSONResponse:
    """GET /api/tokens/work?use=&since=&until= -- what a kind of background
    work was busy with in that time (work.py), on every machine."""
    refused = _refuse_unless_operator(request)
    if refused is not None:
        return refused
    asked = _work_window(request)
    if isinstance(asked, JSONResponse):
        return asked
    use, since, until = asked

    async def ask(machine: dict) -> dict:
        window = {"since": since, "until": until, "machine_pub": machine["machine_pub"]}
        if machine["local"]:
            return {**machine, "data": await asyncio.to_thread(lambda: work.local(use, **window))}
        return await _ask_peer(machine, "/api/tokens/work/local", {"use": use, **window})
    asked_all, (uses, _names) = await asyncio.gather(asyncio.gather(*(ask(m) for m in await _machines())), asyncio.to_thread(_uses))
    answers = [m["data"] for m in asked_all if m.get("data")]
    orgs = sorted({u["org"] for u in uses if u["use"] == use} | {t["org"] for a in answers for t in a["things"]})
    return JSONResponse({**await asyncio.to_thread(lambda: work.build(use, answers, orgs=orgs, since=since, until=until)),
                         "missing": [m["label"] for m in asked_all if not m.get("data")]})


async def get_plan(request: Request) -> JSONResponse:
    """GET /api/tokens/plan?account= -- one plan over its last seven days
    (plan.py): how much was used and when, and what used it."""
    refused = _refuse_unless_operator(request)
    if refused is not None:
        return refused
    from tools.dashboard import harness_usage_settings as hus
    account, now = request.query_params.get("account") or "", time.time()
    accounts, (_uses_, names), machines = await asyncio.gather(asyncio.to_thread(_accounts), asyncio.to_thread(_uses), _machines())
    if account not in accounts:
        return JSONResponse({"error": "no such account"}, status_code=404)
    mine = accounts[account]
    begins, _reset = plan.begins_of(mine.get("reading"), now)
    readings = week.readings_of({account: mine}, now)
    read_at = readings.get(account, (begins, begins))[1]

    async def ask(machine: dict) -> dict:
        if not machine["local"]:
            return await _ask_peer(machine, "/api/tokens/plan/local", {"account": account, "begins": begins, "read_at": read_at})
        try:
            return {**machine, "data": await asyncio.to_thread(_plan_here, account, begins, read_at, now)}
        except Exception as exc:  # noqa: BLE001 — as a machine that did not answer
            logger.exception("tokens: a plan's work here could not be read")
            return {**machine, "data": None, "error": type(exc).__name__}
    asked, points = await asyncio.gather(asyncio.gather(*(ask(m) for m in machines)),
                                         asyncio.to_thread(hus.history_of, (mine.get("reading") or {}).get("key") or f"{mine['harness']}:{account}"))
    answers, silent = [m for m in asked if m.get("data")], {m["machine_pub"] for m in asked if not m.get("data")}
    rows = await asyncio.to_thread(_settled, now) if silent and readings else ()
    size = None
    if readings and rows is not None:
        # What a machine that doesn't answer did is in its settled days; without them a percent would hold too little.
        absent = week.settled_work(rows, machines=await asyncio.to_thread(_machine_ids, silent), readings=readings)
        size = week.sizes({account: mine}, {account: absent.get(account, 0.0) + sum(m["data"]["worked"] for m in answers)}).get(account)
    return JSONResponse({"id": account, "name": mine.get("alias"), "harness": mine["harness"],
                         "missing": [m["label"] for m in asked if not m.get("data")],
                         **plan.build(answers, account=mine, points=points, size=size, now=now, label_of=lambda use: _plain(use, names))})


def _hours_here(names: list[str], readings: dict[str, tuple[float, float]], now: float) -> dict[str, Any]:
    from tools.dashboard.dao import dashboard_db
    return hours.local(dashboard_db.get_conn(), names, readings=readings, now=now)


async def _body(request: Request) -> Any:
    try:
        return await request.json()
    except ValueError:
        return None


@remote_api.remote(remote_api.FLEET)
async def post_hours_local(request: Request) -> JSONResponse:
    """POST /api/tokens/hours/local {sessions: [name], readings} -- this machine's part of post_hours."""
    refused = _refuse_unless_operator(request)
    if refused is not None:
        return refused
    body = await _body(request)
    try:
        names = [str(name) for name in body["sessions"]][:hours.MOST_ITEMS * hours.MOST_SESSIONS]
        readings = {str(k): (float(a), float(b)) for k, (a, b) in body["readings"].items()}
    except (KeyError, ValueError, TypeError, AttributeError):
        return JSONResponse({"error": "sessions and readings are needed"}, status_code=400)
    return JSONResponse(await asyncio.to_thread(_hours_here, names, readings, time.time()))


#: The page asks again every few minutes, and more than one page may.
HOURS_KEPT_S = 180
_hours_kept: tuple[float, Any, dict[str, Any]] = (0.0, None, {})


async def post_hours(request: Request) -> JSONResponse:
    """POST /api/tokens/hours {items: {id: [name@machine]}} -- what the sessions
    of each item used in the last twelve hours (hours.py), over all of the
    operator's machines: {from, items: {id: twelve parts}, missing}."""
    global _hours_kept
    refused = _refuse_unless_operator(request)
    if refused is not None:
        return refused
    try:
        items = hours.items_of(await _body(request))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    now = time.time()
    at, of, answer = _hours_kept
    if of == items and 0 <= now - at < HOURS_KEPT_S and answer["from"] == hours.starts(now)[0]:
        return JSONResponse(answer)
    accounts, machines = await asyncio.gather(asyncio.to_thread(_accounts), _machines())
    readings = week.readings_of(accounts, now)

    async def ask(machine: dict) -> dict:
        names = sorted({s[0] for sessions in items.values() for s in sessions if hours.is_on(s, machine)})
        if not machine["local"]:
            return await _ask_peer(machine, "/api/tokens/hours/local", {}, body={"sessions": names, "readings": readings})
        try:
            return {**machine, "data": await asyncio.to_thread(_hours_here, names, readings, now)}
        except Exception as exc:  # noqa: BLE001 — as a machine that did not answer
            logger.exception("tokens: the hours of some sessions here could not be read")
            return {**machine, "data": None, "error": type(exc).__name__}
    asked = await asyncio.gather(*(ask(m) for m in machines))
    answers, silent = [m for m in asked if m.get("data")], {m["machine_pub"] for m in asked if not m.get("data")}
    rows = await asyncio.to_thread(_settled, now) if silent else ()
    absent = week.settled_work(rows or (), machines=await asyncio.to_thread(_machine_ids, silent), readings=readings)
    answer = {"from": hours.starts(now)[0], "items": hours.build(items, answers, accounts=accounts if rows is not None else {}, absent=absent),
              "missing": [m["label"] for m in asked if not m.get("data")]}
    if not silent:
        _hours_kept = (now, items, answer)
    return JSONResponse(answer)


routes: list = [
    Route("/api/tokens/hours", post_hours, methods=["POST"]),
    Route("/api/tokens/hours/local", post_hours_local, methods=["POST"]),
    Route("/api/tokens/plan", get_plan, methods=["GET"]),
    Route("/api/tokens/plan/local", get_plan_local, methods=["GET"]),
    Route("/api/tokens/work", get_work, methods=["GET"]),
    Route("/api/tokens/work/local", get_work_local, methods=["GET"]),
    Route("/api/tokens/screen", get_screen, methods=["GET"]),
    Route("/api/tokens/week/local", get_week_local, methods=["GET"]),
    Route("/api/tokens/running", get_running, methods=["GET"]),
    Route("/api/tokens/running/local", get_running_local, methods=["GET"]),
    Route("/api/tokens/summary", get_summary, methods=["GET"]),
    Route("/api/tokens/local", get_local, methods=["GET"]),
]
