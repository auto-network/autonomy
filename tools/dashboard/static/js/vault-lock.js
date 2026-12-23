/* Locked vault: the shell's side of the unlock page's locked state.
 *
 * Sign-ins survive a dashboard restart; the vault's keys don't. So a signed-in
 * browser can arrive at a dashboard whose vault is locked (GET
 * /api/vault/status says locked: a personal identity, and this process isn't
 * unlocked now). Then:
 *
 * - A page loaded anew goes to /unlock, whose locked state says so and offers
 *   only the sign-ins that open the keys; `next` brings it back to the same
 *   place. Never while a page is open: an open page gets one line at the top
 *   with Unlock instead, so nothing typed is lost.
 * - "Not now" on that page lets the operator go on with a locked vault. It is
 *   remembered for the dashboard process it was said to (its pid), so the
 *   page comes back by itself only after the next restart; meanwhile only
 *   the line shows.
 * - No false alarms: at a hand-over the new process receives the warm keys a
 *   moment after it starts, so the status is asked twice, a few seconds apart,
 *   before anybody is sent anywhere, and an unreadable status sends nobody.
 *   Right after an unlock the status may still be a moment behind; then too
 *   only the line shows, never a loop.
 *
 * Onboarding pages are left alone: they have their own flow.
 */
(function () {
  'use strict';

  if (window.__autonomyVaultLockInstalled) return;
  window.__autonomyVaultLockInstalled = true;

  var NOT_NOW = 'autonomy.vault.not-now';          // localStorage: pid it was said to
  var JUST_UNLOCKED = 'autonomy.vault.just-unlocked';  // sessionStorage: when
  var CONFIRM_MS = 4000;
  var POLL_MS = 60000;
  var SKIP = /^\/(welcome|bootstrap|unlock|network\/join)(\/|$)/;

  function wait(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }

  async function status() {
    try {
      var resp = await fetch('/api/vault/status', { cache: 'no-store' });
      if (!resp.ok) return null;
      var body = await resp.json();
      return typeof body.locked === 'boolean' ? body : null;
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

  function saidNotNow(pid) {
    try { return localStorage.getItem(NOT_NOW) === String(pid); } catch (e) { return false; }
  }

  function justUnlocked() {
    try {
      var at = Number(sessionStorage.getItem(JUST_UNLOCKED)) || 0;
      return Date.now() - at < 60000;
    } catch (e) { return false; }
  }

  function showLine() {
    if (document.getElementById('vault-locked-line')) return;
    var line = document.createElement('div');
    line.id = 'vault-locked-line';
    line.setAttribute('data-testid', 'vault-locked-line');
    line.setAttribute('role', 'status');
    line.className = 'fixed top-0 inset-x-0 z-50 flex items-center justify-center gap-3 ' +
      'bg-gray-800 border-b border-gray-700 text-sm text-gray-200 px-4 py-2';
    line.innerHTML = '<span>Your vault is locked.</span>' +
      '<a href="/unlock" data-testid="vault-locked-unlock" class="text-indigo-400 font-semibold hover:underline">Unlock</a>';
    line.querySelector('a').addEventListener('click', function (e) {
      e.preventDefault();
      location.assign(unlockUrl());
    });
    document.body.appendChild(line);
  }

  function hideLine() {
    var line = document.getElementById('vault-locked-line');
    if (line) line.remove();
  }

  async function onLoad() {
    if (SKIP.test(location.pathname)) return;
    var locked = await confirmedLocked();
    if (!locked) return;
    if (saidNotNow(locked.pid) || justUnlocked()) { showLine(); return; }
    location.replace(unlockUrl());
  }

  async function poll() {
    if (document.hidden || SKIP.test(location.pathname)) return;
    var first = await status();
    if (!first) return;
    if (!first.locked) { hideLine(); return; }
    await wait(CONFIRM_MS);
    var second = await status();
    if (second && second.locked) showLine();
  }

  window.AutonomyVaultLock = {
    _internals: { status: status, confirmedLocked: confirmedLocked, unlockUrl: unlockUrl,
                  saidNotNow: saidNotNow, justUnlocked: justUnlocked, onLoad: onLoad, poll: poll,
                  NOT_NOW: NOT_NOW, JUST_UNLOCKED: JUST_UNLOCKED },
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', onLoad);
  } else {
    onLoad();
  }
  setInterval(poll, POLL_MS);
})();
