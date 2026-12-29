/* What a new user finds on the front page after the set-up: Auto, and cards with a blank to fill in.
 *
 *   var page = FirstCards.make({name, figure, wait, cards, start});   page.el, page.update({wait}), page.over()
 *     name    their first name, or ''              figure  the id of Auto's figure (js/lib/auto-moves.js)
 *     wait    what has to be ready first, in words, or ''
 *     cards   the ids to show, in this order; without it those that lead to a result today
 *     start   function (text, card) -> Promise: the sentence goes to Auto. A rejection may carry the reason in .says
 *
 * It knows no server and keeps nothing: whoever shows it plays that side. A blank is only ever used as text. */
(function (W) {
  'use strict';
  // A card is a sentence with blanks: ['words', ['example'], 'words', ...]. kind: what Auto's instructions call the result.
  // note: the picture shows a place or people, and is no photo of them.
  var MADE = 'AI-generated image';
  var CARDS = [
    { id: 'trip', kind: 'app', hue: 35, note: MADE, says: ['Plan a trip to ', ['Lisbon']], go: 'Plan it' },
    { id: 'food', kind: 'app', hue: 55, says: ['Discover a new ', ['ramen'], ' place in ', ['Kyoto']], go: 'Find it' },
    { id: 'party', kind: 'site', hue: 275, says: ['Invite people to ', ['a birthday party']], go: 'Make the invite' },
    { id: 'group', kind: 'site', hue: 240, says: ['Plan group travel to ', ['Lisbon']], go: 'Set up the page' },
    { id: 'hike', kind: 'app', hue: 265, says: ['Plan a ', ['hike'], ' for ', ['Saturday']], go: 'Plan it' },
    { id: 'shop', kind: 'app', hue: 38, says: ['Help me find the best ', ['headphones'], ' for my ', ['commute']], go: 'Find it' },
    // Not offered yet: there are no live flight data, and no app for photos.
    { id: 'flight', kind: 'app', hue: 300, says: ['Track my flight ', ['AN 204']], go: 'Track it', later: true },
    { id: 'photos', kind: 'site', hue: 70, note: MADE, says: ['Share photos with ', ['my family']], go: 'Set it up', later: true },
  ];
  var MAX = 60, PICTURES = '/static/plugins/summary/page/pictures/';
  var CSS = '.fc_{position:absolute;inset:0;z-index:60;overflow-y:auto;overscroll-behavior:contain;background:#0e0f11;color:oklch(.955 .013 80);font:400 17px/1.45 "FP Text",-apple-system,BlinkMacSystemFont,"Segoe UI",system-ui,sans-serif;-webkit-font-smoothing:antialiased;transition:opacity .25s ease}'
    + '.fc_.over_{opacity:0;pointer-events:none}.fc_ *{box-sizing:border-box}.fc_ h1,.fc_ h2,.fc_ h3,.fc_ p{margin:0}.fc_ button,.fc_ input{font:inherit;color:inherit;border:0;margin:0;-webkit-tap-highlight-color:transparent}.fc_ button{cursor:pointer}'
    + '.fc_ button:focus-visible{outline:2px solid #8C85FF;outline-offset:3px}'
    + '.fc_in{max-width:1120px;margin:0 auto;padding:16px 16px 120px}'
    + '.fc_hi{display:flex;align-items:center;gap:16px;padding:8px 6px 22px}.fc_hi i{flex:none;width:68px;height:68px}.fc_hi svg{display:block;width:100%;height:100%}'
    + '.fc_ h1{font:400 34px/1.08 "FP News",Georgia,serif;letter-spacing:-.022em;text-wrap:balance}.fc_ h1 em{white-space:nowrap}'
    + '.fc_ h2{padding:0 6px 14px;font-size:19px;line-height:1.3;font-weight:600}'
    + '.fc_wait{display:flex;align-items:center;gap:10px;margin:0 6px 18px!important;color:oklch(.8 .012 80)}.fc_wait[hidden]{display:none}.fc_wait:before{content:"";flex:none;width:16px;height:16px;border-radius:50%;border:2px solid oklch(1 0 0/.2);border-top-color:oklch(.8 .1 285);animation:fc_t 1s linear infinite}@keyframes fc_t{to{transform:rotate(1turn)}}'
    + '.fc_grid{display:grid;gap:14px}.fc_card{--h:250;display:flex;flex-direction:column;border-radius:30px;overflow:hidden;background:linear-gradient(165deg,oklch(.4 .085 var(--h)),oklch(.27 .055 var(--h)))}'
    + '.fc_pic{position:relative;overflow:hidden;aspect-ratio:16/8.4;background:oklch(.33 .05 var(--h))}.fc_pic img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}.fc_card form{display:flex;flex-direction:column;flex:1;padding:18px 22px 22px}'
    + '.fc_pic small{position:absolute;right:12px;bottom:10px;padding:3px 9px;border-radius:9px;background:oklch(.15 .01 270/.72);color:#fff;font-size:12.5px;line-height:1.35}'
    + '.fc_card h3{font:400 30px/1.36 "FP News",Georgia,serif;letter-spacing:-.018em}'
    + '.fc_card input{width:3em;max-width:100%;padding:0 2px;border-radius:0;background:none;border-bottom:2px solid oklch(1 0 0/.5);font:inherit;letter-spacing:inherit;color:#fff;caret-color:#fff;outline:0;vertical-align:baseline}.fc_card input::placeholder{color:oklch(1 0 0/.55);opacity:1}.fc_card input:focus{border-color:#fff}'
    + '.fc_card button{margin-top:auto;min-height:52px;border-radius:17px;background:oklch(.84 .085 var(--h));color:oklch(.2 .045 var(--h));font-weight:600;transform:translateY(0);transition:opacity .2s}.fc_card h3+button{margin-top:18px}.fc_card .fc_sp{flex:1;min-height:18px}.fc_ button:disabled{opacity:.55;cursor:default}'
    + '.fc_no{margin-top:12px!important;padding:0 2px;color:oklch(.88 .06 40);font-size:16px}'
    + '.fc_ask{position:sticky;bottom:0;padding:18px 16px max(16px,env(safe-area-inset-bottom));margin-top:-104px;background:linear-gradient(transparent,#0e0f11 45%);pointer-events:none}.fc_ask form{pointer-events:auto;max-width:680px;margin:0 auto;display:flex;align-items:center;min-height:56px;padding:0 7px 0 22px;border-radius:28px;background:oklch(.27 .012 270);box-shadow:0 0 0 1px oklch(1 0 0/.1)}'
    + '.fc_ask input{flex:1;min-width:0;text-overflow:ellipsis;height:54px;background:none;outline:0;font-size:17px}.fc_ask input::placeholder{color:oklch(.77 .012 80);opacity:1}.fc_ask form:focus-within{box-shadow:0 0 0 2px #8C85FF}.fc_ask button{flex:none;width:44px;height:44px;border-radius:50%;padding:0;display:grid;place-items:center;background:oklch(.46 .13 285);color:#fff}.fc_ask svg{width:20px;height:20px}'
    + '@media(max-width:359px){.fc_ h1{font-size:30px}.fc_ h2{font-size:17px}.fc_card h3{font-size:27px}.fc_hi i{width:56px;height:56px}}'
    + '@media(min-width:700px){.fc_in{padding:44px 32px 130px}.fc_grid{grid-template-columns:1fr 1fr;gap:20px}.fc_hi{gap:26px;padding-bottom:30px}.fc_hi i{width:88px;height:88px}.fc_ h1{font-size:52px}.fc_ h2{font-size:22px;padding-bottom:18px}.fc_card h3{font-size:34px}.fc_card form{padding:22px 30px 28px}}'
    + '@media(prefers-reduced-motion:reduce){.fc_,.fc_card button{transition:none}.fc_wait:before{animation-duration:4s}}';
  var UP = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 19V5M6 11l6-6 6 6"/></svg>';

  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function clean(v) { return String(v || '').replace(/\s+/g, ' ').trim().slice(0, MAX); }
  function sentence(card, words) { var n = 0; return card.says.map(function (p) { return typeof p === 'string' ? p : words[n++]; }).join(''); }
  // The blank is as wide as what stands in it, in every browser.
  var pen = null;
  function fit(input) {
    pen = pen || document.createElement('canvas').getContext('2d');
    if (!pen) return;
    var s = getComputedStyle(input);
    pen.font = s.fontStyle + ' ' + s.fontWeight + ' ' + s.fontSize + ' ' + s.fontFamily;
    var says = input.value || input.placeholder, tight = parseFloat(s.letterSpacing) || 0;
    input.style.width = Math.ceil(pen.measureText(says).width + tight * says.length + 8) + 'px';
  }

  function make(o) {
    if (!document.getElementById('fc-style')) { var st = el('style'); st.id = 'fc-style'; st.textContent = CSS; document.head.appendChild(st); }
    var root = el('main', 'fc_'), inner = el('div', 'fc_in'), hi = el('div', 'fc_hi'), h1 = el('h1'), wait = el('p', 'fc_wait'), grid = el('div', 'fc_grid'), inputs = [], busy = false;
    root.setAttribute('data-testid', 'first-cards');
    var face = el('i'); face.setAttribute('aria-hidden', 'true');
    if (W.AutoMoves) face.innerHTML = W.AutoMoves.drawing(o.figure || 'flame');
    h1.append(o.name ? 'Hello ' + o.name + ', ' : 'Hello, ', el('em', null, 'I\u2019m Auto'));
    hi.append(face, h1); wait.setAttribute('role', 'status');

    // One start at a time. What was typed stays until it has gone out.
    function send(text, card, button, form) {
      if (busy) return;
      busy = true;
      var was = button.innerHTML, old = form.querySelector('.fc_no');
      if (old) old.remove();
      button.disabled = true;
      if (card) button.textContent = 'Starting\u2026';
      return Promise.resolve().then(function () { return o.start(text, card); }).catch(function (e) {
        busy = false; button.disabled = false; button.innerHTML = was;
        var no = el('p', 'fc_no', (e && e.says) || 'Couldn\u2019t start'); no.setAttribute('role', 'alert');
        form.appendChild(no);
      });
    }

    function draw(card) {
      // A picture is loaded when its card comes near; its place is kept from the start.
      var a = el('article', 'fc_card'), pic = el('div', 'fc_pic'), img = el('img'), form = el('form'), h = el('h3'), go = el('button', null, card.go), mine = [];
      a.dataset.card = card.id; a.style.setProperty('--h', card.hue); form.noValidate = true; go.type = 'submit';
      img.alt = ''; img.loading = 'lazy'; img.decoding = 'async';
      img.addEventListener('error', function () { img.remove(); });      // its color stays
      img.src = (o.pictures || PICTURES) + card.id + '.jpg';
      pic.append(img); if (card.note) pic.appendChild(el('small', null, card.note));
      card.says.forEach(function (p) {
        if (typeof p === 'string') { h.append(p); return; }
        var i = el('input'); i.type = 'text'; i.placeholder = p[0]; i.maxLength = MAX; i.autocomplete = 'off'; i.spellcheck = false; i.enterKeyHint = 'go';
        i.setAttribute('aria-label', sentence(card, card.says.filter(Array.isArray).map(function (q) { return q === p ? '\u2026' : q[0]; })));
        i.addEventListener('input', function () { fit(i); });
        mine.push(i); inputs.push(i); h.append(i);
      });
      // A blank that is still empty is asked for by going to it.
      form.addEventListener('submit', function (e) {
        e.preventDefault();
        var empty = mine.filter(function (i) { return !clean(i.value); })[0];
        if (empty) { empty.focus(); return; }
        send('Your first ' + card.kind + ': ' + sentence(card, mine.map(function (i) { return clean(i.value); })), card.id, go, form);
      });
      form.append(h, el('div', 'fc_sp'), go); a.append(pic, form);
      return a;
    }

    var shown = o.cards ? o.cards.map(function (id) { return CARDS.filter(function (c) { return c.id === id; })[0]; }).filter(Boolean) : CARDS.filter(function (c) { return !c.later; });
    shown.forEach(function (c) { grid.appendChild(draw(c)); });

    var ask = el('div', 'fc_ask'), form = el('form'), box = el('input'), up = el('button');
    box.type = 'text'; box.placeholder = 'Ask for anything, big or small.'; box.setAttribute('aria-label', 'Ask for anything'); box.autocomplete = 'off'; box.enterKeyHint = 'send'; box.maxLength = 2000;
    up.type = 'submit'; up.innerHTML = UP; up.setAttribute('aria-label', 'Send');
    form.addEventListener('submit', function (e) { e.preventDefault(); var v = box.value.trim(); if (!v) { box.focus(); return; } send(v, '', up, form); });
    form.append(box, up); ask.appendChild(form);
    inner.append(hi, wait, el('h2', null, 'Let me show you what I can do'), grid); root.append(inner, ask);

    function sizes() { inputs.forEach(fit); }
    function update(n) { wait.hidden = !n.wait; if (wait.textContent !== (n.wait || '')) wait.textContent = n.wait || ''; }
    update(o); addEventListener('resize', sizes); setTimeout(sizes, 0);
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(sizes);
    return { el: root, update: update, face: function () { if (W.AutoMoves && !face.firstChild) face.innerHTML = W.AutoMoves.drawing(o.figure || 'flame'); },
      over: function () { removeEventListener('resize', sizes); root.classList.add('over_'); setTimeout(function () { root.remove(); }, 260); } };
  }

  W.FirstCards = { make: make, cards: CARDS, sentence: sentence };
  if (typeof module !== 'undefined' && module.exports) module.exports = W.FirstCards;
})(typeof window !== 'undefined' ? window : globalThis);
