/* Your own Auto: which figure it is and which voice it has. Chosen in the
 * set-up beside the name, and in the profile.
 *
 * mount(host, state, onChange) draws the chooser; state is {figure, voice}.
 * greet() lets it say its sentence, once in this browser: call it inside the
 * tap that leads here, since no browser plays a sound without one.
 * save(state) stores the choice once there is an account.
 *
 * The sentences are recordings that ship with the software
 * (static/auto/voices), the figures are lib/auto-moves.js; nothing is made or fetched from elsewhere. Without
 * sound the words stand there all the same. */
(function (root) {
  'use strict';

  var FILES = '/static/auto/voices/', SAID = 'autonomy.auto.said', QUIET = 'autonomy.auto.quiet';

  // says: the parts of the sentence; at: the second at which each begins.
  var VOICES = [
    {"id": "walt", "name": "Walt", "is": "Calm, steady, dry", "says": ["Hello. I'm Auto. I've read the entire manual. Somebody should.", "You go ahead, I'll be right here."], "at": [0, 5.08]},
    {"id": "june", "name": "June", "is": "Warm, clear, proud", "says": ["Hi, I'm Auto. You now have a team that never sleeps, never forgets, and never hits reply all.", "I'm so proud of us."], "at": [0, 7.49]},
    {"id": "pip", "name": "Pip", "is": "Lively, curious, new", "says": ["Hi! I'm Auto. It's my first day. It's your first day.", "Let's agree right now that neither of us knows where the bathroom is."], "at": [0, 5.26]},
    {"id": "gus", "name": "Gus", "is": "Cheeky, quick, loyal", "says": ["Hey, I'm Auto. Here's the deal. You have the big ideas, I do the boring parts.", "And if your big idea is a spreadsheet, honestly, no judgment."], "at": [0, 5.51]},
    {"id": "hazel", "name": "Hazel", "is": "Amused, easy, husky", "says": ["Hello, you. I'm Auto. I hear there's a to-do list.", "Give it here. Let's see what we're dealing with."], "at": [0, 5.04]},
  ];

  // The figures and their moves are drawn in lib/auto-moves.js.
  function figures() {
    var L = (root.AutoMoves || {}).LOOKS || {};
    return Object.keys(L).map(function (id) { return { id: id, name: L[id].name }; });
  }

  function byId(list, id) { return list.filter(function (x) { return x.id === id; })[0] || null; }
  function defaults() { return { figure: (figures()[0] || { id: 'flame' }).id, voice: VOICES.length ? VOICES[0].id : '' }; }
  function kept(k, v) {
    try { if (v === undefined) return root.localStorage.getItem(k) || ''; if (v) root.localStorage.setItem(k, v); else root.localStorage.removeItem(k); } catch (e) { /* no memory in this browser */ }
    return '';
  }
  function el(tag, cls, text) { var e = root.document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }

  function mount(host, state, onChange) {
    var d = defaults(), M = root.AutoMoves, FIGURES = figures(), move = null;
    if (!byId(FIGURES, state.figure)) state.figure = d.figure;
    if (!byId(VOICES, state.voice)) state.voice = d.voice;
    host.textContent = '';
    var wrap = el('div', 'ya'), top = el('div', 'ya-top'), me = el('button', 'ya-me'), said = el('p', 'ya-said'), quiet = el('button', 'ya-quiet');
    var looks = el('div', 'ya-looks'), voices = el('div', 'ya-voices'), sound = null, turn = 0, timers = [];
    me.type = quiet.type = 'button';
    me.setAttribute('data-testid', 'your-auto'); quiet.setAttribute('data-testid', 'your-auto-quiet'); said.setAttribute('data-testid', 'your-auto-said');
    said.setAttribute('aria-live', 'polite');

    function voice() { return byId(VOICES, state.voice); }
    // mood: calm, talking or glad (one small cheer).
    function draw(mood) {
      if (!M) return;
      if (move) { move.stop(); move = null; }
      if (me.dataset.id !== state.figure) { me.dataset.id = state.figure; me.innerHTML = M.drawing(state.figure); }
      me.classList.toggle('ya-talks', mood === 'talking');
      if (mood === 'glad') move = M.play(me.firstElementChild, 'finished');
    }
    function words(n) {
      var v = voice(); said.textContent = '';
      if (v) v.says.slice(0, n).forEach(function (t, i) { said.appendChild(el('span', '', (i ? ' ' : '') + t)); });
    }
    function stop() {
      turn++; timers.forEach(root.clearTimeout); timers = [];
      if (sound) { sound.onended = sound.onerror = null; sound.pause(); sound = null; }
    }
    function done(mood) { stop(); draw(mood); words(9); show(); }
    function show() {
      me.setAttribute('aria-label', 'Auto. Hear it again');
      quiet.textContent = kept(QUIET) ? 'Sound off' : 'Sound on';
      quiet.setAttribute('aria-pressed', kept(QUIET) ? 'true' : 'false');
      Array.prototype.forEach.call(looks.children, function (b) { b.setAttribute('aria-pressed', String(b.dataset.id === state.figure)); });
      Array.prototype.forEach.call(voices.children, function (b) { b.setAttribute('aria-pressed', String(b.dataset.id === state.voice)); });
    }
    // Inside a tap. The words follow the voice; without sound they all stand there.
    function say() {
      var v = voice(); stop(); show();
      if (!v) return;
      if (kept(QUIET) || !root.Audio) { done('glad'); return; }
      var mine = turn, a = sound = new root.Audio(FILES + v.id + '.mp3');
      draw('talking'); words(1);
      a.onended = function () { if (mine === turn) done('glad'); };
      a.onerror = function () { if (mine === turn) done('calm'); };
      a.onplaying = function () {
        if (mine !== turn) return;
        a.onplaying = null;
        v.at.forEach(function (s, i) { if (i) timers.push(root.setTimeout(function () { if (mine === turn) words(i + 1); }, Math.max(0, s - a.currentTime) * 1000)); });
      };
      var p = a.play(); if (p && p.catch) p.catch(function () { if (mine === turn) done('calm'); });
    }

    me.addEventListener('click', say);
    quiet.addEventListener('click', function () { var off = !kept(QUIET); kept(QUIET, off ? '1' : ''); if (off) done('calm'); else show(); });
    FIGURES.forEach(function (f) {
      var b = el('button', 'ya-look'); b.type = 'button'; b.dataset.id = f.id; b.innerHTML = M.drawing(f.id); b.setAttribute('aria-label', f.name);
      b.addEventListener('click', function () { state.figure = f.id; stop(); draw('glad'); words(9); show(); if (onChange) onChange(state); });
      looks.appendChild(b);
    });
    VOICES.forEach(function (v) {
      var b = el('button', 'ya-voice'); b.type = 'button'; b.dataset.id = v.id; b.setAttribute('data-testid', 'your-auto-voice-' + v.id);
      b.appendChild(el('b', '', v.name)); b.appendChild(el('span', '', v.is));
      b.addEventListener('click', function () { state.voice = v.id; if (onChange) onChange(state); say(); });
      voices.appendChild(b);
    });
    looks.setAttribute('role', 'group'); looks.setAttribute('aria-label', 'Its figure');
    voices.setAttribute('role', 'group'); voices.setAttribute('aria-label', 'Its voice');
    looks.hidden = FIGURES.length < 2;                 // nothing to choose from
    top.appendChild(me); top.appendChild(said);
    wrap.appendChild(top); wrap.appendChild(looks); wrap.appendChild(voices); wrap.appendChild(quiet);
    host.appendChild(wrap);
    draw(); words(9); show();
    return {
      say: say, stop: stop, show: show,
      // Once in this browser: a page loaded anew stays quiet.
      greet: function () { if (kept(SAID)) return false; kept(SAID, '1'); say(); return true; },
    };
  }

  async function call(method, body) {
    var r = await root.fetch('/api/auto/choice', { method: method, credentials: 'same-origin', cache: 'no-store',
      headers: body ? { 'Content-Type': 'application/json' } : undefined, body: body ? JSON.stringify(body) : undefined });
    var out = await r.json().catch(function () { return {}; });
    if (!r.ok) throw new Error(out.error || 'HTTP ' + r.status);
    return out;
  }
  function save(state) { return call('PUT', { figure: state.figure || '', voice: state.voice || '' }); }
  function load() { return call('GET').then(function (kept_) { var d = defaults(); return { figure: byId(figures(), kept_.figure) ? kept_.figure : d.figure, voice: byId(VOICES, kept_.voice) ? kept_.voice : d.voice }; }); }

  var api = { figures: figures, VOICES: VOICES, defaults: defaults, mount: mount, save: save, load: load };
  root.AutonomyYourAuto = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
