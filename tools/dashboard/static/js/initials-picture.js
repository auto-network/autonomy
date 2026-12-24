/* The person's picture as their initials on a colour, or a photo of theirs:
 * chosen in the set-up's step 'You' and in the profile. The picture is made
 * here and stored as a photo is (POST /api/identity/profile/avatar), so
 * nothing new is kept and every computer shows it as a photo.
 *
 * mount(host, state, onChange) draws the chooser into host; state is
 * {name, hue, size, type, own}: own is the data URL of a chosen photo, or ''.
 * save(state) stores the picture once there is an identity. */
(function (root) {
  'use strict';

  // [label, font stack, weight, size factor]. Built in: the same faces the
  // front page carries (plugins/summary/page/fonts), so every device draws
  // the same letters.
  var TYPES = [
    ['Classic', '"FP News", Georgia, serif', 400, 1],
    ['Plain', '"FP Text", Arial, sans-serif', 600, 0.92],
  ];
  var CAMERA = '<svg class="ip-cam" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" ' +
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3.5 9.2a1 1 0 0 1 1-1h2.8l1.3-2.2h6.8' +
    'l1.3 2.2h2.8a1 1 0 0 1 1 1v7.8a1 1 0 0 1-1 1h-15a1 1 0 0 1-1-1z"/><circle cx="12" cy="12.8" r="3.2"/></svg>';

  function defaults(name) {
    return { name: name || '', hue: 262, size: 0.42, type: 0, own: '', photo: false };
  }

  // A word's first letter as a person sees it (an emoji or a letter with its
  // marks stays whole).
  function firstOf(word) {
    if (root.Intl && root.Intl.Segmenter) {
      var it = new root.Intl.Segmenter(undefined, { granularity: 'grapheme' }).segment(word)[Symbol.iterator]().next();
      if (!it.done) return it.value.segment;
    }
    return Array.from(word)[0];
  }

  function initials(name) {
    var w = String(name || '').trim().split(/\s+/).filter(Boolean);
    if (!w.length) return 'A';
    return (firstOf(w[0]) + (w.length > 1 ? firstOf(w[w.length - 1]) : '')).toUpperCase();
  }

  // What a screen reader says for the colour slider.
  function hueName(h) {
    var names = [[15, 'red'], [45, 'orange'], [70, 'yellow'], [150, 'green'], [200, 'teal'], [250, 'blue'],
      [290, 'violet'], [335, 'pink']];
    for (var i = 0; i < names.length; i++) if (h < names[i][0]) return names[i][1];
    return 'red';
  }

  // What the circle shows: the initials typed in the profile when there are
  // some, else the name's.
  function shown(state) {
    var own = String(state.initials || '').trim();
    return own ? own.toUpperCase() : initials(state.name);
  }

  function colours(hue) {
    return ['oklch(.53 .17 ' + hue + ')', 'oklch(.67 .14 ' + (hue + 28) + ')'];
  }

  // The letters stand by their ink, not by the font's line: the middle of
  // what is drawn is the middle of the circle, and nothing leaves it (never
  // past 43% of the circle from its middle).
  function measure(ctx, state, k, size) {
    var t = TYPES[k] || TYPES[0];
    var text = shown(state);
    var fs = size * state.size * t[3];
    var m, w, h;
    function look() {
      ctx.font = t[2] + ' ' + fs + 'px ' + t[1];
      m = ctx.measureText(text);
      w = m.actualBoundingBoxLeft + m.actualBoundingBoxRight;
      h = m.actualBoundingBoxAscent + m.actualBoundingBoxDescent;
    }
    look();
    var r = Math.sqrt(w * w + h * h) / 2, max = size * 0.43;
    if (r > max) { fs *= max / r; look(); }
    var c = size / 2;
    return {
      text: text, font: t[2] + ' ' + fs + 'px ' + t[1],
      x: c - (m.actualBoundingBoxRight - m.actualBoundingBoxLeft) / 2,
      y: c + (m.actualBoundingBoxAscent - m.actualBoundingBoxDescent) / 2,
    };
  }

  var pen = null;
  function penCtx() {
    if (!pen) pen = root.document.createElement('canvas').getContext('2d');
    return pen;
  }

  // Into an element: its background the colour, an SVG with the letters.
  function paint(el, state, k, size) {
    var at = measure(penCtx(), state, k, size), c = colours(state.hue);
    el.style.setProperty('background', 'linear-gradient(135deg,' + c[0] + ',' + c[1] + ')', 'important');
    el.innerHTML = '<svg viewBox="0 0 ' + size + ' ' + size + '" aria-hidden="true"><text fill="#fff"></text></svg>';
    var t = el.querySelector('text');
    t.setAttribute('x', at.x);
    t.setAttribute('y', at.y);
    t.textContent = at.text;
    t.style.font = at.font;
  }

  // The picture as a square PNG, the size the store keeps (512).
  function toBlob(state, size) {
    size = size || 512;
    var canvas = root.document.createElement('canvas');
    canvas.width = canvas.height = size;
    var ctx = canvas.getContext('2d'), c = colours(state.hue);
    var g = ctx.createLinearGradient(0, 0, size, size);
    g.addColorStop(0, c[0]);
    g.addColorStop(1, c[1]);
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, size, size);
    var at = measure(ctx, state, state.type || 0, size);
    ctx.font = at.font;
    ctx.fillStyle = '#fff';
    ctx.textBaseline = 'alphabetic';
    ctx.fillText(at.text, at.x, at.y);
    return new Promise(function (ok, fail) {
      canvas.toBlob(function (b) { if (b) ok(b); else fail(new Error('the picture could not be made')); }, 'image/png');
    });
  }

  function el(tag, cls, text) {
    var e = root.document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }

  function mount(host, state, onChange) {
    host.textContent = '';
    var wrap = el('div', 'ip'), row = el('div', 'ip-row'), me = el('div', 'ip-me');
    var other = el('div', 'ip-other'), alt = el('button', 'ip-alt'), swap = el('button', 'ip-swap');
    var mine = el('div', 'ip-mine'), types = el('div', 'ip-types'), file = el('input');
    var said = el('p', 'ip-said');
    said.setAttribute('role', 'status');
    said.setAttribute('data-testid', 'initials-picture-said');
    alt.type = swap.type = 'button';
    alt.setAttribute('data-testid', 'initials-picture-alt');
    swap.setAttribute('data-testid', 'initials-picture-photo');
    me.setAttribute('role', 'img');
    me.setAttribute('data-testid', 'initials-picture');
    file.type = 'file';
    file.accept = 'image/*';
    file.hidden = true;

    function changed() { show(); if (onChange) onChange(state); }
    function show() {
      var photo = !!state.own && state.photo, k = state.type || 0;
      if (photo) {
        me.innerHTML = '';
        me.style.setProperty('background', 'center/cover url(' + state.own + ')', 'important');
        me.setAttribute('aria-label', 'Your photo');
        paint(alt, state, k, 56);
        alt.setAttribute('aria-label', 'Use your initials instead');
      } else {
        paint(me, state, k, 120);
        me.setAttribute('aria-label', 'Your initials: ' + shown(state));
        if (state.own) alt.style.setProperty('background', 'center/cover url(' + state.own + ')', 'important'); else alt.style.removeProperty('background');
        alt.innerHTML = state.own ? '' : CAMERA;
        alt.setAttribute('aria-label', state.own ? 'Use your photo' : 'Use a photo of yours');
      }
      alt.classList.toggle('ip-empty', !photo && !state.own);
      swap.textContent = state.own ? 'Another photo' : 'Use a photo';
      mine.hidden = photo;
      Array.prototype.forEach.call(types.children, function (b, i) {
        paint(b, state, i, 46);
        b.setAttribute('aria-pressed', i === k ? 'true' : 'false');
      });
    }
    function slider(label, min, max, step, key, cls) {
      var l = el('label', 'ip-slide ' + cls), r = el('input');
      r.type = 'range';
      r.min = min; r.max = max; r.step = step;
      r.value = state[key];
      r.setAttribute('data-testid', 'initials-picture-' + key);
      function said() { r.setAttribute('aria-valuetext', key === 'hue' ? hueName(state.hue) : Math.round(state.size * 100) + '%'); }
      said();
      r.addEventListener('input', function () { state[key] = +r.value; said(); changed(); });
      l.appendChild(el('span', null, label));
      l.appendChild(r);
      return l;
    }
    alt.addEventListener('click', function () {
      if (state.own) { state.photo = !state.photo; changed(); } else file.click();
    });
    swap.addEventListener('click', function () { file.click(); });
    file.addEventListener('change', function () {
      var f = file.files && file.files[0];
      file.value = '';
      if (!f) return;
      said.textContent = '';
      preparePhoto(f).then(function (url) { state.own = url; state.photo = true; changed(); })
        .catch(function (e) { said.textContent = e.message; });
    });
    TYPES.forEach(function (t, i) {
      var b = el('button', 'ip-type');
      b.type = 'button';
      b.setAttribute('aria-label', 'Typeface: ' + t[0]);
      b.addEventListener('click', function () { state.type = i; changed(); });
      types.appendChild(b);
    });
    types.setAttribute('role', 'group');
    types.setAttribute('aria-label', 'Typeface');
    var typed = el('div', 'ip-typed');
    typed.appendChild(el('span', null, 'Typeface'));
    typed.appendChild(types);
    mine.appendChild(slider('Color', 0, 359, 1, 'hue', 'ip-hue'));
    mine.appendChild(slider('Size', 0.24, 0.62, 0.01, 'size', 'ip-size'));
    mine.appendChild(typed);
    other.appendChild(alt);
    other.appendChild(swap);
    row.appendChild(me);
    row.appendChild(other);
    wrap.appendChild(el('b', 'ip-label', 'Your picture'));
    wrap.appendChild(row);
    wrap.appendChild(file);
    wrap.appendChild(said);
    wrap.appendChild(mine);
    host.appendChild(wrap);
    show();
    // Drawn again once the faces are there, so the letters stand by their ink.
    if (root.document.fonts && root.document.fonts.load) {
      Promise.all(TYPES.map(function (t) {
        return root.document.fonts.load(t[2] + ' 40px ' + t[1], 'A').catch(function () {});
      })).then(show);
    }
    return { show: show };
  }

  // The middle square of a photo, upright or across.
  function middleSquare(w, h) {
    var side = Math.min(w, h);
    return { sx: (w - side) / 2, sy: (h - side) / 2, side: side };
  }

  var UNUSABLE = 'This photo can\u2019t be used here. Choose another one.';

  // A chosen photo, made here as it will be kept: its middle square, at most
  // 1024 px, so what the person sees is what is stored. One the browser
  // can't read (HEIC on some) is refused at once.
  function preparePhoto(file) {
    return new Promise(function (ok, fail) {
      var reader = new root.FileReader();
      reader.onerror = function () { fail(new Error(UNUSABLE)); };
      reader.onload = function () {
        var img = new root.Image();
        img.onerror = function () { fail(new Error(UNUSABLE)); };
        img.onload = function () {
          var w = img.naturalWidth, h = img.naturalHeight;
          if (!w || !h || Math.min(w, h) < 128) { fail(new Error(UNUSABLE)); return; }   // the server takes nothing smaller (MIN_SOURCE_DIMENSION)
          var sq = middleSquare(w, h), size = Math.min(sq.side, 1024);
          var canvas = root.document.createElement('canvas');
          canvas.width = canvas.height = size;
          var ctx = canvas.getContext('2d');
          ctx.fillStyle = '#fff';            // a transparent photo stays light, not black, as a JPEG
          ctx.fillRect(0, 0, size, size);
          ctx.drawImage(img, sq.sx, sq.sy, sq.side, sq.side, 0, 0, size, size);
          ok(canvas.toDataURL('image/jpeg', 0.92));
        };
        img.src = reader.result;
      };
      reader.readAsDataURL(file);
    });
  }

  // A chosen photo is held as a data URL; decoded here, since the page's
  // policy lets fetch() open no data: address.
  function dataUrlBlob(url) {
    var at = url.indexOf(','), head = url.slice(0, at), bin = root.atob(url.slice(at + 1));
    var bytes = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    return new root.Blob([bytes], { type: (head.match(/^data:([^;]+)/) || [])[1] || 'application/octet-stream' });
  }

  async function save(state) {
    var blob, crop;
    if (state.own && state.photo) {
      blob = dataUrlBlob(state.own);   // square already (preparePhoto)
      crop = { x: 0, y: 0, size: 1 };
    } else {
      blob = await toBlob(state, 512);
      crop = { x: 0, y: 0, size: 1 };
    }
    var form = new root.FormData();
    form.append('avatar', blob, 'picture');
    form.append('crop', JSON.stringify(crop));
    var response = await root.fetch('/api/identity/profile/avatar', {
      method: 'POST', body: form, credentials: 'same-origin', cache: 'no-store',
    });
    var body = await response.json().catch(function () { return {}; });
    if (!response.ok || body.ok === false) throw new Error(body.error || ('HTTP ' + response.status));
    noteNotKept(false);
    return body;
  }

  // Storing it in the set-up failed: the profile and the next step say so
  // once, quietly, until a picture is stored.
  var NOT_KEPT = 'autonomy.picture-not-kept';
  var NOT_KEPT_LINE = 'Your picture couldn\u2019t be saved. You can choose it again in your profile.';
  function noteNotKept(on) {
    try { if (on) root.localStorage.setItem(NOT_KEPT, '1'); else root.localStorage.removeItem(NOT_KEPT); } catch (e) { /* nothing to say then */ }
  }
  function notKept() {
    try { return root.localStorage.getItem(NOT_KEPT) === '1'; } catch (e) { return false; }
  }

  var api = { TYPES: TYPES, defaults: defaults, initials: initials, shown: shown, middleSquare: middleSquare,
    preparePhoto: preparePhoto, noteNotKept: noteNotKept, notKept: notKept, NOT_KEPT_LINE: NOT_KEPT_LINE, measure: measure, toBlob: toBlob, mount: mount, save: save };
  root.AutonomyInitialsPicture = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
