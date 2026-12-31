"""What people see of the watched mailboxes (mail_watch.py).

* ``GET /api/mail-watch/arrivals``: the records of the caller's organization.
  Never a word of a message.
* ``POST /api/mail-watch/arrivals/{key}/close {note}``: it is dealt with.
* ``GET /api/mail-watch/to-read``: for the operator alone, the text of the open
  messages they have to read themselves, taken from the mailbox when the page
  is opened and stored nowhere. Text only: no attachment, no picture, and
  no address that can be tapped. It is asked of whichever computer checks.
"""
from __future__ import annotations

import asyncio
import html
import logging
import time

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from agents.capabilities.mailbox.backend import api
from tools.dashboard import api_auth, mail_watch, remote_api
from tools.graph.schemas.mail_watch import ARRIVAL_SET_ID, CHILD_SAFETY, WATCH_SET_ID

logger = logging.getLogger(__name__)
_NO_STORE = {"Cache-Control": "no-store"}
SHOWN_MAX = 10
ASK_S = 30


def _org(request: Request) -> tuple[str | None, JSONResponse | None]:
    if (denied := api_auth.require_authenticated_api_caller(request)) is not None:
        return None, denied
    principal = api_auth.principal_from_request(request)
    if principal.kind is api_auth.ApiPrincipalKind.ORG_SESSION:
        return principal.org, None
    if not principal.global_authority:
        return None, JSONResponse({"error": "a session of the organization or the operator only"}, status_code=403)
    if org := request.query_params.get("org"):
        return org, None
    return None, JSONResponse({"error": "name the organization with ?org="}, status_code=400)


async def get_arrivals(request: Request) -> JSONResponse:
    org, refused = _org(request)
    if refused is not None:
        return refused
    rows = await asyncio.to_thread(mail_watch.Store().rows, ARRIVAL_SET_ID, "personal")
    return JSONResponse({"arrivals": [{"key": k, **r} for k, r in sorted(rows.items(), key=lambda x: -x[1]["at"]) if r["org"] == org]}, headers=_NO_STORE)


async def post_close(request: Request) -> JSONResponse:
    org, refused = _org(request)
    if refused is not None:
        return refused
    try:
        note = (await request.json())["note"]
    except (ValueError, KeyError, TypeError):
        note = None
    if not isinstance(note, str) or not note.strip():
        return JSONResponse({"error": "body must be {note}: what was done"}, status_code=400)
    principal = api_auth.principal_from_request(request)
    operator = principal.kind is api_auth.ApiPrincipalKind.OPERATOR_COOKIE
    try:
        row = await asyncio.to_thread(lambda: mail_watch.close(
            mail_watch.Store(), org, request.path_params["key"], note=note, now=time.time(), operator=operator,
            by="operator" if operator else str(principal.subject or "a session")))
    except LookupError:
        return JSONResponse({"error": "no such record"}, status_code=404)
    except PermissionError as exc:
        return JSONResponse({"error": str(exc)}, status_code=403)
    return JSONResponse(row)


def _operator_only(request: Request) -> JSONResponse | None:
    kinds = (api_auth.ApiPrincipalKind.OPERATOR_COOKIE, api_auth.ApiPrincipalKind.REMOTE_MACHINE)
    if api_auth.principal_from_request(request).kind in kinds:
        return None
    return JSONResponse({"error": "only the operator reads these messages, signed in to the dashboard"}, status_code=403, headers=_NO_STORE)


def _texts() -> list[dict]:
    """The open messages of this computer's mailboxes the operator has to read."""
    store, out = mail_watch.Store(), []
    for name, row in store.rows(WATCH_SET_ID, "machine").items():
        records = [(k, r) for k, r in store.rows(ARRIVAL_SET_ID, "personal").items()
                   if r["watch"] == name and r["kind"] in mail_watch.AT_ONCE_KINDS + mail_watch.AFTER_A_DAY_KINDS and r["state"] != "closed"]
        if not records:
            continue
        with api._Session(mail_watch.config(row)) as session:
            for key, record in sorted(records, key=lambda x: (x[1]["kind"] != CHILD_SAFETY, x[1]["at"]))[:SHOWN_MAX]:
                valid, uid = session.open(record["folder"]), record["uid"]
                shown = {"at": record["at"], "address": record["address"], "kind": record["kind"], "from": "", "subject": "", "text": None}
                got = mail_watch._parts(session.uid("FETCH", str(uid), "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT CONTENT-TYPE "
                                                    f"CONTENT-TRANSFER-ENCODING CONTENT-DISPOSITION)]<0.{mail_watch.HEAD_BYTES}>)")) \
                    if key == mail_watch.key_of(name, record["folder"], valid, uid) else []
                if got:
                    head = mail_watch._message(got[0])
                    shown |= {"from": mail_watch._header(head, "From")[:300], "subject": mail_watch._header(head, "Subject")[:300],
                              "text": mail_watch.first_text(session, uid, head) or ""}
                out.append(shown)
    return out


@remote_api.remote(remote_api.FLEET)
async def get_texts_here(request: Request) -> JSONResponse:
    if refused := _operator_only(request):
        return refused
    try:
        return JSONResponse({"messages": await asyncio.to_thread(_texts)}, headers=_NO_STORE)
    except (api.MailboxError, mail_watch.Failed) as exc:
        logger.warning("mail watch: the messages could not be read for the operator: %s", exc)
        return JSONResponse({"error": "unreadable"}, status_code=502, headers=_NO_STORE)


_PAGE = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Messages for you</title>
<style>:root{{color-scheme:light dark}}body{{font:16px/1.5 system-ui,sans-serif;max-width:42rem;margin:0 auto;padding:max(1rem,env(safe-area-inset-top)) 1rem 3rem}}
a{{display:inline-block;padding:.6rem 0;color:inherit}}h1{{font-size:1.3rem}}h2{{font-size:1rem;margin:2rem 0 .3rem}}p{{margin:.2rem 0}}
pre{{font:inherit;white-space:pre-wrap;overflow-wrap:anywhere;border-top:1px solid #8886;padding-top:.8rem}}</style>
<a href="/summary">Back to the front page</a><h1>Messages for you</h1>
<p>Only text is shown. Attachments stay in the mailbox and were not loaded. Do not open an address that a message reports.</p>{body}</html>"""
_HEADERS = {**_NO_STORE, "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
            "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}


def page(messages: list[dict], unread: bool) -> str:
    said = html.escape
    parts = [f"<h2>{said(mail_watch._when(m['at']))}, to {said(m['address'] or 'no named address')}</h2><p>By words alone: {said(mail_watch._CALLED[m['kind']])}</p>"
             + (f"<p>From: {said(m['from'])}</p><p>Subject: {said(m['subject'])}</p><pre>{said(m['text'] or 'This message has no readable text.')}</pre>"
                if m["text"] is not None else "<p>This message is no longer where it was in the mailbox.</p>") for m in messages]
    if len(messages) >= SHOWN_MAX:
        parts.append(f"<p>At most {SHOWN_MAX} messages of a mailbox are shown. Close these to see the next ones.</p>")
    if unread:
        parts.append("<p>A mailbox could not be read just now. Load this page again in a moment.</p>")
    return _PAGE.format(body="".join(parts) or "<p>No such message is open.</p>")


async def get_to_read(request: Request):
    if refused := _operator_only(request):
        return refused
    from tools.dashboard import fleet_machines

    async def ask(machine: dict):
        try:
            status, data, _record = await remote_api.call_json((remote_api.FLEET, machine["machine_pub"]), "GET", "/api/mail-watch/to-read-here", timeout=ASK_S)
            return data.get("messages") if status == 200 and isinstance(data, dict) else None
        except Exception:  # noqa: BLE001 -- a computer that is away has no answer now
            return None

    async def here():
        import json
        reply = await get_texts_here(request)
        return json.loads(reply.body).get("messages") if reply.status_code == 200 else None
    got = await asyncio.gather(here(), *(ask(m) for m in await asyncio.to_thread(fleet_machines.other_machines)))
    messages = sorted((m for part in got for m in part or []), key=lambda m: (m["kind"] != CHILD_SAFETY, m["at"]))
    # Another computer that is off, or has no such mailbox, is no fault when the messages are here.
    return HTMLResponse(page(messages, got[0] is None or not messages and None in got), headers=_HEADERS)


ROUTES = [
    Route("/api/mail-watch/arrivals", get_arrivals, methods=["GET"]),
    Route("/api/mail-watch/arrivals/{key}/close", post_close, methods=["POST"]),
    Route(mail_watch.READ_PAGE, get_to_read, methods=["GET"]),
    Route("/api/mail-watch/to-read-here", get_texts_here, methods=["GET"]),
]
