"""The document view on the real message and note code, with a stand-in writer
and stores that go away with the process. Started by document.cjs; prints its
address. Everything in the document is invented."""
import asyncio
import json
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

HOME = tempfile.TemporaryDirectory()
os.environ["AUTONOMY_ORGS_DIR"] = HOME.name + "/orgs"
for name in ("GRAPH_DB", "GRAPH_ORG", "GRAPH_API"):
    os.environ.pop(name, None)
PAGE = Path(__file__).resolve().parents[2] / "page"
sys.path.insert(0, str(Path(__file__).resolve().parents[6]))

import uvicorn  # noqa: E402
from starlette.applications import Starlette  # noqa: E402
from starlette.responses import HTMLResponse, JSONResponse, Response, StreamingResponse  # noqa: E402
from starlette.routing import Route  # noqa: E402

from tools.dashboard import store_saves  # noqa: E402
from tools.dashboard.plugins.summary import documents, messages, runtime  # noqa: E402
from tools.graph import ops  # noqa: E402
from tools.graph.db import GraphDB  # noqa: E402

TEXT = """## Closing the workshop

Read this once before your first evening. It takes about a minute, and it saves the next person an hour.

The keys are in [the second drawer](/graph/NOTE2) now. Ask graph://NOTE2 or https://library.example/keys first.

1. **Check the kiln.** Its door sticks in winter, so push until you hear the latch. If it won't close, call the desk with `desk 4` and wait. Never leave it warm and open.
2. **Lock both doors.** The side door is the one people forget. Try the handle after you turn the key. Then try it again.
3. **Leave a note.** Say what broke and what ran out. Someone will read it before nine.

| Day | Who |
|---|---|
| Friday | Sam, see [the plan](https://library.example/plan) |

| Door | Where it leads |
|---|---|
| Side | `https://library.example/a/very/long/address/with/no/place/to/break/anywhere/at/all` |

| A | B | C | D |
|---|---|---|---|
| quite-a-long-unbroken-word-here | another-long-unbroken-word-here | a-third-long-unbroken-word-here | and-a-fourth-unbroken-word-here |

```
desk 4
  after nine
```

![The bench](graph://aaaaaaaa-001) ![The door](graph://aaaaaaaa-002)

[The new shelf](/design/3c7e290b-509e-488c-b04f-ed16569efbdf)
"""
PLAN = {"at length": ("Start with the kiln: it is the one thing that can hurt somebody, and new people forget it most often of all.",
                      "The doors come after that, since the desk can see them from outside. The note stays last, because it is about the evening as a whole, and somebody reads it before nine.", None),
        "warmer": ("It sounds like help now, not a warning.", "I kept the part about the latch.",
                   "Its door sticks in winter, so give it a good push and listen for the **latch**."),
        "three": ("Three short ones.", "", "Say what broke. Say what ran out. Say it plainly."),
        "whole rule": ("The rule in one breath.", "", "**Leave a note.** What broke, what ran out: somebody reads it before nine."),
        "paragraph": ("Two parts now.", "", "**Somebody reads it.**\n\nThat is before nine."),
        "short": ("Half the words, same job.", "", "Its door sticks, so push until it latches.")}
S = {"live": True, "delay": 0.25}


def deliver(_ref, text, cid):
    S["heard"] = text
    if not S["live"]:
        return False

    wait = S["delay"]

    def answer():
        time.sleep(wait)
        said = text.split("They said: ")[1].split("\n")[0].lower()
        sentence, sub, wording = next((v for k, v in PLAN.items() if k in said), ("The desk answers until ten.", "", None))
        S["docs"].answer("autonomy", cid.rpartition(":")[2], S["docs"].writer("autonomy", S["note"]), sentence=sentence, sub=sub, wording=wording, paragraph="whole rule" in said)
    threading.Thread(target=answer, daemon=True).start()
    return True


def start():
    GraphDB.create_org_db("autonomy").close()
    service = messages.MessageService(runtime.MemorySetStore("SessionMessageV1"),
                                      runtime.MemorySetStore("SessionMessageReplyV1"), deliver=deliver)
    service.compose["passage"] = documents.compose
    S["docs"] = documents.DocumentService(
        service, runtime.MemorySetStore("DocumentWriterV1"), read=lambda org, note: ops.note_document(note, org=org),
        suggest=ops.suggest_wording, keep=ops.keep_suggestion, undo=ops.undo_suggestion, me=lambda _org: "op", aloud=lambda: S.get("aloud", False), ended=lambda _ref: not S["live"] and S.get("gone", False),
        starting=lambda _ref: S.get("starting", False), reviewed=lambda _org, _document: S.get("review", ""))
    second = ops.create_note("## The drawer\n\nIt sticks a little.\n", org="autonomy")["id"]
    S["note"], S["second"] = ops.create_note(TEXT.replace("NOTE2", second), org="autonomy")["id"], second
    S["docs"].take("autonomy", S["note"], "w@a")


def source():
    return ops.note_document(S["note"], org="autonomy")["source"]


def front_page():
    """The real front page, with one card that links the document."""
    at = "2026-12-22T22:00:00Z"
    ask = {"id": "q", "ask": "Are the closing rules right?", "why": "New volunteers read them first.", "default": "y",
           "ref": {"kind": "session", "ref": "s@a"}, "link": {"label": "Read it", "href": f"/graph/{'00000000-0000-4000-8000-000000000000' if S['card'] == 'gone' else S['note'][:12]}"} if S.get("card") else
                   {"label": "Read it and talk it over", "href": f"/summary?document={S['note']}"},
           "options": [{"id": "y", "label": "Yes", "then": {"title": "Using them", "steps": []}}, {"id": "n", "label": "Not yet", "then": {"title": "Waiting", "steps": []}}]}
    topic = {"id": "a", "label": "Desk", "title": "Desk", "now": "", "source": {"kind": "session", "ref": "s@a"}, "asks": [ask]}
    return {"version": "x", "generated_at": at, "selected": {"org": "o", "topic": "a"},
            "orgs": [{"id": "o", "name": "Library", "updated_at": at, "messages": [], "topics": [topic]}]}


async def picture(request):
    return Response('<svg xmlns="http://www.w3.org/2000/svg" width="300" height="600"><rect width="300" height="600" fill="#357"/></svg>', media_type="image/svg+xml")


async def page(request):
    late = "late" in request.query_params                   # the document is here before the page knows what it shows
    return HTMLResponse(
        '<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
        "<script>window.SPOKEN=[];window.TOUCHED=0;window.HUSHED=0;window.VOICES=[{name:'Far',lang:'en-US',localService:false,default:true},{name:'Near',lang:'en-GB',localService:true}];"
        "window.SpeechSynthesisUtterance=function(t){this.text=t};Object.defineProperty(window,'speechSynthesis',{value:{getVoices:()=>VOICES,"
        "speak:u=>{TOUCHED++;SPOKEN.push((u.volume===0?'silent':u.text)+'/'+(u.voice||{}).name);window.NOW=u},cancel:()=>{TOUCHED++;HUSHED++}}});"
        "window.ERR=[];onerror=function(m,s,l){ERR.push(m+':'+l)};window.SUMMARY_TRANSPORT={upload:(to,f)=>new Promise(r=>"
        "setTimeout(()=>r(window.FAIL?Promise.reject(1):{name:f.name,path:'/up/'+f.name,rel_path:'uploads/'+f.name,mime:f.type,session:to}),200))};"
        + ("setTimeout(()=>{window.FIXTURE=" if late else "window.FIXTURE=") + json.dumps(front_page()) + ("},3000)" if late else "") + '</script><script src="/document.js"></script>' + (PAGE / "summary-view.html").read_text())


async def script(_request):
    return Response((PAGE / "document.js").read_text(), media_type="text/javascript")


async def read(request):
    if request.path_params["note"].startswith("00000000"):
        return JSONResponse({"error": "not here"}, status_code=404)
    return JSONResponse({**await asyncio.to_thread(S["docs"].view, "autonomy", request.path_params["note"], lambda _ref: "The keeper"), "aloud": S.get("aloud", False),
                         **({"theirs": True, "writer": None} if S.get("card") == "theirs" else {})})


async def speech(request):
    S["aloud"] = (await request.json())["aloud"]
    return JSONResponse({"aloud": S["aloud"]})


async def say(request):
    body = await request.json()
    out = await asyncio.to_thread(lambda: S["docs"].say("autonomy", request.path_params["note"], by="op", machine_tag="t", **body)
                                  if not body.pop("everything", False) else S["docs"].say_of_all("autonomy", request.path_params["note"], by="op", machine_tag="t", **body))
    return JSONResponse(out, status_code={"changed": 409, "rejected": 400}.get(out["status"], 200))


async def attend(request):
    S["asked"] = S.get("asked", 0) + 1
    body = await request.json()
    await asyncio.sleep(S.get("slow", 0))

    def start(_org, _document):
        if S.get("cannot"):
            raise documents.CantStart("No session can answer you here.")
        S.update(live=False, starting=not S.get("dies"), gone=bool(S.get("dies")), starts=S.get("starts", 0) + 1)
        return "new@a"
    S["ask"] = body.get("ask")
    return JSONResponse(out := await asyncio.to_thread(lambda: S["docs"].attend("autonomy", request.path_params["note"], start, anew=body.get("anew") is True)),
                        status_code=200 if out["status"] == "ok" else 409)


NOT_SAVED = store_saves.CLOCKS_DIFFER.format("5 seconds")


async def decide(request):
    body = await request.json()
    if S.get("refuse"):
        return JSONResponse({"error": NOT_SAVED}, status_code=503)
    out = await asyncio.to_thread(lambda: S["docs"].decide("autonomy", request.path_params["note"], body["message"], keep=body["keep"]))
    return JSONResponse(out, status_code={"conflict": 409, "missing": 404}.get(out["status"], 200))


async def undo(request):
    body = await request.json()
    return JSONResponse(await asyncio.to_thread(lambda: S["docs"].undo("autonomy", request.path_params["note"], body["comment"])))


async def act(request):
    """What the dashboard does with a session's own proposal (/api/graph/suggestion)."""
    does = {"keep": ops.keep_suggestion, "put-back": ops.put_back_suggestion, "undo": ops.undo_suggestion}[request.path_params["action"]]
    return JSONResponse(await asyncio.to_thread(lambda: does(request.path_params["id"], org="autonomy")))


async def control(request):
    q = request.query_params
    if "live" in q:
        S["live"] = q["live"] == "1"
    if "gone" in q:
        S["gone"] = q["gone"] == "1"
    if "slow" in q:
        S["slow"] = float(q["slow"])
    if "card" in q:
        S["card"] = q["card"]
    if "dies" in q:                         # every session ends as soon as it is started
        S["dies"] = q["dies"] == "1"
    if "review" in q:
        S["review"] = q["review"]
    if "cannot" in q:
        S["cannot"] = q["cannot"] == "1"
    if "runs" in q:                         # the session that was starting is there now
        S.update(live=True, starting=False)
        await asyncio.to_thread(S["docs"].bring, "autonomy", S["note"])
    if "refuse" in q:
        S["refuse"] = q["refuse"] == "1"
    if "delay" in q:
        S["delay"] = float(q["delay"])
    if "propose" in q:
        old, new, why = q["propose"].split("|")
        S["proposed"] = await asyncio.to_thread(lambda: S["docs"].propose("autonomy", S["note"], "w@a", before=old, after=new, why=why))
    if "edit" in q:
        old, new = q["edit"].split("|")
        await asyncio.to_thread(lambda: ops.update_note(S["note"], source().replace(old, new), org="autonomy"))
    return JSONResponse({"source": source(), "heard": S.get("heard"), "asked": S.get("asked", 0), "starts": S.get("starts", 0), "aloud": S.get("aloud", False), "proposed": S.get("proposed"), "note": S["note"], "second": S["second"], "ask": S.get("ask")})


async def events(_request):
    async def none():
        while True:
            yield "event: ping\ndata: {}\n\n"
            await asyncio.sleep(5)
    return StreamingResponse(none(), media_type="text/event-stream")


app = Starlette(routes=[
    Route("/", page), Route("/summary", page), Route("/api/attachment/{id}", picture), Route("/document.js", script), Route("/control", control), Route("/api/events", events),
    Route("/api/summary/document/{note}", read), Route("/api/summary/document/{note}/say", say, methods=["POST"]),
    Route("/api/summary/document/speech", speech, methods=["POST"]),
    Route("/api/summary/document/{note}/attend", attend, methods=["POST"]),
    Route("/api/summary/document/{note}/decide", decide, methods=["POST"]),
    Route("/api/graph/suggestion/{id}/{action}", act, methods=["POST"]),
    Route("/api/summary/document/{note}/undo", undo, methods=["POST"])])

if __name__ == "__main__":
    start()
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    print(json.dumps({"url": f"http://127.0.0.1:{listener.getsockname()[1]}"}), flush=True)
    uvicorn.Server(uvicorn.Config(app, log_level="error")).run(sockets=[listener])
