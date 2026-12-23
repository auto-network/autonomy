// The front page's home for what the app does by itself: a restart, a lost
// connection, agent work that has stopped. Small icons left of the status, one button for all of them (two
// touch targets do not fit there on a phone), and one panel with the words.
// Nothing here ever covers or moves the page unasked (auto-9jvnd).
//
//   const notices = FrontNotices.mount({ button, panel, actions });
//   notices.set(FrontNotices.from(Alpine.store('app'), titleOf, dispatcherState));
//   notices.stop();
//
// `from` is what there is to say, most urgent first, and is plain data:
//   { kind: 'offline', since } · { kind: 'locked' } · { kind: 'paused', why } · { kind: 'reload' }
//   { kind: 'restart', part, slow, done, expected_ms, what, who: { title, href } }
(function () {
  const LOOP = 2 * Math.PI * 11.4;
  const MOST = 2;                     // icons; the panel has the rest

  // A commit's headline is its author's line. The ids at its end are ours to
  // take off; one that still names a file or an id says nothing to a person.
  function headline(text) {
    const plain = String(text || '').trim()
      .replace(/\s*\((?:[\s,;&]|and|to|OD-\d+|auto-[a-z0-9.]+)+\)$/i, '');
    const inside = /[\w.-]+\/[\w./-]+|\b[\w-]+\.(?:py|js|mjs|css|html|md|json|ya?ml|sh|sql)\b|\b(?=[0-9a-f]*\d)[0-9a-f]{7,40}\b|\bauto-[a-z0-9]{3,}|\bOD-\d+|\w_\w|\w\(\)/i;
    return !plain || inside.test(plain) ? '' : plain;
  }

  // How far a restart is, is only time passed against an expected time. So it
  // never claims the end: it stops at nine tenths until the app says it's done.
  // *dispatcher* is its last state as the stream sent it. A pause without a
  // reason is somebody's own and says nothing here.
  function from(app, titleOf, dispatcher) {
    const out = [];
    if (!app) return out;
    if (app.connectionLost) out.push({ kind: 'offline', since: app.connectionLost });
    if (app.vaultLocked) out.push({ kind: 'locked' });
    if (dispatcher && dispatcher.paused && dispatcher.reason) out.push({ kind: 'paused', why: String(dispatcher.reason.reason || '') });
    const s = app.restartStatus;
    if (app.reloadNeeded && !s) out.push({ kind: 'reload' });
    if (s) {
      const done = s.phase === 'complete';
      const guess = app.restartProgress() / 100;
      const by = s.attribution || {};
      const title = by.session && titleOf ? titleOf(by.session) : '';
      out.push({
        kind: 'restart', id: s.started_at_ms, done, slow: !done && guess >= .9, part: done ? 1 : Math.min(.9, guess),
        expected_ms: s.expected_ms || 30000, what: headline(by.commit_headline || s.commit_headline),
        who: title && by.session_href ? { title, href: by.session_href } : null,
      });
    }
    return out;
  }

  const ARROW = '<path d="M17 11.2A4.6 4.6 0 1 0 17.6 13.6"/><path d="M17.5 8.4v3.1h-3.1"/>';
  function picture(x) {
    if (x.kind === 'offline') {
      return '<defs><mask id="fn-cut"><rect width="26" height="26" fill="#fff"/><path d="M4 3.5l18 19" stroke="#000" stroke-width="5.4"/></mask></defs>'
        + '<g class="bad" mask="url(#fn-cut)"><path d="M2.6 10a15 15 0 0 1 20.8 0M6.6 14.4a9.3 9.3 0 0 1 12.8 0M10.4 18.6a3.8 3.8 0 0 1 5.2 0"/></g><path class="bad" d="M4 3.5l18 19"/>';
    }
    if (x.kind === 'locked') return '<rect class="wait" x="6.5" y="12" width="13" height="9.5" rx="2"/><path class="wait" d="M9.5 12V9a3.5 3.5 0 0 1 7 0v3"/>';
    if (x.kind === 'paused') return '<circle class="wait" cx="13" cy="13" r="10.8"/><path class="wait" d="M10.7 9.6v6.8M15.3 9.6v6.8"/>';
    if (x.kind === 'reload') return '<circle class="work" cx="13" cy="13" r="11.4"/>' + ARROW;
    const tone = x.done ? 'good' : 'work';
    return '<circle class="' + tone + ' faint" cx="13" cy="13" r="11.4"/>'
      + '<circle class="' + tone + ' ' + (x.slow ? 'turn' : 'fill') + '" cx="13" cy="13" r="11.4" stroke-dasharray="' + dash(x) + '"/>'
      + (x.done ? '<path class="good" d="M8.6 13.4l3 3 6-7"/>' : ARROW);
  }
  function dash(x) { return (LOOP * (x.slow ? .3 : x.part)).toFixed(1) + ' ' + LOOP.toFixed(1); }

  function ago(ms) {
    const m = Math.round(ms / 60000);
    return m < 1 ? 'less than a minute ago' : m === 1 ? 'a minute ago' : m < 90 ? m + ' minutes ago' : Math.round(m / 60) + ' hours ago';
  }
  function words(x) {
    if (x.kind === 'offline') {
      return { title: 'Not connected', text: 'You can read everything here. What you write stays in the box until it can be sent.',
        small: 'Last connected ' + ago(Date.now() - x.since), acts: [['Try now', 'retry', true]] };
    }
    if (x.kind === 'locked') {
      return { title: 'Your vault is locked', text: 'Sign in to open it again.',
        acts: [['Unlock', 'unlock', true]] };
    }
    if (x.kind === 'paused') {
      // Only these two are known in words; the stored message is a log line.
      const why = { auth: 'Signing in to the model\u2019s account failed. Sign in again, then press Resume.',
        merge_blocked: 'Finished work couldn\u2019t be merged several times in a row. Someone has to look, then press Resume.' }[x.why];
      return { title: 'Queued agent work has stopped', text: (why || 'It was stopped, and starts again when you press Resume.') + ' The sessions you talk to go on.',
        acts: [['See what stopped it', 'agents', true]] };
    }
    if (x.kind === 'reload') {
      return { title: 'Updated. Reload to use it', text: 'This page still runs the version from before. The page starts again.',
        acts: [['Reload', 'reload', true], ['Dismiss', 'dismissReload']] };
    }
    if (x.done) return { title: 'The app is up to date', text: 'Nothing for you to do.' };
    const long = x.expected_ms > 45000 ? Math.round(x.expected_ms / 60000) || 1 : 0;
    return { title: 'The app is updating itself', text: x.slow ? 'It\u2019s taking a little longer than usual. You can keep working.'
      : 'You can keep working. It takes about ' + (long ? long + (long > 1 ? ' minutes' : ' minute') : 'half a minute') + '.' };
  }

  function node(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function icon(x) {
    const t = document.createElement('template');
    t.innerHTML = '<svg class="fn-icon" viewBox="0 0 26 26" aria-hidden="true">' + picture(x) + '</svg>';
    return t.content.firstChild;
  }

  function mount({ button, panel, actions }) {
    let items = [];
    let drawn = '';
    let open = false;

    // Everything about an item except how far its ring is.
    const key = (x) => [x.kind, x.id, x.why, x.done, x.slow, x.what, x.who && x.who.title].join('|');

    function row(x) {
      const w = words(x);
      const r = node('section', 'fn-row');
      const d = node('div');
      r.append(icon(x), d);
      d.append(node('h3', '', w.title), node('p', '', w.text));
      if (w.small) d.append(node('p', 'fn-small', w.small));
      if (x.what) {
        d.append(node('p', 'fn-small', x.done ? 'Added' : 'Being added'), node('p', 'fn-what', x.what));
        if (x.who) {
          const a = node('a', '', x.who.title);
          a.href = x.who.href;
          d.append(a);
        }
      }
      if (w.acts) {
        const acts = node('div', 'fn-acts');
        w.acts.forEach(([label, name, first]) => {
          const b = node('button', first ? 'first' : '', label);
          b.type = 'button';
          b.onclick = () => actions[name] && actions[name]();
          acts.append(b);
        });
        d.append(acts);
      }
      return r;
    }

    function show(on) {
      open = on;
      panel.classList.toggle('on', on);
      panel.inert = !on;
      button.setAttribute('aria-expanded', String(on));
    }

    function draw() {
      const now = items.map(key).join('\n');
      if (now !== drawn) {
        drawn = now;
        button.hidden = !items.length;
        button.replaceChildren(...items.slice(0, MOST).map(icon));
        button.setAttribute('aria-label', items.map((x) => words(x).title).join('. '));
        const held = panel.contains(document.activeElement);
        // The words stay while the panel fades out.
        if (items.length) panel.replaceChildren(...items.map(row));
        else if (open) show(false);
        if (held && open) button.focus({ preventScroll: true });
        return;
      }
      const ring = items.find((x) => x.kind === 'restart' && !x.done && !x.slow);
      if (ring) [button, panel].forEach((e) => e.querySelectorAll('.fill').forEach((c) => c.setAttribute('stroke-dasharray', dash(ring))));
    }

    function set(next) {
      // What is being read is not taken away: a finished restart stays while
      // the panel is open.
      const read = open && items.find((x) => x.kind === 'restart' && x.done);
      items = read && !next.some((x) => x.kind === 'restart') ? next.concat(read) : next;
      draw();
    }

    const outside = (e) => { if (open && !panel.contains(e.target) && !button.contains(e.target)) show(false); };
    const escape = (e) => { if (open && e.key === 'Escape') { show(false); button.focus({ preventScroll: true }); } };
    button.onclick = () => show(!open);
    document.addEventListener('pointerdown', outside, true);
    document.addEventListener('keydown', escape);
    show(false);
    draw();
    return {
      set,
      close: () => { if (open) show(false); },
      stop() {
        document.removeEventListener('pointerdown', outside, true);
        document.removeEventListener('keydown', escape);
        button.onclick = null;
        button.hidden = true;
        show(false);
      },
    };
  }

  window.FrontNotices = { mount, from, headline };
})();
