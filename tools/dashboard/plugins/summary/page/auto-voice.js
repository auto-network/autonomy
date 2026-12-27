/* Auto says its answers, where this computer has a voice (tools/dashboard/auto_voice.py) and they switched it on.
 *
 *   var v = AutoVoice.make({shows, listening, changed});     shows() Auto's page stands in front; listening() a microphone is open; changed() draw the line anew
 *   v.heard(answer)     its newest answer {id, text, at}, each time the page learns of its state      v.sign(answer) the loudspeaker for the line, or null
 *   v.opened()          Auto's page came to the front                                                  v.hush() silent, now
 *   v.left()            and went: silent, and no output of ours runs on
 *
 * - Only a NEW answer, once, and only on the page they last touched: the first page that asks the dashboard has it.
 * - Dictation first: a second sound output beside an open microphone may cost an iPhone the microphone. So while one is open no tap makes or
 *   resumes ours, and it is suspended before a microphone is asked for (dictate.js says so: 'summary:microphone'). Afterwards it is resumed if the
 *   browser lets it; if not, that answer isn't said. A spoken answer may be lost, a dictated word not.
 * - Silence beats everything: a tap, a key, a microphone, the page left or hidden. Nothing is said later instead.
 * - No voice, a voice asleep, or no sound allowed: the page is as it is without one, and nobody is told. */
(function () {
  'use strict';
  var RATE = 24000, TOUCHED = 10 * 60e3, FRESH = 90e3, WAKE = 4 * 60e3;
  function call(way, path, body, signal) {
    return fetch('/api/auto/' + path, { method: way, credentials: 'same-origin', cache: 'no-store', signal: signal, headers: body ? { 'Content-Type': 'application/json' } : undefined, body: body ? JSON.stringify(body) : undefined });
  }
  function make(o) {
    var here = false, aloud = false, known = null, touched = 0, woke = 0, now = null, ctx = null, busy = false;

    function sound() {          /* made and let loose inside a tap: no browser plays anything before one */
      var C = window.AudioContext || window.webkitAudioContext; if (!ctx && C) ctx = new C(); if (ctx && ctx.state !== 'running') ctx.resume().catch(function () {}); return ctx;
    }
    /* a microphone is about to be asked for, or this page isn't in front any more */
    function yields() { hush(); if (ctx && ctx.state !== 'closed') ctx.suspend().catch(function () {}); }
    /* once it is over: whether there is an output that plays */
    function plays() {
      if (!ctx || o.listening()) return Promise.resolve(false); if (ctx.state === 'running') return Promise.resolve(true);
      return Promise.race([ctx.resume().then(function () { return true; }, function () { return false; }), new Promise(function (r) { setTimeout(r, 400, false); })]).then(function (ok) {
        if (ok && !o.listening() && ctx.state === 'running') return true; if (ctx.state !== 'closed') ctx.suspend().catch(function () {}); return false; });
    }
    function hush() {
      var n = now; if (!n) return; now = null; clearInterval(n.watch); n.gone.abort(); n.parts.forEach(function (p) { try { p.onended = null; p.stop(); } catch (e) { /* it was over */ } }); o.changed();
    }
    function over(n) { if (now === n) { now = null; clearInterval(n.watch); o.changed(); } }
    function say(a, again) {
      hush(); var c = sound(); if (!c || !window.AbortController) return;
      var n = now = { id: a.id, gone: new AbortController(), parts: [], at: 0, left: 0, read: false, watch: setInterval(function () { if (o.listening() || !o.shows() || document.hidden) hush(); }, 80) }, odd = null;
      function play(bytes) {
        if (odd) { var j = new Uint8Array(odd.length + bytes.length); j.set(odd); j.set(bytes, odd.length); bytes = j; odd = null; }
        if (bytes.length % 2) { odd = bytes.slice(-1); bytes = bytes.slice(0, -1); } if (!bytes.length) return;
        var v = new DataView(bytes.buffer, bytes.byteOffset, bytes.length), b = c.createBuffer(1, bytes.length / 2, RATE), f = b.getChannelData(0); for (var i = 0; i < f.length; i++) f[i] = v.getInt16(i * 2, true) / 32768;
        var s = c.createBufferSource(); s.buffer = b; s.connect(c.destination); n.at = Math.max(n.at, c.currentTime + (n.at ? 0.02 : 0.1)); s.start(n.at); n.at += b.duration; n.left++; n.parts.push(s);
        s.onended = function () { n.parts.splice(n.parts.indexOf(s), 1); if (!--n.left && n.read) over(n); };
      }
      o.changed();
      call('POST', 'say', { text: String(a.text).replace(/\s+/g, ' ').trim().slice(0, 800), answer: a.id, again: !!again }, n.gone.signal).then(function (r) {
        if (r.status !== 200 || !r.body) { over(n); return; }
        var from = r.body.getReader();
        return (function next() { return from.read().then(function (p) { if (now !== n) return; if (p.done) { n.read = true; if (!n.left) over(n); return; } play(p.value); return next(); }); })();
      }).catch(function () { if (n.left) n.read = true; else over(n); });
    }
    function look() {
      return call('GET', 'voice').then(function (r) { if (!r.ok) throw 0; return r.json(); }).then(function (s) { var was = here + '' + aloud; here = s.here === true; aloud = s.aloud === true; if (was !== here + '' + aloud) o.changed(); }, function () {});
    }
    function wake() { if (here && aloud && Date.now() - woke > WAKE) { woke = Date.now(); call('POST', 'wake').catch(function () {}); } }
    function may() { return here && aloud && o.shows() && !document.hidden && !o.listening() && Date.now() - touched < TOUCHED && !!ctx; }

    /* only while Auto's page stands in front, and never beside an open microphone: an iPhone then changes how it hears */
    function loose(e) { if (aloud && o.shows() && !o.listening() && !(e.target.closest && e.target.closest('.mic'))) sound(); }
    ['pointerdown', 'keydown'].forEach(function (k) { addEventListener(k, function (e) { touched = Date.now(); loose(e); if (!(e.target.closest && e.target.closest('.au-v'))) hush(); }, { capture: true, passive: true }); });
    ['touchend', 'click'].forEach(function (k) { addEventListener(k, loose, { capture: true, passive: true }); });      /* what an iPhone takes for a tap */
    /* a finger elsewhere in the app, around this page: perhaps on the app's own microphone, which says nothing before */
    try { if (window.parent !== window) window.parent.addEventListener('pointerdown', yields, { capture: true, passive: true }); } catch (e) { /* not ours */ }
    document.addEventListener('visibilitychange', function () { if (document.hidden) yields(); else if (o.shows()) look().then(wake); }); addEventListener('pagehide', yields); addEventListener('summary:microphone', yields);

    return {
      hush: hush, left: yields, speaking: function () { return !!now; },
      opened: function () { look().then(wake); },
      heard: function (a) {
        var at = a ? a.at : ''; if (known === null) { known = at; return; }        /* what stood here when the page came isn't new */
        if (!a || !(at > known)) return; known = at;
        /* silent when it can't be heard: the dashboard isn't even asked */
        if (Math.abs(Date.now() - Date.parse(at)) < FRESH && may()) plays().then(function (ok) { if (ok && may() && known === at) say(a); });
      },
      sign: function (a) {
        if (!here || !a) return null; var b = document.createElement('button'), on = aloud; b.type = 'button'; b.className = 'au-x au-v' + (now ? ' now_' : '');
        b.setAttribute('aria-label', 'Auto speaks'); b.setAttribute('aria-pressed', String(on));
        b.innerHTML = '<i aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 9.500v5h3.500L12 18.500v-13L7.500 9.500z"/>' + (on ? '<path d="M15.500 9a4.200 4.200 0 0 1 0 6M18 6.500a8 8 0 0 1 0 11"/>' : '<path d="M16 9.500l5 5M21 9.500l-5 5"/>') + '</svg></i>';
        b.onclick = function (e) {
          e.stopPropagation(); if (busy) return; if (now) { hush(); return; }        /* it speaks: this is silence, not off for good */
          if (!o.listening()) sound(); busy = true; var to = !aloud;
          call('PUT', 'choice', { aloud: to }).then(function (r) { if (!r.ok) throw 0; busy = false; aloud = to; o.changed(); if (to) { woke = 0; wake(); if (!o.listening()) say(a, true); } }).catch(function () { busy = false; });
        };
        return b;
      },
      state: function () { return [here, aloud, !!now]; }
    };
  }
  window.AutoVoice = { make: make };
})();
