/* A page that a session writes, shown inside the front page: the newest version of one design, in a frame that can't act for the person who looks at it.
 *
 *   var f = AutoFrame.open(place, {design, machine, state, went, failed});  f.close();
 *   var w = AutoFrame.watch({design, machine}, function (state, revision) {});  w.close();      its state alone, nothing opened
 *
 * - The frame is sandboxed with allow-scripts and nothing else: no origin of its own, so no cookies, no storage, nothing of this page. Its own policy
 *   stands first in the document and allows no request at all, so what is written in it can't leave it either.
 * - It gets its state by message, {type: 'auto:state', state}, our fonts likewise, and asks for a link by message, {type: 'auto:open', href}. Only pages of this
 *   dashboard open, only on a tap, and it is this page that opens them (*went*, else the whole window).
 * - A new version with the same page and another state is only told the state; another page is put in its place once it has loaded.
 *   *state* hears each state that shows, *failed* that nothing could be shown at all.
 */
(function () {
  'use strict';
  var SANDBOX = 'allow-scripts', OURS = /\/static\/plugins\/summary\/page\/fonts\/[\w-]+\.woff2/, files = {};
  var POLICY = "default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval'; style-src 'unsafe-inline'; img-src data:; form-action 'none'; base-uri 'none'";
  var PAGES = /^\/(session|design|present|graph|bead|mission|tasks)\/[\w@.:~-]+(\/[\w@.:~-]+)*$/;

  /* The address a frame may ask for, or '': a page of this dashboard, never an API, a file or another site. */
  function page(href) {
    var u; if (typeof href !== 'string' || !/^\/[^\/\\]/.test(href)) return '';
    try { u = new URL(href, location.origin); } catch (e) { return ''; }
    return u.origin === location.origin && PAGES.test(u.pathname) ? u.pathname + u.search + u.hash : '';
  }
  /* Its policy lets it load no font, so the ones of ours that it names are read here and handed in, as bytes: [{family, weight, style, path}]. */
  function fonts(html) {
    return (html.match(/@font-face\s*\{[^}]*\}/g) || []).map(function (rule) {
      function of(name) { var m = rule.match(new RegExp('font-' + name + '\\s*:\\s*([^;}]+)')); return m ? m[1].trim() : ''; }
      return { path: (rule.match(OURS) || [''])[0], family: of('family').replace(/["']/g, ''), weight: of('weight') || 'normal', style: of('style') || 'normal' };
    }).filter(function (x) { return x.path && x.family; });
  }
  function bytes(path) {
    return files[path] = files[path] || fetch(path).then(function (r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.arrayBuffer(); }).catch(function () { delete files[path]; return null; });
  }
  function letter(f, html) {
    fonts(html).forEach(function (x) { bytes(x.path).then(function (b) { if (b && f.contentWindow) f.contentWindow.postMessage({ type: 'auto:font', family: x.family, weight: x.weight, style: x.style, data: b }, '*'); }); });
  }
  var TAKES = "addEventListener('message',function(e){var d=e.data;if(e.source!==parent||!d||d.type!=='auto:font')return;e.stopImmediatePropagation();" +
    "new FontFace(d.family,d.data,{weight:d.weight,style:d.style}).load().then(function(f){document.fonts.add(f)},function(){})});";
  /* The policy and the state stand before anything of the page's own. */
  function whole(html, state) {
    return '<!doctype html><html><head><meta http-equiv="Content-Security-Policy" content="' + POLICY + '"><script>' + TAKES + 'window.FIXTURE=' +
      JSON.stringify(state).replace(/</g, '\\u003c') + '<\/script>' + html;
  }

  /* The newest version of a design, now and each time there is another: got({html, state, revision}); failed(why) when it can't be read. */
  function follow(o, got, failed) {
    var topic = 'design:' + o.design, es = window.SUMMARY_EVENTS, turn = 0, closed = false;
    function load() {
      var n = ++turn; if (closed) return;
      fetch('/api/design/' + encodeURIComponent(o.design) + '/full' + (o.machine ? '?_machine=' + encodeURIComponent(o.machine) : ''), { credentials: 'same-origin' }).then(function (r) {
        if (!r.ok) throw new Error('HTTP ' + r.status); return r.json();
      }).then(function (d) {
        var l = d.variants || [], h = l.length ? l[l.length - 1].html : '', s = JSON.parse(d.fixture || '{}');
        if (d.design_id !== o.design || !h || !s || typeof s !== 'object') throw new Error('not that design');
        if (!closed && n === turn) got({ html: h, state: s, revision: d.id });
      }).catch(function (e) { if (!closed && n === turn && failed) failed(e); });
    }
    function back() { if (!document.hidden) load(); }
    document.addEventListener('visibilitychange', back);
    if (es) { es.addEventListener(topic, load); es.addEventListener('open', load); }          // the stream was away: something may have been missed
    load();
    return { close: function () { closed = true; document.removeEventListener('visibilitychange', back); if (es) { es.removeEventListener(topic, load); es.removeEventListener('open', load); } } };
  }
  /* Its state alone, without a frame: got(state, revision), each time it is another. */
  function watch(o, got) {
    var told = ''; return follow(o, function (d) { var s = JSON.stringify(d.state); if (s !== told) { told = s; got(d.state, d.revision); } });
  }

  function open(place, o) {
    var frame = null, coming = null, html = null, state = null, told = '', went_ = 0, closed = false;
    function drop(f) { if (f) f.remove(); }
    function shows() { var s = JSON.stringify(state); if (s === told) return; told = s; if (o.state) o.state(JSON.parse(s)); }
    function tell() { frame.contentWindow.postMessage({ type: 'auto:state', state: state }, '*'); shows(); }       // a frame without an origin has no other address
    function draw(doc, was) {
      var f = document.createElement('iframe'); drop(coming); coming = f;
      f.setAttribute('sandbox', SANDBOX); f.setAttribute('referrerpolicy', 'no-referrer'); f.setAttribute('title', o.title || 'Auto');
      f.style.cssText = 'position:absolute;inset:0;width:100%;height:100%;border:0;visibility:hidden'; f.srcdoc = doc;
      f.onload = function () {
        f.onload = null; if (closed || coming !== f) return; drop(frame); frame = f; coming = null; f.style.visibility = ''; letter(f, html);
        if (state !== was) tell(); else shows();                         // it changed while this was loading
      };
      place.appendChild(f);
    }
    var feed = follow(o, function (d) {
      state = d.state; if (d.html === html) { if (frame && !coming) tell(); return; }
      html = d.html; draw(whole(d.html, d.state), d.state);
    }, function (e) { if (html === null && o.failed) o.failed(e); });
    function heard(e) {
      var to; if (!frame || e.source !== frame.contentWindow || e.origin !== 'null' || !e.data || e.data.type !== 'auto:open') return;
      to = page(e.data.href); if (!to || navigator.userActivation && !navigator.userActivation.isActive || Date.now() - went_ < 1000) return;
      went_ = Date.now(); if (o.went) o.went(to); else window.top.location.href = to;
    }
    addEventListener('message', heard);
    return { close: function () { closed = true; feed.close(); removeEventListener('message', heard); drop(frame); drop(coming); frame = coming = null; } };
  }
  window.AutoFrame = { open: open, watch: watch, page: page };
})();
