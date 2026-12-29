/* What a new user finds in the overview's place on the front page: Auto, and cards with a blank to fill in.
 *
 *   var page = FirstCards.make({name, figure, href, cards, start, again, open, met});   page.hello, page.title, page.grid, page.update({says, busy, again, figure, href}), page.without(text)
 *     name    their first name, or ''
 *     hello   Auto introduces itself, and how it stands; its button calls met()     title, grid    the tasks. Whoever shows them puts each where it belongs
 *     figure  the id of Auto's figure (js/lib/auto-moves.js)      href    where a tap on it leads, or '': then it only moves
 *     cards   the ids to show, in this order; without it those that lead to a result today
 *     start   function (text, card) -> Promise: the sentence goes to Auto. A rejection may carry the reason in .says
 *     says    one short status, or ''; busy: something runs; again: a button to try it again, which calls again() -> Promise
 *     open    function (event): a tap on the figure, when it has an href
 *
 * It knows no server and keeps nothing: whoever shows it plays that side. A blank is only ever used as text. */
(function (W) {
  'use strict';
  // A card is a sentence with blanks: ['words', ['example'], 'words', ...]. kind: what Auto's instructions call the result.
  // note: the picture shows a place or people, and is no photo of them.
  var MADE = 'AI-generated image';
  var CARDS = [
    { id: 'trip', kind: 'app', hue: 35, note: MADE, says: ['Plan a trip to ', ['Lisbon']] },
    { id: 'food', kind: 'app', hue: 55, says: ['Discover a new ', ['ramen'], ' place in ', ['Kyoto']] },
    { id: 'party', kind: 'site', hue: 275, says: ['Invite people to ', ['a birthday party']] },
    { id: 'group', kind: 'site', hue: 240, says: ['Plan group travel to ', ['Chicago']] },
    { id: 'hike', kind: 'app', hue: 265, says: ['Plan a ', ['hike'], ' for ', ['Saturday']] },
    { id: 'shop', kind: 'app', hue: 38, says: ['Find the best ', ['headphones'], ' for my ', ['commute']] },
    // Not offered yet: there are no live flight data, and no app for photos.
    { id: 'flight', kind: 'app', hue: 300, says: ['Track my flight ', ['AN 204']], later: true },
    { id: 'photos', kind: 'site', hue: 70, note: MADE, says: ['Share photos with ', ['my family']], later: true },
  ];
  var MAX = 60, PICTURES = '/static/plugins/summary/page/pictures/';
  var CSS = '.fc_head,.fc_grid{color:oklch(.955 .013 80);font:400 17px/1.45 "FP Text",-apple-system,BlinkMacSystemFont,"Segoe UI",system-ui,sans-serif}.fc_head *,.fc_grid *{box-sizing:border-box}.fc_head p,.fc_grid h3,.fc_grid p{margin:0}'
    + '.fc_head button,.fc_grid button,.fc_grid input{font:inherit;color:inherit;border:0;margin:0;-webkit-tap-highlight-color:transparent}.fc_head button,.fc_grid button{cursor:pointer}.fc_head :is(a,button):focus-visible,.fc_grid button:focus-visible{outline:2px solid #8C85FF;outline-offset:3px}'
    + '.fc_head h2{margin:0!important;text-wrap:balance}.fc_line{white-space:nowrap}.fc_hello{display:flex;flex-direction:column;align-items:flex-start;gap:14px}.fc_head .fc_work{font-size:20px;line-height:1.4;text-wrap:balance}.fc_me{flex:none;display:block;width:148px;height:148px;margin:6px 0 10px -10px!important;padding:0;background:none;border-radius:50%}.fc_me svg{display:block;width:100%;height:100%;overflow:visible}'
    + '.fc_wait{display:flex;align-items:center;gap:10px;color:oklch(.8 .012 80)}.fc_wait[hidden],.fc_wait [hidden]{display:none}.fc_wait i{flex:none;width:16px;height:16px;border-radius:50%;border:2px solid oklch(1 0 0/.2);border-top-color:oklch(.8 .1 285);animation:fc_t 1s linear infinite}@keyframes fc_t{to{transform:rotate(1turn)}}'
    + '.fc_wait button{min-height:44px;padding:0 16px;border-radius:14px;background:oklch(1 0 0/.12);font-weight:600}'
    + '.way_+.fc_grid{margin-top:30px!important}.board_ .low>.ex{margin-bottom:16px}.card .in>.fc_grid,.card>.fc_grid{margin-top:16px}.fc_tiles{display:grid;grid-template-columns:1fr 1fr;gap:9px}.fc_card{--h:250;position:relative;display:flex;flex-direction:column;justify-content:flex-end;min-height:136px;border-radius:17px;overflow:hidden;background:oklch(.33 .05 var(--h));color:#fff;cursor:text}.fc_card:focus-within{box-shadow:0 0 0 2px #a9c0ff}'
    + '.fc_card[hidden]{display:none}.fc_card img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}.fc_card:after{content:"";position:absolute;inset:0;pointer-events:none;background:linear-gradient(rgba(8,10,24,.08),rgba(8,10,24,.38) 40%,rgba(8,10,24,.9))}.fc_card>:is(p,small,button){z-index:1}'
    + '.fc_card small{position:absolute;left:8px;top:8px;padding:2px 8px;border-radius:8px;background:rgba(10,10,20,.62);font-size:11.5px;line-height:1.4;white-space:nowrap}'
    + '.fc_card p.fc_says{position:relative;padding:9px 11px 11px;font:400 18px/1.32 "FP News",Georgia,serif;letter-spacing:-.012em;text-wrap:pretty}'
    + '.fc_card input{width:3em;max-width:100%;padding:0 1px;border-radius:0;background:none;border-bottom:1.5px solid rgba(255,255,255,.7);font:inherit;letter-spacing:inherit;color:#fff;caret-color:#fff;outline:0;vertical-align:baseline}.fc_card input::placeholder{color:rgba(255,255,255,.76);opacity:1}.fc_card input:focus{border-color:#fff}'
    + '.fc_card button{position:absolute;right:6px;top:6px;width:44px;height:44px;padding:0;border-radius:50%;display:grid;place-items:center;background:#fff;color:#14182c;opacity:0;transform:scale(.6);pointer-events:none;transition:opacity .2s,transform .2s}.fc_card.full_ button{opacity:1;transform:none;pointer-events:auto}.fc_card.full_ small{max-width:calc(100% - 62px);overflow:hidden;text-overflow:ellipsis}.fc_card.goes_ button{opacity:.55}.fc_card button svg{width:20px;height:20px}'
    + '.fc_card p.fc_no{position:relative;padding:0 11px 11px;color:oklch(.9 .07 40);font-size:14.5px;line-height:1.35}'
    + '@media(max-width:359px){.fc_card small{font-size:10px;left:6px}.fc_card p.fc_says{font-size:16.5px}.fc_me{width:104px;height:104px}}'
    + '@media(max-height:640px) and (max-width:899px){.fc_hello{display:block}.fc_me{float:right;width:64px;height:64px;margin:0 0 4px 8px!important}.fc_head .fc_work{margin-top:8px;font-size:18px}.fc_wait{margin-top:8px}}'
    + '@media(min-width:900px){.fc_tiles{gap:12px}.fc_card{min-height:clamp(120px,16.4vh,170px);border-radius:20px}.fc_card p.fc_says{padding:12px 15px 14px;font-size:clamp(19px,2.9vh,23px)}.fc_me{width:200px;height:200px}.fc_head .fc_work{font-size:22px}}'
    + '@media(prefers-reduced-motion:reduce){.fc_card button{transition:none}.fc_wait i{animation-duration:4s}}';
  // What Auto does by itself when nobody has touched it: [after so many seconds, move].
  var IDLE = [[45, 'finished'], [65, 'research'], [85, 'project'], [105, 'clear']];
  var UP = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 19V5M6 11l6-6 6 6"/></svg>';

  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function clean(v) { return String(v || '').replace(/\s+/g, ' ').trim().slice(0, MAX); }
  function sentence(card, words) { var n = 0; return card.says.map(function (p) { return typeof p === 'string' ? p : words[n++]; }).join(''); }
  // The blank is as wide as what stands in it, in every browser. An example that is wider than its card gets smaller, and isn't cut.
  var pen = null;
  function fit(input) {
    pen = pen || document.createElement('canvas').getContext('2d');
    if (!pen) return;
    input.style.fontSize = '';
    var s = getComputedStyle(input), says = input.value || input.placeholder, size = parseFloat(s.fontSize), room = input.parentNode.clientWidth;
    pen.font = s.fontStyle + ' ' + s.fontWeight + ' ' + s.fontSize + ' ' + s.fontFamily;
    if (room) { var p = getComputedStyle(input.parentNode); room -= parseFloat(p.paddingLeft) + parseFloat(p.paddingRight); }
    var wide = pen.measureText(says).width + (parseFloat(s.letterSpacing) || 0) * says.length + 8;
    if (!input.value && room > 0 && wide > room) { input.style.fontSize = Math.floor(size * (room - 8) / (wide - 8) * 10) / 10 + 'px'; wide = room; }
    input.style.width = Math.ceil(wide) + 'px';
  }

  function make(o) {
    if (!document.getElementById('fc-style')) { var st = el('style'); st.id = 'fc-style'; st.textContent = CSS; document.head.appendChild(st); }
    var hello = el('div', 'fc_head fc_hello'), title = el('div', 'fc_head'), wait = el('p', 'fc_wait'), turn = el('i'), says = el('span'), retry = el('button', null, 'Try again'), grid = el('div', 'fc_grid'), inputs = [], busy = false;
    var me = null, figure = null, href = null, touched = false;
    hello.setAttribute('data-testid', 'first-hello'); title.setAttribute('data-testid', 'first-cards'); wait.setAttribute('role', 'status'); turn.setAttribute('aria-hidden', 'true'); retry.type = 'button';
    retry.addEventListener('click', function (e) { e.stopPropagation(); retry.disabled = true; Promise.resolve(o.again()).then(function () { retry.disabled = false; }, function () { retry.disabled = false; }); });
    function svg() { return me && me.querySelector('svg'); }
    function move(key) { if (W.AutoMoves && svg() && me.offsetWidth) W.AutoMoves.play(svg(), key); }
    // The figure: a link to Auto once it is there, before that a button that only moves.
    function face(id, to) {
      if (me && id === figure && to === href && svg()) return;
      var n = el(to ? 'a' : 'button', 'fc_me'); if (to) n.href = to; else n.type = 'button';
      n.setAttribute('aria-label', 'Auto'); if (W.AutoMoves) n.innerHTML = W.AutoMoves.drawing(id || 'flame');
      n.addEventListener('click', function (e) { e.stopPropagation(); touched = true; if (to && o.open) o.open(e); else if (!to) move('finished'); });
      if (me) me.replaceWith(n); else hello.prepend(n);
      me = n; figure = id; href = to;
    }
    IDLE.forEach(function (x) { setTimeout(function () { if (!touched && hello.isConnected && !document.hidden && !busy && !grid.contains(document.activeElement)) move(x[1]); }, x[0] * 1000); });

    // One start at a time. What was typed stays until it has gone out.
    function send(card, form, mine) {
      if (busy) return;
      busy = true;
      var old = form.querySelector('.fc_no'); if (old) old.remove();
      form.classList.add('goes_');
      var words = mine.map(function (i) { return clean(i.value); });
      return Promise.resolve().then(function () { return o.start('Your first ' + card.kind + ': ' + sentence(card, words), card.id); }).then(function () {
        mine.forEach(function (i) { i.value = ''; fit(i); }); form.classList.remove('full_');
        if (form.contains(document.activeElement)) document.activeElement.blur();          // what they sent stands in the page now, and may show
      }, function (e) {
        var no = el('p', 'fc_no', (e && e.says) || 'Couldn\u2019t send'); no.setAttribute('role', 'alert'); form.appendChild(no);
      }).then(function () { busy = false; form.classList.remove('goes_'); });
    }

    function draw(card) {
      // A picture is loaded when its card comes near; its place is kept from the start.
      var a = el('form', 'fc_card'), img = el('img'), h = el('p', 'fc_says'), go = el('button'), mine = [];
      a.dataset.card = card.id; a.style.setProperty('--h', card.hue); a.noValidate = true; go.type = 'submit'; go.innerHTML = UP;
      img.alt = ''; img.loading = 'lazy'; img.decoding = 'async';
      img.addEventListener('error', function () { img.remove(); });      // its color stays
      img.src = (o.pictures || PICTURES) + card.id + '.jpg';
      a.append(img); if (card.note) a.appendChild(el('small', null, card.note));
      function full() { var all = mine.every(function (i) { return clean(i.value); }); a.classList.toggle('full_', all); go.tabIndex = all ? 0 : -1; }
      card.says.forEach(function (p) {
        if (typeof p === 'string') { h.append(p); return; }
        var i = el('input'); i.type = 'text'; i.placeholder = p[0]; i.maxLength = MAX; i.autocomplete = 'off'; i.spellcheck = false; i.enterKeyHint = 'go';
        i.setAttribute('aria-label', sentence(card, card.says.filter(Array.isArray).map(function (q) { return q === p ? '\u2026' : q[0]; })));
        i.addEventListener('input', function () { fit(i); full(); });
        mine.push(i); inputs.push(i); h.append(i);
      });
      go.setAttribute('aria-label', 'Send to Auto'); full();
      // A blank that is still empty is asked for by going to it; so is a tap beside the words.
      function next() { return mine.filter(function (i) { return !clean(i.value); })[0]; }
      a.addEventListener('click', function (e) { e.stopPropagation(); if (e.target.tagName !== 'INPUT' && !e.target.closest('button')) (next() || mine[0]).focus(); });
      a.addEventListener('submit', function (e) { e.preventDefault(); var empty = next(); if (empty) empty.focus(); else send(card, a, mine); });
      a.append(h, go);
      return a;
    }

    var shown = o.cards ? o.cards.map(function (id) { return CARDS.filter(function (c) { return c.id === id; })[0]; }).filter(Boolean) : CARDS.filter(function (c) { return !c.later; });
    var tiles = el('div', 'fc_tiles');
    grid.append(tiles);
    shown.forEach(function (c) { tiles.appendChild(draw(c)); });

    wait.append(turn, says, retry); var h2 = el('h2', 'q'), onward = el('button', 'opt go', 'Create something');
    h2.append(o.name ? 'Hello, ' + o.name + '. ' : 'Hello. ', el('span', 'fc_line', 'I\u2019m Auto.')); onward.type = 'button';
    onward.addEventListener('click', function (e) { e.stopPropagation(); if (o.met) o.met(); });
    hello.append(h2, el('p', 'fc_work', 'I work for you. Let\u2019s make something together.'), wait);
    var t2 = el('h2', 'q'); t2.append(el('span', 'fc_line', 'Don\u2019t just search.'), ' ', el('span', 'fc_line', 'Create.')); title.append(t2);
    // The page around it goes by arrow keys too; a blank keeps its own. A swipe that begins on a blank is the page's.
    grid.addEventListener('keydown', function (e) { if (e.target.tagName === 'INPUT') e.stopPropagation(); });

    // The card whose sentence is under way is not offered beside it; the rest stay two by two.
    function without(text) {
      var t = String(text || '').replace(/^Your first [a-z]+: /, ''), all = [].slice.call(tiles.children);
      var used = shown.filter(function (c) { return t.indexOf(c.says[0]) === 0; }).sort(function (a, b) { return b.says[0].length - a.says[0].length; })[0];
      all.forEach(function (c) { c.hidden = !!used && c.dataset.card === used.id; });
      if (used) all.filter(function (c) { return !c.hidden; }).slice(-1)[0].hidden = true;
    }
    function sizes() { inputs.forEach(fit); }
    function update(n) {
      face(n.figure || '', n.href || '');
      wait.hidden = !n.says; turn.hidden = !n.busy; retry.hidden = !n.again;
      if (says.textContent !== (n.says || '')) says.textContent = n.says || '';
    }
    update(o); addEventListener('resize', sizes); setTimeout(sizes, 0);
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(sizes);
    return { hello: hello, next: onward, title: title, grid: grid, update: update, sizes: sizes, without: without, busy: function () { return busy || grid.contains(document.activeElement) && document.activeElement.tagName === 'INPUT'; } };
  }

  W.FirstCards = { make: make, cards: CARDS, sentence: sentence };
  if (typeof module !== 'undefined' && module.exports) module.exports = W.FirstCards;
})(typeof window !== 'undefined' ? window : globalThis);
