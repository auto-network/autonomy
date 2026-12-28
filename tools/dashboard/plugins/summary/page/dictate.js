/* Talking to the front page: a microphone in each text box.
 *
 * The words come from the app's own voice capsule (Autonomy.voice, in the page
 * that hosts this one); there is no second microphone or connection. While a
 * box listens it holds the capsule's controls and the capsule is off screen, so
 * there is one microphone to see: this one, red while it listens. It is also
 * the only sign of listening, so covering it stops it. The words go only where
 * this box sends them, and only when the person presses Send. Same contract as
 * Mission Control's answer box (graph://2075c1d3-493).
 *
 * What was said is never lost: every change is in the box at once, the box's
 * draft belongs to its section or question, and drafts are kept on this device
 * until sent. They are an unsent keystroke buffer of one browser, which is why
 * they are not a Setting.
 */
(function () {
  'use strict';
  var STORE = 'autonomy.frontPage.drafts', KEEP_MS = 2 * 864e5, TAIL_MS = 600, COVERED_MS = 1000;
  var KEYS = '<i><svg viewBox="0 0 24 24" aria-hidden="true"><rect x="2.5" y="6" width="19" height="12" rx="2.5"/><path d="M6 10h.01M9.5 10h.01M13 10h.01M16.5 10h.01M8 14h8"/></svg></i>';
  var ICON = '<i><svg viewBox="0 0 24 24" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3"/></svg></i>';
  var CSS = '#sv .mic{flex:none;width:48px;height:48px;display:none;place-items:center;border-radius:24px;touch-action:manipulation}'
    + '#sv .can-talk .mic{display:grid}#sv .can-talk .send{margin-left:-6px}'
    + '#sv .mic i{width:36px;height:36px;border-radius:36px;display:grid;place-items:center;color:#a4a9b0;transition:background .15s,color .15s}'
    + '#sv .mic svg{width:21px;height:21px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}'
    + '#sv .talking{box-shadow:inset 0 0 0 1.5px oklch(.68 .19 25)}'
    + '#sv .talking .mic i{background:oklch(.62 .2 25);color:#fff}'
    + '#sv .talking.waiting .mic i{animation:sv-mic 1s ease-in-out infinite}@keyframes sv-mic{50%{opacity:.45}}'
    + '#sv .tx[data-voice]:empty:before{content:attr(data-voice)}'
    + '#sv .keys,.grip_,.name_{display:none}#sv .ed:not(.row_) .clip_{flex:1;min-width:0;display:flex}'
    + '#sv .ed.row_{display:grid;grid-template-columns:auto minmax(0,1fr) auto auto auto;align-items:center;gap:0;cursor:default;position:relative}'
    + '#sv .row_ .lost_{grid-row:2;grid-column:1/-1;padding:10px 18px 0}#sv .row_ .strip{grid-row:3;grid-column:1/-1;order:0}#sv .row_ .grip_{display:block;grid-row:1;grid-column:1/-1;height:0;overflow:hidden;touch-action:none;cursor:ns-resize}#sv .row_.top_ .grip_{height:26px}#sv .row_.top_:not(.words):not(.has) .grip_{height:38px}#sv .row_:not(.words) .grip_:before{visibility:hidden}#sv .clr_{display:none;position:absolute;right:4px;top:-8px;height:44px;min-width:60px;padding:0 14px;font-size:15px;font-weight:550;color:var(--sub,var(--soft));touch-action:manipulation}#sv .row_:is(.has,.undo_):not(.sending) .clr_{display:block}#sv .row_.undo_ .clr_{color:var(--ink);font-weight:650}#sv.glide{transition:padding-bottom .16s ease-out}#sv.glide .row_ :is(.clip_,.grip_){transition:height .16s ease-out,margin .16s ease-out}.grip_:before{content:"";display:block;width:38px;height:4px;border-radius:4px;margin:7px auto 0;background:currentColor;opacity:.34}'
    + '#sv .row_ .clip_{grid-row:4;grid-column:1/-1;overflow:hidden;height:0;touch-action:none}#sv .row_.over .clip_,#sv .row_.typing .clip_{touch-action:pan-y}'
    + '#sv .row_ .tx{box-sizing:border-box;height:100%;min-height:0;max-height:none;width:100%;padding:4px 18px 0!important;overflow:hidden;user-select:none;-webkit-user-select:none;cursor:default}#sv .row_.over .tx,#sv .row_.typing .tx{overflow-y:auto}#sv .row_.typing .tx{user-select:text;-webkit-user-select:text;cursor:text}#sv .row_ .tx:empty:before{content:none}'
    + '#sv .row_.cut .tx{-webkit-mask:linear-gradient(transparent,#000 24px);mask:linear-gradient(transparent,#000 24px)}'
    + '#sv .row_ .pic,#sv .row_ .name_,#sv .row_ .keys,#sv .row_ .mic,#sv .row_ .send{grid-row:5;margin:0}#sv .row_ .pic{grid-column:1}#sv .row_ .name_{grid-column:2;display:block;padding:12px 6px;font-size:16px;line-height:24px;color:var(--sub,var(--soft));white-space:nowrap;overflow:hidden;text-overflow:ellipsis;touch-action:none;user-select:none;-webkit-user-select:none}'
    + '#sv .row_ .keys{grid-column:3;display:grid;width:48px;height:48px;place-items:center;touch-action:manipulation}#sv .row_ .mic{grid-column:4}#sv .row_ .send{grid-column:5}#sv .keys i{width:36px;height:36px;border-radius:36px;display:grid;place-items:center;color:var(--soft)}#sv .keys svg{width:22px;height:22px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}#sv .typing .keys i{background:var(--ink);color:var(--bg)}'
    + '#sv .row_.waiting:not(.trouble) .mic i{background:none;color:oklch(.72 .17 25);box-shadow:inset 0 0 0 2px oklch(.68 .19 25)}#sv .row_.trouble .mic i{background:oklch(.8 .15 75);color:#1b1406;position:relative;animation:none}#sv .row_.trouble .mic i:after{content:"!";position:absolute;right:-3px;top:-4px;width:16px;height:16px;border-radius:16px;background:#1b1406;color:oklch(.86 .15 75);font:700 12px/16px system-ui;text-align:center}'
    + '#sv .ed.wide_:not(.row_){flex-wrap:wrap;row-gap:0;justify-content:flex-end}#sv .ed.wide_:not(.row_) .pic{margin-right:auto}#sv .ed.wide_:not(.row_) .clip_{order:-1;flex:1 0 100%}'
    + '#sv .ed.wide_:not(.row_) .tx{order:-1;flex:1 0 100%;box-sizing:border-box;min-height:24px;margin-top:12px;padding:0 18px}'
    + '#sv .row_.tapped_ .send i{animation:sv-mic .8s ease-in-out infinite;transform:scale(.92)}'
    + '@media(max-width:899px){#sv:has(.say .row_) .sheet:not(.open)~.toast{bottom:calc(var(--bar,74px) + 4px)}}'
    + '@media(prefers-reduced-motion:reduce){#sv .talking.waiting .mic i{animation:none;opacity:.6}}';

  var said = null, capture = null, giveBack = null, drafts = null, saved = '', say = function () {};

  // ---- the app that hosts this page --------------------------------------
  function context() {
    try {
      var win = window, frames = [];
      for (var i = 0; i < 6; i++) {
        var A = win.Autonomy;
        if (A && A._activePluginId === 'summary' && A.voice && win.Alpine) {
          return { root: win, api: A.voice, voice: win.Alpine.store('voice'), mic: A.voiceCapture || {}, frames: frames };
        }
        if (win.parent === win || !win.frameElement) return null;
        frames.push(win.frameElement); win = win.parent;
      }
    } catch (e) { /* not our own app: no voice */ }
    return null;
  }
  function available() { var c = context(); return !!(c && c.voice && c.voice.enabled); }
  function visible(c) {
    return !document.hidden && c.root.Autonomy._activePluginId === 'summary'
      && c.frames.every(function (f) { return f.isConnected && f.getClientRects().length; });
  }
  function owns(c) {
    var k = c.voice.surfaceClaim;
    return c.voice.boundSessionId === c.session && !!k && k.claimId === c.claimId && k.pluginId === 'summary';
  }

  // ---- drafts on this device ---------------------------------------------
  function restore(into) {
    drafts = into;
    try {
      var all = JSON.parse(localStorage.getItem(STORE) || '{}'), now = Date.now();
      Object.keys(all).forEach(function (k) {
        if (now - all[k].at < KEEP_MS && all[k].text && !into[k]) into[k] = all[k].text;
      });
    } catch (e) { /* unreadable: nothing to restore */ }
    saved = JSON.stringify(into);
  }
  function save() {
    if (!drafts) return;
    var now = JSON.stringify(drafts); if (now === saved) return;
    try {
      var old = JSON.parse(localStorage.getItem(STORE) || '{}'), out = {};
      Object.keys(drafts).forEach(function (k) {
        if (!String(drafts[k] || '').trim()) return;
        out[k] = old[k] && old[k].text === drafts[k] ? old[k] : { text: drafts[k], at: Date.now() };
      });
      var c = context(), on = c && c.api.carried && c.api.carried();
      if (on) [on.key].concat(Object.keys(on.beside || {})).forEach(function (k) { if (old[k]) out[k] = old[k]; else delete out[k]; });        // the app keeps those (voice-store.js)
      localStorage.setItem(STORE, JSON.stringify(out)); saved = now;
    } catch (e) { /* storage full or off: the draft is still in the box */ }
  }

  // ---- how it looks ------------------------------------------------------
  function status(c) {
    if (c.ending) return ['Finishing…', true];
    if (c.voice.connState === 'reconnecting') return ['Reconnecting. Your words are kept.', true];
    if (c.voice.effectiveState === 'listening') return ['Listening…', false];
    return ['Getting the microphone…', true];
  }
  function paint(box) {
    var on = !!capture && capture.box === box, s = on ? status(capture) : null, b = box.mic;
    box.classList.toggle('talking', on); box.classList.toggle('waiting', on && s[1]);
    b.setAttribute('aria-pressed', on); b.setAttribute('aria-label', on ? 'Pause dictation. ' + s[0] : 'Dictate');
    if (box.row) { rowPaint(box, on, s); return; }
    if (on) box.box.dataset.voice = s[0]; else delete box.box.dataset.voice;
  }

  /* Whether something is over the box's microphone, here or in the app around
     this page, or it has left the page's window. */
  function covered(c) {
    var r = c.box.mic.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
    if (!r.width || x < 0 || y < 0 || x > innerWidth || y > innerHeight) return true;
    var top = document.elementFromPoint(x, y);
    if (top && !c.box.contains(top)) return true;
    return c.frames.some(function (f) {
      var at = f.getBoundingClientRect(); x += at.left + f.clientLeft; y += at.top + f.clientTop;
      var over = f.ownerDocument.elementFromPoint(x, y);
      // The app's menu is opened to talk about what stands beside it: it covers nothing.
      return !!over && over !== f && !over.closest('#app-menu, #sidebar-overlay, .voice-capsule');   // nothing there: the keyboard has moved the window
    });
  }

  /* ---- Send waits for the last word, with the row only ----
     What was said right before the tap isn't written yet: the recogniser needs a moment. So Send waits for it, if anything was heard just before,
     and never longer than TAIL_MS. Whom it goes to is fixed at the tap. Whatever else is touched meanwhile sends what stands there at once; words
     that come after that go back into the box they were spoken in. The microphone starts and stops as it does without this. */
  // A result holds what was said up to 75 ms before its pass, plus the way there and back: one that comes PASS_MS after the last sound has it all.
  var HEARD_MS = 600, PASS_MS = 300;
  // Listens in on the pieces of sound the engine sends anyway: when was the last one that wasn't quiet? Nothing is added to the microphone.
  function ear(c) {
    var node = c.mic._state && c.mic._state.workletNode, port = node && node.port;
    if (!port || port === c.port || !port.addEventListener) return;
    if (c.deaf) c.deaf();
    var f = function (e) {
      var d = e.data || {}; if (d.type !== 'audio' || !(d.buffer instanceof ArrayBuffer) && !(d.buffer && d.buffer.byteLength)) return;
      var a = new Int16Array(d.buffer), n = 0, i; for (i = 0; i < a.length; i++) n += a[i] * a[i];
      var loud = Math.sqrt(n / (a.length || 1)) / 32768; c.floor = Math.min(loud, (c.floor === undefined ? .01 : c.floor) * 1.005);
      c.piece = Date.now(); if (loud > Math.max(.004, c.floor * 2.5)) c.sound = c.piece;
    };
    port.addEventListener('message', f); c.port = port; c.deaf = function () { port.removeEventListener('message', f); c.deaf = null; };
  }
  function justHeard(c) {
    var now = Date.now();
    return c.piece && now - c.piece < 500 ? now - (c.sound || 0) < HEARD_MS : now - (c.changed || 0) < 1000;       // no sound to go by: by the words
  }
  function tapped(box, e) {
    var c = capture;
    if (c.tap && !c.tap.gone) { e.preventDefault(); e.stopImmediatePropagation(); return; }                        // one tap, one message
    if (c.tap || c.ending || !justHeard(c)) return stop(true);
    e.preventDefault(); e.stopImmediatePropagation();
    c.tap = { to: box.whom(box.key) }; c.ending = true; box.classList.add('tapped_'); paint(box);
    setTimeout(function () { if (capture === c) stop(true); }, TAIL_MS);
    var away = function (ev) {
      var t = ev.target, own = c.box.contains(t);
      if (own && t.closest('.send') || own && ev.type === 'pointerdown' && !t.closest('button')) return;
      now(c);
    };
    [document, c.root.document].forEach(function (d) { d.addEventListener('pointerdown', away, true); c.cleanups.push(function () { d.removeEventListener('pointerdown', away, true); }); });
    ['keydown', 'beforeinput', 'paste'].forEach(function (n) { var key = function (ev) { if (!(ev.key === 'Enter')) now(c); }; c.box.box.addEventListener(n, key, true); var tx = c.box.box; c.cleanups.push(function () { tx.removeEventListener(n, key, true); }); });
  }
  // Something else is touched: what stands there goes now. The recogniser gets the rest of its time, for what it still brings.
  function now(c) {
    if (capture !== c || !c.tap || c.tap.gone) return;
    hear(c, c.api.snapshot()); if (capture !== c) return;
    c.tap.gone = true; c.box.classList.remove('tapped_'); c.late = c.sent = c.last || ''; c.at = c.key;
    c.box.go(c.tap.to); save();
  }
  function rest(c) {
    var a = c.late.trim(), b = c.sent.trim(), w;
    if (a.indexOf(b) === 0) w = a.slice(b.length); else w = a.split(/\s+/).slice(b ? b.split(/\s+/).length : 0).join(' ');
    w = w.trim(); return /[^\s.,;:!?…-]/.test(w) ? w : '';                     // a full stop that came late is no words
  }
  function sendOff(c) {                                                         // the dictation is over: what the tap asked for
    if (!c.tap) return;
    if (!c.tap.gone) { c.tap.gone = true; c.box.classList.remove('tapped_'); c.box.go(c.tap.to); save(); return; }
    var w = c.late === undefined ? '' : rest(c); if (!w) return;
    c.box.back(c.at.replace(/^q:([\s\S]*?)(:after)?$/, 'talk:$1'), w, c.tap.to); save();        // an answer is given: they stand in that card's conversation
  }

  // ---- listening ---------------------------------------------------------
  function start(box) {
    var c = context(), on = c && c.api.carried && c.api.carried();
    if (on && on.key === box.key) return again(c, box);
    if (on) c.api.setDown();                                         // begun in another box: it ends there, with its words
    c = context();
    if (!c || !c.voice || !c.voice.enabled) return say('Voice is off in this app.');
    if (c.voice.surfaceClaim) return say('Something else is using the microphone.');
    if (!visible(c)) return;
    var to = box.to ? box.to() : '';
    var bound = false;
    if (!c.voice.boundSessionId) {
      // Nothing is listening yet: listen for the session this box writes to.
      if (!to || !c.voice.requestBind(to, { isLive: true }).ok) return say('The microphone could not start.');
      bound = true;
    }
    var lease = c.api.claimSurface({ caption: 'plugin', controls: 'plugin' });
    if (!lease) { if (bound) c.voice.endSession(); return say('Reload the app to use the microphone here.'); }
    /* a session's words may wait in the recorder: they are not this box's, and that session gets them back as they were */
    c.own = !!c.api.ownMicrophone && c.api.ownMicrophone(); c.theirs = c.kept = c.own && !bound ? c.api.keepWords() : '';
    var text = box.value;
    capture = c;
    c.box = box; c.key = box.key; c.bound = bound; c.lease = lease; c.claimId = c.voice.surfaceClaim.claimId;
    c.session = c.voice.boundSessionId; c.prefix = text && !/\s$/.test(text) ? text + ' ' : text;
    c.expected = text; c.revision = -1; c.seen = false; c.cleanups = []; c.uncovered = Date.now();
    // A phone gives a page the microphone only from inside a tap.
    var ask = c.voice.effectiveState === 'enable_required' || c.voice.connState === 'disconnected'
      ? c.mic.enableFromGesture : c.mic.activateFromGesture;
    dispatchEvent(new Event('summary:microphone'));          // before it is asked for: whatever sounds here is silent by then (auto-voice.js)
    if (typeof ask === 'function') ask();
    if (c.voice.setMicMode('listening') === false) { stop(false); return say('The microphone could not start.'); }
    listen(c, box);
  }

  /* The box is there again: the dictation that went on without it (away) is its own once more. Nothing is asked of the microphone. */
  function again(c, box) {
    if (!c.voice.enabled || c.voice.surfaceClaim || !c.voice.boundSessionId || !visible(c)) return;
    var lease = c.api.claimSurface({ caption: 'plugin', controls: 'plugin' }), was = lease && c.api.take();
    if (!was) { if (lease) lease.release(); return; }
    capture = c;
    c.box = box; c.key = box.key; c.bound = was.bound; c.lease = lease; c.claimId = c.voice.surfaceClaim.claimId; c.session = c.voice.boundSessionId;
    c.own = true; c.theirs = c.kept = was.kept; c.prefix = was.prefix ? was.prefix + ' ' : ''; c.last = was.words; c.seen = true;
    c.revision = c.api.snapshot().revision; c.cleanups = []; c.uncovered = Date.now();
    Object.assign(drafts || {}, was.beside);
    box.value = was.words ? c.prefix + was.words : was.prefix; c.expected = box.value;
    listen(c, box);
    if (window.SUMMARY_VIEW && SUMMARY_VIEW.again) SUMMARY_VIEW.again();              // the box names the one the words are for
  }

  /* The box goes away while they speak: the page is left, or something lies over it. The microphone stays on and the app goes on with it, where the
     box says how its words are sent (box.mail); any other dictation ends here, with its words in the box. */
  function away() {
    var c = capture, box = c && c.box, mail = c && mailOf(c);
    if (!c) return;
    if (!mail || !c.own || !c.api.carry || c.tap || c.ending || !owns(c) || c.voice.micMode !== 'listening' && c.voice.micMode !== 'vad_paused' || c.voice.connState === 'disconnected' || c.voice.actionRequiredReason) return stop(true);
    var last = c.api.snapshot(); if (last && last.revision > c.revision) hear(c, last);        // nothing said yet: the last word there is how an earlier use ended
    if (capture !== c) return;
    capture = null; c.cleanups.forEach(function (f) { f(); }); if (c.deaf) c.deaf();
    c.lease.release();
    var files = box.key === c.key && box.files ? box.files().map(function (f) { return f.meta; }) : [], out = window.SUMMARY_OUT || function (b) { return b; };
    var next = mail.next && { key: mail.next.key, path: mail.next.path, body: out(mail.next.body) };
    if (!c.api.carry({ key: c.key, label: mail.who, to: mail.to, path: mail.path, body: out(mail.body), next: next, files: files.length && files.every(Boolean) ? files : undefined, beside: beside(c.key),
      prefix: c.prefix.trim(), kept: c.kept || '', bound: c.bound }, c.theirs)) {
      c.voice.setMicMode('muted'); paint(box); save(); return;
    }
    if (box.key === c.key) box.value = '';
    paint(box); save();
  }
  /* How the words are sent, as long as the box can still say it: a view that is being closed can't any more. */
  function mailOf(c) {
    var box = c.box, m = box.isConnected && box.key === c.key && box.mail && box.mail();
    if (m) { m.to = box.to() || ''; m.who = m.who || box.who || ''; c.mail = m; }
    return c.mail;
  }
  /* What stands beside the words in the drafts: whom they were begun for (summary-view.html, said_to). It goes and comes with them. */
  var BESIDE = ['to ', 'whom '];
  function beside(key) { var b = {}; BESIDE.forEach(function (p) { if (drafts && drafts[p + key]) b[p + key] = drafts[p + key]; }); return b; }
  function resumes() {
    var c = !capture && context(), on = c && c.api.carried && c.api.carried(), box;
    if (!on || !visible(c)) return;
    box = [].find.call(document.querySelectorAll('#sv .ed'), function (x) { return x.mic && x.key === on.key && !covered({ box: x, frames: c.frames }); });
    if (box) again(c, box);
  }
  /* What the app says of those words: sent, ended, or not sent and back. */
  function told(e) {
    var d = e.detail; e.preventDefault();
    if (d.back && giveBack) { if (giveBack(d.key, d.text, d.to)) say('Your words come back when this box is free.'); return; }
    if (drafts) { drafts[d.key] = d.text; if (d.text) Object.assign(drafts, d.beside); }
    document.querySelectorAll('#sv .ed').forEach(function (x) { if (x.key !== d.key || capture && capture.box === x) return; if (d.sent && x.files) x.files([]); x.value = d.text; });
    save();
  }

  function listen(c, box) {
    var end = away;
    [window, c.root].forEach(function (w) {
      w.addEventListener('pagehide', end); c.cleanups.push(function () { w.removeEventListener('pagehide', end); });
    });
    c.root.addEventListener('app:navigating', end);
    c.cleanups.push(function () { c.root.removeEventListener('app:navigating', end); });
    var off = c.api.subscribe(function (snap) { hear(c, snap); });
    c.cleanups.push(off);
    if (capture !== c) { off(); return; }
    var watch = setInterval(function () {
      if (capture !== c) return;
      if (!owns(c)) return stop(true);
      if (c.own) mailOf(c);
      if (!visible(c) || !c.box.isConnected) return document.hidden ? stop(true) : away();
      if (c.voice.connState === 'disconnected') { stop(true); return say('The connection dropped. Your words are kept.'); }
      if (c.voice.micMode === 'muted') return stop(true);          // paused elsewhere in the app
      if (!covered(c)) c.uncovered = Date.now();
      else if (Date.now() - c.uncovered >= COVERED_MS) return away();
      var why = c.voice.actionRequiredReason;
      if (why) {
        stop(true);
        return say(why === 'mic_denied' ? 'The microphone is blocked for this app. Allow it in your settings.' : 'Tap the microphone again to go on.');
      }
      if (c.box.row) ear(c);
      paint(c.box);
    }, 200);
    c.cleanups.push(function () { clearInterval(watch); });
    paint(box);
  }

  /* what was said into this box: without the words that stood in the recorder before */
  function own(c, snap) {
    if (!c.own) return snap;
    if (!c.bound && !c.seen && snap.update === 'restore' && snap.text && !c.kept) c.theirs = c.kept = snap.text;      // after a reload the recorder tells them only now
    if (!c.theirs || !snap.text) return snap;
    var t = snap.text, n = c.theirs.split(/\s+/).length;
    return Object.assign({}, snap, { text: t.indexOf(c.theirs) === 0 ? t.slice(c.theirs.length).trim() : t.split(/\s+/).slice(n).join(' ') });      // a word of them may have been corrected since
  }
  function hear(c, snap) {
    if (capture !== c || !snap) return;
    snap = own(c, snap);
    if (c.clearing) { c.revision = snap.revision; return; }           // the row's Clear: they go on talking
    if (!owns(c)) return stop(false);
    var first = !c.seen; c.seen = true;
    if (first && !snap.text) { c.revision = snap.revision; return; }
    if (snap.sessionId !== c.session || ['clear', 'end', 'send', 'rebind'].indexOf(snap.update) >= 0) {
      if (first) { c.revision = snap.revision; return; }            // how the last use ended, not this one
      return stop(false);
    }
    if (snap.revision < c.revision || (snap.revision === c.revision && !c.last)) return;
    if (c.tap) {
      if (c.tap.gone) { c.revision = snap.revision; if (snap.text) c.late = snap.text; return; }
      if (snap.revision > c.revision && Date.now() >= (c.sound || Date.now()) + PASS_MS && snap.text.length >= (c.last || '').length) setTimeout(function () { if (capture === c) stop(true); }, 0);       // this one must hold the last word
      if (c.last && snap.text.length < c.last.length && c.last.indexOf(snap.text.trim()) === 0) { c.revision = snap.revision; return; }       // only the finished part for a moment
    }
    if (c.box.value !== c.expected) return stop(false);             // edited: those words are the person's now
    c.revision = snap.revision;
    if (snap.text === c.last || (!snap.text && !c.last)) return;
    c.last = snap.text; c.changed = Date.now();
    c.box.value = c.prefix + snap.text; c.expected = c.box.value;
  }

  /* Pausing keeps the last moment: words still on their way are waited for. */
  function pause() {
    var c = capture; if (!c || c.ending) return;
    c.ending = true; paint(c.box); setTimeout(function () { if (capture === c) stop(true); }, TAIL_MS);
  }
  function stop(final) {
    var c = capture; if (!c) return;
    if (final && owns(c)) hear(c, c.api.snapshot());
    if (capture !== c) return;                                       // hearing it ended it
    capture = null;
    c.cleanups.forEach(function (f) { f(); });
    if (owns(c)) {                                                   // never another surface's microphone or words
      c.voice.setMicMode('muted'); c.api.clearBuffer('clear');
      if (c.bound) c.voice.endSession();                             // this page started it, so it ends with it
      else if (c.kept) c.api.giveWordsBack(c.kept);
    }
    if (c.deaf) c.deaf();
    c.lease.release(); paint(c.box); save(); sendOff(c);
  }

  /* ---- the row (OD-144): the words over the full width, and under them one row: a photo, whose session it is, then keyboard, microphone, send.
     The words are never editable but by the keyboard button, and a tap on them does nothing. The person sets how tall they may get; it is kept on
     this device, being the size of one screen. Nothing here starts, stops or leaves the microphone. Behind a flag until it was tried on a phone. */
  var FLAG = 'front_page.words_above', SIZE = 'autonomy.frontPage.boxLines', LINE = 24, PAD = 4, trouble = null;
  function flagged() { try { var c = context(), f = c && c.root.Alpine.store('flags'); return !!(f && f.get(FLAG) === true); } catch (e) { return false; } }
  function most(box) { return Math.max(1, Math.min(Math.floor(innerHeight * .5 / LINE), box.most ? box.most(box) : 99)); }
  function limit(box) { var n = 0; try { n = parseInt(localStorage.getItem(SIZE), 10); } catch (e) { /* the usual size */ } return Math.min(most(box), Math.max(1, n || 5)); }
  function rowPaint(box, on, s) {
    // The state is the icon alone; its words are for a screen reader.
    box.classList.toggle('trouble', on ? capture.voice.connState === 'reconnecting' : trouble === box);
    if (!on && trouble === box) box.mic.setAttribute('aria-label', 'Dictate. The microphone stopped.');
  }
  function rowUse(box, on) {
    if (on === box.classList.contains('row_')) return;
    // Its parts are made the first time it is used. Until then the box has no element and no listener of the row. Not under somebody's hands.
    if (box.make) { if (document.activeElement === box.box || capture && capture.box === box) return; box.make(); }
    box.classList.toggle('row_', on); box.row = on; typing(box, false);
    if (!on) { box.box.contentEditable = 'true'; box.clip.style.height = ''; }
    paint(box); if (on) { delete box.box.dataset.voice; box.named(); size(box); }
  }
  function typing(box, on) {
    var tx = box.box; box.classList.toggle('typing', on); box.keys.setAttribute('aria-pressed', on);
    if (!box.row) return;
    if (tx.contentEditable !== String(on)) tx.contentEditable = String(on);
    if (on) { size(box); tx.focus({ preventScroll: true }); var g = getSelection(), r = document.createRange(); r.selectNodeContents(tx); r.collapse(false); g.removeAllRanges(); g.addRange(r); }
    else { if (document.activeElement === tx) tx.blur(); size(box); }
  }
  // Whole lines, as many as there are, up to the size they set. Pulled by hand, exactly that size until it is empty again.
  function lines(box) {
    var tx = box.box, r;
    if (!box.classList.contains('typing')) { r = document.createRange(); r.selectNodeContents(tx); return Math.max(1, Math.round(r.getBoundingClientRect().height / LINE)); }
    var h = box.clip.style.height; box.clip.style.height = tx.style.height = 'auto';          // an empty last line counts too
    var n = Math.max(1, Math.round((tx.scrollHeight - PAD) / LINE)); tx.style.height = ''; box.clip.style.height = h; return n;
  }
  function size(box) {
    if (!box.row || box.held || box.still()) return;                 // under a finger on an answer nothing moves; it comes when that is lifted
    var some = !!box.box.textContent || box.classList.contains('typing'), was = box.h, had = box.classList.contains('words'), top = some || !!box.undo || box.classList.contains('has'), up = box.classList.contains('top_');
    if (!some) box.pulled = false;
    var h = some ? PAD + LINE * (box.pulled ? limit(box) : Math.min(limit(box), lines(box))) : 0;
    if (h === was && had === some && top === up && box.took === box.full()) { newest(box); return; }
    box.h = h; box.classList.toggle('words', some); box.classList.toggle('top_', top); box.took = box.full(); box.room(box, 'glide'); tall(box, h); newest(box);
  }
  /* Clear empties the box at once, asks nothing and leaves the microphone as it is: they go on talking. For six seconds the same button brings
     words and photos back, before whatever was said since; to the session they were for, also when the box shows another by then. */
  function join(a, b) { return a && b ? a.replace(/\s+$/, '') + ' ' + b : a || b; }
  function wipe(box) {
    var words = box.value, files = box.files(), c = capture && capture.box === box ? capture : null;
    if (!words.trim() && !files.length || box.classList.contains('sending')) return;
    unwipe(box); box.undo = { at: Date.now(), words: words, files: files, key: box.key, to: box.whom(box.key), place: box.place ? box.place() : null, t: setTimeout(function () { unwipe(box); }, 6000) };
    box.forget(); box.files([]);
    if (c) { c.clearing = true; c.prefix = c.last = ''; box.value = ''; c.expected = box.value; c.api.clearBuffer('clear'); if (c.kept) { c.theirs = ''; c.api.keepWords(c.kept); } c.clearing = false; } else box.value = '';
    label(box);
  }
  function unwipe(box) { if (box.undo) { clearTimeout(box.undo.t); box.undo = null; label(box); } }
  function back(box) {
    var u = box.undo, c = capture && capture.box === box ? capture : null, now = box.whom(box.key), waits; unwipe(box);
    if (box.key === u.key && (now && now.ref || '') === (u.to && u.to.ref || '')) {                    // the same box, for the same one: before what was said since
      box.files(u.files.concat(box.files()));
      if (c) { c.prefix = join(u.words, c.prefix).replace(/\s*$/, ' '); box.value = c.prefix + (c.last || ''); c.expected = box.value; } else box.value = join(u.words, box.value);
    } else {
      // The box is another card's by now, or writes to somebody else. The words are for whom they were for, and are never mixed: the page's one way back.
      waits = box.back(u.key, u.words, u.to, u.files.length ? u.files : undefined);
      if (waits) say('Those words were for ' + (u.to && u.to.label || 'another session') + '. They come back when this box is free.');
      else if (box.key !== u.key && !c && !box.value.trim() && box.place && u.place) box.place(u.place);
      else if (box.key !== u.key) say('Your words are back where you wrote them.');
    }
    size(box);
  }
  function label(box) { box.clr.textContent = box.undo ? 'Undo' : 'Clear'; box.clr.setAttribute('aria-label', box.undo ? 'Undo: bring the words back' : 'Clear what you said'); box.classList.toggle('undo_', !!box.undo); size(box); }
  function tall(box, h) { box.h = h; box.clip.style.height = h.toFixed(1) + 'px'; more(box); }
  function newest(box) { if (!box.away) box.box.scrollTop = box.box.scrollHeight; more(box); }
  function more(box) { var tx = box.box; box.classList.toggle('over', tx.scrollHeight > tx.clientHeight + 2); box.classList.toggle('cut', tx.scrollTop > 2 && box.h > PAD + LINE * 1.5); }
  function pull(box, el) {
    var y0, h0, trail, id = null, raf = 0;
    el.addEventListener('pointerdown', function (e) {
      if (!box.row || id !== null || e.button || !box.classList.contains('words') || e.target.closest('button') || el === box.clip && (box.classList.contains('over') || box.classList.contains('typing'))) return;
      id = e.pointerId; cancelAnimationFrame(raf); box.held = true; y0 = e.clientY; h0 = box.h; trail = [[e.timeStamp, y0]]; el.setPointerCapture(id);
    });
    el.addEventListener('pointermove', function (e) {
      if (e.pointerId !== id) return;
      trail.push([e.timeStamp, e.clientY]); while (trail.length > 2 && e.timeStamp - trail[0][0] > 90) trail.shift();
      var h = h0 - (e.clientY - y0), top = PAD + LINE * most(box), low = PAD + LINE; tall(box, h > top ? top + (h - top) * .2 : h < low ? low - Math.min(low, (low - h) * .2) : h); newest(box); box.room(box, 'pull');
    });
    function end(e) {
      if (e.pointerId !== id) return; id = null;
      var a = trail[0], z = trail[trail.length - 1], v = z[0] > a[0] && e.timeStamp - z[0] < 70 ? -(z[1] - a[1]) / (z[0] - a[0]) : 0;
      if (Math.abs(box.h - h0) < 4) { box.held = false; tall(box, h0); box.room(box, 'pull'); return; }                 // a tap, not a pull
      var n = Math.min(most(box), Math.max(1, Math.round((box.h + v * 120 - PAD) / LINE))), to = PAD + LINE * n, x = box.h, last = performance.now();
      try { localStorage.setItem(SIZE, n); } catch (err) { /* this once only */ }
      box.pulled = true;
      (function step(t) {
        var dt = Math.min(34, Math.max(0, t - last)), w = .026; last = t;
        for (var i = 0; i < 6; i++) { v += (-w * w * (x - to) - 2 * w * v) * dt / 6; x += v * dt / 6; }
        if (matchMedia('(prefers-reduced-motion:reduce)').matches || Math.abs(x - to) < .6 && Math.abs(v) < .03) { box.held = false; tall(box, to); newest(box); box.room(box, 'pull'); return; }
        tall(box, Math.max(0, x)); newest(box); box.room(box, 'pull'); raf = requestAnimationFrame(step);
      })(last);
    }
    el.addEventListener('pointerup', end); el.addEventListener('pointercancel', end);
    // Else the browser takes a quick pull for a scroll that runs on, and swallows the next tap, on the microphone say, to stop it.
    el.addEventListener('touchmove', function (e) { if (id !== null && e.cancelable) e.preventDefault(); }, { passive: false });
  }
  /* ---- the words over the full width once they need a second line. The buttons stand under them, each where it was: the box grows upwards, so nothing
     moves under a thumb. Looks alone: no element is made, moved or taken out, so the cursor and a phone's own dictation stay as they are. Back to one line when
     the words have room beside the buttons again, with a word's width to spare, so that it doesn't go to and fro. The row (above) has its own way,
     and with it this stands aside. Behind a flag until it was tried on a phone. */
  var WIDE = 'front_page.words_wide', SPARE = 24;
  function wideFlag() { try { var c = context(), f = c && c.root.Alpine.store('flags'); return !!(f && f.get(WIDE) === true); } catch (e) { return false; } }
  function wideUse(box, on, o) {
    if (on === !!box.wide) { if (on) lay(box); return; }
    if (on) { if (o.made) o.made(); box.before = [box.fit, box.full]; box.room = o.room; box.still = o.still; box.most = o.most; box.full = function () { return box.offsetHeight; }; box.fit = function () { lay(box); }; box.wide = true; lay(box); return; }
    box.wide = false; box.classList.remove('wide_'); box.box.style.maxHeight = ''; box.laid = null; box.fit = box.before[0]; box.full = box.before[1]; o.room(box);
  }
  function over(box) { return [].reduce.call(box.querySelectorAll('.strip,.lost_'), function (n, e) { return n + e.offsetHeight; }, 0); }
  function lay(box) {
    var tx = box.box, was = box.laid, w = box.clientWidth, tall = box.classList.contains('wide_'), r, n;
    if (!box.wide || box.row || !w || box.still()) return;                              // under a finger on an answer nothing moves; it comes when that is lifted
    var end = tx.scrollHeight - tx.scrollTop - tx.clientHeight < 4;
    if (tall) {
      r = document.createRange(); r.selectNodeContents(tx);
      if (!tx.textContent || tx.scrollHeight < LINE * 1.5 && r.getBoundingClientRect().width < box.beside + w - box.besideOf - SPARE) box.classList.remove('wide_');
    } else {
      var c = getComputedStyle(tx); box.beside = tx.clientWidth - parseFloat(c.paddingLeft) - parseFloat(c.paddingRight); box.besideOf = w;
      if (tx.textContent && tx.scrollHeight >= LINE * 2.5) box.classList.add('wide_');       // one line is 48 high, with the air above and below
    }
    tall = box.classList.contains('wide_');
    // As high as it may be today, with the row of buttons, a photo's and a line over the words counted in; always whole lines, so the uppermost one is never cut.
    n = tall ? Math.max(2, Math.min(Math.floor((Math.min(innerHeight * .38, 260) - 60 - over(box)) / LINE), box.most(box))) : 0;
    tx.style.maxHeight = n ? n * LINE + 'px' : '';
    if (end) tx.scrollTop = tx.scrollHeight;
    var now = { h: box.offsetHeight, y: tx.offsetTop - box.offsetTop + (tall ? 0 : 12), x: tall ? 18 : tx.offsetLeft - box.offsetLeft + parseFloat(getComputedStyle(tx).paddingLeft), key: box.key, w: w, wide: tall }; box.laid = now;
    if (!was || was.h === now.h) return;
    var glides = tx.textContent && was.key === now.key && was.w === now.w && !matchMedia('(prefers-reduced-motion:reduce)').matches;
    box.room(box, glides ? 'glide' : ''); if (glides) grow(box, was, now); else (box.moves || []).splice(0).forEach(function (a) { a.cancel(); });
  }
  /* The box has its new size at once; only what is seen glides there. In "All quiet." it stands in the page and grows downwards, elsewhere upwards. */
  function grow(box, was, now) {
    var tx = box.box, d = now.h - was.h, down = !!box.closest('.start_'), t = { duration: 180, easing: 'cubic-bezier(.2,.7,.3,1)' }, m = (box.moves || []).splice(0), e;
    m.forEach(function (a) { a.cancel(); }); box.moves = m;
    if (d > 0) m.push(box.animate([{ clipPath: 'inset(' + (down ? '0 0 ' + d + 'px' : d + 'px 0 0') + ' round 24px)' }, { clipPath: 'inset(0 round 24px)' }], t));
    var y = was.y - now.y + (down ? 0 : d), x = was.x - now.x, k = [{ transform: 'translate(' + x + 'px,' + y + 'px)' }, { transform: 'none' }];
    if (was.wide === now.wide && y > 0) { k[0].clipPath = 'inset(0 0 ' + y + 'px)'; k[1].clipPath = 'inset(0)'; }       // the new line comes up from the buttons, not over them
    if (x || y) m.push(tx.animate(k, t));
    if (!down) for (e = box.previousElementSibling; e; e = e.previousElementSibling) if (e.offsetHeight && box.parentNode.classList.contains('say')) m.push(e.animate([{ transform: 'translateY(' + d + 'px)' }, { transform: 'none' }], t));
  }
  addEventListener('resize', function () { document.querySelectorAll('#sv .ed').forEach(function (b) { if (b.wide) { b.laid = null; lay(b); } }); });

  /* A card drawn anew has a new box for the same words. It takes over the size they were pulled to, also in the middle of a pull,
     and goes on typing where the old one was. */
  var latest = {};
  function taken(box, key) {
    if (!box.row) return;
    var old = latest[key]; latest[key] = box;
    if (!old || old === box || !old.row) { setTimeout(function () { size(box); }, 0); return; }        // in the page by then, so it can be measured
    if (old.held) { try { localStorage.setItem(SIZE, Math.min(most(box), Math.max(1, Math.round((old.h - PAD) / LINE)))); } catch (e) { /* the usual size */ } }
    box.pulled = old.pulled || old.held; box.away = old.away; var at = old.box.scrollTop, types = old.classList.contains('typing');
    size(box);
    setTimeout(function () { if (old.isConnected || !box.isConnected) return; size(box); if (box.away) box.box.scrollTop = at; if (types && box.value) typing(box, true); }, 0);
  }
  function rowMake(box, o) {
    var k = document.createElement('button'), clip = document.createElement('div'), grip = document.createElement('div'), name = document.createElement('span'), tx = o.tx;
    k.type = 'button'; k.className = 'keys'; k.innerHTML = KEYS; k.setAttribute('aria-label', 'Keyboard'); clip.className = 'clip_'; grip.className = 'grip_'; name.className = 'name_';
    if (o.made) o.made();
    box.keys = k; box.clip = clip; box.h = 0; box.took = 48; box.room = o.room; box.still = o.still; box.most = o.most; box.whom = o.whom; box.back = o.back; box.go = o.go;
    box.full = function () { return box.querySelector('.lost_').offsetHeight + box.querySelector('.strip').offsetHeight + (!box.classList.contains('top_') ? 0 : box.classList.contains('words') || box.classList.contains('has') ? 26 : 38) + box.h + 48; };
    box.insertBefore(grip, box.firstChild); box.insertBefore(clip, tx); clip.appendChild(tx); box.insertBefore(name, box.mic); box.insertBefore(k, box.mic);
    box.named = function () { name.textContent = box.who || tx.dataset.hint || ''; }; box.fit = function () { size(box); };
    box.sent = function () { if (box.row) { typing(box, false); unwipe(box); } };
    var clr = document.createElement('button'); clr.type = 'button'; clr.className = 'clr_'; box.clr = clr; box.appendChild(clr); label(box);
    clr.addEventListener('pointerdown', function (e) { e.preventDefault(); });
    clr.addEventListener('click', function (e) { e.stopPropagation(); if (!box.undo) wipe(box); else if (Date.now() - box.undo.at > 400) back(box); });        // a double tap is one Clear
    k.addEventListener('pointerdown', function (e) { e.preventDefault(); });                        // so the box keeps its focus until the click
    k.addEventListener('click', function (e) { e.stopPropagation(); typing(box, !box.classList.contains('typing')); });
    // The phone put its keyboard away. A card drawn anew takes the box out of the page as well: then the new one types on (taken).
    tx.addEventListener('blur', function () { setTimeout(function () { if (box.isConnected && document.activeElement !== tx && box.row && box.classList.contains('typing')) typing(box, false); }, 0); });
    tx.addEventListener('scroll', function () { box.away = tx.scrollHeight - tx.scrollTop - tx.clientHeight > LINE; more(box); }, { passive: true });
    tx.addEventListener('input', function () { size(box); });
    box.addEventListener('click', function (e) { if (box.row && !e.target.closest('button')) e.stopPropagation(); });
    pull(box, grip); pull(box, clip); pull(box, name);
  }

  // Another box has the same words, and the dictation with them.
  function taking(box) {
    var c = capture, was = c.box; c.box = box;
    if (box.value !== c.expected) box.value = c.expected;
    c.expected = box.value; paint(was); paint(box);
  }

  // ---- one box -----------------------------------------------------------
  function attach(box, o) {
    giveBack = o.back;
    if (drafts !== o.drafts) restore(o.drafts);
    say = function (x) { if (said && said.row && /microphone|connection/i.test(x)) { trouble = said; paint(said); } o.say(x); };
    var b = document.createElement('button'), draft = box.draft;
    b.type = 'button'; b.className = 'mic'; b.innerHTML = ICON; box.mic = b;
    box.insertBefore(b, o.send);
    b.addEventListener('pointerdown', function (e) { e.preventDefault(); });      // the keyboard stays as it is
    b.addEventListener('click', function (e) {
      e.stopPropagation(); said = box; trouble = null;
      if (capture && capture.box === box) pause(); else { stop(true); start(box); }
    });
    box.draft = function (key) {
      if (capture && capture.box === box && capture.key !== key) away();       // another section: these words stay with theirs
      draft(key); box.key = key; taken(box, key);
      if (box.wide) Promise.resolve().then(function () { lay(box); });               // a card drawn anew: in the page by then, and before it is seen
      if (capture && capture.key === key && capture.box !== box) {                 // the same question, drawn again
        if (box.row) { taking(box); return; }
        capture.box = box; if (box.value !== capture.expected) box.value = capture.expected; capture.expected = box.value;
      }
      paint(box);
    };
    // Typing or pasting pauses it. ("beforeinput" misses a paste, which the page inserts itself.)
    o.tx.addEventListener('input', function () { if (capture && capture.box === box && !(capture.tap && capture.tap.gone)) stop(false); });
    o.send.addEventListener('click', function (e) { if (capture && capture.box === box) { if (box.row) tapped(box, e); else stop(true); } }, true);
    o.tx.addEventListener('keydown', function (e) { if (e.key !== 'Enter' || !capture || capture.box !== box) return; if (box.row && !e.isComposing && (e.metaKey || e.ctrlKey || !e.shiftKey && matchMedia('(hover:hover) and (pointer:fine)').matches)) tapped(box, e); else stop(true); }, true);
    box.make = function () { box.make = null; rowMake(box, o); };
    o.tx.addEventListener('input', function () { if (box.wide) lay(box); });
    box.widen = function (on) { wideUse(box, on, o); };
    box.classList.toggle('can-talk', available()); rowUse(box, available() && flagged()); box.widen(!box.row && wideFlag()); paint(box);
  }

  var style = document.createElement('style'); style.textContent = CSS; document.head.appendChild(style);
  setInterval(function () {
    save();
    var can = available(), row = can && flagged(), wide = wideFlag();
    document.querySelectorAll('#sv .ed').forEach(function (x) { if (x.mic) { x.classList.toggle('can-talk', can); if (row) x.widen(false); rowUse(x, row); if (!row) x.widen(wide && !x.row); } });
  }, 1000);
  document.addEventListener('visibilitychange', function () { if (document.hidden) { stop(true); save(); } });
  setInterval(resumes, 300);
  addEventListener('pagehide', save);
  (function () {
    var c = context(); if (!c) return;
    c.root.addEventListener('autonomy:carried', told);
    addEventListener('pagehide', function () { c.root.removeEventListener('autonomy:carried', told); });
  })();
  window.SUMMARY_VOICE = { attach: attach, stop: stop, away: away, listening: function () { return !!capture; } };
})();
