/* How much of each plan is used, at the foot of the menu; the whole of it
 * opens the Tokens app (auto-km73a, Design Studio design 4414e35e).
 *
 * It draws the operator's own rows of dashboard.harness.usage. Of a plan's
 * limits the one that runs out first counts; a plan without a 5-hour limit
 * simply has one fewer. OpenRouter stands here only when it is low. */
(function () {
  'use strict';
  var W = { name: 'Tokens', used: 'used', left: 'left', resets: 'resets', unknown: 'No reading', open: 'Open Tokens', more: 'more' };
  var LOW = 30, MOST = 3, PER = { claude: 'Claude', codex: 'Codex', grok: 'Grok' };
  var esc = function (s) { return String(s).replace(/[&<>"']/g, function (c) { return '&#' + c.charCodeAt(0) + ';'; }); };
  var number = function (v) { return v === null || v === undefined || v === '' || !isFinite(v) ? null : Number(v); };

  /* one limit: how much is left in percent, and when it resets. A reading from before its reset is about a week that is over: no reading. */
  function limit(w, now) {
    var used = w ? number(w.used_percent) : null, resets = w ? number(w.resets_at) : null;
    if (used === null || resets && resets <= now) return null;
    return { left: Math.max(0, Math.min(100, Math.round(100 - used))), resets_at: resets, minutes: number(w.window_minutes) };
  }

  /* The name its owner gave the plan, else the provider's, as the Tokens page says it. */
  var named = function (p) { return p.alias || PER[p.harness] || p.harness || ''; };

  function account(p, now) {
    if (p.harness === 'openrouter') {
      var s = p.spend || {}, ends = [number(s.limit_remaining), number(s.balance)].filter(function (v) { return v !== null; }), of = number(s.limit);
      if (!ends.length || !of) return null;
      var money = Math.max(0, Math.min.apply(null, ends)), rest = number(s.limit_remaining);
      /* spent of the limit; when the balance ends before it, only what is left can be said */
      return { name: 'OpenRouter', left: Math.min(100, Math.round(100 * money / of)), money: money, spent: rest === ends[0] && rest <= money ? Math.max(0, of - rest) : null, soon: null };
    }
    var w = p.windows || {}, l = [limit(w.short, now), limit(w.long, now)].filter(Boolean).sort(function (a, b) { return a.left - b.left; })[0];
    return { name: named(p), left: l ? l.left : null, money: null, soon: l && l.minutes && l.minutes < 1440 ? l.resets_at : null };
  }

  /* What shows: the low ones first, then in a fixed order, so that a place always means the same plan. */
  function shown(members, now) {
    var order = { claude: 0, codex: 1, grok: 2 }, rows = (members || []).map(function (m) { return m && m.payload; }).filter(Boolean);
    rows.sort(function (a, b) { return (order[a.harness] === undefined ? 9 : order[a.harness]) - (order[b.harness] === undefined ? 9 : order[b.harness]) || named(a).localeCompare(named(b)); });
    var all = rows.map(function (p) { return account(p, now); }).filter(function (a) { return a && (a.money === null || a.left < LOW); });
    if (!all.some(function (a) { return a.left !== null; })) return { rows: [], more: 0 };
    var rank = function (a) { return a.left === null ? 2 : a.left < LOW ? 0 : 1; };
    all = all.map(function (a, i) { return [a, i]; }).sort(function (x, y) { return rank(x[0]) - rank(y[0]) || x[1] - y[1]; }).map(function (x) { return x[0]; });
    return { rows: all.slice(0, MOST), more: Math.max(0, all.length - MOST) };
  }

  var saysLeft = function (a) { return a.money !== null && a.spent === null; };
  var amount = function (a) { return a.left === null ? W.unknown : a.money === null ? 100 - a.left + '%' : '$' + (saysLeft(a) ? a.money : a.spent).toFixed(2); };
  var word = function (a) { return a.left === null ? '' : ' ' + (saysLeft(a) ? W.left : W.used); };
  var time = function (t) { return new Date(t * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }); };

  /* *href*: the Tokens app, '' while it is switched off: then it is no link. */
  function html(members, now, href) {
    var s = shown(members, now), tag = href ? 'a' : 'div';
    if (!s.rows.length && !href) return '';
    var spoken = (href ? W.open + '. ' : '') + s.rows.map(function (a) { return a.name + ' ' + amount(a) + word(a); }).join(', ') + (s.more ? ', ' + s.more + ' ' + W.more : '');
    return '<div class="ug"><' + tag + ' class="ug-all" ' + (href ? 'href="' + esc(href) + '" onclick="closeSidebar()" ' : 'role="img" ') + 'aria-label="' + esc(spoken) + '"><span class="ug-row">' + (s.rows.map(function (a, i) {
      return '<span class="ug-one' + (a.left === null ? ' is-none' : a.left < LOW ? ' is-low' : '') + '"><b>' + esc(amount(a)) + (word(a) && '<span>' + word(a) + '</span>') + '</b>'
        + (saysLeft(a) ? '' : '<span class="ug-rail"><i style="width:' + (a.left === null ? 0 : 100 - a.left) + '%"></i></span>') + '<small>' + esc(a.name) + (a.soon ? '<span> \u00b7 ' + W.resets + ' ' + esc(time(a.soon)) + '</span>' : '')
        + '</small></span>';
    }).join('') || '<b class="ug-name">' + W.name + '</b>') + '</span>' + [['ug-wide', s.more], ['ug-narrow', s.more + Math.max(0, s.rows.length - 2)]].map(function (x) { return x[1] ? '<small class="ug-more ' + x[0] + '" aria-hidden="true">' + x[1] + ' ' + W.more + '</small>' : ''; }).join('') + '</' + tag + '></div>';
  }
  window.UsageInMenu = { shown: shown, html: html };
})();
