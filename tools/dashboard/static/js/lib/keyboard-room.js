/**
 * What an open phone keyboard leaves of the page. One reading for every page
 * that has to fit itself above the keyboard (front page, session page).
 *
 * iOS shrinks only the visual viewport and pans it, and does not always pan far
 * enough: when the keyboard grew by 27 points it moved the page by 16, and the
 * bottom 11 of the session's text box stayed behind it (recorded 2026-12-23).
 *
 *   up     the keyboard is open (a phone held upright, not a zoomed page)
 *   above  how far the visible part starts below the top of the window
 *   cover  how much of the page's bottom is behind the keyboard
 */
(function () {
  'use strict';

  // While the keyboard opens, iOS reports it before it has moved the page: at
  // first everything below looks covered, then less and less until nothing is.
  // Only a cover that stays is one to fit, and never one that large.
  var MOST = 120;
  // No keyboard leaves less than this of a phone held upright. After the phone
  // had been turned and the app left and opened again, iOS reported a visible
  // height of -62 and kept to it; taken for a keyboard, it squeezed the front
  // page to nothing until the app was started anew (recorded on an iPhone).
  var LEAST = 120;
  var STILL_MS = 150;

  function read(win) {
    var vv = win.visualViewport;
    var up = !!vv && vv.height >= LEAST && vv.height < win.screen.height * 0.75
      && win.innerWidth < 768 && !(vv.scale > 1.05);
    if (!up) return { up: false, above: 0, cover: 0 };
    return {
      up: true, above: vv.offsetTop,
      cover: Math.max(0, win.document.documentElement.clientHeight - vv.offsetTop - vv.height),
    };
  }

  /** Keeps --keyboard-cover right on the session page of the installed app. */
  function follow(win) {
    var root = win.document.documentElement;
    if (!win.visualViewport || !root.classList.contains('ios-standalone')) return;
    var fitted = 0;
    var waiting = null;       // {cover, timer}: seen, not yet known to stay
    function now() {
      var cover = Math.round(read(win).cover);
      return cover <= MOST ? cover : 0;
    }
    function fit(cover) {
      if (waiting) { win.clearTimeout(waiting.timer); waiting = null; }
      if (cover === fitted) return;
      fitted = cover;
      root.style.setProperty('--keyboard-cover', cover + 'px');
    }
    function look() {
      var cover = now();
      if (cover === 0 || cover === fitted) { fit(cover); return; }      // nothing covered: at once
      if (waiting && waiting.cover === cover) return;
      if (waiting) win.clearTimeout(waiting.timer);
      waiting = { cover: cover, timer: win.setTimeout(function () { waiting = null; fit(now()); }, STILL_MS) };
    }
    win.visualViewport.addEventListener('resize', look);
    win.visualViewport.addEventListener('scroll', look);
  }

  window.KeyboardRoom = { read: read, follow: follow };
  if (window.__followKeyboard) follow(window);
})();
