# Per-key register — generated from registry.yaml by gen.py; do not edit.

The layout mirrors the crib sheet's section 9 register (graph note
1e005d5c-c11) so the two can be compared side by side.

Start with the [reading guide](../GUIDE.md). See also the
[workflow register](workflows.md) and [proof references](proof-coverage.md).
Built means an implementation is recorded, not that every surrounding workflow is deployed.
Custody describes intended storage; read each snapshot's stated conditions separately.

## Find a key

| Key | Subsystem | Kind | Custody | Status |
|---|---|---|---|---|
| [agent_delegate_signing_key](#key-agent_delegate_signing_key) | org-authority | signing | disk | built |
| [browser_session_key](#key-browser_session_key) | browser | signing | disk | built |
| [class_key](#key-class_key) | vault-classes | symmetric | cold | built |
| [delegate_audited_recipient](#key-delegate_audited_recipient) | vault-classes | kem | memory | built |
| [factor_access_signing_key](#key-factor_access_signing_key) | identity-armor | signing | cold | built |
| [factor_recipient](#key-factor_recipient) | identity-armor | kem | cold | built |
| [factor_seed](#key-factor_seed) | identity-armor | seed | cold | built |
| [fleet_operating_signing_key](#key-fleet_operating_signing_key) | fleet | signing | memory | built |
| [fleet_process_signing_key](#key-fleet_process_signing_key) | fleet | signing | memory | built |
| [generation_secret](#key-generation_secret) | domain-storage | symmetric | memory | built |
| [host_persona_signing_key](#key-host_persona_signing_key) | host-service | signing | memory | built |
| [host_seed](#key-host_seed) | host-service | seed | disk | built |
| [host_serving_signing_key](#key-host_serving_signing_key) | host-service | signing | memory | built |
| [k_index_k_meta](#key-k_index_k_meta) | sealed-stores | derived-secret | cold | built |
| [link_channel_signing_key](#key-link_channel_signing_key) | share-links | signing | disk | built |
| [member_recovery_key](#key-member_recovery_key) | recovery | signing | cold | built |
| [object_cek](#key-object_cek) | vault-classes | symmetric | memory | built |
| [object_wrap_key](#key-object_wrap_key) | domain-storage | derived-secret | memory | built |
| [org_persona_class_anchor_seed](#key-org_persona_class_anchor_seed) | vault-classes | seed | cold | designed |
| [org_persona_class_recipient](#key-org_persona_class_recipient) | vault-classes | kem | cold | designed |
| [org_recovery_signing_key](#key-org_recovery_signing_key) | org-authority | signing | cold | built |
| [org_root_signing_key](#key-org_root_signing_key) | org-authority | signing | cold | built |
| [pepper](#key-pepper) | sealed-stores | symmetric | memory | built |
| [per_credential_wrapping_key](#key-per_credential_wrapping_key) | identity-armor | kem | cold | built |
| [per_machine_key](#key-per_machine_key) | fleet | kem | memory | designed |
| [persona_kem_private](#key-persona_kem_private) | domain-storage | kem | memory | built |
| [persona_personal_signing_key](#key-persona_personal_signing_key) | org-authority | signing | cold | designed |
| [persona_signing_key](#key-persona_signing_key) | org-authority | signing | cold | built |
| [personal_root_seed](#key-personal_root_seed) | identity-armor | seed | cold | built |
| [pool_row_deletion_seed](#key-pool_row_deletion_seed) | private-groups | derived-secret | memory | built |
| [pool_row_deletion_signing_key](#key-pool_row_deletion_signing_key) | private-groups | signing | memory | built |
| [private_delete_root](#key-private_delete_root) | private-groups | derived-secret | memory | built |
| [private_group_roster_key](#key-private_group_roster_key) | private-groups | symmetric | memory | built |
| [recovery_code](#key-recovery_code) | recovery | seed | cold | built |
| [recovery_signing_key](#key-recovery_signing_key) | recovery | signing | cold | built |
| [recovery_slot_recipient](#key-recovery_slot_recipient) | recovery | kem | cold | built |
| [root_anchor_seed](#key-root_anchor_seed) | vault-classes | seed | cold | built |
| [sealed_index](#key-sealed_index) | sealed-stores | seed | cold | built |
| [serving_delegate_key](#key-serving_delegate_key) | org-authority | signing | memory | built |
| [serving_machine_signing_key](#key-serving_machine_signing_key) | fleet | signing | memory | built |
| [vault_factor_recipient](#key-vault_factor_recipient) | vault-classes | kem | cold | built |

## COLD

<a id="key-class_key"></a>
### class_key — symmetric, cold (Released only inside a factor ceremony and never across the release boundary — exporting it would release the whole class.)

- **minted** at random
- **reaches** Every content key sealed under that class generation.
- **snapshot** The class's secrets for generations this key belongs to.
- **live?** No.
- **revoke** Factor revocation (personal) appends the next generation sealed to the survivors and the anchor; a member leaving an organization audience is followed by a cycle of that audience's secured layer: a generation sealed to the remaining audience members' ORG persona class recipients, with no anchor. Either applies at the next write and touches no existing sealed material.
- **bound** The class's recipients at each generation: its factors (personal), or the audience's members at the generation's cited frontier (organization secured layer).
- **sealed to** vault_factor_recipient — PolicyClassRecord generation wrap; purpose `autonomy/vault-policy-class/v1`
- **sealed to** root_anchor_seed — mandatory anchor wrap; purpose `autonomy/vault-root-anchor-wrap/v1`
- **sealed to** org_persona_class_recipient — organization secured-layer generation wrap, one per audience member with a published recipient (designed); purpose `autonomy/vault-policy-class/v1`
- **code** `tools/vault/policy_class.py:Generation` · `tools/vault/store.py:put_class`
- **crib** §3, §18
- **notes** Personal classes live in VaultStore policy_classes (put_class). In an organization store a policy class is only the secured layer of one audience (the organization or a secret group): one record per generation in the PolicyClassRecord / Generation shape, class_id = the audience, citing a ledger frontier, valid only if its author is a current audience member and its wraps are exactly the audience's members with a published recipient at that frontier; no predecessor chain (designed, auto-189ri, graph://52d41773-fb9 §5.7, §7.1). VaultOrgPolicyClass never modelled the withdrawn predecessor chain; its lemmas hold for an audience's secured layer (re-checked 2026-10-29, auto-r2lpw.4); generation validity against the audience fold is not modelled.

<a id="key-factor_access_signing_key"></a>
### factor_access_signing_key — signing, cold (Derived from an opened factor seed during access-only authentication; not retained for unattended operation.)

- **derived** from `factor_seed` via importFactorAccessSigningKey
- **derivation purpose** `autonomy.identity.factor-access.v1`
- **reaches** Proves an enrolled factor's dashboard access authority without opening the root.
- **snapshot** Access proof authority for that factor, not the root or organization content keys.
- **live?** Yes — a fresh server challenge and enrolled access policy are required.
- **revoke** Removing the factor's access authority prevents further accepted proofs.
- **bound** Factor identity, single-use challenge and origin.
- **code** `tools/dashboard/static/js/ceremony/root-factor-policy.js:importFactorAccessSigningKey` · `tools/dashboard/unlock_routes.py:_complete_challenge_unlock`
- **crib** §2
- **notes** Ed25519; HKDF purpose includes a terminal newline. Proof domain is autonomy.identity.factor-access-unlock.v1 followed by a newline and canonical challenge fields. Distinct from the X25519 factor recipient.

<a id="key-factor_recipient"></a>
### factor_recipient — kem, cold (Re-derivable only from the cold factor seed.)

- **derived** from `factor_seed` via derive_encapsulation_keypair
- **derivation purpose** `autonomy/root-factor-recipient/v1`
- **reaches** The policy shares sealed to it inside the armor envelope.
- **snapshot** Those shares; the policy expression decides what they combine to.
- **live?** No.
- **revoke** Factor revocation; the envelope is re-signed without the share.
- **bound** The policy expression.
- **code** `tools/network/idkit/sealing.py:derive_encapsulation_keypair` · `tools/network/idkit/root_factor_policy.py`
- **crib** §2

<a id="key-factor_seed"></a>
### factor_seed — seed, cold (Producing it requires the human gesture — typing the password or a passkey PRF assertion (crib Q0).)

- **minted** at random
- **reaches** The factor's derived recipient (its share of the root factor policy) and its derived dashboard access key. Only a factor set satisfying the policy expression reaches the root; unlock-only factors never do.
- **snapshot** That factor's policy shares. Whether the root follows depends on the policy expression, not on this key alone.
- **live?** No.
- **revoke** Factor revocation re-signs the armor envelope without it.
- **bound** The policy expression.
- **code** `tools/network/idkit/root_factor_policy.py`
- **crib** §2

<a id="key-k_index_k_meta"></a>
### k_index_k_meta — derived-secret, cold (Subkeys of the sealed index; neither exists outside a release.)

- **derived** from `sealed_index` via HKDF(index, metadata)
- **reaches** K_index computes blind row addresses; K_meta seals row values. The blind index is the item-to-row mapping; nothing stores it.
- **snapshot** Nothing — they are never at rest.
- **live?** No.
- **revoke** Follows the sealed index.
- **bound** The one store.
- **code** `tools/graph/sealed_settings.py:_keys` · `tools/graph/sealed_settings.py:blind_index`
- **crib** §23

<a id="key-member_recovery_key"></a>
### member_recovery_key — signing, cold (Derived only from the cold recovery code.)

- **derived** from `recovery_code` via HKDF(genesis_id)
- **derivation purpose** `autonomy.recovery.member-sign.v1`
- **reaches** Exactly one act: the recovery-authorized door of member.rekey. With the genesis_id in the derivation, one printed code gives a different key in each organization.
- **snapshot** Nothing — no plaintext, no content, no authority beyond the one door.
- **live?** Yes — the rekey event must reach the ledger fold.
- **revoke** Enrolled at member.claim; changing it requires the current member recovery key or the org root. No event adds one after member.claim.
- **bound** The one act; the fold rejects everything else.
- **code** `tools/network/idkit/recovery.py:member_recovery_key` · `tools/network/ledger/fold.py:_h_member_rekey`
- **crib** §9

<a id="key-org_persona_class_anchor_seed"></a>
### org_persona_class_anchor_seed — seed, cold (Sealed to a recipient derived from the personal root; opening it requires a root unlock in the member's browser.) · DESIGNED

- **minted** at random
- **reaches** The member's org_persona_class_recipient for one organization, hence every secured-layer generation wrapped to it.
- **snapshot** Nothing while sealed; the secured layers of the member's audiences in that organization once the root is open.
- **live?** No.
- **revoke** Credential rotation (auto-biqme) mints a new anchor and recipient; the member re-wraps themselves into the secured layer of every audience they belong to.
- **bound** The member's audiences in that organization.
- **crib** §18
- **notes** Random 32 bytes per member per organization, in a root-signed record in the member's personal store, the same construction as root_anchor_seed (graph://52d41773-fb9 §5.3). A personal-root rotation reseals it and re-wraps no class.

<a id="key-org_persona_class_recipient"></a>
### org_persona_class_recipient — kem, cold (Derived from the anchor seed only in the browser during a root unlock; never handed to the dashboard.) · DESIGNED

- **derived** from `org_persona_class_anchor_seed` via recipient_keypair_from_seed
- **derivation purpose** `autonomy/vault-policy-recipient/v1`
- **reaches** The class-key wraps of every secured-layer generation of an audience that includes the member.
- **snapshot** Those wraps.
- **live?** No.
- **revoke** After the member leaves an audience, the next cycle of its secured layer mints a generation without it; rotation replaces it.
- **bound** The audiences the member belongs to.
- **crib** §18
- **notes** recipient_keypair_from_seed(anchor_seed, ORGANIZATION_PERSONA_RECIPIENT): purpose autonomy/vault-policy-recipient/v1|organization-persona. The public half travels in PersonaKemCredential (version 2): published in the founder's and each joiner's claim and at the sign-in publication; a member whose credential is version 1 publishes it at their next root unlock in a member.credential ledger event that supersedes the claim's credential and keeps its KEM key (auto-biqme; the fold makes the causally newest valid one current). Never the persona_kem_private key, which the dashboard holds for unattended audited reads (graph://52d41773-fb9 §5.3).

<a id="key-org_recovery_signing_key"></a>
### org_recovery_signing_key — signing, cold (Sealed to the recovery code's recipient the moment it is minted; only the printed code opens it, so its theft model is the code's, not the root's.)

- **minted** at random
- **reaches** The organization's declared recovery factor. Its public half is in the ledger genesis (recovery.recovery_pub) and at the registry, and it co-signs every org-root rotation (recovery_continuity) and the registry rebind.
- **snapshot** Nothing; it signs and never decrypts.
- **live?** Yes — its signatures must reach the ledger and the registry.
- **revoke** By design, a dual-signed org-root rotation that declares a new recovery key.
- **bound** The ceremony.
- **sealed to** recovery_slot_recipient — autonomy.network.org-recovery-key row in the personal store; purpose `autonomy/org-recovery-key/v1`
- **code** `tools/dashboard/static/js/ceremony/founding.js:mintOrgRecoveryKey` · `tools/network/ledger/fold.py:_h_key_rotate`
- **crib** §8, §9

<a id="key-org_root_signing_key"></a>
### org_root_signing_key — signing, cold (Constitutional acts are intent acts (crib Q0).)

- **minted** at random
- **reaches** Genesis, key rotation, serve-certificate minting, registration, and rebind. It is not a domain principal: it holds no KEM credential and receives no capability grants.
- **snapshot** No content.
- **live?** Yes — it must reach the ledger or registry to be used.
- **revoke** By design, org-vouch or dual-signed org-root rotation; both are ceremonies.
- **bound** The ceremony.
- **code** `tools/network/ledger/fold.py:_h_key_rotate`
- **crib** §8, §9

<a id="key-per_credential_wrapping_key"></a>
### per_credential_wrapping_key — kem, cold (The private half derives from the credential's PRF output on-device; using it requires a user-verified assertion at that machine.)

- **derived** from `factor_seed` via PRF-derived X25519
- **reaches** Payloads sealed to the credential's device. The public key is valid only when carried in a root-signed enrollment statement, verified before any seal is addressed to it.
- **snapshot** Nothing without the device's PRF assertion.
- **live?** Yes — opening a seal needs the assertion at that machine.
- **revoke** Passkey revocation (root-signed RevocationRecord).
- **bound** The credential.
- **code** `tools/network/idkit/enrollment.py:PasskeyEnrollmentStatement`
- **crib** §2

<a id="key-persona_personal_signing_key"></a>
### persona_personal_signing_key — signing, cold (Deriving it requires the personal root seed.) · DESIGNED

- **derived** from `personal_root_seed` via derive_persona(personal_genesis_id)
- **reaches** Persona-required Settings writes in the personal store (replacing an existing secured secret, any change to access).
- **snapshot** Authority to sign those writes until the personal root rotates.
- **live?** Yes — rows must reach the operator's other machines.
- **revoke** By design, personal-root rotation (idkit/root_rotation.py) changes root_pub, hence the personal genesis id and the persona; there is no separate revocation record.
- **bound** The personal store.
- **crib** §11
- **notes** personal_genesis_id = sha256("autonomy/personal-scope/v1" || root_pub); no ledger event exists for it (there is no personal ledger). check_signer verifies against a synthesized one-member authority view. Called persona_personal in the decision note (auto-r2lpw.16; graph://52d41773-fb9 §12 item 3).

<a id="key-persona_signing_key"></a>
### persona_signing_key — signing, cold (Deriving it requires the personal root seed.)

- **derived** from `personal_root_seed` via derive_persona(genesis_id)
- **reaches** Authorship of the persona's ledger events and key-control records in one organization. With the genesis_id input, a person has a different key in each organization.
- **snapshot** Authority to sign as the persona until rekeyed away.
- **live?** Yes — records must reach honest nodes.
- **revoke** By design, member.rekey moves the persona to a new key.
- **bound** The persona's membership.
- **code** `tools/network/idkit/persona.py:derive_persona`
- **crib** §2

<a id="key-personal_root_seed"></a>
### personal_root_seed — seed, cold (Every act needing it expresses human intent (crib Q0), and its snapshot is total; no execution-class question is reached.)

- **minted** at random
- **reaches** Every purpose key ever derivable from it, and every vault policy class through each class's root-anchor wrap. Root authority reconstitutes the whole identity.
- **snapshot** Total and unbounded, across every organization.
- **live?** No.
- **revoke** None. The remedy by design is personal-root rotation, which requires the old root, the new root, and the enrolled recovery key (make_rotation in tools/network/idkit/root_rotation.py).
- **bound** None.
- **sealed to** factor_recipient — root factor policy envelope share; purpose `autonomy/root-factor-recipient/v1`
- **sealed to** recovery_slot_recipient — armor recovery slot; purpose `autonomy/recovery-armor/v1`
- **code** `tools/network/idkit/armor.py` · `tools/network/idkit/root_factor_policy.py` · `tools/network/idkit/root_rotation.py:make_rotation`
- **crib** §2, §9

<a id="key-recovery_code"></a>
### recovery_code — seed, cold (Its whole security property is being disjoint from the hot path; it is printed once and never touches a machine except in a recovery ceremony.)

- **minted** at random
- **reaches** Three domain-separated derivations, none reaching another: the armor recovery slot recipient, the recovery signing key, and the per-organization member recovery keys. The armor recipient opens the matching recovery slot, restoring personal-root authority.
- **snapshot** With the matching encrypted recovery record, restores the personal root and its downstream authority. This is the intentional master recovery capability, independent of the normal factor policy.
- **live?** No.
- **revoke** By design, replacement with the code in hand runs replace_recovery_slot (tools/network/idkit/root_factor_policy.py). Regeneration with the code lost is the witnessed succession window: declaration, blocking alert, cancellation or veto, completion after the window.
- **bound** None.
- **code** `tools/network/idkit/recovery.py` · `tools/network/idkit/root_factor_policy.py:open_root_with_recovery`
- **crib** §9
- **notes** One cold code supplies decryption and signing functions. The separate recovery signature prevents a hot-root thief without the cold code from rotating the identity. It does not prevent the code holder from recovering. Ordinary complete-authority rotation and the designed lost-code witnessed succession path are distinct workflows.

<a id="key-recovery_signing_key"></a>
### recovery_signing_key — signing, cold (Derived only from the cold recovery code.)

- **derived** from `recovery_code` via HKDF
- **derivation purpose** `autonomy.recovery.signing.v1`
- **reaches** The recovery co-signature on personal-root rotation and on recovery-code succession declarations.
- **snapshot** Nothing; it signs and never decrypts.
- **live?** Yes — its signatures must reach a verifier.
- **revoke** By design, recovery-code succession (the witnessed window).
- **bound** The acts it co-signs.
- **code** `tools/network/idkit/recovery.py:recovery_signing_key` · `tools/network/idkit/root_rotation.py:rotation_recovery_input`
- **crib** §9

<a id="key-recovery_slot_recipient"></a>
### recovery_slot_recipient — kem, cold (Derived only from the cold recovery code.)

- **derived** from `recovery_code` via HKDF
- **derivation purpose** `autonomy/recovery-armor/v1`
- **reaches** The root seed sealed into the armor's recovery slot.
- **snapshot** The sealed root seed, and nothing else.
- **live?** No.
- **revoke** replace_recovery_slot re-seals the slot to a new code's recipient.
- **bound** None — it opens the root.
- **code** `tools/network/idkit/recovery.py` · `tools/network/idkit/root_factor_policy.py:replace_recovery_slot`
- **crib** §2, §9

<a id="key-root_anchor_seed"></a>
### root_anchor_seed — seed, cold (Sealed to a root-derived recipient; opening it requires root authority.)

- **minted** at random
- **reaches** Every PERSONAL vault policy class, through each class generation's mandatory anchor wrap — the indirection that lets root-factor churn touch only the armor. The secured layer of an organization audience carries no anchor wrap; each audience member reaches it through their org_persona_class_recipient (graph://52d41773-fb9 §5.2).
- **snapshot** Nothing while sealed; every personal class once the root is open.
- **live?** No.
- **revoke** Irrevocable by design: revoke_factor refuses to drop it and the store refuses to persist a class generation without it.
- **bound** None — it is the root's guaranteed floor under every personal class.
- **code** `tools/vault/root_anchor.py` · `tools/vault/store.py:put_root_class_once`
- **crib** §18

<a id="key-sealed_index"></a>
### sealed_index — seed, cold (Exists only in sealed form; released by a factor ceremony.)

- **minted** at random
- **reaches** A sealed store's entire index — its address key and value key derive from it.
- **snapshot** Nothing while sealed; the store's item map once released.
- **live?** No.
- **revoke** Re-mint the store under a new index.
- **bound** The one store.
- **code** `tools/graph/sealed_settings.py:SealedSettings` · `tools/graph/sealed_settings.py:_get_or_create_sealed_index`
- **crib** §23

<a id="key-vault_factor_recipient"></a>
### vault_factor_recipient — kem, cold (Re-derivable only from the cold factor seed.)

- **derived** from `factor_seed` via derive_encapsulation_keypair
- **derivation purpose** `autonomy/vault-policy-recipient/v1`
- **reaches** The vault class-key wraps sealed to it.
- **snapshot** Those wraps; each class generation it belongs to opens.
- **live?** No.
- **revoke** Vault class-factor revocation reseals the next generation without it.
- **bound** The classes it is enrolled in.
- **code** `tools/vault/recipients.py`
- **crib** §18

## MEMORY

<a id="key-delegate_audited_recipient"></a>
### delegate_audited_recipient — kem, memory (Private recipient warms at root unlock for unattended audited reads.)

- **derived** from `personal_root_seed` via derive_encapsulation_keypair
- **derivation purpose** `autonomy/vault/delegate-audited-recipient/v1`
- **reaches** Audited personal-vault object content keys sealed to this recipient.
- **snapshot** Opens retained audited envelopes sealed to this recipient.
- **live?** No — possession of the private key and an envelope permits opening.
- **revoke** Replacement protects newly sealed material; follows personal-root lifecycle.
- **bound** Audited envelopes addressed to this recipient, not secured policy classes.
- **code** `tools/vault/personal_object.py:derive_delegate_audited_recipient`
- **crib** §3, §9
- **notes** X25519 encapsulation key, never a signing key. The public half supports cold writes. Organization isolation of personal-homed audited rows is enforced separately at the API namespace boundary; this derivation itself has no organization input.

<a id="key-fleet_operating_signing_key"></a>
### fleet_operating_signing_key — signing, memory (Root-derived at sign-in; private runtime retention uses RAM-backed carriers, not durable Settings.)

- **derived** from `personal_root_seed` via derive_machine_key(machine_id)
- **reaches** Signs fleet process delegations and registered personal-org reachability requests.
- **snapshot** No content decryption; possession supplies machine signing authority.
- **live?** Yes — roster and certificate acceptance are authority boundaries.
- **revoke** Accepted roster removal and reachability certificate expiry.
- **bound** Machine identity; reachability scopes node:announce and node:lookup.
- **code** `tools/network/idkit/persona.py:derive_machine_key` · `tools/dashboard/static/js/ceremony/fleet-enrollment.js:mintFleetRuntimeCredential` · `tools/network/fleet_runtime.py:FleetRuntimeCredential`
- **crib** §10
- **notes** Sync-only handoff omits this private seed. Registered personal-org handoff includes machine_private_seed and a root-direct reachability certificate (seven-day default). The browser checks the derived public half against roster machine_pub. This is not a KEM recipient.

<a id="key-fleet_process_signing_key"></a>
### fleet_process_signing_key — signing, memory (Fresh runtime seed retained in process and RAM-backed warm carriers.)

- **minted** at random
- **reaches** Fleet synchronization under a machine-signed fleet:sync delegation.
- **snapshot** No content decryption; permits synchronization within accepted scope.
- **live?** Yes — runtime validates the live roster and delegation.
- **revoke** Roster removal or delegation expiry; maximum thirty-day lifetime.
- **bound** personal:<root-public-key> scope and named machine subject.
- **code** `tools/dashboard/static/js/ceremony/fleet-enrollment.js:mintRuntimeCredential` · `tools/network/fleet_runtime.py:FleetRuntimeCredential`
- **crib** §10
- **notes** Random Ed25519 process_private_seed, distinct from the operating key that signs its delegation.

<a id="key-generation_secret"></a>
### generation_secret — symmetric, memory (Snapshot is total for its branch, offline.)

- **minted** at random
- **reaches** Every object under the generation and every ancestor via bridges.
- **snapshot** Total for that branch, offline.
- **live?** No.
- **revoke** None — a generation secret is never retired.
- **bound** None.
- **sealed to** persona_kem_private — CapabilityGrant; purpose `autonomy/capability-grant/v1`
- **code** `tools/network/storagekit/state.py:generate`
- **crib** §6, §9

<a id="key-host_persona_signing_key"></a>
### host_persona_signing_key — signing, memory (Derived from the host seed when the host service needs it; not stored.)

- **derived** from `host_seed` via derive_persona(genesis_id)
- **reaches** The host's membership in one organization: it is the key an administrator invites, and it signs the host's member.claim. The genesis_id input gives a host a different key in each organization.
- **snapshot** Authority to act as the host member until it is removed.
- **live?** Yes — its records must reach honest nodes.
- **revoke** Removal of the host from the organization's ledger.
- **bound** The host role's scopes in the organization's fold.
- **code** `tools/fleet/hostsvc/identity.py:persona` · `tools/network/idkit/persona.py:derive_persona`
- **crib** §2

<a id="key-host_serving_signing_key"></a>
### host_serving_signing_key — signing, memory (Derived from the host seed when the host service serves; not stored.)

- **derived** from `host_seed` via derive_serving_machine_key(genesis_id, machine_id)
- **derivation purpose** `autonomy.identity.serving-machine.v1`
- **reaches** Authentication of the host to the relay when it serves one organization.
- **snapshot** No content decryption; this is an Ed25519 signing key.
- **live?** Yes — authentication signatures must reach a verifier.
- **revoke** Follows the host's membership and its serving certificates.
- **bound** The organization and the host's machine id bound into the derivation.
- **code** `tools/fleet/hostsvc/identity.py:serving` · `tools/network/idkit/persona.py:derive_serving_machine_key`
- **crib** §10
- **notes** The same derivation a member's machine uses for its per-organization serving key (serving_machine_signing_key), from the host's own seed.

<a id="key-object_cek"></a>
### object_cek — symmetric, memory (Unique per immutable revision and encrypts nothing else, so releasing it equals releasing that one plaintext — it is the unit allowed across the release boundary.)

- **minted** at random
- **reaches** One object revision's plaintext.
- **snapshot** That one revision.
- **live?** No.
- **revoke** Never — the revision is immutable; withdrawal is a new key for new writes.
- **bound** The one revision.
- **sealed to** class_key — sealed content key; purpose `autonomy/vault-policy-class/cek-hpke/v1`
- **code** `tools/vault/policy_class.py:_cek_public_seal_purpose`
- **crib** §4, §18, §23

<a id="key-object_wrap_key"></a>
### object_wrap_key — derived-secret, memory (Re-derivable from the generation secret during the warm period.)

- **derived** from `generation_secret` via HKDF(genesis_id, domain_id, state_id, object_id, revision, content_hash)
- **derivation purpose** `object-wrap`
- **reaches** One object revision's wrapped content key.
- **snapshot** That revision, given the ciphertext.
- **live?** No.
- **revoke** Follows the generation secret; never individually retired.
- **bound** The one revision.
- **code** `tools/network/storagekit/objects.py`
- **crib** §6

<a id="key-pepper"></a>
### pepper — symmetric, memory (An audited vault setting: released unattended once the vault is open; encrypted at rest so a cold dump cannot run the offline location oracle.)

- **minted** at random
- **reaches** Store row addresses within one scope (location, not content). Operator-personal and each organization scope have separate peppers.
- **snapshot** Encrypted at rest, nothing. Held warm, the ability to test password guesses against vault locations offline.
- **live?** No.
- **revoke** Requires re-addressing the affected scope's stores; normal get-or-create preserves the pepper.
- **bound** One scope's location secrecy only; contents keep their own seals.
- **code** `tools/graph/sealed_settings.py:read_pepper` · `tools/graph/sealed_settings.py:ensure_pepper_minted` · `tools/graph/sealed_settings.py:hidden_address`
- **crib** §24

<a id="key-per_machine_key"></a>
### per_machine_key — kem, memory (Derived from the personal root at unlock and never persisted — the machine stores only its public machine_id; the key exists for the warm period and a reboot always waits on a human unlock.) · DESIGNED

- **derived** from `personal_root_seed` via derive_machine_key(machine_id)
- **reaches** Distributions sealed to it after the theft — future persona KEM keys.
- **snapshot** Zero. It decrypts no existing record.
- **live?** Yes — the thief must still be in the fleet and reachable.
- **revoke** Remove the machine from the fleet. Root-signed, not a ceremony.
- **bound** The removal.
- **crib** §9, §10
- **notes** Designed KEM recipient only; concrete recipient derivation remains part of fleet.distribute_kem. The implemented Ed25519 key is fleet_operating_signing_key. Authentication and roster replication do not implement KEM distribution.

<a id="key-persona_kem_private"></a>
### persona_kem_private — kem, memory (Snapshot is total: this key plus a copy of the replicated store is the whole domain history, offline. Not disk-eligible at any price.)

- **derived** from `personal_root_seed` via derive_kem_seed(counter)
- **reaches** Every capability grant addressed to this persona, hence any head secret, hence all domain content including full history through the bridges.
- **snapshot** Total for the domain — key plus store copy is the whole history.
- **live?** No.
- **revoke** Publish a superseding PersonaKemCredential. Stops future grants only; undoes nothing already opened.
- **bound** None — damage is complete at the instant of theft.
- **sealed to** per_machine_key — KEM-distribution record (designed; bead auto-pw9bs.6)
- **code** `tools/network/storagekit/credentials.py:derive_kem_seed` · `tools/dashboard/static/js/ceremony/founding.js:deriveKemSeed` · `tools/dashboard/static/js/join/ceremony.js` · `tools/vault/unlock.py:open_generation_keys` · `tools/dashboard/static/js/ceremony/vault-unlock.js:prepareVault` · `tools/dashboard/unlock_routes.py:_accept_organization_kem_key` · `tools/dashboard/unlock_routes.py:_restore_organization_kem_keys` · `tools/vault/key_holder.py:build_key_holder` · `tools/vault/unlock.py:recover_organization_generations` · `tools/dashboard/static/js/ceremony/secured-layer.js:publishRecipient`
- **crib** §9, §13, §14
- **notes** Initial founding and admission derive counter zero, then bind the pair with kem_purpose(genesis_id). PersonaKemCredential has no counter field. Version 2 adds the member's org_persona_class_recipient public key inside the signed binding. A member holding version 1 publishes it at their next root unlock as a member.credential ledger event (auto-biqme): the superseding credential keeps this key (counter zero), so its new kem_key_id needs no provisioning. Sign-in recovery opens a grant addressed to the old id with the same private key, matched by the credential's kem_public_key (unlock.py:recover_organization_generations). A rotation to a new counter is not built; it needs the storage re-key. Threat bound: KEM-key continuity holds against a holder of this key or of a storage delegate (neither can sign as the persona), never against the persona signing key. A member.credential over a claim that carried no credential, like a claim's own credential, is trusted on the persona's signature alone. Independently, any persona-signed credential replicated through keycontrol_credential that cites later authority heads becomes current for sealing and sign-in recovery; that path predates the recipient publication and is closed only by the persona-compromise response (member.rekey plus the storage re-key, the rest of auto-biqme). Organization sign-in handoffs open existing grants and keep KEM keys in process memory. Organization reads open late grants, and graceful reload uses the existing RAM-backed carrier to retain organization KEM keys, not generation secrets (graph://35308bf7-584, auto-a1pub). Personal values do not use grants (personal_object); the personal self-grant recovery at sign-in and its reload KEM carrier were removed 2026-10-02, so no personal KEM key is derived or handed off. This key is not stored in audited Settings; cold restart needs sign-in. * The four proofs below model persona-addressed grants without distinguishing the personal domain from an organization's, so they also covered the personal grant recovery removed 2026-10-02; they have not been re-checked against today's organization-only use.

<a id="key-pool_row_deletion_seed"></a>
### pool_row_deletion_seed — derived-secret, memory (Derived on demand from D_e and the row's key at deletion and dropped after; never stored — the row stores only the public lock.)

- **derived** from `private_delete_root` via HKDF(pool row key s (salt))
- **derivation purpose** `row (HKDF info)`
- **reaches** The row's Ed25519 deletion keypair, so the deletion of that one row.
- **snapshot** The deletion of that one row; no other row, no plaintext.
- **live?** No.
- **revoke** None; the row's deletion ends its use.
- **bound** One pool row.
- **code** `tools/network/storagekit/private_pool.py:_root_key`
- **crib** §3, §7
- **notes** seed_s = HKDF(D_e, salt=s, info="row"), s the 32 random bytes of the pool row key. The salt is what scopes it to one row: the calibration that drops it (one key per epoch) lets a leaked key of one row delete every other row of the epoch, and makes two rows of an epoch carry the same lock (VaultPrivateRowDeletionUnlinkNoSalt).

<a id="key-pool_row_deletion_signing_key"></a>
### pool_row_deletion_signing_key — signing, memory (sk_s exists only while a holder of R_e signs one tombstone; pk_s is public, stored in clear on the row as its deletion lock.)

- **derived** from `pool_row_deletion_seed` via Ed25519.KeyGen
- **reaches** sk_s: a tombstone {key: s, sig} over "autonomy/private-delete/v1" || G || s that every receiving machine, member or not, accepts against the stored row's lock pk_s, then deletes the row, records the tombstone and forwards it. pk_s: nothing.
- **snapshot** The deletion of that one row.
- **live?** No.
- **revoke** None; the tombstone is final.
- **bound** One pool row of one organization (G in the signed message).
- **signs** pool row tombstone
- **code** `tools/network/storagekit/private_pool.py:deletion_lock` · `tools/network/storagekit/private_pool.py:sign_deletion` · `tools/network/storagekit/private_pool.py:verifies`
- **crib** §3, §7
- **notes** (sk_s, pk_s) = Ed25519.KeyGen(seed_s). Row: {key: s, ct: Seal(R_e, body), del: pk_s}. Holder of sk_s: whoever derives it from R_e — the managers and members of the row's epoch, and a member removed after it; the removed member's power over its own epochs' rows is a declared non-claim, as reading them is. Lifetime: the row's. Locks of two rows reveal no shared epoch (VaultPrivateRowDeletionUnlink, verified); which rows' tombstones arrive together is traffic, outside that proof — a group deletion's burst names its rows as one group's.

<a id="key-private_delete_root"></a>
### private_delete_root — derived-secret, memory (Derived on demand from R_e by a holder at the moment it deletes and dropped after; never stored or sent. Re-derivable from R_e, so holding it adds nothing to a holder of R_e.)

- **derived** from `private_group_roster_key` via HKDF(salt "" (empty))
- **derivation purpose** `autonomy/private-delete/v1`
- **reaches** Every row's deletion seed of its epoch (one HKDF per row key), hence the deletion of every row written under that epoch. Not R_e (HKDF is one-way) and nothing R_e decrypts.
- **snapshot** Forged-at-will tombstones for every row of one epoch; no plaintext.
- **live?** No — any receiver verifies a tombstone against the row's stored lock with no online party.
- **revoke** A removal from the group, or from the organization (OQ3 = (b), 2026-11-05), rewrites the group (designed, group.rewrite): every live row re-sealed under the next epoch with a lock from its root, every row of this epoch deleted, so this root locks no stored row (VaultPrivateGroupRewrite, VaultPrivateGroupRewriteOrgRevoke rewritten_rows_beyond_removed). Until the rewrite reaches a replica, a removed member of the epoch can delete its rows there.
- **bound** One epoch of one private group.
- **code** `tools/network/storagekit/private_pool.py:deletion_root`
- **crib** §3, §7
- **notes** D_e = HKDF(R_e, salt="", info="autonomy/private-delete/v1"), one per epoch (operator's mechanism, 2026-11-03). Holder: every holder of R_e — the managers and members of epoch e, and a member removed after e. Stored nowhere. Lifetime: the epoch's rows'. Authorizes nothing by itself; it is the parent of each row's deletion seed. The calibration that derives it from a non-rotating group secret instead of R_e lets a removed member delete rows written after its removal.

<a id="key-private_group_roster_key"></a>
### private_group_roster_key — symmetric, memory (Opens its epoch's rows and, through the bridges, every earlier epoch's, offline; held in the reader's process (PoolReader.epoch_keys) and re-obtained from the pool's roster grants with the persona KEM key.)

- **minted** at random
- **reaches** Every pool row sealed under its epoch, the previous epoch's roster key through the epoch's bridge, and (designed) the epoch's deletion root, hence the deletion of every row written under the epoch.
- **snapshot** The group's record up to that epoch, offline, given the pool; and (designed) the power to delete every row of that epoch and, through the bridges, of every earlier one.
- **live?** No.
- **revoke** None — a removed member keeps it. The next write after a roster change mints a new epoch whose key is granted only to managers ∪ members at the writer's frontier; a removal from the group or from the organization also rewrites the group into that epoch (designed, group.rewrite), so the old key then opens and locks no stored row.
- **bound** One private group, its epoch and every earlier one.
- **sealed to** persona_kem_private — roster grant {epoch_id, R_e} (purpose suffix /roster-grant); purpose `autonomy/private-envelope/v1`
- **code** `tools/network/storagekit/private_envelope.py:mint_epoch` · `tools/network/storagekit/private_envelope.py:seal_grant` · `tools/network/storagekit/private_envelope.py:epoch_aead` · `tools/network/storagekit/private_envelope.py:key_commitment`
- **crib** §3, §5, §7
- **notes** R_e: 32 random bytes per roster epoch of a private group, minted by the writer whose frontier's managers ∪ members differ from every authorized epoch's recipients (private_domain.epoch_for_write). Its derivations, all under autonomy/private-envelope/v1: the roster-key commitment HMAC(R_e, /key-commitment), the epoch AEAD key HKDF-Expand(R_e, /epoch-aead || epoch_id), and the row nonce (/nonce, from the row's fresh point, not from R_e). The designed deletion root is a separate label (autonomy/private-delete/v1, private_delete_root). Design of record graph://912cc9da-fb3 §2a; the crib sheet predates private groups.

<a id="key-serving_delegate_key"></a>
### serving_delegate_key — signing, memory (Vault-held since 2026-09-20 (graph://67d0aa5f-885 D4): a row of the machine-homed audited set autonomy.machine.vault.audited, sealed cold to the operator's audited delegate recipient, opened unattended once the vault is warm and released into ramfs for the connector at launch; never a disk file, never replicated. No content decryption; the serving child has bounded certificate scopes enforced by its relying parties.)

- **minted** at random
- **reaches** Authentication through tunnel:serve and serve:dns-01 certificates over the same serving child.
- **snapshot** No content decryption; possession permits use of accepted certificate scopes.
- **live?** Yes.
- **revoke** Re-mint; thirty-day TTL, renewal below twenty days remaining.
- **bound** The TTL.
- **code** `tools/network/idkit/certs.py` · `tools/dashboard/static/js/network-signon.mjs:_mintServeCredentialPersona` · `tools/dashboard/network_routes.py:_store_serving_credential` · `tools/dashboard/link_serving_supervisor.py:_release_serving_key` · `tools/graph/schemas/machine_serve_cert.py`
- **crib** §8, §9
- **notes** Organization registry and DNS01 certificates are persona-signed, not org-root-signed. No content viewer certificate is minted. Personal-org bootstrap remains a separate root-signed branch. The certificates live in the machine-homed autonomy.machine.serve-cert row keyed by org_uuid; the organization-homed autonomy.network.serve-cert set is deprecated.

<a id="key-serving_machine_signing_key"></a>
### serving_machine_signing_key — signing, memory (Derived at root unlock for unattended serving; not stored separately.)

- **derived** from `personal_root_seed` via derive_serving_machine_key(genesis_id, machine_id)
- **derivation purpose** `autonomy.identity.serving-machine.v1`
- **reaches** Authentication of a serving machine in one organization.
- **snapshot** No content decryption; this is an Ed25519 signing key.
- **live?** Yes — authentication signatures must reach a verifier.
- **revoke** Follows the accepted serving credentials and fleet authorization.
- **bound** The organization and machine identifiers bound into the derivation.
- **code** `tools/network/idkit/persona.py:derive_serving_machine_key` · `tools/network/fleet_runtime.py:serving_machine_key`
- **crib** §10
- **notes** Distinct from the personal fleet operating key and the serving delegate. Binding both organization and machine avoids presenting the same machine public key across organizations.

## DISK

<a id="key-agent_delegate_signing_key"></a>
### agent_delegate_signing_key — signing, disk (Operator-approved encrypted retention in personal-homed audited Settings, replicated across the member's fleet. Opened on demand, with no separate signing-key cache. Authority stays scope-attenuated, TTL-bounded and fold-enforced.)

- **minted** at random
- **reaches** Exactly two execution scopes, storage:state:advance and storage:capability:grant, and nothing else. It signs; it opens nothing. It authorizes only by resolving its delegation chain to a member persona: a chain terminating outside the member roster is void, and generic scope-holding is never consulted for these two scopes.
- **snapshot** Nothing.
- **live?** Yes — records must reach honest nodes, which verify them against the fold.
- **revoke** Delegation revocation and ninety-day expiry. Sign-in reuses with at least thirty days remaining; otherwise mints a new keypair and grant.
- **bound** The delegating persona's own membership; the fold rejects any overreach.
- **sealed to** delegate_audited_recipient — personal autonomy.vault.audited storage-delegate.<genesis>.<grant-event-id>
- **code** `tools/network/storagekit/acceptance.py` · `tools/dashboard/org_storage_delegate.py:prepare` · `tools/dashboard/org_storage_delegate.py:accept` · `tools/dashboard/org_storage_delegate.py:signing_key` · `tools/dashboard/static/js/ceremony/org-storage-delegate.js:prepareStorageDelegate`
- **crib** §7, §9, §11
- **notes** graph://b437ecfb-e23 governs retention. Public metadata is keyed by genesis in autonomy.network.storage-delegate. A reuse sign-in writes no delegation event; no scheduled renewal runs. Its ledger authority is the two storage scopes; the same key also signs organization Settings rows today (tools/graph/settings_ops.py prepare_signer, signer provider org_storage_delegate.signing_context), verified by check_signer.

<a id="key-browser_session_key"></a>
### browser_session_key — signing, disk (Persisted in the browser's IndexedDB and usable with no further human interaction until its certificate expires; theft through the page is prevented by WebCrypto non-extractability, and the bound is the certificate validity window plus revocation.)

- **minted** at random
- **reaches** The scopes its persona-signed delegation certificate carries (SESSION_SCOPES in network-signon.mjs): delegate:agent, link:publish, link:revoke, tunnel:serve, turn:allocate, and viewer:identify — one certificate per organization persona, all over the single session key.
- **snapshot** Nothing through the page: the key is created extractable:false and _installSession refuses any key claiming otherwise, so no script can export it; it appears in no replicated store.
- **live?** Yes — its signatures must reach the dashboard or registry.
- **revoke** The certificate validity window (default twenty-four hours, maximum thirty days), enforced at load and by an expiry watchdog that signs the browser out; a root-signed revocation record is the explicit path. Not a ceremony.
- **bound** The certificate's validity window and scope list.
- **signs** registry request envelopes only (REQUEST_DOMAIN + canonical JSON of v, method, path, ts, signer, payload) — the single crypto.subtle.sign call site for this key in network-signon.mjs
- **code** `tools/dashboard/static/js/network-signon.mjs:signRegistryRequest` · `tools/dashboard/static/js/network-signon.mjs:_installSession` · `tools/network/registry/signing.py`
- **crib** §2, §9
- **notes** Minted per browser during the sign-on ceremony, after the user proves root authority by satisfying the armor's factor policy; routine operations then sign with crypto.subtle.sign and never see a factor again during the certificate's validity. Distinct from the per-operation vault authorize ceremony, which costs one user-verified assertion per class open and involves no session key.

<a id="key-host_seed"></a>
### host_seed — seed, disk (The host service runs on a shared machine with no person present and makes its identity itself when it is first started; that identity cannot wait for a ceremony, and it holds no personal root (R-HOSTID).)

- **minted** at random
- **reaches** Every per-organization persona and serving key of this host, and through them the host role of each organization that admitted it.
- **snapshot** This host's authority in every organization it serves. No person's identity and no member's secret.
- **live?** No.
- **revoke** Removal of the host from each organization's ledger. A new seed is a new host, invited afresh.
- **bound** This host machine; the host role in each organization's fold.
- **code** `tools/fleet/hostsvc/identity.py:ensure`
- **crib** §2, §10
- **notes** 32 random bytes written once (0600, in a 0700 directory) under the host service's state directory, never replaced; a durable machine id beside it. Decision note draft for auto-yhsbs §10 "Keys", register T1 and T2.

<a id="key-link_channel_signing_key"></a>
### link_channel_signing_key — signing, disk (Encrypted organization-homed audited Setting replicated with organization content.)

- **minted** at random
- **reaches** Signs the serving handshake for one content share link.
- **snapshot** Proves possession for that link; cannot decrypt the organization vault or confer membership.
- **live?** Yes — viewer verifies against the public key in its URL fragment.
- **revoke** Active-grant checks stop future release; vaulted seed deletion does not erase delivered copies.
- **bound** One link keypair and fragment trust anchor.
- **code** `tools/dashboard/link_channel_key.py:mint_channel_key` · `tools/dashboard/link_channel_key.py:channel_key_for` · `tools/dashboard/connector_key_resolution.py`
- **crib** §8
- **notes** graph://807b4e11-3e9. Random Ed25519 minted at publication, not sign-in. Seed lives in autonomy.network.link-channel-key; channel_pub is on the grant and projected into copied URL fragments. Dashboard opens it per viewer OPEN and gives only this key to the connector, never the org KEM. Content failures close the channel. Organization invitations use this same endpoint-authentication key alongside a separate claim bearer.
