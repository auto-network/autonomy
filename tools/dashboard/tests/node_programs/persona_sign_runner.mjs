/* Signs one record with the browser module: argv[2] is JSON {seed_hex, record}. */
import { signPersonaRecord } from '../../static/js/ceremony/persona-write.js';
import { hexToBytes } from '../../static/js/ceremony/primitives.js';

const { seed_hex: seedHex, record } = JSON.parse(process.argv[2]);
process.stdout.write(await signPersonaRecord(hexToBytes(seedHex), record));
