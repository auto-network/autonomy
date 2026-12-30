/* A document, opened from a card: text only, one sentence at a time.
 *
 *   DocumentView.open({note, from})   from = the element it grows out of
 *   DocumentView.link(href, options, onward)   an address: true when it is a note's, which opens here, or calls onward when it can't
 *
 * Every link to a note on the front page opens it here (follow, below); its own page, with comments and versions, is one
 * quiet link under the text.
 *
 * Tap a sentence, say what you think, and the session that answers for the
 * document replies with one line and, when the text should change, new wording
 * that is written into the page. Keep it, put it back, or undo it later.
 * Accepted design edf270d0; decision graph://850376e9-3f5.
 *
 * Reading starts nobody. At the first tap somebody answers for it: who already
 * does, or a session started now (POST …/attend); what is said meanwhile waits.
 *
 * Server: GET /api/summary/document/<note>, POST …/attend, …/say, …/decide and …/undo, and
 * POST /api/graph/suggestion/<id>/keep or put-back for wording that came
 * another way than this conversation.
 * The text box is the page's own, with its microphone (SUMMARY_VIEW.editor).
 */
(function () {
  'use strict';
  /* Said on their own these work the page, as tapping does; anything longer is a remark. */
  var ON = /^(?:(?:yes|yeah|ok|okay|good|great|perfect|nice|i like it|i love it)\s+)*(?:keep (?:it|that|this)|proceed|continue|go on|move on|next(?: one| line| sentence)?|(?:go|move) (?:on )?to the next(?: one| line| sentence)?)(?: please)?$/, BACK = /^(?:no\s+)?(?:put it back|undo(?: it| that)?)(?: please)?$/;
  var WORD_MS = 55, QUIET_MS = 45000, ANEW_MS = 120000, EASE = 'cubic-bezier(.22,.9,.28,1)', TOP = 72;
  var calm = window.matchMedia && matchMedia('(prefers-reduced-motion:reduce)').matches;
  var CSS = [
    '.dv{position:fixed;inset:0;z-index:60;background:var(--sheet);color:var(--ink);visibility:hidden;clip-path:inset(var(--t) var(--r) var(--b) var(--l) round 18px);transition:clip-path .42s cubic-bezier(.2,.85,.25,1),visibility 0s .42s;outline:none}',
    '.dv.open{visibility:visible;clip-path:inset(0 0 0 0 round 0);transition:clip-path .42s cubic-bezier(.2,.85,.25,1)}',
    '.dv-scroll{position:absolute;inset:0;overflow-y:auto;overscroll-behavior:contain;-webkit-overflow-scrolling:touch;-webkit-mask:linear-gradient(transparent,#000 calc(env(safe-area-inset-top) + 34px));mask:linear-gradient(transparent,#000 calc(env(safe-area-inset-top) + 34px))}',
    '.dv-text{max-width:660px;margin:0 auto;padding:calc(48px + env(safe-area-inset-top)) 24px max(150px,calc(var(--dvb,0px) + 64px));-webkit-user-select:none;user-select:none;-webkit-touch-callout:none;font-size:19px;line-height:1.52;opacity:0;transition:opacity .22s .1s}',
    '.dv.open .dv-text{opacity:1}.dv-text.room{padding-bottom:75vh}',
    '#sv .dv-b{position:relative;margin-bottom:20px;transition:opacity .25s}#sv .dv-b.heading{font-family:var(--news);font-weight:calc(var(--nw,400) + var(--wt,0));letter-spacing:var(--nt,-.02em);line-height:1.12;text-wrap:balance;font-size:24px;margin:30px 0 14px}',
    '#sv .dv-b.heading.first{font-size:33px;margin:0 0 22px}#sv .dv-b.item{padding-left:calc(30px + 22px*var(--deep,0))}',
    '.dv-n{position:absolute;left:calc(22px*var(--deep,0));top:0;color:var(--tint);font-weight:600;font-variant-numeric:tabular-nums;transition:opacity .25s}',
    '#sv .dv-b.quote{padding-left:18px;box-shadow:inset 3px 0 0 var(--rule)}#sv .dv-b.code,#sv .dv-b.table,#sv .dv-b.other{white-space:pre;overflow-x:auto;font:14px/1.5 ui-monospace,Menlo,monospace;color:var(--sub)}#sv .dv-b.dv-tab{white-space:normal;font:inherit;font-size:16px;line-height:1.4;color:var(--ink)}.dv-tab table{border-collapse:collapse;min-width:100%}.dv-tab th,.dv-tab td{text-align:left;vertical-align:top;padding:9px 18px 9px 0;border-bottom:1px solid var(--rule);min-width:72px}.dv-tab th{font-weight:600;color:var(--sub);font-size:14px}.dv-fit table{width:100%}.dv-tab.dv-fit th,.dv-tab.dv-fit td{min-width:0;padding-right:12px;overflow-wrap:anywhere}.dv-tab.dv-fit th:last-child,.dv-tab.dv-fit td:last-child{padding-right:0}#sv .dv-b.dv-pic{white-space:normal;overflow:visible;font:inherit;color:var(--ink)}.dv-pic img{display:block;max-width:100%;border-radius:12px;cursor:pointer}.dv-pic figure{margin:0}#sv .dv-pic figcaption{font-size:15px;line-height:1.4;color:var(--sub);margin-top:8px}.dv-pic figcaption b{display:block;color:var(--ink);font-weight:600}.dv-gal{display:flex;gap:12px;overflow-x:auto;overscroll-behavior-x:contain;scroll-snap-type:x mandatory;margin:0 -24px;padding:0 24px;scroll-padding:0 24px;touch-action:pan-x pan-y}.dv-gal figure{flex:0 0 76%;scroll-snap-align:start}.dv-gal img{width:100%;height:min(440px,58vh);object-fit:contain;background:#000}#sv .dv-design{display:flex;gap:14px;align-items:center;width:100%;padding:10px;text-align:left;border:1px solid var(--rule);border-radius:14px;font:inherit;color:var(--ink)}.dv-design img{height:96px;border-radius:8px}.dv-design small{display:block;font-size:15px;color:var(--sub)}.dv-full{position:absolute;inset:0;z-index:9;background:#000;display:flex;align-items:center;justify-content:center}.dv-full img{max-width:100%;max-height:100%;object-fit:contain}.dv-full iframe{width:100%;height:100%;border:0;background:#fff}#sv .dv-full .dv-x{position:absolute;right:8px;top:calc(8px + env(safe-area-inset-top));width:44px;height:44px;border-radius:50%;background:rgb(0 0 0/.6);color:#fff}.dv-s w.dv-to{text-decoration:underline;text-decoration-color:var(--tint);text-decoration-thickness:1.5px;text-underline-offset:4px}#sv .dv-b.ruled{height:1px;background:var(--rule);margin:30px 0}',
    '.dv-b:before{content:"";position:absolute;left:-14px;top:6px;bottom:6px;width:3px;border-radius:3px;background:var(--good);transform:scaleY(0);transform-origin:top;transition:transform .45s cubic-bezier(.22,.9,.28,1)}.dv-b.kept:before{transform:none}',
    '.dv-s{cursor:pointer;border-radius:6px;padding:3px 0;-webkit-box-decoration-break:clone;box-decoration-break:clone;transition:opacity .25s,background-color .25s,box-shadow .25s}',
    '.dv-s w{display:inline-block;transition:opacity .28s,color .5s}.dv-s w b{font-weight:680}.dv-s w i{font-style:italic}.dv-s w code{font:.88em ui-monospace,Menlo,monospace}',
    '.dv-was{display:block;cursor:pointer;margin-bottom:4px;font-size:16px;line-height:1.45;color:var(--sub);text-decoration-color:var(--mute);text-decoration-thickness:1.5px;transition:opacity .25s}.picked .dv-was{opacity:.36}.picked .dv-was:has(+ .dv-s.sel){opacity:1}',
    '.dv-s w.brk{display:block;height:.55em}',
    '.dv-s w.del{text-decoration:line-through;text-decoration-color:var(--sub);text-decoration-thickness:1.5px}.dv-s w.del.off{opacity:.34}.dv-s w.add{color:var(--tint);opacity:0}.dv-s w.add.on{opacity:1}',
    '.picked .dv-s,.picked .dv-n,.picked .dv-b.whole{opacity:.36}.picked .dv-s.sel{opacity:1;--pk:oklch(calc(var(--p,0) + var(--q,1)*.36) .055 var(--h));background:var(--pk);box-shadow:4px 0 0 var(--pk),-4px 0 0 var(--pk)}',
    '.picked .dv-s.sel.keep{--pk:oklch(calc(var(--p,0) + var(--q,1)*.42) .09 152)}',
    '.dv-bar{position:absolute;left:0;right:0;bottom:0;z-index:2;padding:34px 16px calc(14px + env(safe-area-inset-bottom));background:linear-gradient(transparent,var(--sheet) 34px);transition:opacity .2s,transform .3s}',
    '.dv-all{max-width:628px;margin:0 auto 10px;padding:12px 10px 12px 18px;border-radius:24px;background:var(--raise);display:flow-root}.dv-all .dv-line{padding:4px 0}.dv-all .dv-mode{padding:4px 0}.dv-all .dv-link{padding:0!important}.dv-all.hint{background:none;padding:0 8px 0;color:var(--sub);font-size:16px}',
    '.dv-any{flex:1;min-width:0}#sv .dv-any .ed,#sv .dv-any .dv-ed{background:var(--raise)}#sv .dv-any .ed:not(.row_) .tx,#sv .dv-any .dv-tx{padding-left:18px}#sv .dv-any .ed:not(.has):not(.with):not(.talking):not(:focus-within) .pic,#sv .dv-any .ed:not(.has):not(.with):not(.talking):not(:focus-within) .send,#sv .dv-any .row_:not(.has):not(.with):not(.talking):not(:focus-within) .keys{display:none}#sv .dv-any .row_:not(.has):not(.with):not(.talking):not(:focus-within) .name_{padding-left:18px}.dv-bar:has(.dv-any .has,.dv-any .with,.dv-any .talking) .dv-all.hint{display:none!important}',
    '.dv-row:has(.dv-any .has,.dv-any .with,.dv-any .talking,.dv-any :focus){flex-wrap:wrap}.dv-row:has(.dv-any .has,.dv-any .with,.dv-any .talking,.dv-any :focus) .dv-any{flex-basis:100%}.dv-row:has(.dv-any .has,.dv-any .with) .dv-done{order:-1;margin-left:auto}.dv-row:has(.dv-any :focus) .dv-done,.dv-row:has(.talking) .dv-done{display:none}',
    '.dv-bar>.dv-row{max-width:628px;margin:0 auto;display:flex;align-items:flex-end;gap:12px;color:var(--sub);line-height:1.3}.dv-bar.away{opacity:0;transform:translateY(16px);pointer-events:none}',
    '#sv .dv-page{display:inline-flex;align-items:center;min-height:44px;margin-top:18px;font-size:15px;color:var(--sub);text-decoration:underline;text-decoration-color:var(--rule);text-underline-offset:4px;transition:opacity .25s}.picked .dv-page,.picked .dv-state{opacity:.36}',
    '.dv-state{margin-left:18px;font-size:15px;color:var(--sub);transition:opacity .25s}',
    '#sv .dv-done{flex:none;min-height:48px;padding:0 24px;border-radius:50px;font-weight:600;background:var(--ink);color:var(--sheet)}',
    '.dv-tray{position:absolute;left:0;right:0;bottom:0;z-index:3;padding:0 8px calc(8px + env(safe-area-inset-bottom));transform:translateY(110%);touch-action:none;will-change:transform}',
    '.dv-tray>div{max-width:560px;margin:0 auto;background:var(--raise);border-radius:28px;padding:8px 12px 12px;box-shadow:0 -10px 40px rgb(0 0 0/.35),inset 0 1px 0 var(--rule)}',
    '.dv-grab{height:14px;display:grid;place-items:center}.dv-grab:after{content:"";width:38px;height:5px;border-radius:5px;background:var(--mute)}',
    '.dv-head{display:flex;align-items:center;min-height:44px;margin:-6px -4px 0 0;padding-left:10px;font-size:15px;color:var(--sub)}.dv-head>span{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}#sv .dv-more{min-height:44px;padding:0 10px;font-size:15px;font-weight:550;white-space:nowrap;color:var(--ink);text-decoration:underline;text-decoration-color:var(--tint);text-decoration-thickness:1.5px;text-underline-offset:5px}#sv .dv-x{flex:none;width:44px;height:44px;display:grid;place-items:center}.dv-x svg{width:28px;height:28px;padding:8px;border-radius:28px;background:var(--rule);stroke:currentColor;stroke-width:2;stroke-linecap:round}',
    '#sv .dv-v{flex:none;width:44px;height:44px;display:grid;place-items:center;color:var(--sub)}.dv-v svg{width:22px;height:22px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}.dv-v[aria-pressed=true] .n,.dv-v[aria-pressed=false] .y{display:none}#sv .dv-v.on{color:var(--tint)}.dv-ends{float:right;display:flex;margin:-4px 0 0 10px}#sv .dv-ends .dv-x{margin:0}',
    '.dv-refs{display:flex;flex-wrap:wrap;gap:0 20px;padding:0 10px}#sv .dv-ref{display:inline-flex;align-items:center;min-height:44px;max-width:100%;color:var(--ink);font-weight:550;text-decoration:underline;text-decoration-color:var(--tint);text-decoration-thickness:1.5px;text-underline-offset:5px;overflow-wrap:anywhere}#sv .dv-tab .dv-ref{min-height:0;color:inherit;font-weight:inherit;display:inline}',
    '.dv-line{padding:6px 10px 10px}.dv-line p{font-size:18px;line-height:1.32;font-weight:550;text-wrap:pretty}.dv-line p+p{margin-top:4px;font-size:15px;font-weight:400;color:var(--sub)}.dv-line:empty{display:none}',
    '.dv-mode{display:flex;align-items:center;gap:9px;padding:4px 10px 8px;font-size:15px;color:var(--sub);min-height:30px}.dv-mode:empty{display:none}.dv-mode.wait:before{content:"";flex:none;width:14px;height:14px;border-radius:14px;border:2px solid var(--mute);border-top-color:var(--tint);animation:dvturn 1.1s linear infinite}@keyframes dvturn{to{transform:rotate(360deg)}}',
    '.dv-fold{display:grid;grid-template-rows:0fr;transition:grid-template-rows .34s cubic-bezier(.22,.9,.28,1)}.dv-fold.on{grid-template-rows:1fr}.dv-fold>div{overflow:hidden;min-height:0;visibility:hidden;transition:visibility 0s .3s}.dv-fold.on>div{visibility:visible;transition:none}.dv-two{display:grid;grid-template-columns:1fr 1fr;gap:9px;padding-top:8px}',
    '#sv .dv-opt{min-height:52px;border-radius:15px;padding:8px 14px;font-weight:600;background:oklch(calc(var(--p,0) + var(--q,1)*.46) .05 var(--h));transition:transform .1s}#sv .dv-opt.go{background:var(--ink);color:var(--sheet)}#sv .dv-opt:active{transform:scale(.975)}',
    '#sv .dv-link{min-height:44px;padding:0 10px;font-weight:550;text-decoration:underline;text-decoration-color:var(--tint);text-decoration-thickness:1.5px;text-underline-offset:5px}',
    '#sv .dv-tray .ed{background:var(--sheet)}#sv .dv-tray .tx{touch-action:pan-y}',
    '.dv-ed{display:flex;align-items:flex-end;border-radius:24px;background:var(--sheet)}#sv .dv-tx{flex:1;min-width:0;min-height:48px;max-height:128px;overflow-y:auto;padding:12px 0 12px 18px;font-size:17px;line-height:24px;outline:none;white-space:pre-wrap;overflow-wrap:anywhere;-webkit-user-select:text;user-select:text;touch-action:pan-y}.dv-tx:empty:before{content:attr(data-hint);color:var(--sub);pointer-events:none}',
    '#sv .dv-send{flex:none;width:52px;height:48px;display:grid;place-items:center}.dv-send svg{width:36px;height:36px;padding:9px;border-radius:36px;background:var(--mute);fill:none;stroke:var(--sheet);stroke-width:2.4;stroke-linecap:round;stroke-linejoin:round;transition:background .15s}.dv-ed.has .dv-send svg{background:var(--ink)}',
    '.dv-toast{position:absolute;z-index:4;left:50%;bottom:calc(84px + env(safe-area-inset-bottom));transform:translate(-50%,16px);opacity:0;visibility:hidden;transition:opacity .22s,transform .22s,visibility 0s .22s;background:var(--ink);color:var(--sheet);border-radius:14px;display:flex;align-items:center;padding:0 16px;min-height:48px;width:max-content;max-width:calc(100% - 32px);font-weight:550}.dv-toast span{padding:11px 0}.dv-toast.on{opacity:1;visibility:visible;transform:translate(-50%,0);transition:opacity .22s,transform .22s}#sv .dv-toast button{min-height:48px;margin-right:-8px;padding:0 10px;font-weight:650;text-decoration:underline;text-underline-offset:3px}',
    '.dv-text.still .dv-s,.dv-text.still .dv-n,.dv-text.still .dv-b,.dv-text.still .dv-b:before{transition:none}',
    '.dv-s.aimed w{opacity:.42}.dv-s.aimed w.meant_{opacity:1}',
    '@media(prefers-reduced-motion:reduce){.dv,.dv *{transition-duration:.01ms!important}}',
  ].join('\n');

  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function add(p) { for (var i = 1; i < arguments.length; i++) if (arguments[i]) p.appendChild(arguments[i]); return p; }
  function buzz() { try { if (navigator.vibrate) navigator.vibrate(6); } catch (e) { /* not on this phone */ } }

  /* ---- words: a sentence is a list of words, each made of its styled pieces ---- */
  function wordsOf(spans) {
    var out = [], open = false;
    (spans || []).forEach(function (s) {
      if (s.br) { out.push([{ t: '', br: true }]); open = false; return; }
      s.t.split(/(\s+)/).forEach(function (t) {
        if (!t) return;
        if (/^\s+$/.test(t)) { open = false; return; }
        if (!open) { out.push([]); open = true; }
        out[out.length - 1].push({ t: t, b: !!s.b, i: !!s.i, c: !!s.c, h: s.h || '' });
      });
    });
    return out;
  }
  function keyOf(w) { return w[0].br ? '\n' : w.map(function (x) { return x.t + (x.b ? '\u0001' : '') + (x.i ? '\u0002' : '') + (x.c ? '\u0003' : ''); }).join(''); }
  function drawWord(w, cls) {
    var e = el('w', (cls || '') + (w[0].br ? ' brk' : '') + (w.some(function (x) { return x.h; }) ? ' dv-to' : ''));
    var link = w.filter(function (x) { return x.h; })[0]; if (link) e.dataset.h = link.h;
    w.forEach(function (x) { var n = document.createTextNode(x.t); ['c', 'i', 'b'].forEach(function (k) { if (x[k]) { var o = el({ b: 'b', i: 'i', c: 'code' }[k]); o.appendChild(n); n = o; } }); e.appendChild(n); });
    return e;
  }
  /* What changed, phrase by phrase: a couple of words that happen to match inside a rewrite are part of it. */
  function diff(a, b) {
    var ka = a.map(keyOf), kb = b.map(keyOf), L = [], i, j, o = [], out = [], gone = [], came = [];
    for (i = a.length; i >= 0; i--) { L[i] = []; for (j = b.length; j >= 0; j--) L[i][j] = i === a.length || j === b.length ? 0 : ka[i] === kb[j] ? 1 + L[i + 1][j + 1] : Math.max(L[i + 1][j], L[i][j + 1]); }
    i = j = 0;
    while (i < a.length || j < b.length) {
      if (i < a.length && j < b.length && ka[i] === kb[j]) { o.push({ k: '=', w: b[j] }); i++; j++; }
      else if (i < a.length && (j >= b.length || L[i + 1][j] >= L[i][j + 1])) o.push({ k: '-', w: a[i++] });
      else o.push({ k: '+', w: b[j++] });
    }
    for (i = 0; i < o.length;) {
      if (o[i].k !== '=') { i++; continue; }
      for (j = i; j < o.length && o[j].k === '=';) j++;
      if (j - i < 3 && i > 0 && j < o.length) {
        var few = o.slice(i, j);
        [].splice.apply(o, [i, j - i].concat(few.map(function (x) { return { k: '-', w: x.w }; }), few.map(function (x) { return { k: '+', w: x.w }; })));
        i += 2 * few.length;
      } else i = j;
    }
    o.forEach(function (x) { if (x.k === '-') gone.push(x); else if (x.k === '+') came.push(x); else { out = out.concat(gone, came, [x]); gone = []; came = []; } });
    return out.concat(gone, came);
  }

  var view = null;
  function open(opts) { if (view) view.close(true); view = new View(opts || {}); return view; }

  function View(opts) {
    var self = this, note = opts.note, from = opts.from, host = document.getElementById('sv') || document.body;
    var doc = null, units = [], sel = null, sents = [], showOld = false, writing = null, closed = false, touched = false, kept = 0;
    if (!document.getElementById('dv-css')) { var st = el('style'); st.id = 'dv-css'; st.textContent = CSS; document.head.appendChild(st); }

    var root = el('div', 'dv'); root.tabIndex = -1; root.setAttribute('role', 'dialog'); root.setAttribute('aria-modal', 'true');
    var scroll = el('div', 'dv-scroll'), text = el('div', 'dv-text'), bar = el('div', 'dv-bar'), allAt = el('div', 'dv-all hint'), any = el('div', 'dv-any'), done = el('button', 'dv-done', 'Done');
    var tray = el('div', 'dv-tray'), head = el('div', 'dv-head'), whom = el('span'), more = el('button', 'dv-more'), shut = el('button', 'dv-x'), now = el('div', 'dv-fold'), old = el('button', 'dv-link'), line = el('div', 'dv-line'), links = el('div', 'dv-refs'), mode = el('div', 'dv-mode'), other = el('button', 'dv-link', 'Get somebody to answer here'), boxAt = el('div');
    var choose = el('div', 'dv-fold'), back = el('button', 'dv-opt', 'Put it back'), keep = el('button', 'dv-opt go', 'Keep it'), toast = el('div', 'dv-toast');
    line.setAttribute('role', 'status'); mode.setAttribute('role', 'status'); tray.inert = true;
    add(scroll, text); add(bar, allAt, add(el('div', 'dv-row'), any, done)); add(now, add(el('div'), old)); add(choose, add(el('div'), add(el('div', 'dv-two'), back, keep)));
    shut.setAttribute('aria-label', 'Let go of this passage'); shut.innerHTML = '<svg viewBox="0 0 12 12" aria-hidden="true"><path d="M1 1l10 10M11 1L1 11"/></svg>';
    add(tray, add(el('div'), el('div', 'dv-grab'), add(head, whom, more, voiceSign(), shut), links, now, line, mode, other, boxAt, choose)); add(toast, el('span'), el('button'));
    add(root, scroll, bar, tray, toast); host.appendChild(root);

    /* ---- the server ---- */
    function call(path, body, org) {
      var h = { 'Content-Type': 'application/json' }; if (org) h['X-Graph-Org'] = org;
      return fetch(path, { method: body ? 'POST' : 'GET', credentials: 'same-origin', headers: h, body: body ? JSON.stringify(body) : undefined }).then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (d) { if (!r.ok) { var e = new Error(d.error || 'HTTP ' + r.status); e.status = r.status; e.said = r.status === 503 ? d.error : ''; e.reason = d.reason || d.status; throw e; } return d; });
      });
    }
    /* the organization it lies in goes with everything after that; one the page doesn't show is the server's to find */
    function at_() { var V = window.SUMMARY_VIEW; return doc && doc.org && V && V.state().orgs.some(function (o) { return o.id === doc.org; }) ? doc.org : ''; }
    function load() { var o = at_(); return call('/api/summary/document/' + encodeURIComponent(note) + (o ? '?org=' + encodeURIComponent(o) : '')); }
    /* epoch: moves on with everything the person decides; an answer asked for before that is about the past */
    var loading = false, again = false, epoch = 0;
    function refresh() {
      if (closed) return; if (loading) { again = true; return; } loading = true; var asked = epoch;
      load().then(function (d) { if (asked === epoch) arrived(d); else again = true; }, function () { /* keep what is shown; asked for again below */ }).then(function () { loading = false; if (again) { again = false; refresh(); } });
    }
    /* A reply is announced by the dashboard's event stream; asking now and then covers a missed one. */
    var es = null, tick = 0, beat = setInterval(function () { tick++; if (!document.hidden && (sents.some(function (m) { return !m.reply; }) ? tick % 2 === 0 : tick % (doc && doc.writer && doc.writer.starting ? 3 : 15) === 0)) refresh(); if (speaks() && (listens() || document.hidden)) hush(); if (doc && sel && about(sel) && !about(sel).reply) talk(); }, 1000);
    try { es = new EventSource('/api/events'); es.addEventListener('setting.changed', function (ev) { try { if (/^session\.message|^document\.review$/.test(JSON.parse(ev.data).set_id)) refresh(); } catch (e) { /* not ours */ } }); } catch (e) { /* the clock covers it */ }

    /* ---- drawing ---- */
    var state = null;
    function waitingAt(s) { return doc.suggestions.filter(function (g) { return g.state === 'waiting' && g.at != null && g.at <= s.start && s.end <= g.end; })[0] || null; }
    function render() {
      var y = scroll.scrollTop, keepSel = sel, moved = sel && sel.version !== doc.version; text.classList.add('still'); text.textContent = ''; units = [];
      doc.blocks.forEach(function (b, n) {
        var whole = ['code', 'table', 'other', 'rule'].indexOf(b.kind) >= 0, p = el('div', 'dv-b ' + (b.kind === 'rule' ? 'ruled' : b.kind) + (n === 0 ? ' first' : '') + (whole ? ' whole' : ''));
        if (b.kind === 'heading') { p.setAttribute('role', 'heading'); p.setAttribute('aria-level', b.level); }
        if (b.kind === 'item') { p.style.setProperty('--deep', b.level); add(p, el('span', 'dv-n', /^\d/.test(b.marker) ? parseInt(b.marker, 10) : '\u2022')); }
        if (b.kind === 'rule') { text.appendChild(p); return; }
        if (whole) { asItIs(p, b); text.appendChild(p); return; }
        var last = null;
        b.sentences.forEach(function (s, i) {
          var g = waitingAt(s); if (g && last && last.sug === g) { last.end = Math.max(last.end, s.end); return; }
          var e = el('span', 'dv-s'); if (last) p.appendChild(document.createTextNode(' '));
          if (g && !g.talk) { var was = el('del', 'dv-was'); put(was, wordsOf(g.before_spans).map(function (w) { return drawWord(w); })); was.dataset.u = units.length; p.appendChild(was); }      // proposed by a session: old and new stand together, without a tap
          last = { el: e, block: p, start: g ? g.at : s.start, end: g ? g.end : s.end, sug: g, nth: [n, i], lead: s.lead, words: wordsOf(g ? g.before_spans : s.spans) };
          e.dataset.u = units.length; units.push(last); p.appendChild(e);
          if (g) tint(last); else plain(last.el, last.words);
        });
        if (doc.suggestions.some(function (g) { return g.state === 'kept' && g.at != null && b.sentences.some(function (s) { return s.start < g.end && g.at < s.end; }); })) p.classList.add('kept');
        text.appendChild(p);
      });
      var page = el('a', 'dv-page', 'Comments and versions'); page.href = '/graph/' + encodeURIComponent(doc.note); page.target = '_top'; text.appendChild(page);
      state = null; reviewed();
      page.addEventListener('click', function (e) { try { var w = window.parent; if (w !== window && typeof w.navigateTo === 'function' && !e.metaKey && !e.ctrlKey && !e.shiftKey) { e.preventDefault(); w.navigateTo(page.getAttribute('href')); } } catch (x) { /* the link itself goes there */ } });
      scroll.scrollTop = y; sel = null;
      if (keepSel) { var a = moved ? units.filter(function (u) { return u.nth[0] === keepSel.nth[0] && u.nth[1] >= keepSel.nth[1] && u.nth[1] <= keepSel.nth[2]; }) : units.filter(function (u) { return u.start < keepSel.end && keepSel.start < u.end; }); if (a.length) paint(a); else paint([]); }
      requestAnimationFrame(function () { requestAnimationFrame(function () { text.classList.remove('still'); }); });      // redrawn text is simply there; it doesn't fade in
    }
    /* What isn't prose is shown as what it is: a table, code, a picture. */
    function asItIs(p, b) {
      if (b.rows) { var t = el('table'); b.rows.forEach(function (row, n) { var tr = el('tr'); row.forEach(function (cell) { var td = el(n ? 'td' : 'th'); cell.forEach(function (x) { td.appendChild(x.h ? refs([x])[0] : drawWord([x])); }); tr.appendChild(td); }); t.appendChild(tr); }); p.classList.add('dv-tab'); if (b.rows[0].length < 4) p.classList.add('dv-fit'); p.appendChild(t); }
      else if (b.images) pictures(p, b.images);
      else if (b.design) design(p, b.design);
      else p.textContent = b.text != null ? b.text : b.sentences[0].spans[0].t;
    }
    /* One picture stands whole; several are a row to swipe, each with its words and its place in it. */
    function pictures(p, list) {
      var row = list.length > 1, to = p; p.classList.add('dv-pic'); if (row) { to = el('div', 'dv-gal'); p.appendChild(to); }
      list.forEach(function (x, n) {
        var fig = el('figure'), i = el('img'), cap = el('figcaption', null, x.alt); i.src = x.src; i.alt = x.alt; i.loading = 'lazy';
        if (row) cap.insertBefore(el('b', null, (n + 1) + ' of ' + list.length), cap.firstChild);
        i.onclick = function () { full(el('img'), function (big) { big.src = x.src; big.alt = x.alt; }); };
        add(fig, i, row || x.alt ? cap : null); to.appendChild(fig);
      });
    }
    function design(p, d) {
      var card = el('button', 'dv-design'), words = el('span', null, d.title), i; p.classList.add('dv-pic');
      if (d.image) { i = el('img'); i.src = d.image; i.alt = ''; card.appendChild(i); }
      add(words, el('small', null, 'Design')); card.appendChild(words); p.appendChild(card);
      card.onclick = function () {
        if (!d.revision) { lead(d.path); return; }
        call('/api/design/' + encodeURIComponent(d.revision) + '/full?_machine=' + encodeURIComponent(d.machine)).then(function (got) {
          var v = got.variants && got.variants[0]; if (!v || !v.html) { lead(d.href); return; }
          full(el('iframe'), function (f) { f.setAttribute('sandbox', 'allow-scripts'); f.title = d.title; f.srcdoc = v.html; });
        }, function () { lead(d.href); });
      };
    }
    /* A picture or a design, full screen with nothing but itself. A tap closes a picture; a design takes its own taps, so it has a way out in the corner. */
    var over = null;
    function full(what, fill) {
      shutFull(); over = el('div', 'dv-full'); fill(what); over.appendChild(what);
      if (what.tagName === 'IFRAME') { var x = el('button', 'dv-x'); x.setAttribute('aria-label', 'Close'); x.innerHTML = shut.innerHTML; x.onclick = shutFull; over.appendChild(x); }
      else over.onclick = shutFull;
      root.appendChild(over);
    }
    function shutFull() { if (over) over.remove(); over = null; }
    /* The links in some words, each once, as something to tap. In the text itself a tap is for talking, so there they only show. */
    function refs(spans) {
      var by = {}, out = []; spans.forEach(function (s) { if (!s.h) return; if (by[s.h]) by[s.h].t += s.t; else out.push(by[s.h] = { h: s.h, t: s.t }); });
      return out.map(function (x) { var a = el('a', 'dv-ref', /^https?:\/\//.test(x.t) ? new URL(x.h).hostname : x.t.trim()); a.href = x.h; a.addEventListener('click', function (e) { e.stopPropagation(); if (e.metaKey || e.ctrlKey || e.shiftKey) return; e.preventDefault(); lead(x.h); }); return a; });
    }
    /* To another note: it opens here, and Done comes back to this one. Elsewhere as links on this page go. */
    function lead(h) {
      var id = plainNote(h), away = /^https?:/.test(h) && new URL(h).origin !== location.origin;
      function onward() { if (away) { window.open(h, '_blank', 'noopener'); return; } try { var w = window.parent; if (w !== window && typeof w.navigateTo === 'function') { w.navigateTo(h); return; } } catch (x) { /* as a plain link */ } window.top.location.assign(h); }
      if (!id) { onward(); return; }
      call('/api/summary/document/' + encodeURIComponent(id)).then(function (d) { if (closed) return; var was = { note: note, ask: opts.ask, from: opts.from, onclose: opts.onclose }; opts.onclose = null; open({ note: d.note, first: d, onclose: function () { open(was); } }); }, onward);
    }
    function put(e, list) { e.textContent = ''; list.forEach(function (w, i) { if (i) e.appendChild(document.createTextNode(' ')); e.appendChild(w); }); }
    function plain(e, words) { put(e, words.map(function (w) { return drawWord(w); })); }
    function tint(u) { put(u.el, diff(u.words, wordsOf(u.sug.after_spans)).filter(function (o) { return o.k !== '-'; }).map(function (o) { return drawWord(o.w, o.k === '+' ? 'add on' : ''); })); }
    /* Words and paragraphs glide to their new places whenever the text changes shape. */
    function glide(block, fn) {
      if (calm) { fn(); return; }
      var all = [].slice.call(block.querySelectorAll('w')), n = block; while ((n = n.nextElementSibling)) all.push(n);
      var was = all.map(function (e) { return e.getBoundingClientRect(); }); fn();
      all.forEach(function (e, i) {
        if (!e.isConnected || !e.animate) return; var r = e.getBoundingClientRect(), x = was[i].left - r.left, y = was[i].top - r.top;
        if ((Math.abs(x) > .5 || Math.abs(y) > .5) && Math.min(r.top, was[i].top) < innerHeight) e.animate([{ transform: 'translate(' + x + 'px,' + y + 'px)' }, { transform: 'none' }], { duration: 340, easing: EASE });
      });
    }

    /* ---- choosing: a tap takes a sentence, a tap on what is chosen lets it go; hold and sweep for several, the tray has the whole paragraph ---- */
    function at(x, y) {
      var e = document.elementFromPoint(x, y); e = e && e.closest && e.closest('.dv-s,.dv-was'); if (e) return units[+e.dataset.u];
      var best = null, near = 22; units.forEach(function (u) { [].forEach.call(u.el.getClientRects(), function (r) { var d = Math.hypot(x < r.left ? r.left - x : x > r.right ? x - r.right : 0, y < r.top ? r.top - y : y > r.bottom ? y - r.bottom : 0); if (d < near) { near = d; best = u; } }); }); return best;
    }
    function mates(u) { return units.filter(function (v) { return v.block === u.block; }); }
    var press = null, one = null;     // one: the sentence they tapped, for the way back from its whole paragraph
    more.onclick = function () { if (!sel) return; var u = sel.units[0]; settle(); if (sel.units.length > 1) paint([units.indexOf(one) >= 0 && sel.units.indexOf(one) >= 0 ? one : u]); else { one = u; paint(mates(u)); } start(); };
    shut.onclick = function () { letGo(); };
    text.addEventListener('pointerdown', function (e) {
      if (e.button || !doc || e.target.closest('.dv-pic')) return; var u = at(e.clientX, e.clientY), to = e.target.closest('w.dv-to'); press = { x: e.clientX, y: e.clientY, u: u, sweep: false, to: to && to.dataset.h };
      if (u) press.t = setTimeout(function () { if (!press) return; press.sweep = true; buzz(); settle(); paint([u]); }, 300);
    });
    text.addEventListener('pointermove', function (e) {
      if (!press) return;
      if (press.sweep) {
        var v = at(e.clientX, e.clientY); if (!v || v.block !== press.u.block) return;      // one paragraph at a time
        var a = units.indexOf(press.u), b = units.indexOf(v), r = units.slice(Math.min(a, b), Math.max(a, b) + 1);
        if (!sel || r.length !== sel.units.length || r[0] !== sel.units[0]) { buzz(); paint(r); }
      } else if (Math.hypot(e.clientX - press.x, e.clientY - press.y) > 9) { clearTimeout(press.t); press = null; }
    });
    text.addEventListener('touchmove', function (e) { if (press && press.sweep) e.preventDefault(); }, { passive: false });
    text.addEventListener('contextmenu', function (e) { e.preventDefault(); });
    text.addEventListener('pointercancel', function () { var p = press; press = null; if (p) { clearTimeout(p.t); if (p.sweep) start(); } });
    text.addEventListener('pointerup', function () {
      var p = press; press = null; if (!p) return; clearTimeout(p.t); if (p.sweep) { start(); return; }
      if (p.to) { buzz(); lead(p.to); return; }                  // a tap on a link follows it; holding it chooses its sentence
      if (!p.u) { letGo(); return; } buzz();
      if (sel && sel.units.indexOf(p.u) >= 0) { if (!sel.sug || !aim(p)) letGo(); return; }
      settle(); one = p.u; paint(p.u.lead && !p.u.sug ? mates(p.u) : [p.u]); start();
    });
    /* Inside new wording a tap points at one of its sentences: what they say next is about that one. False when there is
       nothing new to point at: that sentence again, or wording that is one sentence. */
    function aim(p) {
      settle(); var u = p.u, w = document.elementFromPoint(p.x, p.y), all = [].slice.call(u.el.querySelectorAll('w')), i = all.indexOf(w && w.closest && w.closest('w')), a, b;
      if (i < 0 || showOld) return false;
      function ends(x) { return x.classList.contains('brk') || /[.!?\u2026]["'\u201d\u2019)]*$/.test(x.textContent); }
      for (a = i; a > 0 && !ends(all[a - 1]);) a--; for (b = i; b < all.length - 1 && !ends(all[b]);) b++;
      var part = all.slice(a, b + 1).filter(function (x) { return !x.classList.contains('brk'); }), words = part.map(function (x) { return x.textContent; }).join(' '), off = !words || sel.part === words || part.length === all.length;
      if (off) return false;
      sel.part = words; u.el.classList.add('aimed'); all.forEach(function (x) { x.classList.toggle('meant_', part.indexOf(x) >= 0); }); return true;
    }
    function paint(list) {
      sel = list.length ? { units: list, start: list[0].start, end: list[list.length - 1].end, sug: list.length === 1 ? list[0].sug : null, version: doc.version, nth: [list[0].nth[0], list[0].nth[1], list[list.length - 1].nth[1]] } : null;
      text.classList.toggle('picked', !!sel); units.forEach(function (u) { u.el.classList.toggle('sel', list.indexOf(u) >= 0); u.el.classList.remove('keep', 'aimed'); });
    }
    function start() { touched = true; attend(); toast.classList.remove('on'); showOld = false; talk(); showTray(true); text.classList.add('room'); setTimeout(bring, 30); }
    /* come back to it: the sentences that were chosen are chosen again, as long as the text is the same */
    function chosen() { var w = opts.chosen, l = w && w.version === doc.version ? units.filter(function (u) { return u.start >= w.start && u.end <= w.end; }) : []; if (l.length) { one = l[0]; paint(l); start(); } }
    function letGo() { if (!sel && tray.inert) return; hush(); settle(); paint([]); showTray(false); talkAll(); var f = document.activeElement; if (f && tray.contains(f)) f.blur(); setTimeout(function () { if (!sel) text.classList.remove('room'); }, 420); }
    var gliding = 0;
    function bring() {
      if (!sel || press) return; var a = sel.units[0].el.getBoundingClientRect(), b = sel.units[sel.units.length - 1].el.getBoundingClientRect(), h = root.getBoundingClientRect(), bot = h.bottom - tray.offsetHeight - 24 - lift, d = 0;
      if (b.bottom > bot) d = b.bottom - bot; if (a.top - d < h.top + TOP) d = a.top - h.top - TOP; if (Math.abs(d) < 2) return;
      var y = scroll.scrollTop, k = ++gliding, t0 = performance.now(); if (calm) { scroll.scrollTop = y + d; return; }
      (function f(t) { if (k !== gliding) return; var p = Math.min(1, (t - t0) / 380); scroll.scrollTop = y + d * (1 - Math.pow(1 - p, 3)); if (p < 1) requestAnimationFrame(f); })(t0);
    }
    scroll.addEventListener('pointerdown', function () { gliding++; }); scroll.addEventListener('wheel', function () { gliding++; }, { passive: true });

    /* ---- the tray: one spring; it follows the finger and keeps its speed ---- */
    var ty = 600, tv = 0, goal = 600, held = null, raf = 0, tl = 0;
    function low() { return tray.offsetHeight + 20; }
    function putTray() { tray.style.transform = 'translateY(' + Math.max(-6, ty).toFixed(1) + 'px)'; }
    function run(t) { var dt = Math.min(.032, (t - tl) / 1000 || .016); tl = t; for (var i = 0; i < 4; i++) { tv += (-300 * (ty - goal) - 31 * tv) * dt / 4; ty += tv * dt / 4; } putTray(); if (Math.abs(ty - goal) < .4 && Math.abs(tv) < 4) { ty = goal; tv = 0; putTray(); raf = 0; return; } raf = requestAnimationFrame(run); }
    function go(to) { goal = to; if (calm) { ty = to; putTray(); return; } if (!raf) { tl = performance.now(); raf = requestAnimationFrame(run); } }
    function showTray(on) { if (on && ty > low()) ty = low(); bar.classList.toggle('away', on); bar.inert = on; tray.inert = !on; go(on ? 0 : low()); }
    tray.addEventListener('pointerdown', function (e) { if (e.target.closest('button,[contenteditable],textarea,input') || boxAt.contains(e.target)) return; cancelAnimationFrame(raf); raf = 0; held = { y: e.clientY, b: ty, l: e.clientY, t: e.timeStamp, v: 0 }; tray.setPointerCapture(e.pointerId); });
    tray.addEventListener('pointermove', function (e) { if (!held) return; held.v = .6 * ((e.clientY - held.l) / Math.max(1, e.timeStamp - held.t) * 1000) + .4 * held.v; held.l = e.clientY; held.t = e.timeStamp; ty = held.b + (e.clientY - held.y); if (ty < 0) ty *= .25; putTray(); });
    function drop() { if (!held) return; tv = held.v; var away = ty + tv * .16 > low() * .4; held = null; if (away) letGo(); else go(0); }
    tray.addEventListener('pointerup', drop); tray.addEventListener('pointercancel', drop);
    /* above the keyboard; a height of nothing or less, as an iPhone gives after a turn, is none */
    var lift = 0, vv = window.visualViewport;
    function keyboard() { lift = vv.height >= 120 && (tray.contains(document.activeElement) || bar.contains(document.activeElement)) ? Math.max(0, innerHeight - vv.height - vv.offsetTop) : 0; tray.style.bottom = bar.style.bottom = lift + 'px'; setTimeout(bring, 60); }
    if (vv) { vv.addEventListener('resize', keyboard); vv.addEventListener('scroll', keyboard); }

    /* ---- the conversation ---- */
    /* The last thing said about these words in this visit; answered: the last that has an answer. */
    function about(s, answered) { return s && sents.filter(function (m) { return m.start < s.end && s.start < m.end && (!answered || m.reply); }).pop() || null; }
    /* How the remark *m* stands, in words; without one, what they should know before they talk. */
    function how(m) {
      var who = doc.writer && doc.writer.label || 'The writer', open_ = m && !m.reply, quiet = open_ && Date.now() - m.at > QUIET_MS;
      var wait = !!(open_ && m.state !== 'waiting' && !quiet && doc.writer && !doc.writer.ended);
      var starting = attending === true || doc.writer && doc.writer.starting;
      var text = attending && !starting ? attending : !doc.writer && !starting ? 'Nobody answers for this document yet.' : open_ && m.state === 'sending' && !starting ? 'Sending'
        : starting ? (open_ ? 'Starting a session. Your message is next.' : 'A new session is just starting. You can talk already.')
        : doc.writer.ended ? (open_ ? 'Your words are kept, but ' : '') + who + ' isn\u2019t running, so nobody answers right now.'
        : !open_ ? '' : m.state === 'waiting' ? who + ' isn\u2019t reachable. Retrying\u2026'
        : who + ' has it' + (quiet ? ', no response yet.' : '');
      return { text: text, wait: wait, starting: starting, stuck: !!(open_ && !starting && (doc.writer && doc.writer.ended && !attending || Date.now() - Math.max(m.at, anewAt) > ANEW_MS)) };
    }
    /* Above the box beside Done: the last thing said about all of it and its answer; before anything is said, a hint. */
    var put_away = null;
    function talkAll() {
      if (!doc) return; var m = sents.filter(function (x) { return x.all; }).pop(); allAt.textContent = ''; if (m && m === put_away) m = null; allAt.classList.toggle('hint', !m);
      if (!m) { if (doc.theirs && attending) allAt.textContent = attending; else if (!touched && !put_away) allAt.textContent = 'Just talk, or tap a sentence'; allAt.style.display = allAt.textContent ? '' : 'none'; fit(); return; }
      var l = el('div', 'dv-line'), st = how(m), md = el('div', 'dv-mode' + (st.wait ? ' wait' : ''), m.reply ? '' : st.text), x = el('button', 'dv-x'); allAt.style.display = '';
      if (m.reply) add(l, el('p', null, m.reply.text), m.reply.sub ? el('p', null, m.reply.sub) : null); x.setAttribute('aria-label', 'Put this answer away'); x.innerHTML = shut.innerHTML; x.onclick = function () { hush(); put_away = m; talkAll(); };
      if (m.reply) add(allAt, add(el('span', 'dv-ends'), voiceSign(), x)); add(allAt, l, md); if (st.stuck) { var o = el('button', 'dv-link', other.textContent); o.onclick = function () { attend(true); }; add(allAt, o); } fit();
    }
    function fit() { text.style.setProperty('--dvb', bar.offsetHeight + 'px'); }
    if (window.ResizeObserver) new ResizeObserver(fit).observe(bar);
    any.addEventListener('focusin', function () { attend(); });
    /* At rest the box shows only its words and the microphone; where typing has a button of its own (dictate.js), a tap on the words is that button. */
    any.addEventListener('click', function (e) { var b = any.firstChild, k = b && b.querySelector('.keys'); if (k && b.matches('.row_:not(.has):not(.with):not(.talking):not(:focus-within)') && !e.target.closest('button')) k.click(); }, true);
    function sayAll(words, files) {
      words = String(words || '').trim(); if (!words && !files) return Promise.resolve(false); if (doc.theirs) { attend(); return Promise.resolve(false); }
      var m = { all: true, state: 'sending', text: words, at: Date.now() }, version = doc.version; sents.push(m); touched = true; alone = false; attend(); talk();
      return Promise.resolve(files).then(function (up) { if (files && !up) { sents = sents.filter(function (x) { return x !== m; }); talk(); return false; } return post(m, version, up); });
    }
    function talk() {
      talkAll(); if (!sel) return; var m = about(sel), g = sel.sug, heard = about(sel, true), r = heard && heard.reply, keptOne = keptAt(sel);
      if (!r && g) doc.said.forEach(function (x) { if (x.reply && g.talk && x.id === g.id) r = x.reply; });
      if (!r && g && !g.talk && g.said && g.said !== 'Suggested wording') r = { text: g.said };      // a session's own proposal says why
      line.textContent = ''; if (r) { add(line, el('p', null, r.text), r.sub ? el('p', null, r.sub) : null); }
      var now_ = how(m), starting = now_.starting; mode.className = 'dv-mode' + (now_.wait ? ' wait' : ''); mode.textContent = now_.text;
      var all = mates(sel.units[0]), w = doc.writer, on = w && !w.ended && !starting;
      links.textContent = ''; refs([].concat.apply([], sel.units.map(function (u) { return u.words.map(function (w) { return { h: (w.filter(function (x) { return x.h; })[0] || {}).h, t: w.filter(function (x) { return x.h; }).map(function (x) { return x.t; }).join('') + ' ' }; }); }))).slice(0, 3).forEach(function (a) { links.appendChild(a); }); links.style.display = links.firstChild ? '' : 'none';
      whom.textContent = !on ? '' : w.fresh ? 'A new session' : w.label ? w.label + ' answers' : '';
      more.style.display = !g && all.length > 1 && !all.some(function (u) { return u.sug; }) ? '' : 'none'; more.textContent = sel.units.length > 1 ? 'One sentence' : 'Whole paragraph';
      now.classList.toggle('on', !!(g || keptOne)); choose.classList.toggle('on', !!g); boxAt.style.display = attending && attending !== true && (!doc.writer || doc.writer.ended) ? 'none' : '';
      other.style.display = now_.stuck ? '' : 'none';
      old.style.display = g && !g.talk ? 'none' : '';
      old.textContent = g ? (showOld ? 'See the new wording' : 'See the old wording') : 'Undo the change you kept';
    }
    /* Somebody to talk to. attending: true while one is found, or why there is none. What is said goes out at once all the same: the server keeps it for who comes. */
    var attending = '', asked = false, anewAt = 0, alone = false;
    function attend(anew) {
      if (doc.theirs) { attending = 'This belongs to another organization. You can read it here, but not talk about it or change it.'; talk(); return; }
      var none = !doc.writer || doc.writer.ended; if (attending === true || !anew && asked && !none) return;
      asked = true; if (none || anew) attending = true; if (anew) anewAt = Date.now();
      call('/api/summary/document/' + encodeURIComponent(note) + '/attend', { org: at_() || undefined, anew: anew || undefined, ask: opts.ask || undefined }).then(function (r) {
        attending = ''; if (r.started) doc.writer = { ref: r.session, label: '', ended: false, starting: true }; refresh();
      }, function (e) { attending = none || anew ? e.status === 409 && e.message || 'Nobody could be found to answer you. You can still read it.' : ''; }).then(function () { if (!closed) talk(); });
      talk();
    }
    other.onclick = function () { attend(true); };
    function keptAt(s) { return s && doc.suggestions.filter(function (g) { return g.state === 'kept' && g.at != null && g.at < s.end && s.start < g.end; }).pop(); }
    /* files: from the page's box, a promise of what was uploaded, or of null when something wasn't (the box says so) */
    function say(words, files) {
      words = String(words || '').trim(); if (!sel || (!words && !files)) return Promise.resolve(false); if (doc.theirs) { attend(); return Promise.resolve(false); }
      var told = files ? '' : words.toLowerCase().replace(/[^a-z\s]/g, ' ').replace(/\s+/g, ' ').trim();
      if (ON.test(told)) { if (sel.sug) spoken(sel.sug.id, true); else goOn(sel.end); return Promise.resolve(true); }
      if (BACK.test(told) && sel.sug) { spoken(sel.sug.id, false); return Promise.resolve(true); }
      var m = { start: sel.start, end: sel.end, part: sel.part, state: 'sending', text: words, at: Date.now() }, version = doc.version; sents.push(m); alone = false; settle(); talk();
      return Promise.resolve(files).then(function (up) {
        if (files && !up) { sents = sents.filter(function (x) { return x !== m; }); talk(); return false; }
        return post(m, version, up);
      });
    }
    /* what this box would send, without the words (dictate.js, away) */
    function mailOf(all) {
      if (!doc || doc.theirs || !all && !sel) return null;
      return { path: '/api/summary/document/' + encodeURIComponent(note) + '/say', body: { everything: all || undefined, start: all ? undefined : sel.start, end: all ? undefined : sel.end, version: doc.version, part: all ? undefined : sel.part || undefined, org: at_() || undefined } };
    }
    function post(m, version, up) {
      var path = '/api/summary/document/' + encodeURIComponent(note) + '/say', body = { everything: m.all, start: m.start, end: m.end, version: version, text: m.text, part: m.part || undefined, org: at_() || undefined, files: up || undefined };
      return (window.SUMMARY_UNTIL ? window.SUMMARY_UNTIL(path, body, 'document ' + note, 3600e3) : call(path, body)).then(function (d) {
        m.id = d.id; m.state = d.delivered ? 'delivered' : 'waiting'; talk(); return true;
      }, function (e) {
        sents = sents.filter(function (x) { return x !== m; }); talk(); notice(e.status === 409 ? 'The text has changed. Have another look.' : window.SUMMARY_SORRY ? SUMMARY_SORRY(e, 'That didn\u2019t send. Your words are still here.') : 'That didn\u2019t send. Your words are still here.'); if (e.status === 409) refresh(); return false;
      });
    }
    /* Answers that came with this update; the newest of them. */
    function hear(d) {
      var m = null;
      sents.forEach(function (s) { if (s.id && !s.reply) d.said.forEach(function (x) { if (x.id === s.id) { s.state = x.state === 'waiting' ? 'waiting' : 'delivered'; if (x.reply) { s.reply = x.reply; m = s; } } }); });
      if (m) aloud(m.reply); return m;
    }
    /* ---- the answer, read aloud ----
     * Off until they switch it on with the speaker sign; before that nothing here touches the device's sound. Only a voice made on
     * the device itself: some browsers offer others that are made on somebody else's server. Without one there is no sign.
     * It never speaks while a microphone here listens, nor right after, and stops before one begins. The words stand on the page
     * all the same, so nothing is lost where nothing speaks. */
    var said_ = null, unlocked = false, switched = 0, heardAt = 0, later = 0, AFTER_MS = 1500;
    function voice() {
      if (!window.speechSynthesis || typeof window.SpeechSynthesisUtterance !== 'function') return null;
      var own = speechSynthesis.getVoices().filter(function (v) { return v.localService === true && /^en/i.test(v.lang); });
      return own.filter(function (v) { return /Ava|Zoe|Evan|Samantha/.test(v.name); })[0] || own.filter(function (v) { return v.default; })[0] || own[0] || null;
    }
    function listens() { var on = !!(window.SUMMARY_VOICE && window.SUMMARY_VOICE.listening && window.SUMMARY_VOICE.listening()); if (on) heardAt = Date.now(); return on; }
    function speaks() { return !!(doc && doc.aloud === true); }
    function voiceSign() {
      var b = el('button', 'dv-v'); b.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 9.500v5h3.500L12 18.500v-13L7.500 9.500z"/><path class="y" d="M15.500 9a4.200 4.200 0 0 1 0 6M18 6.500a8 8 0 0 1 0 11"/><path class="n" d="M16 9.500l5 5M21 9.500l-5 5"/></svg>';
      b.onclick = function () {
        var was = speaks(); doc.aloud = !was; switched = Date.now(); hush(); if (!was && !listens()) { unlocked = true; utter('Voice on.'); } signs();      // this tap is what lets a phone's page speak
        call('/api/summary/document/speech', { aloud: !was }).catch(function () { doc.aloud = was; hush(); signs(); notice('That didn\u2019t work. Try again.'); });
      };
      sign(b); return b;
    }
    function sign(b) { var on = speaks(); b.style.display = voice() ? '' : 'none'; b.setAttribute('aria-pressed', on); b.setAttribute('aria-label', on ? 'Voice on' : 'Voice off, words shown'); b.classList.toggle('on', !!said_); }
    function signs() { [].forEach.call(root.querySelectorAll('.dv-v'), sign); }
    function hush() { clearTimeout(later); if (!said_) return; said_ = null; try { speechSynthesis.cancel(); } catch (e) { /* it is quiet */ } signs(); }
    function utter(words, silent) {
      var v = voice(); if (!v) return;
      try {
        var u = new SpeechSynthesisUtterance(words); u.voice = v; u.lang = v.lang; u.rate = 1.04; if (silent) u.volume = 0; else { u.onend = u.onerror = function () { if (said_ === u) { said_ = null; signs(); } }; said_ = u; }
        speechSynthesis.speak(u);
      } catch (e) { said_ = null; }
    }
    function aloud(r) {
      if (!speaks() || document.hidden || listens()) return; hush(); var rest = heardAt + AFTER_MS - Date.now();
      if (rest > 0) { later = setTimeout(function () { aloud(r); }, rest); return; }
      utter(typeof r.spoken === 'string' ? r.spoken : [r.text, r.sub].filter(Boolean).join(' ')); signs();
    }
    /* Switched on in an earlier visit: a phone lets the page speak only after a tap in this one. Never the tap on a microphone. */
    root.addEventListener('pointerup', function (e) { if (unlocked || !speaks() || listens() || e.target.closest('.mic,.dv-v')) return; unlocked = true; utter(' ', true); }, true);
    root.addEventListener('pointerdown', function (e) { if (e.target.closest('.mic')) heardAt = Date.now(); if (e.target.closest('.mic,.send,.dv-send')) hush(); }, true);
    if (window.speechSynthesis && speechSynthesis.addEventListener) speechSynthesis.addEventListener('voiceschanged', signs);
    /* Opened again: what is still on its way is shown where it was said. */
    function waitingFrom(d) {
      d.said.forEach(function (x) { if ((x.start != null || x.everything) && !x.reply) sents.push({ id: x.id, all: x.everything, start: x.start, end: x.end, text: x.text, at: Date.parse(x.at) || 0, state: x.state === 'waiting' ? 'waiting' : 'delivered' }); });
    }
    /* Beside that link, whether its wording was read against the rules for writing. It never speaks for the content. */
    function reviewed() {
      var said = { checked: 'Wording checked', checking: 'Checking wording' }[doc.review];
      if (state && !said) { state.remove(); state = null; }
      if (said && !state) { state = el('span', 'dv-state'); text.appendChild(state); }
      if (state) state.textContent = said;
    }
    function arrived(d) {
      if (closed) return; var was = doc, m = null; doc = d; if (was) reviewed(); if (was && was.aloud !== d.aloud && Date.now() - switched < 5000) d.aloud = was.aloud; signs();
      if (was && !attending && !alone && d.writer && d.writer.ended && sents.some(function (x) { return !x.reply; })) { alone = true; attend(); }      // it ended while they talked: once by itself for each remark, then it is theirs to ask
      if (!was) { waitingFrom(d); render(); return; }
      m = hear(d);
      if (m) {
        var g = d.suggestions.filter(function (x) { return x.talk && x.id === m.id; })[0];
        if (g && about(sel, true) === m && was.version === d.version && g.at <= sel.start && sel.end <= g.end) { talk(); write(g); return; }
        if (g) render(); talk(); if (g && about(sel, true) !== m && g.at != null) notice('New wording is ready', 'Show', function () { var u = units.filter(function (x) { return x.sug && x.sug.id === g.id; }); if (u.length) { paint(u); start(); } }); return;
      }
      function shape(x) { return JSON.stringify([x.version, x.suggestions.map(function (s) { return [s.id, s.state, s.at]; })]); }
      if (shape(was) !== shape(d) && !writing && !press) render();
      talk();
    }
    /* New wording writes itself into the page: the old phrase goes, the new one comes, word by word. */
    function write(g) {
      settle(); showOld = false; var list = units.filter(function (u) { return g.at <= u.start && u.end <= g.end; }), block = list[0].block, first = list[0], shownWords = [], q = [], k = 0, timer = 0, over = false;
      list.forEach(function (u) { shownWords = shownWords.concat(u.sug ? wordsOf(u.sug.after_spans) : u.words); });
      var base = []; list.forEach(function (u) { base = base.concat(u.words); });
      glide(block, function () {
        list.slice(1).forEach(function (u) { var s = u.el.previousSibling; if (s && s.nodeType === 3) s.remove(); u.el.remove(); });
        units = units.filter(function (u) { return u === first || list.indexOf(u) < 0; }); units.forEach(function (u, i) { u.el.dataset.u = i; });
        first.start = g.at; first.end = g.end; first.sug = g; first.words = base; first.lead = false;
        var ops = diff(shownWords, wordsOf(g.after_spans)); put(first.el, ops.map(function (o) { return drawWord(o.w, o.k === '-' ? 'del' : o.k === '+' ? 'add' : ''); }));
        q = [].slice.call(first.el.querySelectorAll('w'));
      });
      paint([first]); talk(); setTimeout(bring, 360);
      function mark(w) { if (w.classList.contains('del')) w.classList.add('off'); else if (w.classList.contains('add')) w.classList.add('on'); }
      function finish() {
        if (over) return; over = true; clearTimeout(timer); writing = null; q.slice(k).forEach(mark);
        glide(block, function () { [].slice.call(first.el.querySelectorAll('.del')).forEach(function (w) { var s = w.nextSibling; if (s && s.nodeType === 3) s.remove(); w.remove(); }); });
        setTimeout(function () { if (first.sug === g && !writing && !showOld && first.el.isConnected) tint(first); }, 360);
      }
      writing = { finish: finish };
      timer = setTimeout(function f() { var w = q[k++]; if (!w) { timer = setTimeout(finish, 520); return; } mark(w); timer = setTimeout(f, w.className ? WORD_MS : 12); }, 340);
    }
    function settle() { if (writing) writing.finish(); }

    /* ---- deciding ---- */
    function act(id, what) { return call('/api/graph/suggestion/' + encodeURIComponent(id) + '/' + what, {}, doc.org); }
    function decide(g, yes) { return g.talk ? call('/api/summary/document/' + encodeURIComponent(note) + '/decide', { message: g.id, keep: yes, org: at_() || undefined }) : act(g.id, yes ? 'keep' : 'put-back'); }
    function sorry(e) { notice(e.reason === 'passage_changed' ? 'That passage has changed. Have another look.' : e.said || 'That didn\u2019t work. Try again.'); refresh(); }
    /* What was said and answered about these words is settled; what is still on its way, here or elsewhere, is not. */
    function forget(s) { sents = sents.filter(function (m) { return !m.reply || m.end <= s.start || m.start >= s.end; }); }
    var busy = false;
    /* the next sentence after a place in the text; at the end there is none and the tray goes away */
    function goOn(from) { var n = units.filter(function (u) { return u.start >= from; })[0]; settle(); if (n) { paint([n]); start(); } else letGo(); }
    /* one of a session's proposals is decided: on to the next one, then to those passed over further up; when none waits the text stands alone */
    function goOnProposed(from) { var l = units.filter(function (u) { return u.sug && !u.sug.talk; }), n = l.filter(function (u) { return u.start >= from; })[0] || l[0]; settle(); if (n) { paint([n]); start(); } else letGo(); }
    keep.onclick = keepIt; back.onclick = putBack;
    /* Said about the wording *id*, perhaps while the last decision is still being saved: done right after it, about that wording and no other. */
    function spoken(id, yes) {
      if (closed) return;
      if (busy) { setTimeout(function () { spoken(id, yes); }, 60); return; }
      if (sel && sel.sug && sel.sug.id === id) { if (yes) keepIt(); else putBack(); }
      else if (!yes && justKept && justKept.said === id) undo(justKept.id);
    }
    var justKept = null;      // the last wording kept: {said: what it was called while it waited, id: what undoes it}
    function keepIt() {
      var g = sel && sel.sug; if (!g || busy) return; busy = true; epoch++; toast.classList.remove('on'); settle(); buzz(); var u = sel.units[0], at_ = sel; showOld = false; tint(u); u.el.classList.add('keep');
      var id = g.id; decide(g, true).then(function (r) { id = r.comment && r.comment.id || r.comment || g.id; return load(); }).then(function (d) {
        kept++; forget(at_); setTimeout(function () { try { if (closed) return; justKept = { said: g.id, id: id }; var k = d.suggestions.filter(function (x) { return x.id === id; })[0], end = k && k.end != null ? k.end : at_.end; doc = d; hear(d); paint([]); render(); (g.talk ? goOn : goOnProposed)(end); notice('Kept', 'Undo', function () { undo(id); }); } finally { busy = false; epoch++; } }, 420);
      }).catch(function (e) { u.el.classList.remove('keep'); busy = false; epoch++; sorry(e); });
    }
    function putBack() {
      var g = sel && sel.sug; if (!g || busy) return; busy = true; epoch++; toast.classList.remove('on'); settle(); buzz(); showOld = false; forget(sel); var end = sel.end;
      decide(g, false).then(load).then(function (d) { swap(function () { doc = d; hear(d); render(); if (!g.talk) goOnProposed(end); }); setTimeout(talk, 170); }).catch(sorry).then(function () { busy = false; epoch++; });
    }
    function undo(id) { if (busy) return; busy = true; epoch++; toast.classList.remove('on'); var again = null; call('/api/summary/document/' + encodeURIComponent(note) + '/undo', { comment: id, org: at_() || undefined }).then(function (r) { again = r.message; return load(); }).then(function (d) {
      kept--; doc = d; hear(d); render(); var u = again && units.filter(function (x) { return x.sug && x.sug.id === again; });
      if (u && u.length) { paint(u); start(); notice('Undone', 'Redo', function () { var v = units.filter(function (x) { return x.sug && x.sug.id === again; }); if (v.length) { paint(v); keepIt(); } }); } else talk(); }).catch(sorry).then(function () { busy = false; epoch++; }); }
    old.onclick = function () {
      settle(); var g = sel && sel.sug, k = keptAt(sel); if (!g) { if (k) undo(k.id); return; } showOld = !showOld; var u = sel.units[0];
      swap(function () { if (showOld) plain(u.el, u.words); else tint(u); }); talk();
    };
    function swap(fn) { var u = sel && sel.units[0]; if (!u || calm) { fn(); return; } u.el.style.opacity = .1; setTimeout(function () { var b = u.block; if (b.isConnected) glide(b, fn); else fn(); if (u.el.isConnected) u.el.style.opacity = ''; }, 150); }
    var tt = 0;
    function notice(words, label, fn) { toast.firstChild.textContent = words; var b = toast.lastChild; b.style.display = label ? '' : 'none'; b.textContent = label || ''; b.onclick = function () { toast.classList.remove('on'); if (fn) fn(); }; toast.style.bottom = sel ? tray.offsetHeight + lift + 12 + 'px' : ''; toast.classList.add('on'); clearTimeout(tt); tt = setTimeout(function () { toast.classList.remove('on'); }, Math.max(5000, words.length * 80)); }

    /* ---- the text box: the page's own when it has one ---- */
    /* Opened by its address the document can be here before the page is. A plain box stands there at once, and the
       page's own, with the microphone, takes its place with whatever was typed. */
    function putBox(boxAt, say, key) {
      var b = box(say, key), own = !!(window.SUMMARY_VIEW && window.SUMMARY_VIEW.editor), n = 0; boxAt.appendChild(b); if (own) return;
      (function wait() {
        if (closed) return; var tx = b.firstChild; if (!(window.SUMMARY_VIEW && window.SUMMARY_VIEW.editor) || b.lastChild.disabled) { if (n++ < 1200) setTimeout(wait, 50); return; }
        var words = tx.textContent, at = document.activeElement === tx, mine = box(say, key); boxAt.replaceChild(mine, b); if (words) mine.value = words;
        if (at) { mine.box.focus(); getSelection().selectAllChildren(mine.box); getSelection().collapseToEnd(); } if (sel) bring();
      })();
    }
    function box(say, key) {
      var make = window.SUMMARY_VIEW && window.SUMMARY_VIEW.editor;
      if (make) { var own = make(say); own.to = function () { return (doc.writer || {}).ref; }; own.who = (doc.writer || {}).label; own.mail = function () { return mailOf(say === sayAll); }; own.placeholder = 'What do you think?'; own.draft(key); return own; }
      var ed = el('div', 'dv-ed'), tx = el('div', 'dv-tx'), b = el('button', 'dv-send'); tx.contentEditable = 'true'; tx.setAttribute('role', 'textbox'); tx.setAttribute('aria-label', 'What do you think?'); tx.dataset.hint = 'What do you think?';
      b.setAttribute('aria-label', 'Send'); b.innerHTML = '<svg viewBox="0 0 18 18" aria-hidden="true"><path d="M9 15V3.500M4 8l5-5 5 5"/></svg>';
      function has() { ed.classList.toggle('has', !!tx.textContent.trim()); }
      function send() { var words = tx.textContent; if (!words.trim() || b.disabled) return; b.disabled = true; tx.textContent = ''; has(); say(words).then(function (ok) { b.disabled = false; if (ok === false && !tx.textContent) { tx.textContent = words; has(); } }); }
      tx.addEventListener('input', has); tx.addEventListener('keydown', function (e) { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); } });
      tx.addEventListener('paste', function (e) { e.preventDefault(); document.execCommand('insertText', false, e.clipboardData.getData('text/plain')); });
      b.onclick = send; return add(ed, tx, b);
    }

    /* ---- opening and leaving ---- */
    function shapeFrom() { var r = from && from.isConnected && from.getBoundingClientRect(), h = root.getBoundingClientRect(); if (!r || !r.width) r = { top: h.height * .3, bottom: h.height * .7, left: 40, right: h.width - 40 }; root.style.setProperty('--t', Math.max(0, r.top) + 'px'); root.style.setProperty('--l', Math.max(0, r.left) + 'px'); root.style.setProperty('--r', Math.max(0, h.width - r.right) + 'px'); root.style.setProperty('--b', Math.max(0, h.height - r.bottom) + 'px'); }
    this.close = function (at_once) {
      if (closed) return; closed = true; hush(); if (window.speechSynthesis && speechSynthesis.removeEventListener) speechSynthesis.removeEventListener('voiceschanged', signs); settle(); clearInterval(beat); if (es) es.close(); if (vv) { vv.removeEventListener('resize', keyboard); vv.removeEventListener('scroll', keyboard); } document.removeEventListener('keydown', keys);
      shapeFrom(); root.classList.remove('open'); setTimeout(function () { root.remove(); }, at_once || calm ? 0 : 440); if (view === self) view = null; if (from && from.focus) from.focus({ preventScroll: true }); if (opts.onclose) opts.onclose({ note: note, kept: kept });
    };
    function keys(e) { if (e.key === 'Escape') { if (over) shutFull(); else if (sel) letGo(); else if (any.contains(document.activeElement)) document.activeElement.blur(); else self.close(); } }
    document.addEventListener('keydown', keys); done.onclick = function () { self.close(); };
    shapeFrom(); root.getBoundingClientRect(); requestAnimationFrame(function () { root.classList.add('open'); root.focus({ preventScroll: true }); });
    (opts.first ? Promise.resolve(opts.first) : load()).then(function (d) { if (closed) return; doc = d; note = d.note || note; signs(); waitingFrom(d); render(); putBox(boxAt, say, 'document:' + note); putBox(any, sayAll, 'document:' + note + ':all'); talkAll(); chosen(); if (sents.some(function (m) { return !m.reply; })) attend(); },
      function (e) { text.appendChild(el('p', null, e.status === 404 ? 'This document isn\u2019t here any more.' : 'This document didn\u2019t open. Go back and try again.')); });
    this.state = function () { return { doc: doc, sel: sel, sents: sents, writing: !!writing }; };
  }

  /* A card's link to a document (/summary?document=<note>) opens it here, over the page. */
  /* opened from the note's own menu: Done leads back to the note */
  function toNote(id) {
    if (new URL(location.href).searchParams.get('from') !== 'note') return;
    var app = window.top, came = (app.history.state || {}).from || '';
    if (app.Autonomy && app.Autonomy.goBack && /^\/(?:graph|source)\//.test(came)) app.Autonomy.goBack(); else app.location.replace('/graph/' + encodeURIComponent(id));
  }
  function noteOf(href) { try { var u = new URL(href, location.href); return u.origin === location.origin && u.pathname === '/summary' ? u.searchParams.get('document') : null; } catch (e) { return null; } }
  /* Every link to a note opens it here, as something to talk about: the server says whether it can. What it can't, such as a
     note that is a page of its own, goes where the link always went. */
  function plainNote(href) { try { var u = new URL(href, location.href), m = /^\/graph\/([0-9a-f]{8}[0-9a-f-]*)$/.exec(u.pathname); return u.origin === location.origin && !u.search && !u.hash && m ? m[1] : null; } catch (e) { return null; } }
  function cardOf(a) { var e = a.closest('[data-id]'), V = window.SUMMARY_VIEW, p = V && V.place && V.place(); return e ? e.dataset.id : p && p.card || ''; }
  var going = null;
  /* *by*: what was tapped, only the last counts; *o*: how it opens; *onward*: where the link always went. */
  function follow(id, by, o, onward) {
    if (going === by) return; going = by; var late = setTimeout(function () { go(); }, 4000);
    function go() { if (going !== by) return; going = null; clearTimeout(late); onward(); }
    fetch('/api/summary/document/' + encodeURIComponent(id), { credentials: 'same-origin' }).then(function (r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); }).then(function (d) {
      if (going !== by) return; going = null; clearTimeout(late); o.note = d.note; o.first = d; open(o); if (o.onopen) o.onopen();
    }).catch(go);
  }
  document.addEventListener('click', function (e) {
    if (e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey) return; var a = e.target.closest && e.target.closest('a[href]'); if (!a || a.dataset.dvPlain || a.closest('.dv')) return;
    var id = noteOf(a.href), plain = !id && plainNote(a.href); if (!id && !plain) return; e.preventDefault(); e.stopPropagation();
    if (id) open({ note: id, ask: cardOf(a), from: a.closest('.card') || a }); else follow(plain, a, { ask: cardOf(a), from: a.closest('.card') || a }, function () { a.dataset.dvPlain = '1'; a.click(); delete a.dataset.dvPlain; });
  }, true);
  /* The document they had open when they went on from it is open again when they come back. */
  function wasOpen() { try { var w = window.parent; return w !== window && !w.FRONT_PAGE_OPENS && w.FRONT_PAGE_PLACE && w.FRONT_PAGE_PLACE.document || {}; } catch (e) { return {}; } }
  /* It is closed: the address no longer names it, neither the app's nor this page's. Else every way back to this page opened it again. */
  function unnamed() {
    [window.parent, window].forEach(function (w) {
      try { var u = new w.URL(w.location.href); if (u.pathname !== '/summary' || !u.searchParams.has('document')) return; u.searchParams.delete('document'); u.searchParams.delete('from'); w.history.replaceState(w.history.state, '', u.pathname + u.search + u.hash); } catch (e) { /* it stays */ }
    });
  }
  (function first(n) { var was = wasOpen(), id = noteOf(location.href) || was.note; if (!id) return; if (!document.getElementById('sv') && n < 100) { setTimeout(first, 50, n + 1); return; } open({ note: id, chosen: was.note === id ? was : null, onclose: function () { if (new URL(location.href).searchParams.get('from') === 'note') toNote(id); else unnamed(); } }); })(0);

  /* A link that is no element of this page (Auto's, which only names an address): whether it is one to a note, which is opened here then. */
  function link(href, o, onward) { var id = plainNote(href); if (id) follow(id, href, o, onward); return !!id; }

  window.DocumentView = { open: open, link: link, close: function () { if (view) view.close(); }, current: function () { return view; }, shows: function () { var s = view && view.state(), d = s && s.doc; return d ? { note: d.note, version: d.version, start: s.sel ? s.sel.start : undefined, end: s.sel ? s.sel.end : undefined } : null; } };
})();
