/* Registering with auto.network: the one place it is offered.
 *
 * Registration is optional (operator, 2026-11-30). Nothing in onboarding
 * needs it: identity, passkey or password, the organization step and the
 * assistant all work on this computer alone. What it gives is the public
 * side: a real address through the relay and links other people can open.
 * Every caller that wants it goes through one function,
 *
 *   window.AutonomyRegistry.offer({ reason }) → Promise<'chosen' | 'declined' | 'back'>
 *
 * so the designed explainer (the onboarding redesign owns its look) replaces
 * this plain screen without touching a caller. 'chosen' means the person
 * registered and it succeeded; 'back' means Go back, also after a cancelled
 * unlock (nothing recorded, the caller stays where it asked); 'declined'
 * means Continue without it after a failure, which is recorded only for
 * somebody who wasn't connected before. A failure is one plain state with
 * Try again and Continue without it, never a code: the real failure sits
 * under Technical detail.
 *
 * Registering is a sign-in's registry work (personal registration, serving
 * credential, binding renewal), so it needs the root: the standard unlock
 * dialog opens it, the sign-on phases run with the registry, and the seed is
 * zeroed before anything is submitted.
 *
 * The answer is remembered (auto-m2op1): Confirm records opted_in before the
 * registration runs, and Continue without it (after a failure) records
 * declined, in the personal store through /api/network/registration-choice.
 * Every later sign-in reads it, so a person who declined is never registered
 * and never shown a registry failure; Go back and a cancelled unlock record
 * nothing.
 */
(function () {
  'use strict';
  if (window.AutonomyRegistry) return;

  var REGISTRY_STEPS = ['binding', 'serve-cert', 'checkpoint'];
  // What the person was doing when the offer opened, said as the screen's
  // kicker; the full sentence fragments are gone (operator, Mac run 5).
  var REASONS = {
    reach: 'To reach this dashboard from anywhere',
    invite: 'To invite people from other computers',
    link: 'To share a link other people can open',
    computer: 'To add another of your computers',
  };
  // Why it is needed, where the person may have chosen "this computer only".
  var WHY = { computer: 'Your computers reach each other through auto.network, so adding one needs it.' };
  // The reasons the stored choice knows (network_registration_choice.py).
  var STORED = { reach: 'reach', invite: 'invite', link: 'link', computer: 'invite' };

  // What registering provides, each with its icon (merged design ab56bcb8,
  // "Connect beyond this machine").
  var FEATURES = [
    ['M3 5h12v9H3zM6.5 17h5M16.5 9.5h4.5v10H16.5z', 'Reach your dashboards from anywhere'],
    ['M7 9.5a2.6 2.6 0 1 0 0-5.2 2.6 2.6 0 0 0 0 5.2zM17 9.5a2.6 2.6 0 1 0 0-5.2 2.6 2.6 0 0 0 0 5.2zM2.5 19c.6-2.8 2.4-4.4 4.5-4.4s3.9 1.6 4.5 4.4M12.5 19c.6-2.8 2.4-4.4 4.5-4.4s3.9 1.6 4.5 4.4M10 7h4', 'Stay in sync with your organization'],
    ['M6 3h8l4 4v14H6zM14 3v4h4M9.5 15.5l5-3M9.5 12.5l5 3', 'Share notes, slides, designs and entire folders'],
    ['M3 3.5h18v6H3zM3 14.5h18v6H3zM6.5 6.5h.01M6.5 17.5h.01M10 6.5h5M10 17.5h5', 'Run sessions on shared computers'],
  ];
  // These words are settled. Don't change them without asking.
  var PRIVACY = [
    ['End-to-end encrypted', 'None of your traffic can be seen by the relay.'],
    ['Direct connectivity preferred', 'Connections are established directly between your machines whenever possible, bypassing the relay.'],
    ['Privacy protected', 'Only your IP address and domain name can be seen by the relay server.'],
    ['No PII or tracking', 'Only your total network bandwidth is recorded, for billing.'],
  ];
  var MARK = '<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M6.5 28 L16 4.5 L25.5 28" fill="none" ' +
    'stroke="currentColor" stroke-width="3.2"/><path d="M10.6 20 H21.4" stroke="currentColor" stroke-width="2.6"/></svg>';
  var LOCK = '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.9" aria-hidden="true">' +
    '<rect x="5" y="10.5" width="14" height="10" rx="2"/><path d="M8 10.5V7.5a4 4 0 0 1 8 0v3"/></svg>';
  function featureHtml(f) {
    return '<div class="ro-feat"><span class="ro-icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
      'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="' + f[0] + '"/></svg></span>' +
      '<b>' + f[1] + '</b></div>';
  }

  // Ceremony modules and the network come through here, so a test can
  // substitute them.
  var deps = {
    load: function (path) { return import(path); },
    fetch: function (url, opts) { return window.fetch(url, opts); },
  };

  // Record the person's answer. Throws when it was not stored, so Confirm
  // never runs on an unrecorded choice.
  async function recordChoice(choice, reason) {
    var body = { choice: choice };
    if (STORED[reason]) body.reason = STORED[reason];
    var response = await deps.fetch('/api/network/registration-choice', {
      method: 'POST', cache: 'no-store', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    var payload = await response.json().catch(function () { return {}; });
    if (!response.ok || payload.ok === false) {
      throw new Error('could not record the registration choice: ' + (payload.error || response.status));
    }
    return payload;
  }

  function esc(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  // Run the sign-on phases with the registry under a freshly opened root.
  // Returns the registry steps that failed (empty when registered), or null
  // when the person cancelled the unlock.
  //
  // With `org`, an organization founded on this computer is registered in the
  // same unlock, with its first member record (founding.js).
  async function register(reason, org) {
    var openRoot = (await deps.load('/static/js/ceremony/open-root.js')).openRoot;
    // Only the password here: during onboarding the passkey does not exist
    // yet (it is made in Secure your account, on the new address).
    var opened = await openRoot({ title: 'Connect with the Autonomy Network',
      detail: 'Enter your password to connect this dashboard.' });
    if (!opened) return null;
    var phases = await deps.load('/static/js/ceremony/signon-phases.js');
    var prepared;
    var orgSeed = null;
    try {
      if (org && org !== 'personal') orgSeed = new Uint8Array(opened.seed);
      await recordChoice('opted_in', reason);
      var encrypted = await phases.fetchPreparation(window.fetch.bind(window));
      prepared = await phases.prepareSignon(opened.seed, encrypted, window.AutonomyNetworkSession,
        { registry: true });
    } catch (e) {
      if (orgSeed) orgSeed.fill(0);
      throw e;
    } finally {
      if (opened.seed) opened.seed.fill(0);
      opened.seed = null;
      opened.signingKey = null;
    }
    try {
      var report = await phases.submitSignon(prepared, window.fetch.bind(window));
      var failed = report.failed.filter(function (f) { return REGISTRY_STEPS.indexOf(f.step) >= 0; });
      if (failed.length || !orgSeed) return failed;
      var founding = await deps.load('/static/js/ceremony/founding.js');
      var seed = orgSeed;
      var result = await founding.registerFoundedOrganizationLater({
        org: org, openRoot: async function () { return { seed: seed }; },
        transport: { fetch: function (route, options) { return window.fetch(route, options); } },
        session: window.AutonomyNetworkSession,
      });
      return result.setup.ready ? [] : result.setup.failed;
    } finally {
      if (orgSeed) orgSeed.fill(0);
    }
  }

  // Whether the person said yes before (creating an organization then
  // registers it too). What can't be read is no yes.
  async function saidYes() {
    try {
      var response = await deps.fetch('/api/network/registration-choice', { cache: 'no-store', credentials: 'same-origin' });
      return response.ok && (await response.json()).registry === true;
    } catch (e) { return false; }
  }

  // Whether the person is registered already, whatever they said since; only
  // a readable no counts as "not yet".
  async function notRegisteredYet() {
    try {
      var response = await deps.fetch('/api/network/registration-choice', { cache: 'no-store', credentials: 'same-origin' });
      return response.ok && (await response.json()).bound === false;
    } catch (e) { return false; }
  }

  // The person themselves: connected already, or asked for it now. What can't
  // be read is asked: registering twice is registering once.
  async function ensurePerson(opts) {
    try {
      var response = await deps.fetch('/api/network/registration-choice', { cache: 'no-store', credentials: 'same-origin' });
      var now = response.ok ? await response.json() : {};
      if (now.registry === true && now.bound === true) return true;
    } catch (e) { /* asked */ }
    return (await offer({ reason: opts.reason })) === 'chosen';
  }

  // Registered is not all: this computer also needs its permit to serve the
  // organization's links. It is missing when the registration's last steps
  // failed, and on the person's other computers until their next sign-in.
  // Unreadable: go on, the link itself then says what is wrong.
  async function permitted(org) {
    try {
      var response = await deps.fetch('/api/vault/organizations', { cache: 'no-store', credentials: 'same-origin' });
      var entry = ((await response.json()).organizations || []).find(function (o) { return o.org === org; });
      return !response.ok || !entry || entry.serve_cert === 'ok' || /^unreadable/.test(String(entry.serve_cert));
    } catch (e) { return true; }
  }

  // Those steps now, as the next sign-in would do them, before anything is
  // signed. False when the person cancels the unlock.
  async function finish(org) {
    var openRoot = (await deps.load('/static/js/ceremony/open-root.js')).openRoot;
    var opened = await openRoot({ title: 'Finish connecting this organization',
      detail: 'Enter your password. After this you can invite or share from this computer.' });
    if (!opened) return false;
    try {
      var founding = await deps.load('/static/js/ceremony/founding.js');
      var setup = await founding.finishFoundedOrganization({ org: org, personalRootSeed: opened.seed,
        transport: { fetch: function (route, options) { return window.fetch(route, options); } },
        session: window.AutonomyNetworkSession });
      if (setup.ready) return true;
      console.warn('[registry-offer]', JSON.stringify(setup.failed));
    } catch (e) {
      console.warn('[registry-offer]', (e && e.message) || e);
    } finally {
      if (opened.seed) opened.seed.fill(0);
      opened.signingKey = null;
    }
    throw new Error('auto.network didn\u2019t finish connecting this organization. Nothing was signed. Try again in a moment.');
  }

  // Before something other people need the organization for (an invitation):
  // true when it is registered, else what the person answers now. Nothing is
  // signed or stored before the answer. For somebody's own area ('personal')
  // the same about themselves. What can't be read is never taken for "not
  // registered": a Not now is stored and counts for every later sign-in.
  async function ensureOrganization(opts) {
    var response = await deps.fetch('/api/network/binding?org=' + encodeURIComponent(opts.org),
      { cache: 'no-store', credentials: 'same-origin' });
    var own = opts.org === 'personal';
    if (response.ok) return own || (await permitted(opts.org)) || finish(opts.org);
    if (response.status !== 404) {
      throw new Error('This dashboard could not read whether ' + (own ? 'you are' : 'the organization is') + ' registered. Try again.');
    }
    return (await offer(opts)) === 'chosen';
  }

  // An organization's own key stays on the computer it was created on, and only
  // it can register the organization. From there the registration reaches the
  // person's other computers by itself. Unreadable: the offer goes on, and a
  // failure shows as one.
  async function createdElsewhere(org) {
    try {
      var response = await deps.fetch('/api/network/org-key?org=' + encodeURIComponent(org),
        { cache: 'no-store', credentials: 'same-origin' });
      return response.status === 404;
    } catch (e) { return false; }
  }

  // Said instead of the offer; nothing is asked and no choice is recorded.
  function sayElsewhere() {
    return new Promise(function (resolve) {
      var existing = document.getElementById('registry-offer');
      if (existing) existing.remove();
      var el = document.createElement('div');
      el.id = 'registry-offer';
      el.className = 'ob-theme';
      el.setAttribute('data-testid', 'registry-offer-elsewhere');
      el.innerHTML = '<div class="ob-screen"><div class="ob-top"><span class="ob-imprint">' + MARK + ' Autonomy</span></div>' +
        '<div class="ob-body"><h1 class="ob-title">Do this once on the computer where you created it</h1>' +
        '<p class="ob-lede">This organization was created on another of your computers. Invite someone or share a link from there once; after that you can do it from here too.</p>' +
        '<div class="ob-actions"><button data-testid="registry-offer-elsewhere-ok" class="ob-btn">OK</button></div></div></div>';
      el.querySelector('button').addEventListener('click', function () { el.remove(); resolve('declined'); });
      document.body.appendChild(el);
    });
  }

  function offer(opts) {
    var org = opts && opts.org;
    if (!org || org === 'personal') return ask(opts);
    return createdElsewhere(org).then(function (elsewhere) { return elsewhere ? sayElsewhere() : ask(opts); });
  }

  function ask(opts) {
    opts = opts || {};
    return new Promise(function (resolve) {
      var existing = document.getElementById('registry-offer');
      if (existing) existing.remove();
      var el = document.createElement('div');
      el.id = 'registry-offer';
      el.setAttribute('data-testid', 'registry-offer');
      document.body.appendChild(el);
      var state = { busy: false, failures: null };

      async function done(choice, record) {
        if (record) {
          // A no sticks: every later sign-in reads it. A choice that could
          // not be stored still closes the offer; the person is not
          // registered either way, and the next offer asks again.
          try { await recordChoice('declined', opts.reason); }
          catch (e) { console.warn('[registry-offer]', (e && e.message) || e); }
        }
        el.remove();
        resolve(choice);
      }

      function render() {
        var failed = state.failures && state.failures.length;
        // The network's own answer that it takes nobody new: trying again changes nothing.
        var closed = failed && state.failures.some(function (f) { return f.reason === 'no-new-organizations'; });
        // A failure thrown while an organization registers names none.
        var own = failed && state.failures.some(function (f) { return (f.org || (opts.org || 'personal')) === 'personal'; });
        var body = closed ? '<h1 class="ob-title" data-testid="registry-offer-closed">Autonomy Network isn\u2019t taking new ' +
          (own ? 'people yet' : 'organizations right now') + '.</h1>' : failed
          ? (state.failures.some(function (f) { return f.step === 'registration' || f.step === 'binding'; })
            ? '<h1 class="ob-title">Not registered yet</h1>' +
              '<p class="ob-lede">' + (state.failures.some(function (f) { return f.reached === true; })
                ? 'Autonomy Network refused the registration.' : 'auto.network couldn’t be reached from this computer.') + '</p>'
            : '<h1 class="ob-title">Not finished yet</h1>' +
              '<p class="ob-lede">It is registered, but auto.network didn’t finish connecting it.</p>') +
            '<details class="ob-tech"><summary>Technical detail</summary>' +
            '<ul data-testid="registry-offer-detail">' +
            state.failures.map(function (f) {
              return '<li>' + esc((f.step || '') + (f.org ? ' (' + f.org + ')' : '') + ': ' + (f.error || 'unknown')) + '</li>';
            }).join('') + '</ul></details>'
          : (REASONS[opts.reason] ? '<p class="ob-kick">' + esc(REASONS[opts.reason]) + '</p>' : '') +
            '<h1 class="ob-title">Connect with the Autonomy Network relay</h1>' +
            (WHY[opts.reason] ? '<p class="ob-lede">' + esc(WHY[opts.reason]) + '</p>' : '') +
            '<div class="ro-feats">' + FEATURES.map(featureHtml).join('') + '</div>' +
            '<h2 class="ro-head">Privacy</h2><dl class="ro-priv" data-testid="registry-offer-privacy">' + PRIVACY.map(function (p) {
              return '<dt>' + p[0] + '</dt><dd>' + p[1] + '</dd>'; }).join('') + '</dl>';
        var primary = failed ? 'Try again' : 'Confirm';
        var secondary = failed ? 'Continue without it' : 'Go back';
        el.className = 'ob-theme';
        el.innerHTML =
          '<div class="ob-screen"><div class="ob-top"><span class="ob-imprint">' + MARK + ' Autonomy</span>' +
          (opts.count ? '<span class="wk-count">' + esc(opts.count) + '</span>' : '') + '</div>' +
          '<div class="ob-body">' + body +
          '<div class="ob-actions">' + (closed ? '<button data-testid="registry-offer-decline" class="ob-btn">' + (own ? 'Go on without it' : 'Close') + '</button>' :
          '<button data-testid="registry-offer-register" class="ob-btn"' +
          (state.busy ? ' disabled' : '') + '>' + (state.busy ? 'Connecting&hellip;' : primary) + '</button>' +
          '<button data-testid="registry-offer-decline" class="ob-link ob-secondary">' + secondary + '</button>') +
          '</div></div></div>';
        // Go back returns to where it was asked, with nothing recorded. After
        // a failure the no is recorded when the person's own registration
        // failed and they had none before. Whoever is connected stays so,
        // whatever failed, and the caller goes on without it.
        el.querySelector('[data-testid="registry-offer-decline"]').addEventListener('click', function () {
          if (!state.busy) done(failed ? 'declined' : 'back', own && state.newcomer);
        });
        if (closed) return;
        el.querySelector('[data-testid="registry-offer-register"]').addEventListener('click', async function () {
          if (state.busy) return;
          state.busy = true;
          render();
          var failures;
          try {
            failures = await register(opts.reason, opts.org);
          } catch (e) {
            failures = [{ step: 'registration', error: (e && e.message) || String(e), reason: e && e.refusal, reached: e && e.reached }];
          }
          if (failures && failures.length) state.newcomer = await notRegisteredYet();
          state.busy = false;
          // Unlock cancelled: back to what stood there. After a failure that is
          // the failure, since the yes is recorded by then and Go back takes
          // none back.
          if (failures === null) { render(); return; }
          if (!failures.length) { done('chosen'); return; }
          state.failures = failures;
          render();
        });
      }
      render();
    });
  }

  window.AutonomyRegistry = { offer: offer, saidYes: saidYes,
    ensureOrganization: ensureOrganization, ensurePerson: ensurePerson,
    _internals: { deps: deps, register: register, recordChoice: recordChoice } };
})();
