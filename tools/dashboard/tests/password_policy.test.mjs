/* A new password: at least 12 characters as a person counts them, the common
 * ones refused; and the one place a password becomes a key (NFC when
 * sealing, as typed then NFC when opening).
 *
 *   node --test tools/dashboard/tests/password_policy.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { checkNewPassword, passwordLength, passwordStrength, PASSWORD_HINT, PASSWORD_TOO_EASY, PASSWORD_TOO_SHORT, PASSWORD_COMMON_WORDS }
  from '../static/js/ceremony/password-policy.js';
import { createPasswordFactor, openPasswordFactor } from '../static/js/ceremony/root-factor-policy.js';
import { openWithPassword } from '../static/js/ceremony/password-key.js';

const ok = (p, name = '') => assert.equal(checkNewPassword(p, { name }), null, JSON.stringify(p));
const easy = (p, name = '') => assert.ok(['easy', 'words'].includes((checkNewPassword(p, { name }) || {}).code), JSON.stringify(p));

test('11 characters are refused, 12 are enough', () => {
  assert.equal(checkNewPassword('tide harbou').message, PASSWORD_TOO_SHORT);
  ok('tide harbour');
});

test('spaces at the ends are not counted, but nothing is cut off', () => {
  assert.equal(passwordLength('  tide harbou  '), 11);
  assert.equal(checkNewPassword('  tide harbou  ').code, 'short');
});

test('characters are counted as a person sees them', () => {
  assert.equal(passwordLength('é'), 1);                       // é as e + accent
  assert.equal(passwordLength('\u{1F468}‍\u{1F469}‍\u{1F467}'), 1);   // one family emoji
});

test('spaces, umlauts and other scripts are welcome', () => {
  ok('grün über Zürich');
  ok('correct horse battery staple');
  ok('кошка ловит мышей');
});

test('the common ones are refused, also with digits or a sign behind them', () => {
  for (const p of ['password1234', 'Password1234', 'Welcome!!!!!', 'qwertyuiop12', 'autonomy2026!']) easy(p);
});

test('repeated characters and runs are refused', () => {
  for (const p of ['aaaaaaaaaaaa', 'abababababab', '123456789012', 'abcdefghijkl', '000000000000']) easy(p);
});

test('the person\'s own name is refused', () => {
  easy('Maya Chen 2024', 'Maya Chen');
  easy('mayachenmayachen', 'Maya Chen');
  ok('maya walks the harbour', 'Maya Chen');   // a name inside real words is fine
});

test('the first guesses are refused (both reviewers\' examples)', () => {
  for (const p of ['passwordpassword', 'Password Password', 'sunshine sunshine', 'Password1!Password1!',
    'P@ssw0rd1234', 'Summer2026Winter', '1q2w3e4r5t6y', 'password password', 'iloveyouiloveyou',
    'letmein letmein', 'summer2026summer', 'welcome to autonomy', 'aaaabbbbcccc', '123456789012345678']) easy(p);
  easy('jeremyjeremy1', 'Jeremy Spilman');
  easy('maya.chen.1990', 'Maya Chen');
});

test('four common words get their own sentence', () => {
  assert.equal(checkNewPassword('apple dragon winter monkey').message, PASSWORD_COMMON_WORDS);
});

test('less usual words pass', () => {
  ok('lampe wolke gabel fluss');
  ok('correct horse battery');
  ok('Übergrößenträger');
  ok('blue stone cat lantern');
  ok('apple monkey winter river');   // 'river' is left
  ok('Müller trinkt grünen Tee am Fluss');
});

test('the hint is the operator-facing sentence', () => {
  assert.equal(PASSWORD_HINT, 'At least 12 characters. Four words you make up are easy to keep and hard to guess.');
});

const ROOT = 'ab'.repeat(32);
const COMPOSED = 'grün über Zürich';                 // ü as one character
const DECOMPOSED = COMPOSED.normalize('NFD');         // u + combining diaeresis

test('sealed composed, opened decomposed', async () => {
  const { factor, seed } = await createPasswordFactor(ROOT, 'password', COMPOSED, 10000);
  const opened = await openPasswordFactor(ROOT, factor, DECOMPOSED);
  assert.deepEqual(Array.from(opened), Array.from(seed));
});

test('sealed decomposed, opened composed', async () => {
  const { factor, seed } = await createPasswordFactor(ROOT, 'password', DECOMPOSED, 10000);
  const opened = await openPasswordFactor(ROOT, factor, COMPOSED);
  assert.deepEqual(Array.from(opened), Array.from(seed));
});

test('an old secret sealed with the decomposed form still opens as typed', async () => {
  // Before NFC sealing, the bytes were exactly what was typed.
  const salt = crypto.getRandomValues(new Uint8Array(16));
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const raw = await crypto.subtle.importKey('raw', new TextEncoder().encode(DECOMPOSED), 'PBKDF2', false, ['deriveKey']);
  const key = await crypto.subtle.deriveKey({ name: 'PBKDF2', hash: 'SHA-256', salt, iterations: 10000 },
    raw, { name: 'AES-GCM', length: 256 }, false, ['encrypt']);
  const sealed = await crypto.subtle.encrypt({ name: 'AES-GCM', iv }, key, new Uint8Array([1, 2, 3]));
  const open = (pw) => openWithPassword(pw, async (material) => {
    const k = await crypto.subtle.deriveKey({ name: 'PBKDF2', hash: 'SHA-256', salt, iterations: 10000 },
      material, { name: 'AES-GCM', length: 256 }, false, ['decrypt']);
    return new Uint8Array(await crypto.subtle.decrypt({ name: 'AES-GCM', iv }, k, sealed));
  });
  assert.deepEqual(Array.from(await open(DECOMPOSED)), [1, 2, 3]);
  await assert.rejects(open('wrong password!'));
});

test('the meter says what the rule decides, in one word', () => {
  const says = (p, level, word, name = 'Maya Lind') => {
    const seen = passwordStrength(p, { name });
    assert.deepEqual([seen.level, seen.word], [level, word], JSON.stringify(p));
    assert.equal(seen.may, level !== 'none' && checkNewPassword(p, { name }) === null, JSON.stringify(p));
    assert.ok(seen.fill >= 0 && seen.fill <= 1);
  };
  for (const p of ['', '   ']) says(p, 'none', '');
  for (const p of ['a', 'elevenchars', '  elevenchars  ']) says(p, 'short', 'Too short');     // spaces at the ends don't make twelve
  for (const p of ['Password1234', 'qwertyuiop123456', 'aaaaaaaaaaaaaaaa', 'Maya Maya Maya!', '1234567890123']) says(p, 'easy', 'Too easy to guess');
  for (const p of ['kitchentable', 'lamp river stone', 'summerholiday2024', 'Sunflowerfield2024!', 'MayaBerlin1987!!', 'MyDogRex2024!!', 'the and for you',
    'kitchenkitchenkitchen', 'lamp stone lamp stone lamp stone']) says(p, 'ok', 'OK');          // said again adds nothing
  for (const p of ['purple lamp river stone', 'Straßenbahn im Regen heute', 'дом река лампа стол',
    'x7KpQ2mVz9RtWb4', 'dokvyt-6bysxy-wIkqof', 'q8Rt2ZvB5nXw1Lk']) says(p, 'strong', 'Strong');  // the last three as browsers propose them
});

test('the bar never goes back while one goes on typing words', () => {
  let before = -1;
  for (let n = 0; n <= 'purple lamp river stone'.length; n += 1) {
    const { fill } = passwordStrength('purple lamp river stone'.slice(0, n));
    assert.ok(fill >= before, String(n)); before = fill;
  }
});
