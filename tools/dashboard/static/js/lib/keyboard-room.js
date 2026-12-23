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

  // While the keyboard opens, iOS reports it before it has moved the page:
  // for a moment everything below looks covered. That is not a cover to fit.
  var MOST = 120;

  function read(win) {
    var vv = win.visualViewport;
    var up = !!vv && vv.height < win.screen.height * 0.75 && win.innerWidth < 768 && !(vv.scale > 1.05);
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
    var asked = false;
    function fit() {
      asked = false;
      var cover = read(win).cover;
      root.style.setProperty('--keyboard-cover', (cover <= MOST ? Math.round(cover) : 0) + 'px');
    }
    function ask() {
      if (asked) return;
      asked = true;
      win.requestAnimationFrame(fit);
    }
    win.visualViewport.addEventListener('resize', ask);
    win.visualViewport.addEventListener('scroll', ask);
  }

  window.KeyboardRoom = { read: read, follow: follow };
  if (window.__followKeyboard) follow(window);
})();
