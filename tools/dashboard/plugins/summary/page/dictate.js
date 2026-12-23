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
  var ICON = '<i><svg viewBox="0 0 24 24" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3"/></svg></i>';
  var CSS = '#sv .mic{flex:none;width:48px;height:48px;display:none;place-items:center;border-radius:24px;touch-action:manipulation}'
    + '#sv .can-talk .mic{display:grid}#sv .can-talk .send{margin-left:-6px}'
    + '#sv .mic i{width:36px;height:36px;border-radius:36px;display:grid;place-items:center;color:#a4a9b0;transition:background .15s,color .15s}'
    + '#sv .mic svg{width:21px;height:21px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}'
    + '#sv .talking{box-shadow:inset 0 0 0 1.5px oklch(.68 .19 25)}'
    + '#sv .talking .mic i{background:oklch(.62 .2 25);color:#fff}'
    + '#sv .talking.waiting .mic i{animation:sv-mic 1s ease-in-out infinite}@keyframes sv-mic{50%{opacity:.45}}'
    + '#sv .tx[data-voice]:empty:before{content:attr(data-voice)}'
    + '@media(prefers-reduced-motion:reduce){#sv .talking.waiting .mic i{animation:none;opacity:.6}}';

  var capture = null, drafts = null, saved = '', say = function () {};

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
      return !!over && over !== f;                                   // nothing there: the keyboard has moved the window
    });
  }

  // ---- listening ---------------------------------------------------------
  function start(box) {
    var c = context();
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
    var text = box.value;
    capture = c;
    c.box = box; c.key = box.key; c.bound = bound; c.lease = lease; c.claimId = c.voice.surfaceClaim.claimId;
    c.session = c.voice.boundSessionId; c.prefix = text && !/\s$/.test(text) ? text + ' ' : text;
    c.expected = text; c.revision = -1; c.seen = false; c.cleanups = []; c.uncovered = Date.now();
    // A phone gives a page the microphone only from inside a tap.
    var ask = c.voice.effectiveState === 'enable_required' || c.voice.connState === 'disconnected'
      ? c.mic.enableFromGesture : c.mic.activateFromGesture;
    if (typeof ask === 'function') ask();
    if (c.voice.setMicMode('listening') === false) { stop(false); return say('The microphone could not start.'); }
    var end = function () { stop(true); };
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
      if (!owns(c) || !visible(c) || !c.box.isConnected) return stop(true);
      if (c.voice.connState === 'disconnected') { stop(true); return say('The connection dropped. Your words are kept.'); }
      if (c.voice.micMode === 'muted') return stop(true);          // paused elsewhere in the app
      if (!covered(c)) c.uncovered = Date.now();
      else if (Date.now() - c.uncovered >= COVERED_MS) return stop(true);
      var why = c.voice.actionRequiredReason;
      if (why) {
        stop(true);
        return say(why === 'mic_denied' ? 'The microphone is blocked for this app. Allow it in your settings.' : 'Tap the microphone again to go on.');
      }
      paint(c.box);
    }, 200);
    c.cleanups.push(function () { clearInterval(watch); });
    paint(box);
  }

  function hear(c, snap) {
    if (capture !== c || !snap) return;
    if (!owns(c)) return stop(false);
    var first = !c.seen; c.seen = true;
    if (first && !snap.text) { c.revision = snap.revision; return; }
    if (snap.sessionId !== c.session || ['clear', 'end', 'send', 'rebind'].indexOf(snap.update) >= 0) {
      if (first) { c.revision = snap.revision; return; }            // how the last use ended, not this one
      return stop(false);
    }
    if (snap.revision < c.revision || (snap.revision === c.revision && !c.last)) return;
    if (c.box.value !== c.expected) return stop(false);             // edited: those words are the person's now
    c.revision = snap.revision;
    if (snap.text === c.last || (!snap.text && !c.last)) return;
    c.last = snap.text;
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
    }
    c.lease.release(); paint(c.box); save();
  }

  // ---- one box -----------------------------------------------------------
  function attach(box, o) {
    if (drafts !== o.drafts) restore(o.drafts);
    say = o.say;
    var b = document.createElement('button'), draft = box.draft;
    b.type = 'button'; b.className = 'mic'; b.innerHTML = ICON; box.mic = b;
    box.insertBefore(b, o.send);
    b.addEventListener('pointerdown', function (e) { e.preventDefault(); });      // the keyboard stays as it is
    b.addEventListener('click', function (e) {
      e.stopPropagation();
      if (capture && capture.box === box) pause(); else { stop(true); start(box); }
    });
    box.draft = function (key) {
      if (capture && capture.box === box && capture.key !== key) stop(true);       // another section: these words stay with theirs
      draft(key); box.key = key;
      if (capture && capture.key === key && capture.box !== box) {                 // the same question, drawn again
        capture.box = box; if (box.value !== capture.expected) box.value = capture.expected; capture.expected = box.value;
      }
      paint(box);
    };
    // Typing or pasting pauses it. ("beforeinput" misses a paste, which the page inserts itself.)
    o.tx.addEventListener('input', function () { if (capture && capture.box === box) stop(false); });
    o.send.addEventListener('click', function () { if (capture && capture.box === box) stop(true); }, true);
    o.tx.addEventListener('keydown', function (e) { if (e.key === 'Enter' && capture && capture.box === box) stop(true); }, true);
    box.classList.toggle('can-talk', available()); paint(box);
  }

  var style = document.createElement('style'); style.textContent = CSS; document.head.appendChild(style);
  setInterval(function () {
    save();
    var can = available();
    document.querySelectorAll('#sv .ed').forEach(function (x) { if (x.mic) x.classList.toggle('can-talk', can); });
  }, 1000);
  document.addEventListener('visibilitychange', function () { if (document.hidden) { stop(true); save(); } });
  addEventListener('pagehide', save);
  window.SUMMARY_VOICE = { attach: attach, stop: stop, listening: function () { return !!capture; } };
})();
