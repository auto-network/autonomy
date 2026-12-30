import fs from 'node:fs';
import { signEndedConnections, signFleetKick } from '../fleet-kick.js';

const fixture = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const opened = {
  seed: Uint8Array.from(Buffer.from(fixture.personal_root_seed, 'hex')),
  rootPub: fixture.root_pub,
};
const ended = await signEndedConnections(opened, fixture);
// The removal signs afterwards with the same opened root.
const kick = await signFleetKick(opened, {
  machineId: fixture.machine_id, machinePublicKey: fixture.machine_pub, seq: 0,
});
process.stdout.write(JSON.stringify({ ended, kick: kick.roster_entry }));
