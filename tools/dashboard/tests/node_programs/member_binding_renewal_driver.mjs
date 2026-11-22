/* Driver for test_member_binding_renewal.py: runs the REAL sign-on
 * maintenance (prepareRootMaintenance) for one organization and prints the
 * posts it prepares, plus this seed's persona for that organization.
 *
 *   node member_binding_renewal_driver.mjs '<json>'
 *
 * Input: {personal_seed_hex, genesis_id, org_uuid, root_pub,
 *         binding_expires_at, org_key|null}
 */
globalThis.window = globalThis.window || { fetch: async () => { throw new Error('no network in this driver'); } };
const realSetInterval = globalThis.setInterval;
globalThis.setInterval = (...args) => realSetInterval(...args).unref();
await import('../../static/js/network-signon.mjs');
globalThis.setInterval = realSetInterval;
const { prepareRootMaintenance, derivePersona } = window.AutonomyNetworkSession._internals;

const input = JSON.parse(process.argv[2]);
const seedHex = input.personal_seed_hex;
const seed = () => Uint8Array.from(Buffer.from(seedHex, 'hex'));
const entry = {
  slug: 'netorg', org_uuid: input.org_uuid, root_pub: input.root_pub,
  genesis_id: input.genesis_id, binding_expires_at: input.binding_expires_at,
  recovery_policy: { mode: 'none' }, org_key: input.org_key,
  serve_cert: { required: false }, checkpoint_work: null,
};
const posts = await prepareRootMaintenance(seed(), [entry], null, null);
const persona = await derivePersona(seed(), input.genesis_id);
process.stdout.write(JSON.stringify({ posts, persona_pub: persona.publicHex }));
