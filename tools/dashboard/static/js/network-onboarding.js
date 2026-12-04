/* "Get started" onboarding — personal identity + passkey enrollment.
 *
 * Two parts of the Welcome page's five steps (bead auto-ft7nt; operator,
 * 2026-12-03): step 1 "You" (name and password), and step 3 "Secure your
 * account" (the recovery code and a passkey, together), which the Welcome
 * page opens once the address is chosen and the browser is on it, because a
 * passkey belongs to one address. This surface CREATES the personal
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
 *   Secure your account: the recovery code founding needs (auto-60mc9,
 *     recovery-enrol.js), then a passkey for this address, with the
 *     password asked once for both.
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

  // The recovery code shown on Secure your account, held only until it is
  // enrolled (or the overlay closes), then zeroed.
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

  async function _createIdentity(name, password, confirm) {
    _checkStep1(name, password, confirm);
    var I = _idI();
    var pair = await I.generateEd25519();
    var armor, auditedPublic, localRosterEntry;
    try {
      armor = await I.armorSeed(pair.seed, pair.pubHex, password);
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
        var policyMod = await _deps.load('./ceremony/root-factor-policy.js');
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
      return await S.enrollPasskey({ root: root, label: 'This device' });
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

  // Whether the identity's armor already carries a recovery code, the slot
  // founding checks (auto-60mc9). Unreadable reads as "carries one", so a
  // failed read never asks for a second code.
  async function hasRecoveryCode() {
    try {
      var personal = await _fetchJson('/api/identity/personal');
      if (typeof personal.armored_private_key !== 'string') return true;
      var policy = await _deps.load('./ceremony/root-factor-policy.js');
      var envelope = await policy.parseFactorPolicyArmor(personal.armored_private_key);
      return !!envelope.recovery;
    } catch (e) { return true; }
  }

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
    if (O.step === 2) {
      // The recovery code is asked for only when the identity has none.
      try {
        O.needsRecovery = !(await hasRecoveryCode());
        if (O.needsRecovery) {
          var recovery = await _deps.load('./ceremony/recovery-enrol.js');
          var fresh = await recovery.newRecoveryCode();
          if (!O) { fresh.code.fill(0); return; }
          _dropRecovery();
          _pendingRecovery = { code: fresh.code, printable: fresh.printable };
        }
      } catch (e) {
        // No recovery module on this dashboard yet: the passkey alone.
        O.needsRecovery = false;
      }
    }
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
  // Secure your account: enrol the recovery code (when one is shown), then
  // the passkey (unless skipped), with the one password typed here.
  async function _secureRun(overlay, withPasskey) {
    if (_pendingRecovery) {
      var el = overlay.querySelector('#onboarding-addkey-password');
      var password = el && el.value;
      if (!password) throw new Error('enter your password');
      var recovery = await _deps.load('./ceremony/recovery-enrol.js');
      await recovery.enrolRecoveryCode({ password: password, recoveryCode: _pendingRecovery.code });
      _dropRecovery();
      if (O) O.needsRecovery = false;
    }
    if (withPasskey) {
      var enrolled = await _enrollPasskey();
      // The passkey also opens the identity on its own (operator: password
      // OR passkey, either alone), granted with the password typed here.
      var pwEl = overlay.querySelector('#onboarding-addkey-password');
      var pw = pwEl && pwEl.value;
      if (enrolled && pw) {
        var rootFactor;
        try { rootFactor = await _deps.load('./ceremony/passkey-root-factor.js'); }
        catch (e) { rootFactor = null; }   // a dashboard without it: sign-in passkey only
        if (rootFactor && rootFactor.grantPasskeyRootFactor) {
          try {
            await rootFactor.grantPasskeyRootFactor({ password: pw, enrolled: enrolled });
          } catch (e) {
            // This device's passkey can sign in but cannot hold the identity
            // (no PRF). It stays a sign-in passkey; say so before moving on.
            if (O) { O.passkeyNote = (e && e.message) || ''; }
            return 'note';
          }
        }
      }
    } else {
      // The Welcome page remembers this for this address and moves on.
      window.dispatchEvent(new Event('autonomy:passkey-skipped'));
    }
  }

  function _secure(overlay, withPasskey) {
    _busySet(true);
    _secureRun(overlay, withPasskey).then(function (outcome) {
      if (outcome === 'note') _goto('passkey-note'); else _finish();
    }).catch(_fail);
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

  // The merged design's look (bead auto-4cjye): semantic ob-* classes from
  // static/css/onboarding.css, one token set for day and night.
  var _MARK = '<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M6.5 28 L16 4.5 L25.5 28" fill="none" ' +
    'stroke="currentColor" stroke-width="3.2" stroke-linejoin="miter"/><path d="M10.6 20 H21.4" ' +
    'stroke="currentColor" stroke-width="2.6"/></svg>';

  // The Welcome page's count (five steps): the name and password are step 1,
  // Secure your account is step 3 (auto-ft7nt).
  function _kickerHtml(step) {
    if (!window.__AUTONOMY_WELCOME_SHELL__ && step !== 1) return '';
    var n = (step === 2 || step === 'passkey-note') ? 3 : 1;
    var bars = '';
    for (var i = 1; i <= 5; i++) bars += '<i class="' + (i < n ? 'done' : i === n ? 'on' : '') + '"></i>';
    return '<div class="ob-bars" aria-hidden="true">' + bars + '</div>' +
      '<p class="ob-kick" data-testid="onboarding-count">Step ' + n + ' of 5</p>';
  }

  function _headerHtml(step) {
    if (step === 1) {
      return _kickerHtml(1) +
        '<h1 class="ob-title">You</h1>' +
        '<p class="ob-lede">Your name, and a password only you know.</p>';
    }
    if (step === 'ready') {
      return _kickerHtml(1) + '<h1 class="ob-title">You’re set</h1>';
    }
    if (step === 'passkey-note') {
      return _kickerHtml(2) + '<h1 class="ob-title">Passkey added</h1>';
    }
    return _kickerHtml(2) + '<h1 class="ob-title">Secure your account</h1>';
  }

  // A real form with a username field, so Safari's "Use Strong Password"
  // fills both password fields instead of saving a password and leaving
  // them empty (Mac run 5). Enter submits it, as Continue does.
  function _step1Html(userName) {
    return '<form id="onboarding-you-form" data-testid="onboarding-step-you" autocomplete="on" novalidate>' +
      '<input type="text" id="onboarding-username" data-testid="onboarding-username" autocomplete="username" ' +
      'class="ob-sr" tabindex="-1" aria-hidden="true" value="' + _esc(userName) + '">' +
      '<label class="ob-label" for="onboarding-name">Your name</label>' +
      '<input id="onboarding-name" data-testid="onboarding-name" value="' + _esc(userName) + '" autocomplete="name" class="ob-field">' +
      '<label class="ob-label" for="onboarding-password">Password</label>' +
      '<input type="password" id="onboarding-password" data-testid="onboarding-password" autocomplete="new-password" class="ob-field">' +
      '<label class="ob-label" for="onboarding-password2">Password again</label>' +
      '<input type="password" id="onboarding-password2" data-testid="onboarding-password2" autocomplete="new-password" class="ob-field">' +
      '<p class="ob-hint">At least 8 characters. You’ll use it to approve important changes.</p>' +
      '<details class="ob-tech"><summary>Technical detail</summary>' +
      '<div>A signing keypair is generated on this device and never leaves it. Your password encrypts the ' +
      'private key at rest. A passkey, added once your address is chosen, opens the dashboard; ' +
      'it does not unlock this key, so access and signing stay separate.</div>' +
      '</details><button type="submit" class="ob-sr" tabindex="-1" aria-hidden="true">Continue</button></form>';
  }

  // Shown only when some local setup did not finish: the identity exists,
  // the rest runs again at the next unlock.
  function _readyHtml() {
    var failures = (O && O.setupFailures) || [];
    return '<div data-testid="onboarding-setup-notice"><p class="ob-p">' +
      'Your identity is ready. A few setup steps on this computer will finish the next time you unlock.</p>' +
      '<details class="ob-tech"><summary>Technical detail</summary>' +
      '<ul data-testid="onboarding-setup-detail">' +
      failures.map(function (f) {
        return '<li>' + _esc((f.step || 'setup') + (f.org ? ' (' + f.org + ')' : '') + ': ' + (f.error || 'unknown')) + '</li>';
      }).join('') + '</ul></details></div>';
  }

  // A passkey that signs in but cannot hold the identity (no PRF on this
  // device): it is kept for signing in, and the password still opens it.
  function _passkeyNoteHtml() {
    return '<div data-testid="onboarding-passkey-note"><p class="ob-p">This passkey signs you in to this ' +
      'dashboard. This device can’t use it to unlock your identity, so you’ll use your password or ' +
      'recovery code for that.</p>' +
      ((O && O.passkeyNote) ? '<details class="ob-tech"><summary>Technical detail</summary><div>' +
        _esc(O.passkeyNote) + '</div></details>' : '') + '</div>';
  }

  // Secure your account: the password once, the recovery code when there
  // is none yet, then a passkey for this address (operator, 2026-12-03).
  function _step2Html() {
    var canEnroll = !!(window.PublicKeyCredential && navigator.credentials);
    var word = _passkeyWord();
    var lead = word === 'a passkey' ? 'A passkey' : word.charAt(0).toUpperCase() + word.slice(1);
    // The identity's name sits beside the password as its username, so
    // Passwords offers and saves "<name> @ this address" (Mac run 5).
    // A real form, so Passwords offers to save the password for this
    // address once it is typed here. On the new address a password saved
    // under localhost is not offered, so say so (operator, Mac run 5,
    // option A).
    var host = (location.hostname || '').toLowerCase();
    var onNewAddress = host && host !== 'localhost' && host !== '127.0.0.1' && host !== '::1';
    var pw = _ceremonyRoot ? '' :
      '<form id="onboarding-secure-form" data-testid="onboarding-secure-form" autocomplete="on" novalidate>' +
      '<input type="text" class="ob-sr" tabindex="-1" aria-hidden="true" autocomplete="username" ' +
      'data-testid="onboarding-addkey-username" value="' + _esc((O && O.userName) || '') + '">' +
      '<label class="ob-label" for="onboarding-addkey-password">Your password</label>' +
      '<input type="password" id="onboarding-addkey-password" data-testid="onboarding-addkey-password" autocomplete="current-password" class="ob-field">' +
      (onNewAddress ? '<p class="ob-hint" data-testid="onboarding-password-hint">Your password may be saved under localhost. ' +
        'Re-enter it now to save it under your new domain.</p>' : '') +
      '<button type="submit" class="ob-sr" tabindex="-1" aria-hidden="true">Continue</button></form>';
    var recovery = !(O && O.needsRecovery) ? '' :
      '<div data-testid="onboarding-recovery">' +
      '<h2 class="ob-h2">Your recovery code</h2>' +
      '<p class="ob-p">If you forget your password, this code gets you back in. ' +
      'Save it in a password manager or on paper.</p>' +
      '<div style="display:flex;gap:10px;align-items:stretch">' +
      '<code id="onboarding-recovery-code" data-testid="onboarding-recovery-code" class="ob-code">' +
      _esc((_pendingRecovery && _pendingRecovery.printable) || '') + '</code>' +
      '<button id="onboarding-recovery-copy" data-testid="onboarding-recovery-copy" class="ob-btn ghost">Copy</button>' +
      '</div>' +
      '<label class="ob-check">' +
      '<input type="checkbox" id="onboarding-recovery-saved" data-testid="onboarding-recovery-saved"> I’ve saved my recovery code</label>' +
      '</div>';
    var passkey = canEnroll ?
      '<div data-testid="onboarding-step-device">' +
      '<h2 class="ob-h2">Passkey</h2>' +
      '<p class="ob-p">' + lead + ' opens this dashboard at this address. ' +
      'You can add passkeys for your other devices later.</p></div>' :
      '<p class="ob-p" data-testid="onboarding-no-passkey">This browser can’t make a ' +
      'passkey. Your password opens this dashboard, and you can add a passkey from another device later.</p>';
    return '<div data-testid="onboarding-step-secure">' + pw + recovery + passkey +
      '<details class="ob-tech"><summary>Technical detail</summary>' +
      '<div>The recovery code is a second way to open your identity key, kept in the same encrypted record as ' +
      'your password. The passkey is a WebAuthn credential bound to this device and this dashboard; it ' +
      'opens the dashboard and cannot decrypt your signing key.</div>' +
      '</details></div>';
  }

  function _actionsHtml(step, hasIdentity) {
    // Opened from the Welcome page, the way out is Back to that page.
    // Elsewhere (an older account with no passkey) it is Not now, which
    // snoozes the reminder for a day.
    var secondary;
    if (step === 'ready' || step === 'passkey-note') {
      secondary = '';
    } else if (window.__AUTONOMY_WELCOME_SHELL__) {
      secondary = '<button id="onboarding-close" data-testid="onboarding-close" class="ob-link ob-secondary">Back</button>';
    } else if (step === 1 || hasIdentity) {
      secondary = '<button id="onboarding-notnow" data-testid="onboarding-notnow" class="ob-link ob-secondary">Not now</button>';
    } else {
      secondary = '<button id="onboarding-back" data-testid="onboarding-back" class="ob-link ob-secondary">Back</button>';
    }
    var canEnroll = !!(window.PublicKeyCredential && navigator.credentials);
    var primaryLabel = step === 2 && canEnroll ? 'Create passkey' : 'Continue';
    // Skip the passkey sits on the bottom line with the other choices
    // (operator, Mac run 5).
    var skip = step === 2 && canEnroll ?
      '<button id="onboarding-skip-passkey" data-testid="onboarding-skip-passkey" class="ob-link ob-secondary">' +
      'Skip the passkey</button>' : '';
    return '<div class="ob-actions">' +
      '<button id="onboarding-primary" data-testid="onboarding-primary" class="ob-btn">' + primaryLabel + '</button>' +
      skip + secondary +
      '</div>' +
      '<div id="onboarding-error" data-testid="onboarding-error" class="hidden ob-error"></div>' +
      '<div id="onboarding-busy" class="hidden ob-note">Working&hellip;</div>';
  }

  function _render() {
    if (!O) {
      var existing = document.getElementById('network-onboarding');
      if (existing) existing.remove();
      return;
    }
    var overlay = _overlayShell();
    overlay.className = 'ob-theme';
    overlay.setAttribute('data-step', String(O.step));
    overlay.innerHTML =
      '<div class="ob-screen">' +
      '<div class="ob-top"><span class="ob-imprint">' + _MARK + ' Autonomy</span></div>' +
      '<div class="ob-body">' +
      _headerHtml(O.step) +
      (O.step === 1 ? _step1Html(O.userName)
        : O.step === 'ready' ? _readyHtml()
        : O.step === 'passkey-note' ? _passkeyNoteHtml() : _step2Html()) +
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
    on('onboarding-notnow', _notNow);
    on('onboarding-close', close);
    var secureForm = overlay.querySelector('#onboarding-secure-form');
    if (secureForm) {
      secureForm.addEventListener('submit', function (event) {
        event.preventDefault();
        var primaryButton = overlay.querySelector('#onboarding-primary');
        if (primaryButton && !primaryButton.disabled) primaryButton.click();
      });
    }
    var youForm = overlay.querySelector('#onboarding-you-form');
    if (youForm) {
      youForm.addEventListener('submit', function (event) {
        event.preventDefault();
        var primaryButton = overlay.querySelector('#onboarding-primary');
        if (primaryButton) primaryButton.click();
      });
      var nameInput = overlay.querySelector('#onboarding-name');
      var userInput = overlay.querySelector('#onboarding-username');
      if (nameInput && userInput) {
        nameInput.addEventListener('input', function () { userInput.value = nameInput.value; });
      }
    }
    on('onboarding-recovery-copy', function () {
      if (_pendingRecovery && navigator.clipboard) {
        navigator.clipboard.writeText(_pendingRecovery.printable).catch(function () {});
      }
    });
    var saved = overlay.querySelector('#onboarding-recovery-saved');
    var primary = overlay.querySelector('#onboarding-primary');
    if (saved && primary) {
      primary.disabled = true;
      saved.addEventListener('change', function () { primary.disabled = !saved.checked; });
    }
    on('onboarding-back', function () { _goto(O.step - 1); });
    on('onboarding-skip-passkey', function () {
      // The recovery code still has to be saved first, when one is asked.
      if (saved && !saved.checked) { _fail(new Error('save your recovery code first')); return; }
      _secure(overlay, false);
    });
    on('onboarding-primary', function () {
      if (O.step === 1) {
        var name = (overlay.querySelector('#onboarding-name').value || '').trim();
        var p1 = overlay.querySelector('#onboarding-password').value;
        var p2 = overlay.querySelector('#onboarding-password2').value;
        _busySet(true);
        _createIdentity(name, p1, p2)
          .then(function (failures) {
            if (!O) return;
            O.hasIdentity = true;
            O.userName = name;
            O.setupFailures = failures || [];
            _identityChanged();
            // Securing the account waits for the final address (Welcome,
            // step 3). Unfinished local setup is said once before moving on.
            if (O.setupFailures.length) _goto('ready'); else _finish();
          })
          .catch(_fail);
      } else if (O.step === 'ready' || O.step === 'passkey-note') {
        _finish();
      } else {
        _secure(overlay, !!(window.PublicKeyCredential && navigator.credentials));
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
    hasRecoveryCode: hasRecoveryCode,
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
