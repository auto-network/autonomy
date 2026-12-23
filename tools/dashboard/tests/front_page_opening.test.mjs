/* The app opens at home, and shows nothing else first. Drives the shipped script of base.html, which runs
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

function open(pathname, kept = {}, { framed = false, search = '', hash = '' } = {}) {
  const out = { classes: [], vars: {} }, window = {};
  window.parent = framed ? {} : window;
  new Function('window', 'location', 'localStorage', 'document', early)(window, { pathname, search, hash, replace: (to) => { out.to = to; } }, { getItem: (k) => (k in kept ? kept[k] : null) },
    { body: { classList: { add: (...c) => out.classes.push(...c) }, style: { setProperty: (k, v) => { out.vars[k] = v; } } } });
  return out;
}
const look = { frontPageLook: '{"bg":"#eee","ink":"#111"}' };

test('it is the first thing the page does', () => assert.ok(body.indexOf('<script>') < body.indexOf('<nav') && body.indexOf('<script>') < body.indexOf('<header')));
test('home has its own header and colors from the start; no other page does', () => {
  assert.deepEqual(open('/summary', look), { classes: ['front-page', 'opening'], vars: { '--fp-bg': '#eee', '--fp-ink': '#111' } });
  for (const at of ['/beads', '/sessions', '/session/a/b']) assert.deepEqual(open(at, look), { classes: [], vars: {} });
});
test('colors that cannot be read: home as usual', () => assert.deepEqual(open('/summary', { frontPageLook: 'null' }), { classes: ['front-page', 'opening'], vars: {} }));
test('in the frame of an app loaded before: the page itself, never the app inside the app', () => {
  assert.deepEqual(open('/summary', look, { framed: true }), { classes: [], vars: {}, to: '/summary?frame=1' });
  assert.equal(open('/summary', {}, { framed: true, search: '?document=n1', hash: '#x' }).to, '/summary?frame=1&document=n1#x');
  for (const [at, search] of [['/beads', ''], ['/summary', '?frame=1'], ['/summary', '?document=n1&frame=1']]) assert.equal(open(at, {}, { framed: true, search }).to, undefined, at + search);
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
test('home is drawn before the plugins are asked for, and where it opens is decided before that; every other page after', async () => {
  const boot = app.slice(app.lastIndexOf('(async () => {'));
  for (const [at, want] of [['/summary', 'land,place,route at once,plugins,sidebar'], ['/beads', 'plugins,sidebar,route']]) {
    const did = [], say = (x) => () => { did.push(x); };
    await new Function('window', 'document', '_frontPlaceOfARestart', 'route', '_renderSidebarPlugins', '_landAtHome', '_pluginScriptSrc', 'return ' + boot)(
      { location: { pathname: at }, Autonomy: { refreshPlugins: async () => { did.push('plugins'); return []; } }, dispatchEvent() {} }, { addEventListener() {} },
      say('place'), (o) => { did.push(o && o.atOnce ? 'route at once' : 'route'); }, say('sidebar'), say('land'), String);
    assert.equal(did.join(), want);
  }
});
