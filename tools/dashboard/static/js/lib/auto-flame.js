// Auto's flame, beside the menu button on the front page. A tap: it jumps down onto the
// edge of Auto's page, which rises behind it; the next tap brings it back up, and the
// front page is there again.
//
//   const flame = AutoFlame.mount(button, { tap });
//   flame.set({ face, news, on, spot })    what the page says: its picture, whether there is
//                                          something new, whether Auto's page is open, and where
//                                          the flame stands then (a rectangle of the window)
//   flame.set(null)                        no Auto: no flame
//   flame.stop()
//
// It is one picture and one button at both places. It moves only when the page changes
// because of a tap on it; opened or closed by anything else, it changes places at once,
// and so it does for whoever wants less motion. Only transform and opacity ever change.
(function () {
  'use strict';
  const MS = 450;                       // from the tap to rest
  const SMALL = 0.7;                    // 28 of 40 px, up in the header
  const UP = 6;                         // so that the small one stands in the middle of its button; it grows and bends from its feet
  const FLY = 0.68;                     // of the time it is in the air; then it lands

  // The flame without its face, until the page has said how it looks.
  const PLAIN = 'data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22 width=%22256%22 height=%22256%22 viewBox=%22-2 -9 260 260%22%3E%3Cdefs%3E%3ClinearGradient id=%22a%22 x1=%220%22 y1=%220%22 x2=%220%22 y2=%221%22%3E%3Cstop stop-color=%22%23ff7a3d%22/%3E%3Cstop offset=%221%22 stop-color=%22%23ffbe55%22/%3E%3C/linearGradient%3E%3C/defs%3E%3Cpath d=%22M140 8C146 62 218 94 218 162C218 214 178 248 128 248C78 248 38 214 38 162C38 104 112 82 140 8Z%22 fill=%22url%28%23a%29%22/%3E%3C/svg%3E';
  const mine = (s) => typeof s === 'string' && s.length <= 40000 && /^data:image\/(png|svg\+xml)[;,]/.test(s);

  function mount(button, { tap }) {
    const calm = window.matchMedia('(prefers-reduced-motion: reduce)');
    const rise = document.createElement('span');      // up and down
    const img = document.createElement('img');        // its size, and how it bends
    const dot = document.createElement('i');
    img.alt = '';
    rise.append(img, dot);
    button.textContent = '';
    button.append(rise);
    let at = null;                      // what it shows now
    let tapped = false;                 // the next change is their tap
    let moves = [];

    /* From its place in the header to where it stands on Auto's page. */
    function way() {
      const spot = at && at.spot;
      if (!spot) return { x: 0, y: 0 };
      // Where the button would be without any transform: its own box, however far it has flown.
      const h = button.offsetParent.getBoundingClientRect();
      const x = h.left + button.offsetLeft + button.offsetWidth / 2;
      const y = h.top + button.offsetTop + button.offsetHeight;
      // The picture's feet stand on the spot's lower edge.
      return { x: Math.round(spot.left + spot.width / 2 - x), y: Math.round(spot.bottom - (y - 2)) };
    }

    function stands() {
      const down = !!(at && at.on);
      const { x, y } = down ? way() : { x: 0, y: 0 };
      button.style.transform = down ? 'translateX(' + x + 'px)' : '';
      rise.style.transform = down ? 'translateY(' + y + 'px)' : '';
      img.style.transform = down ? 'none' : '';
      button.classList.toggle('is-down', down);
    }

    function still() { moves.forEach((m) => m.cancel()); moves = []; }

    /* One arc: sideways evenly, up a little and then down, and the landing gives in the knees. Back up the same way. */
    function jump(down) {
      still();
      const { x, y } = way();
      const go = (el, frames) => { const m = el.animate(frames, { duration: MS }); moves.push(m); return m; };
      const X = 'translateX(' + x + 'px)', Y = 'translateY(' + y + 'px)', S = (a, b, up) => 'translateY(' + (up || 0) + 'px) scale(' + a + ',' + b + ')';
      if (down) {
        go(button, [{ transform: 'translateX(0)', easing: 'cubic-bezier(.35,0,.65,1)' }, { transform: X, offset: FLY }, { transform: X }]);
        go(rise, [{ transform: 'translateY(0)', easing: 'cubic-bezier(.2,.6,.4,1)' }, { transform: 'translateY(-11px)', offset: 0.24, easing: 'cubic-bezier(.55,0,.85,.4)' }, { transform: Y, offset: FLY }, { transform: Y }]);
        go(img, [{ transform: S(SMALL, SMALL, -UP), easing: 'ease-out' }, { transform: S(SMALL * 0.94, SMALL * 1.1, -UP), offset: 0.2 }, { transform: S(0.93, 1.08), offset: FLY, easing: 'ease-out' },
          { transform: S(1.13, 0.84), offset: 0.79, easing: 'ease-in-out' }, { transform: S(0.98, 1.03), offset: 0.91, easing: 'ease-out' }, { transform: S(1, 1) }]);
      } else {
        const lift = 0.16;              // it bends its knees first
        go(button, [{ transform: X }, { transform: X, offset: lift, easing: 'cubic-bezier(.35,0,.65,1)' }, { transform: 'translateX(0)', offset: 0.86 }, { transform: 'translateX(0)' }]);
        go(rise, [{ transform: Y }, { transform: Y, offset: lift, easing: 'cubic-bezier(.15,.6,.45,1)' }, { transform: 'translateY(-9px)', offset: 0.68, easing: 'cubic-bezier(.55,0,.85,.4)' }, { transform: 'translateY(0)', offset: 0.86 }, { transform: 'translateY(0)' }]);
        go(img, [{ transform: S(1, 1), easing: 'ease-out' }, { transform: S(1.1, 0.86), offset: lift, easing: 'ease-out' }, { transform: S(0.92, 1.1), offset: 0.34 }, { transform: S(SMALL, SMALL, -UP), offset: 0.86, easing: 'ease-out' },
          { transform: S(SMALL * 1.08, SMALL * 0.9, -UP), offset: 0.93, easing: 'ease-out' }, { transform: S(SMALL, SMALL, -UP) }]);
      }
    }

    button.onclick = () => {
      if (!at) return;
      tapped = true;
      try { tap(); } finally { tapped = false; }
    };

    return {
      set(what) {
        const was = at;
        at = what ? { ...what, face: mine(what.face) ? what.face : PLAIN } : null;
        button.hidden = !at;
        if (!at) { still(); stands(); return; }
        if (img.src !== at.face) img.src = at.face;
        dot.hidden = !at.news;
        button.setAttribute('aria-label', 'Auto' + (at.news ? ', something new' : ''));
        button.setAttribute('aria-pressed', String(!!at.on));
        const changes = !!was && !!was.on !== !!at.on;
        if (changes && !(tapped && !calm.matches && button.animate)) still();
        stands();
        if (changes && tapped && !calm.matches && button.animate) {
          // Back up it starts from where it stood, which the page no longer says.
          if (!at.on) at = { ...at, spot: was.spot };
          jump(!!at.on);
        }
      },
      place() { stands(); },
      stop() { still(); button.hidden = true; button.onclick = null; button.textContent = ''; button.style.transform = ''; button.classList.remove('is-down'); at = null; },
    };
  }

  window.AutoFlame = { mount, MS };
}());
