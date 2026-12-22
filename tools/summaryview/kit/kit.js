/* Summary kit runtime — the only script a generated summary page runs.
 *
 * It runs inside a sandboxed, opaque-origin iframe (sandbox="allow-scripts",
 * no allow-same-origin) under a CSP that admits only this script by nonce and
 * forbids every network fetch. Model output is never script: it is k-* markup,
 * and this file gives that markup its behaviour.
 *
 * Talking to the dashboard is by postMessage only, and the parent treats every
 * message as untrusted: it validates the reference before navigating and never
 * sends an answer on its own (an option tap only fills the composer).
 */
(function () {
  'use strict';
  var AGED_KEEP = 3; // done items beyond this many age off behind a toggle
  var parentPost = function (msg) { try { window.parent.postMessage(msg, '*'); } catch (e) { /* ignore */ } };

  function txt(el) { return (el.textContent || '').replace(/\s+/g, ' ').trim(); }
  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }

  function enhanceSections(root) {
    root.querySelectorAll('k-section').forEach(function (s) {
      if (s.querySelector(':scope > .k-sec-head')) return;
      var head = el('div', 'k-sec-head');
      head.setAttribute('role', 'button'); head.tabIndex = 0;
      head.appendChild(el('span', 'k-caret', '▾'));
      head.appendChild(el('span', null, s.getAttribute('title') || ''));
      var body = el('div', 'k-sec-body');
      while (s.firstChild) body.appendChild(s.firstChild);
      s.appendChild(head); s.appendChild(body);
      if (s.hasAttribute('collapsed')) s.setAttribute('data-collapsed', '');
      head.addEventListener('click', function () { s.toggleAttribute('data-collapsed'); });
    });
  }

  function enhanceLists(root) {
    root.querySelectorAll('k-item').forEach(function (it) {
      if (it.querySelector(':scope > k-detail')) it.setAttribute('data-has-detail', '');
    });
    root.querySelectorAll('k-list').forEach(function (list) {
      var done = Array.prototype.filter.call(list.children, function (c) {
        return c.tagName === 'K-ITEM' && c.getAttribute('state') === 'done';
      });
      if (done.length <= AGED_KEEP || list.querySelector(':scope > .k-aged')) return;
      var aged = done.slice(0, done.length - AGED_KEEP);
      aged.forEach(function (a) { a.setAttribute('data-aged', ''); });
      var t = el('div', 'k-aged', aged.length + ' earlier done ▸');
      t.setAttribute('role', 'button');
      t.addEventListener('click', function () {
        var on = list.toggleAttribute('data-show-aged');
        t.textContent = aged.length + (on ? ' earlier done ▾' : ' earlier done ▸');
      });
      list.insertBefore(t, list.firstChild);
    });
  }

  function enhanceProgress(root) {
    root.querySelectorAll('k-progress').forEach(function (p) {
      if (p.querySelector(':scope > .k-prog-bar')) return;
      var v = Math.max(0, Math.min(100, parseInt(p.getAttribute('value') || '0', 10) || 0));
      var label = el('div', 'k-prog-label');
      label.appendChild(el('span', null, p.getAttribute('label') || txt(p)));
      label.appendChild(el('span', null, v + '%'));
      var bar = el('div', 'k-prog-bar'); var fill = el('i'); fill.style.width = v + '%'; bar.appendChild(fill);
      p.textContent = ''; p.appendChild(label); p.appendChild(bar);
    });
  }

  function enhanceFacts(root) {
    root.querySelectorAll('k-fact').forEach(function (f) {
      if (f.querySelector(':scope > .k-label')) return;
      var v = el('span', 'k-value'); while (f.firstChild) v.appendChild(f.firstChild);
      f.appendChild(el('span', 'k-label', f.getAttribute('label') || '')); f.appendChild(v);
    });
    root.querySelectorAll('k-event').forEach(function (e) {
      if (e.getAttribute('at') && !e.querySelector(':scope > .k-at')) e.insertBefore(el('span', 'k-at', e.getAttribute('at')), e.firstChild);
    });
  }

  function enhanceTabs(root) {
    root.querySelectorAll('k-tabs').forEach(function (tabs) {
      if (tabs.querySelector(':scope > .k-tab-bar')) return;
      var panes = Array.prototype.filter.call(tabs.children, function (c) { return c.tagName === 'K-TAB'; });
      var bar = el('div', 'k-tab-bar');
      panes.forEach(function (pane, i) {
        var b = el('span', null, pane.getAttribute('label') || ('Tab ' + (i + 1)));
        b.setAttribute('role', 'tab');
        b.addEventListener('click', function () {
          panes.forEach(function (p, j) { p.toggleAttribute('data-active', i === j); bar.children[j].toggleAttribute('data-active', i === j); });
        });
        bar.appendChild(b);
      });
      tabs.insertBefore(bar, tabs.firstChild);
      if (panes[0]) { panes[0].setAttribute('data-active', ''); bar.children[0].setAttribute('data-active', ''); }
    });
  }

  function enhanceOptions(root) {
    root.querySelectorAll('k-option').forEach(function (o) { o.setAttribute('role', 'button'); o.tabIndex = 0; });
    root.querySelectorAll('k-ref').forEach(function (r) { r.setAttribute('role', 'link'); r.tabIndex = 0; });
  }

  function enhanceToggle(root) {
    var t = root.querySelector('k-toggle');
    if (!t || document.querySelector('.k-toggle-bar')) return;
    var views = Array.prototype.filter.call(t.children, function (c) { return c.tagName === 'K-VIEW'; });
    var bar = el('div', 'k-toggle-bar'); bar.setAttribute('role', 'tablist');
    views.forEach(function (v, i) {
      var b = el('button', null, v.getAttribute('label') || ('View ' + (i + 1)));
      b.type = 'button'; b.setAttribute('role', 'tab');
      b.addEventListener('click', function () {
        views.forEach(function (w, j) { w.toggleAttribute('data-active', i === j); bar.children[j].setAttribute('aria-selected', i === j ? 'true' : 'false'); });
        window.scrollTo(0, 0);
      });
      bar.appendChild(b);
    });
    document.body.insertBefore(bar, document.body.firstChild);
    if (views[0]) bar.children[0].click();
    // Fade away while reading down; return on scroll up or at the top.
    var lastY = 0;
    window.addEventListener('scroll', function () {
      var y = window.scrollY || 0;
      if (y < 24 || y < lastY - 4) bar.removeAttribute('data-hidden');
      else if (y > lastY + 4) bar.setAttribute('data-hidden', '');
      lastY = y;
    }, { passive: true });
  }

  function enhanceStacks(root) {
    root.querySelectorAll('k-stack').forEach(function (st) {
      if (st.querySelector(':scope > .k-stack-track')) return;
      var cards = Array.prototype.filter.call(st.children, function (c) { return c.tagName === 'K-CARD'; });
      var track = el('div', 'k-stack-track');
      cards.forEach(function (c) { track.appendChild(c); });
      if (st.getAttribute('title')) st.appendChild(el('div', 'k-stack-title', st.getAttribute('title')));
      st.appendChild(track);
      if (cards.length > 1) {
        var dots = el('div', 'k-dots');
        cards.forEach(function (_, i) { var d = el('i'); if (!i) d.setAttribute('data-on', ''); dots.appendChild(d); });
        st.appendChild(dots);
        track.addEventListener('scroll', function () {
          var w = cards[0].getBoundingClientRect().width + 10, k = Math.round(track.scrollLeft / w);
          Array.prototype.forEach.call(dots.children, function (d, i) { d.toggleAttribute('data-on', i === k); });
        }, { passive: true });
      }
    });
  }

  function enhance() {
    var root = document.body;
    enhanceSections(root); enhanceLists(root); enhanceProgress(root);
    enhanceFacts(root); enhanceTabs(root); enhanceOptions(root);
    enhanceStacks(root); enhanceToggle(root);
  }

  document.addEventListener('click', function (ev) {
    var t = ev.target;
    var opt = t.closest && t.closest('k-option');
    if (opt) {
      var q = opt.closest('k-question');
      if (q) q.querySelectorAll('k-option').forEach(function (o) { o.removeAttribute('data-picked'); });
      opt.setAttribute('data-picked', '');
      parentPost({ type: 'kit:answer', question: q ? q.id : '', ask: q ? txt(q.querySelector('k-ask') || q) : '',
        text: opt.getAttribute('value') || txt(opt) });
      return;
    }
    var ref = t.closest && t.closest('k-ref');
    if (ref) { parentPost({ type: 'kit:open', kind: ref.getAttribute('kind') || '', ref: ref.getAttribute('ref') || '' }); return; }
    var item = t.closest && t.closest('k-item[data-has-detail]');
    if (item && !t.closest('k-detail')) item.toggleAttribute('data-open');
  });
  document.addEventListener('keydown', function (ev) {
    if ((ev.key === 'Enter' || ev.key === ' ') && ev.target && ev.target.click) { ev.preventDefault(); ev.target.click(); }
  });

  enhance();
  parentPost({ type: 'kit:ready', height: document.documentElement.scrollHeight });
})();
