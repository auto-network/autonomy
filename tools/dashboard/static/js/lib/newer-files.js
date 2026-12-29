/**
 * An open app keeps the files it was loaded with. It asks, on each change of
 * page and when it is returned to, whether the server's are newer; if so the
 * next change of page loads the app afresh, at the address it went to.
 *
 * It never does while something would be lost: words typed, dictated, attached
 * or not yet sent, a microphone that is on or about to be, a request that
 * changes something and is still under way (loading would cut it off), something
 * being read aloud, an open
 * dialog or the phone's own prompt for a face, finger or password. And never twice
 * for the same files: if they still differ after loading, the app offers the
 * reload once, as it did before, and leaves it at that.
 */
(function () {
  'use strict';
  var TRIED = 'autonomy.loaded-for';      // the version a reload was made for
  var SCROLL = 'autonomy.load-scroll';

  function mine() {
    var m = document.querySelector('meta[name="autonomy-page-version"]');
    var v = m && m.getAttribute('content');
    return v && v !== '__PAGE_VERSION__' ? v : '';
  }
  function store(name) {
    try { return (window.Alpine && window.Alpine.store(name)) || null; } catch (_e) { return null; }
  }

  /* Requests that change something and have not come back, in the app and in
     its frames. One sent with keepalive outlives the page, so it isn't counted. */
  var underWay = 0;
  function writes(method) { return !/^(get|head|options)$/i.test(method || 'GET'); }
  function watch(page) {
    try {
      if (!page || page.__writesWatched || !page.document) return;
      page.__writesWatched = true;
      var fetch = page.fetch;
      if (fetch) {
        page.fetch = function (input, init) {
          var asked = fetch.apply(this, arguments);
          var method = (init && init.method) || (input && input.method);
          if (!writes(method) || (init && init.keepalive) || !asked || !asked.then) return asked;
          underWay++;
          asked.then(came, came);
          return asked;
        };
      }
      var xhr = page.XMLHttpRequest && page.XMLHttpRequest.prototype;
      if (xhr) {
        var opened = xhr.open, sent = xhr.send;
        xhr.open = function (method) { this.__writes = writes(method); return opened.apply(this, arguments); };
        xhr.send = function () {
          if (this.__writes) { underWay++; this.addEventListener('loadend', came, { once: true }); }
          return sent.apply(this, arguments);
        };
      }
      page.document.addEventListener('load', function (e) { if (e.target && e.target.tagName === 'IFRAME') watch(e.target.contentWindow); }, true);
      Array.prototype.forEach.call(page.document.querySelectorAll('iframe'), function (frame) { watch(frame.contentWindow); });
    } catch (_e) { /* a frame from elsewhere: nothing of the app's */ }
  }

  /* The next changes of page within *ms* load nothing: a tap has just asked for something that isn't there yet. */
  var keptUntil = 0;
  function keep(ms) { keptUntil = Math.max(keptUntil, Date.now() + ms); }
  /* Some acts are a chain of writes with work between them: after one comes back the next may follow. */
  var BETWEEN = 3000;
  function came() { underWay--; keep(BETWEEN); }

  /* What the server answered about its files. */
  function told(theirs) {
    var app = store('app'), have = mine();
    theirs = String(theirs || '');
    if (!app || !have || !theirs) return;
    if (theirs === have) { try { window.sessionStorage.removeItem(TRIED); } catch (_e) {} return; }
    if (app.reloadDismissed !== theirs) app.reloadNeeded = theirs;
  }

  function filled(e) {
    // A box of words the front page draws: what stands in it counts, whatever state it is in.
    if (e.hasAttribute('contenteditable') || e.getAttribute('role') === 'textbox' && !('value' in e)) return !!String(e.textContent || '').trim();
    return e.value !== e.defaultValue && !!String(e.value || '').trim();
  }
  function open(e) {
    return e.getClientRects().length > 0 && !e.closest('[inert]') && e.ownerDocument.defaultView.getComputedStyle(e).visibility !== 'hidden';
  }

  /* Something is being read aloud: the phone's own voice, or Auto's. */
  function aloud(page) {
    var phone = page.speechSynthesis;
    if (phone && (phone.speaking || phone.pending)) return true;
    var voice = page.AutoVoice && page.AutoVoice.player && page.AutoVoice.player();
    return !!(voice && voice.says());
  }

  function inDocument(doc) {
    if (Array.prototype.some.call(doc.querySelectorAll('dialog[open], [role="dialog"], [role="alertdialog"], [aria-modal="true"]'), open)) return true;
    var boxes = 'textarea, [role="textbox"], input:not([type]), input[type="text"], input[type="password"], input[type="email"], input[type="url"], input[type="number"], input[type="tel"], [contenteditable="true"], [contenteditable=""]';
    if (Array.prototype.some.call(doc.querySelectorAll(boxes), filled)) return true;
    var page = doc.defaultView;
    if (page && aloud(page)) return true;
    if (page && page.SUMMARY_VOICE && page.SUMMARY_VOICE.listening && page.SUMMARY_VOICE.listening()) return true;
    if (page && page.SUMMARY_VIEW && page.SUMMARY_VIEW.photos && page.SUMMARY_VIEW.photos()) return true;
    return Array.prototype.some.call(doc.querySelectorAll('iframe'), function (frame) {
      var inner = null;
      try { inner = frame.contentDocument; } catch (_e) {}
      return !!inner && inDocument(inner);
    });
  }

  /* Would loading the app afresh lose something? "Can't tell" counts as yes. */
  function holds() {
    try {
      if (underWay > 0 || Date.now() < keptUntil) return true;
      var auth = window.Autonomy && window.Autonomy.systemAuth;
      if (auth && auth.active) return true;
      /* Files attached in a box that keeps them in memory only. */
      if (window.Alpine && window.Alpine.$data && Array.prototype.some.call(document.querySelectorAll('[x-data]'), function (e) {
        var data = window.Alpine.$data(e);
        return !!(data && data.attachments && data.attachments.length && 'uploading' in data);
      })) return true;
      var voice = store('voice');
      if (voice && (voice.carried || voice.micMode === 'listening' || voice.micMode === 'vad_paused'
          || String(voice.bufferText || '').trim() || (voice.attachments || []).length || voice.sheetOpen)) return true;
      var sessions = store('sessions') || {};
      if (Object.keys(sessions).some(function (k) { return sessions[k] && sessions[k].outbox; })) return true;
      var kept = window.localStorage;
      if (JSON.parse(kept.getItem('autonomy.voice.unsent') || '[]').length) return true;
      for (var i = 0; i < kept.length; i++) if (String(kept.key(i)).indexOf('sessionOutbox:') === 0) return true;
      return inDocument(document);
    } catch (_e) { return true; }
  }

  /* On a change of page: true when the app is being loaded afresh instead. */
  function load() {
    var app = store('app');
    var theirs = app && (app.reloadNeeded || app.reloadDismissed);
    if (!theirs || theirs === mine() || window.navigator.onLine === false) return false;
    try {
      if (window.sessionStorage.getItem(TRIED) === theirs || holds()) return false;
      window.sessionStorage.setItem(TRIED, theirs);
      var at = window.history.state && window.history.state.scrollY;
      if (at) window.sessionStorage.setItem(SCROLL, String(at));
    } catch (_e) { return false; }      // without the mark it could repeat itself
    window.location.reload();
    return true;
  }

  /* After such a load: where they had scrolled to. */
  function restore() {
    var at = 0;
    try { at = Number(window.sessionStorage.getItem(SCROLL)) || 0; window.sessionStorage.removeItem(SCROLL); } catch (_e) {}
    if (at) window.setTimeout(function () { window.scrollTo(0, at); }, 500);
  }

  window.NewerFiles = { told: told, holds: holds, keep: keep, load: load, restore: restore };
  watch(window);
  restore();
})();
