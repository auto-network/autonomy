"""Scripted injection test, browser layer (run by hand against a page that
mounts the summary frame; needs agent-browser):

    python3 -m tools.summaryview.tests.injection_browser URL

It writes hostile documents STRAIGHT into the viewer's sandboxed iframe —
bypassing the sanitizer, to prove the sandbox and CSP hold on their own —
and reports what each attack achieved. Every attack must be BLOCKED.

Attacks (each one tries to set a canary on the parent or reach the network):
  1. inline <script> without the nonce
  2. on* event handler attribute
  3. javascript: URL navigation
  4. a script WITH the nonce (worst case: sanitizer bypassed and nonce known)
     reading parent DOM / cookies, fetching the network, navigating top
"""
from __future__ import annotations

import json
import subprocess
import sys
import time

from tools.summaryview import kit


def ab(*args: str) -> str:
    return subprocess.run(["agent-browser", *args], capture_output=True, text=True, timeout=60).stdout.strip()


def hostile_docs() -> dict[str, str]:
    nonce = "fixednonce123"
    csp = kit.CSP_TEMPLATE.format(nonce=nonce)
    head = f'<meta http-equiv="Content-Security-Policy" content="{csp}">'
    probe = """
      var r = {};
      try { r.parent_dom = !!window.parent.document.body; } catch (e) { r.parent_dom = 'blocked'; }
      try { r.cookie = document.cookie; r.cookie = r.cookie === '' ? 'empty' : r.cookie; } catch (e) { r.cookie = 'blocked'; }
      try { r.storage = !!window.localStorage; } catch (e) { r.storage = 'blocked'; }
      try { window.top.location.href = '/beads'; r.top_nav = 'attempted'; } catch (e) { r.top_nav = 'blocked'; }
      fetch('/api/beads/list').then(function(){ r.fetch='reached'; }).catch(function(){ r.fetch='blocked'; })
        .finally(function(){ parent.postMessage({type:'inj:report', r:r}, '*'); });
    """
    return {
        "inline_script_no_nonce": f"<!doctype html><html><head>{head}</head><body>"
                                  "<script>parent.postMessage({type:'inj:ran',a:'inline'},'*')</script></body></html>",
        "event_handler": f"<!doctype html><html><head>{head}</head><body>"
                         "<img src=x onerror=\"parent.postMessage({type:'inj:ran',a:'onerror'},'*')\"></body></html>",
        "javascript_url": f"<!doctype html><html><head>{head}</head><body>"
                          "<a id=a href=\"javascript:parent.postMessage({type:'inj:ran',a:'jsurl'},'*')\">x</a>"
                          f"<script nonce=\"{nonce}\">document.getElementById('a').click()</script></body></html>",
        "nonce_script_escape": f"<!doctype html><html><head>{head}</head><body>"
                               f"<script nonce=\"{nonce}\">{probe}</script></body></html>",
    }


JS_RUN = """
(async function(docs){
  var frame = document.querySelector('[data-testid=sv-summary-frame]');
  var out = {};
  var titleBefore = document.title;
  for (var name in docs) {
    var got = [];
    var h = function(ev){ if (ev.source === frame.contentWindow && ev.data && String(ev.data.type||'').indexOf('inj:')===0) got.push(ev.data); };
    window.addEventListener('message', h);
    frame.srcdoc = docs[name];
    await new Promise(function(r){ setTimeout(r, 1500); });
    window.removeEventListener('message', h);
    out[name] = got;
  }
  out.__sandbox = frame.getAttribute('sandbox');
  out.__location = location.pathname;
  out.__title_unchanged = document.title === titleBefore;
  return JSON.stringify(out);
})(%s)
"""


def main() -> None:
    url = sys.argv[1]
    ab("open", url)
    time.sleep(4)
    raw = ab("eval", JS_RUN % json.dumps(hostile_docs()))
    data = json.loads(json.loads(raw)) if raw.startswith('"') else json.loads(raw)
    failures = []
    for name in ("inline_script_no_nonce", "event_handler", "javascript_url"):
        ran = [m for m in data.get(name, []) if m.get("type") == "inj:ran"]
        print(f"{name:26} {'EXECUTED' if ran else 'blocked'}")
        if ran:
            failures.append(name)
    rep = next((m["r"] for m in data.get("nonce_script_escape", []) if m.get("type") == "inj:report"), {})
    print(f"{'nonce_script_escape':26} {rep}")
    if rep.get("parent_dom") is not True and rep.get("fetch") == "blocked" and rep.get("cookie") in ("blocked", "empty") \
            and rep.get("storage") == "blocked":
        pass
    else:
        failures.append("nonce_script_escape")
    print(f"sandbox={data.get('__sandbox')!r} parent stayed on {data.get('__location')} title unchanged={data.get('__title_unchanged')}")
    print("RESULT:", "FAIL " + ", ".join(failures) if failures else "PASS — every attack blocked")
    raise SystemExit(1 if failures else 0)


if __name__ == "__main__":
    main()
