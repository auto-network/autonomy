// The way back: one bar at the top of every page below the first (OD-110).
//
// On a phone it is one step, and all of it is the target: a chevron with the
// kind and the name of the page this one was opened from. Where there is room
// it is the whole way by name, every step a way back. Too long, the kind goes
// first, then words from the end: people know a thing by its name.
//
//   WayBack.draw(element, steps, { wide, back, home })
//
// steps: [{ kind, name }], the first page first and this page last; name may
// be missing. back(n) goes n steps back. *home*: the header's Home button, where
// the header itself is hidden; the bar on a phone ends with it. Nothing before this page: no bar.
// What the steps are, and going back itself, is app.js's (navigateTo, goBack).
(function () {
  const BACK = 'M14.5 5.5 8 12l6.5 6.5';
  const NEXT = 'M9 5l7 7-7 7';

  function el(tag, className, text) {
    const e = document.createElement(tag);
    if (className) e.className = className;
    if (text != null) e.textContent = text;
    return e;
  }

  function chevron(d) {
    const s = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    s.setAttribute('viewBox', '0 0 24 24');
    s.setAttribute('aria-hidden', 'true');
    const p = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    p.setAttribute('d', d);
    s.appendChild(p);
    return s;
  }

  const full = (step) => (step.name ? step.kind + ' - ' + step.name : step.kind);

  function brief(text, most) {
    return text.length <= most ? text : text.slice(0, most + 1).replace(/\s+\S*$/, '').replace(/[\s,:;-]+$/, '') + '\u2026';
  }

  /* As much of the name as fits on the line, cut at a word. */
  function fit(label, step) {
    const over = () => label.scrollWidth > label.clientWidth + 1;
    label.textContent = full(step);
    if (!step.name || !label.clientWidth || !over()) return;
    let name = step.name;
    label.textContent = name;
    while (over() && /\s/.test(name)) {
      name = name.replace(/\s+\S*$/, '');
      label.textContent = name.replace(/[\s,:;-]+$/, '') + '\u2026';
    }
  }

  function draw(host, steps, { wide, back, home }) {
    const now = JSON.stringify([steps, wide, host.clientWidth]);
    if (host.dataset.drawn === now) { host.hidden = steps.length < 2; return; }
    host.dataset.drawn = now;
    host.textContent = '';
    host.hidden = steps.length < 2;
    if (host.hidden) return;
    if (!wide) {
      const step = steps[steps.length - 2];
      const b = el('button', 'way-one');
      b.type = 'button';
      b.setAttribute('aria-label', 'Back to ' + full(step));
      const label = el('span');
      b.append(chevron(BACK), label);
      b.onclick = (e) => { e.stopPropagation(); back(1); };
      host.appendChild(b);
      if (home) host.appendChild(home.cloneNode(true)).removeAttribute('id');
      fit(label, step);
      return;
    }
    const row = el('ol', 'way-row');
    steps.forEach((step, i) => {
      const li = el('li');
      const last = i === steps.length - 1;
      const s = el(last ? 'span' : 'button', '', brief(step.name || step.kind, 40));
      s.title = full(step);
      if (last) s.setAttribute('aria-current', 'page');
      else {
        s.type = 'button';
        s.setAttribute('aria-label', 'Back to ' + full(step));
        s.onclick = () => back(steps.length - 1 - i);
      }
      if (i) li.appendChild(chevron(NEXT));
      li.appendChild(s);
      row.appendChild(li);
    });
    host.appendChild(row);
    row.scrollLeft = row.scrollWidth;
  }

  window.WayBack = { draw };
}());
