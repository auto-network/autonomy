// Network use: is anybody using the network, does it work, is there room.
// Reads GET /api/network-use. Nobody is named, and what isn't known is said as
// such, never shown as zero.
(function () {
  'use strict';

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }
  function count(n) { return Number(n).toLocaleString('en-US'); }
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
  function sum(days, field) { return days.reduce(function (s, d) { return s + d[field]; }, 0); }

  function headline(use) {
    var n = use.people_today;
    if (n === 0) return 'Nobody has used the network today yet.';
    if (n === 1 && use.new_today) return '1 person used the network today, for the first time.';
    return count(n) + (n === 1 ? ' person' : ' people') + ' used the network today'
      + (use.new_today ? ', ' + count(use.new_today) + ' of them new.' : '.');
  }

  function week(use) {
    var text = count(use.new_week) + ' joined in the last seven days';
    return text + (use.new_week_before === null ? '.'
      : ', ' + count(use.new_week_before) + ' in the seven before.');
  }

  // What it means for people when a part is silent, by the API's names.
  var SILENT = {
    'The website': "The website doesn't open right now.",
    'The registry': "New people can't register right now.",
    'The relay': "Links and dashboards can't be reached from outside right now.",
  };

  function works(parts) {
    // null: it couldn't be asked from here, which says nothing about it.
    var asked = parts.filter(function (p) { return p.answers !== null; });
    var unsure = asked.length === parts.length ? []
      : [el('p', '', 'Not everything could be checked from this computer.')];
    var silent = asked.filter(function (p) { return !p.answers; });
    if (!silent.length) return unsure.length ? unsure : [el('p', '', 'The network is up.')];
    if (silent.length === parts.length) {
      return [el('p', 'nu-bad', "Nothing answers this computer. Either the network is down, or this computer's own connection is.")];
    }
    var lines = silent.filter(function (p) { return SILENT[p.name]; }).map(function (p) { return SILENT[p.name]; });
    var servers = parts.filter(function (p) { return p.name === 'A name server'; });
    var gone = servers.filter(function (p) { return p.answers === false; });
    if (gone.length) {
      lines.push(gone.length === servers.length ? "People's addresses can't be looked up right now."
        : "One of the servers that look up addresses doesn't answer."
          + (servers.some(function (p) { return p.answers; }) ? ' The other one still does.' : ''));
    }
    return lines.map(function (line) { return el('p', 'nu-bad', line); }).concat(unsure);
  }

  var WHY = {
    signed_out: "This computer isn't connected to the network yet. Unlock the dashboard, then try again.",
    not_operator: "This network doesn't show its numbers to your organization.",
    refused: "The network didn't accept this computer's question. Unlock the dashboard, then try again.",
    older: "This network doesn't count people yet.",
    unreachable: "The network didn't answer, so there are no numbers just now. That doesn't mean nobody is there.",
  };

  function bars(use) {
    var name = window.AutonomyDayBars.dayName;
    var box = el('div', 'net-box'), pad = el('div', 'net-pad');
    var hint = el('p', 'nu-say nu-day');
    hint.setAttribute('data-testid', 'nu-day');
    pad.appendChild(hint);
    var days = use.days.map(function (d) {
      return { day: d.day, values: [d.people - d.new, d.new],
        text: name(d.day) + ': ' + count(d.people) + (d.people === 1 ? ' person' : ' people')
          + (d.new ? ', ' + count(d.new) + ' of them new' : '') };
    });
    hint.textContent = days[days.length - 1].text;
    pad.appendChild(window.AutonomyDayBars.render(days, { label: 'People by day', hint: hint }));
    var keys = el('div');
    keys.style.marginTop = '.6rem';
    [['', 'Were here before'], ['second', 'New that day']].forEach(function (k) {
      var key = el('span', 'nu-key');
      key.appendChild(el('i', k[0]));
      key.appendChild(el('span', '', k[1]));
      keys.appendChild(key);
    });
    pad.appendChild(keys);
    box.appendChild(pad);
    return box;
  }

  function rows(list) {
    var box = el('div', 'net-box');
    list.forEach(function (one) {
      var row = el('div', 'net-kv');
      row.appendChild(el('span', '', one[0]));
      row.appendChild(el('span', '', one[1]));
      box.appendChild(row);
    });
    return box;
  }

  function places(certificates, use) {
    var list = [], c = certificates;
    if (c && c.complete) {
      list.push(['Certificates free this week', count(c.free) + ' of ' + count(c.limit)]);
      if (c.waiting_at_most !== null) {
        list.push(['Waiting for a certificate', c.waiting_at_most ? 'At most ' + count(c.waiting_at_most) : 'Nobody']);
      }
    } else {
      list.push(['Certificates free this week', 'Not known just now']);
    }
    if (use) {
      list.push(['Turned away because it was full, this week',
        use.turned_away_week ? count(use.turned_away_week) + ' times' : 'Nobody']);
      [['disk_pct', "The server's disk"], ['mailbox_pct', 'Space for data waiting to be delivered']].forEach(function (r) {
        if (use.room[r[0]] >= 67) list.push([r[1], use.room[r[0]] + '% full']);
      });
    }
    return rows(list);
  }

  function render(root, answer) {
    var use = answer.use, name = window.AutonomyDayBars.dayName;
    root.replaceChildren();
    if (use) {
      root.appendChild(el('h1', '', headline(use)));
      var now = use.connected_now === null ? '' : ' ' + count(use.connected_now) + ' connected in this hour.';
      if (use.new_since_then || use.connected_now) root.appendChild(el('p', 'nu-say', count(use.new_since_then) + ' joined since ' + name(use.new_since) + '.' + now));
      if (use.new_week || use.new_week_before) root.appendChild(el('p', '', week(use)));
      if (use.orgs_today) root.appendChild(el('p', '', 'Organizations connected today: ' + count(use.orgs_today) + '.'));
      root.appendChild(el('p', '', 'Not counted: people who chose “This computer only”, people who only joined somebody’s organization, and us.'));
    } else {
      root.appendChild(el('h1', '', 'No numbers just now'));
      root.appendChild(el('p', 'nu-say', WHY[answer.state] || WHY.unreachable));
    }
    works(answer.parts).forEach(function (line) { root.appendChild(line); });
    // One day alone is the sentence at the top already.
    if (use && use.days.length > 1 && sum(use.days, 'people')) {
      root.appendChild(el('h2', '', 'Day by day'));
      root.appendChild(bars(use));
    }
    root.appendChild(el('h2', '', 'Room for new people'));
    root.appendChild(places(answer.certificates, use));
    if (use && use.days.length) {
      root.appendChild(el('h2', '', 'What went through since ' + name(use.days[0].day)));
      root.appendChild(rows([
        ['Sent', size(sum(use.days, 'bytes'))],
        ['Shared links opened', count(sum(use.days, 'links'))],
        ['Connections to pages and dashboards', count(sum(use.days, 'pages'))],
      ]));
      root.appendChild(el('p', 'nu-note', 'A day here begins at midnight UTC. What we send ourselves is in “Sent”.'));
    }
  }

  window.networkUsePage = function () {
    return {
      async init() {
        document.title = 'Network use — Autonomy';
        var header = document.querySelector('header'), root = this.$refs.body;
        if (header) header.classList.add('app-topbar-active');
        try {
          var reply = await fetch('/api/network-use', { credentials: 'same-origin' });
          if (!reply.ok) throw new Error(String(reply.status));
          render(root, await reply.json());
        } catch (_) {
          root.replaceChildren(el('p', 'nu-say', "The numbers couldn't be read. Try again in a moment."));
        }
      },
    };
  };
})();
