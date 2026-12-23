// Random evenings on one question of the front page: taps, outages, lost replies and requests that hang, against a server with the real
// rule (asks.py: one answer stands until it is taken back, and a number is known). Whatever happens, the last thing they did is what stands,
// or they were told that it isn't; and what they answered on another
// device since is never taken away in silence. And at every moment the page shows what they did last, or what the server said once that was
// settled, never an older state, and not theirs for longer than that. By auto-1222-192551, who found the fault it guards against (2026-12-23).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
const { make, hold } = createRequire(import.meta.url)('../plugins/summary/page/again.js');

const tick = () => new Promise(r => setImmediate(r));
const random = seed => () => { seed = (seed * 1103515245 + 12345) & 0x7fffffff; return seed / 0x7fffffff; };

/* rules: hinge: what follows a taking back depends on it; named: it says which answer it means; tells: the server says when another one stands;
   desk: a second device answers now and then; keeps: a state that doesn't know what is under way doesn't hide it; watch: the page asks for states */
async function evening(R, { hinge = true, named = true, tells = true, desk = false, keeps = true, watch = false } = {}) {
  let t = 0, desks = null, robbed = null, count = 0, waits = [], stands = null, shown = null, last = null, lied = null, polls = 0, taps = 2 + Math.floor(R() * 5), s = 0;
  const known = {}, trace = [], down = [], sec = x => Math.round(x / 1e3);
  for (let i = 0; i < 4; i++) { s += R() * 90e3; const end = s + R() * (R() < 0.3 ? 300e3 : 80e3); down.push([s, end]); s = end; }
  const later = (f, ms) => { const x = { at: t + ms, f }; waits.push(x); return () => { waits = waits.filter(y => y !== x); }; };

  /* stands: {it, name}: the answer and the number it was given under */
  function server(b) {
    if (b.n in known) return known[b.n];
    let status;
    if (b.what === 'revert') {
      if (stands && named && b.only !== stands.name) status = 'changed';
      else { if (stands && stands === desks && b.only !== stands.name) robbed = `the phone took ${stands.it} of the desk away`; stands = null; status = 'reverted'; }
    } else {
      const it = b.what === 'dismiss' ? 'X' : b.option;
      if (stands && stands.it !== it) status = tells ? 'other' : b.what; else { stands = stands || { it, name: b.n }; status = b.what; }
    }
    trace.push(`${sec(t)} s ${b.what} ${b.option || ''} = ${status}`);
    return known[b.n] = { status, name: stands && stands.name, stands: stands && { it: stands.it, name: stands.name } };
  }
  /* on the desk, where the connection holds: they change what stands there */
  function deskAnswers() {
    if (stands || R() < 0.5) { stands = desks = { it: 'DEF'[Math.floor(R() * 3)], name: 'desk' + ++count }; trace.push(`${sec(t)} s DESK ${stands.it}`); }
    if (count < 3) later(deskAnswers, R() * 200e3);
  }
  /* the phone's own clock, which it sets back by an hour once in a while when the network returns */
  let clock = 0; if (R() < 0.3) later(() => { clock -= 3600e3; trace.push(`${sec(t)} s the clock is set back`); }, R() * 300e3);
  const again = make({ now: () => t + clock, later, fetch: (_path, init) => {
    const b = JSON.parse(init.body), off = down.some(([x, y]) => t >= x && t < y), z = R();
    if (off) return z < 0.5 ? Promise.reject(new Error('no connection')) : Promise.resolve({ ok: false, status: 503, json: async () => ({}) });
    const d = server(b);
    return z < 0.12 ? Promise.reject(new Error('the reply was lost')) : z < 0.17 ? new Promise(() => {}) : Promise.resolve({ ok: true, status: 200, json: async () => d });
  } });

  /* the page: what its one question shows, and the states it asks for, which may take long, fail, and arrive after a tap */
  const kept = keeps ? hold() : { tap() {}, last: () => true, settle() {}, over() {}, held() {}, asking: () => 0 }, state = a => ({ orgs: [{ id: 'o', topics: [{ id: 't', asks: [{ id: 'q', ...(a ? { answer: a } : {}) }] }] }] });
  let raw = { a: null, at: 0 }, open = 0, settledAt = 0;
  function take(a, asked, why, turn) {
    const x = state(a); kept.over(x, turn); shown = x.orgs[0].topics[0].asks[0].answer || null;
    const it = shown && shown.it; trace.push(`${sec(t)} s ${why}, page shows ${it}`);
    // and the other way round: all is settled, the server was asked after that, and the page still holds on to theirs
    if (open === 0 && asked > settledAt && kept.held('q')) lied = lied || `${sec(t)} s: the page holds on to ${it}, and all was settled at ${sec(settledAt)}`;
    if (last && !last.told && it !== last.want && !(open === 0 && asked >= settledAt)) lied = lied || `${sec(t)} s: ${it} is shown, their last tap was ${last.want}`;
  }
  function poll() {
    const asked = t, turn = kept.asking(), a = stands && { it: stands.it, name: stands.name }, off = down.some(([x, y]) => t >= x && t < y);
    if (!off) later(() => { if (asked >= raw.at) { raw = { a, at: asked, turn }; take(a, asked, `state of ${sec(asked)}`, turn); } }, R() < 0.8 ? R() * 2e3 : R() * 25e3);
    if (++polls < 40) later(poll, 2e3 + R() * 22e3);
  }

  function tap() {
    const o = shown ? { what: 'revert', only: shown.name } : R() < 0.2 ? { what: 'dismiss' } : { what: 'answer', option: 'ABC'[Math.floor(R() * 3)] }, was = shown;
    if (o.what === 'revert') shown = null; else { o.n = `phone-${sec(t)}-${++count}-x`; shown = { it: o.what === 'dismiss' ? 'X' : o.option, name: o.n }; }
    const mine = shown, me = last = { want: shown && shown.it, told: false };
    trace.push(`${sec(t)} s TAP ${o.what} ${o.option || ''}`); open++; const mark = kept.tap('q', shown, { id: 'q' }, { id: 't' }, { id: 'o' });
    const done = (failed, now) => { open--; settledAt = t; if (now !== undefined && shown === mine && kept.last('q', mark)) shown = now; kept.settle('q', shown, failed); if (failed && !kept.held('q')) take(raw.a, raw.at, 'given up', raw.turn || 0); };
    again.send(o.what, o, 'question', o.what === 'answer' ? 3600e3 : 50e3, hinge && o.what === 'revert').then(d => {
      if (d.status === 'other' || d.status === 'changed') { me.told = true; done(false, d.stands); } else { if (mine && d.name) mine.name = d.name; done(false); }
      later(() => { if (!down.some(([x, y]) => t >= x && t < y)) { raw = { a: stands && { it: stands.it, name: stands.name }, at: t, turn: kept.asking() }; take(raw.a, t, 'state after it', raw.turn); } }, 300);
    }, () => { me.told = true; done(true, was); });
    if (--taps) later(tap, R() * (R() < 0.5 ? 8e3 : 70e3));
  }
  if (watch) later(poll, 1e3);
  later(tap, R() * 60e3); if (desk) later(deskAnswers, R() * 300e3);
  for (let i = 0; waits.length && t < 8000e3 && i < 9000; i++) { waits.sort((x, y) => x.at - y.at); const x = waits.shift(); t = x.at; x.f(); for (let k = 0; k < 8; k++) await tick(); }
  const ends = stands && stands.it, wrong = desk ? !!robbed : !last.told && ends !== last.want;
  return { wrong, lied, told: last.told, text: `they want ${last.want}, ${ends} stands; ${robbed || ''} ${lied || ''}\n${trace.join('\n')}\naway: ${down.map(d => d.map(sec).join('-')).join()}` };
}
async function many(n, rules) { const R = random(20261223), l = []; for (let i = 0; i < n; i++) l.push(await evening(R, rules)); return l; }
const first = l => { const wrong = l.filter(x => x.wrong); return wrong.length + ' evenings went wrong in silence; the first:\n' + (wrong[0] || {}).text; };

test('their last word stands, or they are told', async () => {
  const l = await many(400); assert.ok(!l.some(x => x.wrong), first(l)); assert.ok(l.filter(x => !x.told).length > 250, 'most evenings simply work');
});
test('and what they answered on another device since is not taken away', async () => {
  const l = await many(400, { desk: true }); assert.ok(!l.some(x => x.wrong), first(l));
});
test('at every moment the page shows what they did last, or what the server said after that was settled', async () => {
  for (const desk of [false, true]) { const l = await many(250, { desk, watch: true }), wrong = l.filter(x => x.lied); assert.equal(wrong.length, 0, wrong.length + ' evenings; the first:\n' + (wrong[0] || {}).text); }
});
test('these evenings do find the faults they are for', async () => {
  assert.ok((await many(60, { keeps: false, watch: true })).some(x => x.lied), 'a state that does not know what is under way');
  assert.ok((await many(400, { hinge: false, tells: false })).some(x => x.wrong), 'the taking back given up on its own, and nobody told');
  assert.ok((await many(400, { desk: true, named: false })).some(x => x.wrong), 'a taking back that does not say which answer it means');
});
