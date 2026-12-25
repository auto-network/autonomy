// Your own Auto: its figure, its voice, and the sentence it says (your-auto.js).
const { it, beforeEach } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const STATIC = path.join(__dirname, '..', 'static');
const FILE = path.join(STATIC, 'js', 'your-auto.js');
let w, YA, played, moves;

beforeEach(() => {
  w = new JSDOM('<div id="h"></div>', { url: 'https://dash.test/', runScripts: 'outside-only' }).window;
  played = [];
  w.Audio = class { constructor(src) { this.src = src; this.currentTime = 0; played.push(this); } play() { return Promise.resolve(); } pause() { this.paused = true; } };
  moves = [];
  w.matchMedia = () => ({ matches: true });
  w.eval(fs.readFileSync(path.join(STATIC, 'js', 'lib', 'auto-moves.js'), 'utf8'));
  w.AutoMoves.play = (svg, key) => { moves.push(key); return { stop() {} }; };
  w.eval(fs.readFileSync(FILE, 'utf8'));
  YA = w.AutonomyYourAuto;
});
const host = () => w.document.getElementById('h');
const said = () => w.document.querySelector('.ya-said').textContent;

it('every voice has a name, a character, words with their times, and its recording in the repository', () => {
  assert.ok(YA.VOICES.length >= 2);
  for (const v of YA.VOICES) {
    assert.ok(v.name && v.is, v.id);
    assert.equal(v.says.length, v.at.length, v.id);
    assert.ok(v.at.every((t, i) => i === 0 ? t === 0 : t > v.at[i - 1]), v.id);
    const size = fs.statSync(path.join(STATIC, 'auto', 'voices', v.id + '.mp3')).size;
    assert.ok(size > 10000 && size < 200000, v.id + ' ' + size);
  }
});

it('nothing plays when it is drawn; the words stand there', () => {
  YA.mount(host(), {});
  assert.equal(played.length, 0);
  assert.equal(said(), YA.VOICES[0].says.join(' '));
});

it('it greets once in this browser, also when the page is loaded anew', () => {
  assert.equal(YA.mount(host(), {}).greet(), true);
  assert.equal(YA.mount(host(), {}).greet(), false);
  assert.equal(played.length, 1);
  assert.match(played[0].src, new RegExp(YA.VOICES[0].id + '\\.mp3$'));
});

it('the punchline is not read before it is said', async () => {
  YA.mount(host(), {}).say();
  assert.equal(said(), YA.VOICES[0].says[0]);
  played[0].currentTime = YA.VOICES[0].at[1] - 0.02;
  played[0].onplaying();
  assert.equal(said(), YA.VOICES[0].says[0]);
  await new Promise((r) => setTimeout(r, 60));
  assert.equal(said(), YA.VOICES[0].says.join(' '));
});

it('choosing a voice plays it, stops the one before, and tells who asked', () => {
  const state = {}, told = [];
  YA.mount(host(), state, (s) => told.push(s.voice));
  const b = w.document.querySelectorAll('.ya-voice');
  b[0].click(); b[1].click();
  assert.equal(played[0].paused, true);
  assert.equal(state.voice, YA.VOICES[1].id);
  assert.deepEqual(told, [YA.VOICES[0].id, YA.VOICES[1].id]);
  assert.equal(b[1].getAttribute('aria-pressed'), 'true');
});

it('sound off is kept: the words come at once and nothing plays, also later', () => {
  YA.mount(host(), {});
  w.document.querySelector('.ya-quiet').click();
  const again = YA.mount(host(), {});
  again.say();
  assert.equal(played.length, 0);
  assert.equal(said(), YA.VOICES[0].says.join(' '));
});

it('a missing recording or a browser that refuses leaves the words', async () => {
  YA.mount(host(), {}).say();
  played[0].onerror();
  assert.equal(said(), YA.VOICES[0].says.join(' '));
  w.Audio.prototype.play = () => Promise.reject(new Error('NotAllowedError'));
  YA.mount(host(), {}).say();
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(said(), YA.VOICES[0].says.join(' '));
});

it('a choice this version does not know shows as the first', async () => {
  w.fetch = async () => ({ ok: true, json: async () => ({ figure: 'dragon', voice: 'nobody' }) });
  assert.deepEqual({ ...await YA.load() }, { ...YA.defaults() });
});

it('saving sends the two ids and nothing else, and a refusal is an error', async () => {
  let sent;
  w.fetch = async (u, o) => { sent = [u, o.method, JSON.parse(o.body)]; return { ok: true, json: async () => ({}) }; };
  await YA.save({ figure: 'flame', voice: 'pip', other: 1 });
  assert.deepEqual(sent, ['/api/auto/choice', 'PUT', { figure: 'flame', voice: 'pip' }]);
  w.fetch = async () => ({ ok: false, status: 403, json: async () => ({ error: 'no' }) });
  await assert.rejects(YA.save({}), /no/);
});

it('three figures; picking one shows it with a small cheer, and is silent', () => {
  const state = {};
  YA.mount(host(), state);
  const b = w.document.querySelectorAll('.ya-look');
  assert.deepEqual([...b].map((x) => x.getAttribute('aria-label')), ['Flame', 'Robot', 'Sprout']);
  b[1].click();
  assert.equal(state.figure, 'robot');
  assert.equal(w.document.querySelector('.ya-me').dataset.id, 'robot');
  assert.deepEqual(moves, ['finished']);
  assert.equal(played.length, 0);
});

it('its mouth moves only while it speaks', () => {
  YA.mount(host(), {}).say();
  const me = w.document.querySelector('.ya-me');
  assert.ok(me.classList.contains('ya-talks'));
  played[0].onended();
  assert.ok(!me.classList.contains('ya-talks'));
});

it('folded: Auto and its sentence, and one line that opens the choice and closes it', () => {
  YA.mount(host(), {}, null, true);
  const more = w.document.querySelector('.ya-more'), choice = w.document.querySelector('.ya-choice');
  assert.deepEqual([more.textContent, choice.hidden], ['Make Auto yours', true]);
  more.click();
  assert.deepEqual([more.textContent, choice.hidden, more.getAttribute('aria-expanded')], ['Done', false, 'true']);
  w.document.querySelectorAll('.ya-voice')[1].click();
  assert.equal(choice.hidden, false, 'a choice leaves it open');
  more.click();
  assert.equal(choice.hidden, true);
  YA.mount(host(), {});
  assert.deepEqual([w.document.querySelector('.ya-more').hidden, w.document.querySelector('.ya-choice').hidden], [true, false]);
});
