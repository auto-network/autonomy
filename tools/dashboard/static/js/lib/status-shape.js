// The front page's status mark: everything there is to say, as one small shape.
//
// One thing is a dot, two are a line, three a triangle, four a square, five a
// pentagon. Each corner is one thing in its own color; the bright marker sits
// on the one being read and glides along the edge to the next. A corner has a
// ring only while something is really running there: it fills when how far is
// known, and travels when it isn't.
//
//   const shape = StatusShape.mount(element);
//   shape.set([{ id, color, hollow, ring: { color, part } }], current);
//
// All motion is one loop that starts from wherever things are now, so a change
// in the middle of a move bends the path instead of jumping. The loop stops
// when nothing moves.
(function () {
  const NS = 'http://www.w3.org/2000/svg';
  const MAX = 5;
  const C = 13;          // center of the 26-unit box
  const R = 8.6;         // corners sit on this circle
  const RING = 4.1;
  const LOOP = 2 * Math.PI * RING;

  function corners(n) {
    if (n < 2) return [{ x: C, y: C }];
    // A line lies flat, a square sits on its side, the odd ones point up.
    const from = n === 2 ? Math.PI : n === 4 ? -Math.PI * 0.75 : -Math.PI / 2;
    const r = n === 2 ? 7 : n === 4 ? 8.2 : R;
    const drop = n === 3 ? 1.6 : 0;      // a triangle's middle is below its circle's
    return Array.from({ length: n }, (_v, i) => ({
      x: C + r * Math.cos(from + i * 2 * Math.PI / n),
      y: C + r * Math.sin(from + i * 2 * Math.PI / n) + drop,
    }));
  }

  function node(tag, attrs, parent) {
    const e = document.createElementNS(NS, tag);
    Object.keys(attrs).forEach((k) => e.setAttribute(k, attrs[k]));
    parent.appendChild(e);
    return e;
  }

  function mount(host) {
    const calm = window.matchMedia('(prefers-reduced-motion: reduce)');
    host.textContent = '';
    const svg = node('svg', { viewBox: '0 0 26 26', width: 26, height: 26, 'aria-hidden': 'true' }, host);
    svg.style.overflow = 'visible';
    const edge = node('path', { fill: 'none', style: 'stroke:var(--fp-ink,#fff)', 'stroke-opacity': 0.2, 'stroke-width': 1.3,
      'stroke-linejoin': 'round', 'stroke-linecap': 'round' }, svg);
    const dots = node('g', {}, svg);
    const marker = node('circle', { r: 3.1 }, svg);
    let pts = [];          // [{id, x, y, vx, vy, tx, ty, el, ring, item}]
    let at = 0;            // the marker's place along the outline, in corners
    let speed = 0;
    let goal = 0;
    let raf = 0;
    let last = 0;

    const spring = (v, x, to, dt, k) => v + (k * (to - x) - 2 * Math.sqrt(k) * v) * dt;

    function along(t) {
      const n = pts.length;
      const i = ((Math.floor(t) % n) + n) % n;
      const a = pts[i];
      const b = pts[(i + 1) % n];
      const f = t - Math.floor(t);
      return { a, b, f, x: a.x + (b.x - a.x) * f, y: a.y + (b.y - a.y) * f };
    }

    function draw() {
      if (!pts.length) return;
      edge.setAttribute('d', pts.length < 2 ? ''
        : 'M' + pts.map((p) => p.x.toFixed(2) + ' ' + p.y.toFixed(2)).join('L') + (pts.length > 2 ? 'Z' : ''));
      const m = along(at);
      pts.forEach((p) => {
        p.el.setAttribute('transform', 'translate(' + p.x.toFixed(2) + ' ' + p.y.toFixed(2) + ')');
        // A corner gives way as the marker arrives, so there is only ever one bright spot.
        const near = Math.max(0, 1 - Math.hypot(p.x - m.x, p.y - m.y) / 5);
        p.dot.setAttribute('opacity', (0.68 * (1 - near)).toFixed(2));
      });
      // Inside a ring it draws in, so the ring stays readable around it.
      const size = (p) => (p.item.ring ? 2.3 : 3.2);
      marker.setAttribute('r', (size(m.a) + (size(m.b) - size(m.a)) * m.f).toFixed(2));
      marker.setAttribute('cx', m.x.toFixed(2));
      marker.setAttribute('cy', m.y.toFixed(2));
      marker.style.fill = m.f < 0.001 ? m.a.item.color
        : 'color-mix(in oklab, ' + m.b.item.color + ' ' + (m.f * 100).toFixed(0) + '%, ' + m.a.item.color + ')';
    }

    function step(now) {
      let dt = Math.min(0.05, (now - last) / 1000 || 0.016);
      last = now;
      let moving = false;
      while (dt > 0) {
        const h = Math.min(dt, 0.008);
        dt -= h;
        speed = spring(speed, at, goal, h, 110);
        at += speed * h;
        pts.forEach((p) => {
          p.vx = spring(p.vx, p.x, p.tx, h, 150); p.x += p.vx * h;
          p.vy = spring(p.vy, p.y, p.ty, h, 150); p.y += p.vy * h;
        });
      }
      if (Math.abs(goal - at) < 0.002 && Math.abs(speed) < 0.01) { at = goal; speed = 0; } else moving = true;
      pts.forEach((p) => {
        if (Math.hypot(p.tx - p.x, p.ty - p.y) < 0.02 && Math.hypot(p.vx, p.vy) < 0.1) {
          p.x = p.tx; p.y = p.ty; p.vx = p.vy = 0;
        } else moving = true;
      });
      draw();
      raf = moving ? requestAnimationFrame(step) : 0;
    }

    function dress(p, item) {
      p.item = item;
      p.dot.style.fill = (item.hollow ? 'var(--fp-bg,#0f1012)' : item.color);
      p.dot.style.stroke = item.color;
      const r = item.ring;
      p.ring.style.display = r ? '' : 'none';
      if (!r) return;
      const known = r.part != null;
      p.ring.firstChild.style.stroke = r.color;
      p.arc.style.stroke = r.color;
      p.arc.setAttribute('stroke-dasharray',
        (LOOP * (known ? Math.max(0.04, Math.min(1, r.part)) : 0.3)).toFixed(2) + ' ' + LOOP.toFixed(2));
      p.arc.setAttribute('class', known ? 'fill' : 'spin');
    }

    function build(item, x, y) {
      const el = node('g', {}, dots);
      const ring = node('g', {}, el);
      node('circle', { r: RING, style: 'fill:var(--fp-bg,#0f1012)', 'stroke-opacity': 0.28, 'stroke-width': 1.5 }, ring);
      const arc = node('circle', { r: RING, fill: 'none', 'stroke-width': 1.5, 'stroke-linecap': 'round' }, ring);
      node('circle', { r: 2.5, style: 'fill:var(--fp-bg,#0f1012)' }, el);      // the line stops short of the corner
      const dot = node('circle', { r: 1.75, 'stroke-width': 1.1 }, el);
      return { id: item.id, x, y, vx: 0, vy: 0, el, ring, arc, dot, item };
    }

    function set(items, current) {
      items = items.slice(0, MAX);
      const n = items.length;
      if (!n) return;
      current = Math.max(0, Math.min(n - 1, current));
      const was = pts;
      const here = was.length ? along(at) : null;
      const same = was.length === n && was.every((p, i) => p.id === items[i].id);
      if (!same) {
        const places = corners(n);
        pts = items.map((item, i) => {
          const old = was.find((p) => p.id === item.id);
          // A new corner grows out of the marker; the first shape is simply there.
          const p = old || build(item, here ? here.x : places[i].x, here ? here.y : places[i].y);
          p.tx = places[i].x; p.ty = places[i].y;
          return p;
        });
        was.forEach((p) => { if (!pts.includes(p)) p.el.remove(); });
        // The marker stays on what it was on, if that is still there.
        const on = here ? pts.indexOf(here.f > 0.5 ? here.b : here.a) : -1;
        at = on >= 0 ? on : current;
        speed = 0;
        goal = at;
      }
      pts.forEach((p, i) => dress(p, items[i]));
      // Forward to the next corner, and from the last on around to the first.
      const from = ((Math.round(goal) % n) + n) % n;
      let by = (current - from + n) % n;
      if (n === 2 && by) by = from === 0 ? 1 : -1;
      else if (by > n / 2) by -= n;
      goal = Math.round(goal) + by;
      if (calm.matches) {
        at = goal; speed = 0;
        pts.forEach((p) => { p.x = p.tx; p.y = p.ty; p.vx = p.vy = 0; });
        draw();
      } else if (!raf) { last = performance.now(); raf = requestAnimationFrame(step); }
    }

    return { set, stop() { if (raf) cancelAnimationFrame(raf); raf = 0; } };
  }

  window.StatusShape = { mount, corners, MAX };
}());
