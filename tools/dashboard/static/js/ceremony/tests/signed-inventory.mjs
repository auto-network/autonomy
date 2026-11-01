/* A personal vault-anchor inventory whose root-reachable class the given root
 * signed (auto-hz14e): the shape GET /api/identity/vault-anchors serves once a
 * login has bootstrapped, for fixtures that model "the class already exists". */
import { importEd25519RootSigningKey } from '../primitives.js';
import { createRootAnchorEnvelope, mintRootReachableClass } from '../root-anchor.js';

export async function signedPersonalInventory(rootSeed, rootPub) {
  const signingKey = await importEd25519RootSigningKey(rootSeed);
  const anchor = await createRootAnchorEnvelope({ seed: rootSeed, signingKey, rootPub },
    { anchorId: 'personal-root-default', createdAt: '2026-08-24T00:00:00Z' });
  const record = await mintRootReachableClass({ signingKey }, anchor,
    { displayName: 'Personal root vault', createdAt: '2026-08-24T00:00:01Z' });
  return { anchors: [anchor], classes: [record], org_persona_anchors: [] };
}
