// Organization settings → Workspace access: how far the person trusts this
// organization's workspaces, on all of their computers
// (agents/organization_trust.py). GET and PUT /api/orgs/{slug}/trust
// ({full}); the tapped choice shows once it is stored.
(function () {
  'use strict';
  var api = window.AutonomyOrgSettings;
  if (!api) return;

  function choices(name) {
    return [
      [false, 'Sandboxed', 'Your sessions run in ' + name + '\u2019s workspaces, separate from the rest of your computer.'],
      [true, 'Full trust', name + '\u2019s members can define workspaces with full access to your computer, including Docker in Docker and your keys.'],
    ];
  }

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }

  function ask(slug, full) {
    var put = full !== undefined;
    return fetch('/api/orgs/' + encodeURIComponent(slug) + '/trust', put
      ? { method: 'PUT', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ full: full }) }
      : { credentials: 'same-origin', headers: { Accept: 'application/json' } })
      .then(function (res) {
        return res.json().catch(function () { return {}; }).then(function (body) {
          if (!res.ok) throw new Error(body.error || (put ? 'That wasn’t saved. Try again.' : 'This couldn’t be read.'));
          return body;
        });
      });
  }

  function render(root, slug, now, said) {
    root.replaceChildren();
    var box = el('div', 'net-levels');
    choices(now.name || slug).forEach(function (choice) {
      var on = now.full === choice[0];
      var card = el('button', 'net-level' + (on ? ' on' : ''));
      card.type = 'button';
      card.setAttribute('aria-pressed', on ? 'true' : 'false');
      card.setAttribute('data-testid', 'trust-' + (choice[0] ? 'full' : 'sandboxed'));
      card.appendChild(el('strong', '', choice[1]));
      card.appendChild(el('span', 'net-muted', choice[2]));
      card.addEventListener('click', function () {
        if (on) return;
        root.querySelectorAll('button').forEach(function (b) { b.disabled = true; });
        ask(slug, choice[0]).then(function (next) { render(root, slug, next, 'Saved'); },
          function (error) { render(root, slug, now, error.message); });
      });
      box.appendChild(card);
    });
    root.appendChild(box);
    var line = el('p', 'net-muted', said || '');
    line.setAttribute('role', 'status');
    root.appendChild(line);
  }

  api.register({
    id: 'access',
    label: 'Workspace access',
    windowTitle: 'Workspace access',
    order: 27,
    render: function (slug) {
      return ask(slug).then(function (now) {
        var root = el('section', 'net');
        render(root, slug, now);
        return root;
      });
    },
  });
})();
