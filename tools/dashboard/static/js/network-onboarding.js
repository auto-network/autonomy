/* "Get started" onboarding — personal identity + passkey enrollment.
 *
 * Step 1 of the four on the Welcome page ("You", bead auto-ft7nt): name and
 * password. The passkey comes once the address is chosen, on the final
 * address, because a passkey belongs to one address (operator, 2026-12-03):
 * the Welcome page opens this overlay's passkey part for that. Organization
 * and assistant follow on the Welcome page, once each. This surface CREATES the personal
 * root (distinct from the org key C1 mints) and enrolls a WebAuthn
 * passkey for this device; it is enrollment only — the sign-in gate
 * that enforces it is a later bead.
 *
 *   Step 1 (You): name + password → generate an Ed25519 personal root
 *     in this page, armor it with the password (the SAME canonical
 *     armor as network-identity.js — its crypto internals are reused,
 *     so one implementation serves both ceremonies), and store ONLY the
 *     armor and public encryption recipient via POST /api/identity/personal (I1: the plaintext seed is
 *     zeroed the moment the armor exists; the password never leaves
 *     the browser).
 *   Step 2 (This device): navigator.credentials.create() against
 *     options minted by the server — the RP ID follows the host the
 *     page is on, so localhost and the .ts.net name both enroll
 *     working, domain-bound passkeys. Access only, never signing.
 *   (The recovery password, the personal recovery code founding needs
 *     (auto-60mc9), joins after the passkey once its ceremony function
 *     lands; see _finish.)
 *   Secrets (after the passkey, bead auto-9ynrc.2): for each organization the
 *     member belongs to whose registry asks members for secrets they have
 *     not provided, the secrets screen of onboarding-secrets.js — one
 *     organization at a time, then the overlay closes.
 *
 * ACTIVATION: on load, /api/identity/status decides. No personal
 * identity or no passkey → the flow opens (resuming at the first
 * incomplete step), including on accounts that predate the identity
 * system — running it ADDS identity on top of existing data. "Not now"
 * snoozes for 24h; the sign-in panel's "Get started" reopens it any
 * time.
 *
 * Depends on network-signon.js + network-identity.js (loaded first in
 * base.html) for the armor/keygen internals.
 */
(function () {
  'use strict';

  var SNOOZE_KEY = 'autonomy.onboarding.snoozedUntil';
  var SNOOZE_MS = 24 * 3600 * 1000;

  // ── helpers ────────────────────────────────────────────────────────

  function _idI() {
    var m = window.AutonomyNetworkIdentity;
    if (!m || !m._internals) {
      throw new Error('network-identity.js must load before network-onboarding.js');
    }
    return m._internals;
  }

  function _signI() {
    var m = window.AutonomyNetworkSession;
    if (!m || !m._internals) {
      throw new Error('network-signon.js must load before network-onboarding.js');
    }
    return m._internals;
  }

  // The personal root, held ONLY for the span of one onboarding ceremony:
  // created + armored in _createIdentity, used by _enrollPasskey to sign the
  // passkey's enrollment statement, then dropped. It is one continuous flow —
  // creating the identity IS establishing the root the passkey enrolls against.
  var _ceremonyRoot = null;

  // The recovery code shown on the name step, held only until the identity
  // that seals it is created (or the overlay closes), then zeroed.
  var _pendingRecovery = null;

  function _dropRecovery() {
    if (_pendingRecovery && _pendingRecovery.code) _pendingRecovery.code.fill(0);
    _pendingRecovery = null;
  }

  function b64uToBytes(s) {
    var b64 = s.replace(/-/g, '+').replace(/_/g, '/');
    while (b64.length % 4) b64 += '=';
    var bin = atob(b64);
    var out = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  }

  function bytesToB64u(bytes) {
    var b = new Uint8Array(bytes);
    var bin = '';
    for (var i = 0; i < b.length; i++) bin += String.fromCharCode(b[i]);
    return btoa(bin).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  }

  async function _fetchJson(url) {
    var resp = await fetch(url);
    var body = await resp.json().catch(function () { return {}; });
    if (!resp.ok) throw new Error(body.error || ('request failed: ' + url));
    return body;
  }

  async function _postJson(url, body) {
    var resp = await fetch(url, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    var data = await resp.json().catch(function () { return {}; });
    if (!resp.ok || data.ok === false) {
      throw new Error(data.error || ('request failed: ' + url + ' → ' + resp.status));
    }
    return data;
  }

  function _snoozed() {
    try {
      var until = parseInt(localStorage.getItem(SNOOZE_KEY) || '0', 10);
      return Date.now() < until;
    } catch (e) { return false; }
  }

  function _snooze() {
    try { localStorage.setItem(SNOOZE_KEY, String(Date.now() + SNOOZE_MS)); }
    catch (e) { /* ignore */ }
  }

  // Every ceremony module comes through here, so a test can substitute them.
  var _deps = { load: function (path) { return import(path); } };

  function _identityChanged() {
    window.dispatchEvent(new Event('autonomy:identity-changed'));
  }

  // The word this device uses for its passkey, so a Mac never reads
  // "Face ID" (operator, Mac run 2026-12-03). Unknown devices get the
  // neutral word.
  function _passkeyWord() {
    var ua = (navigator.userAgent || '');
    var touch = (navigator.maxTouchPoints || 0) > 1;
    if (/iPhone|iPad/.test(ua) || (/Macintosh/.test(ua) && touch)) return 'Face ID';
    if (/Macintosh|Mac OS X/.test(ua)) return 'Touch ID';
    if (/Windows/.test(ua)) return 'Windows Hello';
    if (/Android/.test(ua)) return 'your fingerprint';
    return 'a passkey';
  }

  // ── ceremony steps ─────────────────────────────────────────────────

  // Step 1: generate + armor + store the personal root. The plaintext
  // seed exists only inside this function (I1) — zeroed in finally.
  function _checkStep1(name, password, confirm) {
    if (!name) throw new Error('enter your name');
    if (typeof password !== 'string' || password.length < 8) {
      throw new Error('the password must be at least 8 characters');
    }
    if (password !== confirm) throw new Error('the passwords do not match');
  }

  // *recoveryCode* (optional): the personal recovery code, sealed into the
  // armor in the same write (auto-60mc9), so founding an organization never
  // refuses for want of one.
  async function _createIdentity(name, password, confirm, recoveryCode) {
    _checkStep1(name, password, confirm);
    var I = _idI();
    var pair = await I.generateEd25519();
    var armor, auditedPublic, localRosterEntry;
    try {
      armor = await I.armorSeed(pair.seed, pair.pubHex, password);
      if (recoveryCode) {
        var recovery = await _deps.load('./ceremony/recovery-enrol.js');
        armor = await recovery.armorWithRecoveryCode(armor, { rootSeed: pair.seed, recoveryCode: recoveryCode });
      }
      var vault = await _deps.load('./ceremony/vault-unlock.js');
      auditedPublic = (await vault.deriveAuditedRecipient(pair.seed)).publicKeyHex;
      var fleet = await _deps.load('./ceremony/fleet-enrollment.js');
      localRosterEntry = await fleet.mintLocalFleetRosterEntry({
        personalRootSeed: new Uint8Array(pair.seed), rootPub: pair.pubHex,
        machineId: _signI().bytesToHex(crypto.getRandomValues(new Uint8Array(32))),
        issuedAt: Date.now(),
      });
      // Keep the root signing key for the passkey enrollment that follows in
      // this same ceremony; the seed itself is zeroed immediately below.
      _ceremonyRoot = {
        signingKey: await I.importSigningKey(pair.seed),
        publicHex: pair.pubHex,
      };
    } finally {
      pair.seed.fill(0);
      pair.seed = null;
    }
    await _postJson('/api/identity/personal', {
      display_name: name,
      armored_private_key: armor,
      root_pub: pair.pubHex,
      delegate_audited_public_key: auditedPublic,
      local_roster_entry: localRosterEntry,
    });
    // The identity exists from here on: nothing below may send the person
    // back to step 1, where Continue would only meet "already exists".
    return _finishSetup(armor, password);
  }

  // Finish the personal domain locally, as a sign-in does but without the
  // registry (auto-4xz33): arm this machine's vault and synchronization and
  // prepare no registration, serving credential or binding. Registering is
  // offered where it is explained (registry-offer.js), never here. Returns the
  // setup steps that did not finish; it never throws, because the identity is
  // already stored and the next unlock runs the same steps again.
  async function _finishSetup(armor, password) {
    try {
      var phases = await _deps.load('./ceremony/signon-phases.js');
      var encrypted = await phases.fetchPreparation(window.fetch.bind(window));
      var policy = await _deps.load('./ceremony/root-factor-policy.js');
      var opened = await policy.openArmorWithPassword(armor, password);
      var prepared;
      try {
        prepared = await phases.prepareSignon(opened.seed, encrypted, window.AutonomyNetworkSession,
          { registry: false });
      } finally {
        opened.seed.fill(0);
        opened.seed = null;
        opened.signingKey = null;
      }
      var report = await phases.submitSignon(prepared, window.fetch.bind(window));
      return report.failed.slice();
    } catch (e) {
      return [{ step: 'setup', error: (e && e.message) || String(e) }];
    }
  }

  // Step 2: the WebAuthn dance. Options come base64url-encoded; the
  // browser API wants ArrayBuffers; the verify route wants base64url
  // back. The server pinned challenge/RP ID/origin at options time.
  async function _enrollPasskey() {
    if (!window.PublicKeyCredential || !navigator.credentials) {
      throw new Error('this browser does not support passkeys — ' +
        'you can enroll a passkey from a supported browser later');
    }
    var S = _signI();
    var root = _ceremonyRoot;
    var ephemeral = false;
    if (!root) {
      // Existing identity (adding a device): re-derive the root from the
      // password to sign this passkey's statement, then drop it. The password
      // and the plaintext seed never leave this page (I1).
      var el = document.getElementById('onboarding-addkey-password');
      var pw = el && el.value;
      if (!pw) throw new Error('enter your password to add this device');
      var stored = await _fetchJson('/api/identity/personal');
      var opened;
      try {
        var policyMod = await import('/static/js/ceremony/root-factor-policy.js');
        opened = await policyMod.openArmorWithPassword(stored.armored_private_key, pw);
      } catch (e) {
        throw new Error('that password does not open your identity — check it and try again');
      }
      try {
        root = {
          signingKey: await _idI().importSigningKey(opened.seed),
          publicHex: stored.root_pub,
        };
        ephemeral = true;
      } finally {
        opened.seed.fill(0);
        opened.seed = null;
      }
    }
    try {
      await S.enrollPasskey({ root: root, label: 'This device' });
    } catch (e) {
      if (e && e.name === 'InvalidStateError') {
        throw new Error('this device is already enrolled');
      }
      if (e && e.name === 'NotAllowedError') {
        throw new Error('enrollment was cancelled or timed out — try again');
      }
      throw e;
    } finally {
      _ceremonyRoot = null;  // never outlive the ceremony
      if (ephemeral) root.signingKey = null;
    }
  }

  // ── state ──────────────────────────────────────────────────────────

  // O holds NO secrets: the password lives only in its input elements
  // and inside _createIdentity's frames.
  var O = null;

  async function open(opts) {
    opts = opts || {};
    O = {
      // Two parts: 1 name and password, 2 passkey. An older caller asking
      // for the retired organization step gets the passkey part.
      step: Math.min(opts.step || 1, 2), busy: false,
      hasIdentity: false, userName: '', orgs: [], setupFailures: [],
    };
    try {
      var status = await _fetchJson('/api/identity/status');
      if (!O) return;
      O.hasIdentity = !!status.personal_identity;
      O.userName = (status.personal_identity || {}).display_name || '';
      if (!opts.step) {
        O.step = O.hasIdentity ? 2 : 1;
      }
    } catch (e) { /* fresh install: no status yet → step 1 */ }
    try {
      var orgs = await _fetchJson('/api/orgs');
      if (!O) return;
      O.orgs = (orgs.orgs || []).map(function (entry) {
        var id = entry.identity_resolved || {};
        return { slug: id.slug || (entry.org || {}).slug || '',
                 name: id.name || (entry.org || {}).slug || '',
                 initial: id.initial || '?', color: id.color || '#4b5563' };
      }).filter(function (o) { return o.slug; });
    } catch (e) { /* org list is decorative on step 3 */ }
    if (!O) return;
    _render();
    return O.step;
  }

  function close() {
    O = null;
    _ceremonyRoot = null;  // a closed ceremony keeps no signing key
    _dropRecovery();
    _secretsDone = null;
    var el = document.getElementById('network-onboarding');
    if (el) el.remove();
  }

  // ── secrets step (auto-9ynrc.2) ────────────────────────────────────

  var _secretsDone = null;

  function _overlayShell() {
    var existing = document.getElementById('network-onboarding');
    if (existing) existing.remove();
    var overlay = document.createElement('div');
    overlay.id = 'network-onboarding';
    overlay.setAttribute('data-testid', 'network-onboarding');
    overlay.className = 'fixed inset-0 z-[70] bg-gray-900 text-gray-100 overflow-y-auto';
    return overlay;
  }

  // One secrets screen per organization that still asks for something;
  // "Continue" on the last one closes onboarding. Nothing to ask → close.
  async function openSecrets(orgs) {
    var mod = await _deps.load('./onboarding-secrets.js');
    var queue = await mod.loadOrgSecrets(orgs || (O && O.orgs) || []);
    if (!queue.length) { close(); return 0; }
    var index = 0;
    function show() {
      var entry = queue[index];
      window.Alpine.data('onboardingSecrets', function () {
        return mod.onboardingSecrets(entry, mod.createServer(entry.org));
      });
      var overlay = _overlayShell();
      overlay.setAttribute('data-step', 'secrets');
      overlay.setAttribute('data-org', entry.org.slug);
      overlay.innerHTML = mod.SECRETS_MARKUP;
      document.body.appendChild(overlay);
    }
    _secretsDone = function () {
      index += 1;
      if (index < queue.length) show(); else close();
    };
    show();
    return queue.length;
  }

  window.addEventListener('onboarding-secrets:done', function () {
    if (_secretsDone) _secretsDone();
  });

  // The identity part of onboarding is done: any secrets an organization
  // asks for, then the overlay closes and the Welcome page carries on with
  // the address, the organization and the assistant (auto-ft7nt). The
  // recovery password (the personal recovery code founding needs, auto-60mc9)
  // goes here, before the secrets, once its ceremony function lands.
  function _finish() {
    _ceremonyRoot = null;
    _identityChanged();
    _busySet(true);
    openSecrets(O.orgs).catch(_fail);
  }

  // No passkey (unsupported browser, or the person chose not to): the
  // password already unlocks the dashboard, so onboarding carries on
  // instead of stopping (auto-4xz33).
  function _skipPasskey() {
    // The Welcome page remembers this for this address and moves on.
    window.dispatchEvent(new Event('autonomy:passkey-skipped'));
    _finish();
  }

  function _notNow() {
    _snooze();
    close();
  }

  async function maybeOpen() {
    // The welcome shell (bead auto-inpkd) drives onboarding explicitly from
    // its own step-1 "Begin", showing its quest rail first — the ambient
    // auto-open stays quiet there so an overlay never covers the rail on load.
    if (window.__AUTONOMY_WELCOME_SHELL__) return;
    // Never auto-open inside an embedded frame (Design Studio previews,
    // plugin iframes) — only the top-level dashboard shell onboards.
    if (window.top !== window.self) return;
    if (_snoozed()) return;
    try {
      var status = await _fetchJson('/api/identity/status');
      if (status.onboarding_needed) {
        await open({ step: status.personal_identity ? 2 : 1 });
      }
    } catch (e) { /* no server-side identity support → stay quiet */ }
  }

  // ── rendering ──────────────────────────────────────────────────────
  //
  // Markup mirrors the converged mockup (design d49be06b) byte-for-byte
  // where it can: same Tailwind utilities, same copy. One responsive
  // document — md: is the desktop card, below md the full-bleed phone
  // layout with the sticky action bar.

  function _esc(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;',
               '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  // The Welcome page's count: the name and password are step 1 of four, and
  // the passkey belongs to step 2, the address (auto-ft7nt).
  function _kickerHtml(step) {
    if (!window.__AUTONOMY_WELCOME_SHELL__ && step !== 1) return '';
    var n = step === 2 ? 2 : 1;
    return '<p class="text-xs text-gray-500 mb-2" data-testid="onboarding-count">Step ' + n + ' of 4</p>';
  }

  function _headerHtml(step) {
    if (step === 1) {
      return _kickerHtml(1) +
        '<h1 class="text-2xl md:text-xl font-semibold">You</h1>' +
        '<p class="text-gray-400 text-sm mt-2 leading-relaxed">Your name, and a password only you know.</p>';
    }
    if (step === 'ready') {
      return _kickerHtml(1) +
        '<h1 class="text-2xl md:text-xl font-semibold">You’re set</h1>';
    }
    var word = _passkeyWord();
    var lead = word === 'a passkey' ? 'A passkey' : word.charAt(0).toUpperCase() + word.slice(1);
    return _kickerHtml(2) +
      '<h1 class="text-2xl md:text-xl font-semibold">Add a passkey</h1>' +
      '<p class="text-gray-400 text-sm mt-2 leading-relaxed">' + lead +
      ' opens this dashboard at this address.</p>';
  }

  var _INPUT_CLS = 'w-full bg-gray-800 md:bg-gray-900 border border-gray-700 rounded-lg ' +
    'px-3 py-3 md:py-2.5 text-base focus:outline-none focus:ring-2 focus:ring-indigo-500';
  var _BOX_CLS = 'bg-gray-800 md:bg-gray-900 border border-gray-700 rounded-lg';

  function _step1Html(userName) {
    return '<div data-testid="onboarding-step-you"><div id="onboarding-fields">' +
      '<label class="block text-sm text-gray-400 mt-4 mb-1.5">Your name</label>' +
      '<input id="onboarding-name" data-testid="onboarding-name" value="' + _esc(userName) + '" autocomplete="name" class="' + _INPUT_CLS + '">' +
      '<label class="block text-sm text-gray-400 mt-4 mb-1.5">Password</label>' +
      '<input type="password" id="onboarding-password" data-testid="onboarding-password" autocomplete="new-password" class="' + _INPUT_CLS + '">' +
      '<label class="block text-sm text-gray-400 mt-4 mb-1.5">Password again</label>' +
      '<input type="password" id="onboarding-password2" data-testid="onboarding-password2" autocomplete="new-password" class="' + _INPUT_CLS + '">' +
      '<p class="text-xs text-gray-500 mt-2">At least 8 characters. You’ll use it to approve important changes.</p></div>' +
      '<div id="onboarding-recovery" data-testid="onboarding-recovery" class="hidden mt-5">' +
      '<h2 class="text-base font-semibold">Your recovery code</h2>' +
      '<p class="text-sm text-gray-400 mt-1 leading-relaxed">If you forget your password, this code gets you back in. ' +
      'Save it in a password manager or on paper.</p>' +
      '<div class="flex items-center gap-2 mt-3">' +
      '<code id="onboarding-recovery-code" data-testid="onboarding-recovery-code" class="flex-1 ' + _BOX_CLS + ' px-3 py-3 font-mono text-base tracking-wide break-all select-all"></code>' +
      '<button id="onboarding-recovery-copy" data-testid="onboarding-recovery-copy" class="border border-gray-600 text-gray-300 rounded-lg px-3 py-2 text-sm">Copy</button>' +
      '</div>' +
      '<label class="flex items-center gap-2 mt-4 text-sm text-gray-300">' +
      '<input type="checkbox" id="onboarding-recovery-saved" data-testid="onboarding-recovery-saved"> I’ve saved my recovery code</label>' +
      '</div>' +
      '<details class="mt-5">' +
      '<summary class="text-xs text-gray-500 cursor-pointer">Technical detail</summary>' +
      '<div class="mt-2 ' + _BOX_CLS + ' p-3 text-xs text-gray-400 leading-relaxed">' +
      'A signing keypair is generated on this device and never leaves it. Your password encrypts the ' +
      'private key at rest. A passkey, added once your address is chosen, opens the dashboard; ' +
      'it does not unlock this key, so access and signing stay separate.</div>' +
      '</details></div>';
  }

  // Shown only when some local setup did not finish: the identity exists,
  // the rest runs again at the next unlock.
  function _readyHtml() {
    var failures = (O && O.setupFailures) || [];
    return '<div data-testid="onboarding-setup-notice" class="text-sm text-gray-400 leading-relaxed mt-4">' +
      'Your identity is ready. A few setup steps on this computer will finish the next time you unlock.' +
      '<details class="mt-3"><summary class="text-xs text-gray-500 cursor-pointer">Technical detail</summary>' +
      '<ul class="mt-2 text-xs text-gray-400" data-testid="onboarding-setup-detail">' +
      failures.map(function (f) {
        return '<li>' + _esc((f.step || 'setup') + (f.org ? ' (' + f.org + ')' : '') + ': ' + (f.error || 'unknown')) + '</li>';
      }).join('') + '</ul></details></div>';
  }

  function _step2Html() {
    // Existing identity (adding a device): re-prompt the password so the root
    // can sign this passkey's statement. A fresh onboarding already holds it.
    var pw = _ceremonyRoot ? '' :
      '<div class="mt-6 text-left">' +
      '<label class="block text-sm text-gray-400 mb-1.5">Your password</label>' +
      '<input type="password" id="onboarding-addkey-password" data-testid="onboarding-addkey-password" autocomplete="current-password" class="' + _INPUT_CLS + '">' +
      '</div>';
    var canEnroll = !!(window.PublicKeyCredential && navigator.credentials);
    var notice = '';
    var noPasskey = canEnroll ? '' :
      '<p class="text-sm text-gray-300 mt-6" data-testid="onboarding-no-passkey">This browser can’t make a ' +
      'passkey. Your password opens this dashboard, and you can add a passkey from another device later.</p>';
    var skip = '<button id="onboarding-skip-passkey" data-testid="onboarding-skip-passkey" ' +
      'class="block mx-auto mt-5 text-sm text-indigo-300 hover:text-indigo-200 underline underline-offset-2">' +
      'Use my password instead</button>';
    return '<div class="text-center" data-testid="onboarding-step-device">' + notice + noPasskey +
      '<svg class="w-20 h-20 mx-auto mt-8" viewBox="0 0 24 24" fill="none" stroke="#818cf8" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">' +
      '<path d="M3 7V5a2 2 0 0 1 2-2h2"/><path d="M17 3h2a2 2 0 0 1 2 2v2"/><path d="M21 17v2a2 2 0 0 1-2 2h-2"/><path d="M7 21H5a2 2 0 0 1-2-2v-2"/>' +
      '<path d="M8 10v1"/><path d="M16 10v1"/><path d="M12 10v3a1 1 0 0 1-1 1"/><path d="M9 16.5a5 5 0 0 0 6 0"/></svg>' +
      pw +
      '<p class="text-sm text-gray-400 mt-6">You can add passkeys for your other devices later.</p>' +
      '<details class="mt-4 text-left">' +
      '<summary class="text-xs text-gray-500 cursor-pointer">Technical detail</summary>' +
      '<div class="mt-2 ' + _BOX_CLS + ' p-3 text-xs text-gray-400 leading-relaxed">' +
      'This registers a WebAuthn passkey bound to this device and this dashboard. The server refuses ' +
      'every request, API and UI, until a valid passkey assertion is presented. The passkey cannot ' +
      'decrypt your signing key.</div>' +
      '</details>' + (canEnroll ? skip : '') + '</div>';
  }

  function _actionsHtml(step, hasIdentity) {
    // Opened from the Welcome page, the way out of the name step is Back to
    // that page. Elsewhere (an older account with no passkey) it is Not now,
    // which snoozes the reminder for a day.
    var secondary;
    if (step === 'ready') {
      secondary = '';
    } else if (window.__AUTONOMY_WELCOME_SHELL__) {
      secondary = '<button id="onboarding-close" data-testid="onboarding-close" class="border border-gray-600 text-gray-300 rounded-lg px-4 py-3 md:py-2 text-sm font-semibold">Back</button>';
    } else if (step === 1 || hasIdentity) {
      secondary = '<button id="onboarding-notnow" data-testid="onboarding-notnow" class="border border-gray-600 text-gray-300 rounded-lg px-4 py-3 md:py-2 text-sm font-semibold">Not now</button>';
    } else {
      secondary = '<button id="onboarding-back" data-testid="onboarding-back" class="border border-gray-600 text-gray-300 rounded-lg px-4 py-3 md:py-2 text-sm font-semibold">Back</button>';
    }
    var canEnroll = !!(window.PublicKeyCredential && navigator.credentials);
    var primaryLabel = step === 2 && canEnroll ? 'Create passkey' : 'Continue';
    return '<div class="mt-auto md:mt-7 pt-6 md:pt-0">' +
      '<div class="flex items-center gap-2.5">' +
      '<span class="mr-auto hidden md:inline"></span>' +
      secondary +
      '<button id="onboarding-primary" data-testid="onboarding-primary" class="flex-1 md:flex-none bg-indigo-600 hover:bg-indigo-500 disabled:opacity-40 disabled:hover:bg-indigo-600 disabled:cursor-default text-white rounded-lg px-5 py-3 md:py-2 text-sm font-semibold">' + primaryLabel + '</button>' +
      '</div>' +
      '<div id="onboarding-error" data-testid="onboarding-error" class="hidden text-sm text-red-400 mt-3"></div>' +
      '<div id="onboarding-busy" class="hidden text-xs text-gray-500 mt-3">Working&hellip;</div>' +
      '</div>';
  }

  function _render() {
    if (!O) {
      var existing = document.getElementById('network-onboarding');
      if (existing) existing.remove();
      return;
    }
    var overlay = _overlayShell();
    overlay.setAttribute('data-step', String(O.step));
    overlay.innerHTML =
      '<div class="min-h-full flex flex-col items-center md:justify-center px-5 py-6 md:p-8">' +
      '<div class="text-lg md:text-xl font-bold text-indigo-400 self-start md:self-center md:mb-6">Autonomy</div>' +
      '<div class="w-full md:max-w-lg flex flex-col flex-1 md:flex-none ' +
      'md:bg-gray-800 md:border md:border-gray-700 md:rounded-2xl md:shadow-2xl md:p-8 pt-4 md:pt-8">' +
      _headerHtml(O.step) +
      (O.step === 1 ? _step1Html(O.userName)
        : O.step === 'ready' ? _readyHtml() : _step2Html()) +
      _actionsHtml(O.step, O.hasIdentity) +
      '</div></div>';
    document.body.appendChild(overlay);
    _wire(overlay);
  }

  function _fail(e) {
    if (!O) return;
    O.busy = false;
    var err = document.getElementById('onboarding-error');
    var busy = document.getElementById('onboarding-busy');
    if (busy) busy.classList.add('hidden');
    if (err) {
      err.textContent = (e && e.message) || String(e);
      err.classList.remove('hidden');
    }
  }

  function _busySet(v) {
    if (!O) return;
    O.busy = v;
    var busy = document.getElementById('onboarding-busy');
    var err = document.getElementById('onboarding-error');
    if (busy) busy.classList.toggle('hidden', !v);
    if (v && err) err.classList.add('hidden');
  }

  function _goto(step) {
    if (!O) return;
    O.busy = false;
    O.step = step;
    _render();
  }

  function _wire(overlay) {
    function on(id, fn) {
      var el = overlay.querySelector('#' + id);
      if (el) el.addEventListener('click', function () { if (O && !O.busy) fn(); });
    }
    // While the recovery code shows, the way out goes back to the fields.
    function backFromRecovery() {
      var panel = overlay.querySelector('#onboarding-recovery');
      if (!panel || panel.classList.contains('hidden')) return false;
      _dropRecovery();
      panel.classList.add('hidden');
      overlay.querySelector('#onboarding-fields').classList.remove('hidden');
      overlay.querySelector('#onboarding-primary').disabled = false;
      return true;
    }
    on('onboarding-notnow', function () { if (!backFromRecovery()) _notNow(); });
    on('onboarding-close', function () { if (!backFromRecovery()) close(); });
    on('onboarding-recovery-copy', function () {
      if (_pendingRecovery && navigator.clipboard) {
        navigator.clipboard.writeText(_pendingRecovery.printable).catch(function () {});
      }
    });
    var saved = overlay.querySelector('#onboarding-recovery-saved');
    if (saved) saved.addEventListener('change', function () {
      overlay.querySelector('#onboarding-primary').disabled = !saved.checked;
    });
    on('onboarding-back', function () { _goto(O.step - 1); });
    on('onboarding-skip-passkey', _skipPasskey);
    on('onboarding-primary', function () {
      if (O.step === 1) {
        var name = (overlay.querySelector('#onboarding-name').value || '').trim();
        var p1 = overlay.querySelector('#onboarding-password').value;
        var p2 = overlay.querySelector('#onboarding-password2').value;
        var panel = overlay.querySelector('#onboarding-recovery');
        if (panel && panel.classList.contains('hidden') && !_pendingRecovery) {
          // First Continue: check the fields, then show the recovery code to
          // save before the identity that seals it is created. The fields
          // stay in the page, hidden: the password lives only there.
          try { _checkStep1(name, p1, p2); } catch (e) { _fail(e); return; }
          _busySet(true);
          _deps.load('./ceremony/recovery-enrol.js')
            .then(function (recovery) { return recovery.newRecoveryCode(); })
            .then(function (fresh) {
              if (!O) { fresh.code.fill(0); return; }
              _pendingRecovery = { code: fresh.code, printable: fresh.printable };
              _busySet(false);
              overlay.querySelector('#onboarding-recovery-code').textContent = fresh.printable;
              overlay.querySelector('#onboarding-fields').classList.add('hidden');
              panel.classList.remove('hidden');
              overlay.querySelector('#onboarding-recovery-saved').checked = false;
              overlay.querySelector('#onboarding-primary').disabled = true;
            })
            .catch(function () {
              // No recovery module on this dashboard yet: create the identity
              // without a code rather than stopping; one can be added later.
              _busySet(false);
              createWith(null);
            });
          return;
        }
        createWith(_pendingRecovery && _pendingRecovery.code);
        return;
        function createWith(code) {
          _busySet(true);
          _createIdentity(name, p1, p2, code || undefined)
            .finally(_dropRecovery)
            .then(function (failures) {
              if (!O) return;
              O.hasIdentity = true;
              O.userName = name;
              O.setupFailures = failures || [];
              _identityChanged();
              // The passkey waits for the final address (Welcome, step 2).
              // Unfinished local setup is said once, calmly, before moving on.
              if (O.setupFailures.length) _goto('ready'); else _finish();
            })
            .catch(function (e) {
              // The code was never sealed: back to the fields, and the next
              // Continue shows a fresh one.
              backFromRecovery();
              _fail(e);
            });
        }
      } else if (O.step === 'ready') {
        _finish();
      } else {
        if (!(window.PublicKeyCredential && navigator.credentials)) { _skipPasskey(); return; }
        _busySet(true);
        _enrollPasskey()
          .then(_finish)
          .catch(_fail);
      }
    });
  }

  // ── init + exports ─────────────────────────────────────────────────

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () { maybeOpen(); });
  } else {
    maybeOpen();
  }

  window.AutonomyOnboarding = {
    open: open,
    close: close,
    maybeOpen: maybeOpen,
    openSecrets: openSecrets,
    canCreatePasskey: function () { return !!(window.PublicKeyCredential && navigator.credentials); },
    // Internals exposed for the L2.B sweep; enforcement lives in the
    // real ceremony paths above.
    _internals: {
      createIdentity: _createIdentity,
      finishSetup: _finishSetup,
      deps: _deps,
      enrollPasskey: _enrollPasskey,
      b64uToBytes: b64uToBytes,
      bytesToB64u: bytesToB64u,
      state: function () { return O; },
      snoozed: _snoozed,
    },
  };
})();
