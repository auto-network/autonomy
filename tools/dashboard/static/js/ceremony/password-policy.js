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

/**
 * Whether *password* may be chosen. Returns null when it may, otherwise
 * { code, message } with code 'short' or 'easy'. *name* is the person's
 * own name, which is refused as the base too.
 */
export function checkNewPassword(password, { name = '' } = {}) {
  if (passwordLength(password) < PASSWORD_MIN) return { code: 'short', message: PASSWORD_TOO_SHORT };
  const flat = folded(password);
  // The base without digits and signs around it: "Password1234" → "password".
  const base = flat.replace(/^[\p{N}\p{P}\p{S}]+|[\p{N}\p{P}\p{S}]+$/gu, '');
  const easy =
    COMMON.has(flat) || COMMON.has(base) ||
    /^[\p{N}\p{P}\p{S}]+$/u.test(flat) ||             // only digits and signs
    new Set(Array.from(flat)).size <= 2 ||            // aaaaaaaaaaaa, abababababab
    sequential(flat) || sequential(base) ||           // 123456789012, abcdefghijkl
    /^(.{1,4})\1+$/u.test(flat) ||                    // a short piece repeated
    [folded(name), ...String(name || '').split(/\s+/).map(folded)]
      .filter((n) => n.length >= 3).some((n) => base === n || flat === n || base === n + n);
  return easy ? { code: 'easy', message: PASSWORD_TOO_EASY } : null;
}
