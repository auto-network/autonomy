// Where a link to a session, a design or a deck leads. The server decides
// (tools/dashboard/session_address.py, GET /api/session-address): app.js asks
// it before it opens a session whose place isn't settled. This file only
// writes addresses and asks.
(function () {
  'use strict';

  function rows() {
    try { return (window.Alpine && window.Alpine.store && window.Alpine.store('sessions')) || {}; }
    catch (_) { return {}; }
  }

  // The key session *name* has in the sessions store, when it is on *machine*
  // (a machine key or a display name): name@<key> for another machine's. A
  // name live here, on a machine none of the others is called, is our own.
  function at(name, machine) {
    if (!machine || !/^[A-Za-z0-9._-]+$/.test(name || '')) return name;
    if (/^[0-9a-f]{64}$/.test(machine)) return name + '@' + machine;
    var store = rows();
    var wanted = machine.toLowerCase();
    var key = Object.keys(store).find(function (k) {
      return k.lastIndexOf('@') > 0 && String((store[k] && store[k].machine) || '').toLowerCase() === wanted;
    });
    if (key) return name + key.slice(key.lastIndexOf('@'));
    return store[name] && store[name].isLive ? name : name + '@' + machine;
  }

  // Is *address* the key of a running session this page already lists, with no
  // namesake on another machine? The list comes from the same rows the server
  // answers from, so there is nothing to ask.
  function listed(address) {
    var store = rows();
    if (!address || !store[address] || !store[address].isLive) return false;
    var name = address.split('@')[0];
    return !Object.keys(store).some(function (k) {
      return k !== address && k.split('@')[0] === name && store[k] && store[k].isLive;
    });
  }

  // The @ stays as it is, as in the server's own addresses: readers of the path
  // (the last session reopened at start) take the name from it undecoded.
  function href(name, project) {
    return '/session/' + encodeURIComponent(project || 'session') + '/'
      + encodeURIComponent(name).replace(/%40/g, '@');
  }

  // The address in a session page's path, or ''.
  function inPath(path) {
    var m = /^\/session\/(?:[^/?#]+\/)?([^/?#]+)\/?(?:[?#]|$)/.exec(path || '');
    try { return m ? decodeURIComponent(m[1]) : ''; } catch (_) { return ''; }
  }

  // Do two addresses name one session? A bare one says nothing of its machine.
  function same(a, b) {
    if (!a || !b) return false;
    var pa = a.split('@'), pb = b.split('@');
    return pa[0] === pb[0] && (!pa[1] || !pb[1] || pa[1] === pb[1]);
  }

  // Where a design or deck this machine doesn't have is: {machine}, or
  // {message} for the page to show.
  async function findDesign(id, noun) {
    var missing = noun + ' not found';
    try {
      var res = await fetch('/api/design-address/' + encodeURIComponent(id));
      if (!res.ok) return { message: missing };
      var data = await res.json();
      if (data.places && data.places.length) return { machine: data.places[0].machine_pub };
      return { message: silent(data.unanswered, noun) || missing };
    } catch (_) { return { message: missing }; }
  }

  function silent(machines, noun) {
    if (!machines || !machines.length) return '';
    return noun + ' isn\u2019t on this machine, and ' + machines.join(' and ')
      + (machines.length > 1 ? ' aren\u2019t' : ' isn\u2019t') + ' answering right now.';
  }

  var api = { at: at, listed: listed, href: href, inPath: inPath, same: same,
    findDesign: findDesign, silent: silent };
  if (typeof window !== 'undefined') window.SessionAddress = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})();
