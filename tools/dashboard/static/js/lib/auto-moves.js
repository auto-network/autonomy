// Auto's little moves. One base drawing with named parts (data-p), and each move as data:
//   { name, ms, still, back, front, parts: [[part, keyframes], ...] }
// back / front: the things of the move, drawn behind him and before him.
// Only transform and opacity. No move has a fill: when it ends, or is cancelled at any
// moment, the base drawing stands there, and that is the calm face exactly.
// Units: his own 256 box. Things and body are measured from his feet: 0,0 is the floor under him.
(function () {
  'use strict';
  const INK = '#3a1a12';

  /* ---- the drawing ---- */
  const REST = 'C218 214 178 248 128 248C78 248 38 214 38 162';
  // The same flame, bent: swapped, never morphed. "calm" is the outline as it always was.
  const OUT = {
    calm: 'M140 8C146 62 218 94 218 162' + REST + 'C38 104 112 82 140 8Z',
    left: 'M120 11C132 62 218 95 218 162' + REST + 'C38 106 98 82 120 11Z',
    far: 'M92 25C116 66 218 98 218 162' + REST + 'C38 112 84 88 92 25Z',
    right: 'M160 12C157 64 218 96 218 162' + REST + 'C38 102 122 84 160 12Z',
    over: 'M186 29C168 70 218 104 218 162' + REST + 'C38 100 126 94 186 29Z',
    low: 'M136 38C152 74 220 100 220 164C220 216 179 248 128 248C77 248 36 216 36 164C36 110 104 88 136 38Z',
  };
  /* The looks. Each: its two colours, what never bends (body), and what does, once for each name
     in OUT (top). Same feet, same eyes and mouth, and the top ends where the flame's tip is,
     so every move and every thing in it fits all of them. */
  const LEAN = { calm: 0, left: -13, far: -30, right: 13, over: 30, low: 0 };
  // The robot's aerial: [the ball's middle, how its wire bends]
  const WIRE = { calm: 'M128 88Q126 58 135 26', left: 'M128 88Q130 58 114 28', far: 'M128 88Q130 54 88 42', right: 'M128 88Q126 58 157 29', over: 'M128 88Q126 54 184 44', low: 'M128 88Q104 76 128 70Q152 64 133 54' };
  const LOOKS = {
    flame: { name: 'Flame', colours: ['#ff7a3d', '#ffbe55'], body: '', top: null },
    robot: { name: 'Robot', colours: ['#7f6eea', '#918cf6'],
      body: '<rect x="24" y="140" width="208" height="46" rx="14" fill="#6354c6"/><path d="M74 236V242M182 236V242" stroke="#6354c6" stroke-width="12" stroke-linecap="round"/><path d="M74 242H88M168 242H182" stroke="#6354c6" stroke-width="12" stroke-linecap="round"/><rect x="38" y="80" width="180" height="160" rx="50" fill="URL"/><rect x="56" y="110" width="144" height="116" rx="38" fill="#aeb2ff"/>',
      top: (k) => { const [x, y] = WIRE[k].match(/(\d+) (\d+)$/).slice(1); return '<path d="' + WIRE[k] + '" fill="none" stroke="#6354c6" stroke-width="11" stroke-linecap="round"/><circle cx="' + x + '" cy="' + y + '" r="18" fill="#ffc861"/>'; } },
    sprout: { name: 'Sprout', colours: ['#58b98a', '#bfe57f'],
      body: '<path d="M128 78C184 78 220 122 220 172C220 222 182 248 128 248C74 248 36 222 36 172C36 122 72 78 128 78Z" fill="URL"/><path d="M60 193h.1M196 193h.1" stroke="#f79a86" stroke-width="22" stroke-linecap="round" opacity=".75"/>',
      top: (k) => '<g transform="rotate(' + LEAN[k] + ' 128 90)' + (k === 'low' ? ' translate(0 27) scale(1 .7)' : '') + '"><path d="M128 92Q130 74 128 62" fill="none" stroke="#3f9a63" stroke-width="11" stroke-linecap="round"/><path d="M128 66C120 36 134 14 176 8C182 44 164 66 128 66Z" fill="#7fd36b"/><path d="M127 68C126 46 108 32 76 34C78 58 98 72 127 68Z" fill="#52b566"/></g>' },
  };
  const line = (p, d, w, off) => '<path data-p="' + p + '" d="' + d + '" fill="none" stroke="' + INK + '" stroke-width="' + w + '" stroke-linecap="round" stroke-linejoin="round"' + (off ? ' opacity="0"' : '') + '/>';
  const blob = (p, d) => '<path data-p="' + p + '" d="' + d + '" fill="' + INK + '" stroke="' + INK + '" stroke-width="7" stroke-linejoin="round" opacity="0"/>';
  const eye = (s, x) => '<g transform="translate(' + x + ' 0)"><g data-p="eye' + s + '"><g data-p="open' + s + '"><ellipse rx="22" ry="26" fill="#fffaf0"/><g data-p="look' + s + '"><ellipse rx="12" ry="15" fill="' + INK + '"/></g></g>'
    + line('glad' + s, 'M-15 6Q0-16 15 6', 8, 1) + line('shut' + s, 'M-15-2Q0 12 15-2', 8, 1)
    + line('tight' + s, x < 0 ? 'M-13-12L11 1L-13 13' : 'M13-12L-11 1L13 13', 8, 1) + '</g>'
    + line('brow' + s, 'M-17-32Q0-42 17-32', 7, 1) + '</g>';
  let n = 0;
  const drawing = (look) => { const L = LOOKS[look] || LOOKS.flame, top = L.top; const id = 'auto' + (++n); return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 260 260" overflow="visible" aria-hidden="true"><defs><linearGradient id="' + id + '" x1="0" y1="8" x2="0" y2="248" gradientUnits="userSpaceOnUse"><stop offset="0" stop-color="' + L.colours[0] + '"/><stop offset="1" stop-color="' + L.colours[1] + '"/></linearGradient></defs>'
    + '<g transform="translate(130 257)"><g data-p="back"></g><g data-p="hop"><g data-p="body"><g transform="translate(-128 -248)">'
    + Object.keys(OUT).map((k) => { const off = k === 'calm' ? '' : ' opacity="0"'; return top ? '<g data-p="' + k + '"' + off + '>' + top(k) + '</g>' : '<path data-p="' + k + '" d="' + OUT[k] + '" fill="url(#' + id + ')"' + off + '/>'; }).join('')
    + L.body.replace('URL', 'url(#' + id + ')')
    + '<g transform="translate(128 160)"><g data-p="face">' + eye('L', -32) + eye('R', 32)
    + '<g transform="translate(0 47)"><g data-p="mouth">' + line('smile', 'M-13 0Q0 11 13 0', 7) + line('flat', 'M-9 3H9', 7, 1) + line('smirk', 'M-11 4Q7 9 15-5', 7, 1) + line('strain', 'M-12 5Q-6-3 0 3T12 1', 7, 1)
    + blob('cheer', 'M-16-5Q0 0 16-5Q12 17 0 17Q-12 17-16-5Z') + blob('oh', 'M0-3A5 6 0 1 1 0 9A5 6 0 1 1 0-3Z')
    + '</g></g></g></g></g></g></g><g data-p="front"></g></g></svg>'; };

  /* ---- how a move is written down ---- */
  const EASE = { in: 'cubic-bezier(.5,0,.9,.5)', out: 'cubic-bezier(.1,.6,.35,1)', io: 'cubic-bezier(.45,0,.55,1)', lin: 'linear' };
  function sheet(ms, open) {
    const parts = [];
    const at = (t) => +(t / ms).toFixed(4);
    const closed = (list, rest, from) => { const l = list.slice(); if (l[0][0] > 0 && !from) l.unshift([0, rest]); if (l[l.length - 1][0] < ms) l.push([ms, rest]); return l; };
    return { parts,
      // go(part, [ms, {x,y,r,k,sx,sy}, ease to the next], ...)
      go(part, ...list) {
        const l = closed(list, {}, open), has = (...k) => l.some((f) => k.some((q) => q in f[1]));
        const xy = has('x', 'y'), r = has('r'), k = has('k'), s = has('sx', 'sy');
        parts.push([part, l.map(([t, f, e]) => ({ offset: at(t), easing: EASE[e || 'io'],
          transform: [xy && 'translate(' + (f.x || 0) + 'px,' + (f.y || 0) + 'px)', r && 'rotate(' + (f.r || 0) + 'deg)', k && 'skewX(' + (f.k || 0) + 'deg)', s && 'scale(' + (f.sx ?? 1) + ',' + (f.sy ?? 1) + ')'].filter(Boolean).join(' ') || 'none' }))]);
      },
      fade(part, ...list) { parts.push([part, list.map(([t, o]) => ({ offset: at(t), opacity: o }))]); },
      // swap(rest, [ms, name], ...): one of several drawings is there, the others are not
      swap(rest, ...list) {
        const l = closed(list, rest);
        new Set([rest, ...l.map((f) => f[1])]).forEach((name) => {
          const f = l.map(([t, w]) => ({ offset: at(t), opacity: +(w === name), easing: 'steps(1,end)' }));
          parts.push([name, f.filter((q, i) => !i || i === f.length - 1 || q.opacity !== f[i - 1].opacity)]);
        });
      },
      eyes(...list) { ['L', 'R'].forEach((s) => this.swap('open' + s, ...list.map(([t, w]) => [t, w + s]))); },
      look(...list) { ['L', 'R'].forEach((s) => this.go('look' + s, ...list)); },
    };
  }

  const MOVES = {};
  const phase = (ms, write, open) => { const s = sheet(ms, open); write(s); return { ms, parts: s.parts }; };
  const move = (key, name, ms, still, things, write) => { const s = sheet(ms); write(s); MOVES[key] = { name, ms, still, back: things.back || '', front: things.front || '', parts: s.parts }; };

  /* ---- something fixed: two presses with his tip, and then he saw nothing ---- */
  move('fixed', 'Something fixed', 2450, 1300, {
    back: '<g data-p="bar"><path d="M-68 0H68" stroke="#8ea4d6" stroke-width="10" stroke-linecap="round"/><path d="M-72-21V21M72-21V21" stroke="#8ea4d6" stroke-width="11" stroke-linecap="round"/><path d="M-54-26V26M54-26V26" stroke="#d3dcf6" stroke-width="16" stroke-linecap="round"/></g>',
  }, (s) => {
    const D = { sx: 1.13, sy: 0.74 }, down = { y: -152 };      // where the bar rests when he is low
    s.go('body', [0, {}], [130, { sx: 1.03, sy: 0.96 }, 'out'], [330, { sx: 0.98, sy: 1.03 }], [440, {}, 'in'], [530, D, 'out'], [610, { sx: 1.1, sy: 0.78 }], [690, D, 'io'],
      [980, { sx: 0.97, sy: 1.02 }], [1060, { sx: 0.98, sy: 1 }, 'in'], [1210, D, 'out'], [1260, D, 'out'], [1400, { sx: 0.9, sy: 1.11 }, 'io'], [1530, { sx: 1.05, sy: 0.98, r: -4 }], [1690, { sx: 1.04, sy: 1.03, r: -6 }], [2270, { sx: 1.04, sy: 1.03, r: -6 }], [2420, {}]);
    s.go('bar', [0, { y: -88 }], [130, { y: -88 }, 'out'], [360, { y: -254, r: -5 }, 'in'], [450, { y: -226, r: 0 }, 'in'], [530, down, 'out'], [610, { y: -160, r: 2 }], [690, down, 'io'],
      [840, { y: -190, r: 5 }], [980, { y: -230, r: -4 }], [1060, { y: -226, r: 2 }, 'in'], [1210, down, 'out'], [1260, down, 'out'], [1400, { y: -250 }, 'out'], [1500, { y: -257, r: 2 }, 'in'], [1690, { y: -88, r: 0 }], [2450, { y: -88 }]);
    s.go('hop', [1690, {}, 'out'], [1745, { y: -11 }, 'in'], [1810, {}, 'out'], [1845, { y: -3 }, 'in'], [1880, {}]);
    s.swap('calm', [500, 'low'], [760, 'calm'], [1170, 'low'], [1290, 'calm'], [1430, 'left'], [1520, 'calm'], [1560, 'right'], [1640, 'calm'], [1745, 'left'], [1800, 'right'], [1860, 'calm']);
    // Proud, eyes closed. Then one of them looks whether you saw it.
    const both = [[660, 'tight'], [980, 'open'], [1130, 'tight'], [1420, 'shut']], as = (l, q) => l.map(([t, w]) => [t, w + q]);
    s.swap('openL', ...as([...both, [2330, 'open']], 'L'));
    s.swap('openR', ...as([...both, [1960, 'open'], [2270, 'shut'], [2330, 'open']], 'R'));
    s.go('eyeR', [0, {}], [1950, {}], [1960, { sy: 0.45 }, 'out'], [2030, { sy: 0.86 }], [2260, { sy: 0.86 }], [2330, {}]);
    s.look([0, {}], [110, { y: -8 }], [440, { y: -9 }], [560, { y: -5 }], [980, { y: -8 }], [1100, { y: -4 }], [1420, {}], [1960, { x: 5 }], [2260, { x: 5 }], [2330, {}]);
    s.swap('smile', [150, 'flat'], [560, 'strain'], [980, 'oh'], [1130, 'strain'], [1420, 'smirk'], [2330, 'smile']);
  });

  /* ---- something finished: a cheer, one hop, three sparks; the third is late ---- */
  const STAR = 'M0-19Q3-3 19 0Q3 3 0 19Q-3 3-19 0Q-3-3 0-19Z';
  move('finished', 'Something finished', 1950, 430, {
    front: ['#ffe08f', '#ffc861', '#fff0c4'].map((c, i) => '<path data-p="spark' + i + '" d="' + STAR + '" fill="' + c + '"/>').join(''),
  }, (s) => {
    s.go('body', [0, {}, 'out'], [170, { sx: 1.12, sy: 0.8 }], [230, { sx: 1.12, sy: 0.8 }, 'out'], [320, { sx: 0.9, sy: 1.1 }], [440, { sx: 0.97, sy: 1.02 }, 'in'], [600, { sx: 0.93, sy: 1.07 }, 'out'], [680, { sx: 1.14, sy: 0.83 }], [810, { sx: 0.97, sy: 1.04 }], [920, {}],
      [1400, {}, 'out'], [1460, { sx: 1.06, sy: 0.92 }], [1580, { sx: 0.98, sy: 1.03 }], [1700, {}]);
    s.go('hop', [230, {}, 'out'], [430, { y: -34 }, 'in'], [620, {}]);
    s.swap('calm', [140, 'low'], [250, 'calm'], [480, 'right'], [590, 'calm'], [660, 'left'], [760, 'calm'], [800, 'right'], [880, 'calm']);
    s.eyes([270, 'glad'], [860, 'open'], [1410, 'glad'], [1720, 'open']);
    s.look([0, {}], [120, { y: -6 }], [800, { x: 7, y: -9 }], [1000, { x: 8, y: -9 }], [1200, { x: -2, y: -9 }], [1390, { x: 2, y: -10 }], [1700, {}]);
    s.swap('smile', [260, 'cheer'], [830, 'smile'], [1000, 'oh'], [1410, 'cheer'], [1640, 'smile']);
    s.go('face', [0, {}], [170, { y: 4 }], [330, { y: -8 }], [620, { y: 3 }], [860, { y: -3 }], [1380, { y: -5 }], [1470, { y: 2 }], [1700, {}]);
    const from = { x: 12, y: -262, sx: 0, sy: 0 };
    s.go('spark0', [0, from], [330, from, 'out'], [560, { x: -80, y: -244, r: -50, sx: 1.1, sy: 1.1 }, 'in'], [860, { x: -98, y: -196, r: -90, sx: 0, sy: 0 }], [1950, { sx: 0, sy: 0 }]);
    s.go('spark1', [0, from], [350, from, 'out'], [600, { x: 104, y: -226, r: 60, sx: 1.1, sy: 1.1 }, 'in'], [900, { x: 116, y: -176, r: 90, sx: 0, sy: 0 }], [1950, { sx: 0, sy: 0 }]);
    s.go('spark2', [0, from], [340, from, 'out'], [620, { x: 60, y: -268, r: 40, sx: 1.15, sy: 1.15 }, 'io'], [860, { x: 74, y: -264, r: 60, sx: 1.15, sy: 1.15 }, 'io'], [1140, { x: -14, y: -266, r: -10, sx: 1.1, sy: 1.1 }, 'in'], [1400, { x: 12, y: -238, r: 45, sx: 0.9, sy: 0.9 }, 'out'], [1490, { x: 12, y: -238, r: 60, sx: 1.7, sy: 1.7 }, 'in'], [1620, { x: 12, y: -240, r: 90, sx: 0, sy: 0 }], [1950, { sx: 0, sy: 0 }]);
  });

  /* ---- researching: a page, a page turned, one eyebrow ---- */
  const page = (f, x) => '<path d="M0 0Q' + x * 34 + '-13 ' + x * 74 + '-3V47Q' + x * 34 + ' 37 0 51Z" fill="' + f + '"/>';
  const ink = (x) => '<path d="M' + x * 14 + ' 8Q' + x * 36 + ' 2 ' + x * 62 + ' 9M' + x * 14 + ' 22Q' + x * 36 + ' 16 ' + x * 62 + ' 23M' + x * 14 + ' 36Q' + x * 30 + ' 31 ' + x * 44 + ' 33" fill="none" stroke="#b9a88f" stroke-width="5" stroke-linecap="round"/>';
  const cover = (x) => '<path d="M0-3Q' + x * 36 + '-16 ' + x * 81 + '-8V55Q' + x * 36 + ' 45 0 59Z" fill="#5f86e6"/>';
  move('research', 'Researching', 2500, 1640, {
    front: '<g data-p="book"><g data-p="half0">' + cover(-1) + page('#f3e9d6', -1) + ink(-1) + '</g><g data-p="half1">' + cover(1) + page('#fffaf0', 1) + ink(1) + '</g><g data-p="leaf">' + page('#fffdf8', 1) + ink(1) + '</g></g>',
  }, (s) => {
    const B = -46, S = { sx: 0.6, sy: 1 };
    s.go('book', [0, { y: 0, sx: 0, sy: 0 }, 'out'], [190, { y: B - 12, sx: 1, sy: 1 }, 'io'], [300, { y: B, sx: 1, sy: 1 }], [2110, { y: B, sx: 1, sy: 1 }, 'out'], [2160, { y: B - 12, sx: 1, sy: 1 }, 'in'], [2270, { y: 6, sx: 0, sy: 0 }], [2500, { sx: 0, sy: 0 }]);
    ['half0', 'half1'].forEach((h) => s.go(h, [0, S], [170, S, 'out'], [320, { sx: 1.04, sy: 1 }], [400, {}], [2090, {}, 'in'], [2160, { sx: 0.35, sy: 1 }], [2500, S]));
    s.go('leaf', [0, { sx: 0, sy: 1 }], [860, { sx: 0, sy: 1 }], [861, { sx: 1, sy: 1 }, 'in'], [980, { sx: 0.03, sy: 1.1, k: 0 }, 'out'], [1110, { sx: -1, sy: 1 }], [1150, { sx: -1, sy: 1 }], [1151, { sx: 0, sy: 1 }], [2500, { sx: 0, sy: 1 }]);
    s.fade('leaf', [0, 0], [0.86 * 1000, 0], [861, 1], [1050, 1], [1150, 0], [2500, 0]);
    s.look([0, {}], [160, { y: 9 }], [340, { x: -8, y: 9 }, 'lin'], [560, { x: 6, y: 9 }, 'out'], [610, { x: -7, y: 10 }, 'lin'], [820, { x: 8, y: 10 }], [900, { x: 9, y: 9 }], [1100, { x: -8, y: 9 }, 'lin'], [1310, { x: 1, y: 9 }], [1690, { x: 1, y: 9 }, 'out'], [1750, { y: -1 }], [2130, { y: -1 }], [2200, {}]);
    s.go('body', [0, {}], [120, { sx: 1.03, sy: 0.96 }], [320, { r: 1, sy: 0.99 }], [860, { r: 1, sy: 0.99 }], [1000, { r: -2 }], [1310, { r: -1, sy: 0.985 }], [1690, { r: -1, sy: 0.985 }, 'out'], [1800, { sx: 0.98, sy: 1.04, r: 2 }], [2090, { sx: 0.98, sy: 1.03, r: 2 }, 'out'], [2170, { sx: 1.06, sy: 0.93 }], [2300, { sx: 0.99, sy: 1.02 }], [2430, {}]);
    s.go('face', [0, {}], [220, { y: -6 }], [560, { x: 1, y: -6 }], [900, { x: 3, y: -6 }], [1100, { x: -3, y: -6 }], [1310, { y: -6 }], [1690, { y: -6 }, 'out'], [1780, { y: -13 }], [2090, { y: -13 }], [2250, {}]);
    s.swap('calm', [930, 'left'], [1080, 'calm'], [2140, 'far'], [2190, 'left'], [2250, 'calm'], [2290, 'right'], [2350, 'calm']);
    s.eyes([2130, 'shut'], [2260, 'open']);
    // The eyebrow: the page is finished with, only it moves.
    s.fade('browR', [0, 0], [1380, 0], [1400, 1], [2129, 1], [2130, 0], [2500, 0]);
    s.go('browR', [1380, { y: 12 }, 'out'], [1500, { y: -9, r: 9 }], [2090, { y: -9, r: 9 }], [2150, { y: 6 }]);
    s.go('eyeR', [1380, {}, 'out'], [1500, { sx: 1.1, sy: 1.14 }], [2080, { sx: 1.1, sy: 1.14 }], [2140, {}]);
    s.go('eyeL', [1380, {}, 'out'], [1500, { sy: 0.8 }], [2080, { sy: 0.8 }], [2140, {}]);
    s.swap('smile', [1700, 'smirk'], [2250, 'smile']);
  });

  /* ---- working: almost nothing; he watches a speck of light. Lasts until finish(). ---- */
  const MOTE = [-108, -52], AWAY = { x: -40, y: -70, sx: 0.4, sy: 0.4 };
  const mote = (x, y, s) => ({ x: MOTE[0] + (x || 0), y: MOTE[1] + (y || 0), sx: s || 1, sy: s || 1 });
  move('working', 'Working', 700, 700, {
    back: '<circle data-p="mote" r="10" fill="#fff0c4"/>',
  }, (s) => {
    s.go('mote', [0, AWAY], [120, AWAY, 'out'], [560, mote(0, -12)], [700, mote()]);
    s.look([0, {}], [200, {}, 'out'], [420, { x: -8, y: 6 }], [700, { x: -8, y: 7 }]);
    s.go('face', [0, {}], [240, {}], [700, { x: -4, y: 3 }]);
    s.go('body', [0, {}]);
  });
  MOVES.working.loop = phase(5000, (s) => {
    s.go('mote', [0, mote()], [1300, mote(3, -7, 1.12)], [2500, mote(5, 0)], [3700, mote(1, 6, 0.92)], [5000, mote()]);
    s.look([0, { x: -8, y: 7 }], [1300, { x: -8, y: 5 }], [2500, { x: -7, y: 7 }], [3700, { x: -8, y: 8 }], [5000, { x: -8, y: 7 }]);
    s.go('face', [0, { x: -4, y: 3 }], [5000, { x: -4, y: 3 }]);
    s.go('body', [0, {}], [2300, { sx: 0.992, sy: 1.018 }], [5000, {}]);
    s.eyes([3100, 'shut'], [3210, 'open']);
  });
  MOVES.working.leave = phase(600, (s) => {
    s.go('mote', [90, mote(0, -8), 'in'], [330, AWAY], [600, AWAY]);
    s.look([120, { x: -7, y: 4 }, 'io'], [380, {}], [600, {}]);
    s.go('face', [380, {}], [600, {}]); s.go('body', [330, { sx: 1.03, sy: 0.97 }], [600, {}]);
    s.eyes([0, 'open'], [250, 'shut'], [340, 'open']);
  }, true);
  MOVES.working.show = 5000;

  /* ---- a big new project: it stands behind him, larger than he is; a gulp; and in it goes ---- */
  move('project', 'A big new project', 2500, 820, {
    back: '<g data-p="ball"><circle r="146" fill="#5570c0"/><g data-p="roll" fill="#40569f"><circle cx="-78" cy="-72" r="30"/><circle cx="24" cy="-108" r="19"/><circle cx="98" cy="-42" r="26"/><circle cx="84" cy="52" r="17"/><circle cx="-112" cy="18" r="15"/><circle cx="10" cy="104" r="25"/><circle cx="-66" cy="82" r="20"/></g><path d="M-128-14A129 129 0 0 1-42-122" fill="none" stroke="#8aa3ea" stroke-width="11" stroke-linecap="round"/></g>',
  }, (s) => {
    // It always lies on the floor: the smaller, the lower its middle.
    const b = (q, x) => ({ x: x || 0, y: q > 0.5 ? -146 * q : -84, sx: q, sy: q });    // hidden, it hangs clear of everybody's feet
    s.go('ball', [0, b(0.5)], [60, b(0.5), 'out'], [430, b(0.99)], [1330, b(0.99), 'in'], [1520, b(0.82, 24), 'out'], [1640, b(0.8, 26)], [1740, b(0.82, 24), 'in'], [1990, b(0.5, 6)], [2100, b(0.5)], [2500, b(0.5)]);
    s.go('roll', [0, { r: -40 }], [60, { r: -40 }, 'out'], [430, { r: 0 }], [1330, { r: 0 }, 'in'], [1520, { r: 48 }, 'out'], [1640, { r: 52 }], [1740, { r: 46 }, 'in'], [1990, { r: 170 }], [2500, { r: 170 }]);
    s.go('body', [0, {}], [430, {}], [560, { sx: 0.96, sy: 0.98 }], [830, { sx: 0.88, sy: 0.86 }], [930, { sx: 0.88, sy: 0.86 }, 'out'], [990, { sx: 0.98, sy: 0.82 }], [1090, { sx: 0.88, sy: 0.88 }], [1190, { sx: 0.9, sy: 0.88 }], [1320, { sx: 1.03, sy: 0.92, r: -7 }, 'in'],
      [1500, { sx: 0.96, sy: 1.02, r: 10 }, 'out'], [1640, { sx: 0.98, sy: 0.99, r: 6 }], [1740, { sx: 1.05, sy: 0.9, r: -5 }, 'in'], [1960, { sx: 0.95, sy: 1.04, r: 11 }, 'out'], [2090, { sx: 1.05, sy: 0.95, r: 0 }], [2220, { sx: 0.99, sy: 1.02 }], [2340, {}]);
    s.look([0, {}], [440, {}, 'out'], [520, { x: 9, y: -2 }], [600, { x: 9, y: -3 }], [820, { x: 1, y: -11 }], [1090, { x: 1, y: -11 }], [1200, {}], [2500, {}]);
    s.go('face', [0, {}], [500, {}], [820, { y: -9 }], [930, { y: -9 }], [1000, { y: 4 }], [1200, {}], [1500, { x: 5 }], [1740, { x: 0 }], [1960, { x: 6 }], [2150, {}]);
    s.go('mouth', [900, {}], [960, { sx: 1.5, sy: 1.5 }], [1050, { y: 9, sx: 0.8, sy: 0.8 }], [1150, {}]);
    s.eyes([960, 'shut'], [1060, 'open'], [1350, 'tight'], [2010, 'glad'], [2330, 'open']);
    s.swap('smile', [520, 'flat'], [760, 'oh'], [1000, 'flat'], [1260, 'strain'], [2010, 'cheer'], [2300, 'smile']);
    s.swap('calm', [1470, 'right'], [1500, 'over'], [1620, 'right'], [1700, 'calm'], [1900, 'right'], [1950, 'over'], [2050, 'left'], [2130, 'calm']);
  });

  /* ---- being updated: eyes closed in his ring, then one sparkle, and he looks at himself, new ---- */
  const circ = (p, c, more) => '<circle' + (p ? ' data-p="' + p + '"' : '') + ' r="142" fill="none" stroke="' + c + '" stroke-width="19" ' + (more || '') + '/>';
  move('fresh', 'Brand new', 500, 500, {
    back: '<g data-p="ring" opacity="0">' + circ('', 'oklch(.8 .13 245)', 'stroke-opacity=".26"') + '<g data-p="turn"><g transform="rotate(-90)">' + circ('arc', 'oklch(.8 .13 245)', 'pathLength="100" stroke-dasharray="0 100"') + '</g></g>' + circ('full', 'oklch(.77 .15 152)', 'opacity="0"') + '</g>',
    front: '<path data-p="shine" d="' + STAR + '" fill="#fffaf0"/>',
  }, (s) => {
    const R = { y: -110 };
    s.go('ring', [0, { ...R, sx: 0.6, sy: 0.6 }, 'out'], [380, { ...R, sx: 1.01, sy: 1.01 }], [500, { ...R, sx: 1, sy: 1 }]); s.fade('ring', [0, 0], [200, 1], [500, 1]);
    s.go('shine', [0, { sx: 0, sy: 0 }], [500, { sx: 0, sy: 0 }]);
    s.look([0, {}], [160, { y: -7 }], [500, {}]);
    s.eyes([300, 'shut'], [500, 'shut']); s.go('body', [0, {}]);
  });
  MOVES.fresh.loop = phase(4800, (s) => {
    const R = { y: -110, sx: 1, sy: 1 };
    s.go('ring', [0, R], [4800, R]); s.fade('ring', [0, 1], [4800, 1]);
    s.go('shine', [0, { sx: 0, sy: 0 }], [4800, { sx: 0, sy: 0 }]);
    s.eyes([0, 'shut'], [4800, 'shut']); s.go('body', [0, {}], [2200, { sx: 0.994, sy: 1.014 }], [4800, {}]);
  });
  MOVES.fresh.leave = phase(2300, (s) => {
    const R = (q) => ({ y: -110, sx: q, sy: q }), none = { sx: 0, sy: 0 };
    s.fade('full', [0, 0], [140, 1], [2300, 1]);
    s.go('ring', [0, R(1)], [180, R(1)], [330, R(1.015), 'in'], [560, R(0.5)], [2300, R(0.5)]); s.fade('ring', [0, 1], [470, 1], [560, 0], [2300, 0]);
    s.go('body', [330, {}, 'io'], [470, { sx: 0.95, sy: 1.03 }, 'in'], [580, { sx: 1.13, sy: 0.83 }, 'out'], [760, { sx: 0.93, sy: 1.08 }], [900, { sx: 1.02, sy: 0.98 }], [1000, {}], [1230, { r: -2 }], [1430, { r: -2 }], [1560, { r: 2 }], [1740, { r: 2 }], [1860, { sx: 1.03, sy: 0.97 }], [1980, { sx: 0.99, sy: 1.03 }], [2120, {}], [2300, {}]);
    s.go('shine', [0, none], [660, { x: 74, y: -212, ...none }, 'out'], [860, { x: 78, y: -218, r: 60, sx: 2.2, sy: 2.2 }, 'io'], [1000, { x: 78, y: -218, r: 90, sx: 1.8, sy: 1.8 }, 'in'], [1180, { x: 78, y: -218, r: 135, ...none }], [2300, none]);
    s.swap('calm', [540, 'low'], [660, 'calm'], [780, 'left'], [850, 'calm'], [900, 'right'], [980, 'calm']);
    s.eyes([0, 'shut'], [820, 'open'], [980, 'shut'], [1060, 'open'], [1840, 'glad'], [2180, 'open']);
    s.go('eyeL', [760, { sx: 1.15, sy: 1.18 }], [1080, { sx: 1.12, sy: 1.12 }], [1250, {}], [2300, {}]); s.go('eyeR', [760, { sx: 1.15, sy: 1.18 }], [1080, { sx: 1.12, sy: 1.12 }], [1250, {}], [2300, {}]);
    // New? He looks down one side of himself, and down the other.
    s.look([0, {}], [1090, {}, 'out'], [1210, { x: -9, y: 9 }], [1430, { x: -9, y: 9 }], [1550, { x: 9, y: 9 }], [1750, { x: 9, y: 9 }], [1840, {}], [2300, {}]);
    s.go('face', [0, {}], [1090, {}, 'out'], [1230, { x: -6, y: 3 }], [1430, { x: -6, y: 3 }], [1570, { x: 6, y: 3 }], [1750, { x: 6, y: 3 }], [1880, { y: -4 }], [2150, {}], [2300, {}]);
    s.swap('smile', [820, 'oh'], [1500, 'smirk'], [1840, 'cheer'], [2160, 'smile']);
  }, true);
  // It didn't work: the ring goes, he opens his eyes, and that is all.
  MOVES.fresh.failed = phase(700, (s) => {
    s.go('ring', [0, { y: -110, sx: 1, sy: 1 }], [320, { y: -110, sx: 0.94, sy: 0.94 }], [700, { y: -110, sx: 0.94, sy: 0.94 }]); s.fade('ring', [0, 1], [320, 0], [700, 0]);
    s.go('shine', [0, { sx: 0, sy: 0 }], [700, { sx: 0, sy: 0 }]); s.go('body', [300, {}], [700, {}]); s.eyes([0, 'shut'], [360, 'open']);
  }, true);
  MOVES.fresh.show = 2400; MOVES.fresh.ring = true;

  /* ---- nothing left to do: he has a fire, and a marshmallow. Bliss lasts a moment too long. ---- */
  const sweet = (p, a, b, off) => '<g data-p="' + p + '"' + (off ? ' opacity="0"' : '') + '><rect x="-25" y="-18" width="50" height="36" rx="12" fill="' + a + '"/><path d="M-15-9Q0-13 15-9" fill="none" stroke="' + b + '" stroke-width="5" stroke-linecap="round"/></g>';
  move('clear', 'Nothing left to do', 2500, 1050, {
    back: '<g data-p="stick"><path d="M0 0L52 134" stroke="#a87a55" stroke-width="8" stroke-linecap="round"/><g data-p="turn">' + sweet('white', '#fffaf0', '#ffffff') + sweet('gold', '#eeb15f', '#ffd694', 1) + sweet('burnt', '#4a3a3c', '#7a6668', 1) + '</g></g>',
    front: '<circle data-p="puff0" r="13" fill="#8d95ad" opacity="0"/><circle data-p="puff1" r="9" fill="#8d95ad" opacity="0"/>',
  }, (s) => {
    const HID = { x: 0, y: -110, sx: 0.5, sy: 0.5 }, UP = { x: 13, y: -258, sx: 1, sy: 1 };
    s.go('stick', [0, HID], [80, HID, 'out'], [330, { ...UP, y: -264 }], [430, UP], [2010, UP, 'in'], [2150, HID], [2500, HID]);
    s.go('turn', [0, {}], [430, { r: 0 }], [660, { r: -14 }], [900, { r: 12 }], [1120, { r: 0 }], [2500, { r: 0 }]);
    s.fade('gold', [0, 0], [480, 0], [960, 1], [2500, 1]); s.fade('burnt', [0, 0], [1330, 0], [1430, 1], [2500, 1]);
    [['puff0', 1400, 0, 1], ['puff1', 1480, 24, -1]].forEach(([p, t, x, d]) => {
      s.go(p, [0, { x, y: -262, sx: 0.4, sy: 0.4 }], [t, { x: x + 4, y: -262, sx: 0.4, sy: 0.4 }, 'out'], [t + 460, { x: x + 4 + d * 16, y: -280, sx: 1.1, sy: 1.1 }], [2500, { x, y: -280, sx: 1, sy: 1 }]);
      s.fade(p, [0, 0], [t, 0], [t + 60, 0.85], [t + 460, 0], [2500, 0]); });
    s.go('body', [0, {}], [330, { sx: 1.03, sy: 0.95 }], [430, { sx: 1.05, sy: 0.93 }], [660, { sx: 1.05, sy: 0.93, r: -2 }], [900, { sx: 1.05, sy: 0.93, r: 2 }], [1120, { sx: 1.06, sy: 0.92 }], [1440, { sx: 1.06, sy: 0.92 }, 'out'], [1520, { sx: 0.97, sy: 0.97 }], [2010, { sx: 0.98, sy: 0.97 }], [2130, { sx: 1.05, sy: 0.96 }], [2250, {}]);
    s.look([0, {}], [200, { x: 2, y: -9 }], [900, { x: 3, y: -10 }], [1440, { x: 2, y: -11 }], [1740, { x: 2, y: -11 }, 'out'], [1800, {}], [2060, {}], [2130, { x: -10, y: -3 }], [2330, { x: -10, y: -3 }], [2420, {}]);
    s.eyes([960, 'glad'], [1500, 'open'], [2400, 'shut'], [2460, 'open']);
    s.swap('smile', [960, 'cheer'], [1500, 'flat'], [2130, 'oh'], [2400, 'smile']);
  });

  /* ---- something went wrong: rain, for a flame. One drop hits; he is ready for the next. ---- */
  const DROP = 'M0-15C3-7 9-2 9 5A9 9 0 0 1-9 5C-9-2-3-7 0-15Z';
  move('trouble', 'Something went wrong', 2500, 1500, {
    back: '<g data-p="cane"><path d="M0-50V60" stroke="#8ea4d6" stroke-width="8" stroke-linecap="round"/><g data-p="roof"><path d="M-104 8A104 62 0 0 1 104 8Q87-6 70 8Q52-6 35 8Q17-6 0 8Q-17-6-35 8Q-52-6-70 8Q-87-6-104 8Z" fill="#5f86e6"/><path d="M-35 8Q-32-34 0-54Q32-34 35 8Q17-6 0 8Q-17-6-35 8Z" fill="#8aa8f4"/></g></g>',
    front: '<path data-p="drop0" d="' + DROP + '" fill="#a9ccff"/><path data-p="drop1" d="' + DROP + '" fill="#a9ccff"/><circle data-p="puff0" r="13" fill="#8d95ad" opacity="0"/><circle data-p="puff1" r="10" fill="#8d95ad" opacity="0"/>',
  }, (s) => {
    const o = { sx: 0, sy: 0 }, HID = { x: 0, y: -100, sx: 0.5, sy: 0.5 }, UP = { x: 8, y: -216, sx: 1, sy: 1 };
    s.go('drop0', [0, { x: 12, y: -276, ...o }, 'out'], [170, { x: 12, y: -274, sx: 1.2, sy: 1.2 }, 'in'], [330, { x: 12, y: -236, sx: 1, sy: 1.3 }], [350, { x: 12, y: -232, ...o }], [2500, o]);
    [['puff0', 340, -1], ['puff1', 390, 1]].forEach(([p, t, d]) => {
      s.go(p, [0, { x: 12, y: -236, sx: 0.4, sy: 0.4 }], [t, { x: 12, y: -236, sx: 0.4, sy: 0.4 }, 'out'], [t + 480, { x: 12 + d * 26, y: -274, sx: 1.2, sy: 1.2 }], [2500, { y: -274, sx: 1, sy: 1 }]);
      s.fade(p, [0, 0], [t, 0], [t + 50, 0.85], [t + 480, 0], [2500, 0]); });
    s.go('cane', [0, HID], [930, HID, 'out'], [1090, { ...UP, y: -224 }], [1170, UP], [1440, UP, 'out'], [1480, { ...UP, y: -209 }], [1580, UP], [2030, UP, 'in'], [2170, HID], [2500, HID]);
    s.go('roof', [0, { sx: 0.12, sy: 1 }], [1040, { sx: 0.12, sy: 1 }, 'out'], [1140, { sx: 1.08, sy: 0.96 }], [1210, { sx: 1, sy: 1 }], [1960, { sx: 1, sy: 1 }, 'in'], [2050, { sx: 0.12, sy: 1 }], [2500, { sx: 0.12, sy: 1 }]);
    s.go('drop1', [0, { x: 14, y: -277, ...o }], [1240, { x: 14, y: -277, ...o }, 'out'], [1350, { x: 14, y: -276, sx: 1.1, sy: 1.1 }, 'in'], [1440, { x: 14, y: -270, sx: 1.2, sy: 0.9 }, 'out'], [1600, { x: 76, y: -280, r: 70, sx: 1, sy: 1 }, 'in'], [1820, { x: 124, y: -196, r: 170, sx: 0.8, sy: 0.8 }, 'out'], [1880, { x: 128, y: -180, r: 180, ...o }], [2500, o]);
    s.go('body', [0, {}], [330, {}, 'out'], [400, { sx: 1.12, sy: 0.82 }], [560, { sx: 0.98, sy: 0.97 }], [900, { sx: 1, sy: 0.95 }], [1000, { sx: 1.08, sy: 0.84 }], [1100, { sx: 1.04, sy: 0.84 }], [1440, { sx: 1.04, sy: 0.84 }, 'out'], [1480, { sx: 1.07, sy: 0.8 }], [1580, { sx: 1.04, sy: 0.84 }], [2030, { sx: 1.04, sy: 0.84 }], [2160, { sx: 0.98, sy: 1.04 }], [2280, {}]);
    s.swap('calm', [330, 'low'], [470, 'left'], [540, 'calm'], [2100, 'left'], [2150, 'calm'], [2200, 'right'], [2260, 'calm']);
    s.eyes([330, 'tight'], [560, 'open'], [1880, 'glad'], [2250, 'open']);
    s.look([0, {}], [200, { x: 2, y: -8 }], [330, { x: 2, y: -9 }], [560, { x: 2, y: -10 }], [700, { x: 2, y: -10 }, 'out'], [760, {}], [960, {}], [1100, { x: 1, y: -9 }], [1440, { x: 2, y: -9 }], [1600, { x: 9, y: -6 }], [1820, { x: 10, y: 3 }], [1900, {}], [2500, {}]);
    s.swap('smile', [200, 'oh'], [330, 'strain'], [560, 'flat'], [1180, 'smirk'], [1880, 'cheer'], [2200, 'smile']);
  });

  /* ---- playing ---- */
  const part = (svg, p) => svg.querySelector('[data-p="' + p + '"]');
  const run = (svg, parts, timing) => { const l = parts.map(([p, k]) => part(svg, p).animate(k, timing)); svg.autoMoves.push(...l); return l; };
  function stop(svg) { (svg.autoMoves || []).forEach((a) => a.cancel()); svg.autoMoves = []; clearTimeout(svg.autoStill); part(svg, 'back').innerHTML = part(svg, 'front').innerHTML = ''; }
  function start(svg, m) {
    stop(svg);
    part(svg, 'back').innerHTML = m.back; part(svg, 'front').innerHTML = m.front;
    const first = run(svg, m.parts, { duration: m.ms });
    if (m.loop) run(svg, m.loop.parts, { delay: m.ms, duration: m.loop.ms, iterations: Infinity });
    return first;
  }
  const fill = (svg, p) => part(svg, 'arc').setAttribute('stroke-dasharray', (100 * p).toFixed(1) + ' 100');
  // How long a move is when it is shown for its own sake.
  const length = (key) => { const m = MOVES[key]; return m.ms + (m.loop ? m.show + m.leave.ms : 0); };
  // One picture out of a move, held.
  function hold(svg, key, ms) {
    const m = MOVES[key], end = m.ms + (m.show || 0); start(svg, m);
    const set = (l, t) => l.forEach((a) => { a.pause(); a.currentTime = t; });
    set(svg.autoMoves, m.loop ? Math.min(ms, end) : ms);
    if (m.loop && ms >= end) set(run(svg, m.leave.parts, { duration: m.leave.ms, fill: 'forwards' }), ms - end);
    if (m.ring) fill(svg, Math.max(0, Math.min(0.9, (ms - m.ms) / m.show)));
  }
  // play(svg, key) → { done, stop() }. done comes when it is over, by itself or by stop();
  // either way nothing is left of it, and the calm face stands there.
  // 'working' and 'fresh' last until finish(). 'fresh' also takes part(0 to 0.9), longer() and fail().
  function play(svg, key) {
    const m = MOVES[key], calm = matchMedia('(prefers-reduced-motion: reduce)').matches; let over, leaving = false;
    const done = new Promise((f) => { over = f; });
    const end = () => { if (svg.autoEnd !== end) return; svg.autoEnd = null; stop(svg); over(); };
    if (svg.autoEnd) svg.autoEnd();
    svg.autoEnd = end;
    const after = (l) => Promise.all(l.map((a) => a.finished)).then(end, () => {});
    const live = () => svg.autoEnd === end && !leaving;
    if (calm) { hold(svg, key, m.still); if (m.ring) fill(svg, 0); if (!m.loop) svg.autoStill = setTimeout(end, 1600); } else {
      const first = start(svg, m); if (!m.loop) after(first);
    }
    const out = { done, stop: end };
    if (!m.loop) return out;
    const leave = (w) => { if (!live()) return; leaving = true; if (calm) end(); else after(run(svg, w.parts, { duration: w.ms, fill: 'forwards' })); };
    out.finish = () => { if (live() && m.ring) fill(svg, 1); leave(m.leave); };
    if (m.ring) {
      let turning = null;
      out.part = (p) => { if (!live()) return; if (turning) { turning.cancel(); turning = null; } fill(svg, p); };
      out.longer = () => { if (!live() || turning) return; fill(svg, 0.3); turning = calm ? { cancel() {} } : part(svg, 'turn').animate([{ transform: 'rotate(0deg)' }, { transform: 'rotate(360deg)' }], { duration: 1500, iterations: Infinity }); if (!calm) svg.autoMoves.push(turning); };
      out.fail = () => leave(m.failed);
    }
    return out;
  }
  window.AutoMoves = { drawing, LOOKS, MOVES, play, stop, hold, length };
}());
