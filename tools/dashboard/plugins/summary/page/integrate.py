"""Turn an accepted design export (main.html) into the served page.

    python3 -m tools.dashboard.plugins.summary.page.integrate MAIN.html "<design id and version>"

Each new design version is integrated the same way, so the served page stays
the accepted design verbatim apart from four edits, which this script makes
and checks (the fourth, an odd last answer button spanning the full width of
the full screen, was asked for in review on 2026-12-22):

1. delete the mockup's fake-work script (the last <script> that fills in
   SUMMARY_TRANSPORT when none is supplied);
2. track whether a card is being dragged;
3. hold SUMMARY_VIEW.replace() while the person is busy (dragging, a card
   open full screen, text in a box), keep their selection and the cards they
   dismissed, and apply only when something changed.
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

HOLD = """/* live updates never disturb the person (fix to the accepted mockup): a new
    state waits while a finger is down, a card is being dragged or turning (just
    tapped), a card is open full screen, or a text box has text; it keeps the selected organization and topic, keeps the
    cards this person dismissed, and applies only when something changed.
    Progress on an answered card goes through work(), which updates in place. */
 var queued=null,shown=JSON.stringify(state.orgs),down=0,acted=0;
 root.addEventListener('pointerdown',function(){down++},true);
 addEventListener('pointerup',function(){down=0},true);addEventListener('pointercancel',function(){down=0},true);
 root.addEventListener('click',function(){acted=Date.now()},true);
 function busy(){var i=$('.say input'),j=$('.foot input');return !!openAsk||dragging||down>0||Date.now()-acted<900||!!(i&&i.value.trim())||!!(j&&j.value.trim())}
 function applyQueued(){if(!queued||busy())return;var s=queued;queued=null;var sel=state.selected,o=s.orgs.find(function(x){return x.id===sel.org}),gone={};
   state.orgs.forEach(function(o){o.topics.forEach(function(t){t.asks.forEach(function(a){if(a.dismissed)gone[a.id]=1})})});
   s.orgs.forEach(function(o){o.topics.forEach(function(t){t.asks.forEach(function(a){if(gone[a.id])a.dismissed=true})})});
   if(o){s.selected={org:sel.org,topic:o.topics.some(function(t){return t.id===sel.topic})?sel.topic:o.topics[0].id}}
   state=s;drawTopics();draw()}
 setInterval(applyQueued,400);
 window.SUMMARY_VIEW={state:function(){return state},work:work,replace:function(s){var j=JSON.stringify(s.orgs);if(j===shown)return;shown=j;queued=JSON.parse(JSON.stringify(s));applyQueued()}};"""

EDITS = [
    (".foot form{grid-column:1/-1}",
     ".foot form{grid-column:1/-1}.foot>div>.opt:nth-last-child(2):nth-child(odd){grid-column:1/-1}"),
    ("if(!moved&&Math.abs(dx)>7&&Math.abs(dx)>Math.abs(e.clientY-y0)){moved=true;c.setPointerCapture(e.pointerId)}",
     "if(!moved&&Math.abs(dx)>7&&Math.abs(dx)>Math.abs(e.clientY-y0)){moved=true;dragging=true;c.setPointerCapture(e.pointerId)}"),
    ("function end(e){if(!on)return;on=false;if(!moved)return;",
     "function end(e){if(!on)return;on=false;dragging=false;if(!moved)return;"),
    ("var state=JSON.parse(JSON.stringify(window.FIXTURE)),front={},openAsk=null,openCard=null;",
     "var state=JSON.parse(JSON.stringify(window.FIXTURE)),front={},openAsk=null,openCard=null,dragging=false;"),
    ("window.SUMMARY_VIEW={state:function(){return state},work:work,replace:function(s){state=JSON.parse(JSON.stringify(s));drawTopics();draw()}};",
     HOLD),
]


def integrate(src: str, label: str) -> str:
    i, j = src.rfind("<script>"), src.rfind("</script>")
    fake = src[i:j + 9]
    if "SUMMARY_TRANSPORT)return" not in fake:
        raise SystemExit("integrate: the last script is not the mockup's fake work; refusing to guess")
    out = src[:i].rstrip() + "\n" + src[j + 9:]
    for old, new in EDITS:
        if out.count(old) != 1:
            raise SystemExit(f"integrate: expected exactly one {old[:60]!r}; the design changed shape")
        out = out.replace(old, new)
    head = (f"<!-- Accepted design {label}, served verbatim except four edits made by integrate.py:\n"
            "     the mockup's fake-work script is removed, card drags are tracked, live updates are held\n"
            "     while the person is busy, and an odd last answer button spans the full width. Production supplies window.FIXTURE and window.SUMMARY_TRANSPORT (seam.js). -->\n")
    return head + out.rstrip("\n") + "\n"


if __name__ == "__main__":
    src = Path(sys.argv[1]).read_text()
    (HERE / "summary-view.html").write_text(integrate(src, sys.argv[2]))
    print("wrote", HERE / "summary-view.html")
