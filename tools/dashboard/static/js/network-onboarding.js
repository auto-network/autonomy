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

  // Whether a passkey can be made here: the browser must support them, and
  // the address must be a name. Browsers make no passkey for a number
  // address (an IP, as a device setting up from elsewhere may use).
  function _canMakePasskey() {
    if (!window.PublicKeyCredential || !navigator.credentials) return false;
    var host = (location.hostname || '').toLowerCase();
    return !(/^\d{1,3}(\.\d{1,3}){3}$/.test(host) || host.indexOf(':') !== -1 || host.charAt(0) === '[');
  }

  // The recovery code shown on Secure your account. It is kept while the
  // page lives, so going Back and coming again shows the same code; it is
  // zeroed once enrolled. If the page was reloaded after a code was shown,
  // the browser remembers only THAT one was shown (never the code), and the
  // new one says so.
  var _pendingRecovery = null;
  function _shownKey() { return 'autonomy.onboarding.recoveryShown:' + location.host; }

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
  // A new password: at least 12 characters, the common ones refused
  // (ceremony/password-policy.js, checked here in the browser).
  async function _checkStep1(name, password, confirm) {
    if (!name) throw new Error('enter your name');
    if (typeof password !== 'string') throw new Error(PASSWORD_HINT);
    var policy = await _deps.load('./ceremony/password-policy.js');
    var refused = policy.checkNewPassword(password, { name: name });
    if (refused) throw new Error(refused.message);
    if (password !== confirm) throw new Error('the passwords do not match');
  }

  // The same words as ceremony/password-policy.js PASSWORD_HINT (a test
  // keeps them equal); here because the form renders before it loads.
  var PASSWORD_HINT = 'At least 12 characters. Four words you make up are easy to keep and hard to guess.';

  async function _createIdentity(name, password, confirm) {
    await _checkStep1(name, password, confirm);
    var armor = await _storeIdentity(name, function (pair) { return _idI().armorSeed(pair.seed, pair.pubHex, password); });
    // The identity exists from here on: nothing below may send the person
    // back to step 1, where Continue would only meet "already exists".
    return _finishSetup(armor, password);
  }

  // Make the person's key, seal it with *seal* and store it with this
  // computer's own entry. Returns the sealed key.
  async function _storeIdentity(name, seal) {
    var I = _idI();
    var pair = await I.generateEd25519();
    var armor, auditedPublic, localRosterEntry;
    try {
      armor = await seal(pair);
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
    var body = {
      display_name: name,
      armored_private_key: armor,
      root_pub: pair.pubHex,
      delegate_audited_public_key: auditedPublic,
      local_roster_entry: localRosterEntry,
    };
    try {
      await _postJson('/api/identity/personal', body);
    } catch (e) {
      // The answer may be what was lost, not the key.
      var there = await _fetchJson('/api/identity/personal').catch(function () { return {}; });
      if (there.armored_private_key !== armor) throw e;
    }
    return armor;
  }

  // ── the new order: the password only at the final address ──────────
  // What the pages of the set-up call. The key's part is in
  // ceremony/setup-hold.js, which says what a hold is and where it lies.

  function _hold() { return _deps.load('./ceremony/setup-hold.js'); }

  // {state, name, recoverySaved, atComputer, codePage}. codePage: not at the
  // computer, but a set-up code from it can be typed at /first-setup and then
  // counts as much (a server without a screen). state: 'none' (nobody yet),
  // 'here' (unfinished, and this browser can go on), 'elsewhere' (unfinished,
  // begun in another browser), 'finished'. Rejects when it can't be read:
  // that is none of the four.
  async function heldState() {
    var H = await _hold();
    H.takeHold(window);            // came along in the address: whoever asks first, asks with it
    var status = await _fetchJson('/api/identity/status');
    var person = status.personal_identity;
    var setup = status.setup || {};
    var said = { state: 'none', name: (person || {}).display_name || '',
      recoverySaved: !!setup.recovery_saved, atComputer: !!setup.at_computer, codePage: !!setup.code_page };
    if (!person) return said;
    if (!setup.unfinished) {
      await H.forgetHold();        // it opens nothing any more; nothing stays
      said.state = 'finished';
      return said;
    }
    said.state = await H.findHold((await _fetchJson('/api/identity/personal')).armored_private_key) ? 'here' : 'elsewhere';
    // No sign-in came along (My Tailnet), or it ended: the hold signs in.
    if (said.state === 'here') await _signInIfNeeded(status);
    return said;
  }

  // The unfinished key, opened by what this page has; the caller zeroes the seed.
  async function _openUnfinished() {
    var armor = (await _fetchJson('/api/identity/personal')).armored_private_key;
    var H = await _hold();
    return H.openWithHold(armor, H.keptHold());
  }

  // Step 2, the choice confirmed: the key is made and sealed with a hold
  // this browser keeps. The hold is kept before the key is stored, so there
  // is never a key that nobody opens.
  var _beginning = null;
  function beginHeld(opts) {
    _beginning = _beginning || _begin(opts || {}).finally(function () { _beginning = null; });
    return _beginning;
  }

  async function _begin(opts) {
    var name = String(opts.name || '').trim();
    if (!name) throw new Error('Enter your name.');
    var H = await _hold();
    var now = await heldState();
    if (now.state === 'here') return { ok: true };         // a second tap, or the page came back
    if (now.state === 'elsewhere') throw new Error(H.HOLD_ELSEWHERE);
    if (now.state === 'finished') throw new Error('Autonomy is set up here already.');
    var hold = H.newHold();
    var place = await H.keepTry(hold);
    if (!place) throw new Error(H.NOT_KEPT);
    var armor;
    try {
      armor = await _storeIdentity(name, function (pair) {
        return H.sealWithHold({ rootSeed: pair.seed, rootPub: pair.pubHex, hold: hold });
      });
    } catch (e) {
      // Kept when it can't be told whether the key was stored. 'here': it
      // was, this one or another tab's of this browser; that one goes on.
      var after = await heldState().catch(function () { return null; });
      // An answer that never came may belong to a store still under way: then
      // the try stays, and harms nobody. A refusal is certain.
      if (after && after.state !== 'here' && !(e && e.name === 'TypeError')) await H.forgetTry(place);
      if (!after || after.state !== 'here') throw e;
    }
    armor = armor || (await _fetchJson('/api/identity/personal')).armored_private_key;
    if (!await H.findHold(armor)) throw new Error(H.HOLD_ELSEWHERE);
    hold = H.keptHold();
    _ceremonyRoot = null;          // the passkey comes later, at another address
    return { ok: true, setupFailures: await _finishSetup(armor, hold) };
  }

  // The link of "Open it": today's sign-in (once, ten minutes) with the key to
  // the hold beside it (once, ten minutes too), both behind the #. On a Tailnet there is no sign-in to carry;
  // the hold signs in there.
  async function handOverLink() {
    var H = await _hold();
    var hold = H.keptHold();
    if (!hold) throw new Error(H.HOLD_ELSEWHERE);
    await _stillSignedIn();
    var tailnet = await _tailnetAddress();
    if (tailnet) return await H.linkWithHold(tailnet + '/welcome', hold);
    var link = await _postJson('/api/network/remote-access/handoff', {});
    return await H.linkWithHold(link.url, hold);
  }

  // The address when it is a Tailnet's, else null. Only what is recorded:
  // nobody waits here for a try from outside.
  async function _tailnetAddress() {
    var st = (await _fetchJson('/api/network/remote-access/status?stored=1')).status;
    return st.mode === 'tailscale' && st.origin ? st.origin.replace(/\/$/, '') : null;
  }

  // The way into the final address for a FINISHED account ("Your address is
  // ready."): it opens the address and does not sign in, so the password is
  // typed where it will be used and the browser there keeps it.
  // At a Tailnet's address nothing stands before it: the address itself.
  async function openAddress() {
    var tailnet = await _tailnetAddress();
    if (tailnet) return tailnet + '/';
    return (await _postJson('/api/network/remote-access/handoff', { sign_in: false })).url;
  }

  async function takeHold() { return (await _hold()).takeHold(window); }

  // The sign-in of an unfinished set-up; nothing is typed. The same proof as
  // a password's (unlock.js): the key signs the challenge.
  async function _signInUnfinished(open) {
    var phases = await _deps.load('./ceremony/signon-phases.js');
    var minted = await _postJson('/api/identity/unlock/password/options', {});
    var encrypted = await phases.fetchPreparation(window.fetch.bind(window));
    var opened = await (open || _openUnfinished)();
    var signature, prepared;
    try {
      signature = _signI().bytesToHex(await crypto.subtle.sign('Ed25519', opened.signingKey, new TextEncoder().encode(
        'autonomy.identity.unlock.v1\n' + _signI().canonicalJson({ v: 1, challenge: minted.challenge, origin: minted.origin }))));
      prepared = await phases.prepareSignon(opened.seed, encrypted, window.AutonomyNetworkSession);
    } finally { opened.seed.fill(0); }
    await _postJson('/api/identity/unlock/password', { challenge: minted.challenge, signature: signature });
    await phases.submitSignon(prepared, window.fetch.bind(window));
  }

  // A page left open overnight: the sign-in may have run out meanwhile.
  async function _stillSignedIn() {
    var status = await _fetchJson('/api/identity/status');
    if ((status.setup || {}).unfinished) await _signInIfNeeded(status);
    return status;
  }

  // Nobody is signed in, or the vault is shut: a sign-in outlives a restart of
  // the computer, the open vault doesn't, and without it the address never
  // comes. A vault that stays shut is asked once in a while, not each time.
  var _openedAt = -Infinity;
  async function _signInIfNeeded(status, open) {
    if (status.signed_in && !((status.setup || {}).locked && Date.now() - _openedAt > _tuning.openAgainMs)) return;
    await _signInUnfinished(open);
    _openedAt = Date.now();
  }

  // Three ways back in, 1: a new code is made and shown; it is stored, and
  // tried, only when the person says it is saved.
  async function newRecovery() {
    if ((await heldState()).recoverySaved) return { saved: true };
    if (!_pendingRecovery) {
      var fresh = await (await _hold()).newRecoveryCode();
      var before = false;           // shown here once and not said to be saved: that one counts for nothing
      try { before = localStorage.getItem(_shownKey()) === '1'; localStorage.setItem(_shownKey(), '1'); } catch (e) { /* not known */ }
      _pendingRecovery = { code: fresh.code, printable: fresh.printable, renewed: before };
    }
    return { printable: _pendingRecovery.printable, renewed: !!_pendingRecovery.renewed };
  }

  async function storeRecovery() {
    if (!_pendingRecovery) return { saved: true };
    var H = await _hold();
    await _stillSignedIn();
    await H.storeRecovery({ hold: H.keptHold(), code: _pendingRecovery.code });
    try { localStorage.removeItem(_shownKey()); } catch (e) { /* a stale notice at worst */ }
    _dropRecovery();
    return { saved: true };
  }

  // "Use my recovery code", where the browser of the set-up is gone: the code
  // signs in and gives this browser a hold of its own; the steps go on as
  // if the set-up had been begun here.
  async function resumeWithRecovery(printable) {
    var recovery = await _deps.load('./ceremony/recovery.js');
    var H = await _hold();
    var code;
    try { code = await recovery.decodeRecoveryCode(String(printable || '').trim()); }
    catch (e) { throw new Error('That isn\u2019t a recovery code. Check the characters.'); }
    var open = function () { return H.openWithCode({ code: code }); };
    var opened;
    try { opened = await open(); }
    catch (e) {
      if (e && e.name === 'TypeError') throw e;             // the connection, not the code
      throw new Error('That isn\u2019t the recovery code of this set-up.');
    }
    try {
      await _signInIfNeeded(await _fetchJson('/api/identity/status'), open);
      await H.takeOver({ opened: opened });
    } finally { opened.seed.fill(0); code.fill(0); }
    return { ok: true };
  }

  // 2: the password comes in, the hold goes out, in one signed change.
  async function savePassword(password) {
    var H = await _hold();
    var status = await _stillSignedIn();
    await H.savePassword({ hold: H.keptHold(), password: password, name: (status.personal_identity || {}).display_name || '' });
    await H.forgetHold();
    return { ok: true };
  }

  // Begin again from nothing: only at the computer, only while unfinished.
  // The page has asked before. Resolves once it is done AND another worker
  // answers: the old one still knows the old key and ends itself.
  async function restartUnfinished() {
    // Asked before, or it isn't begun: without it nobody could tell the next
    // worker from this one.
    var worker = function () { return _fetchJson('/api/ping').then(function (s) { return s.worker; }); };
    var before = await worker();
    try {
      await _postJson('/api/identity/unfinished/start-again', { start_again: true });
    } catch (e) {
      // It may be done and only its answer lost.
      var status = await _fetchJson('/api/identity/status').catch(function () { return null; });
      if (status ? status.personal_identity : !(e && e.name === 'TypeError')) throw e;
    }
    await (await _hold()).forgetHold();
    _dropRecovery();
    var until = Date.now() + _tuning.workerWaitMs;
    while (Date.now() < until) {
      var now = await worker().catch(function () { return null; });
      if (now && now !== before) return { ok: true };
      await new Promise(function (go) { setTimeout(go, _tuning.workerLookMs); });
    }
    throw new Error('Autonomy takes long to come back. Reload this page in a minute.');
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
  // A running passkey attempt can be abandoned: Back and Skip the passkey
  // end it here, and the page stops waiting after PASSKEY_WAIT_MS itself
  // (a browser without a passkey device was seen hanging past two minutes,
  // round 4). Whatever comes back afterwards is ignored, and the attempt
  // never reaches the server's register call (ceremony/enrollment.js).
  var _passkeyAttempt = null;
  var _tuning = { passkeyWaitMs: 60000, workerWaitMs: 90000, workerLookMs: 500, openAgainMs: 30000 };
  function _abandonPasskey() {
    var attempt = _passkeyAttempt;
    if (!attempt) return;
    _passkeyAttempt = null;
    attempt.abandoned = true;
    try { attempt.controller.abort(); } catch (e) { /* nothing to stop */ }
    attempt.reject(Object.assign(new Error('abandoned'), { abandoned: true }));
  }

  // *typed*: the password, from a page that has it; else from this overlay's field.
  async function _enrollPasskey(typed) {
    if (!_canMakePasskey()) {
      throw new Error('this browser does not support passkeys — ' +
        'you can enroll a passkey from a supported browser later');
    }
    var S = _signI();
    var root = _ceremonyRoot;
    var ephemeral = false;
    // From the tap on: it can be given up while the key is still being opened.
    var attempt = { controller: new AbortController(), abandoned: false, timedOut: false };
    var stopped = new Promise(function (resolve, reject) { attempt.reject = reject; });
    stopped.catch(function () { /* said below, by whoever waits */ });
    _passkeyAttempt = attempt;
    if (!root) {
      // Existing identity (adding a device): re-derive the root from the
      // password to sign this passkey's statement, then drop it. The password
      // and the plaintext seed never leave this page (I1).
      var el = document.getElementById('onboarding-addkey-password');
      var pw = typeof typed === 'string' ? typed : el && el.value;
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
    if (attempt.abandoned) {
      _ceremonyRoot = null;
      if (ephemeral) root.signingKey = null;
      throw Object.assign(new Error('abandoned'), { abandoned: true });
    }
    var timer = setTimeout(function () {
      if (_passkeyAttempt !== attempt) return;
      _passkeyAttempt = null;
      attempt.timedOut = true;
      try { attempt.controller.abort(); } catch (e) { /* nothing to stop */ }
      attempt.reject(new Error('enrollment was cancelled or timed out — try again'));
    }, _tuning.passkeyWaitMs);
    try {
      return await Promise.race([
        S.enrollPasskey({ root: root, label: 'This device', signal: attempt.controller.signal }),
        stopped,
      ]);
    } catch (e) {
      if (attempt.abandoned) throw Object.assign(new Error('abandoned'), { abandoned: true });
      if (attempt.timedOut || (e && e.name === 'AbortError')) {
        throw new Error('enrollment was cancelled or timed out — try again');
      }
      if (e && e.name === 'InvalidStateError') {
        throw new Error('this device is already enrolled');
      }
      if (e && e.name === 'NotAllowedError') {
        throw new Error('enrollment was cancelled or timed out — try again');
      }
      throw e;
    } finally {
      clearTimeout(timer);
      if (_passkeyAttempt === attempt) _passkeyAttempt = null;
      _ceremonyRoot = null;  // never outlive the ceremony
      if (ephemeral) root.signingKey = null;
    }
  }

  // ── state ──────────────────────────────────────────────────────────

  // O holds NO secrets: the password lives only in its input elements
  // and inside _createIdentity's frames.
  var O = null;

  // Whether the identity's armor already carries a recovery code, the slot
  // founding checks (auto-60mc9): true, false, or null when it can't be
  // read. Callers never ask for a second code on null, and never say
  // "saved" on it either.
  async function hasRecoveryCode() {
    try {
      var personal = await _fetchJson('/api/identity/personal');
      if (typeof personal.armored_private_key !== 'string') return null;
      var policy = await _deps.load('./ceremony/root-factor-policy.js');
      var envelope = await policy.parseFactorPolicyArmor(personal.armored_private_key);
      return !!envelope.recovery;
    } catch (e) { return null; }
  }

  // Whether *code* is the recovery code the stored identity carries: what
  // the code derives must be the stored entry's recovery key. Three
  // answers: true, false, or null when it can't be told (the identity
  // couldn't be read); on null the code stays on the screen.
  async function _recoveryFits(code) {
    var envelope;
    try {
      var personal = await _fetchJson('/api/identity/personal');
      var policy = await _deps.load('./ceremony/root-factor-policy.js');
      envelope = await policy.parseFactorPolicyArmor(personal.armored_private_key);
    } catch (e) { return null; }
    if (!envelope.recovery || !envelope.recovery.recovery_pub) return null;
    try {
      var derive = await _deps.load('./ceremony/recovery.js');
      var factors = await derive.deriveRecoveryFactors(code);
      return factors.recoveryPub === envelope.recovery.recovery_pub;
    } catch (e) { return null; }
  }

  // A second tap on Get started or Begin before the form is there drew it
  // twice and lost what was typed in between (slow answers, round 4): while
  // a step is opening, opening it again does nothing. Always released, also
  // when the opening fails, so the next tap opens again.
  var _opening = null;
  async function open(opts) {
    opts = opts || {};
    var want = Math.min(opts.step || 1, 2);
    if (_opening === want) return;
    _opening = want;
    try {
      return await _openNow(opts);
    } finally {
      _opening = null;
    }
  }

  async function _openNow(opts) {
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
        O.needsRecovery = (await hasRecoveryCode()) === false;
        if (O.needsRecovery && !_pendingRecovery) {
          var recovery = await _deps.load('./ceremony/recovery-enrol.js');
          var fresh = await recovery.newRecoveryCode();
          if (!O) { fresh.code.fill(0); return; }
          var shownBefore = false;
          try { shownBefore = sessionStorage.getItem(_shownKey()) === '1'; } catch (e) { /* unknown: no notice */ }
          _pendingRecovery = { code: fresh.code, printable: fresh.printable, renewed: shownBefore };
        }
      } catch (e) {
        // No recovery module on this dashboard yet: the passkey alone.
        O.needsRecovery = false;
      }
    }
    try {
      var orgs = await _fetchJson('/api/orgs');
      if (!O) return;
      O.orgs = _orgList(orgs);
    } catch (e) { /* org list is decorative on step 3 */ }
    if (!O) return;
    _render();
    return O.step;
  }

  function _orgList(body) {
    return (body.orgs || []).map(function (entry) {
      var id = entry.identity_resolved || {};
      return { slug: id.slug || (entry.org || {}).slug || '',
               name: id.name || (entry.org || {}).slug || '',
               initial: id.initial || '?', color: id.color || '#4b5563' };
    }).filter(function (o) { return o.slug; });
  }

  function close() {
    O = null;
    _ambient = false;
    _ceremonyRoot = null;  // a closed ceremony keeps no signing key
    // The recovery code is kept while the page lives (see _pendingRecovery).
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
  // Asked in the background once 'You' is done; whatever it ends in, it
  // closes only the overlay it began with (O then), never one somebody has
  // opened since (seen on a slow computer: the answer came after the tap on
  // 'Secure your account', and closed that screen without a word).
  async function openSecrets(orgs) {
    var mine = O;
    var mod = await _deps.load('./onboarding-secrets.js');
    var queue = await mod.loadOrgSecrets(orgs || (O && O.orgs) || []);
    return _showSecrets(mod, queue, mine);
  }

  // The step for one secret, named '<org>:<name>' as its vault entry is: the
  // button beside a session that didn't start for want of it. A failure is
  // the caller's to show.
  async function openSecret(entry) {
    var at = entry.indexOf(':');
    var slug = entry.slice(0, at);
    var mod = await _deps.load('./onboarding-secrets.js');
    var org = _orgList(await _fetchJson('/api/orgs')).find(function (o) { return o.slug === slug; });
    if (!org) throw new Error('This organization isn\u2019t on this computer.');
    var mine = O;
    return _showSecrets(mod, [await mod.loadOneSecret(org, entry.slice(at + 1))], mine);
  }

  function _showSecrets(mod, queue, mine) {
    // Another overlay was opened since this was asked: it stays; the
    // secrets are asked another time (the organization's page has them).
    if (O !== mine) return 0;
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
      overlay.style.zIndex = '90';  // above the organization's settings (80), which open it too
      overlay.innerHTML = mod.SECRETS_MARKUP;
      document.body.appendChild(overlay);
    }
    _secretsDone = function () {
      index += 1;
      if (index < queue.length) show(); else if (O === mine) close();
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
      try {
        await recovery.enrolRecoveryCode({ password: password, recoveryCode: _pendingRecovery.code });
      } catch (e) {
        if (!/already has a recovery code/.test((e && e.message) || '')) throw e;
        // A recovery code is stored already. Go on only if it is THIS one
        // (the reply to an earlier try was lost); one saved from another
        // device means the code shown here opens nothing.
        var fits = await _recoveryFits(_pendingRecovery.code);
        if (fits === null) throw new Error('That couldn\u2019t be checked. Try again.');
        if (!fits) {
          _dropRecovery();
          try { sessionStorage.removeItem(_shownKey()); } catch (e2) { /* nothing to forget */ }
          if (O) { O.needsRecovery = false; _render(); }
          throw new Error('This dashboard already has a recovery code from another device. The one shown here doesn\u2019t work.');
        }
      }
      try { sessionStorage.removeItem(_shownKey()); } catch (e) { /* stale notice at worst */ }
      _dropRecovery();
      if (O) O.needsRecovery = false;
    }
    if (withPasskey) {
      // The passkey also opens the identity on its own (operator: password
      // OR passkey, either alone), granted with the password typed here.
      var pwEl = overlay.querySelector('#onboarding-addkey-password');
      var pw = pwEl && pwEl.value;
      if (!pw) throw new Error('enter your password to add this device');
      await _passkeyOpens(await _enrollPasskey(), pw);
    } else {
      // The Welcome page remembers this for this address and moves on.
      window.dispatchEvent(new Event('autonomy:passkey-skipped'));
    }
  }

  // Made and not entered in the signed policy a passkey opens nothing, neither
  // the address nor the account. So it is taken back, and said.
  async function _takeBack(enrolled, why) {
    try {
      var gone = await fetch('/api/identity/passkey/' + encodeURIComponent(enrolled.credential_id), { method: 'DELETE', credentials: 'same-origin' });
      if (gone.ok && enrolled.rp_id && window.PublicKeyCredential && window.PublicKeyCredential.signalUnknownCredential) {
        // The device forgets it, too, and offers it at no sign-in.
        await window.PublicKeyCredential.signalUnknownCredential({ rpId: enrolled.rp_id, credentialId: enrolled.credential_id });
      }
    } catch (e) { /* it counts for nothing anyway: the status says lets_in */ }
    console.warn('[onboarding] the passkey was not entered:', (why && why.message) || why);
    throw Object.assign(new Error('The passkey couldn\u2019t be added. Try again, or choose Not now.'), { name: 'PasskeyNotUsable' });
  }

  // Enter the passkey in the policy. Whether it also opens the identity on its
  // own; one that can't hold the key signs in only.
  async function _passkeyOpens(enrolled, password) {
    var rootFactor;
    try {
      rootFactor = await _deps.load('./ceremony/passkey-root-factor.js');
      return (await rootFactor.grantPasskeyRootFactor({ password: password, enrolled: enrolled })).holds;
    } catch (e) {
      return _takeBack(enrolled, e);
    }
  }

  // Three ways back in, 3: a passkey for this address, with the password
  // that was just made. {opens}: whether it opens the account by itself.
  async function createPasskey(password) {
    return { opens: await _passkeyOpens(await _enrollPasskey(password), password) };
  }

  function _secure(overlay, withPasskey) {
    _busySet(true);
    _secureRun(overlay, withPasskey).then(_finish).catch(function (e) {
      if (e && e.abandoned) return;   // Back or Skip took over
      _fail(e);
    });
  }

  function _notNow() {
    _snooze();
    close();
  }

  // Opened by itself, and whether somebody asked for a sign-in meanwhile:
  // two questions for the password never stand on top of each other.
  var _ambient = false, _gaveWay = false;
  function makeWay() {
    _gaveWay = true;
    if (_ambient && O && !O.busy) close();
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
        // "Skip the passkey" on the Welcome page holds here too: the first
        // session must not open under a Create passkey page the person
        // declined minutes before (played on a clean machine, 2026-12-23).
        if (status.personal_identity) {
          var skipped = false;
          try { skipped = localStorage.getItem('autonomy.welcome.passkeySkipped:' + location.host) === '1'; }
          catch (e) { skipped = false; }
          if (skipped) return;
          // The next page asks again.
          if (status.sign_in_first || _gaveWay || document.querySelector('[data-testid="open-root"]')) return;
        }
        _ambient = true;
        await open({ step: status.personal_identity ? 2 : 1 });
        if (_gaveWay && status.personal_identity) makeWay();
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

  // The Welcome page's count (six steps): the name and password are step 1,
  // Secure your account is step 3 (auto-ft7nt).
  // The recovery code breaks only between its groups, never inside one, in
  // the same reading order as on the PDF; its text stays exactly the code.
  function _codeGroupsHtml(printable) {
    return String(printable).split(/([\s-]+)/).map(function (part, i) {
      return i % 2 ? _esc(part) + '<wbr>' : (part ? '<span class="ob-codegroup">' + _esc(part) + '</span>' : '');
    }).join('');
  }

  function _kickerHtml(step) {
    if (!window.__AUTONOMY_WELCOME_SHELL__ && step !== 1) return '';
    // The same quiet 'Step N of 6' as every step of the Welcome page.
    var n = step === 2 ? 3 : 1;
    var count = window.AutonomyWelcomeCount ? window.AutonomyWelcomeCount(n) : 'Step ' + n + ' of 6';
    return '<p class="ob-count" data-testid="onboarding-count">' + count + '</p>';
  }

  function _headerHtml(step) {
    if (step === 1) {
      return _kickerHtml(1) +
        '<h1 class="ob-title">You</h1>';
    }
    return _kickerHtml(2) + '<h1 class="ob-title">Secure your account</h1>';
  }

  // The picture chosen at 'You', kept while the page lives so Back and again
  // shows the same one.
  var _picture = null;

  function _createFromStep1(overlay) {
    var name = (overlay.querySelector('#onboarding-name').value || '').trim();
    var p1 = overlay.querySelector('#onboarding-password').value;
    var p2 = overlay.querySelector('#onboarding-password2').value;
    _busySet(true);
    _createIdentity(name, p1, p2)
      .then(function (failures) {
        if (!O) return;
        O.hasIdentity = true;
        O.userName = name;
        // Stored as a photo is; a failure leaves the profile without one,
        // where it can be chosen again.
        if (_picture && window.AutonomyInitialsPicture) {
          _picture.name = name;
          window.AutonomyInitialsPicture.save(_picture).then(_identityChanged).catch(function (e) {
            console.warn('[onboarding] the picture was not stored', e);
            window.AutonomyInitialsPicture.noteNotKept(true);
            window.dispatchEvent(new CustomEvent('autonomy:picture-not-kept'));
          });
        }
        O.setupFailures = failures || [];
        _identityChanged();
        // Securing the account waits for the final address (Welcome,
        // step 3). Unfinished local setup runs again at the next unlock,
        // so it needs no screen of its own.
        if (O.setupFailures.length) console.warn('[onboarding] setup steps to retry at unlock', O.setupFailures);
        _finish();
      })
      .catch(_fail);
  }

  // A real form with a username field, so Safari's "Use Strong Password"
  // fills both password fields instead of saving a password and leaving
  // them empty (Mac run 5). Enter submits it, as Continue does.
  function _step1Html(userName) {
    return '<form id="onboarding-you-form" data-testid="onboarding-step-you" method="post" autocomplete="on" novalidate>' +
      '<input type="text" id="onboarding-username" data-testid="onboarding-username" autocomplete="username" ' +
      'class="ob-sr" tabindex="-1" aria-hidden="true" value="' + _esc(userName) + '">' +
      '<label class="ob-label" for="onboarding-name">Your name</label>' +
      '<input id="onboarding-name" data-testid="onboarding-name" value="' + _esc(userName) + '" autocomplete="name" class="ob-field">' +
      '<div id="onboarding-picture" data-testid="onboarding-picture" class="ob-picture"></div>' +
      '<label class="ob-label" for="onboarding-password">Password</label>' +
      '<input type="password" id="onboarding-password" data-testid="onboarding-password" autocomplete="new-password" class="ob-field">' +
      '<label class="ob-label" for="onboarding-password2">Password again</label>' +
      '<input type="password" id="onboarding-password2" data-testid="onboarding-password2" autocomplete="new-password" class="ob-field">' +
      '<p class="ob-hint" data-testid="onboarding-password-hint-new">' + PASSWORD_HINT + '</p>' +
      '<button type="submit" class="ob-sr" tabindex="-1" aria-hidden="true">Continue</button></form>';
  }

  // Secure your account: the password once, the recovery code when there
  // is none yet, then a passkey for this address (operator, 2026-12-03).
  function _step2Html() {
    var canEnroll = _canMakePasskey();
    var word = _passkeyWord();
    // The identity's name sits beside the password as its username, so
    // Passwords offers and saves "<name> @ this address" (Mac run 5).
    // A real form, so Passwords offers to save the password for this
    // address once it is typed here. On the new address a password saved
    // under localhost is not offered, so say so (operator, Mac run 5,
    // option A).
    var host = (location.hostname || '').toLowerCase();
    var onNewAddress = host && host !== 'localhost' && host !== '127.0.0.1' && host !== '::1';
    // Always asked, also right after the key was made: the passkey is entered
    // in the policy with it, and one that isn't opens nothing.
    var pw =
      '<form id="onboarding-secure-form" data-testid="onboarding-secure-form" method="post" autocomplete="on" novalidate>' +
      '<input type="text" class="ob-sr" tabindex="-1" aria-hidden="true" autocomplete="username" ' +
      'data-testid="onboarding-addkey-username" value="' + _esc((O && O.userName) || '') + '">' +
      '<label class="ob-label" for="onboarding-addkey-password">Your password</label>' +
      '<input type="password" id="onboarding-addkey-password" data-testid="onboarding-addkey-password" autocomplete="current-password" class="ob-field">' +
      // A password saved by the browser at step 1 is saved for localhost;
      // this address has none, so the browser offers nothing here.
      (onNewAddress ? '<p class="ob-hint" data-testid="onboarding-password-hint">If your browser saved your password, it is under localhost, not under this address. ' +
        'Open your saved passwords (on a Mac, the Passwords app), copy it from the localhost entry and paste it here; your browser then saves it for this address too.</p>'
        // Asked again a minute after step 1: say why (operator's Mac run, 2026-12-23).
        : '<p class="ob-hint" data-testid="onboarding-password-again">Your password once more, to make '
          + (O && O.needsRecovery ? 'your recovery code' : 'the passkey') + '.</p>') +
      '<button type="submit" class="ob-sr" tabindex="-1" aria-hidden="true">Continue</button></form>';
    var recovery = !(O && O.needsRecovery) ? '' :
      '<div data-testid="onboarding-recovery">' +
      '<h2 class="ob-h2">Your recovery code</h2>' +
      (_pendingRecovery && _pendingRecovery.renewed
        ? '<p class="ob-p" data-testid="onboarding-recovery-new"><strong>This is a new code. The one you saw before doesn’t work.</strong></p>' : '') +
      '<p class="ob-p">Save it in a password manager or on paper: it gets you back in if you forget your password.</p>' +
      '<div class="ob-coderow">' +
      '<code id="onboarding-recovery-code" data-testid="onboarding-recovery-code" class="ob-code">' +
      _codeGroupsHtml((_pendingRecovery && _pendingRecovery.printable) || '') + '</code>' +
      '<button id="onboarding-recovery-copy" data-testid="onboarding-recovery-copy" class="ob-btn ghost">Copy</button>' +
      '<button id="onboarding-recovery-pdf" data-testid="onboarding-recovery-pdf" class="ob-btn ghost">Save as PDF</button>' +
      '</div>' +
      '<p class="ob-hint" id="onboarding-recovery-copied" data-testid="onboarding-recovery-copied" role="status"></p>' +
      '<label class="ob-check">' +
      '<input type="checkbox" id="onboarding-recovery-saved" data-testid="onboarding-recovery-saved"> I’ve saved my recovery code</label>' +
      '</div>';
    var passkey = canEnroll ?
      '<div data-testid="onboarding-step-device">' +
      '<h2 class="ob-h2">Passkey</h2>' +
      '<p class="ob-p">Open this dashboard with ' + (word === 'a passkey' ? 'a passkey' : word) + ' instead of your password.</p></div>' :
      '<p class="ob-p" data-testid="onboarding-no-passkey">This browser can’t make a passkey, so you’ll open ' +
      'this dashboard with your password.</p>';
    return '<div data-testid="onboarding-step-secure">' + pw + recovery + passkey + '</div>';
  }

  function _actionsHtml(step, hasIdentity) {
    // Opened from the Welcome page, the way out is Back to that page.
    // Elsewhere (an older account with no passkey) it is Not now, which
    // snoozes the reminder for a day.
    var secondary;
    if (window.__AUTONOMY_WELCOME_SHELL__) {
      secondary = '<button id="onboarding-close" data-testid="onboarding-close" class="ob-link ob-secondary">Back</button>';
    } else if (step === 1 || hasIdentity) {
      secondary = '<button id="onboarding-notnow" data-testid="onboarding-notnow" class="ob-link ob-secondary">Not now</button>';
    } else {
      secondary = '<button id="onboarding-back" data-testid="onboarding-back" class="ob-link ob-secondary">Back</button>';
    }
    var canEnroll = _canMakePasskey();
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
        : _step2Html()) +
      _actionsHtml(O.step, O.hasIdentity) +
      '</div></div>';
    document.body.appendChild(overlay);
    _wire(overlay);
  }

  // Only the words shown change, never what is checked: a wrong password
  // read as the ceremony's own message is said plainly.
  function _plain(message) {
    if (/password factor did not open|does not open with that password/i.test(message)) {
      return 'That isn\u2019t your password. Try again.';
    }
    return message;
  }

  function _fail(e) {
    if (!O) return;
    O.busy = false;
    var err = document.getElementById('onboarding-error');
    var busy = document.getElementById('onboarding-busy');
    if (busy) busy.classList.add('hidden');
    if (err) {
      err.textContent = (window.AutonomyLine && window.AutonomyLine.unanswered(e)) || _plain((e && e.message) || String(e));
      err.classList.remove('hidden');
      // On a phone the error may sit below the fold (Skip the passkey without
      // the password, 390x844): bring it into sight.
      if (err.scrollIntoView) err.scrollIntoView({ block: 'center', behavior: 'smooth' });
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
    // Busy ignores clicks, except Back and Skip the passkey while a passkey
    // attempt runs: they end it (round 4, B).
    function on(id, fn, duringPasskey) {
      var el = overlay.querySelector('#' + id);
      if (el) el.addEventListener('click', function () {
        if (O && (!O.busy || (duringPasskey && _passkeyAttempt))) fn();
      });
    }
    on('onboarding-notnow', function () { _abandonPasskey(); _notNow(); }, true);
    on('onboarding-close', function () { _abandonPasskey(); close(); }, true);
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
      // Your picture: the initials on a colour until a photo is chosen. It is
      // stored once the identity exists (_createFromStep1).
      var pictureHost = overlay.querySelector('#onboarding-picture');
      var P = window.AutonomyInitialsPicture;
      if (pictureHost && P) {
        if (!_picture) _picture = P.defaults(nameInput ? nameInput.value : '');
        var drawn = P.mount(pictureHost, _picture);
        if (nameInput) nameInput.addEventListener('input', function () { _picture.name = nameInput.value; drawn.show(); });
      }
    }
    if (_pendingRecovery && overlay.querySelector('#onboarding-recovery-code') && window.AutonomyRecoveryPdf
        && window.AutonomyRecoveryPdf.preload) {
      window.AutonomyRecoveryPdf.preload().catch(function () { /* the tap says so */ });
    }
    if (_pendingRecovery && overlay.querySelector('#onboarding-recovery-code')) {
      try { sessionStorage.setItem(_shownKey(), '1'); } catch (e) { /* the notice can't be shown later */ }
    }
    // The same page with its QR code as the Credentials wizard prints.
    on('onboarding-recovery-pdf', function () {
      var said = overlay.querySelector('#onboarding-recovery-copied');
      var pdf = window.AutonomyRecoveryPdf;
      if (!_pendingRecovery || !pdf) { if (said) said.textContent = 'Couldn\u2019t make the PDF. Copy the code instead.'; return; }
      var generated = new Date().toLocaleDateString([], { year: 'numeric', month: 'long', day: 'numeric' });
      pdf.save(_pendingRecovery.printable, generated).then(function (how) {
        if (said) said.textContent = how === 'shared' ? '' : 'Look in your downloads. Print it or move it to a safe place.';
      }, function (e) {
        if (e && e.name === 'AbortError') return;   // the share sheet was closed
        if (said) said.textContent = 'Couldn\u2019t make the PDF. Copy the code instead.';
      });
    });
    on('onboarding-recovery-copy', function () {
      var said = overlay.querySelector('#onboarding-recovery-copied');
      var cant = function () {
        if (said) said.textContent = 'Couldn’t copy, select it instead.';
        var code = overlay.querySelector('#onboarding-recovery-code');
        if (code && window.getSelection) {
          var range = document.createRange(); range.selectNodeContents(code);
          var sel = window.getSelection(); sel.removeAllRanges(); sel.addRange(range);
        }
      };
      if (!_pendingRecovery || !navigator.clipboard) { cant(); return; }
      navigator.clipboard.writeText(_pendingRecovery.printable)
        .then(function () { if (said) said.textContent = 'Copied'; }, cant);
    });
    var saved = overlay.querySelector('#onboarding-recovery-saved');
    var primary = overlay.querySelector('#onboarding-primary');
    if (saved && primary) {
      primary.disabled = true;
      saved.addEventListener('change', function () { primary.disabled = !saved.checked; });
    }
    on('onboarding-back', function () { _abandonPasskey(); _goto(O.step - 1); }, true);
    on('onboarding-skip-passkey', function () {
      _abandonPasskey();
      // The recovery code still has to be saved first, when one is asked.
      if (saved && !saved.checked) { _fail(new Error('Save your recovery code first, then tick the box.')); return; }
      _secure(overlay, false);
    }, true);
    on('onboarding-primary', function () {
      if (O.step === 1) {
        _createFromStep1(overlay);
      } else {
        _secure(overlay, _canMakePasskey());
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
    makeWay: makeWay,
    openSecrets: openSecrets,
    openSecret: openSecret,
    canCreatePasskey: _canMakePasskey,
    hasRecoveryCode: hasRecoveryCode,
    beginHeld: beginHeld,
    heldState: heldState,
    handOverLink: handOverLink,
    takeHold: takeHold,
    openAddress: openAddress,
    newRecovery: newRecovery,
    storeRecovery: storeRecovery,
    resumeWithRecovery: resumeWithRecovery,
    savePassword: savePassword,
    // How strong a password is, as the rule sees it; for the meter.
    passwordStrength: async function () { return (await _deps.load('./ceremony/password-policy.js')).passwordStrength; },
    createPasskey: createPasskey,
    abandonPasskey: _abandonPasskey,
    restartUnfinished: restartUnfinished,
    // Internals exposed for the L2.B sweep; enforcement lives in the
    // real ceremony paths above.
    _internals: {
      createIdentity: _createIdentity,
      finishSetup: _finishSetup,
      deps: _deps,
      enrollPasskey: _enrollPasskey,
      tuning: _tuning,
      b64uToBytes: b64uToBytes,
      bytesToB64u: bytesToB64u,
      state: function () { return O; },
      snoozed: _snoozed,
    },
  };
})();
