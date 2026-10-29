import fs from 'node:fs';
import { openContentKey } from '../policy-class-open.js';
import { openSecuredBody } from '../secured-body-open.js';
import { bytesToHex } from '../primitives.js';

// Either { body, content_key } or a whole secured-open { bundle, openers }:
// the latter runs openContentKey first and then opens bundle.body, as the
// browser does.
const v = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
try {
  const contentKey = v.bundle ? await openContentKey(v.bundle, v.openers) : v.content_key;
  const body = v.bundle ? v.bundle.body : v.body;
  const plaintext = await openSecuredBody(body, contentKey);
  process.stdout.write(JSON.stringify({ ok: true, plaintext: bytesToHex(plaintext) }));
} catch (e) {
  process.stdout.write(JSON.stringify({ ok: false, error: e.message }));
}
