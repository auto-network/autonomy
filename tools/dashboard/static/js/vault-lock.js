/* Locked vault: the shell's side of the unlock page's locked state.
 *
 * Sign-ins survive a dashboard restart; the vault's keys don't. So a signed-in
 * browser can arrive at a dashboard whose vault is locked (GET
 * /api/vault/status says locked: a personal identity, and this process isn't
 * unlocked now). Then:
 *
 * - A page loaded anew goes to /unlock, whose locked state says so and offers
 *   only the sign-ins that open the keys; `next` brings it back to the same
 *   place. Only if the operator did nothing in the seconds it takes to be
 *   sure: a touch, a key or a scroll since the load means they are using the page,
 *   and it stays. An open page is never sent away, so nothing typed is lost.
 * - The front page then shows a "locked" notice beside its status
 *   (front-notices.js, from Alpine.store('app').vaultLocked), whose panel
 *   has Unlock. Other pages show nothing standing: what can't work with a
 *   locked vault says so where it was tried.
 * - "Not now" on that page lets the operator go on with a locked vault. It
 *   holds until the vault has been seen unlocked once (a status that says
 *   locked: false clears it), so hand-overs, each a new process, don't bring
 *   the page back; locked again after an unlock is a new time.
 * - No false alarms: at a hand-over the new process receives the warm keys a
 *   moment after it starts, so the status is asked twice, a few seconds apart,
 *   before anybody is sent anywhere, and an unreadable status sends nobody.
 *   Right after an unlock the status may still be a moment behind; then too
 *   only the notice shows, never a loop.
 *
 * Onboarding pages are left alone: they have their own flow.
 */
(function () {
  'use strict';

  if (window.__autonomyVaultLockInstalled) return;
  window.__autonomyVaultLockInstalled = true;

  var NOT_NOW = 'autonomy.vault.not-now';          // localStorage: '1' until seen unlocked
  var JUST_UNLOCKED = 'autonomy.vault.just-unlocked';  // sessionStorage: when
  var CONFIRM_MS = 4000;
  var POLL_MS = 60000;
  var SKIP = /^\/(welcome|bootstrap|unlock|network\/join)(\/|$)/;

  function wait(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }

  // Anything the operator does on this page since it loaded.
  var used = false;
  function markUsed() { used = true; }
  ['pointerdown', 'touchstart', 'keydown', 'wheel'].forEach(function (type) {
    window.addEventListener(type, markUsed, { capture: true, passive: true });
  });

  async function status() {
    try {
      var resp = await fetch('/api/vault/status', { cache: 'no-store' });
      if (!resp.ok) return null;
      var body = await resp.json();
      if (typeof body.locked !== 'boolean') return null;
      if (!body.locked) forgetNotNow();
      return body;
    } catch (e) { return null; }
  }

  // Locked only when two reads, a few seconds apart, both say so.
  async function confirmedLocked() {
    var first = await status();
    if (!first || !first.locked) return null;
    await wait(CONFIRM_MS);
    var second = await status();
    return second && second.locked ? second : null;
  }

  function unlockUrl() {
    return '/unlock?next=' + encodeURIComponent(location.pathname + location.search) +
      (location.hash || '');
  }

  function saidNotNow() {
    try { return localStorage.getItem(NOT_NOW) === '1'; } catch (e) { return false; }
  }

  function forgetNotNow() {
    try { localStorage.removeItem(NOT_NOW); } catch (e) { /* nothing remembered */ }
  }

  function justUnlocked() {
    try {
      var at = Number(sessionStorage.getItem(JUST_UNLOCKED)) || 0;
      return Date.now() - at < 60000;
    } catch (e) { return false; }
  }

  // The front page paints its notices from the app store on its own timer.
  function setLocked(locked) {
    try {
      var app = window.Alpine && window.Alpine.store('app');
      if (app && app.vaultLocked !== locked) app.vaultLocked = locked;
    } catch (e) { /* no store yet: the next poll sets it */ }
  }

  async function onLoad() {
    if (SKIP.test(location.pathname)) return;
    var locked = await confirmedLocked();
    if (!locked) return;
    if (saidNotNow() || justUnlocked() || used) { setLocked(true); return; }
    location.replace(unlockUrl());
  }

  async function poll() {
    if (document.hidden || SKIP.test(location.pathname)) return;
    var first = await status();
    if (!first) return;
    if (!first.locked) { setLocked(false); return; }
    await wait(CONFIRM_MS);
    var second = await status();
    if (second && second.locked) setLocked(true);
  }

  window.AutonomyVaultLock = {
    unlockUrl: unlockUrl,
    _internals: { status: status, confirmedLocked: confirmedLocked, unlockUrl: unlockUrl,
                  saidNotNow: saidNotNow, justUnlocked: justUnlocked, onLoad: onLoad, poll: poll,
                  used: function () { return used; },
                  NOT_NOW: NOT_NOW, JUST_UNLOCKED: JUST_UNLOCKED },
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', onLoad);
  } else {
    onLoad();
  }
  setInterval(poll, POLL_MS);
})();
