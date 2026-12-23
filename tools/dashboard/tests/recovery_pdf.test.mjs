// The recovery code's PDF (static/js/recovery-pdf.js), made with the
// vendored jsPDF and qrcode-generator exactly as the pages load them.
import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const require = createRequire(import.meta.url);
const STATIC = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../static');
const { jsPDF } = require(path.join(STATIC, 'vendor/jspdf-2.5.2.min.js'));
const qrcode = require(path.join(STATIC, 'vendor/qrcode-generator-1.4.4.min.js'));
const pdf = require(path.join(STATIC, 'js/recovery-pdf.js'));

test('the recovery code becomes a one-page PDF with its QR code', async () => {
  const f = pdf.file(jsPDF, qrcode, 'TIDE-HARBOUR-41-LANTERN-ABCD-EFGH', 'December 23, 2026');
  assert.equal(f.name, 'autonomy-recovery-code.pdf');
  assert.equal(f.type, 'application/pdf');
  const text = Buffer.from(await f.arrayBuffer()).toString('latin1');
  assert.ok(text.startsWith('%PDF'));
  assert.match(text, /Autonomy: your recovery code/);
  assert.doesNotMatch(text, /re-secure/);
  assert.match(text, /TIDE   HARBOUR   41   LANTERN/);   // the code, in groups of four
  assert.match(text, /\/Count 1\b/);                     // one page
});
