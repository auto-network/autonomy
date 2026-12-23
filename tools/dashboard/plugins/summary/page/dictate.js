/* Talking to the front page: each text box is itself the microphone.
 *
 * A tap on the box listens, another pauses. Nothing in it can be typed into then,
 * so no keyboard opens; a small button switches to typing. The words come from
 * the app's own voice engine (Autonomy.voice, in the page that hosts this one).
 * The box BORROWS the microphone: what the person had said to a session and not
 * sent is set aside whole and given back after, and the box has a buffer of its
 * own (voice-store.js, borrow and giveBack). The app's capsule is not shown on
 * the front page, so the box alone says that it listens, in red and in words;
 * leaving it stops the microphone itself. Words go only where this box sends
 * them, and only when the person presses Send.
 *
 * What was said is never lost: every change is in the box at once, the box's
 * draft belongs to its section or question, and drafts are kept on this device
 * until sent. They are an unsent keystroke buffer of one browser, which is why
 * they are not a Setting.
 */
(function () {
  'use strict';
  var STORE = 'autonomy.frontPage.drafts', KEEP_MS = 2 * 864e5, TAIL_MS = 600, COVERED_MS = 1000;
  var MIC = '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3"/></svg>';
  var KEYS = '<i><svg viewBox="0 0 24 24" aria-hidden="true"><rect x="2.5" y="6" width="19" height="12" rx="2.5"/><path d="M6 10h.01M9.5 10h.01M13 10h.01M16.5 10h.01M8 14h8"/></svg></i>';
  var LINE = 24, PAD = 12, LINES = 5;                    // the text grows by whole lines, up to five; then it scrolls
  var CSS = '#sv .keys{display:none}#sv .can-talk .keys{flex:none;width:48px;height:48px;display:grid;place-items:center;border-radius:24px;touch-action:manipulation}'
    + '#sv .keys i,#sv .mark_{width:36px;height:36px;border-radius:36px;display:grid;place-items:center;color:var(--soft);transition:background .15s,color .15s}#sv .mark_{display:none}'
    + '#sv .keys svg,#sv .mark_ svg{width:21px;height:21px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}'
    + '#sv .ed.can-talk{display:grid;grid-template-columns:48px minmax(0,1fr) auto auto;align-items:center;gap:0;touch-action:none;overscroll-behavior:contain;cursor:pointer;position:relative}'
    + '#sv .can-talk .mark_{display:grid;margin-left:6px;grid-row:2}#sv .can-talk .keys,#sv .can-talk .send{grid-row:2;align-self:end}#sv .can-talk .send{margin-left:-6px}'
    + '#sv .can-talk .words_{grid-row:2;grid-column:2;display:flex;gap:9px;align-items:baseline;min-width:0;height:48px;line-height:48px;font-size:15px;color:var(--sub,var(--soft));white-space:nowrap;overflow:hidden}'
    + '#sv .words_ b{flex:none;font-weight:550}#sv .words_ span{min-width:0;flex:1;overflow:hidden;direction:rtl;text-align:left;font-size:17px;color:var(--ink);opacity:0;-webkit-mask:linear-gradient(90deg,transparent,#000 28px);mask:linear-gradient(90deg,transparent,#000 28px)}#sv .words_ span bdi{direction:ltr;unicode-bidi:isolate}'
    + '#sv .can-talk .clip_{grid-row:1;grid-column:1/-1;display:flex;align-items:flex-end;overflow:hidden;height:0}#sv .can-talk .clip_.smooth{transition:height .18s cubic-bezier(.22,.9,.28,1)}'
    + '#sv .can-talk .tx{width:100%;min-height:0;max-height:' + (PAD + LINE * LINES) + 'px;padding:' + PAD + 'px 18px 0}#sv .can-talk .tx.cut{-webkit-mask:linear-gradient(transparent ' + (PAD - 4) + 'px,#000 ' + (PAD + LINE) + 'px);mask:linear-gradient(transparent ' + (PAD - 4) + 'px,#000 ' + (PAD + LINE) + 'px)}'
    + '#sv .can-talk.one .clip_{grid-row:2;grid-column:2;height:48px!important}#sv .can-talk.one .tx{padding:' + PAD + 'px 0;max-height:48px}#sv .can-talk.one .words_{display:none}'
    + '#sv .can-talk:not(.typing) .tx{cursor:pointer;user-select:none;-webkit-user-select:none;overflow:hidden;outline:none}#sv .can-talk.typing{touch-action:auto}#sv .ed.can-talk:focus-within:not(.typing){box-shadow:inset 0 0 0 1px oklch(calc(var(--p) + var(--q)*0.47) var(--nc) var(--nh))}'
    + '#sv .ed.talking,#sv .ed.talking:focus-within:not(.typing){box-shadow:inset 0 0 0 1.5px oklch(.68 .19 25)}#sv .talking .mark_{background:oklch(.62 .2 25);color:#fff}#sv .talking .words_{color:var(--ink)}'
    + '#sv .talking.waiting .mark_{animation:sv-mic 1s ease-in-out infinite}@keyframes sv-mic{50%{opacity:.45}}'
    + '#sv .tx[data-voice]:empty:before{content:attr(data-voice)}'
    + '@media(prefers-reduced-motion:reduce){#sv .talking.waiting .mark_{animation:none;opacity:.6}#sv .can-talk .clip_.smooth{transition:none}}';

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
    if (c.voice.effectiveState === 'listening') return ['Listening. Tap to pause.', false];
    return ['Getting the microphone…', true];
  }
  function paint(box) {
    if (!box.keys) return;
    var on = !!capture && capture.box === box, s = on ? status(capture) : null, tx = box.box, can = box.classList.contains('can-talk');
    box.classList.toggle('talking', on); box.classList.toggle('waiting', on && s[1]);
    var typing = box.classList.contains('typing') || !can;
    // While it is a microphone nothing in it is editable: a phone has nothing to raise a keyboard for.
    if (tx.contentEditable !== String(typing)) tx.contentEditable = String(typing);
    if (typing) { tx.setAttribute('role', 'textbox'); tx.removeAttribute('aria-pressed'); tx.setAttribute('aria-label', tx.dataset.hint || ''); }
    else { tx.setAttribute('role', 'button'); tx.tabIndex = 0; tx.setAttribute('aria-pressed', on); tx.setAttribute('aria-label', (on ? s[0] : 'Tap to talk. ' + (tx.dataset.hint || '')) + (box.value ? ' ' + box.value : '')); }
    if (on) tx.dataset.voice = s[0]; else delete tx.dataset.voice;
    var words = on ? s[0] : 'Tap to talk'; box.words.firstChild.textContent = box.low ? (on && !s[1] ? 'Listening' : on ? s[0] : 'Paused') : words;
    size(box);
  }

  // ---- its size: whole lines of text over the row of buttons ---------------
  function calm() { return matchMedia('(prefers-reduced-motion:reduce)').matches; }
  function full(box) { return PAD + LINE * Math.min(LINES, box.lines || 1); }
  function size(box) {
    if (!box.clip || !box.classList.contains('can-talk')) return;
    var tx = box.box, text = box.value, was = box.classList.contains('one'), one = !text;
    if (!text) box.low = false;
    else {
      // Short enough for the row itself, when there is nothing else to say in it?
      if (!(capture && capture.box === box) && !box.low && text.indexOf('\n') < 0) { box.classList.add('one'); one = tx.scrollHeight <= 2 * PAD + LINE + 2; }
      if (!one) { box.classList.remove('one'); box.lines = Math.max(1, Math.round((tx.scrollHeight - PAD) / LINE)); }
    }
    box.classList.toggle('one', one);
    if (one) { box.clip.classList.remove('smooth'); lift(0); cut(box); return; }
    box.words.lastChild.firstChild.textContent = text.slice(-90);
    if (box.going) return;                                            // under a finger, or on its way
    if (was) { box.clip.classList.remove('smooth'); tall(box, 0); void box.clip.offsetHeight; }
    box.clip.classList.toggle('smooth', !calm()); tall(box, box.low ? 0 : full(box)); newest(box);
  }
  function tall(box, h) {
    box.h = h; box.clip.style.height = h.toFixed(1) + 'px'; lift(h);
    var t = Math.max(0, Math.min(1, 1 - h / 40)); box.words.lastChild.style.opacity = box.value ? t : 0;
  }
  // A notice of the page stands above the box, however tall it is.
  function lift(h) { document.getElementById('sv').style.setProperty('--tall', Math.round(h) + 'px'); }
  function newest(box) { var tx = box.box; tx.scrollTop = tx.scrollHeight; cut(box); }
  // The top line fades instead of being cut, wherever the text has been scrolled past it.
  function cut(box) { box.box.classList.toggle('cut', !box.classList.contains('one') && box.box.scrollTop > 2); }

  /* Pulled down it becomes one line, pushed up it is itself again; it listens on. It follows the finger; letting go changes only where
     it is heading, and it can be caught on the way. A pull that starts away from the newest words scrolls the text instead. */
  function gestures(box) {
    var tx = box.box, y0, x0, h0, s0, g = '', trail = [], raf = 0;
    function go(to, v) {
      var x = box.h, last = performance.now(); box.going = true; cancelAnimationFrame(raf);
      (function step(t) {
        var dt = Math.min(34, Math.max(0, t - last)), w = .026; last = t;
        for (var i = 0; i < 6; i++) { v += (-w * w * (x - to) - 2 * w * v) * dt / 6; x += v * dt / 6; }
        if (calm() || Math.abs(x - to) < .6 && Math.abs(v) < .03) { box.going = false; box.low = !to; tall(box, to); paint(box); return; }
        tall(box, Math.max(0, x)); raf = requestAnimationFrame(step);
      })(last);
    }
    box.addEventListener('touchstart', function (e) {
      g = ''; if (e.touches.length > 1 || e.target.closest('button') || box.classList.contains('typing') || box.classList.contains('one')) return;
      cancelAnimationFrame(raf); y0 = e.touches[0].clientY; x0 = e.touches[0].clientX; h0 = box.h; s0 = tx.scrollTop; trail = [[e.timeStamp, y0]];
      g = box.going ? 'size' : '?'; box.away = tx.scrollHeight - tx.scrollTop - tx.clientHeight > 3;
    }, { passive: true });
    box.addEventListener('touchmove', function (e) {
      if (!g) return; if (e.cancelable) e.preventDefault(); e.stopPropagation();
      var y = e.touches[0].clientY, dy = y - y0;
      if (g === '?') {
        if (Math.max(Math.abs(dy), Math.abs(e.touches[0].clientX - x0)) < 7) return;
        box.moved = Date.now();
        if (Math.abs(e.touches[0].clientX - x0) > Math.abs(dy)) { g = ''; return; }
        g = box.away && !box.low ? 'scroll' : 'size'; y0 += dy > 0 ? 7 : -7; dy = y - y0; box.clip.classList.remove('smooth');
      }
      box.moved = Date.now(); trail.push([e.timeStamp, y]); while (trail.length > 2 && e.timeStamp - trail[0][0] > 90) trail.shift();
      if (g === 'scroll') { tx.scrollTop = s0 - dy; cut(box); return; }
      box.going = true; var h = h0 - dy, top = full(box); tall(box, h > top ? top + (h - top) * .2 : Math.max(0, h));
    }, { passive: false });
    function end(e) {
      var was = g; g = ''; if (was === 'scroll') { var max = tx.scrollHeight - tx.clientHeight; tx.scrollTo({ top: max - Math.round((max - tx.scrollTop) / LINE) * LINE, behavior: calm() ? 'auto' : 'smooth' }); setTimeout(function () { cut(box); }, 260); return; }
      if (was !== 'size') return;
      var a = trail[0], z = trail[trail.length - 1], v = z[0] > a[0] && e.timeStamp - z[0] < 70 ? -(z[1] - a[1]) / (z[0] - a[0]) : 0;
      go(box.h + v * 160 > full(box) / 2 ? full(box) : 0, v);
    }
    box.addEventListener('touchend', end); box.addEventListener('touchcancel', end);
  }

  /* Whether something is over the box's microphone, here or in the app around
     this page, or it has left the page's window. */
  function covered(c) {
    var r = c.box.mark.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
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
    var lease = typeof c.voice.borrow === 'function' ? c.api.claimSurface({ caption: 'plugin', controls: 'plugin' }) : null;
    if (!lease) return say('Reload the app to use the microphone here.');
    // A label of its own each time: the server keeps words under it, and a new start finds none.
    if (!c.voice.borrow('front-page-' + Date.now().toString(36))) { lease.release(); return say('The microphone could not start.'); }
    var text = box.value;
    capture = c;
    c.box = box; c.key = box.key; c.lease = lease; c.claimId = c.voice.surfaceClaim.claimId;
    c.session = c.voice.boundSessionId; c.prefix = text && !/\s$/.test(text) ? text + ' ' : text;
    c.expected = text; c.revision = -1; c.seen = false; c.cleanups = []; c.uncovered = Date.now();
    // A phone gives a page the microphone only from inside a tap.
    if (typeof c.mic.enableFromGesture === 'function') c.mic.enableFromGesture();
    var end = function () { stop(true); };
    [window, c.root].forEach(function (w) {
      w.addEventListener('pagehide', end); c.cleanups.push(function () { w.removeEventListener('pagehide', end); });
    });
    c.root.addEventListener('app:navigating', end);
    c.cleanups.push(function () { c.root.removeEventListener('app:navigating', end); });
    // A tap anywhere else leaves it; moving a card or the page does not.
    var aside = function (e) { if (capture === c && !c.box.contains(e.target)) pause(); };
    [document, c.root.document].forEach(function (d) { d.addEventListener('click', aside, true); c.cleanups.push(function () { d.removeEventListener('click', aside, true); }); });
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
    // The track is stopped, not muted, and what was set aside is back with its session.
    if (c.voice.lent && c.voice.boundSessionId === c.session) { c.api.clearBuffer('clear'); c.voice.giveBack(); }
    c.lease.release(); paint(c.box); save();
  }

  // ---- one box -----------------------------------------------------------
  function attach(box, o) {
    if (drafts !== o.drafts) restore(o.drafts);
    say = o.say;
    var b = document.createElement('button'), draft = box.draft, tx = o.tx, mark = document.createElement('i'), words = document.createElement('span'), clip = document.createElement('div');
    b.type = 'button'; b.className = 'keys'; b.innerHTML = KEYS; b.setAttribute('aria-label', 'Type instead'); mark.className = 'mark_'; mark.innerHTML = MIC;
    words.className = 'words_'; words.setAttribute('aria-hidden', 'true'); words.innerHTML = '<b></b><span><bdi></bdi></span>'; clip.className = 'clip_';
    box.keys = b; box.mark = mark; box.words = words; box.clip = clip; box.h = 0; box.lines = 1;
    box.insertBefore(clip, tx); clip.appendChild(tx); box.insertBefore(mark, o.send); box.insertBefore(words, o.send); box.insertBefore(b, o.send);
    function type(on, keep) {
      if (on === box.classList.contains('typing')) return;
      if (on && capture && capture.box === box) stop(true);
      box.classList.toggle('typing', on); if (on) box.low = false; paint(box);
      if (on) { tx.focus({ preventScroll: true }); var r = document.createRange(); r.selectNodeContents(tx); r.collapse(false); var g = getSelection(); g.removeAllRanges(); g.addRange(r); }
    }
    b.addEventListener('click', function (e) { e.stopPropagation(); type(true); });
    // A tap gives the box no focus: only typing does. A mouse selects it, so that keys go there.
    var mouse = false; box.addEventListener('pointerdown', function (e) { mouse = e.pointerType === 'mouse'; }, true);
    box.addEventListener('mousedown', function (e) { if (box.classList.contains('can-talk') && !box.classList.contains('typing')) e.preventDefault(); });
    tx.addEventListener('blur', function () { type(false); });
    box.addEventListener('click', function (e) {
      if (!box.classList.contains('can-talk') || box.classList.contains('typing') || e.target.closest('button')) return;
      e.stopPropagation(); if (Date.now() - (box.moved || 0) < 350) return;                // that was a swipe
      if (mouse) tx.focus({ preventScroll: true });
      if (capture && capture.box === box) pause(); else { stop(true); start(box); }
    });
    // With a keyboard on the desk, typing just works.
    tx.addEventListener('keydown', function (e) {
      if (tx.isContentEditable || !box.classList.contains('can-talk')) return;
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); if (capture && capture.box === box) pause(); else { stop(true); start(box); } }
      else if ((e.key.length === 1 || e.key === 'Backspace') && !e.metaKey && !e.ctrlKey && !e.altKey) type(true);
    });
    tx.addEventListener('scroll', function () { cut(box); }, { passive: true });
    gestures(box); box.fit = function () { size(box); };
    box.draft = function (key) {
      if (capture && capture.box === box && capture.key !== key) stop(true);       // another section: these words stay with theirs
      draft(key); box.key = key;
      if (capture && capture.key === key && capture.box !== box) {                 // the same question, drawn again
        capture.box = box; if (box.value !== capture.expected) box.value = capture.expected; capture.expected = box.value;
      }
      paint(box);
    };
    // Typing or pasting pauses it. ("beforeinput" misses a paste, which the page inserts itself.)
    o.tx.addEventListener('input', function () { if (capture && capture.box === box) stop(false); size(box); });
    o.send.addEventListener('click', function () { if (capture && capture.box === box) stop(true); }, true);
    o.tx.addEventListener('keydown', function (e) { if (e.key === 'Enter' && capture && capture.box === box) stop(true); }, true);
    box.classList.toggle('can-talk', available()); paint(box);
  }

  var style = document.createElement('style'); style.textContent = CSS; document.head.appendChild(style);
  setInterval(function () {
    save();
    var can = available();
    document.querySelectorAll('#sv .ed').forEach(function (x) { if (x.keys && x.classList.contains('can-talk') !== can) { x.classList.toggle('can-talk', can); paint(x); } });
  }, 1000);
  document.addEventListener('visibilitychange', function () { if (document.hidden) { stop(true); save(); } });
  addEventListener('pagehide', save);
  window.SUMMARY_VOICE = { attach: attach, stop: stop, listening: function () { return !!capture; } };
})();
