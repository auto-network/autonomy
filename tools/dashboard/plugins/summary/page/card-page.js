/* A page that stands on its card: they read it there, say what should be different, and the words change in front of them (page_words.py).
 *
 *   CardPage.face(c, a, parts)   the card *c* of the question *a*, whose a.page it shows. The same card again is brought up to date where it is.
 *   CardPage.seen(id)            {n, revision, place?}: what stands there now and the line they mean. It goes along with what they say, and with their yes.
 *   CardPage.hint(id)            what the box under the card says; CardPage.sent(id): what they said has gone out.
 *   CardPage.heard(id, page)     its words as the server has them now.
 *   CardPage.changed(id)         when a change was last made, also one they put back: what they said before that is dealt with.
 *
 * - The page stands in a closed frame (auto-frame.js) that no finger reaches: a tap on it is judged here, by where its places stand.
 * - A frame that is moved in the document loads anew. So its card stays where it is while it is on the page (keep, used by the page's drawStack).
 * - New words wait while they speak, have a finger down or have typed within two seconds; then the newest count.
 * - What approves or puts back stands outside the frame, always.
 */
(function () {
  'use strict';
  var W = 390, TYPED = 2000, P = {}, typed = 0, fingers = 0, css = false;
  var CSS = '#sv .card.page_ .in{overflow:hidden;-webkit-mask:none;mask:none;padding-bottom:0}#sv .card.page_ h2{flex:none;font-size:calc(23px*var(--ns));line-height:1.15;margin-bottom:12px}#sv .card.page_ .why{flex:none;margin:-6px 0 12px;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:4;overflow:hidden}#sv .card.page_.snug h2{font-size:calc(20px*var(--ns));margin-bottom:10px}#sv .card.page_.snug .why{-webkit-line-clamp:2;font-size:15px;margin-bottom:9px}#sv .card.page_.snugger h2{font-size:calc(18px*var(--ns))}#sv .card.page_.snugger .why{-webkit-line-clamp:1}#sv .card.page_ .holds{flex:none;margin-bottom:10px}'
    + '.cp-win{flex:1 1 0;min-height:104px;margin:0 -20px;overflow:hidden auto;overscroll-behavior:contain;touch-action:pan-y;scrollbar-width:none;-webkit-overflow-scrolling:touch;-webkit-mask:linear-gradient(transparent,#000 var(--t,0px),#000 calc(100% - var(--b,0px)),transparent);mask:linear-gradient(transparent,#000 var(--t,0px),#000 calc(100% - var(--b,0px)),transparent)}.cp-win::-webkit-scrollbar{display:none}'
    + '.cp-sheet{position:relative;overflow:hidden}.cp-page{position:absolute;left:0;top:0;width:390px;transform-origin:0 0;pointer-events:none}'
    + '.cp-under{flex:none;display:flex;align-items:center;justify-content:space-between;gap:12px;height:52px;padding-top:4px}#sv .cp-back{min-height:44px;padding:0;font-size:15px;color:var(--ink);text-decoration:underline;text-underline-offset:4px;text-decoration-thickness:1px}.cp-back[hidden],.cp-under[hidden]{display:none}'
    + '.cp-two{flex:none;display:flex;margin-left:auto;padding:3px;border-radius:14px;background:rgb(0 0 0/.22)}.cp-two[hidden]{display:none}#sv .cp-two button{position:relative;min-height:38px;padding:0 13px;border-radius:11px;font-size:14.5px;font-weight:550;color:var(--sub)}#sv .cp-two button:after{content:"";position:absolute;inset:-6px 0}#sv .cp-two button[aria-pressed=true]{background:rgb(255 255 255/.16);color:var(--ink)}'
    + '#sv .card.page_ .acts{padding-top:6px}#sv .card.page_ .acts .was_{visibility:hidden}';
  function el(t, c, x) { var e = document.createElement(t); if (c) e.className = c; if (x != null) e.textContent = x; if (t === 'button') e.type = 'button'; return e; }
  function same(a, b) { return JSON.stringify(a) === JSON.stringify(b); }
  function calm() { return matchMedia('(prefers-reduced-motion:reduce)').matches; }

  addEventListener('input', function (e) { if (e.isTrusted) typed = Date.now(); }, true);
  /* A finger that scrolls is still down: its pointer is cancelled as the page begins to move, its touch isn't. What it began on may be gone when it lifts,
     and then only the pointer's end is heard. */
  ['touchstart', 'touchend', 'touchcancel'].forEach(function (n) { addEventListener(n, function (e) { fingers = e.touches.length; }, { capture: true, passive: true }); });
  addEventListener('pointerdown', function (e) { if (e.pointerType !== 'touch') fingers = 1; }, true);
  addEventListener('pointerup', function () { fingers = 0; }, true);
  function hold() { return !!fingers || Date.now() - typed < TYPED || !!document.querySelector('#sv .ed.talking'); }

  /* The state the page draws itself from: the one its fixture names, with *words* at their places. */
  function state(fixture, name, words) {
    var s = fixture.states && name ? fixture.states[name] : fixture;
    Object.keys(words).forEach(function (place) {
      var path = place.split('.'), at = s, k = path.pop();
      path.forEach(function (x) { at = at && Object.prototype.hasOwnProperty.call(at, x) ? at[x] : null; });
      if (at && typeof at === 'object' && Object.prototype.hasOwnProperty.call(at, k)) at[k] = words[place];
    });
    return s;
  }

  function make(c, a, k) {
    if (!css) { css = true; var st = el('style'); st.textContent = CSS; document.head.appendChild(st); }
    var was = P[a.id], p = P[a.id] = { id: a.id, c: c, k: k, given: a.page, page: was && was.page && was.page.revision === a.page.revision ? was.page : null, shows: 'now', pick: null, meant: null, at: {}, gone: was ? was.gone : {}, height: 0, y: was ? was.y : 0 };
    Object.keys(P).forEach(function (i) { if (P[i] !== p && !P[i].c.isConnected) shut(P[i]); }); if (was) shut(was);      // their cards have left the page
    var win = p.win = el('div', 'cp-win'), sheet = p.sheet = el('div', 'cp-sheet'), place = p.place = el('div', 'cp-page'), under = p.under = el('div', 'cp-under'), two = p.two = el('div', 'cp-two');
    p.back = el('button', 'cp-back', 'Put it back'); p.yes = el('button', 'opt go', 'Yes, like this');
    two.setAttribute('role', 'group'); two.setAttribute('aria-label', 'Which words');
    [['before', 'Before'], ['now', 'Now']].forEach(function (x) { var b = el('button', '', x[1]); b.dataset.k = x[0]; b.onclick = function (e) { e.stopPropagation(); show(p, x[0]); }; two.appendChild(b); });
    p.back.onclick = function (e) { e.stopPropagation(); if (meant(p, e)) undo(p); }; p.yes.onclick = function (e) { e.stopPropagation(); if (p.page && p.shows === 'now' && p.frame && meant(p, e)) p.k.yes({ n: p.page.n, revision: p.page.revision }); };
    [p.back, p.yes].forEach(function (b) { b.addEventListener('pointerdown', function () { p.began = p.stands; }); });
    place.style.height = '300px'; sheet.appendChild(place); win.appendChild(sheet); under.appendChild(p.back); under.appendChild(two);
    c.textContent = ''; c.className = 'card ask page_'; c.setAttribute('aria-label', a.ask); c._page = a.id;
    var acts = el('div', 'acts'); acts.appendChild(p.yes); if (k.never) acts.appendChild(k.never);
    var top = el('div', 'in'); top.tabIndex = -1; [k.title, k.why, k.holds, win].forEach(function (x) { if (x) top.appendChild(x); }); acts.insertBefore(under, acts.firstChild); c.appendChild(top); c.appendChild(acts);
    win.addEventListener('scroll', function () { p.y = win.scrollTop; edges(p); }, { passive: true });
    win.addEventListener('click', function (e) { e.stopPropagation(); tap(p, e); });
    if (window.ResizeObserver) { p.sized = new ResizeObserver(function () { lay(p); }); p.sized.observe(win); }
    p.frame = window.AutoFrame.open(place, { page: { revision: a.page.revision, machine: a.page.machine }, title: a.page.title || 'The page', hold: hold, went: function () {},
      draw: function (fixture) { return draw(p, fixture); }, places: function (at, h, stands) { places(p, at, h, stands); }, failed: k.failed });
    bars(p);
  }
  /* Yes and Put it back are about the words that stand there: before the page shows, and while new ones are still coming, a finger that was already on
     its way does nothing. The buttons look the same meanwhile. */
  function meant(p, e) { return !!p.stands && (!e.detail || p.began !== false); }
  function shut(p) { if (p.frame) p.frame.close(); if (p.sized) p.sized.disconnect(); p.frame = p.sized = null; }

  /* what the frame is to show: asked for only when new words may come */
  function draw(p, fixture) {
    var was = p.page; p.page = p.given; p.stands = false;
    if (was && was.n !== p.page.n) { p.shows = 'now'; p.meant = null; p.go = p.page.last && p.page.n > was.n ? p.page.last.places : null; later(p); } else if (!was) later(p);
    if (p.go) setTimeout(function () { seek(p); }, 60); bars(p); return state(fixture, p.page.state, p.shows === 'now' ? p.page.words : p.page.begin);
  }
  function later(p) { setTimeout(function () { p.k.changed(); }, 0); }
  function places(p, at, h, stands) {
    p.at = at; p.stands = stands; if (h > 40 && h !== p.height) { p.height = h; } lay(p);
    if (p.y && !p.stood) { p.stood = true; p.win.scrollTop = p.y; }
    seek(p);
  }
  /* the first of the lines that are new comes into sight */
  function seek(p) { var first = (p.go || []).filter(function (x) { return p.at[x]; }).sort(function (x, y) { return p.at[x].top - p.at[y].top; })[0]; if (first) { p.go = null; glide(p, first); } }
  function scale(p) { return p.win.clientWidth / W || 1; }
  function lay(p) {
    if (!p.win.clientWidth) return; var s = scale(p), h = p.height || 300;
    p.place.style.height = h + 'px'; p.place.style.transform = 'scale(' + s + ')'; p.sheet.style.height = Math.ceil(h * s) + 'px'; edges(p);
  }
  function edges(p) { var w = p.win; w.style.setProperty('--t', Math.min(22, Math.max(0, w.scrollTop)) + 'px'); w.style.setProperty('--b', Math.min(26, Math.max(0, w.scrollHeight - w.clientHeight - w.scrollTop)) + 'px'); }
  /* a page longer than the card: the line it is about comes into sight, and not when it is there already */
  function glide(p, place) {
    var r = p.at[place], s = scale(p), w = p.win; if (!r) return; var top = r.top * s, end = r.bottom * s;
    if (top >= w.scrollTop + 24 && end <= w.scrollTop + w.clientHeight - 26) return;
    w.scrollTo({ top: Math.max(0, top - w.clientHeight * .32), behavior: calm() ? 'auto' : 'smooth' });
  }
  function mark(p) { if (p.frame) p.frame.mark({ pick: p.shows === 'now' ? p.meant || p.pick : null, glow: p.shows === 'before' ? differs(p) : [] }); }
  function differs(p) { return p.page ? Object.keys(p.page.begin).filter(function (x) { return p.page.begin[x] !== p.page.words[x]; }) : []; }
  function bars(p) {
    var some = differs(p).length > 0; p.two.hidden = !some; p.back.hidden = !(p.page && p.page.last && p.shows === 'now'); p.under.hidden = !some && p.back.hidden;
    [].forEach.call(p.two.children, function (b) { b.setAttribute('aria-pressed', String(b.dataset.k === p.shows)); });
    /* what they say yes to is what they see: the yes stands under Now alone, and its place stays */
    p.yes.classList.toggle('was_', p.shows !== 'now'); p.yes.disabled = p.shows !== 'now'; mark(p);
  }
  function show(p, k) { if (p.shows === k || !p.frame) return; p.shows = k; if (k === 'before') p.pick = null; p.frame.anew(true); bars(p); if (p.k.changed) p.k.changed(); }
  function undo(p) {
    var n = p.page && p.page.last && p.page.n; if (!n || p.undoing) return; p.undoing = true; p.back.disabled = true;
    function done() { p.undoing = false; p.back.disabled = false; }
    p.k.back({ n: n, revision: p.page.revision }).then(function (r) { done(); p.gone[n] = true; if (r && r.page) given(p, r.page, true); }, function () { done(); });
  }
  /* a state from before what they put back doesn't bring it again */
  function given(p, page, now) { if (p.gone[page.n] || same(page, p.given)) return; p.given = page; if (p.frame) p.frame.anew(now, 'words'); }

  function tap(p, e) {
    if (p.shows !== 'now' || !p.page) return; var r = p.sheet.getBoundingClientRect(), s = scale(p), x = (e.clientX - r.left) / s, y = (e.clientY - r.top) / s;
    var hit = Object.keys(p.at).filter(function (k) { var b = p.at[k]; return k in p.page.words && x >= b.left - 8 && x <= b.right + 8 && y >= b.top - 6 && y <= b.bottom + 6; })
      .sort(function (a, b) { function size(k) { var q = p.at[k]; return (q.right - q.left) * (q.bottom - q.top); } return size(a) - size(b); })[0] || null;
    p.pick = hit === p.pick ? null : hit; p.meant = null; mark(p); if (p.k.changed) p.k.changed();
  }
  function seen(id) { var p = P[id]; if (!p || !p.page) return undefined; var o = { n: p.page.n, revision: p.page.revision }; if (p.pick) o.place = p.pick; return o; }

  /* what stands above the page, as it is now: a card that stays has it renewed */
  function lines(c, k) {
    var top = c.querySelector('.in'), win = c.querySelector('.cp-win'); [].slice.call(top.children).forEach(function (x) { if (x !== win) x.remove(); });
    [k.title, k.why, k.holds].forEach(function (x) { if (x) top.insertBefore(x, win); });
  }

  function face(c, a, k) {
    var p = P[a.id];
    if (p && p.c === c && c._page === a.id && p.frame && p.given.revision === a.page.revision) { p.k = k; given(p, a.page); lines(c, k); return; }
    make(c, a, k);
  }
  window.CardPage = {
    face: face, seen: seen,
    /* whether *c* still stands for the page of *a*, and so may stay in its place */
    keep: function (c, a) { var p = c._page && P[c._page]; return !!p && p.c === c && !!p.frame && !!a && a.id === c._page && !!a.page && !a.answer && a.page.revision === p.given.revision; },
    hint: function (id) { var p = P[id]; return !p || !p.page ? '' : p.pick ? 'Say this line differently' : 'Say what to change'; },
    sent: function (id) { var p = P[id]; if (!p) return; p.meant = p.pick; p.pick = null; if (p.shows !== 'now') show(p, 'now'); mark(p); },
    changed: function (id) { var p = P[id]; return p && p.page && p.page.heard || ''; },
    /* a new state of the front page may have to wait until they have written what they are writing; the words on a page don't */
    heard: function (id, page) { var p = P[id]; if (p && p.frame && page && page.revision === p.given.revision) given(p, page); }
  };
})();
