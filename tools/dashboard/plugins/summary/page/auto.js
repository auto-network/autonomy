/* Auto: a flame with the face its page has now, and behind it that page with one box (auto.py says who it is).
 * The flame is the app's, beside its menu button (static/js/lib/auto-flame.js), and jumps down onto the page's edge: this page says what it looks like and where it
 * stands (AUTO_FLAME). In an app that doesn't know it yet, a button of our own stands before the organizations, as it did.
 * What Auto made is drawn by auto-frame.js in a closed frame and reaches this page by messages alone; from its state only the face is used here,
 * as the source of a picture, where an SVG runs nothing. What is written goes to Auto's session, and only its answers stand here.
 * With *opens* the front page opens on it: see ahead(). */
(function () {
  'use strict';
  var CSS = '#sv .au-b{flex:none;position:relative;width:46px;height:46px;margin-left:12px;display:grid;place-items:center;border-radius:23px;touch-action:manipulation}.au-b[hidden]{display:none!important}.au-b img{width:34px;height:34px;display:block;opacity:.82;transition:opacity .15s,transform .15s}#sv .au-b[aria-pressed=true] img{opacity:1;transform:scale(1.1)}.au-b i{position:absolute;right:4px;top:5px;width:9px;height:9px;border-radius:9px;background:oklch(calc(var(--p) + var(--q)*.76) .145 152);box-shadow:0 0 0 2px var(--bg)}.au-b~.orgs{padding-left:8px}'
    + '.au{display:none}#sv.au-soon>.au{display:flex;flex-direction:column;position:fixed;left:0;right:0;top:64px;bottom:0;visibility:hidden;pointer-events:none;z-index:-1}@media(max-width:899px){#sv.au-on:not(.au-over){padding-bottom:env(safe-area-inset-bottom)}}#sv.au-on:not(.au-over)>:not(.top):not(.au):not(.toast):not(.look):not(.file_):not(.dv):not(.pm_):not(.pmb_),#sv.au-up.au-on:not(.au-over)>.top{display:none!important}#sv.au-on .orgs [aria-selected=true]{color:inherit}#sv.au-on .orgs [aria-selected=true] .id{filter:saturate(.35) brightness(.75)}#sv.au-on>.au{display:flex;flex-direction:column;flex:1;min-height:0;height:100%}@media(min-width:900px){#sv.au-on>.au{height:calc(100vh - 64px)}#sv.au-up.au-on>.au{height:100vh}}'
    /* where the flame stands: on its page, at the beginning of the first line, which leaves it the room */
    + '.au-edge{display:none}#sv.au-up .au-edge{display:block;flex:none;height:0;position:relative;z-index:1;pointer-events:none;container-type:inline-size}.au-edge i{position:absolute;top:6px;left:calc(max(0px,(100cqw - 1040px)/2) + 16px);width:40px;height:40px}@container(min-width:760px){.au-edge i{margin-left:12px}}'
    /* on its way: it lies over the page, which stands there until it is covered */
    + '#sv.au-over>.au{display:flex;flex-direction:column;position:fixed;inset:0 var(--au-r,0) 0 var(--au-l,0);z-index:40;height:auto;padding-bottom:env(safe-area-inset-bottom)}#sv.au-over .au-place{background:var(--bg)}#sv.au-over .au-low{max-width:none;background:var(--bg)}#sv.au-over .au-low>*{max-width:608px;margin-left:auto;margin-right:auto}#sv.au-over:not(.au-on)>.au{pointer-events:none}'
    + '.au-place{flex:1;min-height:0;position:relative;display:flex;flex-direction:column}.au-none{margin:auto;padding:0 32px;font-size:17px;color:var(--sub);text-align:center;text-wrap:pretty}'
    + '.au-low{flex:none;width:100%;max-width:640px;margin:0 auto;padding:8px 16px 12px;box-sizing:border-box}.au-said{display:flex;align-items:center;min-width:0;height:44px;margin:0 0 6px;border-radius:14px;background:oklch(calc(var(--p) + var(--q)*.27) var(--nc) var(--nh));animation:au-new .25s ease-out}.au-said[hidden],.kb .au-said{display:none}#sv .au-t{flex:1;min-width:0;height:44px;padding:0 4px 0 16px;display:flex;align-items:center;gap:9px;background:none;border-radius:14px;font-size:15px;color:var(--sub);text-align:left}#sv .au-t.it_{font-size:16px;color:var(--ink)}.au-w{flex:0 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.au-d{flex:none;width:9px;height:9px;border-radius:9px;background:oklch(calc(var(--p) + var(--q)*.76) .145 152)}.au-s{flex:none;width:15px;height:15px;opacity:.8}.au-s svg,.au-x svg{display:block;width:100%;height:100%}.au-s.work_ svg{animation:au-turn 1.4s linear infinite}#sv .au-x{flex:none;width:44px;height:44px;display:grid;place-items:center;background:none;color:var(--sub)}.au-x i{width:15px;height:15px}.au-v i{width:21px;height:21px}.au-v+.au-x{margin-left:-8px}#sv .au-o{flex:none;height:44px;padding:0 10px;display:flex;align-items:center;font-size:16px;font-weight:550;color:var(--ink);text-decoration:underline;text-decoration-color:var(--tint);text-decoration-thickness:1.5px;text-underline-offset:5px}.au-v.now_,.au-v.soon_{color:var(--ink)}.au-v.soon_ i{animation:au-soon 1s ease-in-out infinite alternate}@media(prefers-reduced-motion:reduce){.au-v.soon_ i{animation:none;opacity:.5}}@keyframes au-soon{from{opacity:.25}to{opacity:1}}@keyframes au-turn{to{transform:rotate(360deg)}}@keyframes au-new{from{opacity:0}}@media(prefers-reduced-motion:reduce){.au-said,.au-s.work_ svg{animation:none}}';
  var A = null, on = false, up = null, edge, face = '', page = '', sending = [], btn, view, place, said, box, open_ = null, soon = null, watch = null, seenT = 0, drawn = '', away = {}, begun = false, LAST = 'sv.auto.page';
  function el(t, c, x) { var e = document.createElement(t); if (c) e.className = c; if (x != null) e.textContent = x; return e; }
  function V() { return window.SUMMARY_VIEW; }
  function sv() { return document.getElementById('sv'); }
  function safe(s) { return typeof s === 'string' && s.length <= 40000 && /^data:image\/(png|svg\+xml)[;,]/.test(s) ? s : ''; }
  function kept(k, v) { try { if (v === undefined) return localStorage.getItem(k) || ''; localStorage.setItem(k, v); } catch (e) { /* no memory: it holds while the page is open */ } return ''; }
  function unread() { return !!(A.seen_key && newest() && !(A.seen_at >= newest().at)); }
  function newest() { return (A.lines || []).filter(function (l) { return l.who === 'them'; }).pop() || null; }

  function make() {
    var st = el('style'); st.textContent = CSS; document.head.appendChild(st);
    up = outside('AUTO_FLAME') || null; sv().classList.toggle('au-up', !!up); if (up) { edge = el('div', 'au-edge'); edge.appendChild(el('i')); new MutationObserver(function () { if (on) button(); }).observe(sv().querySelector('.file_'), { attributes: true, attributeFilter: ['hidden'] }); }
    btn = el('button', 'au-b'); btn.type = 'button'; btn.onclick = function (e) { e.stopPropagation(); on ? close() : show(); };
    var top = sv().querySelector('.top'); top.insertBefore(btn, top.firstChild);
    view = el('div', 'au'); view.setAttribute('role', 'region'); view.setAttribute('aria-label', 'Auto'); place = el('div', 'au-place'); said = el('div', 'au-said'); said.setAttribute('role', 'log'); said.hidden = true;
    box = V().editor(send); box.to = function () { return A && A.to.ref; }; box.who = 'Auto'; box.mail = function () { return A && { path: '/api/summary/message', body: { auto: true, org: A.org, to: { ref: A.to.ref } } }; }; box.placeholder = 'Say something to Auto'; box.draft('auto:' + A.to.ref);
    var low = el('div', 'au-low'); low.appendChild(said); low.appendChild(box); if (edge) view.appendChild(edge); view.appendChild(place); view.appendChild(low); top.after(view);
    if (window.ResizeObserver) new ResizeObserver(function () { if (window.SUMMARY_VIEW && SUMMARY_VIEW.low) SUMMARY_VIEW.low(); }).observe(low);      // what is said for a moment stands above the line, which stays to be tapped
    /* an organization that is chosen, also the one that was chosen before, leads back to the page */
    top.querySelector('.orgs').addEventListener('click', function (e) { if (on && e.target.closest('button')) close(); }, true);
  }
  function button() {
    btn.hidden = !A || !!up; if (up) { up(A && !(on && large()) && { face: face, news: news_(), on: on, spot: on ? spot() : null }); return; } if (!A) return; btn.textContent = ''; btn.setAttribute('aria-pressed', String(on));
    var news = news_();
    if (face) { var i = el('img'); i.alt = ''; i.src = face; btn.appendChild(i); } else btn.appendChild(el('b', null, 'A'));
    if (news) btn.appendChild(el('i')); btn.setAttribute('aria-label', 'Auto' + (news ? ', something new' : ''));
  }
  /* a microphone of the app around this page is open as well */
  function hears() { try { var s = window.parent !== window && window.parent.Alpine && window.parent.Alpine.store('voice'); return !!s && !!s.boundSessionId && (s.micMode === 'listening' || s.micMode === 'vad_paused'); } catch (e) { return false; } }
  /* its voice, where this computer has one (auto-voice.js) */
  var voice = window.AutoVoice ? AutoVoice.make({ shows: function () { return on; }, listening: function () { return !!(window.SUMMARY_VOICE && SUMMARY_VOICE.listening && SUMMARY_VOICE.listening()) || hears(); }, changed: function () { drawn = ''; lines(); }, sorry: function (tap) { V().say(tap ? 'Tap the loudspeaker to hear Auto.' : 'Auto can\u2019t speak right now. Try again in a moment.'); } }) : null;
  function news_() { return !!A && !on && (unread() || !!page && kept(LAST) !== page); }
  /* An answer read large, or a note, lies over the page, and the flame of the app over both, just where "Back" is: meanwhile it is away. */
  function large() { var f = sv().querySelector('.file_'); return !!f && !f.hidden || !!window.DocumentView && !!DocumentView.current(); }
  /* where the flame stands, in the window of the app */
  function spot() { var r = edge.lastChild.getBoundingClientRect(), f = window.frameElement.getBoundingClientRect(); return { left: f.left + r.left, bottom: f.top + r.bottom, width: r.width }; }
  /* the same on its page, whose title begins beside it; and how long after a tap the flame has come to rest there */
  function room() { var r = edge.lastChild.getBoundingClientRect(), e = edge.getBoundingClientRect(); return { left: Math.round(r.left - e.left), width: r.width - 6, feet: r.bottom - e.top }; }      /* its body ends 6 px before the picture does */
  var LANDS = 420;
  /* A tap on the flame. Auto's page rises over what is there, which goes only once it is covered; and sinks away from it again. All of it in the flame's
   * own time (auto-flame.js), and at once for whoever wants less motion. */
  var over = null;
  function moves(e, from, to, o) { return e && e.animate([from, to], { duration: o.ms, delay: o.wait || 0, easing: o.up ? 'cubic-bezier(.22,.9,.28,1)' : 'cubic-bezier(.4,0,.8,.4)', fill: 'both' }); }
  function settle() { if (!over) return; var o = over; over = null; clearTimeout(o.t); o.moves.forEach(function (m) { if (m) m.cancel(); }); sv().classList.remove('au-over'); if (!on) { shut(); place.textContent = ''; } if (V().low) V().low(); }
  function tap() {
    var top = sv().querySelector('.top'), low = view.lastChild, goes = !matchMedia('(prefers-reduced-motion: reduce)').matches && !!top.animate, HERE = { transform: 'none' }, BELOW;
    settle(); if (!goes) { on ? close() : show(); return; }
    var b = sv().getBoundingClientRect(); view.style.setProperty('--au-l', b.left + 'px'); view.style.setProperty('--au-r', document.documentElement.clientWidth - b.right + 'px');      /* as wide as the page is: a phone that lies has it in a column */
    var shows = !on; over = { moves: [], t: setTimeout(settle, 450) }; sv().classList.add('au-over'); shows ? show() : close();
    BELOW = { transform: 'translateY(' + Math.ceil(innerHeight - place.getBoundingClientRect().top) + 'px)' };      /* one solid sheet: nothing is seen through it */
    over.moves = [place, low].map(function (e) { return shows ? moves(e, BELOW, HERE, { ms: 360, wait: 60, up: 1 }) : moves(e, HERE, BELOW, { ms: 260 }); })
      .concat(shows ? moves(top, { opacity: 1 }, { opacity: 0 }, { ms: 160 }) : moves(top, { opacity: 0 }, { opacity: 1 }, { ms: 200, wait: 90, up: 1 }));
  }
  /* The columns by the hour above an item's history: what the sessions of each item used. Their names stand in the page's state; the numbers are fetched
   * here and handed into the frame, which asks for nothing. Only while their page is looked at, or is about to be: at once, and every five minutes.
   * An item nobody can count has none, and so has every one while a computer of theirs doesn't answer: too little is never shown. */
  var EVERY = 5 * 60e3, items = null, asItems = '', hours = null, hoursAt = 0, hoursT = 0, counts = 0;
  function sessions(s) {
    var out = Object.create(null), n = 0; (s && Array.isArray(s.pieces) ? s.pieces : []).forEach(function (p) {
      if (n >= 30 || !p || typeof p.name !== 'string' || !p.name || p.name.length > 200 || out[p.name] || !Array.isArray(p.sessions)) return;
      var l = p.sessions.filter(function (x) { return typeof x === 'string' && x && x.length <= 300; }).slice(0, 40); if (l.length) { out[p.name] = l; n++; }
    }); return n ? out : null;
  }
  function hand(f) { if (f && hours && Date.now() - hoursAt < EVERY) f.tell(hours); }
  function count() {
    clearTimeout(hoursT); var n = ++counts; if (!items || !(on || soon) || document.hidden) return; hoursT = setTimeout(count, EVERY);
    fetch('/api/tokens/hours', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ items: items }) })
      .then(function (r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); }).then(function (r) {
        if (n !== counts) return; var told = {}; if (!(r.missing || []).length) Object.keys(r.items || {}).forEach(function (k) { if (r.items[k]) told[k] = r.items[k]; });
        hours = { type: 'auto:hours', from: r.from, hours: told }; hoursAt = Date.now(); hand(open_); if (soon) hand(soon.f);
      }).catch(function () { if (n === counts) hours = null; });      /* no columns: the page says all the rest */
  }
  /* its state and which version it is, also while the page behind the button is closed */
  function state(s, revision) {
    face = safe(s && s.face); page = String(revision || '') || page; if (on && page) kept(LAST, page); button();
    items = sessions(s); var now = JSON.stringify(items); if (now !== asItems) { asItems = now; hours = null; count(); }
  }
  function look() { if (watch) watch.close(); items = hours = null; asItems = ''; counts++; watch = A && window.AutoFrame ? AutoFrame.watch({ design: A.design, machine: A.machine }, state) : null; }
  /* inside the app, as every link there: loading it anew would end a dictation */
  function leave(to) {
    try { var w = window.parent, u = new URL(to, location.origin); if (w !== window && typeof w.navigateTo === 'function' && u.origin === location.origin && !/^\/(api|static|browser|unlock)(\/|$)/.test(u.pathname)) { w.navigateTo(u.pathname + u.search + u.hash); return; } } catch (e) { /* as a plain link */ }
    window.top.location.href = to;
  }
  /* A note opens over Auto's page, as from every card: something to talk about. Done leads back to where they were. */
  function note(to) { return !!window.DocumentView && !!DocumentView.link && DocumentView.link(to, { onopen: button, onclose: button }, function () { leave(to); }); }
  /* A link on Auto's page, tapped. To a card of this page: Auto's page goes, and the card lies in front; one that isn't here any more leaves them where they are. */
  function went(to) {
    var u = new URL(to, location.origin), id = u.pathname === '/summary' && u.searchParams.get('card'); if (!id) { if (!note(to)) leave(to); return; }
    if (!V().toCard(id, close)) V().say('This card isn\u2019t here any more.');
  }
  function show() {
    if (!A) return; drop_(); front(); shut(); place.textContent = '';
    if (window.AutoFrame) open_ = AutoFrame.open(place, { design: A.design, machine: A.machine, title: 'Auto\u2019s page', room: up && room(), lands: up && over ? Date.now() + LANDS : 0, went: went, failed: function () { if (!on) return; place.textContent = ''; place.appendChild(el('p', 'au-none', 'Auto\u2019s page can\u2019t be read right now.')); } });
    stands();
  }
  function front() { if (window.CardTalk) CardTalk.close(true); on = true; sv().classList.add('au-on'); }
  function stands() { if (page) kept(LAST, page); button(); drawn = ''; lines(); if (voice) voice.opened(); hand(open_); count(); }

  /* The front page opens on it: when they come home (the app says so), when they had it open, and when they were away for half an hour. It is drawn
   * out of sight, and comes to the front once it stands. Until then the page is as ever; it stays so when Auto's page can't be read or takes too long,
   * when they have touched or typed anything meanwhile, and when words are begun in the box or a dictation runs. An address that names something
   * leads there, and not here. */
  var AWAY = 30 * 60e3, LATE = 6000, LEFT = 'sv.left', left = +kept(LEFT) || 0, asked = 0, touched = false, unseen = false, lateT = 0, loaded = Date.now();
  function outside(name) { try { return window.parent !== window && window.parent[name]; } catch (e) { return null; } }
  function free() {
    return !touched && !on && !(window.SUMMARY_VOICE && SUMMARY_VOICE.listening && SUMMARY_VOICE.listening())
      && ![].some.call(sv().querySelectorAll('.ed'), function (e) { return !e.closest('.au') && (e.classList.contains('has') || e.classList.contains('talking')); });
  }
  function drop_() { clearTimeout(lateT); asked = 0; if (soon) { soon.f.close(); soon = null; if (!on) { place.textContent = ''; sv().classList.remove('au-soon'); } } }
  function ahead() {
    if (!asked || soon) return; if (document.hidden) { asked = 0; unseen = true; return; }      /* nobody looks yet: when they do */
    if (Date.now() - asked > LATE) { asked = 0; return; }
    if (!A || !window.AutoFrame) return;                /* not known yet: asked again with the next state */
    if (!A.opens || !free()) { asked = 0; return; }
    var s = soon = { f: null }; sv().classList.add('au-soon'); place.textContent = '';
    s.f = AutoFrame.open(place, { design: A.design, machine: A.machine, title: 'Auto\u2019s page', room: up && room(), went: went,
      state: function () { if (soon === s) setTimeout(function () { if (soon !== s) return; if (!free()) { drop_(); return; }
        clearTimeout(lateT); asked = 0; soon = null; open_ = s.f; front(); sv().classList.remove('au-soon'); stands(); }, 150); },       /* its fonts are in by then */
      failed: function () { if (soon === s) drop_(); } });
    count(); lateT = setTimeout(function () { if (soon === s) drop_(); }, LATE - (Date.now() - asked));
  }
  function home() { settle(); asked = Date.now(); touched = false; ahead(); }
  ['pointerdown', 'touchstart', 'keydown', 'wheel'].forEach(function (n) { addEventListener(n, function () { touched = true; }, { capture: true, passive: true }); });
  function leaves() { left = Date.now(); kept(LEFT, String(left)); }
  addEventListener('pagehide', leaves);
  document.addEventListener('visibilitychange', function () { 
    if (document.hidden) { unseen = unseen || !!soon; leaves(); drop_(); return; }
    var was = unseen; unseen = false; if (on) count(); if (left && Date.now() - left >= AWAY) home(); else if (was) { asked = Date.now(); ahead(); } });
  /* once the page has gone to where they were: that stands behind it. Only in the page's first seconds, and what they touched since then counts:
   * who Auto is may be known late */
  function begins() {
    if (Date.now() - loaded > LATE) return;
    var named = new URLSearchParams(location.search), was = outside('FRONT_PAGE_PLACE'); named.delete('frame'); if (String(named) || location.hash) return;
    if (outside('FRONT_PAGE_OPENS') || was && was.auto || Date.now() - left >= AWAY) { asked = loaded; ahead(); }
  }
  function shut() { if (open_) open_.close(); open_ = null; }
  function close() {
    drop_(); if (!on) return; on = false; if (voice) voice.left(); if (window.SUMMARY_VOICE && box.classList.contains('talking')) SUMMARY_VOICE.away();
    if (!over) { shut(); place.textContent = ''; }      /* sinking away it is still seen: settle() */
    sv().classList.remove('au-on'); button(); dispatchEvent(new Event('resize')); V().again();
  }
  /* Above the box one line and never more: the newest thing. What they said, with a small sign how far it is, or the beginning of what Auto answered. A tap
   * opens all of it over the page, as everywhere; Dismiss puts it away, on all their computers, until something new is said. */
  var SIGNS = { wait: '<circle cx="8" cy="8" r="6"/><path d="M8 4.8V8l2.2 1.6"/>', has: '<path d="M3.2 8.6l3 3 6.6-7"/>', work: '<path d="M8 2a6 6 0 1 1-6 6"/>' };
  function icon(d, c) { var i = el('i', c); i.setAttribute('aria-hidden', 'true'); i.innerHTML = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">' + d + '</svg>'; return i; }
  var LINE = { isConnected: true, focus: function (o) { var t = said.querySelector('.au-t'); if (t) t.focus(o); } };      /* where Back leads: the line is drawn anew meanwhile */
  function moved(l) { return l[l.length - 1].at; }
  function newestTalk() {
    var l = (A.lines || []).slice(), i = l.length - 1; while (i > 0 && l[i].who !== 'you') i--;
    sending = sending.filter(function (m) { return !l.some(function (x) { return x.who === 'you' && x.id === m.id; }); }); l = sending.length ? sending.slice(-1) : l.slice(Math.max(0, i));
    return l.length && !(away[l[0].id] >= moved(l)) ? l : [];
  }
  function lines() {
    if (!A || !view) return; var l = newestTalk(), now = JSON.stringify([l, A.state, unread(), voice && voice.state()]); if (now === drawn) return; drawn = now; said.textContent = ''; said.hidden = !l.length; if (!l.length) return;
    var first = l[0], last = l[l.length - 1], it = last.who !== 'you', answers = l.filter(function (x) { return x.who !== 'you'; }), t = el('button', 'au-t' + (it ? ' it_' : '')), w = el('span', 'au-w', String(last.text || '').replace(/\s+/g, ' ').trim() || (last.files && last.files.length ? (last.files.length > 1 ? 'Photos' : 'A photo') : ''));
    t.type = 'button'; if (it && unread()) { t.appendChild(el('i', 'au-d')); t.setAttribute('aria-label', 'New reply: ' + w.textContent); }
    if (!it) { var far = last.state === 'sending' ? ['wait', 'Sending'] : A.state === 'ended' ? ['wait', 'Auto isn\u2019t running. It reads this when it is back.'] : last.state === 'waiting' || last.state === 'pending' ? ['wait', 'Not with Auto yet'] : A.state === 'working' ? ['work', 'Auto is on it'] : ['has', 'Auto has it'];
      if (A.state === 'ended' && last.state !== 'sending') w.textContent = far[1]; t.setAttribute('aria-label', w.textContent === far[1] ? far[1] : w.textContent + '. ' + far[1]); t.title = far[1]; }
    t.appendChild(w); if (!it) t.appendChild(icon(SIGNS[far[0]], 'au-s ' + far[0] + '_')); said.appendChild(t);
    var shown = it && last.preview;      /* something was sent to look at: the line says so, and one tap opens it */
    if (shown) { var o = el('a', 'au-o', 'Open'); o.href = shown.href; o.target = '_top'; o.setAttribute('aria-label', 'Open ' + shown.title); o.onclick = function (e) { e.stopPropagation(); read(true); V().follow(e, shown.href); }; said.appendChild(o); }
    var m = { id: first.id, text: first.who === 'you' ? first.text : '', files: first.files || [], at: first.at, to: A.to, state: first.state, earlier: answers.slice(0, -1), reply: answers[answers.length - 1] };
    t.onclick = function (e) { e.stopPropagation(); V().readAll(answers.length ? m : { id: m.id, text: m.text, files: m.files, at: m.at, to: m.to, earlier: [], reply: null }, 'Auto', LINE, function () { box.box.focus({ preventScroll: true }); }); read(true); };
    if (V().readMore && answers.length) V().readMore(m);
    var sign = it && voice && voice.sign(last); if (sign) said.appendChild(sign);
    if (/^msg:/.test(first.id)) { var x = el('button', 'au-x'); x.type = 'button'; x.setAttribute('aria-label', 'Dismiss'); x.appendChild(icon('<path d="M4 4l8 8M12 4l-8 8"/>')); x.onclick = function (e) { e.stopPropagation(); dismiss(l); }; said.appendChild(x); }
    if (it && answers.length < 2) requestAnimationFrame(function () { if (w.isConnected && w.scrollWidth <= w.clientWidth + 1 && !/\n/.test(String(last.text).trim())) read(); });      /* it stands there whole: that is reading it */
  }
  function dismiss(l) {
    var id = l[0].id, at = moved(l), rest = {}; (A.lines || []).forEach(function (x) { var k = x.who === 'you' ? x.id : x.id.replace(/\/\d+$/, ''); if (k !== id && /^msg:/.test(k) && !(rest[k] >= x.at)) rest[k] = x.at; });
    away[id] = at; if (unread()) seen(); drawn = ''; lines(); box.box.blur && box.box.blur();
    window.SUMMARY_TRANSPORT.dismissMessage({ id: id, at: at, with: rest, org: A.org }).then(null, function (e) { if (/ 404$/.test(e && e.message)) return; delete away[id]; drawn = ''; lines(); V().say(window.SUMMARY_SORRY(e, 'That didn\u2019t work. It is back.')); });
  }
  /* seen once it has been opened, or has stood here whole for a moment, in front of them */
  function seen() { A.seen_at = newest().at; window.SUMMARY_TRANSPORT.seen({ ask: A.seen_key, at: A.seen_at, org: A.org }); button(); }
  function read(now) { clearTimeout(seenT); if (!on || !unread()) return; if (now) { seen(); drawn = ''; lines(); return; } seenT = setTimeout(function () { if (!on || document.hidden || !unread()) return; seen(); drawn = ''; lines(); }, 1200); }
  document.addEventListener('visibilitychange', function () { if (!document.hidden) { drawn = ''; if (on) lines(); } });
  addEventListener('resize', function () { if (!up || !on) return; button(); if (open_ && open_.room) open_.room(room()); });      /* the edge it stands on has moved */
  function send(text, files) {
    var m = { id: 'local' + Date.now(), who: 'you', text: text, files: [], at: new Date().toISOString(), state: 'sending' }; sending.push(m); lines();
    return Promise.resolve(files).then(function (got) {
      if (files && !got) { drop(m); return false; }      /* a photo that didn't upload: the box has said so */
      return window.SUMMARY_TRANSPORT.message({ auto: true, org: A.org, to: { ref: A.to.ref }, text: text, files: got || undefined }).then(function (r) { m.id = r && r.key ? 'msg:' + r.key : m.id; m.state = r && r.delivered === false ? 'waiting' : 'delivered'; lines(); },
        function (e) { drop(m); V().say(window.SUMMARY_SORRY(e, 'That didn\u2019t send. Your words are back.')); return false; }); });
  }
  function drop(m) { sending = sending.filter(function (x) { return x !== m; }); drawn = ''; lines(); }
  function heard(a) {
    if (a && a.unreadable) return;       /* not switched off: what is here stays, also under their hands */
    var was = A; A = a || null; if (!A && !btn) return; if (A && !btn) make();
    if (was && A && A.seen_key === was.seen_key && was.seen_at > (A.seen_at || '')) A.seen_at = was.seen_at;      /* seen here a moment ago, and this state is older */
    if (!A) { close(); look(); button(); return; }
    if (!was || was.design !== A.design || was.machine !== A.machine) { drop_(); look(); if (on) show(); }
    if (!begun) { begun = true; setTimeout(begins, 0); } else ahead();
    if (was && was.to.ref !== A.to.ref) box.draft('auto:' + A.to.ref);
    button(); lines(); if (voice) voice.heard((A.lines || []).filter(function (l) { return l.who === 'them'; })); }
  window.AutoPage = { heard: heard, show: show, close: close, tap: tap, home: home, on: function () { return on; } };
})();
