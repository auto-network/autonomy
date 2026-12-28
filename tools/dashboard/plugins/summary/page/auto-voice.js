/* Auto says its answers, where this computer has a voice (tools/dashboard/auto_voice.py) and they switched it on.
 *
 *   var v = AutoVoice.make({shows, listening, changed});     shows() Auto's page stands in front; listening() a microphone is open; changed() draw the line anew;
 *                                                          sorry(tap) it can't be heard; tap: a tap on the loudspeaker would do it
 *   v.heard(answers)    its answers [{id, text, at}], the newest last, each time the page learns of its state      v.sign(answer) the loudspeaker for the line, or null
 *   v.opened()          Auto's page came to the front                                                  v.hush() silent, now
 *   v.left()            and went: silent, and no output of ours is left
 *
 * - Only a NEW answer, once, and only on the page they last touched: the first page that asks the dashboard has it.
 * - A conversation: they dictate, tap Send, and it answers aloud, each time. Dictation first: a second sound output beside an open microphone may cost
 *   an iPhone the microphone. So ours is closed before one opens (dictate.js says so: 'summary:microphone'), and the tap on Send makes a new one. Never
 *   is one suspended and resumed: Safari's engine then says "running" while the clock of the output stands still and nothing sounds. So whether it plays
 *   is read from that clock alone, and one that stands is replaced once.
 * - One answer after the other, each to its last word: a new one waits until the one before is over.
 * - Only two things stop it: they start to talk (a microphone opens), or they tap the loudspeaker. A tap anywhere else, a key, scrolling, a menu,
 *   another organization or another page of the dashboard don't. What a microphone stopped isn't said later by itself; the loudspeaker says it.
 * - Another page of the dashboard takes the front page's frame away, so the player lives in the window around it (AUTO_VOICE there), and each front
 *   page that comes attaches to it. Loading the whole window anew ends it: nothing of a page outlives that.
 * - An output of ours that says nothing is closed when the loudspeaker is off or Auto's page isn't in front; the next tap there makes one, or the
 *   next answer where the browser allows it.
 * - What became of each answer goes to the dashboard's log, never a word of it. */
(function () {
  'use strict';
  /* All of it, in one function that needs nothing from around it: the window that keeps the player makes its own from these words. */
  function keeper() {
    var RATE = 24000, TOUCHED = 10 * 60e3, FRESH = 180e3, WAKE = 4 * 60e3;
    function call(way, path, body, signal) {
      return fetch('/api/auto/' + path, { method: way, credentials: 'same-origin', cache: 'no-store', signal: signal, headers: body ? { 'Content-Type': 'application/json' } : undefined, body: body ? JSON.stringify(body) : undefined });
    }
    var o = null, page = null, here = false, aloud = false, known = null, touched = 0, woke = 0, now = null, ctx = null, clock = [], dead = false, busy = false, missed = null, sent = 0, waits = [], asks = false;

    /* the front page that is there now; the one before may be gone with its frame */
    function shows() { return !!page && !page.closed && o.shows(); }
    function listening() {
      try { var v = window.Alpine && window.Alpine.store('voice'); if (v && v.boundSessionId && (v.micMode === 'listening' || v.micMode === 'vad_paused')) return true; } catch (e) { /* no capsule here */ }
      return !!page && !page.closed && o.listening();
    }
    function changed() { if (page && !page.closed) o.changed(); }
    function sorry(tap) { if (page && !page.closed && o.sorry) o.sorry(tap); }
    function idle() { return !now && !asks && !waits.length; }

    function make_() { var C = window.AudioContext || window.webkitAudioContext, was = ctx; if (!C) return; ctx = new C(); clock = [ctx, -1, 0]; dead = false; if (was && was.state !== 'closed') was.close().catch(function () {}); }
    /* a microphone opens, the loudspeaker is off, or Auto's page isn't in front: no output of ours */
    function drop(why) { hush(why); var was = ctx; ctx = null; if (was && was.state !== 'closed') was.close().catch(function () {}); }
    function resumes() { if (ctx && ctx.state !== 'running') ctx.resume().catch(function () {}); }
    /* its clock stood still for a while though it says it runs */
    function stands() { if (!ctx || ctx.state !== 'running') return false; if (clock[1] !== ctx.currentTime) { clock = [ctx, ctx.currentTime, Date.now()]; return false; } return Date.now() - clock[2] > 700; }
    /* inside a tap: no browser plays anything before one */
    function sound() { if (!ctx || dead || stands()) make_(); resumes(); return ctx; }
    function runs(ms) {
      var c = ctx, t = c.currentTime, end = Date.now() + ms;
      return new Promise(function (ok) { (function look() { if (c.state === 'running' && c.currentTime > t) ok(true); else if (Date.now() > end) ok(false); else setTimeout(look, 20); })(); });
    }
    /* whether it can be heard now; an output that stands is replaced, which some browsers allow without a tap */
    function plays() {
      if (!ctx) make_(); var c = ctx; if (!c) return Promise.resolve(false); resumes();
      return runs(400).then(function (ok) { if (ctx !== c) return false; if (ok) return true; make_(); resumes(); return runs(400).then(function (ok) { dead = !ok; return ok && !!ctx; }); });
    }
    function tell(end, why, n) {
      var c = ctx; call('POST', 'told', { end: end, why: why || '', waited: n && n.first ? n.first - n.asked : 0, ready: n && n.ready ? n.ready - n.asked : 0, bytes: n ? n.bytes : 0, played: n && n.at ? Math.max(0, Math.round((Math.min(c.currentTime, n.at) - n.from) * 1000)) : 0, state: c ? c.state : 'none' }).catch(function () {});
    }
    function ends(n, end, why) {
      if (now !== n) return; now = null; clearInterval(n.watch); tell(end, why, n); n.gone.abort(); n.parts.forEach(function (p) { try { p.onended = null; p.stop(); } catch (e) { /* it was over */ } });
      if (end === 'failed' || why === 'microphone') missed = n.id; if (end === 'cut') waits = []; changed();
      if (end === 'failed' && why !== 'said') sorry(why === 'silent' || why === 'busy'); turn();
      if (idle() && (!shows() || document.hidden)) drop('left');
    }
    function hush(why) { waits = []; if (now) ends(now, 'cut', why || 'left'); }
    function say(a, again) {
      if (!ctx || !window.AbortController) return; missed = null;
      var odd = null, held = [], n = now = { id: a.id, again: !!again, gone: new AbortController(), parts: [], at: 0, from: 0, left: 0, read: false, asked: Date.now(), first: 0, ready: 0, bytes: 0, watch: setInterval(function () {
        if (listening()) drop('microphone'); else if (!document.hidden && n.at && (stands() || held_())) { dead = true; ends(n, 'failed', 'silent'); } }, 80) };
      /* the system took the output (a call, the screen locked) and doesn't give it back */
      function held_() { if (!ctx || ctx.state === 'running') { n.lost = 0; return false; } resumes(); n.lost = n.lost || Date.now(); return Date.now() - n.lost > 3000; }
      function play(bytes) {
        if (odd) { var j = new Uint8Array(odd.length + bytes.length); j.set(odd); j.set(bytes, odd.length); bytes = j; odd = null; }
        if (bytes.length % 2) { odd = bytes.slice(-1); bytes = bytes.slice(0, -1); } if (!bytes.length) return;
        var c = ctx, v = new DataView(bytes.buffer, bytes.byteOffset, bytes.length), b = c.createBuffer(1, bytes.length / 2, RATE), f = b.getChannelData(0), begins = !n.at; for (var i = 0; i < f.length; i++) f[i] = v.getInt16(i * 2, true) / 32768;
        var s = c.createBufferSource(); s.buffer = b; s.connect(c.destination); n.at = Math.max(n.at, c.currentTime + (begins ? 0.1 : 0.02)); if (begins) n.from = n.at; s.start(n.at); n.at += b.duration; n.left++; n.parts.push(s); if (begins) changed();
        s.onended = function () { n.parts.splice(n.parts.indexOf(s), 1); n.left--; done(); };
      }
      function done() { if (n.read && !held && !n.left) ends(n, n.at ? 'spoken' : 'failed', n.at ? '' : 'nothing'); }
      function comes(bytes) {
        n.bytes += bytes.length; if (!held) { play(bytes); return; } held.push(bytes); if (n.first) return; n.first = Date.now();
        plays().then(function (ok) { if (now !== n) return; if (!ok) { ends(n, 'failed', 'silent'); return; } var h = held; held = null; n.ready = Date.now(); h.forEach(play); done(); });
      }
      changed(); ask(0);
      /* the voice stays silent for a moment after anybody's last dictated word: then it is asked again, for ten seconds */
      function ask(tries) { call('POST', 'say', { text: String(a.text).replace(/\s+/g, ' ').trim().slice(0, 800), answer: a.id, again: !!again || tries > 0 }, n.gone.signal).then(function (r) {
        if (r.status !== 200 || !r.body) { var why = r.headers && r.headers.get('X-Auto-Voice'); if (now === n && why === 'busy' && tries < 8) { setTimeout(function () { if (now === n) ask(tries + 1); }, 1200); return; } ends(n, 'failed', why === 'said' || why === 'busy' ? why : 'service'); return; }
        var from = r.body.getReader();
        return (function next() { return from.read().then(function (p) { if (now !== n) return; if (p.done) { n.read = true; if (!n.first) held = null; done(); return; } comes(p.value); return next(); }); })();
      }).catch(function () { if (now !== n) return; if (n.first) { n.read = true; done(); } else ends(n, 'failed', 'service'); }); }
    }
    /* the next one that waits, once nothing is said */
    function turn() {
      if (now || asks || !waits.length) return; var a = waits.shift(), why = cannot();
      function not(w) { missed = a.id; tell('skipped', w); changed(); }
      if (why) { if (why !== 'off') not(why); turn(); return; } asks = true;
      plays().then(function (ok) { asks = false; if (now) return; why = cannot(); if (ok && !why) { say(a); return; } if (why !== 'off') not(why || 'silent'); if (!why) sorry(true); turn(); });
    }
    function look() {
      return call('GET', 'voice').then(function (r) { if (!r.ok) throw 0; return r.json(); }).then(function (s) { var was = here + '' + aloud; here = s.here === true; aloud = s.aloud === true; if (!aloud) drop('left'); if (was !== here + '' + aloud) changed(); }, function () {});
    }
    function wake() { if (here && aloud && Date.now() - woke > WAKE) { woke = Date.now(); call('POST', 'wake').catch(function () {}); } }
    /* why one that comes now isn't said; '' when it is. One that already waits is only held back by cannot(): where they look since doesn't matter. */
    function cannot() { return !here || !aloud ? 'off' : listening() ? 'microphone' : ''; }
    function no() { return cannot() || (!shows() ? 'left' : document.hidden ? 'hidden' : Date.now() - touched >= TOUCHED ? 'elsewhere' : ''); }

    /* any tap while Auto's page stands in front; while a microphone is open only the one that sends, and never the one that opens it */
    function loose(e) {
      var at = function (q) { return !!(e.target.closest && e.target.closest(q)); }; if (!aloud || !shows() || at('.mic')) return;
      if (listening()) { if (!at('.send') && !(e.key === 'Enter' && at('.ed'))) return; sent = Date.now(); } sound();
    }
    /* the app's own microphone says nothing before it opens. After Send ours stands beside one for the moment it takes to close */
    setInterval(function () { if (ctx && listening() && Date.now() - sent > 3000) drop('microphone'); }, 200);
    document.addEventListener('visibilitychange', function () {
      if (document.hidden) { if (idle()) drop('left'); return; }
      clock = [ctx, -1, 0]; if (now) resumes(); if (shows()) look().then(wake);
    });
    addEventListener('pagehide', function () { drop('left'); });
    /* it sleeps after ten minutes and needs as many seconds to wake: not while they sit in front of it */
    setInterval(function () { if (shows() && !document.hidden && !listening() && Date.now() - touched < TOUCHED) wake(); }, 30e3);

    var api = {
      hush: hush, left: function () { if (idle()) drop('left'); }, speaking: function () { return !!now; },
      opened: function () { look().then(wake); },
      heard: function (all) {
        all = [].concat(all || []); var last = all.length ? all[all.length - 1].at : ''; if (known === null) { known = last; return; }        /* what stood here when the page came isn't new */
        all.filter(function (a) { return a.at > known; }).forEach(function (a) {
          var why = no(); if (Math.abs(Date.now() - Date.parse(a.at)) >= FRESH) { if (!why) tell('skipped', 'old'); } else if (!why) waits.push(a); else if (why !== 'off') { missed = a.id; tell('skipped', why); changed(); } });
        if (last > known) known = last; turn();
      },
      sign: function (a) {
        if (!here || !a) return null; var b = page.document.createElement('button'), on = aloud; b.type = 'button'; b.className = 'au-x au-v' + (!now ? '' : now.at ? ' now_' : ' soon_');
        b.setAttribute('aria-label', now && !now.at ? 'Auto is about to speak' : on && !now && missed === a.id ? 'Hear this answer' : 'Auto speaks'); b.setAttribute('aria-pressed', String(on));
        b.innerHTML = '<i aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 9.500v5h3.500L12 18.500v-13L7.500 9.500z"/>' + (on ? '<path d="M15.500 9a4.200 4.200 0 0 1 0 6M18 6.500a8 8 0 0 1 0 11"/>' : '<path d="M16 9.500l5 5M21 9.500l-5 5"/>') + '</svg></i>';
        b.onclick = function (e) {
          e.stopPropagation(); if (busy) return; if (now) { hush('tap'); return; }        /* it speaks, or is about to: this is silence, not off for good */
          if (!listening()) sound(); if (aloud && missed === a.id) { if (!listening()) { hush('newer'); say(a, true); } return; }        /* what they missed, not off */
          busy = true; var to = !aloud;
          call('PUT', 'choice', { aloud: to }).then(function (r) { if (!r.ok) throw 0; busy = false; aloud = to; if (!to) drop('tap'); changed(); if (to) { woke = 0; wake(); if (!listening()) { hush('newer'); say(a, true); } } }).catch(function () { busy = false; });
        };
        return b;
      },
      state: function () { return [here, aloud, !now ? 0 : now.at ? 2 : 1, missed]; }
    };

    /* a front page comes: its taps make the output (no browser plays anything before one), and what stands there isn't new */
    return function (callbacks, frame) {
      o = callbacks; page = frame; known = null;
      ['pointerdown', 'keydown'].forEach(function (k) { frame.addEventListener(k, function (e) { touched = Date.now(); loose(e); }, { capture: true, passive: true }); });
      ['touchend', 'click'].forEach(function (k) { frame.addEventListener(k, loose, { capture: true, passive: true }); });      /* what an iPhone takes for a tap */
      frame.addEventListener('summary:microphone', function () { sent = 0; drop('microphone'); });
      return api;
    };
  }
  var host = window;
  try { if (window.parent !== window && window.parent.document) host = window.parent; } catch (e) { /* not ours: the player stays here */ }
  window.AutoVoice = { make: function (callbacks) {
    if (!host.AUTO_VOICE) host.AUTO_VOICE = host === window ? keeper() : host.eval('(' + keeper + ')()');
    return host.AUTO_VOICE(callbacks, window);
  } };
})();
