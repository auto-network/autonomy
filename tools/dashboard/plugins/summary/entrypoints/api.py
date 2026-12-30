"""HTTP surface of the ``summary`` plugin.

Session side (bearer identifies the session; no name in the path):
  PUT  /api/summary/overview                 {"markdown": ...}  store a revision (coalesced)
  GET  /api/summary/overview                 the caller's newest revision

Viewer side (served by the machine running the session; ``name@machine``
forwards through the remote API, limited to the caller's organization):
  GET  /api/summary/session/{tmux_name}           newest page in the kit document
  GET  /api/summary/session/{tmux_name}/log       generation log (no inputs/outputs)
  GET  /api/summary/session/{tmux_name}/history   overview revisions
  GET  /api/summary/session/{tmux_name}/generation/{gen}   one full dataset row
  POST /api/summary/session/{tmux_name}/feedback  {"gen", "verdict": up|down, "note"}
  POST /api/summary/session/{tmux_name}/render    {"mode": "keyframe"} force a fresh keyframe
"""
from __future__ import annotations

import asyncio
import functools
import os
import re
import time
from datetime import datetime, timezone

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tools.dashboard import api_auth, remote_api, spoken, store_saves
from tools.dashboard.plugins.summary import asked, librarian
from tools.summaryview import kit

MOCK = bool(os.environ.get("DASHBOARD_MOCK"))


def _err(msg: str, status: int) -> JSONResponse:
    return JSONResponse({"error": msg}, status_code=status)


def _mock_org() -> str:
    """Fixture data belongs to the organization the page shows."""
    from tools.dashboard.plugins.summary import runtime
    return runtime.MOCK_ORGS[0]


async def _holder(rt, has, named) -> str | JSONResponse:
    """The organization that has what the page is about, or its refusal. The
    page names it (``org``); one that is still open in an older version
    doesn't, and is then answered only when it can be only one."""
    return await _found(rt.org_holding, has, str(named or ""))


async def _found(look, *args) -> str | JSONResponse:
    from tools.dashboard.plugins.summary import page_orgs
    try:
        return await asyncio.to_thread(look, *args)
    except LookupError as exc:
        return _not_one(exc, page_orgs)


async def _act(rt, do):
    """Carry out what the operator does, reading strictly all the way: what
    can't be read in between must not pass for "no such card" (they would get
    their words back as refused) nor for "nothing stands there" (it would be
    written over). The result, or 503: the page sends it again by itself."""
    from tools.dashboard.plugins.summary import page_orgs
    from tools.graph import settings_ops

    def strictly():
        with rt.reading_strictly():
            return do()
    try:
        return await asyncio.to_thread(strictly)
    except settings_ops.SettingsSignerRefused:  # it has its own word and sentence (_saved_or_said)
        raise
    except (page_orgs.Unclear, page_orgs.NotKnownHere, page_orgs.Unreadable) as exc:
        return _not_one(exc, page_orgs)
    except Exception as exc:  # noqa: BLE001
        import logging
        logging.getLogger(__name__).warning("summary: what the operator did could not be carried out", exc_info=True)
        return _not_one(page_orgs.Unreadable(str(exc)), page_orgs)


def _not_one(exc: LookupError, page_orgs) -> JSONResponse:
    if isinstance(exc, page_orgs.Unclear):
        return JSONResponse({"status": "unclear", "error": "Two of your organizations have this, and the page didn’t say which one it means. "
                                                           "Reload the page and try again."}, status_code=409)
    if isinstance(exc, page_orgs.NotKnownHere):
        return JSONResponse({"status": "missing", "error": page_orgs.NOT_KNOWN_HERE}, status_code=409)
    if isinstance(exc, page_orgs.Unreadable):
        return JSONResponse({"status": "unreadable", "error": "Your organizations can’t be read right now. Nothing was changed. Try again in a minute."},
                            status_code=503)
    return JSONResponse({"status": "missing", "error": "that is not on the summary page"}, status_code=404)


def _one_org(rt, named) -> str | JSONResponse:
    """The organization the page named, or the only one it shows."""
    shown = rt.shown_orgs()
    org = str(named or "") or (shown[0] if len(shown) == 1 else "")
    if org in shown:
        return org
    return JSONResponse({"status": "unclear", "error": "Which organization? Reload the page and try again."}, status_code=409) if not org else \
        _err("not an organization of the page", 404)


def _not_shown(rt, org: str) -> JSONResponse:
    words, status = rt.why_not(org)
    return _err(words, status)


def _session_org(session: str) -> str:
    """The organization whose store holds this session's overview."""
    if MOCK:
        return _mock_org()
    try:
        from tools.dashboard.dao import dashboard_db
        from tools.dashboard.org_identity import session_org_slug
        slug = session_org_slug(dashboard_db.get_session(session) or {})
    except Exception:  # noqa: BLE001
        slug = ""
    return slug if slug and slug not in ("?", "unknown", "machine") else "personal"


def _caller_session(request: Request) -> tuple[str, str] | JSONResponse:
    """(session, org) of a session caller, from its bearer."""
    if MOCK:
        session = request.query_params.get("session") or ""
        return (session, _mock_org()) if session else _err("mock: ?session= required", 400)
    from tools.dashboard.server import authenticate_session_request
    ident, error = authenticate_session_request(request)
    if error is not None:
        return error
    session, org = ident
    return session, (org or _session_org(session))


def _viewer_guard(request: Request, session: str) -> tuple[str, JSONResponse | None]:
    org = _session_org(session)
    if MOCK:
        return org, None
    refused = api_auth.require_authenticated_api_caller(request)
    if refused is not None:
        return org, refused
    if api_auth.caller_org_scope_hides(request, org):
        return org, _err("not found", 404)
    return org, None


async def put_overview(request: Request) -> JSONResponse:
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    session, org = who
    try:
        body = await request.json()
    except ValueError:
        return _err("body must be JSON", 400)
    markdown = body.get("markdown") if isinstance(body, dict) else None
    if not isinstance(markdown, str):
        return _err("markdown (string) required", 400)
    result = await librarian.service().submit(org, session, markdown)
    status = 400 if result.get("status") == "rejected" else 200
    return JSONResponse({**result, "session": session}, status_code=status)


async def get_own_overview(request: Request) -> JSONResponse:
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    session, org = who
    revs = await asyncio.to_thread(librarian.service().store.revisions, org, session)
    return JSONResponse({"session": session, "overview": revs[-1] if revs else None,
                         "state": librarian.service().state(org, session)})


@remote_api.remote("fleet", "org", session_field="tmux_name", org_scoped=True)
async def get_summary(request: Request) -> JSONResponse:
    session = request.path_params["tmux_name"]
    org, denied = _viewer_guard(request, session)
    if denied:
        return denied
    svc = librarian.service()
    revs, gens = await asyncio.gather(asyncio.to_thread(svc.store.revisions, org, session),
                                      asyncio.to_thread(svc.store.generations, org, session))
    latest = revs[-1] if revs else None
    shown = librarian.latest_ok(gens)
    last = gens[-1] if gens else None
    known = request.query_params.get("known") or ""
    stamp = f"{shown['gen'] if shown else 0}:{latest['rev'] if latest else 0}:{last['gen'] if last else 0}"
    state = svc.state(org, session)
    if latest and (not shown or int(shown.get("overview_rev") or 0) < int(latest["rev"])) and state == "idle":
        state = "behind"
    payload: dict = {"session": session, "stamp": stamp, "state": state,
                     "sandbox": kit.IFRAME_SANDBOX, "kit_version": kit.kit_version()}
    if known and known == stamp:
        return JSONResponse({**payload, "unchanged": True})
    payload["overview"] = ({k: latest.get(k) for k in ("rev", "at", "sha", "markdown")} if latest else None)
    payload["render"] = librarian.generation_meta(shown) if shown else None
    payload["last"] = librarian.generation_meta(last) if last else None
    payload["doc"] = kit.document((shown.get("output") or {}).get("html") or "") if shown else None
    return JSONResponse(payload)


@remote_api.remote("fleet", "org", session_field="tmux_name", org_scoped=True)
async def get_log(request: Request) -> JSONResponse:
    session = request.path_params["tmux_name"]
    org, denied = _viewer_guard(request, session)
    if denied:
        return denied
    gens = await asyncio.to_thread(librarian.service().store.generations, org, session)
    rows = [librarian.generation_meta(g) for g in gens][-librarian.LOG_LIMIT:]
    totals = {"generations": len(gens),
              "keyframes": sum(1 for g in gens if g.get("mode") == "keyframe"),
              "deltas": sum(1 for g in gens if g.get("mode") == "delta"),
              "escalations": sum(1 for g in gens if g.get("outcome") == "escalated"),
              "cost_usd": round(sum(float(g.get("cost_usd") or 0) for g in gens), 6)}
    return JSONResponse({"session": session, "generations": list(reversed(rows)), "totals": totals})


@remote_api.remote("fleet", "org", session_field="tmux_name", org_scoped=True)
async def get_history(request: Request) -> JSONResponse:
    session = request.path_params["tmux_name"]
    org, denied = _viewer_guard(request, session)
    if denied:
        return denied
    revs = await asyncio.to_thread(librarian.service().store.revisions, org, session)
    return JSONResponse({"session": session, "revisions": list(reversed(revs))[:100]})


@remote_api.remote("fleet", "org", session_field="tmux_name", org_scoped=True)
async def get_generation(request: Request) -> JSONResponse:
    session = request.path_params["tmux_name"]
    org, denied = _viewer_guard(request, session)
    if denied:
        return denied
    try:
        gen = int(request.path_params["gen"])
    except ValueError:
        return _err("gen must be a number", 400)
    gens = await asyncio.to_thread(librarian.service().store.generations, org, session)
    row = next((g for g in gens if int(g.get("gen") or 0) == gen), None)
    return JSONResponse(row) if row else _err("not found", 404)


@remote_api.remote("fleet", "org", session_field="tmux_name", org_scoped=True)
async def post_feedback(request: Request) -> JSONResponse:
    session = request.path_params["tmux_name"]
    org, denied = _viewer_guard(request, session)
    if denied:
        return denied
    try:
        body = await request.json()
        gen = int(body.get("gen"))
    except (ValueError, TypeError, AttributeError):
        return _err("gen required", 400)
    verdict = body.get("verdict")
    if verdict not in ("up", "down"):
        return _err("verdict must be up or down", 400)
    note = str(body.get("note") or "")[:1000]
    svc = librarian.service()

    def apply() -> dict | None:
        gens = svc.store.generations(org, session)
        row = next((g for g in gens if int(g.get("gen") or 0) == gen), None)
        if row is None:
            return None
        principal = api_auth.principal_from_request(request)
        entry = {"verdict": verdict, "note": note,
                 "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                 "by": principal.persona_id or principal.subject or "operator"}
        row["feedback"] = (list(row.get("feedback") or []) + [entry])[-20:]
        svc.store.write_generation(org, session, row)
        return entry

    entry = await asyncio.to_thread(apply)
    return JSONResponse({"ok": True, "feedback": entry}) if entry else _err("not found", 404)


@remote_api.remote("fleet", "org", session_field="tmux_name", org_scoped=True)
async def post_render(request: Request) -> JSONResponse:
    session = request.path_params["tmux_name"]
    org, denied = _viewer_guard(request, session)
    if denied:
        return denied
    librarian.service().notify(org, session, force_mode="keyframe")
    return JSONResponse({"ok": True, "state": librarian.service().state(org, session)})


# --------------------------------------------------------------------------
# Asks (session side) and the summary page (operator side)

def _asks():
    from tools.dashboard.plugins.summary import runtime
    runtime.bind_loop(asyncio.get_running_loop())
    return runtime


def _asks_runtime():
    from tools.dashboard.plugins.summary import runtime
    return runtime


def _session_label(session: str) -> str:
    if MOCK:
        return session
    try:
        from tools.dashboard.dao import dashboard_db
        return str((dashboard_db.get_session(session) or {}).get("label") or "")
    except Exception:  # noqa: BLE001
        return ""


async def post_ask(request: Request) -> JSONResponse:
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    session, org = who
    try:
        body = await request.json()
    except ValueError:
        return _err("body must be JSON", 400)
    if not isinstance(body, dict):
        return _err("body must be an object", 400)
    rt = _asks()
    if org not in rt.shown_orgs():
        return _not_shown(rt, org)
    ref = f"{session}@{rt.machine_label()}"
    if problem := await asyncio.to_thread(rt.link_trouble, org, body.get("link")):
        return _err(problem, 400)
    out = await asyncio.to_thread(rt.ask_service().submit, org, session, ref, _session_label(session), body,
                                  subject=librarian.subject(session))
    if out.get("status") == "review":
        _kick()
    return JSONResponse(out, status_code=400 if out.get("status") == "rejected" else 200)


CHECK_WAIT_S = 45


async def post_ask_check(request: Request) -> JSONResponse:
    """The librarian's reading of a question that gets no card. The caller
    alone gets it; nothing is stored."""
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    _session, org = who
    try:
        body = await request.json()
    except ValueError:
        return _err("body must be JSON", 400)
    if not isinstance(body, dict):
        return _err("body must be an object", 400)
    rt = _asks()
    if org not in rt.shown_orgs():
        return _not_shown(rt, org)
    try:
        out = await asyncio.wait_for(asyncio.to_thread(rt.ask_service().check, org, body), CHECK_WAIT_S)
    except asyncio.TimeoutError:
        out = {"status": "away", "notes": [f"the librarian did not answer within {CHECK_WAIT_S} seconds"]}
    return JSONResponse(out)


def _own_rows_for(rt, org: str, session: str) -> list[tuple[str, dict]]:
    """The caller's asks: the ones it asked and still holds, and the ones it
    carries on for another session (those keep that session's key)."""
    return rt.ask_service().of_session(org, librarian.subject(session), session)


def _own_key(rt, org: str, session: str, ask_id: str) -> str:
    """The key of the caller's ask *ask_id*: its own, else one it carries on
    (``<session that asked it>:<id>``, or the id alone). Never one that another
    session has taken over from it."""
    from tools.dashboard.plugins.summary import asks
    rows = _own_rows_for(rt, org, session)
    for match in (lambda k, r: asks.id_for(r) == ask_id, lambda k, r: r["ask_id"] == ask_id):
        found = next((k for k, r in rows if match(k, r)), None)
        if found:
            return found
    return ""


async def get_my_asks(request: Request) -> JSONResponse:
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    session, org = who
    rt = _asks()
    rows = await asyncio.to_thread(_own_rows_for, rt, org, session)
    keep = ("ask_id", "state", "ask", "returns", "review", "answer", "updated_at")
    from tools.dashboard.plugins.summary import asks
    now = time.time()
    return JSONResponse({"session": session, "asks": [{**{k: r.get(k) for k in keep}, "ask_id": asks.id_for(r), "gone": asks.told_gone(r, now)}
                                                      for _, r in rows]})


async def post_keep(request: Request) -> JSONResponse:
    """The session still needs the answer to its question, and says for what."""
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    session, org = who
    try:
        reason = (await request.json()).get("reason")
    except Exception:  # noqa: BLE001
        return _err("bad request", 400)
    from tools.dashboard.plugins.summary import recheck
    rt = _asks()
    key = await asyncio.to_thread(_own_key, rt, org, session, request.path_params["ask_id"])
    out = await asyncio.to_thread(recheck.keep, rt.ask_service(), org, key, reason)
    return JSONResponse(out, status_code=400 if out["status"] == "rejected" else 200)


async def post_withdraw(request: Request) -> JSONResponse:
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    session, org = who
    rt = _asks()
    key = await asyncio.to_thread(_own_key, rt, org, session, request.path_params["ask_id"])
    return JSONResponse(await asyncio.to_thread(rt.ask_service().withdraw, org, key))


async def post_adopt(request: Request) -> JSONResponse:
    """The calling session carries on another session's work: its questions, the
    operator's answers and messages (successor.py). Only when that session has
    ended, or named the caller (`graph ask handover NEW` from the old one)."""
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    session, org = who
    try:
        old = str((await request.json()).get("from") or "").strip()
    except (ValueError, AttributeError):
        old = ""
    if not old or old.split("@", 1)[0] == session:
        return _err("from (the session being succeeded) required", 400)
    rt = _asks()
    if org not in rt.shown_orgs():
        return _err("not an organization of the page", 404)
    out = await rt.take_over(org, old, session)
    if out.get("status") == "ok":
        me = f"{session}@{rt.machine_label()}"
        out["messages"] = await asyncio.to_thread(rt.message_service().unanswered, org, me, out.get("ref") or me)
        _kick()
    return JSONResponse(out, status_code={"ok": 200, "away": 503}.get(out.get("status"), 403))


async def post_handover(request: Request) -> JSONResponse:
    """The calling session names the one that will carry on its work."""
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    session, org = who
    try:
        to = str((await request.json()).get("to") or "").strip().split("@", 1)[0]
    except (ValueError, AttributeError):
        to = ""
    if not to or to == session:
        return _err("to (the successor session) required", 400)
    rt = _asks()
    if org not in rt.shown_orgs():
        return _err("not an organization of the page", 404)
    out = await asyncio.to_thread(rt.succession().name, org, session, to)
    return JSONResponse(out, status_code=200 if out["status"] == "ok" else 403)


# FLEET only: the operator's machine a successor runs on asks for what a session of this one held.
@remote_api.remote(remote_api.FLEET)
async def post_succeed(request: Request) -> JSONResponse:
    principal = api_auth.principal_from_request(request)
    if not MOCK and principal.kind is not api_auth.ApiPrincipalKind.REMOTE_MACHINE:
        return _err("operator authority required", 403)
    rt = _asks()
    try:
        body = await request.json()
        org, old, to, tag = (str(body[k]) for k in ("org", "from", "to", "tag"))
    except (ValueError, KeyError, TypeError):
        return _err("org, from, to and tag required", 400)
    if org not in rt.shown_orgs() or not all((old, to, tag)):
        return _err("org, from, to and tag required", 400)
    out = await asyncio.to_thread(rt.succession().take, org, old, to, tag)
    return JSONResponse(out, status_code=200 if out["status"] == "ok" else 403)


def _operator_guard(request: Request) -> JSONResponse | None:
    """The summary page acts as the operator: answers are delivered as the
    operator's words. So only the operator's signed-in browser may use it,
    exactly as Central's decision route allows (attention_routes._operator_guard).
    A session bearer, even one in the same organization, is refused."""
    if MOCK:
        return None
    principal = api_auth.principal_from_request(request)
    if principal.kind is api_auth.ApiPrincipalKind.OPERATOR_COOKIE:
        return None
    if principal.kind is api_auth.ApiPrincipalKind.COMPATIBILITY:
        return _err("authentication required", 401)
    return _err("operator authority required", 403)


async def get_state(request: Request) -> JSONResponse:
    denied = _operator_guard(request)
    if denied:
        return denied
    rt = _asks()
    sel = {"org": request.query_params.get("org"), "topic": request.query_params.get("topic")}
    state = await asyncio.to_thread(rt.build_state, sel)
    return JSONResponse(state if request.query_params.get("comments") == "1" else rt.without_comments(state))


def _number(body: dict) -> str | JSONResponse:
    """The number their page gave this (answers.number), or the refusal of one that is none."""
    from tools.dashboard.plugins.summary import answers
    try:
        return answers.number(body)
    except answers.BadNumber as exc:
        return _err(str(exc), 400)


async def post_answer(request: Request) -> JSONResponse:
    denied = _operator_guard(request)
    if denied:
        return denied
    try:
        body = await request.json()
    except ValueError:
        return _err("body must be JSON", 400)
    key, option = str(body.get("ask") or ""), str(body.get("option") or "")
    if ":" not in key or not option:
        return _err("ask and option required", 400)
    n = _number(body)
    if isinstance(n, JSONResponse):
        return n
    from tools.dashboard.plugins.summary import answers, attached, messages
    try:
        files = attached.clean(body.get("files"))
    except ValueError as exc:
        return _err(str(exc), 400)
    instead = body.get("instead")               # which answer they edited: {only: its number} or {at: its time}
    if instead is not None:
        instead = {k: str(instead.get(k) or "") for k in ("only", "at")} if isinstance(instead, dict) else {}
        if not any(instead.values()):
            return _err("instead names the answer it replaces: only or at; nothing was done", 400)
    rt = _asks()
    principal = api_auth.principal_from_request(request)
    by = principal.persona_id or principal.subject or "operator"
    org = await _found(rt.card_org, key, n, str(body.get("org") or ""))
    if isinstance(org, JSONResponse):
        return org
    page = _page_seen(body) if rt.pages_shown() else None
    if page:                                    # yes to a page: its words are the ones that are stored here, never what a page says
        from tools.dashboard.plugins.summary import page_words

        def agreed() -> dict:
            try:
                return rt.page_words().agreed(org, key, page["n"], page["revision"])
            except page_words.Refused as exc:
                return {"error": str(exc)}
        page = await _act(rt, agreed)
        if isinstance(page, JSONResponse):
            return page
        if "error" in page:
            return JSONResponse({"status": "changed", **page})
    out = await _act(rt, lambda: rt.ask_service().answer(org, key, option, str(body.get("text") or ""), by, str(body.get("asked") or ""), files,
                                                         n=n, waited=body.get("waited") is True, instead=instead, page=page))
    if isinstance(out, JSONResponse):
        return out
    if out.get("status") == "working":          # its session has begun: what they wrote goes to it as a message, under the same number
        text = str(body.get("text") or "")
        said = text if option == answers.OWN_WORDS else f"My answer is now: {text}" if text else ""
        new = [f for f in files if attached.places([f])[0] not in out["has"]] if said.strip() else files       # it has the others already
        sent = await _act(rt, lambda: rt.message_service().send(
            org, to=out["to"], text=said, place=messages.place_of({"ask": key, "about": out["ask"]}), by=by,
            machine_tag=librarian.machine_tag(), files=new, n=n))
        if isinstance(sent, JSONResponse):
            return sent
        return JSONResponse({**sent, "status": "message" if sent["status"] == "sent" else sent["status"], "answer": out["answer"]},
                            status_code=400 if sent["status"] == "rejected" else 200)
    _tell(rt, org, key, out)
    status = 404 if out.get("status") == "missing" else 400 if out.get("status") == "rejected" else 200
    return JSONResponse(out, status_code=status)


_TELLING: set[asyncio.Task] = set()


def _tell(rt, org: str, key: str, out: dict) -> None:
    """What the operator did belongs to a card of another machine: tell it now,
    without keeping the page waiting."""
    op = out.pop("op", None)
    if op:
        task = asyncio.create_task(rt.tell_owner(org, key, op))
        _TELLING.add(task)
        task.add_done_callback(_TELLING.discard)


# FLEET only: another of the operator's machines passing on what they did.
@remote_api.remote(remote_api.FLEET)
async def post_answer_arrived(request: Request) -> JSONResponse:
    """The operator's row for a card this machine owns, ahead of its sync."""
    principal = api_auth.principal_from_request(request)
    if not MOCK and principal.kind is not api_auth.ApiPrincipalKind.REMOTE_MACHINE:
        return _err("operator authority required", 403)
    from tools.dashboard.plugins.summary.entrypoints.schemas import AskAnswerV1
    from tools.graph.schemas.registry import SchemaValidationError
    rt = _asks()
    try:
        body = await request.json()
        org, key, op = str(body["org"]), str(body["ask"]), dict(body["op"])
        rt.validate_row(AskAnswerV1, op)
    except (ValueError, KeyError, TypeError, SchemaValidationError):
        return _err("org, ask and op required", 400)
    if org not in rt.shown_orgs():
        return _err("not an organization of the page", 404)
    done = await asyncio.to_thread(rt.ask_service().apply, org, key, op)
    return JSONResponse({"ok": True, "delivered": done})


async def post_message(request: Request) -> JSONResponse:
    denied = _operator_guard(request)
    if denied:
        return denied
    try:
        body = await request.json()
    except ValueError:
        return _err("body must be JSON", 400)
    body = body if isinstance(body, dict) else {}
    to = body.get("to") if isinstance(body.get("to"), dict) else {}
    ref, text = str(to.get("ref") or ""), str(body.get("text") or "")
    from tools.dashboard.plugins.summary import attached, messages
    try:
        files = attached.clean(body.get("files"))
    except ValueError as exc:
        return _err(str(exc), 400)
    if body.get("auto") is True and (text.strip() or files):
        return await _to_auto(request, body, text, files)
    if body.get("line") and (text.strip() or files):
        return await _line_call(request, body, "say", text, files)
    if not (ref or body.get("overview") is True) or not (text.strip() or files):
        return _err("to.ref and text required", 400)
    rt, n = _asks(), _number(body)
    if isinstance(n, JSONResponse):
        return n
    from tools.dashboard.plugins.summary import page_orgs

    async def before(org: str = "") -> JSONResponse | None:
        """Sent already, whatever has become of its session since: in *org*, or wherever it went."""
        again = await _act(rt, lambda: (rt.message_service().sent(org, n, text) if org else rt.sent_before(n, text, str(body.get("org") or ""))) if n else None)
        return again if again is None or isinstance(again, JSONResponse) else JSONResponse(again, status_code=400 if again["status"] == "rejected" else 200)
    if body.get("overview") is True:                # who answers here is this dashboard's to say, never the page's
        org = _one_org(rt, body.get("org"))
        if isinstance(org, JSONResponse):
            return org
        chosen = body["to"] if isinstance(body.get("to"), str) else ""      # {ref}, as every page sends it, says nothing here
        if body.get("everybody") is True or chosen:     # a comment that looks for its one, or for the one they chose
            return await _comment(rt, request, org, text, files, n, "" if body.get("everybody") is True else chosen)
        again = await before(org)
        if again:
            return again
        ref = await _act(rt, lambda: rt.who_answers(org))
        if isinstance(ref, JSONResponse):
            return ref
        if ref and await asyncio.to_thread(rt.session_state, ref) == "ended":       # never on to somebody else in silence
            return _err("the session that answers here has ended; nothing was sent", 409)
        writable = {ref: org} if ref else {}
    else:
        named = str(body.get("org") or "")

        def writable_now() -> tuple[dict, str, list[dict]]:
            """(who can be written to, *ref* or who follows it, the organizations they are in)"""
            orgs = [o for o in rt.build_state(None)["orgs"] if not named or o["id"] in (named, "")]
            to_them = rt.writable_sessions({"orgs": orgs})
            if ref in to_them:
                return to_them, ref, orgs
            # a page opened before a handover still names the old session
            now = [(o, rt.succession().follow(o, ref)) for o in rt.shown_orgs()]
            return to_them, next((r for o, r in now if to_them.get(r) == o), ref), orgs
        # As the page is drawn: a part of it that can't be read holds up no message to a session that is there.
        try:
            writable, found, _orgs = await asyncio.to_thread(writable_now)
        except Exception:  # noqa: BLE001 — with one organization its trouble is the page's; the second look says what it is
            writable, found = {}, ref
        if found not in writable:                   # not there, or can't it be told? Only now does every part count
            got = await _act(rt, writable_now)
            if isinstance(got, JSONResponse):
                return got
            writable, found, orgs = got
            if found not in writable:
                again = await before()              # its session is on the page no more
                if again:
                    return again
                if any(o.get("trouble") == "unreadable" for o in orgs):
                    return _not_one(page_orgs.Unreadable(ref), page_orgs)
        ref = found
    org = writable.get(ref)
    if org == rt.SEVERAL:
        return _not_one(page_orgs.Unclear(ref), page_orgs)
    if not org:
        return _err("that session is not on the summary page", 404)
    principal = api_auth.principal_from_request(request)
    out = await _act(rt, lambda: rt.message_service().send(
        org, to=ref, text=text, place=_with_page(rt, org, messages.place_of(body), _page_seen(body)),
        by=principal.persona_id or principal.subject or "operator", machine_tag=librarian.machine_tag(),
        showing=messages.showing_of(body), files=files, n=n))
    if isinstance(out, JSONResponse):
        return out
    return JSONResponse(out, status_code=400 if out["status"] == "rejected" else 200)


def _with_page(rt, org: str, place: dict, seen: dict | None) -> dict:
    """*place*, with the line of the card's page they meant and what it said then."""
    if not seen or place["kind"] != "card" or not rt.pages_shown():
        return place
    from tools.dashboard.plugins.summary import page_words
    row, back = rt.page_words().store.get(org, place["ref"]), rt.page_words().backs.get(org, place["ref"])
    if not row or row["revision"] != seen["revision"]:
        return place
    said = (page_words.as_seen(row, back, seen["n"]) or page_words.words(row, back)).get(seen["place"])
    return {**place, "page": {"n": seen["n"], **({"place": seen["place"], "words": said} if said is not None else {})}}


async def _to_auto(request: Request, body: dict, text: str, files: list[dict]) -> JSONResponse:
    """What they write under Auto's page goes to that session. Who it is says
    their own setting, never the page (auto.py)."""
    from tools.dashboard.plugins.summary import auto, messages  # noqa: F401
    rt, n = _asks(), _number(body)
    if isinstance(n, JSONResponse):
        return n

    def send() -> dict:
        them = auto.who()
        if not them:
            return {"status": "missing"}
        to = rt.succession().follow(them["org"], them["session"])
        if not rt.message_service().sent(them["org"], n, text) and rt.session_state(to) == "ended":
            return {"status": "ended"}
        principal = api_auth.principal_from_request(request)
        return rt.message_service().send(them["org"], to=to, text=text, place=dict(auto.PLACE), files=files, n=n,
                                         by=principal.persona_id or principal.subject or "operator", machine_tag=librarian.machine_tag())
    out = await _act(rt, send)
    if isinstance(out, JSONResponse):
        return out
    if out["status"] in ("missing", "ended"):
        return _err({"missing": "Auto isn't on this page any more; nothing was sent", "ended": "Auto's session has ended; nothing was sent"}[out["status"]],
                    {"missing": 404, "ended": 409}[out["status"]])
    return JSONResponse(out, status_code=400 if out["status"] == "rejected" else 200)


async def post_begin(request: Request) -> JSONResponse:
    """The last button of the set-up: Auto starts, once. 409 with why, in words, when it can't."""
    denied = _operator_guard(request)
    if denied:
        return denied
    from tools.dashboard.plugins.summary import quiet
    try:
        return JSONResponse(await _asks().begin_auto())
    except quiet.CantStart as exc:
        return JSONResponse({"status": "cannot", "error": str(exc)}, status_code=409)


async def _comment(rt, request: Request, org: str, text: str, files: list[dict], n: str, to: str) -> JSONResponse:
    principal = api_auth.principal_from_request(request)
    out = await _act(rt, lambda: rt.comment_service().send(
        org, text=text, by=principal.persona_id or principal.subject or "operator", machine_tag=librarian.machine_tag(), files=files, n=n, to=to))
    if isinstance(out, JSONResponse):
        return out
    if out["status"] == "nobody" and await asyncio.to_thread(rt.onboarding, org):      # Auto isn't there yet: it gets them when it is
        from tools.dashboard.plugins.summary import quiet
        try:
            out = await rt.start_with(org, text, principal.persona_id or principal.subject or "operator", n, files)
        except quiet.CantStart as exc:
            return JSONResponse({"status": "cannot", "error": str(exc)}, status_code=409)
    if out["status"] == "sent":
        line = next((x for x in await asyncio.to_thread(rt.page_comments, org) if x["id"] == f"msg:{out['key']}"), None)
        return JSONResponse({**out, "comment": line})
    return JSONResponse(out, status_code=400 if out["status"] == "rejected" else 409)


async def post_comment_cancel(request: Request) -> JSONResponse:
    """The operator takes a comment back that nobody has taken yet. The machine
    it was written on decides, so that it can't be taken and cancelled at once."""
    denied = _operator_guard(request)
    if denied:
        return denied
    try:
        body = await request.json()
        key, named = str(body.get("id") or ""), body.get("org")
    except (ValueError, AttributeError):
        key, named = "", ""
    rt = _asks()
    if not key.startswith("msg:"):
        return _err("no such comment", 404)
    org = await _holder(rt, lambda o: (rt.message_service().message(o, key[4:]) or {}).get("comment"), named)
    if isinstance(org, JSONResponse):
        return org
    out = await _act(rt, lambda: rt.decide_comment(org, key[4:], "cancel"))
    if isinstance(out, JSONResponse):
        return out
    if out["status"] == "taken":
        out = {"status": "taken", "comment": next((x for x in await asyncio.to_thread(rt.page_comments, org) if x["id"] == key), None)}
    return JSONResponse(out, status_code={"taken_back": 200, "taken": 409, "undecided": 503}.get(out["status"], 404))


# FLEET only: the machine a session or the page is on asks the one that decides.
@remote_api.remote(remote_api.FLEET)
async def post_comment_decide(request: Request) -> JSONResponse:
    """Who has a comment, decided where it was written (comments.py). *ref* was
    told by the other machine from its session's own token."""
    principal = api_auth.principal_from_request(request)
    if not MOCK and principal.kind is not api_auth.ApiPrincipalKind.REMOTE_MACHINE:
        return _err("operator authority required", 403)
    rt = _asks()
    try:
        body = await request.json()
        org, key, what, ref = (str(body[k]) for k in ("org", "key", "what", "ref"))
    except (ValueError, KeyError, TypeError):
        return _err("org, key, what and ref required", 400)
    if org not in rt.shown_orgs() or f"@{librarian.machine_tag()}:" not in key:
        return _err("not decided here", 404)
    return JSONResponse(await asyncio.to_thread(rt.comment_service().decide, org, key, what, ref))


async def get_comment_file(request: Request) -> JSONResponse:
    """A photo or file on a comment, for a session it is offered to while it
    looks for its one, and for the one that has it. Opening it takes nothing."""
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    session, org = who
    rt, none = _asks(), _err("no such file for you", 404)
    if org not in rt.shown_orgs():
        return none
    key = await asyncio.to_thread(rt.message_service().comment, org, request.path_params["message_id"])
    out = await asyncio.to_thread(rt.decide_comment, org, key, "look", f"{session}@{rt.machine_label()}") if key else {}
    if out.get("status") == "undecided":
        return _err("this can't be decided right now; try again in a minute", 503)
    i, files = request.path_params["number"], out.get("files") or []
    if out.get("status") != "ok" or i >= len(files):
        return none
    from starlette.responses import RedirectResponse
    from tools.dashboard.plugins.summary import attached
    return RedirectResponse(attached.url(files[i]), status_code=302)


async def _take_comment(rt, org: str, key: str, ref: str, text: str) -> JSONResponse:
    """`graph ask reply` to a comment that looks for its one: the first has it,
    and only then its sentence is stored."""
    out = await asyncio.to_thread(rt.decide_comment, org, key, "take", ref)
    if out["status"] == "taken":
        return JSONResponse({"status": "taken", "error": f"{await asyncio.to_thread(rt.session_name, out['by']) or 'Another session'} has it already. "
                                                         "Nothing was sent, and there is nothing for you to do."}, status_code=409)
    if out["status"] == "cancelled":
        return JSONResponse({"status": "cancelled", "error": "The operator took this comment back. Nothing was sent, and there is nothing for you to do."},
                            status_code=409)
    if out["status"] == "undecided":
        return JSONResponse({"status": "undecided", "error": "Whether it is yours can't be decided right now. Nothing was sent. Begin nothing, and try "
                                                             "again in a minute."}, status_code=503)
    if out["status"] != "yours":
        from tools.dashboard.plugins.summary import messages
        return JSONResponse(dict(messages.MISSING), status_code=404)
    svc, row = rt.message_service(), out["row"]
    await asyncio.to_thread(svc.handed, org, key, row)
    said = await asyncio.to_thread(svc.reply, org, key.rpartition(":")[2], ref, text, (key, row))
    if said["status"] == "ok":
        from tools.dashboard.plugins.summary import attached
        said["note"] = "It is yours, and your reply is on their page, under their comment." + attached.lines(row.get("files"))
    elif said["status"] == "returned":
        said["notes"] = [*said["notes"], "The comment is yours all the same; say it again in other words."]
    return JSONResponse(said, status_code={"rejected": 400}.get(said["status"], 200))


async def post_message_dismiss(request: Request) -> JSONResponse:
    """The operator puts away what stood under a card: {id, at, with: {id: at} of what else their page had there, each as it knew it}."""
    return await _messages_away(request, back=False)


async def post_message_put_back(request: Request) -> JSONResponse:
    """Undo of that, with the same words."""
    return await _messages_away(request, back=True)


async def _messages_away(request: Request, back: bool) -> JSONResponse:
    denied = _operator_guard(request)
    if denied:
        return denied
    try:
        body = await request.json()
        key, named, at = str(body.get("id") or ""), body.get("org"), str(body.get("at") or "")
        had = {k[4:]: str(v) for k, v in list(dict(body.get("with") or {}).items())[:200] if k.startswith("msg:")}
    except (ValueError, AttributeError, TypeError):
        body, key, named, at, had = {}, "", "", "", {}
    rt = _asks()
    if not key.startswith("msg:"):
        return _err("no such message", 404)
    n = _number(body)
    if isinstance(n, JSONResponse):
        return n
    org = await _holder(rt, lambda o: rt.message_service().message(o, key[4:]), named)
    if isinstance(org, JSONResponse):
        return org
    had = {key[4:]: at, **had}
    done = await _act(rt, lambda: rt.put_messages_back(list(had), n) if back else rt.put_messages_away(org, had, n) if at else
                      rt.put_message_away(org, key[4:], n))
    if isinstance(done, JSONResponse):
        return done
    from tools.dashboard.plugins.summary import asks
    return JSONResponse({"status": "put_back"} if back else {"ok": True, "undo_s": asks.UNDO_S})


async def _session_body(request: Request):
    """(session, organization, body) of a session's own call, or its refusal."""
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    try:
        body = await request.json()
    except ValueError:
        return _err("body must be JSON", 400)
    if who[1] not in _asks().shown_orgs():
        return _not_shown(_asks(), who[1])
    return (*who, body if isinstance(body, dict) else {})


def _links(body: dict) -> dict:
    return {**{k: str(body.get(k) or "") for k in ("bead", "waits_for", "declined", "said_at", "same_as", "result", "no_longer")},
            **{k: body.get(k) is True for k in ("begun", "instead", "no_task")}, "commits": body["commits"][:asked.COMMITS_MAX] if isinstance(body.get("commits"), list) else []}


async def post_took(request: Request) -> JSONResponse:
    """The calling session names something the operator asked for (`graph ask
    took`). *session*: who will do it, one its organization sees running. It
    is written into the record and nothing reaches that session."""
    got = await _session_body(request)
    if isinstance(got, JSONResponse):
        return got
    session, org, body = got
    rt = _asks()
    out = await asyncio.to_thread(lambda: rt.asked_service().take(
        org, f"{session}@{rt.machine_label()}", librarian.machine_tag(), line=str(body.get("line") or ""), words=str(body.get("words") or ""),
        message=str(body.get("message") or ""), holder=str(body.get("session") or ""), **_links(body)))
    return JSONResponse(out, status_code={"missing": 404, "rejected": 400}.get(out["status"], 200))


async def post_took_more(request: Request) -> JSONResponse:
    """The session that does it, or the one that named it, says more, or
    gives it to another *session* its organization sees running."""
    got = await _session_body(request)
    if isinstance(got, JSONResponse):
        return got
    caller, org, body = got
    rt = _asks()
    out = await asyncio.to_thread(lambda: rt.asked_service().update(
        org, f"{caller}@{rt.machine_label()}", request.path_params["request_id"], line=str(body.get("line") or ""),
        holder=str(body.get("session") or ""), **_links(body)))
    return JSONResponse(out, status_code={"missing": 404, "rejected": 400}.get(out["status"], 200))


async def get_took(request: Request) -> JSONResponse:
    """What the calling session has taken, and where each stands."""
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    session, org = who
    rt = _asks()
    if org not in rt.shown_orgs():
        return _not_shown(rt, org)
    ref = f"{session}@{rt.machine_label()}".lower()
    items = await asyncio.to_thread(rt.asked_service().view, org)
    return JSONResponse({"requests": [{**{k: v[k] for k in ("id", "line", "words", "state", "at", "bare")}, "stands": "The operator dismissed this" if v["over"] == "you" else asked.says(v)}
                                      for v in items if ref in (v["ref"].lower(), v["named_by"].lower())]})


async def post_checked(request: Request) -> JSONResponse:
    """The calling session has looked a request up for the operator (`graph ask
    checked`, lines.py). Only one they asked to, and it can't hand the line on."""
    got = await _session_body(request)
    if isinstance(got, JSONResponse):
        return got
    caller, org, body = got
    from tools.dashboard.plugins.summary import lines
    rt = _asks()
    out = await asyncio.to_thread(lambda: lines.answer(
        rt.asked_service(), rt.message_service(), org, f"{caller}@{rt.machine_label()}", request.path_params["request_id"], str(body.get("text") or ""),
        still=body.get("still") is True, line=str(body.get("line") or ""), **_links(body)))
    return JSONResponse(out, status_code={"missing": 404, "rejected": 400}.get(out["status"], 200))


async def _line_call(request: Request, body: dict, what: str, text: str = "", files: list | None = None) -> JSONResponse:
    """What the operator does with one line of "You asked for" (lines.py):
    ``say``, ``check``, ``dismiss`` or ``undo``. Who gets it is worked out here, never taken from the page."""
    from tools.dashboard.plugins.summary import lines
    rid, topic = str(body.get("line") or ""), str(body.get("topic") or "")[:60]
    n = _number(body)
    if isinstance(n, JSONResponse):
        return n
    if not re.fullmatch(r"[0-9a-f]{8}", rid):
        return _err("line required", 400)
    rt = _asks()
    org = await _found(rt.line_org, rid, str(body.get("org") or ""))
    if isinstance(org, JSONResponse):
        return org
    principal = api_auth.principal_from_request(request)
    who = {"by": principal.persona_id or principal.subject or "operator", "machine_tag": librarian.machine_tag(), "n": n}

    def do() -> dict:
        v, mail = rt.asked_service().one(org, rid), rt.message_service()
        if what == "undo":
            return lines.undo(mail, rt.seen_book(), org, v, **who)
        again = mail.sent(org, n, text) if n and what == "say" else None
        if again:                               # sent already, whatever has become of its session since
            return again
        to = rt.line_to(org, rid, topic)
        if what == "dismiss":
            return lines.dismiss(mail, rt.seen_book(), org, v, to=to, **who)
        if not to:
            return {"status": "nobody", "error": "nobody is there to read it; nothing was sent"}
        if what == "check":
            return lines.check(mail, org, v, topic=topic, to=to, **who)
        return lines.say(mail, org, v, topic=topic, to=to, text=text, files=files, **who)
    out = await _act(rt, do)
    if isinstance(out, JSONResponse):
        return out
    return JSONResponse(out, status_code={"rejected": 400, "nobody": 409}.get(out["status"], 200))


async def post_line(request: Request) -> JSONResponse:
    """The operator has a line of "You asked for" checked, dismisses it, or takes that back: {line, topic, do}."""
    denied = _operator_guard(request)
    if denied:
        return denied
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or body.get("do") not in ("check", "dismiss", "undo"):
        return _err("line and do required", 400)
    return await _line_call(request, body, body["do"])


NO_DESIGN_HERE = ("A reply in this place can't show a design, so nothing was sent. Send the reply without --design, "
                  "and give the design with a question: graph ask ... --design ID.")


async def post_reply(request: Request) -> JSONResponse:
    """The session a message went to replies (`graph ask reply`)."""
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    session, org = who
    try:
        sent = await request.json()
        text, design = str(sent.get("text") or ""), str(sent.get("design") or "")
    except (ValueError, AttributeError):
        text, design = "", ""
    refused = spoken.refusal(text)                  # before a comment is taken: a refused reply claims nothing
    if refused:
        return _err(refused, 400)
    rt = _asks()
    comment = await asyncio.to_thread(rt.message_service().comment, org, request.path_params["message_id"]) if org in rt.shown_orgs() else ""
    if comment:
        if design:
            return _err(NO_DESIGN_HERE, 400)
        return await _take_comment(rt, org, comment, f"{session}@{rt.machine_label()}", text)
    said_to = next((r for k, r in await asyncio.to_thread(rt.message_service().current, org) if k.rpartition(":")[2] == request.path_params["message_id"]), {})
    if (said_to.get("place") or {}).get("kind") == "overview":      # the same thing as graph say
        if design:
            return _err(NO_DESIGN_HERE, 400)
        out = await asyncio.to_thread(rt.say_service().say, org, session, f"{session}@{rt.machine_label()}", text)
        return JSONResponse({**out, "status": "ok"} if out["status"] == "said" else out, status_code={"refused": 403, "rejected": 400}.get(out["status"], 200))
    preview = None
    if design:          # never dropped without a word: nothing is sent unless it can be shown
        preview, problems = await asyncio.to_thread(rt.ask_service()._preview_of, org, {"design": design})
        if problems or not preview:
            return _err(" ".join(problems) or "That design couldn't be looked up, so nothing was sent. Try again.", 400)
    out = await asyncio.to_thread(rt.message_service().reply, org, request.path_params["message_id"],
                                  f"{session}@{rt.machine_label()}", text, preview=preview)
    if out["status"] == "ok" and (said_to.get("place") or {}).get("kind") == "card":
        card = await asyncio.to_thread(rt.ask_service().card, org, said_to["place"]["ref"])
        if not card or not rt.on_page(card, time.time()):
            out["note"] = ("The card they wrote it on is no longer on their page. Your reply stands in its section, under their message. "
                           "What you put on the card itself, they don't see.")
    return JSONResponse(out, status_code={"missing": 404, "rejected": 400}.get(out["status"], 200))


async def post_say(request: Request) -> JSONResponse:
    """The calling session says one sentence on the operator's front page
    (`graph say`): on the overview, or on a card of its own."""
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    session, org = who
    try:
        body = await request.json()
    except ValueError:
        return _err("body must be JSON", 400)
    body = body if isinstance(body, dict) else {}
    rt = _asks()
    if org not in rt.shown_orgs():
        return _not_shown(rt, org)
    from tools.dashboard.plugins.summary import say
    on, how = say.OVERVIEW, "instead" if body.get("how") == "instead" else ""
    if body.get("on"):
        on = await asyncio.to_thread(_own_key, rt, org, session, str(body["on"]))
        if not on:
            return _err("no card of yours with that id (graph ask list)", 404)
    out = await asyncio.to_thread(rt.say_service().say, org, session, f"{session}@{rt.machine_label()}", body.get("text"), body.get("more"), on=on, how=how,
                                  read=body.get("read") if isinstance(body.get("read"), str) else "")
    return JSONResponse(out, status_code={"refused": 403, "rejected": 400}.get(out["status"], 200))


async def ask_page(request: Request) -> JSONResponse:
    """The page on a card of the calling session (page_words.py): GET how its words
    stand, POST {design, state?} hands it over, POST {words: {place: words}} says some
    places in other words. Words only: nothing here takes a page's code."""
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    session, org = who
    rt = _asks()
    if org not in rt.shown_orgs():
        return _not_shown(rt, org)
    key = await asyncio.to_thread(_own_key, rt, org, session, request.path_params["ask_id"])
    if not key:
        return _err("no card of yours with that id (graph ask list)", 404)
    from tools.dashboard.plugins.summary import page_words
    if not rt.pages_shown():
        return _err("Cards can't show a page yet. Give the design with your question: graph ask … --design ID.", 409)
    pages = rt.page_words()
    try:
        if request.method == "GET":
            return JSONResponse(await asyncio.to_thread(pages.stands, org, key))
        try:
            body = await request.json()
        except ValueError:
            return _err("body must be JSON", 400)
        body = body if isinstance(body, dict) else {}
        if "words" in body:
            return JSONResponse(await asyncio.to_thread(pages.change, org, key, body["words"]))
        return JSONResponse(await asyncio.to_thread(pages.hand_over, org, key, str(body.get("design") or ""), str(body.get("state") or "")))
    except page_words.Refused as exc:
        return _err(str(exc), 400)


def _page_seen(body: dict) -> dict | None:
    """Which page they were looking at, as theirs says it: {n, revision, place?}; None when none."""
    page = body.get("page")
    if not isinstance(page, dict) or not isinstance(page.get("n"), int) or isinstance(page["n"], bool):
        return None
    return {"n": page["n"], "revision": str(page.get("revision") or "")[:80], "place": str(page.get("place") or "")[:80]}


async def post_page_back(request: Request) -> JSONResponse:
    """The operator puts the last change on a card's page back: {ask, page: {n}}. The
    words are as before at once, and the session is told."""
    denied = _operator_guard(request)
    if denied:
        return denied
    try:
        body = await request.json()
        key, named, seen = str(body.get("ask") or ""), str(body.get("org") or ""), _page_seen(body)
    except (ValueError, AttributeError):
        return _err("ask and page.n required", 400)
    if ":" not in key or not seen:
        return _err("ask and page.n required", 400)
    n = _number(body)
    if isinstance(n, JSONResponse):
        return n
    rt = _asks()
    if not rt.pages_shown():
        return _err("Cards show no page here.", 409)
    org = await _found(rt.card_org, key, n, named)
    if isinstance(org, JSONResponse):
        return org
    from tools.dashboard.plugins.summary import page_words
    principal = api_auth.principal_from_request(request)

    def put_back() -> dict:
        try:
            out = rt.page_words().undo(org, key, seen["n"])
        except page_words.Refused as exc:
            return {"status": "changed", "error": str(exc)}
        card = rt.ask_service().card(org, key)
        # Under one name for this change, however often it is sent: the session hears of it once.
        rt.message_service().send(org, to=card["session_ref"], text=out["said"], by=principal.persona_id or principal.subject or "operator",
                                  machine_tag=librarian.machine_tag(), n=f"page-back.{answers.digest(key, out['revision'], str(seen['n']))}",
                                  place={"kind": page_words.KIND, "ref": key, "about": card["ask"][:120], "n": seen["n"]})
        return {k: v for k, v in out.items() if k != "said"}
    from tools.dashboard.plugins.summary import answers
    out = await _act(rt, put_back)
    if isinstance(out, JSONResponse):
        return out
    return JSONResponse(out, status_code=409 if out["status"] == "changed" else 200)


async def post_answers(request: Request) -> JSONResponse:
    """The calling session asks to be the one that answers the operator on the
    overview (`graph answers me`). It names nobody: it is the bearer's. The
    dashboard asks the operator on a card, and only their answer decides."""
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    session, org = who
    rt = _asks()
    if org not in rt.shown_orgs():
        return _not_shown(rt, org)
    out = await asyncio.to_thread(rt.answering_service().propose, org, session)
    return JSONResponse(out, status_code=409 if out["status"] == "refused" else 200)


async def get_say_seen(request: Request) -> JSONResponse:
    """Has the operator seen the calling session's own newest line? One yes or
    no. Whose line is the bearer's to say, never the request's, and nothing
    else is told: no time, no device, no other line."""
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    session, org = who
    rt = _asks()
    from tools.dashboard.plugins.summary import say
    on = say.OVERVIEW
    if request.query_params.get("on"):
        on = await asyncio.to_thread(_own_key, rt, org, session, request.query_params["on"])
    if org not in rt.shown_orgs() or not on:
        return JSONResponse({"seen": None})
    return JSONResponse(await asyncio.to_thread(rt.say_service().seen_last, org, session, on))


# ---- a document they talk about (documents.py)

def _document_reply(out: dict | None) -> JSONResponse:
    if out is None:
        return _err("not found", 404)
    return JSONResponse(out, status_code={"missing": 404, "rejected": 400, "changed": 409, "conflict": 409}.get(out.get("status"), 200))


def _document_refused(exc: Exception) -> JSONResponse:
    from tools.dashboard.plugins.summary import page_orgs
    if isinstance(exc, store_saves.NotSaved):
        return _err(str(exc), 503)
    if isinstance(exc, (page_orgs.Unclear, page_orgs.Unreadable, page_orgs.NotKnownHere)):
        return _not_one(exc, page_orgs)
    return _err(str(exc), 400)


async def get_document(request: Request) -> JSONResponse:
    """The operator's view of a document: its sentences, suggestions, who
    answers for it, what was said, and the wording that waits."""
    denied = _operator_guard(request)
    if denied:
        return denied
    rt, note = _asks(), request.path_params["note"]

    def find():
        orgs = rt.note_orgs(note, request.query_params.get("org") or "")
        for org in orgs:
            out = rt.document_service().view(org, note, rt.session_name)
            if out:
                return {**out, "aloud": _aloud(rt)}
        return next((x for x in (rt.document_service().theirs(org, note) for org in orgs) if x), None)
    try:
        return _document_reply(await asyncio.to_thread(find))
    except (ValueError, LookupError) as exc:
        return _document_refused(exc)


def _aloud(rt) -> bool:
    """Whether answers are read aloud; quiet when that can't be told."""
    try:
        return rt.document_speech().aloud()
    except Exception:  # noqa: BLE001 — the document opens without it
        import logging
        logging.getLogger(__name__).warning("summary: whether to read answers aloud is unreadable", exc_info=True)
        return False


async def post_document_speech(request: Request) -> JSONResponse:
    """``{aloud}``: the operator switches reading aloud on or off, for every document."""
    denied = _operator_guard(request)
    if denied:
        return denied
    try:
        aloud = (await request.json()).get("aloud")
    except (ValueError, AttributeError):
        aloud = None
    if not isinstance(aloud, bool):
        return _err("aloud is true or false", 400)
    return JSONResponse({"aloud": await asyncio.to_thread(_asks_runtime().document_speech().switch, aloud)})


async def post_document_attend(request: Request) -> JSONResponse:
    """The operator is about to talk about a document: somebody answers for it,
    started now when nobody does, or in any case with ``{anew: true}``.
    ``{ask}``: the card it was opened from, whose session then answers.
    ``{started, session?}``, or 409 with why not."""
    denied = _operator_guard(request)
    if denied:
        return denied
    try:
        body = await request.json()
        named, anew, ask = str(body.get("org") or ""), body.get("anew") is True, str(body.get("ask") or "")
    except (ValueError, AttributeError):
        named, anew, ask = "", False, ""
    rt, note = _asks(), request.path_params["note"]
    try:
        org = await _holder(rt, lambda o: rt.document_service()._own(o, note), named)
    except ValueError as exc:                   # a note that is a page of its own
        return _document_refused(exc)
    if isinstance(org, JSONResponse):
        return org
    out = await rt.attend_document(org, note, anew, ask)
    return JSONResponse(out, status_code={"ok": 200, "missing": 404}.get(out["status"], 409))


async def post_start(request: Request) -> JSONResponse:
    """``{org, text, n?}``: a session of that organization is started with the
    operator's sentence. 409 with why, in words, when none can start here."""
    denied = _operator_guard(request)
    if denied:
        return denied
    try:
        body = await request.json()
        org, text = str(body.get("org") or ""), body.get("text")
    except (ValueError, AttributeError):
        org, text = "", None
    if not isinstance(text, str):
        return _err("text is required", 400)
    rt, n = _asks(), _number(body)
    if isinstance(n, JSONResponse):
        return n
    if org not in await asyncio.to_thread(rt.shown_orgs):
        return _err("that organization is not on the front page", 404)
    from tools.dashboard.plugins.summary import quiet
    principal = api_auth.principal_from_request(request)
    try:
        out = await rt.start_with(org, text, principal.persona_id or principal.subject or "operator", n)
    except quiet.CantStart as exc:
        return JSONResponse({"status": "cannot", "error": str(exc)}, status_code=409)
    return JSONResponse(out, status_code=400 if out["status"] == "rejected" else 200)


async def post_document_say(request: Request) -> JSONResponse:
    """``{start, end, version, text, files?, part?}``: what the operator says
    about a passage; ``{everything: true, version, text, files?}``: about all of it."""
    denied = _operator_guard(request)
    if denied:
        return denied
    from tools.dashboard.plugins.summary import attached
    try:
        body = await request.json()
        of_all = body.get("everything") is True
        start, end, version, text = (0 if of_all and k in ("start", "end") else body[k] for k in ("start", "end", "version", "text"))
        files = attached.clean(body.get("files"))
    except (ValueError, KeyError, TypeError, AttributeError):
        return _err("start, end, version and text are required", 400)
    if any(isinstance(n, bool) or not isinstance(n, int) for n in (start, end, version)) or not isinstance(text, str):
        return _err("start, end and version are whole numbers; text is text", 400)
    number = _number(body)
    if isinstance(number, JSONResponse):
        return number
    rt, note = _asks(), request.path_params["note"]
    principal = api_auth.principal_from_request(request)
    by = principal.persona_id or principal.subject or "operator"

    def say():
        named, sent = str(body.get("org") or ""), rt.document_service().messages
        try:
            where = rt.note_orgs(note, named)
        except LookupError:                         # what was said before is found by its number, whatever the document is now
            again = rt.sent_before(number, text, named, sent)
            if again:
                return again
            raise
        again = next((x for x in (sent.sent(o, number, text) for o in where) if x), None) if number else None
        again = again or (rt.sent_before(number, text, named, sent) if not where else None)
        if again:
            return again
        out = {"status": "missing"}
        for org in where:
            if of_all:
                out = rt.document_service().say_of_all(org, note, version=version, text=text, by=by, files=files, machine_tag=librarian.machine_tag(), n=number)
            else:
                out = rt.document_service().say(org, note, start=start, end=end, version=version, text=text, by=by, files=files, part=str(body.get("part") or "")[:4096],
                                                machine_tag=librarian.machine_tag(), n=number)
            if out["status"] != "missing":
                break
        return out
    try:
        return _document_reply(await asyncio.to_thread(rt.strictly, say))
    except (ValueError, LookupError) as exc:
        return _document_refused(exc)


async def post_document_decide(request: Request) -> JSONResponse:
    """``{message, keep}``: keep the new wording of that remark, or put it back."""
    denied = _operator_guard(request)
    if denied:
        return denied
    try:
        body = await request.json()
        mid, keep = str(body["message"]), body["keep"]
    except (ValueError, KeyError, TypeError):
        return _err("message and keep are required", 400)
    if not isinstance(keep, bool):
        return _err("keep is true or false", 400)
    rt, note = _asks(), request.path_params["note"]
    persona = api_auth.principal_from_request(request).persona_id

    def decide():
        out = {"status": "missing"}
        for org in rt.note_orgs(note, str(body.get("org") or "")):
            out = rt.document_service().decide(org, note, mid, keep=keep, persona_id=persona)
            if out["status"] != "missing":
                break
        return out
    try:
        return _document_reply(await asyncio.to_thread(rt.strictly, decide))
    except (ValueError, LookupError, store_saves.NotSaved) as exc:
        return _document_refused(exc)


async def post_document_undo(request: Request) -> JSONResponse:
    """``{comment}``: take back a kept change; its wording waits again."""
    denied = _operator_guard(request)
    if denied:
        return denied
    try:
        body = await request.json()
        comment = str(body["comment"])
    except (ValueError, KeyError, TypeError):
        return _err("comment is required", 400)
    rt, note = _asks(), request.path_params["note"]
    persona = api_auth.principal_from_request(request).persona_id

    def undo():
        out = {"status": "missing"}
        for org in rt.note_orgs(note, str(body.get("org") or "")):
            out = rt.document_service().undo(org, note, comment, persona_id=persona)
            if out["status"] != "missing":
                break
        return out
    try:
        return _document_reply(await asyncio.to_thread(rt.strictly, undo))
    except (ValueError, LookupError, store_saves.NotSaved) as exc:
        return _document_refused(exc)


async def post_document_take(request: Request) -> JSONResponse:
    """A session answers for this document from now on (`graph document take`)."""
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    session, org = who
    rt = _asks()
    try:
        return _document_reply(await asyncio.to_thread(
            rt.document_service().take, org, request.path_params["note"], f"{session}@{rt.machine_label()}"))
    except (ValueError, LookupError) as exc:
        return _err(str(exc), 400)


def _reviewed_in(rt, org: str, note: str) -> str:
    """The organization whose document the caller means: its own. The operator's
    own terminal is in none, so there it is the one that has the note."""
    if org != "personal" or rt._document_to_review(org, note) is not None:
        return org
    return next((o for o in rt.note_orgs(note) if rt._document_to_review(o, note) is not None), org)


async def get_document_review(request: Request) -> JSONResponse:
    """What the review of a document found (`graph document review`)."""
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    rt, note = _asks(), request.path_params["note"]
    return _document_reply(await asyncio.to_thread(lambda: rt.document_reviews().listed(_reviewed_in(rt, who[1], note), note)))


async def post_document_stays(request: Request) -> JSONResponse:
    """``{number, why}``: a sentence the review named stays (`graph document stays`)."""
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    try:
        body = await request.json()
        number, why = body.get("number"), body.get("why")
    except (ValueError, AttributeError):
        number, why = None, ""
    rt, note = _asks(), request.path_params["note"]
    return _document_reply(await asyncio.to_thread(
        lambda: rt.document_reviews().stays(_reviewed_in(rt, who[1], note), note, number, why, f"{who[0]}@{rt.machine_label()}")))


async def post_document_propose(request: Request) -> JSONResponse:
    """A session proposes other words for a passage (`graph document propose`)."""
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    session, org = who
    try:
        body = await request.json()
        words = {k: body.get(k) for k in ("before", "after", "why")}
    except (ValueError, AttributeError):
        return _err("body must be JSON", 400)
    if not all(isinstance(v, str) for v in words.values()):
        return _err("before, after and why must be text", 400)
    rt = _asks()
    try:
        return _document_reply(await asyncio.to_thread(
            rt.document_service().propose, org, request.path_params["note"], f"{session}@{rt.machine_label()}", session_id=session, **words))
    except (ValueError, LookupError, store_saves.NotSaved) as exc:
        return _document_refused(exc)


async def post_document_answer(request: Request) -> JSONResponse:
    """The session answers a remark (`graph document say`)."""
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    session, org = who
    try:
        body = await request.json()
        sentence, sub, wording = str(body.get("sentence") or ""), str(body.get("sub") or ""), body.get("wording")
        paragraph = body.get("paragraph") is True
    except (ValueError, AttributeError):
        return _err("body must be JSON", 400)
    if wording is not None and not isinstance(wording, str):
        return _err("wording must be text", 400)
    rt = _asks()
    out = await asyncio.to_thread(
        rt.document_service().answer, org, request.path_params["message_id"], f"{session}@{rt.machine_label()}",
        sentence=sentence, sub=sub, wording=wording, paragraph=paragraph)
    return _document_reply(out)


# FLEET only: the machine the operator wrote on, ahead of the row's sync.
@remote_api.remote(remote_api.FLEET)
async def post_message_arrived(request: Request) -> JSONResponse:
    """What the operator wrote to a session here, handed over with the delivery."""
    principal = api_auth.principal_from_request(request)
    if not MOCK and principal.kind is not api_auth.ApiPrincipalKind.REMOTE_MACHINE:
        return _err("operator authority required", 403)
    from tools.dashboard.plugins.summary.entrypoints.schemas import SessionMessageV1
    from tools.graph.schemas.registry import SchemaValidationError
    rt = _asks()
    try:
        body = await request.json()
        org, key, row = str(body["org"]), str(body["key"]), dict(body["row"])
        rt.validate_row(SessionMessageV1, row)
    except (ValueError, KeyError, TypeError, SchemaValidationError):
        return _err("org, key and row required", 400)
    if org not in rt.shown_orgs():
        return _err("not an organization of the page", 404)
    rt.message_service().handed(org, key, row)
    return JSONResponse({"ok": True})


async def _operator_ask_call(request: Request, method: str) -> JSONResponse:
    denied = _operator_guard(request)
    if denied:
        return denied
    try:
        body = await request.json()
    except ValueError:
        return _err("body must be JSON", 400)
    key = str(body.get("ask") or "")
    if ":" not in key:
        return _err("ask required", 400)
    rt = _asks()
    n = _number(body)
    if isinstance(n, JSONResponse):
        return n
    meant = {k: str(body[k]) for k in ("only", "at") if body.get(k)}
    if n and not meant:                         # it may be an hour old, and take away an answer they gave elsewhere since
        return _err("say which answer is meant: only (its number) or at (its time); nothing was done", 400)
    org = await _found(rt.card_org, key, n, str(body.get("org") or ""))
    if isinstance(org, JSONResponse):
        return org
    out = await _act(rt, lambda: getattr(rt.ask_service(), method)(org, key, n=n, **meant))
    if isinstance(out, JSONResponse):
        return out
    _tell(rt, org, key, out)
    return JSONResponse(out, status_code=404 if out.get("status") == "missing" else 200)


async def post_revert(request: Request) -> JSONResponse:
    return await _operator_ask_call(request, "revert")


async def post_better(request: Request) -> JSONResponse:
    """The choices of an open question don't fit: its session makes better ones (better.py)."""
    denied = _operator_guard(request)
    if denied:
        return denied
    try:
        body = await request.json()
        key, asked_as, wrote, named = (str(body.get(k) or "") for k in ("ask", "asked", "wrote", "org"))
    except (ValueError, AttributeError):
        return _err("ask required", 400)
    if ":" not in key:
        return _err("ask required", 400)
    n = _number(body)
    if isinstance(n, JSONResponse):
        return n
    rt = _asks()
    org = await _found(rt.card_org, key, n, named)
    if isinstance(org, JSONResponse):
        return org
    from tools.dashboard.plugins.summary import better
    principal = api_auth.principal_from_request(request)
    out = await _act(rt, lambda: better.ask(rt.ask_service(), rt.message_service(), org, key, asked=asked_as, wrote=wrote, n=n,
                                            by=principal.persona_id or principal.subject or "operator", machine_tag=librarian.machine_tag()))
    if isinstance(out, JSONResponse):
        return out
    return JSONResponse(out, status_code={"missing": 404, "rejected": 400}.get(out["status"], 200))


async def post_stopped_away(request: Request) -> JSONResponse:
    """``{org, stood: {name@machine: when it stopped}}``: the operator puts away what the page says of sessions that stopped."""
    denied = _operator_guard(request)
    if denied:
        return denied
    try:
        body = await request.json()
        org, stood = str(body.get("org") or ""), body.get("stood")
    except (ValueError, AttributeError):
        org, stood = "", None
    if not isinstance(stood, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in stood.items()) or len(stood) > 500:
        return _err("stood required", 400)
    rt = _asks()
    if org not in await asyncio.to_thread(rt.shown_orgs):
        return _err("that organization is not on the front page", 404)
    done = await _act(rt, lambda: rt.put_stopped_away(org, stood))
    return done if isinstance(done, JSONResponse) else JSONResponse({"ok": True, "put_away": done})


async def post_dismiss(request: Request) -> JSONResponse:
    """The operator dismisses a card: an answered question, a status, or what
    they asked for in a section."""
    denied = _operator_guard(request)
    if denied:
        return denied
    rt = _asks()
    try:
        body = await request.json()
        key, at, asked_as, named = (str(body.get(k) or "") for k in ("ask", "at", "asked", "org"))
    except (ValueError, AttributeError):
        key = at = asked_as = named = ""
    if ":" not in key:
        return _err("ask required", 400)
    n = _number(body)
    if isinstance(n, JSONResponse):
        return n
    from tools.dashboard.plugins.summary import asks
    if key.startswith(rt.STATUS_SEEN) or key == "status:" + rt.OTHER_ID:
        ok = await _act(rt, lambda: rt.dismiss_status(key, at, named, n))
        if isinstance(ok, JSONResponse):
            return ok
        return JSONResponse({"ok": True, "undo_s": asks.UNDO_S}) if ok else _err("that card is not on the summary page", 404)
    if key.startswith(rt.ASKED):
        done = await _act(rt, lambda: rt.dismiss_asked(key, at, named, n))
        if isinstance(done, JSONResponse):
            return done
        return _err("that card is not on the summary page", 404) if done is False else \
            JSONResponse({"ok": True, "changed": True} if done is None else {"ok": True, "changed": False, "undo_s": asks.UNDO_S})
    principal = api_auth.principal_from_request(request)
    org = await _found(rt.card_org, key, n, named)
    if isinstance(org, JSONResponse):
        return org
    out = await _act(rt, lambda: rt.ask_service().dismiss(org, key, asked_as, principal.persona_id or principal.subject or "operator",
                                                          n=n, only=str(body.get("only") or ""), at=at))
    if isinstance(out, JSONResponse):
        return out
    _tell(rt, org, key, out)
    if out.get("undo_s") and out.get("at"):     # an open question: a pass right after the time to undo, so that the session hears it soon
        asyncio.get_running_loop().call_later(out["undo_s"] + 0.5, _kick)
    return JSONResponse(out, status_code=404 if out.get("status") == "missing" else 200)


async def post_good(request: Request) -> JSONResponse:
    """An open question is good for now, or stands there again: {ask, on, org},
    *asked* and *said* as in good.put."""
    denied = _operator_guard(request)
    if denied:
        return denied
    rt = _asks()
    try:
        body = await request.json()
        key, on, named = str(body.get("ask") or ""), body.get("on"), str(body.get("org") or "")
        asked, said = str(body.get("asked") or ""), str(body.get("said") or "")[:40]
    except (ValueError, AttributeError):
        key, on = "", None
    if ":" not in key or not isinstance(on, bool):
        return _err("ask and on required", 400)
    n = _number(body)
    if isinstance(n, JSONResponse):
        return n
    org = await _found(rt.card_org, key, n, named)
    if isinstance(org, JSONResponse):
        return org
    from tools.dashboard.plugins.summary import good
    out = await _act(rt, lambda: good.put(rt.ask_service(), org, key, on, n, asked, said))
    if isinstance(out, JSONResponse):
        return out
    return JSONResponse(out, status_code={"missing": 404, "rejected": 400}.get(out["status"], 200))


async def post_put_back(request: Request) -> JSONResponse:
    """The operator undoes a dismissal: {ask, org}, for an answered card also
    {only | at} as in the dismissal, for what they asked for {with: [ids of its
    lines]}. An open question comes back by /revert."""
    denied = _operator_guard(request)
    if denied:
        return denied
    rt = _asks()
    try:
        body = await request.json()
        key, at, only, named = (str(body.get(k) or "") for k in ("ask", "at", "only", "org"))
        lines = [str(x) for x in body.get("with") or []][:500]
    except (ValueError, AttributeError, TypeError):
        key = at = only = named = ""
        lines = []
    if ":" not in key:
        return _err("ask required", 400)
    n = _number(body)
    if isinstance(n, JSONResponse):
        return n
    if key.startswith(rt.STATUS_SEEN) or key == "status:" + rt.OTHER_ID or key.startswith(rt.ASKED):
        ok = await _act(rt, lambda: rt.put_asked_back(lines, n) if key.startswith(rt.ASKED) else rt.put_status_back(key, named, n))
        if isinstance(ok, JSONResponse):
            return ok
        return JSONResponse({"status": "put_back"}) if ok else _err("that card was not dismissed", 404)
    org = await _found(rt.card_org, key, n, named)
    if isinstance(org, JSONResponse):
        return org
    out = await _act(rt, lambda: rt.ask_service().put_back(org, key, n=n, only=only, at=at))
    if isinstance(out, JSONResponse):
        return out
    return JSONResponse(out, status_code=404 if out.get("status") == "missing" else 200)


#: A screenshot is offered beside the photo button for this long; the page may
#: still fetch it a little later, when they look at it before they tap.
SHOT_S, SHOT_GRACE_S = 600, 300
SHOT_TYPES = ("image/png", "image/jpeg", "image/webp", "image/heic", "image/heif")


async def _shots(seconds: int) -> list[dict]:
    """The operator's screenshots of the last *seconds*, newest first, from all
    their machines. Only pictures that are nothing else: the page shows them."""
    from tools.dashboard import dropbox_routes
    from tools.dashboard.plugins.summary import asks
    rows, _away = await dropbox_routes.everywhere(10)
    age = lambda r: time.time() - asks._ts(str(r["created_at"])[:19] + "Z")  # noqa: E731
    return [r for r in rows if r.get("content_type") in SHOT_TYPES and -60 <= age(r) < seconds]     # the other machine's clock may be a little ahead


async def get_shots(request: Request) -> JSONResponse:
    """What the page may offer beside the photo button: [{id, at, mime}] of the
    last ten minutes. For the operator's own sign-in, never for a session, and
    without the names and hashes the sessions' list has."""
    denied = _operator_guard(request)
    if denied:
        return denied
    return JSONResponse({"shots": [{"id": r["id"], "at": str(r["created_at"])[:19] + "Z", "mime": r["content_type"]} for r in await _shots(SHOT_S)]},
                        headers={"Cache-Control": "no-store"})


async def get_shot(request: Request):
    """One picture of that list, by its whole id; any other id is not there,
    also when the dropbox has it."""
    denied = _operator_guard(request)
    if denied:
        return denied
    from tools.dashboard import dropbox_routes
    wanted = request.path_params["id"]
    row = next((r for r in await _shots(SHOT_S + SHOT_GRACE_S) if r["id"] == wanted), None)
    if row is None:
        return _err("no such screenshot", 404)
    reply = await dropbox_routes.one(wanted)
    if reply.status_code != 200:
        return _err("that screenshot can't be fetched right now", reply.status_code)
    reply.headers["Content-Type"] = row["content_type"]         # as checked above, whatever the other computer calls it
    reply.headers["X-Content-Type-Options"], reply.headers["Cache-Control"] = "nosniff", "no-store"
    return reply


async def post_seen(request: Request) -> JSONResponse:
    """The operator has seen a card: {ask, at}, *at* being the change they saw;
    or {ask, looked: true}: it lay on top before them just now, whatever is new in it."""
    denied = _operator_guard(request)
    if denied:
        return denied
    try:
        body = await request.json()
    except ValueError:
        return _err("body must be JSON", 400)
    body = body if isinstance(body, dict) else {}
    key, at, looked = str(body.get("ask") or ""), str(body.get("at") or ""), body.get("looked") is True
    if ":" not in key or not (at or looked):
        return _err("ask and at required", 400)
    rt, org = _asks(), str(body.get("org") or "")
    ok = await _act(rt, lambda: rt.mark_looked(key, org) if looked else rt.mark_seen(key, at, org))
    if isinstance(ok, JSONResponse):
        return ok
    return JSONResponse({"ok": True}) if ok else _err("that card is not on the summary page", 404)


async def post_project_status(request: Request) -> JSONResponse:
    """The status librarian's job sends its status. The project comes from the
    caller's own identity: any other session is refused."""
    return await _job_writes(request, lambda rt: rt.status_service())


async def _job_writes(request: Request, service) -> JSONResponse:
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    session, org = who
    rt = _asks()
    if org not in rt.shown_orgs():
        return _err("only the job started for this may write it", 403)
    try:
        body = await request.json()
    except ValueError:
        return _err("body must be JSON", 400)

    def write():
        return service(rt).post(org, session, body, asks={k for k, _r in rt.ask_service().view(org)})
    status, out = await asyncio.to_thread(write)
    return JSONResponse(out, status_code=status)


async def session_areas(request: Request) -> JSONResponse:
    """The areas of what the organization works towards (`graph overview
    areas`): a session of it keeps them, or reads them."""
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    session, org = who
    rt = _asks()
    if org not in rt.shown_orgs():
        return _err("this organization isn't on the operator's front page", 403)
    if request.method == "GET":
        found = await asyncio.to_thread(rt._areas_load, org)
        return JSONResponse({"areas": found.get("areas")})
    try:
        body = await request.json()
    except ValueError:
        return _err("body must be JSON", 400)
    problems = await asyncio.to_thread(rt.keep_areas, org, body, f"{session}@{rt.machine_label()}")
    if problems:
        return JSONResponse({"error": "nothing was written:\n- " + "\n- ".join(problems), "problems": problems}, status_code=400)
    return JSONResponse({"status": "ok"})


async def session_section(request: Request) -> JSONResponse:
    """A session of the organization renames a section of the page, or puts it
    into another (`graph overview section`): {key, name?, into?}."""
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    _session, org = who
    rt = _asks()
    if org not in rt.shown_orgs():
        return _err("this organization isn't on the operator's front page", 403)
    try:
        body = await request.json()
    except ValueError:
        return _err("body must be JSON", 400)
    body = body if isinstance(body, dict) else {}
    name, into = body.get("name"), body.get("into")
    if not isinstance(body.get("key"), str) or not all(v is None or isinstance(v, str) for v in (name, into)) or name is None and into is None:
        return _err("key and name or into are needed", 400)
    problem = await asyncio.to_thread(rt.change_section, org, body["key"], name, into)
    return _err(problem, 400) if problem else JSONResponse({"status": "ok"})


async def post_overview_status(request: Request) -> JSONResponse:
    """The overview's job sends its overview; found from its own identity, as
    post_project_status."""
    return await _job_writes(request, lambda rt: rt.overview_service())


async def post_waiting_verdicts(request: Request) -> JSONResponse:
    """The waiting-session reader's verdicts; its run is found from its own
    identity, as post_project_status. Nothing is sent to anyone."""
    return await _job_writes(request, lambda rt: rt.waiting_service())


async def post_attention_result(request: Request) -> JSONResponse:
    """The attention review's result; its run is found from its own identity,
    as post_project_status. Nothing is sent to anyone."""
    return await _job_writes(request, lambda rt: rt.attention_service())


async def get_attention_reviews(request: Request) -> JSONResponse:
    """The organization's attention reviews, for its own sessions: whether
    they keep up, and what each session's last looks found."""
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    _session, org = who
    rt = _asks()
    if org not in rt.shown_orgs():
        return _err("not available for this organization yet", 404)

    def read():
        svc = rt.attention_service()
        return {**svc.health(org), "sessions": list(svc.load(org).values())}
    return JSONResponse(await asyncio.to_thread(read))


async def post_attention_reset(request: Request) -> JSONResponse:
    """The operator lets one session be reviewed again after three failures."""
    denied = _operator_guard(request)
    if denied:
        return denied
    try:
        body = await request.json()
        ref = str(body.get("session") or "")
    except (ValueError, AttributeError):
        return _err("body must be JSON with a session", 400)
    rt = _asks()
    org = await _holder(rt, lambda o: ref in rt.attention_service().load(o), body.get("org"))
    if isinstance(org, JSONResponse):
        return org
    return JSONResponse({"ok": True, "was_stopped": await asyncio.to_thread(rt.attention_service().reset, org, ref)})


async def get_waiting_reviews(request: Request) -> JSONResponse:
    """The organization's reviews of waiting sessions, newest first, and how
    long ago one last finished: a review that stopped running shows here."""
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    _session, org = who
    rt = _asks()
    if org not in rt.shown_orgs():
        return _err("not available for this organization yet", 404)

    def read():
        svc = rt.waiting_service()
        rows, last = svc.load(org), svc.last_finished(org)
        return {"mode": svc.mode(), "stopped": svc.stopped(org), "last_finished": last or None,
                "hours_ago": round((time.time() - last) / 3600, 1) if last else None,
                "reviews": [{"key": k, **rows[k]} for k in sorted(rows, reverse=True)[:60]]}
    return JSONResponse(await asyncio.to_thread(read))


async def post_waiting_reset(request: Request) -> JSONResponse:
    """The operator lets the reviews run again after three failures stopped them."""
    denied = _operator_guard(request)
    if denied:
        return denied
    rt = _asks()
    try:
        named = (await request.json()).get("org")
    except (ValueError, AttributeError):        # the reset needs no body where one organization is shown
        named = ""
    org = _one_org(rt, named)
    if isinstance(org, JSONResponse):
        return org
    return JSONResponse({"ok": True, "was_stopped": await asyncio.to_thread(rt.waiting_service().reset, org)})


async def _operator_project_call(request: Request, call) -> JSONResponse:
    denied = _operator_guard(request)
    if denied:
        return denied
    try:
        body = await request.json()
    except ValueError:
        return _err("body must be JSON", 400)
    key = str(body.get("project") or "") if isinstance(body, dict) else ""
    if not key:
        return _err("project required", 400)
    rt = _asks()
    org = await _project_org(rt, key, body.get("org"))
    if isinstance(org, JSONResponse):
        return org
    return await asyncio.to_thread(call, rt.status_service(), org, key)


async def _project_org(rt, key: str, named) -> str | JSONResponse:
    """Whose project it is. "@overview" is every organization's, so it must be named."""
    return _one_org(rt, named) if key == "@overview" else await _holder(rt, lambda o: key in rt.status_service().load(o), named)


def _run_project(svc, org: str, key: str) -> dict:
    if org not in _asks_runtime().orgs_now().unattended:
        return {"started": False, "reason": "statuses are off for this organization"}
    if key == "@overview":                      # the organization's own, asked for the same way
        from tools.dashboard.plugins.summary import overview, runtime
        svc, key = runtime.overview_service(), overview.KEY
    ok, why = svc.start(org, key, asked=True)
    return {"started": ok, "reason": "" if ok else why}


async def post_project_run(request: Request) -> JSONResponse:
    """The operator asks for a status now: ``{started, reason}``. Every limit
    still applies. One machine writes them, so another passes the ask on."""
    denied = _operator_guard(request)
    if denied:
        return denied
    rt = _asks()
    target = await asyncio.to_thread(rt.status_owner_target)
    if target is None:
        return await _operator_project_call(request, lambda svc, org, key: JSONResponse(_run_project(svc, org, key)))
    try:
        body = await request.json()
        ask = {k: str(body[k]) for k in ("project", "org") if body.get(k)}
    except (ValueError, AttributeError):
        ask = {}
    if not ask.get("project"):
        return _err("project required", 400)
    if "org" not in ask:                        # what isn't known here yet is for the machine that writes them to say
        org = await _project_org(rt, ask["project"], "")
        if isinstance(org, str):
            ask["org"] = org
        elif org.status_code != 404:
            return org
    try:
        status, data, _record = await remote_api.call_json(target, "POST", "/api/summary/project/run/local", ask, timeout=30)
    except Exception:  # noqa: BLE001
        status, data = None, None
    if status == 200 and isinstance(data, dict):
        return JSONResponse(data)
    return JSONResponse({"started": False, "reason": "the machine that writes status cards isn't answering"})


# FLEET only: another of the operator's machines passing on the operator's ask.
@remote_api.remote(remote_api.FLEET)
async def post_project_run_local(request: Request) -> JSONResponse:
    principal = api_auth.principal_from_request(request)
    if not MOCK and principal.kind is not api_auth.ApiPrincipalKind.REMOTE_MACHINE:
        return _err("operator authority required", 403)
    try:
        body = await request.json()
        key = str(body.get("project") or "")
    except (ValueError, AttributeError):
        body, key = {}, ""
    if not key:
        return _err("project required", 400)
    rt = _asks()
    org = await _project_org(rt, key, body.get("org"))      # a machine with older code names none
    if isinstance(org, JSONResponse):
        return org
    return JSONResponse(await asyncio.to_thread(_run_project, rt.status_service(), org, key))


async def post_project_reset(request: Request) -> JSONResponse:
    """The operator lets a project's status run again after it stopped."""
    def call(svc, org, key):
        if key == "@overview":
            from tools.dashboard.plugins.summary import overview
            svc, key = _asks_runtime().overview_service(), overview.KEY
        return JSONResponse({"ok": True}) if svc.reset(org, key) else _err("no such project", 404)
    return await _operator_project_call(request, call)


async def post_unattended(request: Request) -> JSONResponse:
    """``{org, on}``: the operator switches the project summaries, the overview
    and the session reviews of one organization on or off."""
    denied = _operator_guard(request)
    if denied:
        return denied
    try:
        body = await request.json()
        named, on = body.get("org"), body.get("on")
    except (ValueError, AttributeError):
        return _err("org and on are required", 400)
    if not named or not isinstance(on, bool):
        return _err("org and on (true or false) are required", 400)
    from tools.dashboard.plugins.summary import page_orgs
    org = _one_org(_asks(), named)
    if isinstance(org, JSONResponse):
        return org
    if on and org == page_orgs.PERSONAL:
        return JSONResponse({"status": "no_projects", "error": "Your own space has no projects to write about."}, status_code=409)
    if on and await asyncio.to_thread(_asks_runtime().summaries_need):
        return JSONResponse({"status": "needs_claude", "error": "This needs a Claude sign-in."}, status_code=409)
    try:
        await asyncio.to_thread(page_orgs.set_unattended, org, on)
    except Exception:  # noqa: BLE001
        import logging
        logging.getLogger(__name__).warning("summary: statuses of %s could not be switched", org, exc_info=True)
        return JSONResponse({"status": "unreadable", "error": "That can’t be changed right now. Nothing was changed. Try again in a minute."}, status_code=503)
    _kick()
    return JSONResponse({"ok": True, "org": org, "unattended": on})


async def _change_look(request: Request, by: str) -> JSONResponse:
    from tools.dashboard.plugins.summary import look
    try:
        body = await request.json()
    except ValueError:
        return _err("body must be JSON", 400)
    book = _asks_runtime().look_book()
    try:
        out = await asyncio.to_thread(book.undo) if isinstance(body, dict) and body.get("undo") is True \
            else await asyncio.to_thread(book.change, body, by)
    except look.BadLook as exc:
        return _err(str(exc), 400)
    return JSONResponse({"look": out})


async def post_look(request: Request) -> JSONResponse:
    """The page: {voice?, light?, warmth?, weight?} or {undo: true}."""
    denied = _operator_guard(request)
    return denied if denied else await _change_look(request, "")


async def session_look(request: Request) -> JSONResponse:
    """A session changing it for the operator (`graph look`), or reading it."""
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    session, _org = who
    rt = _asks_runtime()
    if not await asyncio.to_thread(rt.may_change_look, session):
        return _err("only the operator's own sessions may change how their page looks", 403)
    if request.method == "GET":
        return JSONResponse({"look": await asyncio.to_thread(rt.page_look)})
    return await _change_look(request, f"{session}@{rt.machine_label()}")


async def post_progress(request: Request) -> JSONResponse:
    """The asking session reports progress on the work its answer started."""
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    session, org = who
    try:
        body = await request.json()
    except ValueError:
        return _err("body must be JSON", 400)
    rt = _asks()
    key = await asyncio.to_thread(_own_key, rt, org, session, request.path_params["ask_id"])
    if not isinstance(body, dict):
        return _err("body must be an object", 400)

    def text(name: str) -> str:
        return body[name] if isinstance(body.get(name), str) else ""

    try:
        step = int(body["step"]) if body.get("step") is not None else None
    except (TypeError, ValueError):
        return _err("step must be a number", 400)
    if problem := await asyncio.to_thread(rt.link_trouble, org, body.get("link")):
        return _err(problem, 400)
    out = await asyncio.to_thread(
        rt.ask_service().progress, org, key, step=step, done=bool(body.get("done")), failed=text("failed"),
        by=body.get("by") if isinstance(body.get("by"), str) else None,
        steps=body.get("steps") if isinstance(body.get("steps"), list) else None,
        yours=bool(body.get("yours")), title=text("title"), headline=text("headline"),
        # "note" is what sessions briefed before updates existed still send.
        detail=text("detail") or text("note"), result=text("result"), design=text("design"), live=text("live"),
        link=body.get("link") if isinstance(body.get("link"), dict) else None)
    if (out.get("words") or {}).get("status") == "review":
        _kick()
    return JSONResponse(out, status_code={"ok": 200, "missing": 404}.get(out.get("status"), 409))



async def summary_page(request: Request):
    """The front page: the accepted design, verbatim, plus the seam script.
    A page route, so the human gate (not the API guard) governs it.

    Only the app's own frame gets it. Opened by its address (a start, a reload,
    a link) it is the whole app, which then puts this in its frame; by itself
    it has no header, no menu and no way anywhere. The app's frame has an
    address of its own (?frame=1). An app loaded before that asks for the plain
    one: the browser says that a frame asks, and where it doesn't, the shell
    notices that it is in one (base.html)."""
    from starlette.responses import HTMLResponse
    from tools.dashboard import server
    asks = request.headers.get("sec-fetch-dest")
    # ?frame=1 counts whatever is said in between (a service worker asks as "empty"),
    # or the shell in the frame would send itself here again and again.
    if asks != "iframe" and ("frame" not in request.query_params or asks == "document"):
        return HTMLResponse(server._load_template("base.html"))
    from pathlib import Path
    version = server._page_version()
    here = Path(__file__).resolve().parents[1] / "page"
    body = (here / "summary-view.html").read_text()
    whole_page = (here.parents[2] / "templates" / "partials" / "whole-page.html").read_text()
    return HTMLResponse(
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">" + whole_page +
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1,viewport-fit=cover\">"
        "<meta name=\"theme-color\" content=\"#0f1012\"><meta name=\"apple-mobile-web-app-capable\" content=\"yes\">"
        "<link rel=\"manifest\" href=\"/static/manifest.json\"><title>Autonomy</title>"
        # First of all: whoever touches this or types here has begun something, and the app doesn't take them elsewhere (_landAtHome).
        "<script>['pointerdown','touchstart','keydown'].forEach(function(n){addEventListener(n,function(){try{parent.HOME_TOUCHED=true}catch(e){}},{capture:true,once:true,passive:true})})</script>"
        "</head><body>"
        # The version belongs to the name, so that no copy from before an update runs beside this page.
        f"<script src=\"/static/js/lib/outside-link.js?v={version}\"></script>"
        f"<script src=\"/static/plugins/summary/page/again.js?v={version}\"></script>"
        f"<script src=\"/static/plugins/summary/page/orgs.js?v={version}\"></script>"
        f"<script src=\"/static/plugins/summary/page/seam.js?v={version}\"></script>"
        f"<script src=\"/static/plugins/summary/page/dictate.js?v={version}\"></script>"
        f"<script src=\"/static/plugins/summary/page/first-cards.js?v={version}\"></script>"
        f"<script src=\"/static/plugins/summary/page/card-talk.js?v={version}\"></script>"
        f"<script src=\"/static/plugins/summary/page/document.js?v={version}\"></script>"
        f"<script src=\"/static/plugins/summary/page/auto-frame.js?v={version}\"></script>"
        f"<script src=\"/static/plugins/summary/page/control.js?v={version}\"></script>"
        f"<script src=\"/static/plugins/summary/page/card-page.js?v={version}\"></script>"
        f"<script src=\"/static/plugins/summary/page/auto-voice.js?v={version}\"></script>"
        f"<script src=\"/static/plugins/summary/page/auto.js?v={version}\"></script>"
        + body + "<template id=\"page-end\"></template></body></html>")


# --------------------------------------------------------------------------
# Question reviews from every machine, for Activity

PEER_TIMEOUT_S = 6


def _range_cutoff(range_str: str | None) -> str | None:
    import time as _t
    secs = {"6h": 6 * 3600, "1d": 86400, "24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400}.get(range_str or "")
    return _t.strftime("%Y-%m-%d %H:%M:%S", _t.gmtime(_t.time() - secs)) if secs else None


# FLEET only: another of the operator's machines may read it; another
# member's machine (ORG) never may.
@remote_api.remote(remote_api.FLEET)
async def get_reviews_local(request: Request) -> JSONResponse:
    """This machine's question reviews (the operator, or another of the
    operator's machines asking on their behalf through the remote API)."""
    principal = api_auth.principal_from_request(request)
    if not MOCK and principal.kind not in (api_auth.ApiPrincipalKind.OPERATOR_COOKIE,
                                           api_auth.ApiPrincipalKind.REMOTE_MACHINE):
        return _err("operator authority required", 403)
    from tools.dashboard.plugins.summary import activity
    cutoff = _range_cutoff(request.query_params.get("range"))
    return JSONResponse({"entries": await asyncio.to_thread(activity.local_entries, cutoff)})


@remote_api.remote(remote_api.FLEET)
async def get_documents_local(request: Request) -> JSONResponse:
    """``{reviews: [org, …]}``: whose documents this machine reviews by itself,
    for another of the operator's machines that would otherwise do it."""
    principal = api_auth.principal_from_request(request)
    if principal.kind not in (api_auth.ApiPrincipalKind.OPERATOR_COOKIE, api_auth.ApiPrincipalKind.REMOTE_MACHINE):
        return _err("operator authority required", 403)
    rt = _asks()
    return JSONResponse({"reviews": await asyncio.to_thread(lambda: [o for o in rt.orgs_now().unattended if rt.document_review_on(o)])})


async def get_reviews_fleet(request: Request) -> JSONResponse:
    """Question reviews recorded on the operator's OTHER machines, each tagged
    with where it ran; Activity adds them to its own (local) feed."""
    denied = _operator_guard(request)
    if denied:
        return denied
    if MOCK:
        return JSONResponse({"entries": [], "machines": []})
    from urllib.parse import urlencode

    from tools.dashboard import fleet_machines
    local, roster, names, _last = await asyncio.to_thread(fleet_machines._context)
    peers = [{"machine_pub": pub, "label": fleet_machines._label(pub, roster, names)}
             for pub in sorted(roster) if pub != local.machine_pub]
    query = urlencode({"range": request.query_params.get("range") or ""})

    async def ask(m):
        try:
            status, data, record = await asyncio.wait_for(remote_api.call_json(
                (remote_api.FLEET, m["machine_pub"]), "GET", "/api/summary/reviews/local",
                query=query, timeout=PEER_TIMEOUT_S), PEER_TIMEOUT_S + 1)
        except asyncio.TimeoutError:
            return m, [], "timed out"
        if status != 200 or not isinstance(data, dict):
            return m, [], str((record or {}).get("refusal") if status is None else f"HTTP {status}")
        return m, data.get("entries") or [], None

    import time as _t
    entries, machines = [], []
    for m, rows, error in await asyncio.gather(*(ask(m) for m in peers)):
        machines.append({"label": m["label"], "reachable": error is None, "error": error})
        if error is not None:
            # Never leave a machine out silently: say it on the feed.
            entries.append({
                "run_id": f"unreachable@{m['label']}", "bead_id": "", "kind": "librarian",
                "librarian_type": "ask_review", "status": "FAILED", "machine": m["label"],
                "reason": f"{m['label']} isn't answering, so its question reviews aren't shown ({error})",
                "completed_at": _t.strftime("%Y-%m-%d %H:%M:%S", _t.gmtime()), "duration_secs": 0,
                "librarian_review": {"status": "done", "notes": f"{m['label']} isn't answering ({error}). "
                                     "Its question reviews will appear when it is reachable again."}})
        for e in rows:
            e["machine"] = m["label"]
            e["run_id"] = f"{e.get('run_id')}@{m['label']}"
            e["reason"] = f"{e.get('reason') or ''} (on {m['label']})"
            if isinstance(e.get("librarian_review"), dict):
                e["librarian_review"]["notes"] = f"On {m['label']}. " + str(e["librarian_review"].get("notes") or "")
            entries.append(e)
    return JSONResponse({"entries": entries, "machines": machines})


# --------------------------------------------------------------------------
# What is running right now, for the ring around a card's dot

LIVE_TIMEOUT_S = 2
STATUS_TICK_S = 60


# FLEET only, as get_reviews_local.
@remote_api.remote(remote_api.FLEET)
async def get_live_local(request: Request) -> JSONResponse:
    """The rings of the cards whose session runs on this machine."""
    principal = api_auth.principal_from_request(request)
    if not MOCK and principal.kind not in (api_auth.ApiPrincipalKind.OPERATOR_COOKIE,
                                           api_auth.ApiPrincipalKind.REMOTE_MACHINE):
        return _err("operator authority required", 403)
    return JSONResponse({"cards": await asyncio.to_thread(_asks().live_here)})


# FLEET only, as get_reviews_local.
@remote_api.remote(remote_api.FLEET)
async def get_signins_local(request: Request) -> JSONResponse:
    """The accounts whose sign-in was refused to sessions on this machine, with
    those sessions, for another of the operator's machines (refused_signin.here)."""
    principal = api_auth.principal_from_request(request)
    if not MOCK and principal.kind not in (api_auth.ApiPrincipalKind.OPERATOR_COOKIE,
                                           api_auth.ApiPrincipalKind.REMOTE_MACHINE):
        return _err("operator authority required", 403)
    from tools.dashboard import refused_signin
    return JSONResponse({"signins": await asyncio.to_thread(refused_signin.here)})


# FLEET only, as get_reviews_local.
@remote_api.remote(remote_api.FLEET)
async def get_tasks_local(request: Request) -> JSONResponse:
    """The status of tasks named by another of the operator's machines, from
    the tracker on this one: ids and one word each, nothing of what they say."""
    principal = api_auth.principal_from_request(request)
    if not MOCK and principal.kind not in (api_auth.ApiPrincipalKind.OPERATOR_COOKIE,
                                           api_auth.ApiPrincipalKind.REMOTE_MACHINE):
        return _err("operator authority required", 403)
    from tools.dashboard.dao import beads as dao_beads
    org, ids = request.query_params.get("org") or "", [i for i in (request.query_params.get("ids") or "").split(",") if i][:200]
    if org not in _asks().shown_orgs():
        return _err("not an organization of the page", 404)
    try:
        return JSONResponse({"tasks": await asyncio.to_thread(dao_beads.get_bead_statuses, ids, org=org)})
    except Exception:  # noqa: BLE001 — said, so that the asker doesn't take it for "no such task"
        return _err("the tracker can't be read here", 503)


async def get_live(request: Request) -> JSONResponse:
    """``{cards: {ask: {kind, done, total, label}}, working: n}``: what is
    running now (live_sources.py). Each machine reads the sources of its own
    sessions' cards; one that does not answer lights nothing."""
    denied = _operator_guard(request)
    if denied:
        return denied
    rt = _asks()
    cards = await asyncio.to_thread(rt.live_cards_recent)
    here = rt.machine_label().lower()
    expected: dict[str, set[str]] = {}
    for c in cards:
        expected.setdefault(c["session_ref"].partition("@")[2], set()).add(c["key"])

    async def ask(machine: str) -> dict:
        if MOCK or not machine or machine.lower() == here:
            return await asyncio.to_thread(rt.live_here)
        target = await asyncio.to_thread(remote_api.resolve, machine)
        if not target or target[0] != remote_api.FLEET:
            return {}
        try:
            status, data, _record = await asyncio.wait_for(remote_api.call_json(
                target, "GET", "/api/summary/live/local", timeout=LIVE_TIMEOUT_S), LIVE_TIMEOUT_S + 1)
        except Exception:  # noqa: BLE001 — not answering is not running
            return {}
        found = data.get("cards") if status == 200 and isinstance(data, dict) else None
        return found if isinstance(found, dict) else {}

    machines = list(expected)
    out = {}
    for machine, found in zip(machines, await asyncio.gather(*(ask(m) for m in machines))):
        out.update({key: found[key] for key in expected[machine] if key in found})
    return JSONResponse({"cards": out, "working": len({c["key"] for c in cards})})


_KICK: asyncio.Event | None = None


def _kick() -> None:
    for event in (_KICK, _TELL):
        if event is not None:
            event.set()


_TELL: asyncio.Event | None = None
TELL_S = 5


async def tell_auto_loop() -> None:
    """Auto's session hears within seconds when a card changes hands (told.py).
    On its own: a pass of the asks loop can take a minute."""
    global _TELL
    import logging

    from tools.dashboard.plugins.summary import runtime
    log, failed = logging.getLogger(__name__), False
    runtime.bind_loop(asyncio.get_running_loop())
    _TELL = asyncio.Event()
    while True:
        soon = False
        try:
            soon, failed = await asyncio.to_thread(runtime.tell_auto), False
        except Exception:  # noqa: BLE001 — tried again; nothing is lost, it stands in the cards
            if not failed:
                log.exception("summary: Auto could not be told what happened to the cards")
            failed = True
        try:
            await asyncio.wait_for(_TELL.wait(), timeout=1 if soon else TELL_S)
        except asyncio.TimeoutError:
            pass
        _TELL.clear()


SLOW_PASS_S = 60


async def ask_librarian_loop() -> None:
    """Advances asks owned by this machine (reviews, deadlines, delivery
    retries), then the project status cards, then what the operator has seen.

    It says when it starts, and says while it is stuck: a pass still running
    after a minute logs the step it is on, once, without waiting for it to
    end."""
    global _KICK
    import logging

    from tools.dashboard.plugins.summary import runtime
    log = logging.getLogger(__name__)
    loop = asyncio.get_running_loop()
    runtime.bind_loop(loop)
    _KICK = asyncio.Event()
    svc = runtime.ask_service()
    status_at = float("-inf")
    step = ""

    async def run(name: str, failed: str, fn, *args, **kwargs) -> None:
        nonlocal step
        step = name
        try:
            await asyncio.to_thread(fn, *args, **kwargs)
        except Exception:  # noqa: BLE001 — one step's failure never stops the others or the next pass
            log.exception("summary: %s", failed)

    stopped: dict[str, str] = {}

    async def writable(org: str) -> bool:
        """An organization whose rows can't be signed now rests: nothing is
        delivered, asked or paid for that couldn't be noted. It goes on by
        itself. One line when it begins, one when it is over."""
        why = await asyncio.to_thread(runtime.not_writable, org)
        if why and org not in stopped:
            log.warning("summary: %s rests, its rows can't be signed now: %s", org, why)
        elif not why and org in stopped:
            log.warning("summary: %s goes on, its rows can be signed again", org)
        if why:
            stopped[org] = why
        else:
            stopped.pop(org, None)
        return not why

    log.info("summary: the asks loop has started (status cards: %s)", await asyncio.to_thread(runtime.status_mode))
    while True:
        slow = loop.call_later(SLOW_PASS_S, lambda: log.warning(
            "summary: the asks loop has been in one pass for over %d seconds, at: %s", SLOW_PASS_S, step))
        try:
            status_due = not MOCK and time.monotonic() - status_at >= STATUS_TICK_S
            got = await asyncio.to_thread(runtime.orgs_now)
            # Each time anew: a dashboard started before the first sign-in has no key of its own yet, and what is asked after it has.
            mine = "@" + await asyncio.to_thread(librarian.machine_tag) + ":"
            held = {org for org in got.shown if await writable(org) is False}      # each for itself: one that rests holds up no other
            for org in got.shown:
                if org in held:
                    continue
                await run(f"questions of {org}", "ask tick failed", svc.tick, org, owner=mine)
                await run(f"handovers of {org}", "a handover was not finished", runtime.succession().tick, org)
                await run(f"messages of {org}", "messages tick failed", runtime.message_service().tick, org, mine)
                await run(f"comments of {org}", "comments tick failed", runtime.comment_service().tick, org, mine)
                await run(f"designs on the cards of {org}", "could not refresh the cards' designs",
                          runtime.refresh_previews, org)
                if status_due:                      # by its own setting, wherever the page shows an organization
                    await run(f"rechecks of {org}", "could not ask about open questions", lambda o=org: runtime.rechecks().tick(o))
                if status_due and org in got.unattended:        # what uses their plan. Unreadable means no run; tried again next time
                    await run(f"status cards of {org}", "project status tick failed",
                              lambda o=org: runtime.status_service().tick(o))
                    await run(f"the overview of {org}", "overview tick failed",
                              lambda o=org: runtime.overview_service().tick(o))
                    await run(f"waiting sessions of {org}", "waiting review tick failed",
                              lambda o=org: runtime.waiting_service().tick(o))
                    await run(f"attention reviews of {org}", "attention review tick failed",
                              lambda o=org: runtime.attention_service().tick(o))
            if status_due:
                await run("sessions about a document", "could not end what has gone quiet", runtime.end_quiet_documents)
            # Seconds the first time, and answers come first: last in the pass.
            for org in [o for o in got.shown if o not in held]:
                await run(f"tasks of {org}", "could not read the tasks behind what they asked for", lambda o=org: runtime.asked_service().refresh_tasks(o))
            await run("the commits this process runs", "could not read which commits this process runs", asked.RUNNING.read)
            if status_due:
                status_at = time.monotonic()
            # On failure the marks stay held for the next pass.
            await run("what the operator has seen", "could not store what the operator has seen", runtime.flush_seen)
        finally:
            slow.cancel()
        try:
            await asyncio.wait_for(_KICK.wait(), timeout=15)
        except asyncio.TimeoutError:
            pass
        _KICK.clear()


DOCUMENTS_TICK_S = 20


async def document_review_loop() -> None:
    """Reviews what this machine's sessions wrote (document_review.py), beside
    the asks loop: a reading takes up to a minute and a half."""
    import logging

    from tools.dashboard.plugins.summary import runtime
    while True:
        await asyncio.sleep(DOCUMENTS_TICK_S)
        try:
            for org in (await asyncio.to_thread(runtime.orgs_now)).unattended:
                if not await asyncio.to_thread(runtime.not_writable, org):
                    await asyncio.to_thread(runtime.review_new_documents, org)
        except Exception:  # noqa: BLE001 -- the next pass tries again
            logging.getLogger(__name__).exception("summary: documents were not reviewed")


#: What they did stays with their page, which tries again (again.js); what a
#: session sent is not kept anywhere, and it is told so.
NOT_SAVED = {"locked": "Your vault is locked. It goes out when you open it.",
             "unsaved": "This can\u2019t be saved right now. It is sent by itself as soon as it can."}
NOT_STORED = {"locked": "Nothing was stored: the operator's vault is locked, and what you write can't be signed until they open it. "
                        "Try again later.",
              "unsaved": "Nothing was stored: this dashboard can't sign for your organization right now. Try again in a few minutes."}


def _saved_or_said(handler):
    """A write that can't be signed now is refused before anything is written
    (runtime.write_row). To the caller that is a server that can't right now,
    never a refusal of what they did."""
    @functools.wraps(handler)
    async def endpoint(request: Request):
        from tools.graph import settings_ops
        try:
            return await handler(request)
        except settings_ops.SettingsSignerRefused as exc:
            word = _asks_runtime().why_not_saved(exc)
            words = NOT_SAVED if _operator_guard(request) is None else NOT_STORED
            return JSONResponse({"status": word, "error": words[word]}, status_code=503)
    return endpoint


routes: list[Route] = [
    Route("/api/summary/overview", put_overview, methods=["PUT", "POST"]),
    Route("/api/summary/overview", get_own_overview, methods=["GET"]),
    Route("/api/summary/session/{tmux_name}", get_summary, methods=["GET"]),
    Route("/api/summary/session/{tmux_name}/log", get_log, methods=["GET"]),
    Route("/api/summary/session/{tmux_name}/history", get_history, methods=["GET"]),
    Route("/api/summary/session/{tmux_name}/generation/{gen}", get_generation, methods=["GET"]),
    Route("/api/summary/session/{tmux_name}/feedback", post_feedback, methods=["POST"]),
    Route("/api/summary/session/{tmux_name}/render", post_render, methods=["POST"]),
    Route("/api/summary/ask", post_ask, methods=["POST"]),
    Route("/api/summary/ask/check", post_ask_check, methods=["POST"]),
    Route("/api/summary/asks", get_my_asks, methods=["GET"]),
    Route("/api/summary/ask/{ask_id}/withdraw", post_withdraw, methods=["POST"]),
    Route("/api/summary/ask/{ask_id}/keep", post_keep, methods=["POST"]),
    Route("/api/summary/ask/{ask_id}/page", ask_page, methods=["GET", "POST"]),
    Route("/api/summary/adopt", post_adopt, methods=["POST"]),
    Route("/api/summary/handover", post_handover, methods=["POST"]),
    Route("/api/summary/succeed", post_succeed, methods=["POST"]),
    Route("/api/summary/state", get_state, methods=["GET"]),
    Route("/api/summary/answer", post_answer, methods=["POST"]),
    Route("/api/summary/message", post_message, methods=["POST"]),
    Route("/api/summary/answer/arrived", post_answer_arrived, methods=["POST"]),
    Route("/api/summary/say", post_say, methods=["POST"]),
    Route("/api/summary/answers", post_answers, methods=["POST"]),
    Route("/api/summary/took", get_took, methods=["GET"]),
    Route("/api/summary/took", post_took, methods=["POST"]),
    Route("/api/summary/took/{request_id}", post_took_more, methods=["POST"]),
    Route("/api/summary/took/{request_id}/checked", post_checked, methods=["POST"]),
    Route("/api/summary/say/seen", get_say_seen, methods=["GET"]),
    Route("/api/summary/message/dismiss", post_message_dismiss, methods=["POST"]),
    Route("/api/summary/message/putback", post_message_put_back, methods=["POST"]),
    Route("/api/summary/message/cancel", post_comment_cancel, methods=["POST"]),
    Route("/api/summary/comment/decide", post_comment_decide, methods=["POST"]),
    Route("/api/summary/message/{message_id}/file/{number:int}", get_comment_file, methods=["GET"]),
    Route("/api/summary/message/{message_id}/reply", post_reply, methods=["POST"]),
    Route("/api/summary/message/arrived", post_message_arrived, methods=["POST"]),
    Route("/api/summary/document/{note}", get_document, methods=["GET"]),
    Route("/api/summary/start", post_start, methods=["POST"]),
    Route("/api/summary/begin", post_begin, methods=["POST"]),
    Route("/api/summary/document/speech", post_document_speech, methods=["POST"]),
    Route("/api/summary/document/{note}/attend", post_document_attend, methods=["POST"]),
    Route("/api/summary/document/{note}/say", post_document_say, methods=["POST"]),
    Route("/api/summary/document/{note}/decide", post_document_decide, methods=["POST"]),
    Route("/api/summary/document/{note}/undo", post_document_undo, methods=["POST"]),
    Route("/api/summary/document/{note}/take", post_document_take, methods=["POST"]),
    Route("/api/summary/document/{note}/review", get_document_review, methods=["GET"]),
    Route("/api/summary/document/{note}/stays", post_document_stays, methods=["POST"]),
    Route("/api/summary/document/{note}/propose", post_document_propose, methods=["POST"]),
    Route("/api/summary/document/answer/{message_id}", post_document_answer, methods=["POST"]),
    Route("/api/summary/revert", post_revert, methods=["POST"]),
    Route("/api/summary/better", post_better, methods=["POST"]),
    Route("/api/summary/page/back", post_page_back, methods=["POST"]),
    Route("/api/summary/line", post_line, methods=["POST"]),
    Route("/api/summary/stopped/away", post_stopped_away, methods=["POST"]),
    Route("/api/summary/dismiss", post_dismiss, methods=["POST"]),
    Route("/api/summary/shots", get_shots, methods=["GET"]),
    Route("/api/summary/shots/{id}", get_shot, methods=["GET"]),
    Route("/api/summary/good", post_good, methods=["POST"]),
    Route("/api/summary/putback", post_put_back, methods=["POST"]),
    Route("/api/summary/project/status", post_project_status, methods=["POST"]),
    Route("/api/summary/overview/status", post_overview_status, methods=["POST"]),
    Route("/api/summary/areas", session_areas, methods=["GET", "PUT"]),
    Route("/api/summary/section", session_section, methods=["POST"]),
    Route("/api/summary/waiting", get_waiting_reviews, methods=["GET"]),
    Route("/api/summary/waiting/reset", post_waiting_reset, methods=["POST"]),
    Route("/api/summary/waiting/verdicts", post_waiting_verdicts, methods=["POST"]),
    Route("/api/summary/attention", get_attention_reviews, methods=["GET"]),
    Route("/api/summary/attention/reset", post_attention_reset, methods=["POST"]),
    Route("/api/summary/attention/result", post_attention_result, methods=["POST"]),
    Route("/api/summary/project/run", post_project_run, methods=["POST"]),
    Route("/api/summary/project/run/local", post_project_run_local, methods=["POST"]),
    Route("/api/summary/project/reset", post_project_reset, methods=["POST"]),
    Route("/api/summary/unattended", post_unattended, methods=["POST"]),
    Route("/api/summary/tasks/local", get_tasks_local, methods=["GET"]),
    Route("/api/summary/signins/local", get_signins_local, methods=["GET"]),
    Route("/api/summary/live/local", get_live_local, methods=["GET"]),
    Route("/api/summary/live", get_live, methods=["GET"]),
    Route("/api/summary/look", post_look, methods=["POST"]),
    Route("/api/summary/look/session", session_look, methods=["GET", "POST"]),
    Route("/api/summary/seen", post_seen, methods=["POST"]),
    Route("/api/summary/ask/{ask_id}/progress", post_progress, methods=["POST"]),
    Route("/api/summary/documents/local", get_documents_local, methods=["GET"]),
    Route("/api/summary/reviews/local", get_reviews_local, methods=["GET"]),
    Route("/api/summary/reviews", get_reviews_fleet, methods=["GET"]),
    Route("/summary", summary_page, methods=["GET"]),
]
routes = [Route(r.path, _saved_or_said(r.endpoint), methods=sorted(r.methods - {"HEAD"})) for r in routes]
