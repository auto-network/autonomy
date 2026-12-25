/* The one control at the lower edge of a page that fills the screen: it is there when the page opens, a pull down takes it away without a pixel
 * left, and a finger that comes up from the lower edge brings it back.
 *
 *   var c = SlimControl.open(place, {box, left, right, label, moved});
 *   c.say(text, [{label, go, first}], {peek});  c.quiet();  c.show();  c.hide();  c.pull(what, d);  c.busy();  c.up;  c.close();
 *
 * - *place* fills the screen. *box* is a box of the page's own (SUMMARY_VIEW.editor), with its microphone and its Send: nothing here starts, stops or
 *   sends anything. While they speak or write in it, only the box is there; *left* and *right* (lists of buttons) step aside.
 * - *say*: one line above, with up to two buttons. A tap shows all of it, X puts it away. While the control is away, *peek* shows this line alone
 *   for six seconds; without it the line waits until they bring the control back.
 * - *pull*: the finger inside a closed frame, as AutoFrame tells it (its option *pull*): 'begin', 'move', 'end' or 'cancel', and how far it is up.
 * - *busy*: they speak, have a finger on it, or have typed within two seconds. A draft that lies there doesn't count.
 * - *moved*(up, height): it came or went, or its height changed: what the page keeps clear of it.
 */
(function () {
  'use strict';
  var EASE = 'cubic-bezier(.22,.9,.28,1)', FAR = 34, FAST = .45, PEEK = 6000, TYPED = 2000;
  var CSS = [
    '.sc-c{position:absolute;left:8px;right:8px;bottom:max(10px,calc(env(safe-area-inset-bottom) - 6px));z-index:8;max-width:560px;margin:0 auto;touch-action:none;transition:transform .36s ' + EASE + ',visibility 0s}',
    '.sc-c.held{transition:none}.sc-c.away{visibility:hidden;pointer-events:none;transition:transform .36s ' + EASE + ',visibility 0s .36s}.sc-c.held.away{visibility:visible;transition:none}',
    '.sc-cap{position:relative;display:flex;align-items:flex-end;gap:2px;min-height:60px;padding:10px 6px 6px;border-radius:28px;background:var(--raise);color:var(--ink);box-shadow:0 8px 30px rgb(0 0 0/.4),inset 0 0 0 1px var(--rule)}',
    '.sc-cap:before{content:"";position:absolute;top:4px;left:50%;width:34px;height:4px;margin-left:-17px;border-radius:4px;background:var(--mute)}',
    '.sc-side{flex:none;display:flex;align-items:center;min-height:44px}.sc-box{flex:1;min-width:0}#sv .sc-box .ed{background:none;box-shadow:none}#sv .sc-box .tx{touch-action:pan-y}',
    '#sv .sc-box .ed:not(.has):not(.with):not(.talking):not(:focus-within) .pic,#sv .sc-box .ed:not(.has):not(.with):not(.talking):not(:focus-within) .send{display:none}#sv .sc-box .ed:not(.has):not(.with):not(.talking):not(:focus-within) .tx{padding-left:12px;white-space:nowrap;overflow:hidden}',
    '.sc-cap:has(.sc-box .has,.sc-box .with,.sc-box .talking,.sc-box :focus) .sc-side{display:none}',
    '.sc-over{display:flex;flex-wrap:wrap;align-items:center;margin-bottom:8px;padding:4px 4px 4px 16px;border-radius:22px;background:var(--raise);color:var(--ink);box-shadow:0 8px 30px rgb(0 0 0/.35),inset 0 0 0 1px var(--rule)}.sc-over[hidden]{display:none}',
    '#sv .sc-line{flex:1 1 60%;min-width:0;min-height:44px;padding:10px 0;text-align:left;font-size:16px;line-height:1.4;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}#sv .sc-line.all{white-space:normal;text-wrap:pretty}',
    '#sv .sc-x{flex:none;width:44px;height:44px;display:grid;place-items:center;color:var(--sub)}.sc-x svg{width:14px;height:14px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round}',
    '.sc-two{flex:1 0 100%;display:grid;grid-auto-flow:column;grid-auto-columns:1fr;gap:8px;padding:2px 12px 10px 0}.sc-two:empty{display:none}',
    '#sv .sc-two button{min-height:46px;padding:6px 12px;border-radius:14px;font-size:16px;font-weight:600;line-height:1.2;background:oklch(calc(var(--p,0) + var(--q,1)*.46) .05 var(--h))}#sv .sc-two .first{background:var(--ink);color:var(--sheet)}',
    '.sc-c.alone .sc-cap{visibility:hidden}',
    '#sv .sc-bring{position:absolute;left:12px;top:calc(env(safe-area-inset-top) + 12px);z-index:9;clip-path:inset(50%);width:1px;height:1px;overflow:hidden;white-space:nowrap}#sv .sc-bring:focus{clip-path:none;width:auto;height:44px;padding:0 16px;border-radius:22px;background:var(--ink);color:var(--sheet);font-weight:600}',
    '@media(prefers-reduced-motion:reduce){.sc-c,.sc-c.away{transition:none}}'
  ].join('\n');
  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; if (tag === 'button') e.type = 'button'; return e; }

  function open(place, o) {
    if (!document.getElementById('sc-css')) { var st = el('style'); st.id = 'sc-css'; st.textContent = CSS; document.head.appendChild(st); }
    var c = el('div', 'sc-c'), over = el('div', 'sc-over'), line = el('button', 'sc-line'), shut = el('button', 'sc-x'), two = el('div', 'sc-two'), cap = el('div', 'sc-cap'), hold = el('div', 'sc-box'), bring = el('button', 'sc-bring', 'Bring the control');
    var up = true, alone = 0, held = null, pulled = null, typed = 0, swallow = 0, closed = false, told = '';
    c.setAttribute('role', 'group'); c.setAttribute('aria-label', o.label || 'Talk about this page'); line.setAttribute('aria-live', 'polite'); shut.setAttribute('aria-label', 'Put this line away');
    shut.innerHTML = '<svg viewBox="0 0 14 14" aria-hidden="true"><path d="M1 1l12 12M13 1L1 13"/></svg>'; over.hidden = true;
    over.appendChild(line); over.appendChild(shut); over.appendChild(two); hold.appendChild(o.box);
    [o.left, null, o.right].forEach(function (list) { if (list === null) { cap.appendChild(hold); return; } if (!list || !list.length) return; var s = el('div', 'sc-side'); list.forEach(function (b) { s.appendChild(b); }); cap.appendChild(s); });
    c.appendChild(over); c.appendChild(cap); place.insertBefore(bring, place.firstChild); place.appendChild(c);

    function speaks() { return !!o.box.classList.contains('talking'); }
    function busy() { return speaks() || !!held || !!pulled || Date.now() - typed < TYPED; }
    function deep() { return c.offsetHeight + 40; }
    function at(y) { c.classList.add('held'); c.style.transform = 'translateY(' + y + 'px)'; }
    function tell() { var h = up && !closed ? c.offsetHeight : 0, s = up + ' ' + h; if (s === told) return; told = s; if (o.moved) o.moved(up && !closed, h); }
    function set(on) {
      clearTimeout(alone); alone = 0; c.classList.remove('alone'); up = on; c.classList.remove('held'); c.classList.toggle('away', !on); c.style.transform = on ? '' : 'translateY(' + deep() + 'px)'; c.inert = !on; bring.hidden = on;
      if (!on) { var f = document.activeElement; if (f && c.contains(f)) f.blur(); } tell();
    }
    function show() { if (!closed) set(true); }
    /* never while they speak: a microphone that listens is always in sight */
    function hide() { if (!closed && !speaks()) set(false); }

    /* ---- the finger on the control itself ---- */
    function gone(d, ms) { return d > FAR || d / Math.max(1, ms) > FAST && d > 12; }
    c.addEventListener('pointerdown', function (e) { if (e.button || !e.isPrimary) return; held = { id: e.pointerId, x: e.clientX, y: e.clientY, t: e.timeStamp, d: 0 }; });
    c.addEventListener('pointermove', function (e) {
      if (!held || e.pointerId !== held.id) return; var d = e.clientY - held.y, x = Math.abs(e.clientX - held.x);
      if (!held.on) {
        if (Math.max(Math.abs(d), x) < 8) return; var tx = e.target.closest && e.target.closest('.tx');
        if (d < x || speaks() || tx && tx.scrollHeight > tx.clientHeight + 1) { held = null; return; }      // sideways, or a long text that is scrolled
        held.on = true; try { c.setPointerCapture(e.pointerId); } catch (x_) { /* it goes on without */ }
      }
      held.d = Math.max(0, d); at(held.d);
    });
    function lift(e) { if (!held || e.pointerId !== held.id) return; var h = held; held = null; if (!h.on) return; swallow = Date.now(); set(!(e.type !== 'pointercancel' && gone(h.d, e.timeStamp - h.t))); }
    c.addEventListener('pointerup', lift); c.addEventListener('pointercancel', lift);
    /* the drag ends in a click on whatever was under the finger: that isn't one */
    c.addEventListener('click', function (e) { if (Date.now() - swallow < 350) { e.stopPropagation(); e.preventDefault(); } }, true);
    c.addEventListener('input', function (e) { if (e.isTrusted) typed = Date.now(); });

    /* ---- the finger from the lower edge, told from inside the frame ---- */
    function pull(what, d) {
      if (closed) return;
      if (what === 'begin') { if (up) return; if (alone) { set(true); return; } pulled = { t: Date.now(), d: 0 }; c.style.transition = ''; return; }
      if (!pulled) return;
      if (what === 'move') { pulled.d = Math.max(0, +d || 0); at(Math.max(0, deep() - pulled.d * 1.5)); return; }
      var p = pulled; pulled = null; set(what === 'end' && gone(p.d, Date.now() - p.t));
    }

    /* ---- one line above ---- */
    function say(text, buttons, how) {
      if (closed) return; line.textContent = text; line.classList.toggle('all', !!(buttons && buttons.length)); two.textContent = '';
      (buttons || []).slice(0, 2).forEach(function (b) { var e = el('button', b.first ? 'first' : '', b.label); e.onclick = function () { b.go(); }; two.appendChild(e); });
      over.hidden = false; if (!up && how && how.peek && !pulled) peek(); else if (!up && !pulled) c.style.transform = 'translateY(' + deep() + 'px)'; tell();
    }
    function peek() { clearTimeout(alone); c.classList.add('alone'); c.classList.remove('held', 'away'); c.style.transform = ''; c.inert = false; alone = setTimeout(function () { if (alone) set(false); }, PEEK); }
    function quiet() { over.hidden = true; line.textContent = two.textContent = ''; if (alone) set(false); else { if (!up && !pulled) c.style.transform = 'translateY(' + deep() + 'px)'; tell(); } }
    line.onclick = function () { line.classList.toggle('all'); tell(); }; shut.onclick = quiet;

    /* ---- without a finger ---- */
    bring.onclick = function () { show(); var b = c.querySelector('.mic,.tx'); if (b) b.focus(); };
    function key(e) { if (e.key !== 'Escape' || e.defaultPrevented || !place.isConnected || !place.contains(document.activeElement) && document.activeElement !== document.body) return; if (up && speaks()) return; e.preventDefault(); if (up) hide(); else show(); }
    document.addEventListener('keydown', key);
    /* above the keyboard. After a turn or a return to the app an iPhone may give a height of nothing or less: that is no keyboard */
    var vv = window.visualViewport; function keys() { var l = c.contains(document.activeElement) && vv && vv.height >= 120 ? Math.max(0, innerHeight - vv.height - vv.offsetTop) : 0; c.style.bottom = l > 40 ? l + 8 + 'px' : ''; }
    if (vv) vv.addEventListener('resize', keys); c.addEventListener('focusout', function () { setTimeout(keys, 0); });
    var sized = window.ResizeObserver ? new ResizeObserver(tell) : null; if (sized) sized.observe(c); bring.hidden = true; tell();
    return { say: say, quiet: quiet, show: show, hide: hide, pull: pull, busy: busy, get up() { return up; },
      close: function () { if (closed) return; closed = true; clearTimeout(alone); document.removeEventListener('keydown', key); if (vv) vv.removeEventListener('resize', keys); if (sized) sized.disconnect(); c.remove(); bring.remove(); } };
  }
  window.SlimControl = { open: open };
})();
