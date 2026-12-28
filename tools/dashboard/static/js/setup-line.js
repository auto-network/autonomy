// Whether the set-up's page still reaches its dashboard. It asks every few
// seconds, says at once when nothing answers, and goes away by itself when it
// does again. It lies over the page and moves nothing: what was typed stays.
//
//   AutonomyLine.start() / stop()   while a page of the set-up is open
//   AutonomyLine.ask()              a request got no answer: look now; resolves to true when the dashboard is there
//   AutonomyLine.whenBack(fn)       once, when it is there again
//
// While it is lost, <html> has the class line-lost, which hides the pages' own
// error lines: they would say the same with less truth.
(function () {
  'use strict';

  var EVERY = 3000, SOON = 700, PATIENCE = 8000, LONG = 60000;
  var timer = null, running = null, since = 0, back = [], on = false;

  function local() { return /^(localhost|127\.\d+\.\d+\.\d+|\[::1\])$/.test(location.hostname); }

  // What to say. The address stands in it: a tab may be left over from an
  // installation that is gone while another one runs next door.
  function words(ms) {
    if (ms < LONG) return ['This page has lost its connection to Autonomy.', 'It tries again by itself.'];
    if (!local() && navigator.onLine === false) return ['This device has no internet connection.', 'This page goes on by itself when it has.'];
    var os = navigator.platform || '';
    return ['Autonomy isn\u2019t running at ' + location.host + '.',
      !local() ? 'Check that the computer it runs on is on.'
        : /Mac|Win/.test(os) ? 'Open Docker Desktop. Autonomy starts with it.' : 'Start Docker in a terminal: sudo systemctl start docker'];
  }

  async function answers() {
    var stop = new AbortController(), t = setTimeout(function () { stop.abort(); }, PATIENCE);
    try { return (await fetch('/api/ping', { cache: 'no-store', signal: stop.signal })).status < 500; } catch (e) { return false; } finally { clearTimeout(t); }
  }

  function draw() {
    var box = document.getElementById('setup-line');
    document.documentElement.classList.toggle('line-lost', !!since);
    if (!since) { if (box) box.remove(); return; }
    if (!box) {
      box = document.createElement('div');
      box.id = 'setup-line';
      box.className = 'ob-theme';
      box.setAttribute('role', 'alert');
      box.innerHTML = '<div><b></b><span></span></div>';
      document.body.appendChild(box);
    }
    var said = words(Date.now() - since);
    if (box.querySelector('b').textContent === said[0]) return;
    box.querySelector('b').textContent = said[0];
    box.querySelector('span').textContent = said[1];
  }

  function ask() {
    if (running) return running;
    running = (async function () {
      var there = await answers();
      // Once is a hiccup; twice is a lost connection.
      if (!there && !since) { await new Promise(function (r) { setTimeout(r, SOON); }); there = await answers(); }
      if (!on) return there;
      since = there ? 0 : since || Date.now();
      draw();
      if (there) back.splice(0).forEach(function (fn) { fn(); });
      return there;
    })();
    running.finally(function () { running = null; });
    return running;
  }

  function tick() { if (document.visibilityState !== 'hidden') ask(); }

  window.AutonomyLine = {
    start: function () {
      if (on) return;
      on = true;
      timer = setInterval(tick, EVERY);
      document.addEventListener('visibilitychange', tick);
    },
    stop: function () {
      on = false; since = 0; back = [];
      clearInterval(timer);
      document.removeEventListener('visibilitychange', tick);
      draw();
    },
    ask: ask,
    whenBack: function (fn) { back.push(fn); },
    // The words for a request that got no answer at all, for whoever shows an error.
    unanswered: function (e) {
      if (e && e.message && e.name !== 'TypeError' && e.name !== 'AbortError') return '';
      ask();
      return 'That didn\u2019t work. Try again.';
    },
  };
})();
