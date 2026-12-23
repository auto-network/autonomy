/* An app that was last on the front page opens on it, and shows nothing else first. Drives the shipped script of base.html, which runs
 * before anything is painted, and the shipped boot of app.js. */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const here = path.dirname(fileURLToPath(import.meta.url));
const base = readFileSync(path.join(here, '../templates/base.html'), 'utf8'), app = readFileSync(path.join(here, '../static/app.js'), 'utf8');
const body = base.slice(base.indexOf('<body class='));
const early = body.slice(body.indexOf('<script>') + 8, body.indexOf('</script>'));

function open(at, kept = {}, session = {}, entry = null, framed = false) {
  const [pathname, search = ''] = at.split('?'), out = { classes: [], vars: {}, state: undefined }, window = {}, location = { pathname, search: search && '?' + search, hash: '', replace: (to) => { out.to = to; } };
  window.parent = framed ? {} : window;
  const store = (m) => ({ getItem: (k) => (k in m ? m[k] : null) });
  new Function('window', 'location', 'localStorage', 'sessionStorage', 'history', 'document', early)(window, location, store(kept), store(session),
    { state: entry, replaceState: (s, _t, p) => { out.state = s; location.pathname = p; } },
    { body: { classList: { add: (...c) => out.classes.push(...c) }, style: { setProperty: (k, v) => { out.vars[k] = v; } } } });
  return { ...out, at: location.pathname };
}
const front = { lastSessionPath: '/summary', frontPagePlace: '{"org":"o","card":"q2"}', frontPageLook: '{"bg":"#eee","ink":"#111"}' };

test('it is the first thing the page does', () => assert.ok(body.indexOf('<script>') < body.indexOf('<nav') && body.indexOf('<script>') < body.indexOf('<header')));
test('last on the front page: there at once, on the same card, in its own colors, with nothing before it', () => {
  for (const at of ['/', '/beads']) {
    const r = open(at, front);
    assert.equal(r.at, '/summary'); assert.deepEqual(r.state, { from: '', front: { org: 'o', card: 'q2' } });
    assert.deepEqual(r.classes, ['front-page', 'opening']); assert.deepEqual(r.vars, { '--fp-bg': '#eee', '--fp-ink': '#111' });
  }
});
test('anything else opens as it did', () => {
  for (const [at, kept] of [['/beads', { lastSessionPath: '/session/a/b' }], ['/beads', {}], ['/sessions', front], ['/beads?q=x', front]]) {
    const r = open(at, kept); assert.equal(r.at, at.split('?')[0]); assert.equal(r.state, undefined); assert.deepEqual(r.classes, []);
  }
});
test('Beads reached by the menu and reloaded stays Beads', () => {
  const r = open('/beads', front, {}, { from: '/summary' }); assert.equal(r.at, '/beads'); assert.deepEqual(r.classes, []);
});
for (const key of ['pending-slot', 'slot-enrolled', 'open-credentials']) {
  test('a pending enrollment (' + key + ') keeps the home page', () => assert.equal(open('/', front, { ['autonomy.factor.' + key]: '{}' }).at, '/'));
}
test('a place or colors that cannot be read: the front page as usual', () => {
  const r = open('/', { ...front, frontPagePlace: '{broken', frontPageLook: 'null' }); assert.equal(r.at, '/summary'); assert.equal(r.state.front, null); assert.deepEqual(r.vars, {});
});
test('in the frame of an app loaded before: the page itself, never the app inside the app', () => {
  const r = open('/summary', {}, {}, null, true); assert.deepEqual([r.to, r.classes], ['/summary?frame=1', []]);
  assert.equal(open('/summary?document=n1', {}, {}, null, true).to, '/summary?frame=1&document=n1');
  for (const at of ['/beads', '/summary?frame=1', '/summary?document=n1&frame=1']) assert.equal(open(at, {}, {}, null, true).to, undefined, at);
});
test('of two pages opened at once only the last is drawn', async () => {
  const from = app.indexOf('let _routeTurn = 0;'), to = app.indexOf("  const isTerminalPage", from), drawn = [], go = [];
  const window = { location: { pathname: '/beads' }, dispatchEvent() {}, Autonomy: { refreshPlugins: () => new Promise((ok) => go.push(ok)) } };
  const route = new Function('window', 'CustomEvent', 'closeGlobalSearch', '_checkVersion', '_renderSidebarPlugins', '_drawWayBack', 'draw', 'let _visit = 0;' + app.slice(from, to) + 'draw(path);}\nreturn route;')(
    window, class {}, () => {}, async () => {}, () => {}, () => {}, (p) => drawn.push(p));
  const first = route(); await null; window.location.pathname = '/summary'; const second = route();
  while (go.length < 2) await new Promise((ok) => setTimeout(ok));
  go.forEach((ok) => ok()); await Promise.all([first, second]);
  assert.deepEqual(drawn, ['/summary']);
});
test('the front page is drawn before the plugins are asked for; every other page after', async () => {
  const boot = app.slice(app.lastIndexOf('(async () => {'));
  for (const [at, want] of [['/summary', 'place,route at once,plugins,sidebar'], ['/beads', 'plugins,sidebar,place,route,restore']]) {
    const did = [], say = (x) => () => { did.push(x); };
    await new Function('window', 'document', '_frontPlaceOfARestart', 'route', '_renderSidebarPlugins', '_maybeRestoreLastSession', '_pluginScriptSrc', 'return ' + boot)(
      { location: { pathname: at }, Autonomy: { refreshPlugins: async () => { did.push('plugins'); return []; } }, dispatchEvent() {} }, { addEventListener() {} },
      say('place'), (o) => { did.push(o && o.atOnce ? 'route at once' : 'route'); }, say('sidebar'), say('restore'), String);
    assert.equal(did.join(), want);
  }
});
