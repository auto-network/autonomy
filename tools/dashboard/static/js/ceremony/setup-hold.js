/*
 * The set-up in its new order: a name first, the password only at the address
 * where it will be used. The address needs the person's key, so the key is
 * made before there is a password. Until then it is sealed with a HOLD: 256
 * random bits this browser makes and keeps, an ordinary password factor under
 * its own name. The person never sees it.
 *
 *   localStorage at the dashboard's page on the computer: until the password
 *     is saved, so that a closed page goes on where it stood;
 *   behind the # of the link to the final address, which no server receives;
 *   sessionStorage there: for that tab.
 *
 * Saving the password puts it in and takes the hold out in one signed change.
 * From then on the hold opens nothing, wherever a copy of it may lie.
 *
 * A key that still carries the hold is UNFINISHED. The dashboard reads that
 * off the key itself (tools/dashboard/unfinished_setup.py).
 */
import {
  buildFactorPolicyArmor,
  createPasswordFactor,
  mintPasswordArmor,
  openFactorPolicyArmor,
  openPasswordFactor,
  openRootWithRecovery,
  parseFactorPolicyArmor,
  openArmorWithPassword,
  signFactorPolicyTransition,
} from './root-factor-policy.js';
import { enrolRecoveryCode, newRecoveryCode } from './recovery-enrol.js';
import { checkNewPassword } from './password-policy.js';

export const HOLD_FACTOR = 'hold';
export const PASSWORD_FACTOR = 'password-1';
/** Also read and written by the page that takes the link (tools/network/passkey_gate.py). */
export const HOLD_KEY = 'autonomy.setup.hold';
const HOLD_RE = /^[A-Za-z0-9_-]{43}$/;
/** Nothing is guessed against 256 random bits; the count is the format's least. */
const HOLD_ITERATIONS = 10000;

export const NOT_KEPT = 'This browser can’t keep anything for this page, as in a private window. Open Autonomy in an ordinary window and go on there.';
export const NOT_SAVED = 'That didn’t work. Nothing was changed; try again.';
export const HOLD_ELSEWHERE = 'The set-up was begun in another browser, or at another address in this one. Go on there.';

const storage = (name) => { try { return globalThis[name] || null; } catch (e) { return null; } };
const drop = (name) => { try { storage(name).removeItem(HOLD_KEY); } catch (e) { /* nothing is kept there */ } };

export function newHold() {
  let binary = '';
  for (const byte of globalThis.crypto.getRandomValues(new Uint8Array(32))) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

/**
 * Keep *hold* in this browser, and no older one beside it: a tab may still
 * have one that opens nothing any more. True only when it can be read back.
 */
export function keepHold(hold, where = 'localStorage') {
  if (!HOLD_RE.test(hold || '')) return false;
  drop(where === 'localStorage' ? 'sessionStorage' : 'localStorage');
  try {
    storage(where).setItem(HOLD_KEY, hold);
    return storage(where).getItem(HOLD_KEY) === hold;
  } catch (e) { return false; }
}

// Two tabs of one browser share its storage, and both may be about to store a
// key. So a hold whose key isn't stored yet lies under a name of its own; it
// takes the hold's place when its key turns out to be the one.
const TRY = HOLD_KEY + '.try.';
const tries = () => { try { return Object.keys(storage('localStorage')).filter((k) => k.startsWith(TRY)); } catch (e) { return []; } };

// A browser writes localStorage to the disk some seconds later. A key must not
// be stored whose hold is only in memory: the computer may be switched off. So
// each hold also goes into a database of this address, written through to the
// disk first. Where there is none (some private windows), or it doesn't
// answer, localStorage stands alone.
const DISK_WAIT_MS = 3000;

function onDisk(mode, act) {
  const work = new Promise((resolve, reject) => {
    const asked = globalThis.indexedDB.open(HOLD_KEY, 1);
    asked.onupgradeneeded = () => asked.result.createObjectStore('holds');
    asked.onerror = () => reject(asked.error);
    asked.onsuccess = () => {
      const db = asked.result;
      const end = (how, what) => { db.close(); how(what); };
      try {
        const all = db.transaction('holds', mode, { durability: 'strict' });
        const request = act(all.objectStore('holds'));
        all.oncomplete = () => end(resolve, request.result);
        all.onabort = all.onerror = () => end(reject, all.error);
      } catch (e) { end(reject, e); }
    };
  });
  let clock;
  const late = new Promise((resolve, reject) => { clock = setTimeout(() => reject(new Error('no answer')), DISK_WAIT_MS); });
  return Promise.race([work, late]).catch(() => null).finally(() => clearTimeout(clock));
}
const keepOnDisk = (hold) => onDisk('readwrite', (holds) => holds.put(hold, hold));

/** Keep *hold* for a key about to be stored: its place, or null when nothing is kept. */
export async function keepTry(hold) {
  const place = TRY + newHold().slice(0, 12);
  try {
    storage('localStorage').setItem(place, hold);
    if (storage('localStorage').getItem(place) !== hold) return null;
  } catch (e) { return null; }
  await keepOnDisk(hold);
  return place;
}

const dropTry = (place) => { try { storage('localStorage').removeItem(place); } catch (e) { /* not there */ } };

/** The key of this try was refused: its hold goes, from the disk too. */
export async function forgetTry(place) {
  let hold = null;
  try { hold = storage('localStorage').getItem(place); } catch (e) { /* not there */ }
  dropTry(place);
  if (hold) await onDisk('readwrite', (holds) => holds.delete(hold));
}

const holdIn = (where) => {
  try { const hold = storage(where).getItem(HOLD_KEY); return HOLD_RE.test(hold || '') ? hold : null; }
  catch (e) { return null; }
};

/** The hold this browser has: this tab's, else the one of this address. */
export function keptHold() { return holdIn('sessionStorage') || holdIn('localStorage'); }

/** Whether something here opens *armor*; then that is the hold from now on. */
export async function findHold(armor) {
  // Read before the first wait: a second look at the same time may put the
  // hold in the key's place meanwhile, and the hold is no key of a link.
  const key = holdIn('sessionStorage');
  const fits = async (hold) => {
    if (!HOLD_RE.test(hold || '')) return false;
    try { (await openWithHold(armor, hold)).seed.fill(0); return true; }
    catch (e) { if (e && e.message === HOLD_ELSEWHERE) return false; throw e; }
  };
  if (await fits(key)) return true;
  // This tab's may be an old one, and another tab has kept the right one since.
  if (await fits(holdIn('localStorage'))) { drop('sessionStorage'); return true; }
  const kept = tries().map((place) => storage('localStorage').getItem(place));
  for (const hold of [...kept, ...(await onDisk('readonly', (holds) => holds.getAll()) || [])]) {
    if (await fits(hold)) { keepHold(hold); tries().forEach(dropTry); return true; }
  }
  // Else it is the key of a link, for one use.
  const carried = await (carrying[key] ||= takeCarried(key).catch((e) => { delete carrying[key]; throw e; }));
  if (carried && await fits(carried)) return keepHold(carried, 'sessionStorage');
  const now = holdIn('sessionStorage');
  if (now && now !== key) return findHold(armor);   // another one came meanwhile
  drop('sessionStorage');
  return false;
}

/** Everything this browser has of the set-up, at once; the promise is for the disk. */
export async function forgetHold() {
  drop('sessionStorage'); drop('localStorage'); tries().forEach(dropTry);
  await onDisk('readwrite', (holds) => holds.clear());
}

// A link never carries the hold, but a key for one use: the hold lies sealed
// with it in the dashboard's memory (carried_hold.py), for ten minutes, and is
// gone once taken. The dashboard is
// asked by a name that comes out of the key and opens nothing.
const LINK = 'autonomy.setup.link.v1\n';
async function linkKey(key) {
  const part = async (what) => new Uint8Array(await globalThis.crypto.subtle.digest('SHA-256', new TextEncoder().encode(LINK + what + '\n' + key)));
  const name = Array.from(await part('name'), (b) => b.toString(16).padStart(2, '0')).join('');
  return { name, seal: await globalThis.crypto.subtle.importKey('raw', await part('seal'), 'AES-GCM', false, ['encrypt', 'decrypt']) };
}
const toText = (bytes) => btoa(String.fromCharCode(...bytes)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
const toBytes = (text) => Uint8Array.from(atob(text.replace(/-/g, '+').replace(/_/g, '/')), (c) => c.charCodeAt(0));

/** *url* with the key of one use behind the #, beside what stands there. */
export async function linkWithHold(url, hold, fetchImpl = globalThis.fetch) {
  if (!HOLD_RE.test(hold || '')) throw new Error(HOLD_ELSEWHERE);
  const key = newHold();
  const { name, seal } = await linkKey(key);
  const iv = globalThis.crypto.getRandomValues(new Uint8Array(12));
  const sealed = new Uint8Array(await globalThis.crypto.subtle.encrypt({ name: 'AES-GCM', iv }, seal, new TextEncoder().encode(hold)));
  const kept = await postJson(fetchImpl, '/api/identity/unfinished/carry', { name, sealed: toText(new Uint8Array([...iv, ...sealed])) });
  if (!kept.ok) throw new Error(kept.error || NOT_SAVED);
  return url + (url.includes('#') ? '&' : '#') + 'h=' + key;
}

// It is handed out once, and a page may ask twice at the same time.
const carrying = {};

/**
 * What the *key* of a link stands for, or null: used, late, or never there.
 * Throws where the dashboard itself didn't answer, as in the first seconds of
 * a new address: the piece still lies there, and the next look asks again.
 */
async function takeCarried(key, fetchImpl = globalThis.fetch) {
  if (!HOLD_RE.test(key || '')) return null;
  const { name, seal } = await linkKey(key);
  const said = await postJson(fetchImpl, '/api/identity/unfinished/carry/take', { name });
  if (!said.ok) throw new Error('Autonomy didn\u2019t answer. Try again in a moment.');
  const { sealed } = said;
  if (!sealed) return null;
  try {
    const bytes = toBytes(sealed);
    return new TextDecoder().decode(await globalThis.crypto.subtle.decrypt({ name: 'AES-GCM', iv: bytes.slice(0, 12) }, seal, bytes.slice(12)));
  } catch (e) { return null; }
}

/** Take what a link brought out of the address line, for this tab. True when something came. */
export function takeHold(win = globalThis.window) {
  const parts = String(win.location.hash || '').replace(/^#/, '').split('&');
  const mine = parts.find((part) => /^h=/.test(part));
  if (mine === undefined) return false;
  const rest = parts.filter((part) => part !== mine).join('&');
  win.history.replaceState(null, '', win.location.pathname + win.location.search + (rest ? '#' + rest : ''));
  if (!HOLD_RE.test(mine.slice(2))) return false;
  // Beside what this browser has for good: findHold() says which one counts.
  try { storage('sessionStorage').setItem(HOLD_KEY, mine.slice(2)); return true; } catch (e) { return false; }
}

/** The key of a new person, sealed with *hold* only. */
export function sealWithHold({ rootSeed, rootPub, hold }) {
  return mintPasswordArmor({ rootSeed, rootPub, password: hold, factorId: HOLD_FACTOR, iterations: HOLD_ITERATIONS });
}

export const isUnfinished = (envelope) => (envelope.factors || []).some((f) => f.factor_id === HOLD_FACTOR);

/** Open the key with the hold: {seed, signingKey, rootPub}; the caller zeroes the seed. */
export async function openWithHold(armor, hold) {
  const envelope = await parseFactorPolicyArmor(armor);
  const factor = envelope.factors.find((f) => f.factor_id === HOLD_FACTOR);
  if (!factor) throw new Error('The set-up is finished.');
  if (!hold) throw new Error(HOLD_ELSEWHERE);
  let seed;
  try { seed = await openPasswordFactor(envelope.root_pub, factor, hold); }
  catch (e) {
    // Only a hold that doesn't fit says so; anything else is not known.
    if (e && e.message === 'password factor did not open') throw new Error(HOLD_ELSEWHERE);
    throw e;
  }
  try {
    const opened = await openFactorPolicyArmor(armor, { [HOLD_FACTOR]: seed });
    return { seed: opened.seed, signingKey: opened.signingKey, rootPub: envelope.root_pub };
  } finally { seed.fill(0); }
}

async function getJson(fetchImpl, path) {
  const r = await fetchImpl(path, { cache: 'no-store', credentials: 'same-origin', headers: { Accept: 'application/json' } });
  const body = await r.json().catch(() => ({}));
  if (!r.ok || body.error) throw new Error(body.error || `${path} answered ${r.status}`);
  return body;
}

async function postJson(fetchImpl, path, payload) {
  const r = await fetchImpl(path, {
    method: 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' }, body: JSON.stringify(payload),
  });
  return r.json().catch(() => ({ ok: false, error: NOT_SAVED }));
}

export const BEGUN_AGAIN = 'Setup was started over. Reload this page to continue.';
// The key can be gone meanwhile: begun again at the computer, or in another tab.
const armorNow = async (fetchImpl) => (await getJson(fetchImpl, '/api/identity/personal').catch((e) => { throw goneMeanwhile(e); })).armored_private_key;
const goneMeanwhile = (e) => (/^no personal identity is stored/.test((e && e.message) || '') ? new Error(BEGUN_AGAIN) : e);
const opensWith = (opening) => opening.then((opened) => { opened.seed.fill(0); return true; }, () => false);

/**
 * Store the recovery *code* in the unfinished key and try it once: only a
 * code that opens what is stored counts as saved.
 */
export async function storeRecovery({ hold, code, fetchImpl = globalThis.fetch }) {
  try { await enrolRecoveryCode({ password: hold, recoveryCode: code, fetchImpl }); }
  catch (e) {
    // Stored already, by an earlier try whose answer was lost? Then it opens.
    if (!/already has a recovery code/.test((e && e.message) || '')) throw e;
  }
  if (!await opensWith(openRootWithRecovery(await armorNow(fetchImpl), code))) {
    throw new Error('Another recovery code is stored already, so the one shown here doesn’t work. Use the one you saved first.');
  }
}

/**
 * One change of the unfinished key, signed by the key itself. *opened* is the
 * key ({seed, signingKey}); *fits* looks at the result before it is stored.
 */
async function change(fetchImpl, envelope, opened, operations, fits) {
  const preview = await postJson(fetchImpl, '/api/identity/factor-policy/preview', {
    base_generation: envelope.generation, operations,
  });
  if (!preview.ok) throw goneMeanwhile(new Error(preview.error || NOT_SAVED));
  const candidate = await buildFactorPolicyArmor({
    rootSeed: opened.seed, rootPub: envelope.root_pub, generation: preview.generation,
    factors: preview.factors, access: preview.access, policy: preview.root_policy,
    recovery: preview.recovery || undefined,
  });
  if (!await fits(candidate)) throw new Error(NOT_SAVED);
  const signature = await signFactorPolicyTransition({
    signingKey: opened.signingKey, baseGeneration: envelope.generation, operations, candidateArmor: candidate,
  });
  const committed = await postJson(fetchImpl, '/api/identity/factor-policy/commit', {
    base_generation: envelope.generation, operations, candidate_armor: candidate, root_signature: signature,
  });
  if (!committed.ok) throw goneMeanwhile(new Error(committed.error || NOT_SAVED));
}

/**
 * Save the password: in one change signed by the key itself the password
 * comes in and the hold goes out. The result is tried before it is stored:
 * it opens with the password and not with the hold.
 */
export async function savePassword(given) {
  try { return await putPasswordIn(given); } catch (e) {
    throw e && e.message === BEGUN_AGAIN ? new Error(`Your password wasn\u2019t saved. ${BEGUN_AGAIN}`) : e;
  }
}

async function putPasswordIn({ hold, password, name = '', fetchImpl = globalThis.fetch }) {
  const refused = checkNewPassword(password, { name });
  if (refused) throw new Error(refused.message);
  const armor = await armorNow(fetchImpl);
  const envelope = await parseFactorPolicyArmor(armor);
  if (!isUnfinished(envelope)) {
    // An earlier try was stored and its answer lost.
    if (await opensWith(openArmorWithPassword(armor, password))) return;
    throw new Error('A password is set already, another one. Sign in with it.');
  }
  const opened = await openWithHold(armor, hold);
  try {
    const { factor, seed } = await createPasswordFactor(envelope.root_pub, PASSWORD_FACTOR, password);
    seed.fill(0);
    await change(fetchImpl, envelope, opened, [
      { op: 'enroll_password', factor, access: true },
      { op: 'set_root_policy', policy: { op: 'factor', factor_id: PASSWORD_FACTOR } },
      { op: 'remove_factor', factor_id: HOLD_FACTOR },
    ], async (candidate) => !isUnfinished(await parseFactorPolicyArmor(candidate))
      && await opensWith(openArmorWithPassword(candidate, password))
      && !await opensWith(openArmorWithPassword(candidate, hold)));
  } finally { opened.seed.fill(0); }
}

/** The unfinished key opened by its saved recovery *code*; the caller zeroes the seed. */
export async function openWithCode({ code, fetchImpl = globalThis.fetch }) {
  const armor = await armorNow(fetchImpl);
  if (!isUnfinished(await parseFactorPolicyArmor(armor))) throw new Error('The set-up is finished.');
  return openRootWithRecovery(armor, code);
}

/**
 * Where the browser of the set-up is gone: *opened* by its recovery code, the
 * key takes a new hold, which this browser keeps. The old one opens nothing
 * from then on.
 */
export async function takeOver({ opened, fetchImpl = globalThis.fetch }) {
  const envelope = await parseFactorPolicyArmor(await armorNow(fetchImpl));
  const hold = newHold();
  if (!keepHold(hold)) throw new Error(NOT_KEPT);
  await keepOnDisk(hold);
  const { factor, seed } = await createPasswordFactor(envelope.root_pub, HOLD_FACTOR, hold, HOLD_ITERATIONS);
  seed.fill(0);
  await change(fetchImpl, envelope, opened, [{ op: 'change_password', factor_id: HOLD_FACTOR, factor }],
    (candidate) => opensWith(openWithHold(candidate, hold)));
}

export { newRecoveryCode };
