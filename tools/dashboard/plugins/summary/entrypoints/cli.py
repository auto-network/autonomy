"""``graph overview`` — a session's markdown overview, rendered as its summary view.

Mounted while the ``summary`` plugin is enabled. Every verb is one
authenticated call to the dashboard; the session is the bearer's, so a session
can only ever write its own overview.
"""
from __future__ import annotations

import argparse
import json
import os
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request


def _api():
    from tools.graph.cli import _bearer, _resolve_crosstalk_token
    base = os.environ.get("GRAPH_API", "https://localhost:8080")
    token = _resolve_crosstalk_token()
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    def call(method: str, path: str, body: dict | None = None) -> dict:
        req = urllib.request.Request(
            base + path, data=None if body is None else json.dumps(body).encode(), method=method,
            headers={"Content-Type": "application/json", **_bearer(token)})
        try:
            return json.loads(urllib.request.urlopen(req, timeout=60, context=ctx).read())
        except urllib.error.HTTPError as exc:
            try:
                detail = json.loads(exc.read()).get("error", "")
            except Exception:  # noqa: BLE001
                detail = ""
            print(f"graph overview: HTTP {exc.code} {detail}", file=sys.stderr)
            raise SystemExit(1)
        except urllib.error.URLError as exc:
            print(f"graph overview: dashboard unreachable: {exc.reason}", file=sys.stderr)
            raise SystemExit(1)
    return call


def cmd_areas(args) -> None:
    if not args.file:
        print(json.dumps(_api()("GET", "/api/summary/areas").get("areas") or {}, indent=1, ensure_ascii=False))
        return
    try:
        with (sys.stdin if args.file == "-" else open(args.file, encoding="utf-8")) as fh:
            body = json.load(fh)
    except (OSError, ValueError) as exc:
        print(f"graph overview areas: {exc}", file=sys.stderr)
        raise SystemExit(2) from None
    _api()("PUT", "/api/summary/areas", body)
    n = len(body.get("areas") or [])
    print(f"{n} areas are on the first card of the page" if n else "the areas are off the page")


def cmd_section(args) -> None:
    body = {"key": args.key, **({"name": args.name} if args.name is not None else {}), **({"into": args.into} if args.into is not None else {})}
    if len(body) == 1:
        print("graph overview section: --name NAME or --into KEY", file=sys.stderr)
        raise SystemExit(2)
    _api()("POST", "/api/summary/section", body)
    print(f"{args.key}: changed; the page follows shortly")


def cmd_set(args) -> None:
    if args.file and args.file != "-":
        with open(args.file, encoding="utf-8") as fh:
            text = fh.read()
    else:
        if sys.stdin.isatty():
            print("graph overview set: pipe the markdown in, or pass a file", file=sys.stderr)
            raise SystemExit(2)
        text = sys.stdin.read()
    out = _api()("PUT", "/api/summary/overview", {"markdown": text})
    status = out.get("status")
    if status == "stored":
        print(f"overview rev {out.get('rev')} stored; the summary view refreshes shortly")
    elif status == "unchanged":
        print(f"overview unchanged (rev {out.get('rev')})")
    elif status == "coalesced":
        print(f"overview coalesced; stored in {out.get('flush_in_s')}s ({out.get('absorbed')} writes absorbed)")
    else:
        print(json.dumps(out))


def cmd_show(args) -> None:
    out = _api()("GET", "/api/summary/overview")
    ov = out.get("overview")
    if not ov:
        print("no overview yet — write one with: graph overview set FILE")
        return
    if args.json_output:
        print(json.dumps(out, indent=2))
        return
    print(f"# rev {ov.get('rev')} · {ov.get('at')} · render {out.get('state')}\n")
    print(ov.get("markdown", ""))


def cmd_log(args) -> None:
    session = args.session or os.environ.get("AUTONOMY_SESSION") or ""
    if not session:
        print("graph overview log: --session required outside a session", file=sys.stderr)
        raise SystemExit(2)
    out = _api()("GET", f"/api/summary/session/{urllib.parse.quote(session)}/log")
    if args.json_output:
        print(json.dumps(out, indent=2))
        return
    t = out.get("totals") or {}
    print(f"{t.get('generations', 0)} generations · {t.get('keyframes', 0)} keyframes · "
          f"{t.get('deltas', 0)} deltas · {t.get('escalations', 0)} escalated · ${t.get('cost_usd', 0):.4f}")
    for g in out.get("generations", [])[: args.limit]:
        u = g.get("usage") or {}
        print(f"  #{g.get('gen'):<4} {g.get('mode'):<8} {g.get('outcome'):<9} rev {g.get('overview_rev'):<3} "
              f"{(g.get('model') or '-')[:32]:<32} {g.get('latency_ms', 0) / 1000:5.1f}s "
              f"{u.get('input_tokens', 0):>6}→{u.get('output_tokens', 0):<5} ${float(g.get('cost_usd') or 0):.4f}"
              + (f"  ! {g.get('error')[:60]}" if g.get("error") else ""))


# --------------------------------------------------------------------------
# graph ask — a question to the operator, answered from the summary page

ASK_VERBS = ("list", "withdraw", "keep", "progress", "adopt", "handover", "reply", "took", "checked", "page", "words", "check")


def _pairs(values, flag):
    out = {}
    for v in values or []:
        k, sep, rest = v.partition("=")
        if not sep or not k.strip():
            print(f"graph ask: {flag} takes ID=TEXT (got {v!r})", file=sys.stderr)
            raise SystemExit(2)
        out.setdefault(k.strip(), []).append(rest.strip())
    return out


def _build_ask(args) -> dict:
    if args.from_file:
        with open(args.from_file, encoding="utf-8") as fh:
            body = json.load(fh)
        if args.id:
            body["id"] = args.id
        return body
    if not args.words:
        print('graph ask: give the question, e.g. graph ask "Ship it today?" --why … --option yes="Ship it" …',
              file=sys.stderr)
        raise SystemExit(2)
    labels, texts = _pairs(args.option, "--option"), _pairs(args.text, "--text")
    thens, dones, steps = _pairs(args.then, "--then"), _pairs(args.done_title, "--done-title"), _pairs(args.step, "--step")
    options = []
    for oid, (label, *_rest) in labels.items():
        then = {"title": (thens.get(oid) or [""])[0], "done": (dones.get(oid) or [""])[0],
                "steps": steps.get(oid, []), "quiet": oid in (args.quiet or []), "final": oid in (args.final or [])}
        if then["quiet"] and not then["title"]:
            then["title"] = label
        item = {"id": oid, "label": label, "then": then}
        if texts.get(oid):
            item["text"] = texts[oid][0]
        options.append(item)
    body = {"ask": " ".join(args.words), "why": args.why or "", "default": args.default or "",
            "options": options, "look_first": bool(args.look_first), "section": args.section or "",
            "open": bool(args.open), "design": args.design or "", "changes": args.changes or "", "holds_up": args.holds_up or "",
            "needed_by": args.needed_by or "", "if_nothing": args.if_nothing or ""}
    if args.link:
        label, _, href = args.link.partition("=")
        body["link"] = {"label": label.strip(), "href": href.strip()}
    if args.id:
        body["id"] = args.id
    if args.peek:
        label, _, block = args.peek.partition("=")
        body["peek"] = {"label": label.strip(), "block": block.strip()}
    if args.detail:
        with open(args.detail, encoding="utf-8") as fh:
            body["detail"] = json.load(fh)
    return body


def _make_picture(revision: str | None) -> None:
    """Render the design's picture from here and upload it, without waiting:
    this container has a browser, the dashboard may not."""
    import shutil
    import subprocess
    if not revision:
        return
    if not shutil.which("agent-browser"):
        print("the design has no picture yet, and there is no browser here to make one; the card shows a titled link")
        return
    from tools.graph.cli import _resolve_crosstalk_token
    env = {**os.environ, "CROSSTALK_TOKEN": _resolve_crosstalk_token() or ""}
    subprocess.Popen(
        [sys.executable, "-m", "tools.dashboard.design_thumbnails", "--remote",
         os.environ.get("GRAPH_API", "https://localhost:8080"), "--revision", revision],
        env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    print("making the design's picture; it shows on the card in a few seconds")


GONE = {"question": "  (they dismissed the question: it isn't needed any more)", "dismissed": "  (no longer on their page: they dismissed it, or it was finished and made room)",
        "old": "  (more than a week old: no longer on their page)"}


def _print_progress(ask_id: str, out: dict) -> None:
    w, words = out.get("work") or {}, out.get("words") or {}
    print(f"card: {w.get('state')} — {w.get('title', '')}"
          + "".join(f"\n  [{x['state']}] {x['text']}" for x in w.get("steps") or []))
    st = words.get("status")
    if st == "returned":
        print("The state changed, but the words were sent back (once):")
        for n in words.get("notes", []):
            print("  - " + n)
        print("For example:")
        for k, v in (words.get("example") or {}).items():
            print(f"  --{k} \"{v}\"")
        print(f"Resend just the words: graph ask progress {ask_id} --headline \"…\" --detail \"…\"")
    elif st == "review" and not out.get("note"):
        print("words: with the librarian; they show in a moment, or come back to you once")
    elif st == "shown":
        print("words: on the card")
    if out.get("note"):
        print(out["note"])
    live = out.get("live") or {}
    if live.get("problem"):
        print("live: " + live["problem"])
    elif "reads" in live:
        r = live["reads"]
        print("live: " + (f"reads {r['done']} of {r['total']} now" if r and r["total"] else "running, no measure yet" if r
                          else "nothing to read right now; the ring shows as soon as there is"))


def _print_adopted(out: dict) -> None:
    """What the caller now carries on, in the order to deal with it."""
    cards = out.get("cards") or []
    waiting = [c for c in cards if c["state"] == "answered" and c["delivery"] != "delivered"]
    under_way = [c for c in cards if c["state"] == "answered" and c["delivery"] == "delivered" and c["work"] not in ("done", "failed")]
    still_open = [c for c in cards if c["state"] != "answered"]
    finished = len(cards) - len(waiting) - len(under_way) - len(still_open)
    if waiting:
        print("answers it never got; each reaches you in a moment, as a message:")
        for c in waiting:
            print(f"  {c['id']}  {c['ask']}")
    if under_way:
        print("answered, and not finished; carry on and report with graph ask progress ID:")
        for c in under_way:
            print(f"  {c['id']}  {c['ask']}\n      they said: {c['answer'][:300]}")
    if out.get("messages"):
        print("written to it, and not answered; reply with graph ask reply ID \"...\":")
        for m in out["messages"]:
            print(f"  {m['id']}  {m['text'][:300]}")
    if still_open:
        print("open on the operator's page; the answers come to you:")
        for c in still_open:
            print(f"  {c['id']}  {c['ask']}")
    if finished:
        print(f"finished: {finished}. If one is taken back, you are told.")
    if not cards and not out.get("messages"):
        print("it had nothing open; what the operator writes to it from now on comes to you")
    if out.get("busy"):
        print(f"{out['busy']} more in use just now; they follow within a minute (graph ask list)")


def _patch(commit: str) -> dict:
    """A commit by what it changes: its id is new after every rebase, this is not."""
    import subprocess
    try:
        sha = subprocess.run(["git", "rev-parse", "--verify", f"{commit}^{{commit}}"], capture_output=True, text=True, check=True).stdout.strip()
        shown = subprocess.run(["git", "show", sha], capture_output=True, check=True).stdout
        return {"id": sha, "patch": subprocess.run(["git", "patch-id", "--stable"], input=shown, capture_output=True, check=True).stdout.decode().split()[0]}
    except (OSError, subprocess.CalledProcessError, IndexError):
        print(f"graph ask took: {commit!r} is not a commit with changes in it, seen from here", file=sys.stderr)
        raise SystemExit(2)


def cmd_took(api, args) -> None:
    """graph ask took: name what the operator asked for, and say what it is linked to."""
    import re
    if args.words[1:] == ["list"]:
        for r in api("GET", "/api/summary/took").get("requests", []):
            print(f"  {r['id']}  {r['line']}\n            {r['stands']}" + ("  (say what it waits for, or link its task)" if r["bare"] else ""))
        return
    if len(args.words) != 2:
        print('graph ask took "short line" --words "the operator\'s sentence" [--message ID] [--for SESSION] [--bead ID] [--begun] [--waits-for TEXT] [--commit SHA]\n'
              "graph ask took ID [--bead ID | --no-task] [--begun] [--waits-for TEXT] [--commit SHA [--instead]] [--for SESSION] [--same-as ID] [--done --result TEXT] [--declined WHY | --no-longer WHY]\ngraph ask took list", file=sys.stderr)
        raise SystemExit(2)
    if bool(args.done) != bool(args.result):
        print("graph ask took: --done and --result go together: what did they get?", file=sys.stderr)
        raise SystemExit(2)
    body = _took_body(args)
    if re.fullmatch(r"[0-9a-f]{8}", args.words[1]):
        out = api("POST", f"/api/summary/took/{args.words[1]}", {**body, "line": args.title or ""})
    else:
        out = api("POST", "/api/summary/took", {**body, "line": args.words[1], "words": args.quote or "", "message": args.message or ""})
    print(f"{out['id']}  {out['line']}: {out['state']}" + (f"\n{out['note']}" if out.get("note") else ""))


def cmd_checked(api, args) -> None:
    """graph ask checked: they asked whether a line is still right. One sentence for them, and one of three."""
    if len(args.words) != 3 or bool(args.done) != bool(args.result):
        print('graph ask checked ID "one plain sentence for them" --still\n'
              'graph ask checked ID "..." (--commit SHA | --begun | --waits-for TEXT | --done --result TEXT)    what has changed\n'
              'graph ask checked ID "..." --no-longer "why, in a few words"', file=sys.stderr)
        raise SystemExit(2)
    if args.for_session:
        print("A check can't hand the line to another session. Answer it, or give it on with graph ask took ID --for SESSION.", file=sys.stderr)
        sys.exit(2)
    out = api("POST", f"/api/summary/took/{urllib.parse.quote(args.words[1])}/checked", {**_took_body(args), "line": args.title or "", "text": args.words[2], "still": bool(args.still)})
    print(f"{out['id']}  {out['line']}: {out['state']}\nyour sentence is on their page, and the check is done")


def _took_body(args) -> dict:
    return {"result": args.result or "", "bead": args.bead or "", "waits_for": args.waits_for or "", "declined": args.declined or "", "no_longer": args.no_longer or "", "begun": bool(args.begun), "instead": bool(args.instead), "no_task": bool(args.no_task), "session": args.for_session or "",
            "said_at": args.said_at or "", "same_as": args.same_as or "", "commits": [_patch(c) for c in args.commit or []]}


def cmd_ask(args) -> None:
    api = _api()
    verb = args.words[0] if args.words and args.words[0] in ASK_VERBS else None
    if verb == "list":
        for a in api("GET", "/api/summary/asks").get("asks", []):
            ans = a.get("answer") or {}
            work = ans.get("work") or {}
            tail = (f" → {ans.get('label') or ans.get('text', '')} [{ans.get('delivery')}, work {work.get('state')}]"
                    if a["state"] == "answered" else f" (returned {a['returns']}×)" if a.get("returns") else "")
            print(f"  {a['ask_id']:<32} {a['state']:<9} {a['ask'][:70]}{tail}" + GONE.get(a.get("gone") or "", ""))
        return
    if verb == "withdraw":
        print(json.dumps(api("POST", f"/api/summary/ask/{urllib.parse.quote(args.words[1])}/withdraw", {})))
        return
    if verb == "keep":
        if len(args.words) < 3:
            print('graph ask keep ID "what still waits for the answer"', file=sys.stderr)
            raise SystemExit(2)
        out = api("POST", f"/api/summary/ask/{urllib.parse.quote(args.words[1])}/keep", {"reason": " ".join(args.words[2:])})
        print(out.get("note") or ("kept; the operator's page stays as it is" if out["status"] == "kept" else f"not kept: it is {out['status']}"))
        return
    if verb in ("page", "words"):
        return cmd_page(api, args)
    if verb == "took":
        return cmd_took(api, args)
    if verb == "check":
        args.words = args.words[1:]
        out = api("POST", "/api/summary/ask/check", _build_ask(args))
        print({"clear": "clear: the librarian finds nothing wrong with it", "unclear": "not clear:"}.get(
            out["status"], "NOT CHECKED: the librarian is not available"))
        for n in out.get("notes", []):
            print("  - " + n)
        return
    if verb == "checked":
        return cmd_checked(api, args)
    if verb == "reply":
        if len(args.words) < 3:
            print('graph ask reply MESSAGE-ID "one to three plain sentences"', file=sys.stderr)
            raise SystemExit(2)
        design, link = getattr(args, "design", None), getattr(args, "link", None)
        if link:
            print("nothing was sent: a reply can't carry --link. Send a design or a deck with --design ID.", file=sys.stderr)
            raise SystemExit(2)
        out = api("POST", f"/api/summary/message/{urllib.parse.quote(args.words[1])}/reply",
                  {"text": " ".join(args.words[2:]), **({"design": design} if design else {})})
        if out.get("status") == "returned":
            print("not shown yet; put it differently (once):")
            for n in out.get("notes", []):
                print("  - " + n)
            if args.took:
                print("nothing was taken yet either; send --took again with the reply")
        else:
            print(out.get("note") or "your reply is on their page, under their message")
            for line in args.took or []:
                r = api("POST", "/api/summary/took", {"line": line, "message": args.words[1]})
                print(f"  {r['id']}  {r['line']}: {r['state']}")
            if args.took:
                print("They see that you heard these. Say what each waits for, or link its task: graph ask took ID --waits-for TEXT | --bead ID")
        return
    if verb in ("handover", "adopt") and len(args.words) < 2:
        print(f"graph ask {verb} " + ("NEW-SESSION" if verb == "handover" else "OLD-SESSION[@MACHINE]"), file=sys.stderr)
        raise SystemExit(2)
    if verb == "handover":
        out = api("POST", "/api/summary/handover", {"to": args.words[1]})
        n = out.get("named", 0)
        print(f"{args.words[1]} can now carry on for you: {n} question{'' if n == 1 else 's'}, and what the operator wrote to you.\n"
              f"Nothing moves until it runs: graph ask adopt {os.environ.get('AUTONOMY_SESSION', 'THIS-SESSION')}")
        return
    if verb == "adopt":
        _print_adopted(api("POST", "/api/summary/adopt", {"from": args.words[1]}))
        return
    if verb == "progress":
        if len(args.words) < 2:
            print("graph ask progress ID [--step N | --done --result TITLE | --failed WHY] --headline TEXT "
                  "--detail TEXT [--link LABEL=URL] [--title TEXT --plan STEP ...] [--by TEXT] [--yours]",
                  file=sys.stderr)
            raise SystemExit(2)
        body = {"done": bool(args.done), "failed": args.failed or "", "yours": bool(args.yours)}
        if args.step:
            try:
                body["step"] = int(args.step[-1])
            except ValueError:
                print("graph ask progress: --step takes the step number (1-based)", file=sys.stderr)
                raise SystemExit(2)
        for k in ("note", "by", "headline", "detail", "result", "title", "design", "live"):
            if getattr(args, k) is not None:
                body[k] = getattr(args, k)
        if args.plan:
            body["steps"] = args.plan
        if args.link:
            label, _, href = args.link.partition("=")
            body["link"] = {"label": label.strip(), "href": href.strip()}
        out = api("POST", f"/api/summary/ask/{urllib.parse.quote(args.words[1])}/progress", body)
        _print_progress(args.words[1], out)
        _make_picture(out.get("render"))
        return
    out = api("POST", "/api/summary/ask", _build_ask(args))
    st = out.get("status")
    if st == "returned":
        print(f"asked {out['ask']} · returned ({out['returns']}/2) — fix and resend with --id {out['ask']}:")
        for n in out.get("notes", []):
            print("  - " + n)
    else:
        print(f"asked {out.get('ask')} · {st}" + (" (librarian's edit)" if out.get("edited") else ""))
    _make_picture(out.get("render"))


def cmd_page(api, args) -> None:
    """graph ask page CARD DESIGN [--state NAME] | graph ask words CARD [PLACE "words" ...]"""
    verb, rest = args.words[0], args.words[1:]
    if not rest or (verb == "page" and len(rest) != 2) or (verb == "words" and len(rest) % 2 == 0):
        print('graph ask page CARD-ID DESIGN-ID [--state NAME]\n'
              'graph ask words CARD-ID                              how its words stand now\n'
              'graph ask words CARD-ID PLACE "new words" [PLACE "new words" ...]', file=sys.stderr)
        raise SystemExit(2)
    path = f"/api/summary/ask/{urllib.parse.quote(rest[0])}/page"
    if verb == "page":
        out = api("POST", path, {"design": rest[1], "state": args.state or ""})
        print(f"{out['status']}: the page is on the card. Its places and their words:")
    elif len(rest) == 1:
        out = api("GET", path)
        print(f"after change {out['n']}" + (f"; they put back: {', '.join(map(str, out['put_back']))}" if out["put_back"] else ""))
    else:
        out = api("POST", path, {"words": dict(zip(rest[1::2], rest[2::2]))})
        print(f"change {out['n']} is on the page" if out["status"] == "changed" else "nothing changed: the words are the same")
        return
    for place, words in out["words"].items():
        print(f"  {place}: {words}")


def cmd_look(args) -> None:
    api = _api()
    body = {k: getattr(args, k) for k in ("voice", "light", "warmth", "weight") if getattr(args, k) is not None}
    if args.undo:
        body = {"undo": True}
    out = api("POST", "/api/summary/look/session", body) if body else api("GET", "/api/summary/look/session")
    look = out.get("look") or {}
    print("the front page: " + (", ".join(f"{k} {look[k]}" for k in ("voice", "light", "warmth", "weight") if k in look)
                                or "its own look") + (" · graph look --undo takes the last change back" if look.get("undo") else ""))


def cmd_answers(args) -> None:
    out = _api()("POST", "/api/summary/answers", {})
    print("asked: a card on their front page. If they say yes, what they write on the overview comes to you, and you may answer with graph say.\n"
          "Don't ask them again; after a No only they can bring it back." if out.get("status") == "asked" else out.get("note") or out.get("error") or out.get("status"))


def cmd_say(args) -> None:
    api = _api()
    body = {"text": args.text, "more": args.more or "", "on": args.on or "", "how": "instead" if args.instead else ""}
    if args.read:
        with (sys.stdin if args.read == "-" else open(args.read, encoding="utf-8")) as fh:
            body["read"] = fh.read()
    seen = api("GET", "/api/summary/say/seen" + (f"?on={urllib.parse.quote(args.on)}" if args.on else "")).get("seen")
    if seen is False and not (args.instead or args.also):
        print("not said yet: they haven't seen your last line. Say it again with\n  --instead  if this replaces it\n  --also     if both matter")
        raise SystemExit(1)
    out = api("POST", "/api/summary/say", body)
    if out.get("status") == "returned":
        print("not said yet; put it differently (once):")
        for n in out.get("notes", []):
            print("  - " + n)
        raise SystemExit(1)
    print("on their page; " + ("they had seen your last line" if seen else "it replaces your last line" if seen is False and args.instead
                               else "your last line is still unseen above it" if seen is False else "it's your first there"))


def cmd_document(args) -> None:
    call = _api()
    if args.document_verb == "take":
        out = call("POST", f"/api/summary/document/{urllib.parse.quote(args.note)}/take", {})
        print(f"you answer for \u201c{out['title']}\u201d (version {out['version']}); what they say about it comes to you")
        if out.get("screen"):
            print("\n" + out["screen"])
        return
    if args.document_verb == "review":
        from tools.dashboard.plugins.summary.document_review import line
        out = call("GET", f"/api/summary/document/{urllib.parse.quote(args.note)}/review")
        print({"checked": "wording checked", "checking": "checking wording"}.get(out["state"], "wording not checked, or sentences open") + f": \u201c{out['title']}\u201d, "
              + (f"open: {len(out['findings'])}" if out["findings"] else "nothing open"))
        for f in out["findings"]:
            print(line(f))
        return
    if args.document_verb == "stays":
        out = call("POST", f"/api/summary/document/{urllib.parse.quote(args.note)}/stays", {"number": args.number, "why": args.why})
        print(f"the sentence stays; still open: {out['left']}")
        return
    if args.document_verb == "propose":
        out = call("POST", f"/api/summary/document/{urllib.parse.quote(args.note)}/propose",
                   {"before": args.before, "after": args.after, "why": args.why})
        print(f"{'in place of your last one there' if out['replaced'] else 'proposed'}; in \u201c{out['title']}\u201d now wait: {out['waiting']}. "
              f"They see old and new in the text and keep it or put it back. To give it to them: --link \"Read it=/graph/{out['note']}\"")
        return
    wording = None
    if args.wording is not None:
        wording = sys.stdin.read() if args.wording == "-" else open(args.wording, encoding="utf-8").read()
    out = call("POST", f"/api/summary/document/answer/{urllib.parse.quote(args.message)}",
               {"sentence": args.sentence, "sub": args.sub, "wording": wording, "paragraph": args.paragraph})
    if out.get("status") == "returned":
        print("not shown yet; put it differently (once):")
        for n in out.get("notes", []):
            print("  - " + n)
    else:
        print("they see it now" + (" with the new wording" if out.get("wording") else ""))


def register(sub) -> None:
    d = sub.add_parser("document", help="Talk with the operator about a document, from their front page")
    dv = d.add_subparsers(dest="document_verb", required=True)
    t = dv.add_parser("take", help="Answer for this note: what they say about it comes to you")
    t.add_argument("note")
    p = dv.add_parser("propose", help="Propose other words for a passage of a note; they see before and after in the text")
    p.add_argument("note")
    p.add_argument("--before", required=True, help="the words as they stand in the note's markdown")
    p.add_argument("--after", required=True, help="the words instead; '' takes them out")
    p.add_argument("--why", required=True, help="one sentence they read beside it")
    y = dv.add_parser("say", help="Answer what they said about a passage: one sentence, and the new wording if it should change")
    y.add_argument("message", metavar="MESSAGE-ID")
    y.add_argument("sentence")
    y.add_argument("--sub", default="", help="a quieter second line")
    y.add_argument("--wording", metavar="FILE", help="the whole passage reworded, in markdown; - reads stdin")
    y.add_argument("--paragraph", action="store_true", help="the wording takes the place of the whole paragraph, not only of what they chose")
    w = dv.add_parser("review", help="What the review of a note found against the rules for writing")
    w.add_argument("note")
    s = dv.add_parser("stays", help="Leave a sentence the review named, and say why")
    s.add_argument("note")
    s.add_argument("number", type=int)
    s.add_argument("why")
    for v in (t, p, y, w, s):
        v.set_defaults(func=cmd_document)

    y = sub.add_parser("say", help="Say one sentence to the operator on their front page")
    y.add_argument("text", help="one sentence, about 90 characters, never more than 120: one thing they should know now")
    y.add_argument("--more", help="a subtitle, about 140 characters, never more than 280")
    y.add_argument("--read", metavar="FILE", help="a long text in markdown behind it, opened with Read on ('-' = stdin)")
    y.add_argument("--on", metavar="CARD-ID", help="on a card of yours instead of the overview")
    g = y.add_mutually_exclusive_group()
    g.add_argument("--instead", action="store_true", help="replace your last line, which they haven't seen")
    g.add_argument("--also", action="store_true", help="add it although they haven't seen your last line")
    y.set_defaults(func=cmd_say)

    w = sub.add_parser("answers", help="Ask the operator whether you may answer them on the overview of their front page")
    w.add_argument("who", choices=["me"], help="yourself; nobody else can be proposed")
    w.set_defaults(func=cmd_answers)

    k = sub.add_parser("look", help="Show or change how the operator's front page looks (when they ask you to)")
    k.add_argument("--voice", choices=["warm", "clear", "lively"], help="the typeface of the headlines")
    k.add_argument("--light", type=float, metavar="0-1", help="0 dark, 1 light")
    k.add_argument("--warmth", type=float, metavar="0-1", help="0 cool, 1 warm")
    k.add_argument("--weight", type=float, metavar="0-1", help="0 light type, 1 heavy type")
    k.add_argument("--undo", action="store_true", help="take the last change back")
    k.set_defaults(func=cmd_look)

    p = sub.add_parser("overview", help="Your session's markdown overview → its summary view (summary plugin)")
    p.set_defaults(func=lambda _a: p.print_help())
    s = p.add_subparsers(dest="overview_subcmd")

    q = s.add_parser("set", help="Store a new overview revision (markdown from FILE or stdin)")
    q.add_argument("file", nargs="?", default="-")
    q.set_defaults(func=cmd_set)

    q = s.add_parser("show", help="Your newest overview revision")
    q.add_argument("--json", dest="json_output", action="store_true")
    q.set_defaults(func=cmd_show)

    q = s.add_parser("areas", help="The areas of what your organization works towards, as the first card of its page",
                     description="FILE: {title, under, day, areas: [{name, stands, state: threat|you|way|rest, session, ask: SESSION/ASK-ID, "
                                 "runs, built, missing, questions}]}. One session keeps them all; an empty list takes them off. Without FILE: what is kept now.")
    q.add_argument("file", nargs="?", help="JSON, or - for stdin")
    q.set_defaults(func=cmd_areas)

    q = s.add_parser("section", help="Rename a section of your organization's page, or put it into another one")
    q.add_argument("key", help="the section's group, e.g. front-page")
    q.add_argument("--name", help="its name on the page, at most 24 characters")
    q.add_argument("--into", metavar="KEY", help="it no longer has a section or a status of its own; '' takes it out again")
    q.set_defaults(func=cmd_section)

    q = s.add_parser("log", help="Generation log: keyframes, deltas, model, latency, tokens, cost")
    q.add_argument("--session")
    q.add_argument("--limit", type=int, default=30)
    q.add_argument("--json", dest="json_output", action="store_true")
    q.set_defaults(func=cmd_log)

    a = sub.add_parser(
        "ask", help="Ask the operator one question; it appears as a card on their summary page",
        description=("graph ask \"QUESTION?\" --why TEXT --option ID=LABEL [--then ID=TITLE --step ID=TEXT …] "
                     "--default ID   |   graph ask check \"QUESTION?\" [--why TEXT --option ID=LABEL --then ID=TITLE]: what the librarian says of a question you ask in a conversation; no card, nobody else sees it   |   graph ask list | withdraw ID | keep ID REASON | progress ID --step N/--done/--failed WHY "
                     "--headline TEXT --detail TEXT "
                     "| reply MESSAGE-ID TEXT [--took LINE ...] | took LINE --words TEXT | adopt OLD-SESSION | handover NEW-SESSION "
                     "| page CARD-ID DESIGN-ID [--state NAME]: a page they can talk about, on that card; it draws its words from its fixture "
                     "| words CARD-ID [PLACE \"new words\" ...]: how they stand, or other words for places of that page; plain text, never html"))
    a.add_argument("words", nargs="*", help="the question, or list / withdraw ID / keep ID REASON / progress ID / adopt SESSION")
    a.add_argument("--why", help="what the answer unblocks: two short lines (≤140 characters)")
    a.add_argument("--section", help="the page section it belongs to: two or three plain words, e.g. \"Front page\"")
    a.add_argument("--holds-up", metavar="SENTENCE", help="what stands still until this is answered (puts it first; one question at a time)")
    a.add_argument("--needed-by", metavar="TIME", help="when the answer is needed at the latest, in UTC: \"2026-12-25 15:00Z\"")
    a.add_argument("--option", action="append", metavar="ID=LABEL", help="an answer button (1–4)")
    a.add_argument("--text", action="append", metavar="ID=TEXT", help="the full answer the session receives")
    a.add_argument("--then", action="append", metavar="ID=TITLE", help="what happens after this answer")
    a.add_argument("--done-title", action="append", metavar="ID=TITLE", help="the card's title once that work is done")
    a.add_argument("--step", action="append", metavar="ID=TEXT|N",
                   help="a step that answer starts (repeat); with progress: the step now under way")
    a.add_argument("--quiet", action="append", metavar="ID", help="nothing follows this answer")
    a.add_argument("--final", action="append", metavar="ID", help="cannot be taken back once started")
    a.add_argument("--default", help="option id you act on without an answer")
    a.add_argument("--if-nothing", metavar="TEXT", help="for an open question: what you do when they would change nothing or have no answer")
    a.add_argument("--changes", metavar="TEXT", help="when a question was not shown because its answer changes nothing: what you do "
                                                     "under one answer and not under another")
    a.add_argument("--peek", metavar="LABEL=BLOCK", help="link on the card that opens a detail block")
    a.add_argument("--detail", metavar="FILE|TEXT",
                   help="JSON list of detail blocks (text, quotes, facts); with progress: a light paragraph, "
                        "120-400 characters: what you found or did, what it means for them, what's next")
    a.add_argument("--headline", help="progress: what is true now, one or two sentences (≤120 characters)")
    a.add_argument("--result", help="with --done: what the operator got (progress: the card's new title)")
    a.add_argument("--link", metavar="LABEL=URL", help="something to open, on the question or on a report: a page of the dashboard, a file of a session's output, or https. "
                                                         "It is looked at first; a picture is better shown with --design")
    a.add_argument("--design", metavar="ID", help="a design or deck to show as a picture that opens it, on the question "
                                                 "on a report or with a reply: its id or path; the rest comes from the dashboard")
    a.add_argument("--live", metavar="SOURCE[=REF]",
                   help="progress: where the card's ring reads how far the work is: tests, tests=RUN-ID, "
                        "setting=SET/KEY:DONE/TOTAL (two fields of that row, or a number for the total), or none")
    a.add_argument("--open", action="store_true",
                   help="an open question: no options, answered only in the operator's own words")
    a.add_argument("--title", help="progress: what the work is, for an answer in the operator's own words")
    a.add_argument("--plan", action="append", metavar="STEP", help="progress: a step of that work (repeat)")
    a.add_argument("--look-first", action="store_true", help="first tap opens the detail, second answers")
    a.add_argument("--state", metavar="NAME", help="page: the named state of the design's fixture to begin with (default: its first)")
    a.add_argument("--id", help="stable ask id (to resend a returned ask)")
    a.add_argument("--from", dest="from_file", metavar="FILE", help="the whole ask as JSON")
    a.add_argument("--took", action="append", metavar="LINE", help="reply: something they asked for in that message, in a short line of their words (repeat)")
    a.add_argument("--words", dest="quote", metavar="TEXT", help="took: the operator's own sentence, copied exactly")
    a.add_argument("--message", metavar="ID", help="took: the front page message it came from; its words are used")
    a.add_argument("--bead", metavar="ID", help="took: the task that does it")
    a.add_argument("--commit", action="append", metavar="SHA", help="took: the commit that finishes it (repeat); for work in several pieces link its task too. "
                        "It stays linked when landing gives it a new id")
    a.add_argument("--instead", action="store_true", help="took --commit: in place of the commits linked before (a rebase with conflicts changes what a commit does)")
    a.add_argument("--no-task", action="store_true", help="took ID: unlink its task, when that covers more than they asked for")
    a.add_argument("--waits-for", metavar="TEXT", help="took: what comes first, e.g. \"after the box\"")
    a.add_argument("--begun", action="store_true", help="took: it is being worked on, and with --commit: this is only a piece of it. "
                                                             "A task that is in progress says so by itself")
    a.add_argument("--for", dest="for_session", metavar="SESSION", help="took: the session that will do it, when that isn't you")
    a.add_argument("--said-at", metavar="TIME", help="took: when they said it, in UTC, if that was a while ago (a message knows its own time)")
    a.add_argument("--same-as", metavar="ID", help="took ID: it repeats that other request and is not shown on its own")
    a.add_argument("--declined", metavar="WHY", help="took: why it will not be done")
    a.add_argument("--no-longer", metavar="WHY", help="took ID, checked: they don't need it any more, and why; it leaves their list and stays closed")
    a.add_argument("--still", action="store_true", help="checked: the line is right as it stands")
    a.add_argument("--done", action="store_true", help="progress: the work is finished; took, with --result: done, for what needed no code and no task")
    a.add_argument("--failed", metavar="WHY", help="progress: the work stopped, and why")
    a.add_argument("--note", help=argparse.SUPPRESS)      # now --detail
    a.add_argument("--by", help="progress: who is working on it")
    a.add_argument("--yours", action="store_true", help="progress: this step waits on the operator")
    a.set_defaults(func=cmd_ask)
