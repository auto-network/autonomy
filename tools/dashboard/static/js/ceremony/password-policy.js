/* What a NEW password must be (creating the identity, changing the password).
 *
 * The sealed identity is handed to anybody who reaches the dashboard, on
 * purpose (the browser needs it before signing in), so its only protection
 * is the password: somebody who copied it once can guess without limit and
 * without anybody noticing. Hence at least 12 characters, and the common
 * ones refused. Checked in the browser; nothing is sent. Existing passwords
 * are not touched: this applies only where a password is chosen.
 *
 * Characters are counted as a person sees them (grapheme clusters, not
 * UTF-16 units), after trimming spaces at the ends. Spaces inside, accents
 * and any script are welcome.
 */

export const PASSWORD_MIN = 12;
export const PASSWORD_HINT = 'At least 12 characters. Four words you make up are easy to keep and hard to guess.';
export const PASSWORD_TOO_SHORT = 'Use at least 12 characters.';
export const PASSWORD_TOO_EASY = 'That’s too easy to guess. Your password is what protects your identity, also from somebody who could try many times.';
export const PASSWORD_COMMON_WORDS = 'Those words are among the first that get tried. Take less usual ones.';

// A short list of the words people reach for first, as the base of a
// longer password ("Password1234", "welcome!!!!!"). Not a dictionary: the
// length rule does the rest.
const COMMON = new Set([
  'password', 'passw0rd', 'passwort', 'motdepasse', 'contraseña', 'qwerty', 'qwertz', 'azerty',
  'qwertyuiop', 'asdfghjkl', 'zxcvbnm', 'qazwsx', '1q2w3e4r', '1qaz2wsx', 'abc', 'abcdef',
  'letmein', 'welcome', 'iloveyou', 'admin', 'administrator', 'root', 'login', 'user', 'guest',
  'changeme', 'secret', 'default', 'test', 'master', 'monkey', 'dragon', 'shadow', 'sunshine',
  'princess', 'football', 'baseball', 'soccer', 'hockey', 'superman', 'batman', 'starwars',
  'trustno1', 'whatever', 'freedom', 'hello', 'charlie', 'michael', 'jennifer', 'computer',
  'internet', 'autonomy', 'dashboard', 'iphone', 'apple', 'google', 'summer', 'winter',
  'spring', 'autumn', 'january', 'december', 'love', 'lovely', 'family', 'mypassword',
  'mysecret', 'opensesame', 'access', 'temp', 'pass', 'pw',
  // the languages people here use
  'sommer', 'frühling', 'herbst', 'hallo', 'schatz', 'liebe', 'bonjour', 'soleil', 'amour',
  'hola', 'amor', 'ciao', 'iloveu',
]);

function graphemes(text) {
  try {
    if (typeof Intl !== 'undefined' && Intl.Segmenter) {
      return Array.from(new Intl.Segmenter(undefined, { granularity: 'grapheme' }).segment(text), (s) => s.segment);
    }
  } catch (e) { /* fall back to code points */ }
  return Array.from(text);
}

/** How many characters a person sees, spaces at the ends not counted. */
export function passwordLength(password) {
  return graphemes(String(password || '').normalize('NFC').trim()).length;
}

function folded(text) {
  return String(text || '').normalize('NFC').toLowerCase().replace(/\s+/g, '');
}

function sequential(text) {
  if (text.length < 4) return false;
  let up = true; let down = true;
  for (let i = 1; i < text.length; i += 1) {
    const d = text.charCodeAt(i) - text.charCodeAt(i - 1);
    if (d !== 1) up = false;
    if (d !== -1) down = false;
  }
  return up || down;
}

// The usual disguises read back (P@ssw0rd → password); 1 and ! may stand
// for i or for l, so both readings are tried.
const SWAPS = { '@': 'a', '4': 'a', '0': 'o', '3': 'e', '5': 's', '$': 's', '7': 't' };
function unswapped(text, one) {
  return Array.from(text, (c) => (c === '1' || c === '!') ? one : (SWAPS[c] || c)).join('');
}

// Keyboard rows, forwards and backwards; any piece of four or more counts.
const ROWS = ['qwertyuiop', 'asdfghjkl', 'zxcvbnm', 'qwertzuiop', 'yxcvbnm', 'azertyuiop', 'wxcvbn',
  '1q2w3e4r5t6y7u8i9o0p', '1qaz2wsx3edc4rfv5tgb', 'qazwsxedcrfvtgbyhnujmikolp', 'abcdefghijklmnopqrstuvwxyz'];
const ROW_PIECES = (() => {
  const out = new Set();
  for (const row of ROWS) {
    for (const r of [row, Array.from(row).reverse().join('')]) {
      for (let n = r.length; n >= 4; n -= 1) for (let i = 0; i + n <= r.length; i += 1) out.add(r.slice(i, i + n));
    }
  }
  return Array.from(out).sort((a, b) => b.length - a.length);
})();

function takeOut(text, pieces) {
  let left = text; let taken = 0;
  for (const p of pieces) {
    if (p && left.includes(p)) { taken += left.split(p).length - 1; left = left.split(p).join(''); }
  }
  return { left, taken };
}

/**
 * Whether *password* may be chosen. Returns null when it may, otherwise
 * { code, message } with code 'short', 'easy' or 'words'.
 *
 * One rule, on what is LEFT: read the password folded (small letters, no
 * spaces), as written and with the usual disguises read back; take out
 * every common word, every part of the person's name (three letters or
 * more) and keyboard rows and their pieces, longest first, then all digits
 * and signs. Fewer than four letters left is too easy; so is a password of
 * three or fewer different characters.
 */
export function checkNewPassword(password, { name = '' } = {}) {
  if (passwordLength(password) < PASSWORD_MIN) return { code: 'short', message: PASSWORD_TOO_SHORT };
  const flat = folded(password);
  if (new Set(Array.from(flat)).size <= 3) return { code: 'easy', message: PASSWORD_TOO_EASY };
  const names = [folded(name), ...String(name || '').split(/[\s.,_-]+/).map(folded)].filter((n) => n.length >= 3);
  const words = [...COMMON, ...names].sort((a, b) => b.length - a.length);
  let fewest = Infinity; let wordsTaken = 0;
  for (const reading of new Set([flat, unswapped(flat, 'i'), unswapped(flat, 'l')])) {
    const byWords = takeOut(reading, words);
    const byRows = takeOut(byWords.left, ROW_PIECES);
    const letters = graphemes(byRows.left.replace(/[\p{N}\p{P}\p{S}]+/gu, '')).length;
    if (letters < fewest) { fewest = letters; wordsTaken = byWords.taken; }
  }
  if (fewest >= 4) return null;
  return wordsTaken >= 3 ? { code: 'words', message: PASSWORD_COMMON_WORDS }
    : { code: 'easy', message: PASSWORD_TOO_EASY };
}

// ── the meter ─────────────────────────────────────────────────────────

// What is said again adds nothing: a sign held down, a word, or the whole
// typed twice.
function onceOnly(text) {
  const words = [...new Set(text.split(/\s+/))];
  const once = words.join(' ').replace(/(.)\1{2,}/gu, '$1');
  const again = (once + once).indexOf(once, 1);
  return { words, once: again < once.length ? once.slice(0, again) : once };
}

// Random signs, as a password manager proposes them: at least 14, three of
// the four kinds, ten different ones, and the kinds alternate. Words with
// capitals, a year and a ! have the kinds, too, but all that isn't a letter
// stands in one heap at the end.
const KINDS = [/\p{Ll}/u, /\p{Lu}/u, /\p{N}/u, /[^\p{L}\p{N}\s]/u];
function asProposed(once) {
  const signs = Array.from(once);
  const kinds = signs.map((c) => KINDS.findIndex((k) => k.test(c)));
  const changes = kinds.filter((k, i) => i && k !== kinds[i - 1]).length;
  return signs.length >= 14 && new Set(kinds).size >= 3 && new Set(signs).size >= 10 && changes >= 5
    && !/[^\p{L}]{3,}$/u.test(once);
}

/**
 * What the meter beside the field shows; checkNewPassword() decides, this
 * only says it: { level, word, fill, may }. level is 'none', 'short',
 * 'easy', 'ok' or 'strong'; fill runs from 0 to 1; may is whether it can be
 * chosen. Strong: 20 characters, or four different words with 16, or what a
 * password manager proposes. Nothing is kept, logged or sent.
 */
export function passwordStrength(password, { name = '' } = {}) {
  const says = (level, word, fill, may) => ({ level, word, fill, may });
  const length = passwordLength(password);
  if (!length) return says('none', '', 0, false);
  if (length < PASSWORD_MIN) return says('short', 'Too short', 0.3 * length / PASSWORD_MIN, false);
  if (checkNewPassword(password, { name })) return says('easy', 'Too easy to guess', 0.3, false);
  const { words, once } = onceOnly(String(password).normalize('NFC').trim());
  const long = passwordLength(once);
  const strong = long >= 20 || (long >= 16 && words.filter((w) => passwordLength(w) >= 3).length >= 4) || asProposed(once);
  return strong && new Set(once).size >= 8 ? says('strong', 'Strong', 1, true) : says('ok', 'OK', 0.65, true);
}
