/* One browser at the set-up's page, with the real ceremony code against a
 * real dashboard (test_setup_new_order.py). Reads {base, url, local, session,
 * cookies, steps} on stdin; each step is [function of AutonomyOnboarding,
 * argument]. Prints what each answered and what the browser holds then. */
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const js = path.join(path.dirname(fileURLToPath(import.meta.url)), '../../static/js');
const { JSDOM } = createRequire(import.meta.url)('jsdom');
const chunks = [];
for await (const chunk of process.stdin) chunks.push(chunk);
const q = JSON.parse(Buffer.concat(chunks).toString());

const dom = new JSDOM('<!doctype html><body></body>', { url: q.url || q.base + '/welcome', runScripts: 'outside-only' });
const w = dom.window;
w.__AUTONOMY_WELCOME_SHELL__ = true;
Object.defineProperty(w, 'crypto', { value: globalThis.crypto });
w.TextEncoder = TextEncoder; w.Uint8Array = Uint8Array;
for (const [name, held] of [['localStorage', q.local], ['sessionStorage', q.session]]) {
  if (held === null) Object.defineProperty(w, name, { get() { throw new Error('denied'); } });
  else for (const [k, v] of Object.entries(held || {})) w[name].setItem(k, v);
}
// The browser's database, as much of it as the set-up uses: what a
// transaction wrote is there once it has completed. `disk: null`: none.
const disk = q.disk === null ? null : { ...(q.disk || {}) };
if (disk) {
  const later = (target, name, more = {}) => { setTimeout(() => { Object.assign(target, more); if (target[name]) target[name](); }, 0); return target; };
  globalThis.indexedDB = { open: (name) => {
    if (name !== 'autonomy.setup.hold') throw new Error('not in this test');
    return later({}, 'onsuccess', { result: { close() {}, transaction: (store, mode, how) => {
      if (mode === 'readwrite' && how.durability !== 'strict') throw new Error('not written through');
      const all = later({}, 'oncomplete');
      all.objectStore = () => ({
        put: (value, key) => { disk[key] = value; return {}; }, delete: (key) => { delete disk[key]; return {}; },
        clear: () => { for (const key of Object.keys(disk)) delete disk[key]; return {}; }, getAll: () => ({ result: Object.values(disk) }) });
      return all;
    } } });
  } };
}
const native = globalThis.fetch;
const cookies = { ...(q.cookies || {}) };
const asked = [];
let again = false;
const lose = new Set(q.lose || []);          // answers that never arrive
const drop = new Set(q.drop || []);          // requests that never leave
const away = new Set(q.away || []);          // answered by something on the way, not by the dashboard
const fetchHere = async (url, options = {}) => {
  if (away.delete(`${options.method || 'GET'} ${String(url).split('?')[0]}`)) return new Response('<html>Bad Gateway</html>', { status: 502 });
  if (drop.delete(`${options.method || 'GET'} ${String(url).split('?')[0]}`)) throw new TypeError('Failed to fetch');
  const where = String(url).startsWith('http') ? String(url) : q.base + url;
  const headers = { Origin: q.base, ...(options.headers || {}), Cookie: Object.entries(cookies).map(([k, v]) => `${k}=${v}`).join('; ') };
  // One process in the test: after start-again it stands for the next worker.
  const answer = await native(where, { method: options.method || 'GET', headers, body: options.body, redirect: 'manual' });
  for (const line of answer.headers.getSetCookie()) { const [pair] = line.split(';'); const i = pair.indexOf('='); cookies[pair.slice(0, i)] = pair.slice(i + 1); }
  const route = `${options.method || 'GET'} ${String(url).split('?')[0]}`;
  asked.push(`${route} ${answer.status}`);
  if (route.endsWith('POST /api/identity/unfinished/start-again') && answer.ok) again = true;
  if (lose.delete(route)) throw new TypeError('Failed to fetch');
  if (again && route === 'GET /api/ping') return new Response(JSON.stringify({ ok: true, worker: 'the next one' }), { status: 200 });
  return answer;
};
w.fetch = fetchHere;
globalThis.window = w;
for (const name of ['localStorage', 'sessionStorage']) Object.defineProperty(globalThis, name, { configurable: true, get: () => w[name] });
await import(path.join(js, 'network-signon.mjs'));
w.eval(fs.readFileSync(path.join(js, 'network-identity.js'), 'utf8'));
w.eval(fs.readFileSync(path.join(js, 'network-onboarding.js'), 'utf8'));
const O = w.AutonomyOnboarding;
O._internals.deps.load = (p) => import(path.join(js, p));
globalThis.fetch = (url, options) => (String(url).startsWith('/') ? fetchHere(url, options) : native(url, options));

Object.assign(O._internals.tuning, q.tuning || {});

if (q.no_crypto) crypto.subtle.deriveKey = async () => { throw new Error('crypto is away'); };
const said = [];
for (const [name, argument] of q.steps) {
  if (name === 'two looks at once') { said.push({ ok: await Promise.all([O.heldState(), O.heldState()]) }); continue; }
  if (name === 'two looks, the disk slower for the second') {
    const { open } = globalThis.indexedDB;
    let first, opened = 0;
    globalThis.indexedDB.open = (db) => {
      const asked = {};
      (opened++ ? first : Promise.resolve()).then(() => { const real = open(db); real.onsuccess = () => { asked.result = real.result; asked.onsuccess(); }; });
      return asked;
    };
    first = O.heldState();
    said.push({ ok: await Promise.all([first, O.heldState()]) });
    globalThis.indexedDB.open = open;
    continue;
  }
  if (name === 'the sign-in runs out') { for (const k of Object.keys(cookies)) delete cookies[k]; continue; }
  try { said.push({ ok: await O[name](argument) }); }
  catch (e) { said.push({ error: (e && e.message) || String(e), where: q.trace ? e.stack : undefined }); }
}
// The page somebody comes back to (pages/welcome-come-back.js), tapped as
// `page` says: each [method, what stands in the code's field].
if (q.page) {
  w.eval(fs.readFileSync(path.join(js, 'pages/welcome-come-back.js'), 'utf8'));
  const page = Object.assign({ hasIdentity: true, userName: '', reach: null, async refresh() {
    const person = (await (await fetchHere('/api/identity/status')).json()).personal_identity;
    this.hasIdentity = !!person; this.userName = (person || {}).display_name || ''; } }, w.AutonomyWelcomeComeBack);
  page.comeBackHolds();
  await page.refresh();
  for (const [tap, code] of q.page) {
    if (code) page.comeBackCode = code;
    await page[tap]();
    said.push({ ok: { page: page.comeBack, title: page.comeBackTitle(), error: page.comeBackError, name: page.comeBackName, saved: page.comeBackCodeSaved() } });
  }
}
const dump = (name) => { try { return { ...w[name] }; } catch (e) { return null; } };
process.stdout.write(JSON.stringify({ said, asked, cookies, local: dump('localStorage'), session: dump('sessionStorage'), disk,
  url: w.location.href }));
process.exit(0);
