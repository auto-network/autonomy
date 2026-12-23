/**
 * Layout recorder: what the iPhone Home Screen app really measured.
 *
 * iOS reports the window height wrongly at times, and no desktop browser can
 * show when. This keeps the last few minutes of measurements in memory and
 * posts them to /api/diag/layout when the page does not fit the screen. It
 * only reads: it sets no style, class or property on the app.
 *
 * Runs only in the installed app (navigator.standalone). Rows hold numbers and
 * the fixed words in EVENTS and PAGES: no text, address, session name or key.
 * The server keeps nothing unless the layout.recorder_enabled flag is on.
 *
 * Columns (CSS pixels unless noted):
 *   t ms since page start | ev event | vis 1 visible | kb 1 a text box has focus
 *   pg page | iw ih oh window inner width/height, outer height
 *   vh vt vp vs visual viewport height, offsetTop, pageTop, scale | sy scrollY
 *   ch dh document clientHeight, scrollHeight | lvh dvh svh the CSS units
 *   sat sab safe areas | ah --app-height
 *   ht hb header top/bottom
 *   ct cb top/bottom of the session page's composer or the front page's reply bar
 *   lb 1 while a picture or file is open over the session (it allows zoom)
 */
(function () {
  'use strict';

  var COLUMNS = ['t', 'ev', 'vis', 'kb', 'pg', 'iw', 'ih', 'oh', 'vh', 'vt', 'vp', 'vs', 'sy',
    'ch', 'dh', 'lvh', 'dvh', 'svh', 'sat', 'sab', 'ah', 'ht', 'hb', 'ct', 'cb', 'lb'];
  var PAGES = ['summary', 'session', 'sessions', 'worktrees', 'design', 'present', 'presentations',
    'notes', 'mission', 'beads', 'search', 'terminal'];
  var MAX_ROWS = 180;
  var MAX_PINNED = 60;        // together 240, the most the server takes
  var FIRST_MS = 60 * 1000;
  var KEEP_MS = 5 * 60 * 1000;
  var SETTLE_MS = [100, 400, 1000, 2600];
  var HEARTBEAT_MS = 5000;
  var CONFIRM_MS = 1500;
  var MIN_SAVE_GAP_MS = 60 * 1000;
  var BASELINE_MS = 8000;
  var SLACK = 8;

  // Pages whose text boxes are in a frame, where the focus cannot be seen from
  // here. Only there does a short window alone mean a keyboard: anywhere else,
  // short with nothing focused is a window that stayed short, a fault to keep.
  // Sideways the window is always short, so size says nothing.
  var FRAMED = ['design', 'present', 'presentations', 'mission'];
  function keyboardUp(row, screenHeight) {
    if (row.vh >= screenHeight * 0.75) return false;
    return !!row.kb || (FRAMED.indexOf(row.pg) >= 0 && row.iw < screenHeight * 0.75);
  }

  /** Why this row is wrong, or null. Pure, so recordings can be judged in tests. */
  function judge(row, screenHeight) {
    if (!row.vis) return null;
    // Zoomed in, the window reports the magnified part only: positions say
    // nothing about the layout, but a zoom that stays is worth knowing about.
    if (row.vs > 1.05) return 'zoomed-in';
    var keyboard = keyboardUp(row, screenHeight);
    // With no top inset the page starts below the status bar, so a window as
    // tall as the whole screen cannot be true.
    if (!keyboard && row.sat === 0 && row.ih >= screenHeight && row.ih > row.iw) return 'window-too-tall';
    if (row.cb === null) return null;
    // Compared in page coordinates. With the keyboard up the installed app
    // scrolls the page and reports that scroll again as offsetTop, and
    // innerHeight can trail the visible height; pageTop counts it once.
    var gap = (row.cb + row.sy) - (row.vp + row.vh);
    if (gap > SLACK) return keyboard ? 'composer-under-keyboard' : 'composer-low';
    if (gap < -SLACK) return keyboard ? 'gap-above-keyboard' : 'composer-high';
    return null;
  }

  function start(win) {
    var doc = win.document;
    var rows = [];
    var pinned = [];          // the first minute, and every change of the page's height
    var early = win.__layoutEarly || [];
    var badReason = null;
    var badSince = 0;
    var savedReason = null;
    var leftSaved = false;
    var lastSaveAt = -Infinity;
    var restHeight = {};
    var disabled = false;
    var probe = null;

    function now() { return Math.round(win.performance.now()); }
    function round(n) { return typeof n === 'number' && isFinite(n) ? Math.round(n * 10) / 10 : null; }

    // A height in pixels, or null when the page keeps none and CSS decides.
    function stored(value) { return /px\s*$/.test(value) ? round(parseFloat(value)) : null; }

    // Zero-size and size-contained: measures the CSS units, moves nothing.
    function makeProbe() {
      var box = doc.createElement('div');
      box.setAttribute('aria-hidden', 'true');
      box.style.cssText = 'position:absolute;top:0;left:0;width:0;height:0;overflow:hidden;'
        + 'visibility:hidden;pointer-events:none;contain:strict';
      ['100lvh', '100dvh', '100svh', 'env(safe-area-inset-top,0px)', 'env(safe-area-inset-bottom,0px)']
        .forEach(function (height) {
          var el = doc.createElement('div');
          el.style.cssText = 'width:0;height:' + height;
          box.appendChild(el);
        });
      doc.body.appendChild(box);
      return box;
    }

    function shown(selector) {
      var all = doc.querySelectorAll(selector);
      for (var i = 0; i < all.length; i++) {
        var r = all[i].getBoundingClientRect();
        if (r.height > 0 && r.width > 0) return r;
      }
      return null;
    }

    function page() {
      var first = win.location.pathname.split('/')[1] || '';
      return first === '' ? 'front' : (PAGES.indexOf(first) >= 0 ? first : 'other');
    }

    // The front page is a same-origin frame, read from here and left alone.
    function frontFrame() {
      var frame = doc.getElementById('summary-frame');
      try { return frame && frame.contentDocument ? frame : null; } catch (e) { return null; }
    }

    // Its reply bar sits on the frame's bottom edge, in the frame's coordinates.
    function replyBar() {
      var frame = frontFrame();
      var bar = frame && frame.contentDocument.querySelector('.say');
      if (!bar) return null;
      var r = bar.getBoundingClientRect();
      var top = frame.getBoundingClientRect().top;
      return r.height > 0 ? { top: top + r.top, bottom: top + r.bottom } : null;
    }

    function typing() {
      var el = doc.activeElement;
      var frame = frontFrame();
      if (frame && el === frame) el = frame.contentDocument.activeElement;
      return !!el && (el.isContentEditable || /^(INPUT|TEXTAREA)$/.test(el.tagName)) ? 1 : 0;
    }

    function measure(ev) {
      if (!probe || !probe.isConnected) probe = makeProbe();
      var units = Array.prototype.map.call(probe.children, function (el) {
        return round(el.getBoundingClientRect().height);
      });
      var vv = win.visualViewport || {};
      var root = doc.documentElement;
      var pg = page();
      var header = shown('.sv-header') || shown('header[data-app-chrome]');
      var composer = pg === 'session' ? shown('.sv-input') : (pg === 'summary' ? replyBar() : null);
      return {
        t: now(), ev: ev, vis: doc.visibilityState === 'visible' ? 1 : 0, kb: typing(), pg: pg,
        iw: win.innerWidth, ih: win.innerHeight, oh: win.outerHeight,
        vh: round(vv.height), vt: round(vv.offsetTop), vp: round(vv.pageTop), vs: round(vv.scale), sy: round(win.scrollY),
        ch: root.clientHeight, dh: root.scrollHeight,
        lvh: units[0], dvh: units[1], svh: units[2], sat: units[3], sab: units[4],
        ah: stored(root.style.getPropertyValue('--app-height')),
        ht: header ? round(header.top) : null, hb: header ? round(header.bottom) : null,
        ct: composer ? round(composer.top) : null, cb: composer ? round(composer.bottom) : null,
        lb: doc.querySelector('.sc-va-lightbox') ? 1 : 0,
      };
    }

    function same(a, b) {
      return COLUMNS.every(function (c) { return c === 't' || c === 'ev' || a[c] === b[c]; });
    }

    function save(reason) {
      if (disabled) return;
      lastSaveAt = now();
      var body = JSON.stringify({
        reason: reason, page_age_ms: now(), early: early.slice(0, 40),
        screen: { w: win.screen.width, h: win.screen.height, dpr: round(win.devicePixelRatio) },
        columns: COLUMNS,
        rows: pinned.concat(rows).map(function (row) { return COLUMNS.map(function (c) { return row[c]; }); }),
      });
      try {
        // keepalive: the operator's cure is a force quit, moments after this.
        win.fetch('/api/diag/layout', {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body: body, keepalive: true,
        }).then(function (response) {
          if (response.status === 403) disabled = true;
        }).catch(function () { /* diagnostics never disturb the app */ });
      } catch (e) { /* same */ }
    }

    function consider(row, leaving) {
      var reason = judge(row, win.screen.height);
      // At rest the height should never change at one width. When it does, one
      // of the two readings is wrong even if everything on the page agrees.
      if (!reason && row.vis && !row.kb && !keyboardUp(row, win.screen.height) && row.ev === 'settle') {
        var before = restHeight[row.iw];
        if (before !== undefined && Math.abs(before - row.ih) > 4) reason = 'height-moved';
        else restHeight[row.iw] = row.ih;
      }
      if (!reason) {
        if (row.vis && row.ev !== 'heartbeat') {
          // How it ended is half the evidence: by itself, or never.
          // (A moved height is accepted once saved, which is not a recovery.)
          if (savedReason && savedReason !== 'height-moved') save('back-to-normal');
          badReason = null; savedReason = null; leftSaved = false;
        }
        if (!leaving) return;
        reason = badReason;
        if (!reason) return;
      }
      if (reason !== badReason) { badReason = reason; badSince = row.t; }
      if (reason === savedReason) {
        // Still wrong as the operator leaves, often to force-quit.
        if (leaving && !leftSaved) { leftSaved = true; save('left-while-wrong'); }
        return;
      }
      var confirmed = row.t - badSince >= CONFIRM_MS;
      if (!confirmed && !leaving) { win.setTimeout(function () { sample('settle'); }, CONFIRM_MS + 100); return; }
      if (row.t - lastSaveAt < MIN_SAVE_GAP_MS && !leaving) return;
      if (reason === 'height-moved') restHeight[row.iw] = row.ih;
      savedReason = reason;
      save(reason);
    }

    function sample(ev) {
      var row;
      try { row = measure(ev); } catch (e) { return; }
      var last = rows[rows.length - 1];
      // Real events are kept even when nothing moved: their order is evidence.
      if ((ev !== 'settle' && ev !== 'heartbeat' && ev !== 'vvscroll') || !last || !same(row, last)) {
        rows.push(row);
      }
      if (last && last.ah !== row.ah) { last.pin = true; row.pin = true; }
      while (rows.length > MAX_ROWS || (rows.length && row.t - rows[0].t > KEEP_MS)) {
        var old = rows.shift();
        if (!old.pin && old.t >= FIRST_MS) continue;
        if (pinned.length >= MAX_PINNED) {
          // A change of the height is worth more than a busy first minute.
          var spare = pinned.map(function (r) { return !!r.pin; }).lastIndexOf(false);
          if (!old.pin || spare < 0) continue;
          pinned.splice(spare, 1);
        }
        pinned.push(old);
      }
      consider(row, ev === 'hidden' || ev === 'pagehide');
    }

    function on(target, type, ev) {
      if (!target || !target.addEventListener) return;
      target.addEventListener(type, function () {
        sample(typeof ev === 'function' ? ev() : ev);
        SETTLE_MS.forEach(function (ms) { win.setTimeout(function () { sample('settle'); }, ms); });
      }, { passive: true });
    }

    on(win, 'resize', 'resize');
    on(win, 'orientationchange', 'rotate');
    on(win, 'pageshow', 'pageshow');
    on(win, 'pagehide', 'pagehide');
    on(win, 'popstate', 'route');
    on(doc, 'visibilitychange', function () { return doc.visibilityState === 'visible' ? 'visible' : 'hidden'; });
    on(doc, 'focusin', 'focusin');
    on(doc, 'focusout', 'focusout');
    on(win.visualViewport, 'resize', 'vvresize');
    var scrollWait = 0;
    if (win.visualViewport && win.visualViewport.addEventListener) {
      win.visualViewport.addEventListener('scroll', function () {
        if (scrollWait) return;
        scrollWait = win.setTimeout(function () { scrollWait = 0; sample('vvscroll'); }, 100);
      }, { passive: true });
    }
    win.setInterval(function () { if (doc.visibilityState === 'visible') sample('heartbeat'); }, HEARTBEAT_MS);

    if (win.__layoutEarlyStop) win.__layoutEarlyStop();
    sample('start');
    SETTLE_MS.forEach(function (ms) { win.setTimeout(function () { sample('settle'); }, ms); });
    // One healthy (or not) reading per launch: the geometry everything else is
    // compared with, and the phone's own version string from the request.
    win.setTimeout(function () { sample('heartbeat'); save('baseline'); lastSaveAt = -Infinity; }, BASELINE_MS);

    return { sample: sample, save: save, rows: rows };
  }

  window.LayoutRecorder = { start: start, judge: judge, COLUMNS: COLUMNS };
  if (window.navigator.standalone === true) window.layoutRecorder = start(window);
})();
