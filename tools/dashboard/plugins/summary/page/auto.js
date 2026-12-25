/* Auto, before all organizations: a button with the face its page has now, and behind it that page with one box (auto.py says who it is).
 * What Auto made is drawn by auto-frame.js in a closed frame and reaches this page by messages alone; from its state only the face is used here,
 * as the source of a picture, where an SVG runs nothing. What is written goes to Auto's session, and only its answers stand here.
 * With *opens* the front page opens on it: see ahead(). */
(function () {
  'use strict';
  var CSS = '#sv .au-b{flex:none;position:relative;width:46px;height:46px;margin-left:12px;display:grid;place-items:center;border-radius:23px;touch-action:manipulation}.au-b[hidden]{display:none!important}.au-b img{width:34px;height:34px;display:block;opacity:.82;transition:opacity .15s,transform .15s}#sv .au-b[aria-pressed=true] img{opacity:1;transform:scale(1.1)}.au-b i{position:absolute;right:4px;top:5px;width:9px;height:9px;border-radius:9px;background:oklch(calc(var(--p) + var(--q)*.76) .145 152);box-shadow:0 0 0 2px var(--bg)}.au-b~.orgs{padding-left:8px}'
    + '.au{display:none}#sv.au-soon>.au{display:flex;flex-direction:column;position:fixed;left:0;right:0;top:64px;bottom:0;visibility:hidden;pointer-events:none;z-index:-1}@media(max-width:899px){#sv.au-on{padding-bottom:env(safe-area-inset-bottom)}}#sv.au-on>:not(.top):not(.au):not(.toast):not(.look){display:none!important}#sv.au-on .orgs [aria-selected=true]{color:inherit}#sv.au-on .orgs [aria-selected=true] .id{filter:saturate(.35) brightness(.75)}#sv.au-on>.au{display:flex;flex-direction:column;flex:1;min-height:0;height:100%}@media(min-width:900px){#sv.au-on>.au{height:calc(100vh - 64px)}}'
    + '.au-place{flex:1;min-height:0;position:relative;display:flex;flex-direction:column}.au-none{margin:auto;padding:0 32px;font-size:17px;color:var(--sub);text-align:center;text-wrap:pretty}'
    + '.au-low{flex:none;width:100%;max-width:640px;margin:0 auto;padding:8px 16px 12px;box-sizing:border-box}.au-said{max-height:34vh;overflow-y:auto;overscroll-behavior:contain;display:grid;gap:6px;padding:0 4px}.au-said:empty{display:none}.au-said p{margin:0;max-width:88%;text-wrap:pretty;overflow-wrap:anywhere}.au-said .me_{justify-self:end;font-size:15px;line-height:1.35;color:var(--sub);text-align:right}.au-said .it_{justify-self:start;font-size:17px;line-height:1.4;color:var(--ink);padding:2px 0 8px}.au-said .st_{justify-self:end;font-size:13.5px;color:var(--sub);padding-bottom:8px}'
    + '.au-said .it_.new_{animation:au-new .5s ease-out}@keyframes au-new{from{opacity:0;transform:translateY(8px)}}@media(prefers-reduced-motion:reduce){.au-said .it_.new_{animation:none}}';
  var A = null, on = false, face = '', page = '', sending = [], btn, view, place, said, box, open_ = null, soon = null, watch = null, seenT = 0, drawn = '', known = {}, begun = false, LAST = 'sv.auto.page';
  function el(t, c, x) { var e = document.createElement(t); if (c) e.className = c; if (x != null) e.textContent = x; return e; }
  function V() { return window.SUMMARY_VIEW; }
  function sv() { return document.getElementById('sv'); }
  function safe(s) { return typeof s === 'string' && s.length <= 40000 && /^data:image\/(png|svg\+xml)[;,]/.test(s) ? s : ''; }
  function kept(k, v) { try { if (v === undefined) return localStorage.getItem(k) || ''; localStorage.setItem(k, v); } catch (e) { /* no memory: it holds while the page is open */ } return ''; }
  function unread() { return !!(A.seen_key && newest() && !(A.seen_at >= newest().at)); }
  function newest() { return (A.lines || []).filter(function (l) { return l.who === 'them'; }).pop() || null; }

  function make() {
    var st = el('style'); st.textContent = CSS; document.head.appendChild(st);
    btn = el('button', 'au-b'); btn.type = 'button'; btn.onclick = function (e) { e.stopPropagation(); on ? close() : show(); };
    var top = sv().querySelector('.top'); top.insertBefore(btn, top.firstChild);
    view = el('div', 'au'); view.setAttribute('role', 'region'); view.setAttribute('aria-label', 'Auto'); place = el('div', 'au-place'); said = el('div', 'au-said'); said.setAttribute('role', 'log');
    box = V().editor(send); box.to = function () { return A && A.to.ref; }; box.who = 'Auto'; box.placeholder = 'Say something to Auto'; box.draft('auto:' + A.to.ref);
    var low = el('div', 'au-low'); low.appendChild(said); low.appendChild(box); view.appendChild(place); view.appendChild(low); top.after(view);
    /* an organization that is chosen, also the one that was chosen before, leads back to the page */
    top.querySelector('.orgs').addEventListener('click', function (e) { if (on && e.target.closest('button')) close(); }, true);
  }
  function button() {
    btn.hidden = !A; if (!A) return; btn.textContent = ''; btn.setAttribute('aria-pressed', String(on));
    var news = !on && (unread() || !!page && kept(LAST) !== page);
    if (face) { var i = el('img'); i.alt = ''; i.src = face; btn.appendChild(i); } else btn.appendChild(el('b', null, 'A'));
    if (news) btn.appendChild(el('i')); btn.setAttribute('aria-label', 'Auto' + (news ? ', something new' : ''));
  }
  /* its state and which version it is, also while the page behind the button is closed */
  function state(s, revision) { face = safe(s && s.face); page = String(revision || '') || page; if (on && page) kept(LAST, page); button(); }
  function look() { if (watch) watch.close(); watch = A && window.AutoFrame ? AutoFrame.watch({ design: A.design, machine: A.machine }, state) : null; }
  function show() {
    if (!A) return; drop_(); front(); shut(); place.textContent = '';
    if (window.AutoFrame) open_ = AutoFrame.open(place, { design: A.design, machine: A.machine, title: 'Auto\u2019s page', failed: function () { if (!on) return; place.textContent = ''; place.appendChild(el('p', 'au-none', 'Auto\u2019s page can\u2019t be read right now. It comes by itself; you can write meanwhile.')); } });
    stands();
  }
  function front() { if (window.CardTalk) CardTalk.close(true); on = true; sv().classList.add('au-on'); }
  function stands() { if (page) kept(LAST, page); button(); drawn = ''; lines(); }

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
    s.f = AutoFrame.open(place, { design: A.design, machine: A.machine, title: 'Auto\u2019s page',
      state: function () { if (soon === s) setTimeout(function () { if (soon !== s) return; if (!free()) { drop_(); return; }
        clearTimeout(lateT); asked = 0; soon = null; open_ = s.f; front(); sv().classList.remove('au-soon'); stands(); }, 150); },       /* its fonts are in by then */
      failed: function () { if (soon === s) drop_(); } });
    lateT = setTimeout(function () { if (soon === s) drop_(); }, LATE - (Date.now() - asked));
  }
  function home() { asked = Date.now(); touched = false; ahead(); }
  ['pointerdown', 'touchstart', 'keydown', 'wheel'].forEach(function (n) { addEventListener(n, function () { touched = true; }, { capture: true, passive: true }); });
  function leaves() { left = Date.now(); kept(LEFT, String(left)); }
  addEventListener('pagehide', leaves);
  document.addEventListener('visibilitychange', function () { 
    if (document.hidden) { unseen = unseen || !!soon; leaves(); drop_(); return; }
    var was = unseen; unseen = false; if (left && Date.now() - left >= AWAY) home(); else if (was) { asked = Date.now(); ahead(); } });
  /* once the page has gone to where they were: that stands behind it. Only in the page's first seconds, and what they touched since then counts:
   * who Auto is may be known late */
  function begins() {
    if (Date.now() - loaded > LATE) return;
    var named = new URLSearchParams(location.search), was = outside('FRONT_PAGE_PLACE'); named.delete('frame'); if (String(named) || location.hash) return;
    if (outside('FRONT_PAGE_OPENS') || was && was.auto || Date.now() - left >= AWAY) { asked = loaded; ahead(); }
  }
  function shut() { if (open_) open_.close(); open_ = null; }
  function close() {
    drop_(); if (!on) return; on = false; if (window.SUMMARY_VOICE && box.classList.contains('talking')) SUMMARY_VOICE.stop(true);
    shut(); place.textContent = ''; sv().classList.remove('au-on'); button(); dispatchEvent(new Event('resize')); V().again();
  }
  /* the last thing they said, how far it is, and what Auto answered to it: nothing earlier */
  function lines() {
    if (!A || !view) return; var l = (A.lines || []).slice(), i = l.length - 1; while (i > 0 && l[i].who !== 'you') i--;
    sending = sending.filter(function (m) { return !l.some(function (x) { return x.who === 'you' && x.id === m.id; }); }); l = sending.length ? sending.slice(-1) : l.slice(Math.max(0, i));
    var now = JSON.stringify([l, A.state]); if (now === drawn) return; var first = !drawn; drawn = now; said.textContent = '';
    l.forEach(function (x) { var p = el('p', x.who === 'you' ? 'me_' : 'it_', x.text || (x.files && x.files.length ? (x.files.length > 1 ? 'Photos' : 'A photo') : '')); if (x.who !== 'you' && !first && !known[x.id]) p.classList.add('new_'); known[x.id] = 1; said.appendChild(p); });
    var last = l[l.length - 1];
    if (last && last.who === 'you') said.appendChild(el('p', 'st_', last.state === 'sending' ? 'Sending' : A.state === 'ended' ? 'Auto isn\u2019t running. It reads this when it is back.' : last.state === 'waiting' || last.state === 'pending' ? 'Not with Auto yet' : A.state === 'working' ? 'Auto is on it' : 'Auto has it'));
    said.scrollTop = said.scrollHeight; read();
  }
  /* seen once it has stood here for a moment, in front of them */
  function read() { clearTimeout(seenT); if (!on || !unread()) return; seenT = setTimeout(function () { if (!on || document.hidden || !unread()) return; A.seen_at = newest().at; window.SUMMARY_TRANSPORT.seen({ ask: A.seen_key, at: A.seen_at, org: A.org }); button(); }, 1200); }
  document.addEventListener('visibilitychange', function () { if (!document.hidden) read(); });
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
    button(); lines(); }
  window.AutoPage = { heard: heard, show: show, close: close, home: home, on: function () { return on; } };
})();
