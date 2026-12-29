/* Driver for test_ended_computer_route.py: the page's real code, asked with
 * the server's real answers. Input (argv[2]): {seed, machine_id, answers: [..]};
 * prints what it asked and what it signed. */
import { signEndedComputer, storeEndedComputer } from '../../static/js/ceremony/ended-computer.js';

const input = JSON.parse(process.argv[2]);
const asked = [];
const fetchImpl = async (url, options) => {
  asked.push([url, JSON.parse(options.body)]);
  const answer = input.answers[asked.length - 1];
  if (answer === undefined) throw new Error('no answer left');
  return { ok: answer.ok !== false, status: 200, json: async () => answer };
};
const prepared = await signEndedComputer(Uint8Array.from(Buffer.from(input.seed, 'hex')), input.machine_id, fetchImpl);
const failed = input.store ? await storeEndedComputer(prepared, fetchImpl) : null;
process.stdout.write(JSON.stringify({ asked, prepared, failed }));
