/* Registering with auto.network: the one place it is offered.
 *
 * Registration is optional (operator, 2026-11-30). Nothing in onboarding
 * needs it: identity, passkey or password, the organization step and the
 * assistant all work on this computer alone. What it gives is the public
 * side: a real address through the relay and links other people can open.
 * Every caller that wants it goes through one function,
 *
 *   window.AutonomyRegistry.offer({ reason }) → Promise<'chosen' | 'declined'>
 *
 * so the designed explainer (the onboarding redesign owns its look) replaces
 * this plain screen without touching a caller. 'chosen' means the person
 * registered and it succeeded; 'declined' means Not now, a cancelled unlock,
 * or Continue without it after a failure. A failure is one plain state with
 * Try again and Continue without it, never a code: the real failure sits
 * under Technical detail.
 *
 * Registering is a sign-in's registry work (personal registration, serving
 * credential, binding renewal), so it needs the root: the standard unlock
 * dialog opens it, the sign-on phases run with the registry, and the seed is
 * zeroed before anything is submitted.
 *
 * The answer is remembered (auto-m2op1): Register records opted_in before the
 * registration runs, and Not now (or Continue without it) records declined,
 * in the personal store through /api/network/registration-choice. Every later
 * sign-in reads it, so a person who declined is never registered and never
 * shown a registry failure; a cancelled unlock records nothing.
 */
(function () {
  'use strict';
  if (window.AutonomyRegistry) return;

  var REGISTRY_STEPS = ['binding', 'serve-cert', 'checkpoint'];
  var REASONS = {
    reach: 'Publishing this dashboard on the Autonomy Network needs it.',
    invite: 'Inviting people from outside this computer needs it.',
    link: 'Publishing a link other people can open needs it.',
  };

  // Ceremony modules and the network come through here, so a test can
  // substitute them.
  var deps = {
    load: function (path) { return import(path); },
    fetch: function (url, opts) { return window.fetch(url, opts); },
  };

  // Record the person's answer. Throws when it was not stored, so Register
  // never runs on an unrecorded choice.
  async function recordChoice(choice, reason) {
    var body = { choice: choice };
    if (REASONS[reason]) body.reason = reason;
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
  async function register(reason) {
    var openRoot = (await deps.load('/static/js/ceremony/open-root.js')).openRoot;
    var opened = await openRoot({ title: 'Register with auto.network',
      detail: 'Your password or passkey signs this dashboard’s registration.' });
    if (!opened) return null;
    var phases = await deps.load('/static/js/ceremony/signon-phases.js');
    var prepared;
    try {
      await recordChoice('opted_in', reason);
      var encrypted = await phases.fetchPreparation(window.fetch.bind(window));
      prepared = await phases.prepareSignon(opened.seed, encrypted, window.AutonomyNetworkSession,
        { registry: true });
    } finally {
      if (opened.seed) opened.seed.fill(0);
      opened.seed = null;
      opened.signingKey = null;
    }
    var report = await phases.submitSignon(prepared, window.fetch.bind(window));
    return report.failed.filter(function (f) { return REGISTRY_STEPS.indexOf(f.step) >= 0; });
  }

  function offer(opts) {
    opts = opts || {};
    return new Promise(function (resolve) {
      var existing = document.getElementById('registry-offer');
      if (existing) existing.remove();
      var el = document.createElement('div');
      el.id = 'registry-offer';
      el.setAttribute('data-testid', 'registry-offer');
      el.className = 'fixed inset-0 z-[80] bg-gray-900 text-gray-100 overflow-y-auto';
      document.body.appendChild(el);
      var state = { busy: false, failures: null };

      async function done(choice) {
        if (choice === 'declined') {
          // Not now sticks: every later sign-in reads it. A choice that could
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
        var body = failed
          ? '<h1 class="text-2xl font-semibold">Not registered yet</h1>' +
            '<p class="text-gray-300 mt-3 leading-relaxed">This computer could not reach auto.network, so this ' +
            'dashboard is not registered yet. Everything else keeps working here. You can try again now, or ' +
            'continue without it and register later.</p>' +
            '<details class="mt-4"><summary class="text-xs text-gray-500 cursor-pointer">Technical detail</summary>' +
            '<ul class="mt-2 text-xs text-gray-400" data-testid="registry-offer-detail">' +
            state.failures.map(function (f) {
              return '<li>' + esc((f.step || '') + (f.org ? ' (' + f.org + ')' : '') + ': ' + (f.error || 'unknown')) + '</li>';
            }).join('') + '</ul></details>'
          : '<h1 class="text-2xl font-semibold">Register with auto.network?</h1>' +
            '<p class="text-gray-300 mt-3 leading-relaxed">Registering gives this dashboard a public address ' +
            'through the Autonomy relay, so your phone and other devices can reach it from anywhere, and lets ' +
            'you share links other people can open.</p>' +
            (REASONS[opts.reason] ? '<p class="text-gray-400 mt-3 text-sm">' + esc(REASONS[opts.reason]) + '</p>' : '') +
            '<p class="text-gray-400 mt-3 text-sm">It is optional. Everything else works on this computer without it.</p>';
        var primary = failed ? 'Try again' : 'Register';
        var secondary = failed ? 'Continue without it' : 'Not now';
        el.innerHTML =
          '<div class="min-h-full flex flex-col items-center justify-center px-5 py-8">' +
          '<div class="w-full max-w-lg">' + body +
          '<div class="flex gap-2.5 mt-8">' +
          '<button data-testid="registry-offer-decline" class="border border-gray-600 text-gray-300 rounded-lg px-4 py-3 text-sm font-semibold">' + secondary + '</button>' +
          '<button data-testid="registry-offer-register" class="flex-1 bg-indigo-600 hover:bg-indigo-500 text-white rounded-lg px-5 py-3 text-sm font-semibold"' +
          (state.busy ? ' disabled' : '') + '>' + (state.busy ? 'Registering&hellip;' : primary) + '</button>' +
          '</div></div></div>';
        el.querySelector('[data-testid="registry-offer-decline"]').addEventListener('click', function () {
          if (!state.busy) done('declined');
        });
        el.querySelector('[data-testid="registry-offer-register"]').addEventListener('click', async function () {
          if (state.busy) return;
          state.busy = true;
          render();
          var failures;
          try {
            failures = await register(opts.reason);
          } catch (e) {
            failures = [{ step: 'registration', error: (e && e.message) || String(e) }];
          }
          state.busy = false;
          if (failures === null) { state.failures = null; render(); return; }   // unlock cancelled
          if (!failures.length) { done('chosen'); return; }
          state.failures = failures;
          render();
        });
      }
      render();
    });
  }

  window.AutonomyRegistry = { offer: offer,
    _internals: { deps: deps, register: register, recordChoice: recordChoice } };
})();
