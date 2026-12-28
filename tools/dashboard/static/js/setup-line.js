// Whether the set-up's page still reaches its dashboard. While it does, nothing
// is shown. When it doesn't, a bar over the page gives the state, the seconds
// until the next attempt and a button for one now. The page
// makes room for it, and what was typed stays.
//
//   AutonomyLine.start() / stop()   while a page of the set-up is open
//   AutonomyLine.ask()              a request got no answer: look now; resolves to true when the dashboard is there
//   AutonomyLine.whenBack(fn)       once, when it is there again
//
// While it is lost, <html> has the class line-lost, which hides the pages' own
// error lines.
(function () {
  'use strict';

  var EVERY = 3000, SOON = 700, AGAIN = 5, PATIENCE = 8000, LONG = 60000;
  var timer = null, counter = null, running = null, since = 0, left = 0, back = [], on = false;

  function local() { return /^(localhost|127\.\d+\.\d+\.\d+|\[::1\])$/.test(location.hostname); }

  // The state, and what the person can do about it.
  function words(ms) {
    if (navigator.onLine === false && !local()) return ['No internet connection', ''];
    if (ms < LONG) return ['Connection lost', ''];
    if (!local()) return ['Dashboard offline', 'Turn on the computer Autonomy runs on'];
    return ['Autonomy isn\u2019t running', /Mac|Win/.test(navigator.platform || '') ? 'Open Docker Desktop' : 'Run: sudo systemctl start docker'];
  }

  async function answers() {
    var stop = new AbortController(), t = setTimeout(function () { stop.abort(); }, PATIENCE);
    try { return (await fetch('/api/ping', { cache: 'no-store', signal: stop.signal })).status < 500; } catch (e) { return false; } finally { clearTimeout(t); }
  }

  // The bar's height, however many lines it has: the stylesheets move the page
  // and the screens that lie over it down by that much.
  function room(height) { document.documentElement.style.setProperty('--setup-line-h', height + 'px'); }
  var sizes = typeof ResizeObserver === 'function' ? new ResizeObserver(function (all) { room(all[0].target.offsetHeight); }) : { observe: function (box) { room(box.offsetHeight); }, disconnect: function () {} };

  function draw() {
    var box = document.getElementById('setup-line');
    document.documentElement.classList.toggle('line-lost', !!since);
    if (!since) { if (box) { sizes.disconnect(); box.remove(); room(0); } return; }
    if (!box) {
      box = document.createElement('div');
      box.id = 'setup-line';
      box.className = 'ob-theme';
      box.innerHTML = '<div><p><b role="alert"></b><span data-do></span><span data-count></span></p><button type="button">Retry now</button></div>';
      box.querySelector('button').addEventListener('click', ask);
      document.body.appendChild(box);
      sizes.observe(box);
    }
    var said = words(Date.now() - since), put = function (what, text) { var e = box.querySelector(what); if (e.textContent !== text) e.textContent = text; };
    put('b', said[0]);
    put('[data-do]', said[1]);
    put('[data-count]', running ? 'Reconnecting\u2026' : 'Retrying in ' + left + (left === 1 ? ' second' : ' seconds'));
    box.querySelector('button').disabled = !!running;
  }

  // The seconds shown are the seconds there are.
  function count() {
    clearInterval(counter);
    left = AGAIN;
    counter = setInterval(function () {
      if (running || document.visibilityState === 'hidden') return;
      left -= 1;
      if (left <= 0) ask(); else draw();
    }, 1000);
  }

  function ask() {
    if (running) return running;
    running = (async function () {
      var there = await answers();
      // Once is a hiccup; twice is a lost connection.
      if (!there && !since) { await new Promise(function (r) { setTimeout(r, SOON); }); there = await answers(); }
      return there;
    })().then(function (there) {
      running = null;
      if (!on) return there;
      since = there ? 0 : since || Date.now();
      if (there) clearInterval(counter); else count();
      draw();
      if (there) back.splice(0).forEach(function (fn) { fn(); });
      return there;
    });
    if (since) draw();
    return running;
  }

  function tick() { if (!since && document.visibilityState !== 'hidden') ask(); }
  function seen() { if (document.visibilityState !== 'hidden') ask(); }

  window.AutonomyLine = {
    start: function () {
      if (on) return;
      on = true;
      timer = setInterval(tick, EVERY);
      document.addEventListener('visibilitychange', seen);
      window.addEventListener('online', seen);
    },
    stop: function () {
      on = false; since = 0; back = [];
      clearInterval(timer);
      clearInterval(counter);
      document.removeEventListener('visibilitychange', seen);
      window.removeEventListener('online', seen);
      draw();
    },
    ask: ask,
    whenBack: function (fn) { back.push(fn); },
    // The words for a request that got no answer at all, for whoever shows an error.
    unanswered: function (e) {
      if (e && e.message && e.name !== 'TypeError' && e.name !== 'AbortError') return '';
      ask();
      return 'Couldn\u2019t connect';
    },
  };
})();
