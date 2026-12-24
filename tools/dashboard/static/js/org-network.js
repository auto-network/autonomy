// Organization settings → Network (auto-yp8ne): the relay an organization
// uses, the speed it has there, and what went through it this month, by UTC
// day. Design da8ea4ad (revision 63bee482, the operator 2026-12-23), without
// the paying part, which waits for relays that charge. Reads
// GET /api/orgs/{slug}/network-usage ({state, relay, usage}); everything shown
// is the relay's own answer, so somebody else's relay looks the same. A relay
// that gives no numbers is named and never shown as zero.
(function () {
  'use strict';
  var api = window.AutonomyOrgSettings;
  if (!api) return;

  var DAY = 86400;
  // "page" holds the owner's own dashboard as well: both come in through the
  // same door, and the relay can't tell them apart.
  var KINDS = [['machine', 'Sync and sessions'], ['link', 'Shared links'],
    ['page', 'Pages and dashboards from outside']];

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }
  function size(bytes) {
    var units = [[1e12, ' TB'], [1e9, ' GB'], [1e6, ' MB']];
    for (var i = 0; i < units.length; i++) {
      if (bytes >= units[i][0]) {
        var n = bytes / units[i][0];
        return (n < 10 ? n.toFixed(1).replace(/\.0$/, '') : Math.round(n)) + units[i][1];
      }
    }
    return bytes > 0 ? 'Under 1 MB' : '0 MB';
  }
  var dayName = window.AutonomyDayBars.dayName;
  function sum(day) { return day.page + day.link + day.machine; }

  // Every day of this month from the first one counted, those without a row
  // as nothing sent.
  function month(usage) {
    var first = new Date(usage.today * 1000);
    first = Date.UTC(first.getUTCFullYear(), first.getUTCMonth(), 1) / 1000;
    var known = {};
    usage.days.forEach(function (d) { known[d.day] = d; });
    var days = [];
    for (var day = Math.max(first, usage.counted_since); day <= usage.today; day += DAY) {
      days.push(known[day] || { day: day, page: 0, link: 0, machine: 0 });
    }
    return { days: days, whole: usage.counted_since <= first };
  }

  function level(usage) {
    var card = el('div', 'net-level on');
    var top = el('div', 'net-level-top');
    top.appendChild(el('span', '', usage.granted ? 'Premium' : 'Standard'));
    card.appendChild(top);
    card.appendChild(el('span', '', 'Up to ' + Math.round(usage.rate_bytes / 1048576) + ' MB/s'));
    if (!usage.granted) card.appendChild(el('span', 'net-muted', 'Free'));
    var box = el('div', 'net-levels');
    box.appendChild(card);
    return box;
  }

  function used(usage) {
    var shown = month(usage), days = shown.days;
    var part = document.createDocumentFragment();
    part.appendChild(el('h3', '', shown.whole ? 'Used this month' : 'Used since ' + dayName(days[0].day)));
    var box = el('div', 'net-box'), pad = el('div', 'net-pad'), head = el('div', 'net-headrow');
    var total = days.reduce(function (s, d) { return s + sum(d); }, 0);
    var big = el('span', 'net-big', size(total));
    big.setAttribute('data-testid', 'net-total');
    var hint = el('span', 'net-muted');
    hint.setAttribute('aria-live', 'polite');
    head.appendChild(big);
    head.appendChild(hint);
    pad.appendChild(head);
    // One day alone would be one block as wide as the screen; the total says it.
    if (days.length > 1) pad.appendChild(window.AutonomyDayBars.render(days.map(function (d) {
      return { day: d.day, values: [sum(d)], text: dayName(d.day) + ', ' + size(sum(d)) };
    }), { label: 'Use by day', hint: hint }));
    box.appendChild(pad);
    KINDS.forEach(function (kind) {
      var row = el('div', 'net-kv');
      row.appendChild(el('span', '', kind[1]));
      row.appendChild(el('span', '', size(days.reduce(function (s, d) { return s + d[kind[0]]; }, 0))));
      box.appendChild(row);
    });
    part.appendChild(box);
    return part;
  }

  var WHY = {
    unknown: "This network doesn't say how much is used.",
    unreachable: "It didn't answer just now.",
    unsigned: "This computer couldn't ask how much is used. Sign in again, then try once more.",
    refused: "It didn't show this organization's use to this computer.",
  };

  function render(root, slug, answer) {
    root.replaceChildren();
    if (answer.state === 'none') {
      root.appendChild(el('div', 'mem-empty', "This organization isn't on a network."));
      return;
    }
    var line = el('div', 'net-relay');
    line.appendChild(el('strong', '', answer.relay));
    if (answer.state === 'ok') line.appendChild(el('span', 'mem-word good', 'Connected'));
    root.appendChild(line);
    if (answer.state === 'ok') {
      root.appendChild(level(answer.usage));
      root.appendChild(used(answer.usage));
      return;
    }
    root.appendChild(el('p', 'net-muted', WHY[answer.state] || WHY.unreachable));
    if (answer.state !== 'unknown') {
      var again = el('button', 'net-btn plain', 'Try again');
      again.type = 'button';
      again.addEventListener('click', function () {
        again.disabled = true;
        load(slug).then(function (next) { render(root, slug, next); },
          function () { again.disabled = false; });
      });
      root.appendChild(again);
    }
  }

  function load(slug) {
    return fetch('/api/orgs/' + encodeURIComponent(slug) + '/network-usage?days=31',
      { headers: { Accept: 'application/json' }, credentials: 'same-origin' })
      .then(function (res) {
        if (!res.ok) throw new Error("The network's use couldn't be read.");
        return res.json();
      });
  }

  api.register({
    id: 'network',
    label: 'Network',
    windowTitle: 'Network',
    order: 25,
    render: function (slug) {
      return load(slug).then(function (answer) {
        var root = el('section', 'net');
        root.setAttribute('data-testid', 'org-network');
        render(root, slug, answer);
        return root;
      });
    },
  });
})();
