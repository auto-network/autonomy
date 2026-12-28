/* Talking about a card, beside it.
 *
 *   CardTalk.open(cardId)
 *
 * A card can be talked about while it stays in view (OD-146).
 * On a big screen the card is on the left and the conversation on
 * the right; on a phone the card is a strip at the top. The conversation is
 * what was written on this card, the replies, and what its session said there
 * (`talk` on the card, from the server): nothing from a transcript.
 *
 * Talking never answers the question. The answer buttons stay on the card and
 * do what they always do; this box only sends messages. The box, the sending
 * and the card itself are the page's own (SUMMARY_VIEW).
 * Design fc2a497f; states in its STATES.md. Its motion is not here yet.
 */
(function () {
  'use strict';
  var CSS = [
    '.ct{position:fixed;inset:0;z-index:28;background:var(--bg);color:var(--ink);outline:none;animation:ct-in .2s ease-out}@keyframes ct-in{from{opacity:0}}.ct.off{opacity:0;transition:opacity .16s;pointer-events:none}',
    '.ct-in{display:flex;flex-direction:column;height:100%;max-width:460px;margin:0 auto;padding:calc(8px + env(safe-area-inset-top)) 12px 0}',
    '#sv .ct-back{flex:none;display:flex;align-items:center;gap:4px;width:44px;height:44px;justify-content:center;color:var(--sub);border-radius:14px}.ct-back svg{width:22px;height:22px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}.ct-back span{display:none}',
    /* the card */
    '.ct-card{flex:none;display:flex;flex-direction:column;min-height:0;border-radius:20px;background:var(--card);padding:4px 14px 12px 4px}.ct-card.done{--h:152;--card:oklch(calc(var(--p) + var(--q)*.36) .075 152)}.ct-card.told{background:oklch(calc(var(--p) + var(--q)*.25) .02 var(--h))}',
    '.ct-top{display:flex;align-items:flex-start}#sv .ct-name{flex:1;min-width:0;display:flex;align-items:center;gap:10px;min-height:44px;padding:9px 0 5px;text-align:left}.ct-name b{flex:1;min-width:0;font-size:17px;line-height:1.27;font-weight:600;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}.ct-name svg{flex:none;width:16px;height:16px;fill:none;stroke:var(--sub);stroke-width:2;stroke-linecap:round;stroke-linejoin:round}',
    '.ct-whole{display:none;overflow-y:auto;overscroll-behavior:contain;min-height:0}.ct-whole>h2:first-of-type{display:none}.ct-whole .back{margin-top:24px}.ct-whole .asker{margin-top:2px!important}',
    '.ct-acts{display:grid;grid-template-columns:1fr 1fr;gap:8px;padding:8px 0 0 10px}.ct-acts .opt:nth-child(odd):last-child{grid-column:1/-1}#sv .ct-acts .opt{min-height:48px;padding:6px 10px;font-size:15.5px}.ct-acts:empty{display:none}#sv .ct-open{display:flex;align-items:center;width:fit-content;max-width:100%;margin:4px 0 0 10px}.ct-foot{display:flex;align-items:center;justify-content:space-between;gap:14px;min-height:44px;margin:0 2px -8px 10px}.ct-foot:empty{display:none}#sv .ct-foot .link_{flex:none;min-height:44px;margin:0}#sv .ct-foot .better_{margin:0;padding:0;align-self:center}.ct-foot span.better_{font-size:15px;line-height:1.3;color:var(--sub);text-align:right}',
    /* the conversation stands on the box */
    '.ct-talk{flex:1;min-height:0;display:flex;flex-direction:column}.ct-lines{flex:1;min-height:0;overflow-y:auto;overscroll-behavior:contain;scrollbar-width:none;-webkit-mask:linear-gradient(transparent,#000 22px);mask:linear-gradient(transparent,#000 22px)}.ct-lines::-webkit-scrollbar{display:none}',
    '.ct-in_{min-height:100%;display:flex;flex-direction:column;justify-content:flex-end;padding:26px 8px 14px}',
    '.ct-in_ .me{align-self:flex-end;max-width:84%;padding:9px 15px;border-radius:18px 18px 5px 18px;background:oklch(calc(var(--p) + var(--q)*.27) var(--nc) var(--nh));font-size:16.5px;line-height:1.38;margin-top:18px;overflow-wrap:anywhere}.ct-in_ .me span{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:6;overflow:hidden;white-space:pre-line;word-break:break-word}.ct-in_ .me.open span{display:block}.ct-in_ .me.cut{cursor:pointer}.ct-in_ .me em{display:block;margin-top:4px;font-style:normal;font-size:15px;color:var(--sub);text-decoration:underline;text-decoration-color:var(--mute);text-underline-offset:4px}.ct-in_ .me img{height:26px;border-radius:6px;vertical-align:middle;margin-right:7px}.ct-in_ .got{align-self:flex-end;max-width:84%;text-align:right;margin:6px 4px 0;font-size:15px;color:var(--soft)}',
    '.ct-in_ .ln{margin-top:18px;font-size:18px;font-weight:600;line-height:1.34;color:oklch(calc(var(--p) + var(--q)*.80) .01 80);text-wrap:pretty;overflow-wrap:anywhere}.ct-in_ .sb{margin-top:3px;font-size:15.5px;line-height:1.42;color:var(--soft);text-wrap:pretty;overflow-wrap:anywhere}',
    '.ct-in_ .now_{margin-top:22px}.ct-in_ .now_ h2{font-family:var(--news);font-weight:calc(var(--nw) + var(--wt,0));letter-spacing:var(--nt);font-size:calc(29px*var(--ns));line-height:1.14;text-wrap:pretty;overflow-wrap:anywhere}.ct-in_ .now_.long h2{font-size:calc(22px*var(--ns));line-height:1.26}.ct-in_ .now_ p{margin-top:9px;font-size:17px;line-height:1.42;color:var(--soft);text-wrap:pretty}.ct-in_ .now_.fresh{animation:ct-line .32s cubic-bezier(.22,.9,.28,1)}@keyframes ct-line{from{opacity:0;transform:translateY(14px)}}',
    '.ct-whole .stands,.ct-card>.stands{display:flex;align-items:flex-start;gap:9px;color:var(--sub);font-size:15.5px;line-height:1.35}.ct-card .stands .pips{flex:none;height:18px}.ct-card .stands .pips i{transform:none;opacity:1}.ct-card>.stands{margin:0 8px 2px 14px}.ct-card.line_{--card:oklch(calc(var(--p) + var(--q)*.27) .035 var(--h))}.ct-card .has{margin-top:22px;color:var(--sub);font-size:15px}',
    '.ct-who{color:var(--soft);font-size:17px;line-height:1.42;text-wrap:pretty}.ct-box{flex:none;padding:2px 0 calc(12px + env(safe-area-inset-bottom))}',
    '@media(max-width:899px){.ct-same{display:none}.ct-same+.own_{margin-top:0}}',
    '@media(min-width:900px){.ct-in{--edge:max(48px,calc((100vw - 1240px)/2));max-width:none;display:grid;grid-template:auto minmax(0,1fr)/minmax(0,1fr) minmax(0,1.12fr);gap:8px 56px;padding:22px var(--edge) 34px}#sv .ct-back{grid-column:1/-1;justify-self:start;width:auto;padding:0 14px 0 8px;margin-left:-8px;font-size:16px}.ct-back span{display:inline}',
    '.ct-card{border-radius:32px;padding:44px 44px 32px 48px;height:100%;max-height:820px}.ct-top{display:block}.ct-name{display:none!important}.ct-card .ct-whole{display:block;flex:1;max-height:none;padding:0 8px 0 0;scrollbar-width:thin;scrollbar-color:var(--rule) transparent}.ct-whole>h2:first-of-type{display:block}.ct-whole h2.q{font-family:var(--news);font-weight:calc(var(--nw) + var(--wt,0));letter-spacing:var(--nt);font-size:calc(clamp(32px,2.9vw,44px)*var(--ns));line-height:1.08;text-wrap:balance}.ct-whole .why{font-size:19px;line-height:1.45;margin-top:18px}.ct-acts{padding:22px 0 0;gap:10px}#sv .ct-acts .opt{min-height:52px;font-size:16px}.ct-foot{margin:8px 0 -12px}.ct-whole .stands{margin-top:18px;font-size:19px}.ct-card .stands .pips{height:24px}',
    '.ct-talk{max-height:820px}.ct-in_ .me{max-width:76%}.ct-in_ .now_ h2{font-size:calc(36px*var(--ns))}.ct-in_ .now_.long h2{font-size:calc(26px*var(--ns))}.ct-in_ .now_ p{font-size:19px}.ct-box{padding-bottom:0}}',
    '@media(prefers-reduced-motion:reduce){.ct,.ct *{animation:none!important;transition:none!important}}'].join('\n');
  var view = null, BACK = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M14.5 5.5 8 12l6.5 6.5"/></svg>', DOWN = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3.5 6 8 10.5 12.5 6"/></svg>';

  function el(t, c, x) { var e = document.createElement(t); if (c) e.className = c; if (x != null) e.textContent = x; return e; }
  function add(p) { for (var i = 1; i < arguments.length; i++) if (arguments[i]) p.appendChild(arguments[i]); return p; }
  function V() { return window.SUMMARY_VIEW; }
  function calm() { return !!window.matchMedia && matchMedia('(prefers-reduced-motion:reduce)').matches; }
  function hue(from) { return getComputedStyle(from).getPropertyValue('--h'); }
  function clipped(t, n) { t = String(t || ''); return t.length > n ? t.slice(0, n - 1).replace(/\s+\S*$/, '') + '\u2026' : t; }

  function open(id) {
    var x = V() && V().find(id); if (!x || !x.a.ref && x.a.kind !== 'wish') return;
    if (view) close(true);
    if (!document.getElementById('ct-css')) { var st = el('style'); st.id = 'ct-css'; st.textContent = CSS; document.head.appendChild(st); }
    var root = el('div', 'ct'), v = view = { id: id, root: root, from: document.activeElement, sending: [], down: false, opened: {}, lines: '', card: '' };
    root.tabIndex = -1; root.setAttribute('role', 'dialog'); root.setAttribute('aria-modal', 'true');
    var back = el('button', 'ct-back'); back.innerHTML = BACK; back.appendChild(el('span', null, 'Back')); back.setAttribute('aria-label', x.a.kind === 'wish' ? 'Back to what you asked for' : 'Back to the card'); back.onclick = function () { close(); };
    v.back = back; v.box = el('div', 'ct-box'); v.said = el('div', 'ct-lines'); v.cardEl = el('div', 'ct-card'); v.said.setAttribute('role', 'log');
    v.frame = el('div', 'ct-in');
    v.ed = V().editor(function (text, files, to) { return send(v, text, files, to); });
    /* whom it goes to: a card's session; for a status card whoever the exchange in it was with, never changed under words */
    v.to = V().whom(x.a, 'talk:' + id); v.ed.to = function () { return v.to && v.to.ref; }; v.ed.mail = function () { var x = V().find(id), a = x && x.a; return a && a.ref && V().mail(placeOf(a), v.to, more(v, a)); };
    v.ed.draft('talk:' + id); v.ed.placeholder = x.a.kind === 'wish' ? 'Message about this' : 'Talk about this'; v.box.appendChild(v.ed);
    v.ed.box.addEventListener('input', function () { if (!v.about) v.about = showing(id); });
    add(v.frame, v.cardEl, add(el('div', 'ct-talk'), v.said, v.box)); root.appendChild(v.frame);
    root.addEventListener('pointerdown', function () { v.down = true; }); v.up = function () { v.down = false; };
    addEventListener('pointerup', v.up); addEventListener('pointercancel', v.up);
    root.addEventListener('wheel', function (e) { e.stopPropagation(); }, { passive: true });
    /* Escape is this view's; every other key goes to the box first, and then no further: the page behind has keys of its own */
    v.key = function (e) { if (view && e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); } };
    root.addEventListener('keydown', function (e) { e.stopPropagation(); });
    addEventListener('keydown', v.key, true);
    v.size = function () { v.card = ''; draw(); v.said.scrollTop = v.said.scrollHeight; }; addEventListener('resize', v.size);
    document.getElementById('sv').appendChild(root); draw(); v.said.scrollTop = v.said.scrollHeight;
    /* their answer taken back with a tap here: on a phone it closes on the question, which stands on the card again */
    v.cardEl.addEventListener('click', function () { setTimeout(function () { var now = V().find(id); if (view === v && v.had && now && !now.a.answer && innerWidth < 900) close(); }, 0); }, true);        // on the way down: a button keeps its click to itself
    v.timer = setInterval(draw, 400); root.focus({ preventScroll: true });
  }
  function close(now) {
    var v = view; if (!v) return; view = null; clearInterval(v.timer);
    removeEventListener('pointerup', v.up); removeEventListener('pointercancel', v.up); removeEventListener('keydown', v.key, true); removeEventListener('resize', v.size);
    if (window.SUMMARY_VOICE && SUMMARY_VOICE.away) SUMMARY_VOICE.away();
    if (v.root.contains(document.activeElement)) document.activeElement.blur();
    V().again();       // the box below has the same draft: what was written or sent here
    var x = V().find(v.id); if (x && !x.a.dismissed) V().fresh(x.a);      // its count, and whether something is unread
    if (now || calm()) v.root.remove(); else { v.root.classList.add('off'); setTimeout(function () { v.root.remove(); }, 180); }
    if (v.from && v.from.isConnected) v.from.focus({ preventScroll: true });
  }
  /* the question they had in front of them when they began to write */
  function showing(id) { var x = V().find(id); return x && !x.a.answer && x.a.kind !== 'info' && x.a.kind !== 'wish' ? { ask: id, revision: x.a.updated_at || '' } : undefined; }

  /* ---- sending: always a message, never an answer ---- */
  function placeOf(a) {
    var place = a.kind === 'wish' ? { kind: 'line', ref: a.topic, about: a.ask, line: a.item.id } : a.kind === 'info' ? { kind: 'section', ref: a.topic } : { kind: 'card', ref: a.id, about: clipped(a.ask, 118) };
    place.inside = true;       /* it stands here before their eyes: not once more under the cards */
    return place;
  }
  function more(v, a) { return { showing: v.about || showing(v.id), topic: a.kind === 'wish' || a.kind === 'info' ? a.topic : undefined }; }
  function send(v, text, files, for_) {
    var x = V().find(v.id), a = x && x.a; if (!a || !a.ref) return false;
    var to = V().gets(for_, v.to);       // whom the words were begun for
    var m = { id: 'local', who: 'you', text: text || 'A photo', at: new Date().toISOString(), state: 'sending' }, about = v.about || showing(v.id);
    v.about = undefined; v.sending.push(m); draw(true);
    /* a status card stands for its section: written there, to the session behind it */
    return Promise.resolve(V().tell(placeOf(a), to, text, { label: to && to.label || who(v), showing: about, topic: more(v, a).topic,
      late: function (s, n) { m.state = s; m.n = n; if (view === v) draw(true); } }, files)).then(function (ok) {
      if (ok === false) { v.sending.splice(v.sending.indexOf(m), 1); v.about = about; } else m.state = 'sent';
      if (view === v) draw(true); return ok;
    });
  }
  function who(v) { return v.to && v.to.label || 'the session'; }

  /* ---- what the server has, and what was sent just now and isn't there yet ---- */
  function linesOf(v, a) {
    var have = a.talk && a.talk.lines || [];
    v.sending = v.sending.filter(function (m) { return !have.some(function (l) { return l.who === 'you' && l.id !== 'local' && (l.text === m.text || !l.text) && Date.parse(l.at) >= Date.parse(m.at) - 60000 && !m.taken && !l.taken_ && (l.taken_ = m.taken = true); }); });
    /* what they asked for in their own words is where the talk about a line begins */
    if (a.kind === 'wish') return [{ id: 'words', who: 'you', text: a.item.words, at: a.item.at, first: true }].concat(have, v.sending);
    /* What they answered stands among the messages, at its time: a button by its exact words, their own words as they wrote them; also the
       ones they took back or changed since. It is a record: the session has it as an answer, and nobody is waited for. Where nothing
       has been said it opens no conversation beside the whole card; words of theirs that were taken back do. On a phone the card is a strip
       with its title, and nothing else would say what they answered: there it always stands. */
    var w = a.answer, own = w && w.option === 'own-words', old = (a.earlier || []).map(function (x) { return { id: 'was:' + x.at, who: 'you', text: x.own ? x.text : picked(x.text), files: x.files, at: x.at || '', own: x.own, how: x.how, record: true }; });
    if (own && (w.text || (w.files || []).length)) old.push({ id: 'answer', who: 'you', own: true, text: w.text, files: w.files, at: w.at || '', state: w.undelivered ? 'waiting' : 'delivered' });
    else if (w && !own && w.option !== 'dismissed') old.push({ id: 'answer', who: 'you', text: picked(w.label || w.text), at: w.at || '', record: true });
    if (!have.length && !v.sending.length && !(old.length && innerWidth < 900) && !old.some(function (l) { return l.own && l.how === 'back'; })) return [];
    /* the server's order stands; each goes in before the first line that came after it */
    var all = have.slice(); old.forEach(function (l) { var i = 0; while (i < all.length && ((all[i].at || '') < l.at || all[i].record)) i++; all.splice(i, 0, l); });
    return all.concat(v.sending);
  }
  function picked(t) { return 'You selected, \u201c' + t + '\u201d'; }
  function draw(mine) {
    var v = view; if (!v) return; var x = V().find(v.id), a = x && x.a;
    if (!a || a.dismissed) { close(); return; }
    v.root.style.setProperty('--h', hue(document.getElementById('sv')));
    v.box.hidden = !a.ref;       /* nobody is there who could read it */
    v.to = V().whom(a, 'talk:' + v.id); V().nameLine(v.box, v.ed, v.to, a);
    drawCard(v, a); drawLines(v, a, mine === true);
    v.had = !!a.answer;
  }
  function quiet(b) { b.classList.remove('opt', 'wide', 'go'); b.classList.add('link_'); return b; }
  function drawCard(v, a) {
    var w = a.answer && a.answer.work, wide = innerWidth >= 900, told = a.kind === 'info', line = a.kind === 'wish', sig = JSON.stringify([line ? [a.item.stands, a.item.state, a.item.over, V().check(a), a.ref] : 0, a.ask, a.why, a.options, V().better(a), a.better || 0, a.answer || 0, told ? [a.s, a.run] : 0, wide]);
    if (sig === v.card || v.down) return; v.card = sig;
    var c = v.cardEl, y = v.whole_ ? v.whole_.scrollTop : 0, done = !!w && w.state === 'done' && !w.quiet, top = el('div', 'ct-top'), name = el('button', 'ct-name'), whole = v.whole_ = el('div', 'ct-whole'), acts = el('div', 'ct-acts'), foot = el('div', 'ct-foot');
    /* the page's own card, whole, without its text box and its messages: those are beside it now */
    var full = V().big(a); [].slice.call(full.querySelectorAll('.ed,.th,.talk-w,.talk-in,.bub')).forEach(function (e) { e.remove(); });
    /* The buttons are the answers, and nothing else. On a phone, where the card is folded, what there is to open stands below them on a line of its
       own, as the link it is on the card: among the choices it read as one of them. Putting the card away is a small link in every case, always in the same place and in reach and never what the eye falls on: here they talk. */
    var bye = [], o = null, open = wide ? null : full.querySelector('.news a[href],a.peek[href],a.pv[href]');
    var fits = full.querySelector('.low > .better_');       // what does something for them, in the page's own words: better choices, or editing an answer
    [].slice.call(full.querySelectorAll('.low > .opt,.low > .link_')).forEach(function (b) { if (b === fits) return; if (b.classList.contains('opt') && !a.answer) acts.appendChild(b); else bye.push(quiet(b)); });
    if (open) { o = el('a', 'peek ct-open', open.classList.contains('pv') ? 'Open ' + clipped((open.getAttribute('aria-label') || '').replace(/^Open /, ''), 34) : open.textContent); o.setAttribute('href', open.getAttribute('href')); o.target = '_top'; o.onclick = function (e) { e.preventDefault(); open.click(); }; }
    [].forEach.call(full.querySelectorAll('.back .opt'), quiet);
    var low = full.querySelector('.low > .to_'); if (low) low.remove();
    [].slice.call(full.querySelectorAll('.l,.r')).forEach(function (s) { while (s.firstChild) { if (s.firstChild.classList && s.firstChild.classList.contains('low')) s.firstChild.remove(); else whole.appendChild(s.firstChild); } });
    if (low) whole.appendChild(low);       // whose status it is, and how old
    var title = whole.querySelector('h2.q'), words = title ? title.textContent : a.ask;
    if (!title) [].some.call(whole.children, function (e) { return e.textContent.trim() === words.trim() && (e.classList.add('ct-same'), true); });       // on a phone the title says it already
    name.appendChild(el('b', null, words)); if (!line) name.insertAdjacentHTML('beforeend', DOWN);
    /* the card's own full view, the one a tap on the card opens; one step back is this conversation again */
    if (line) name.disabled = true;       /* a line has nothing to unfold: it all stands there */
    else { name.setAttribute('aria-label', words + '. Open the card'); name.onclick = function () { V().whole(v.id); }; }
    c.textContent = ''; c.className = 'ct-card' + (done ? ' done' : a.answer || told ? ' told' : '') + (line ? ' line_' : '');
    if (wide) v.frame.insertBefore(v.back, v.frame.firstChild); else top.appendChild(v.back);
    /* one row under them: putting the card away always at the left, also alone; at the right what does something for them, better answers for a
       question whose own don't fit, or editing an answer the session hasn't begun on (better_, the page's link in each of its states). */
    bye.forEach(function (b) { foot.appendChild(b); }); if (fits) foot.appendChild(fits.classList.contains('asked_') ? fits : quiet(fits));
    add(c, add(top, name), line && !wide ? whole.querySelector('.stands') : null, whole, acts, o, foot);
    v.root.setAttribute('aria-label', 'About: ' + (a.ask || title && title.textContent || 'where it stands')); whole.scrollTop = y;
    /* changed while it was read: it says so, as the page does */
    if (v.words && v.words.id === a.id && v.words.text !== words && !calm()) [name.firstChild, title].forEach(function (e) { if (e) e.classList.add('glow'); });
    v.words = { id: a.id, text: words };
  }
  function drawLines(v, a, mine) {
    var L = linesOf(v, a), n = L[L.length - 1], sig = JSON.stringify(L.map(function (l) { return [l.id, l.text, l.more, l.state, l.how, l.back, l.preview && l.preview.state, l.record ? sentLine(l) : 0]; })) + who(v) + (n && n.who === 'you' ? sentLine(n) : '') + late(a, n); if (sig === v.lines) return;
    var s = v.said, end = s.scrollHeight - s.scrollTop - s.clientHeight < 60, y = s.scrollTop, first = !v.lines, box = el('div', 'ct-in_'), last = L.length - 1, news = last >= 0 && L[last].who === 'them' && L[last].id !== v.newest; v.lines = sig;
    L.forEach(function (l, i) {
      if (l.who === 'you') {
        var p = el('p', 'me'); (l.files || []).forEach(function (f) { if (f.image) { var g = el('img'); g.src = f.href; g.alt = f.name; p.appendChild(g); } });
        p.appendChild(el('span', null, l.text || (l.files && l.files[0] ? l.files[0].image ? 'A photo' : l.files[0].name : ''))); p.dataset.key = keyOf(l);
        if (v.opened[keyOf(l)]) p.classList.add('open'); box.appendChild(p);
        if (i === last && !late(a, l) || l.record) box.appendChild(el('p', 'got', sentLine(l))); else if (l.back) box.appendChild(el('p', 'got', BACK_));
      } else if (i === last) add(box, add(el('div', 'now_' + (said(l)[0].length > 130 ? ' long' : '') + (news && !first ? ' fresh' : '')), el('h2', null, said(l)[0]), said(l)[1] ? el('p', null, said(l)[1]) : null));
      else add(box, el('p', 'ln', said(l)[0]), said(l)[1] ? el('p', 'sb', said(l)[1]) : null);
      if (l.who !== 'you' && l.preview) box.appendChild(V().preview(l));        /* what it was sent with, to open */
    });
    if (late(a, n)) box.appendChild(el('p', 'got', late(a, n)));
    if (!L.length) box.appendChild(el('p', 'ct-who', 'Ask ' + clipped(who(v), 60) + ' anything about this.'));
    s.textContent = ''; s.appendChild(box);
    [].forEach.call(box.querySelectorAll('.me'), function (p) { opens(v, p); });
    s.scrollTop = 0; s.scrollTop = end || mine || first ? s.scrollHeight : y;
    if (last >= 0 && L[last].who === 'them') v.newest = L[last].id;
    var heard_ = L.filter(function (l) { return l.who === 'them'; }).pop(); if (heard_) saw(v, a, heard_);       /* also when something of theirs came after it */
  }
  /* [large, plain]: only the first sentence is large, a long answer would fill the screen with it. A few words alone ("Yes.") take the next one along */
  function said(l) {
    if (l.more) return [l.text, l.more];
    var m = /^([\s\S]{20,}?[.!?\u2026]["\u201d\u2019)]?)\s+(?=["\u201c\u2018(]?[A-Z0-9\u00c0-\u00de])([\s\S]+)$/.exec(l.text); return m ? [m[1], m[2]] : [l.text, ''];
  }
  /* they had a line checked and nobody has answered: it says so, after the last thing that was said before */
  function late(a, n) { var c = a.kind === 'wish' && a.check; return c && c.state === 'late' && !(n && n.at > c.at) ? 'Asked to check ' + since(c.at) + '. No answer yet.' : ''; }
  function keyOf(l) { return l.text + '|' + ((l.files || []).length); }     // its id changes when the server has it
  /* their own words stand whole; only from the seventh line on they are folded, and say so */
  function opens(v, p) {
    var t = p.querySelector('span'), k = p.dataset.key; if (!v.opened[k] && t.scrollHeight <= t.clientHeight + 1) return;
    var more = p.appendChild(el('em')); function say() { var on = !!v.opened[k]; more.textContent = on ? 'Less' : 'More'; p.classList.toggle('open', on); p.setAttribute('aria-expanded', on); }
    p.classList.add('cut'); p.tabIndex = 0; p.setAttribute('role', 'button'); say();
    p.onclick = function () { if (String(getSelection())) return; v.opened[k] = !v.opened[k]; say(); };
    p.onkeydown = function (e) { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); p.onclick(); } };
  }
  /* one quiet line, the same words as on the card itself (OD-148) */
  function waits(x, n) { return window.SUMMARY_WAITS ? SUMMARY_WAITS(x, n) : x; }
  var BACK_ = 'Taken back as an answer';
  function since(at) {
    var m = Math.max(0, Math.floor((Date.now() - Date.parse(at)) / 60000)), h = Math.round(m / 60);
    return m < 1 ? 'just now' : m === 1 ? '1 minute ago' : m < 60 ? m + ' minutes ago' : h === 1 ? '1 hour ago' : h < 48 ? h + ' hours ago' : Math.round(h / 24) + ' days ago';
  }
  function sentLine(l) {
    if (l.record) { var t = since(l.at); return l.own && l.how === 'back' ? BACK_ : t.charAt(0).toUpperCase() + t.slice(1) + (l.how === 'back' ? ', taken back' : l.how === 'changed' ? ', changed since' : ''); }
    if (l.back) return BACK_ + '. ' + sentLine({ state: l.state, n: l.n, at: l.at });
    if (l.first) return 'You asked for this ' + since(l.at).replace(/^1 hour/, 'an hour');
    if (l.state === 'sending') return 'Sending';
    if (l.state === 'slow') return waits('Waiting for the server.', l.n);
    if (l.state === 'lost') return waits('No answer yet. It keeps trying.', l.n);
    var when = 'Sent ' + since(l.at);
    return l.state === 'waiting' ? when + '. Not delivered yet; it keeps trying.' : when + ', waiting for an answer';
  }
  /* read once it has been on the screen for a moment */
  var sawN = 0;
  function saw(v, a, l) {
    var t = a.talk; if (!t || !t.seen_key || t.seen_at >= l.at && !V().unreadThere(a, l.at)) return;
    var n = ++sawN;                     // drawn again meanwhile: the newest one counts
    SUMMARY_SEEN(1400, function () { return n === sawN && view === v; }, function () { t.seen_at = l.at; if (window.SUMMARY_TRANSPORT) SUMMARY_TRANSPORT.seen({ ask: t.seen_key, at: l.at }); V().readThere(a, t.seen_key, l.at); });
  }
  /* the answer as the page rules it (SummaryAgain.hold): theirs while it is on its way, then the server's, also when another device changed
     it or took it back. On its way it is the very object the page waits with. No test proves
     that rule: a refusal reads the server's state once more before anything is said, so a copy would come out right too, only later. */
  function answered(mine, now) {
    var was = mine.answer; if (now === was || JSON.stringify(now) === JSON.stringify(was)) return;
    if (!now) { delete mine.answer; return; }
    if (!V().held(mine.id)) { now = JSON.parse(JSON.stringify(now)); if (was && was.other && was.at === now.at) now.other = true; }
    mine.answer = now;
  }
  /* an open question that its session has asked anew, with other words or other choices, changes here too */
  function asked(mine, now) {
    if (mine.answer || now.answer) return;
    ['ask', 'why', 'options', 'default', 'detail', 'link', 'preview', 'better', 'holds_up', 'updated_at'].forEach(function (k) {
      if (JSON.stringify(mine[k]) === JSON.stringify(now[k])) return; if (now[k] === undefined) delete mine[k]; else mine[k] = JSON.parse(JSON.stringify(now[k]));
    });
  }
  /* a line as the server has it now, closed ones too: it stays on the screen and says so, and leaves the list when they go back */
  function takes(mine, now) {
    now = JSON.parse(JSON.stringify(now)); var t = mine.talk;
    if (t && now.talk && t.seen_at > (now.talk.seen_at || '')) now.talk.seen_at = t.seen_at;
    Object.keys(mine).forEach(function (k) { if (!(k in now)) delete mine[k]; }); Object.assign(mine, now);
  }
  /* the page holds a new state while this is open; what was said on this card, and an answer given elsewhere, show at once */
  function heard(s) {
    if (!view) return; var x = V().find(view.id); if (!x) return;
    if (x.a.kind === 'wish') { (s.orgs || []).forEach(function (o) { o.topics.forEach(function (t) { ['open', 'today', 'earlier'].forEach(function (k) { ((t.asked || {})[k] || []).forEach(function (i) {
      if ('wish:' + i.id === view.id) takes(x.a.item, i); }); }); }); }); draw(); return; }
    if (x.a.kind === 'info') { (s.orgs || []).forEach(function (o) { o.topics.forEach(function (t) { if (t.id === x.a.topic && t.status) { x.t.talk = t.talk; x.t.status = t.status; x.t.run = t.run; } }); }); draw(); return; }
    (s.orgs || []).forEach(function (o) { o.topics.forEach(function (t) { t.asks.forEach(function (a) {
      if (a.id !== view.id) return; if (a.earlier) x.a.earlier = JSON.parse(JSON.stringify(a.earlier)); else delete x.a.earlier; if (a.talk) x.a.talk = JSON.parse(JSON.stringify(a.talk)); answered(x.a, a.answer); asked(x.a, a);
    }); }); });
    draw();
  }
  window.CardTalk = { open: open, close: close, on: function () { return !!view; }, heard: heard, draw: draw };
})();
