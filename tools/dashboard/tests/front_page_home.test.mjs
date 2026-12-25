/* The app tells the front page that somebody comes home: by the house, or by starting the app; not when they come back to it. Drives the shipped code of app.js. */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const app = readFileSync(path.join(path.dirname(fileURLToPath(import.meta.url)), '../static/app.js'), 'utf8');
const slice = (name) => { const i = app.indexOf(name); assert.ok(i >= 0, name); return app.slice(i, app.indexOf('\n}\n', i) + 3); };
const said = app.slice(app.indexOf('  window.FRONT_PAGE_PLACE ='), app.indexOf("  // Its own address in the frame"));

function run({ at = '/summary', search = '', state = null, standalone = false, stored = { org: 'o' }, page = null } = {}) {
  const [pathname] = [at], location = { pathname, search, hash: '' }, window = { location, navigator: { standalone }, addEventListener() {} };
  const history = { state, replaceState(s, _t, to) { this.state = s; if (to) { location.pathname = to.split(/[?#]/)[0]; location.search = ''; } }, pushState(s, _t, to) { this.state = s; location.pathname = to; location.search = ''; } };
  const known = { window, history, URLSearchParams, Date, String, Number, JSON, localStorage: { getItem: (k) => (k === 'frontPagePlace' && stored ? JSON.stringify(stored) : null) }, sessionStorage: { getItem: () => null }, _FRONT_PLACE_KEY: 'frontPagePlace', _LAST_SESSION_KEY: 'last',
    document: { getElementById: (id) => (id === 'summary-frame' && page ? { contentWindow: page } : null) }, _stopGoing() {}, _recordOperatorActivity() {}, _samePage: () => false, _place: () => 0, _belowOf: () => null, _trail: () => [], _thisStep: () => ({}), _frontPagePlace: () => ({}), _isSessionPath: () => false, _step: () => 0, _hereNow() {}, _sessionKnown: () => false };
  const drawn = [], code = 'let _opensHome=false,_visit=0;' + ['function _storedFrontPlace', 'function _frontPlaceOfARestart', 'async function _landAtHome', 'function navigateTo'].map(slice).join('\n')
    + `function route(){${said};drawn.push([window.location.pathname, window.FRONT_PAGE_OPENS, !!window.FRONT_PAGE_PLACE]);}\nreturn {land:_landAtHome,restart:_frontPlaceOfARestart,go:navigateTo,route};`;
  const all = { ...known, drawn };
  return { ...new Function(...Object.keys(all), code)(...Object.values(all)), drawn, history, location };
}

test('the app starts: home', async () => { const a = run({ search: '?home=1' }); await a.land(); a.restart(); a.route(); assert.deepEqual(a.drawn, [['/summary', true, true]]); });
test('the installed app started by a link to one card: that card, not the place from before', async () => { const a = run({ standalone: true, search: '?card=a1' }); await a.land(); a.restart(); a.route(); assert.deepEqual(a.drawn, [['/summary', false, false]]); });
test('the installed app starts on the page itself: home', async () => { const a = run({ standalone: true }); await a.land(); a.restart(); a.route(); assert.deepEqual(a.drawn, [['/summary', true, true]]); });
test('the page is loaded anew where they were, or opened by its address: not home', async () => {
  for (const o of [{ state: { front: { org: 'x' } }, standalone: true }, { state: { front: { org: 'x' } }, search: '?home=1' }, {}]) { const a = run(o); await a.land(); a.restart(); a.route(); assert.equal(a.drawn[0][1], false, JSON.stringify(o)); }
});
test('the house: home, once; coming back to it later is coming back', () => { const a = run({ at: '/beads' }); a.go('/'); a.go('/sessions'); a.location.pathname = '/summary'; a.route(); assert.deepEqual(a.drawn.map((d) => d.slice(0, 2)), [['/summary', 'house'], ['/sessions', false], ['/summary', false]]); });
test('a link to the page: not home', () => { const a = run({ at: '/beads' }); a.go('/summary?document=n1'); assert.equal(a.drawn[0][1], false); });
test('the house on the page itself: the page is told, nothing is drawn anew, and nothing is left over', () => {
  let told = 0; const a = run({ page: { AutoPage: { home: () => { told += 1; } } } }); a.go('/'); assert.deepEqual([told, a.drawn], [1, []]); a.go('/beads'); assert.equal(a.drawn[0][1], false);
  const b = run({ page: {} }); b.go('/'); assert.deepEqual(b.drawn, []);
});
