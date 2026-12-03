/* Harness for recovery-enrol.js (onboarding's recovery code). Reads
 * {rootSeedHex, rootPub, codeHex, password} on stdin, mints the password armor
 * exactly as onboarding does (mintPasswordArmor), adds the recovery code with
 * armorWithRecoveryCode, and prints {armor}. The Python side opens it with the
 * code and hands it to the server's canonical-armor check.
 * Run via tools/dashboard/tests/test_ceremony_recovery_enrol.py.
 */
import { webcrypto } from 'node:crypto';

if (!globalThis.crypto) globalThis.crypto = webcrypto;

const { mintPasswordArmor, openArmorWithPassword } = await import('../root-factor-policy.js');
const { armorWithRecoveryCode, newRecoveryCode } = await import('../recovery-enrol.js');

function readStdin() {
  return new Promise((resolve) => {
    let data = '';
    process.stdin.on('data', (chunk) => { data += chunk; });
    process.stdin.on('end', () => resolve(data));
  });
}
const hex = (h) => Uint8Array.from(h.match(/.{2}/g).map((b) => parseInt(b, 16)));

const req = JSON.parse(await readStdin());
const rootSeed = hex(req.rootSeedHex);
const fresh = await newRecoveryCode();
if (!(fresh.code instanceof Uint8Array) || typeof fresh.printable !== 'string' || !fresh.printable) {
  throw new Error('newRecoveryCode must return {code: Uint8Array, printable: string}');
}
const bare = await mintPasswordArmor({ rootSeed, rootPub: req.rootPub, password: req.password, iterations: 10000 });
const armor = await armorWithRecoveryCode(bare, { rootSeed, recoveryCode: hex(req.codeHex) });
// The password still opens the armor the slot was added to.
const opened = await openArmorWithPassword(armor, req.password);
const passwordOpens = opened.rootPub === req.rootPub || opened.root_pub === req.rootPub || !!opened.seed;
opened.seed.fill(0);
process.stdout.write(JSON.stringify({ armor, passwordOpens }));
