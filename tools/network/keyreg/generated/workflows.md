# Workflow register

Generated from registry.yaml by gen.py; do not edit.

A mutation records a key-lifecycle operation, not necessarily a complete user ceremony.
Authority lists name participants or authority sources; they do not encode AND/OR policy.
Read preconditions, notes, and the linked implementation together.
See the [reading guide](../GUIDE.md) and [key register](key-register.md).

## Find a workflow

- [approval.link_publish](#workflow-approval-link_publish)
- [armor.enroll_factor](#workflow-armor-enroll_factor)
- [armor.replace_recovery_slot](#workflow-armor-replace_recovery_slot)
- [armor.revoke_factor](#workflow-armor-revoke_factor)
- [armor.set_recovery](#workflow-armor-set_recovery)
- [ceremony.admission_event](#workflow-ceremony-admission_event)
- [ceremony.checkpoint_publish](#workflow-ceremony-checkpoint_publish)
- [ceremony.checkpoint_seed](#workflow-ceremony-checkpoint_seed)
- [ceremony.claim_approval](#workflow-ceremony-claim_approval)
- [ceremony.fleet_runtime_mint](#workflow-ceremony-fleet_runtime_mint)
- [ceremony.member_claim_mint](#workflow-ceremony-member_claim_mint)
- [ceremony.org_found](#workflow-ceremony-org_found)
- [ceremony.org_found_prepare](#workflow-ceremony-org_found_prepare)
- [ceremony.org_invite_mint](#workflow-ceremony-org_invite_mint)
- [ceremony.organization_grant_recovery](#workflow-ceremony-organization_grant_recovery)
- [ceremony.organization_storage_delegate](#workflow-ceremony-organization_storage_delegate)
- [ceremony.personal_identity_create](#workflow-ceremony-personal_identity_create)
- [ceremony.personal_serve_cert_mint](#workflow-ceremony-personal_serve_cert_mint)
- [ceremony.recovery_policy_change](#workflow-ceremony-recovery_policy_change)
- [ceremony.registration](#workflow-ceremony-registration)
- [ceremony.serve_cert_mint](#workflow-ceremony-serve_cert_mint)
- [ceremony.vault_master_read](#workflow-ceremony-vault_master_read)
- [delegate.checkpoint_publish](#workflow-delegate-checkpoint_publish)
- [fleet.distribute_kem](#workflow-fleet-distribute_kem)
- [fleet.enroll](#workflow-fleet-enroll)
- [fleet.kick](#workflow-fleet-kick)
- [fold.checkpoint](#workflow-fold-checkpoint)
- [fold.delegate](#workflow-fold-delegate)
- [fold.genesis](#workflow-fold-genesis)
- [fold.invite](#workflow-fold-invite)
- [fold.key_epoch](#workflow-fold-key_epoch)
- [fold.key_rotate](#workflow-fold-key_rotate)
- [fold.member_admission](#workflow-fold-member_admission)
- [fold.member_claim](#workflow-fold-member_claim)
- [fold.member_credential](#workflow-fold-member_credential)
- [fold.member_rekey](#workflow-fold-member_rekey)
- [fold.revoke](#workflow-fold-revoke)
- [fold.role_define](#workflow-fold-role_define)
- [fold.role_grant](#workflow-fold-role_grant)
- [fold.role_revoke](#workflow-fold-role_revoke)
- [group.add](#workflow-group-add)
- [group.charter](#workflow-group-charter)
- [group.content](#workflow-group-content)
- [group.delete](#workflow-group-delete)
- [group.delete_row](#workflow-group-delete_row)
- [group.remove](#workflow-group-remove)
- [group.rewrite](#workflow-group-rewrite)
- [host.org_serving_mint](#workflow-host-org_serving_mint)
- [link.mint_channel_key](#workflow-link-mint_channel_key)
- [module.org_reachability_publish](#workflow-module-org_reachability_publish)
- [passkey.enroll](#workflow-passkey-enroll)
- [passkey.revoke](#workflow-passkey-revoke)
- [recovery.succession](#workflow-recovery-succession)
- [rekey.frontier_marker](#workflow-rekey-frontier_marker)
- [root.rotation](#workflow-root-rotation)
- [route.checkpoint_adopt](#workflow-route-checkpoint_adopt)
- [route.claim_admission](#workflow-route-claim_admission)
- [route.claim_submit_admit](#workflow-route-claim_submit_admit)
- [route.claim_submit_stage](#workflow-route-claim_submit_stage)
- [route.invite_resolve](#workflow-route-invite_resolve)
- [route.join_bootstrap](#workflow-route-join_bootstrap)
- [route.join_context](#workflow-route-join_context)
- [route.join_install](#workflow-route-join_install)
- [route.link_publish](#workflow-route-link_publish)
- [route.org_shell_create](#workflow-route-org_shell_create)
- [route.relay_connect](#workflow-route-relay_connect)
- [storage.advance_state](#workflow-storage-advance_state)
- [storage.issue_grant](#workflow-storage-issue_grant)
- [storage.issue_receipt](#workflow-storage-issue_receipt)
- [storage.mint_credential](#workflow-storage-mint_credential)
- [storage.provision_missing](#workflow-storage-provision_missing)
- [vault.create_class](#workflow-vault-create_class)
- [vault.cycle_secured_layer](#workflow-vault-cycle_secured_layer)
- [vault.delete_orphan](#workflow-vault-delete_orphan)
- [vault.extend_secured_layer](#workflow-vault-extend_secured_layer)
- [vault.mint_secured_layer](#workflow-vault-mint_secured_layer)
- [vault.revoke_class_factor](#workflow-vault-revoke_class_factor)

<a id="workflow-approval-link_publish"></a>
## approval.link_publish

**Status:** built

**Authority:** personal_root_seed

**Preconditions**

- A prepared link operation {op publish, request {org, target_uuid, target_type org:join, invite_ref, expires_at, meta}} (POST /api/links/operations, org-membership.js Controller.prototype.mint).

**Writes**

- signed link-operation envelope; org-scoped sign-on

**Workflow:** actors founder; opens root; requires personal_root_seed AND invite_event; produces link_publish_approval

**Source:** `tools/dashboard/static/js/components/link-signing.js:signLinkWithOpenRoot` (ceremony)

**Crib:** §8

Step F2, in F1's window (auto-xvqxz): the invitation approval hands the root F1 opened to link-signing.js signLinkWithOpenRoot, which signs on and signs the frozen org:join payload. No second opening.

<a id="workflow-armor-enroll_factor"></a>
## armor.enroll_factor

**Status:** built

**Authority:** personal_root_seed

**Mints**

- factor_recipient

**Seals**

- personal_root_seed shares to factor_recipient

**Writes**

- next armor generation
- root-signed

**Source:** `tools/network/idkit/root_factor_policy.py` (module-op)

**Crib:** §2

<a id="workflow-armor-replace_recovery_slot"></a>
## armor.replace_recovery_slot

**Status:** built

**Authority:** recovery_code, personal_root_seed

**Seals**

- personal_root_seed to the successor code's recovery_slot_recipient

**Writes**

- replaced armor recovery slot
- root re-signed

**Source:** `tools/network/idkit/root_factor_policy.py:replace_recovery_slot` (module-op)

**Crib:** §9

Built at the armor layer; exposed by no route or UI yet.

<a id="workflow-armor-revoke_factor"></a>
## armor.revoke_factor

**Status:** built

**Authority:** personal_root_seed

**Writes**

- next armor generation without the revoked factor
- root-signed

**Source:** `tools/network/idkit/root_factor_policy.py` (module-op)

**Crib:** §2

<a id="workflow-armor-set_recovery"></a>
## armor.set_recovery

**Status:** built

**Authority:** personal_root_seed

**Preconditions**

- Enroll-only; it refuses to overwrite or clear an existing recovery slot.

**Seals**

- personal_root_seed to recovery_slot_recipient

**Writes**

- armor recovery slot

**Source:** `tools/network/idkit/root_factor_policy.py:set_recovery` (module-op)

**Crib:** §9

<a id="workflow-ceremony-admission_event"></a>
## ceremony.admission_event

**Status:** built

**Authority:** persona_signing_key

**Preconditions**

- The fold admits on the event only when: the carried claim verifies under the invitee's key and is the invitee's own claim at its staged position; at least the role's threshold of distinct authorized approvals; the invite is not already redeemed; the claim's position is after the persona's latest removal; the persona is not a member.

**Writes**

- an approver-authored admission event carrying the invitee's unchanged signed member.claim plus the approvals (operator ruling 2026-09-25); in the same window the founder publishes the checkpoint reflecting it (P2)

**Workflow:** actors founder; opens persona; requires persona_signing_key AND claim_staged; produces claim_approval, admission_event

**Source:** `tools/dashboard/static/js/ceremony/claim.js:signAdmission` (ceremony)

**Crib:** §8

Realizes P3 without re-signing the claim: a claim's author signature covers its whole payload including approvals and parents (events.py:618-619), and an approval covers only (kind, invite_ref, persona) (events.py:737-744). Built (auto-qrmlg.3 C5): the fold handler is fold.member_admission; the approver's browser signs the event right after the countersign that completed the threshold (org-membership.js approve), with no second invitee ceremony.

<a id="workflow-ceremony-checkpoint_publish"></a>
## ceremony.checkpoint_publish

**Status:** built

**Authority:** persona_signing_key

**Preconditions**

- The signer is in the checkpointers set of the previously adopted checkpoint (membership_checkpoint.py:139-149).
- ledger_head is the signer's first sorted head at assembly (membership_checkpoint.py:106, _first_head).

**Writes**

- checkpoint {v, org, seq, prev, ledger_head, members_root, checkpointers_root, ts, signer, proof, proof_index} at the registry (network_routes.py:post_membership_checkpoint); the signer caches it adopted

**Workflow:** actors founder; opens persona; requires persona_signing_key AND member_admitted AND ledger_heads AND checkpoint_seed; produces checkpoint_including_joiner, adopted_checkpoint

**Source:** `tools/dashboard/membership_checkpoint.py:checkpoint_due` (ceremony)

**Crib:** §8

The persona-signed form: a full sign-in (signon_preparation.py), the scoped sign-on (network-signon.mjs), and the approver's window right after an admission when no checkpoint-scoped delegate can publish (claim_service._persona_checkpoint_work, C5b). At admission the built path is delegate.checkpoint_publish.

<a id="workflow-ceremony-checkpoint_seed"></a>
## ceremony.checkpoint_seed

**Status:** built

**Authority:** org_root_signing_key

**Writes**

- checkpoint seq 0 {v, org, seq 0, prev genesis_id, ledger_head, members_root, checkpointers_root, ts}, assembled from the in-memory founding batch (network_routes.py:post_founding_seed_record) and signed by the in-memory org root, at the registry (network_routes.py:post_founding_registry); adopted locally later in the same founding (POST /api/network/membership-checkpoint/adopt)

**Workflow:** actors founder; opens root; requires founding_batch AND registry_binding; produces checkpoint_seed

**Source:** `tools/dashboard/static/js/ceremony/founding.js:registerAndSeed` (ceremony)

**Crib:** §8

Signed in the founding window right after registration and before anything is stored (auto-awyxd, registry first). A seed the registry already holds is read back, not replayed (the registry refuses a replay). Sign-on keeps a fallback for an organization whose registry holds no seed: the server assembles the record only for a committed organization (network_routes.py:_org_unlock_plan) and the browser signs it with the org root unsealed from sealed_org_root (network-signon.mjs:prepareRootMaintenance, rootKeyFor; _publishMembershipCheckpoint). The advancing form is ceremony.checkpoint_publish.

<a id="workflow-ceremony-claim_approval"></a>
## ceremony.claim_approval

**Status:** built

**Authority:** persona_signing_key

**Writes**

- approval stored against the staged claim (POST /api/network/ledger/claim/{key}/approval, network_routes.py:post_ledger_claim_approval); the claim becomes ready, not admitted

**Workflow:** actors founder; opens persona; requires persona_signing_key AND claim_staged; produces claim_approval

**Source:** `tools/dashboard/static/js/ceremony/claim.js:signClaimApproval` (ceremony)

**Crib:** §8

Step F3. Root opened at org-membership.js:1082.

<a id="workflow-ceremony-fleet_runtime_mint"></a>
## ceremony.fleet_runtime_mint

**Status:** built

**Authority:** personal_root_seed, fleet_operating_signing_key, persona_signing_key

**Preconditions**

- The machine is an active roster member; the server re-checks machine_pub against the current roster (fleet_runtime.FleetRuntimeCredential.from_browser_payload).
- The operating seed and the reachability certificate are minted only when the personal organization holds a registry org_uuid.
- One serving seed and one org sync certificate per organization the machine is provisioned to serve and holds a persona in (serving_orgs, sync_orgs from /api/fleet/runtime).

**Mints**

- fleet_process_signing_key
- serving_machine_signing_key

**Writes**

- fleet process delegation certificate (fleet_operating_signing_key -> fleet_process_signing_key, scope fleet:sync, machine-direct, thirty-day maximum)
- reachability certificate (personal_root_seed -> fleet_operating_signing_key, scopes node:announce and node:lookup, org = registry org_uuid, seven-day default)
- org sync certificate per organization (persona_signing_key -> serving_machine_signing_key, scope fleet:sync, org = genesis id)
- the complete credential sealed into autonomy.machine.vault.audited row fleet-runtime (machine store, audited tier, opened unattended by the warm delegate; graph://67d0aa5f-885 D3)

**Refusals**

- not-active-roster-machine
- delegation-chain-invalid
- machine-id-mismatch
- reachability-pair-incomplete

**Workflow:** actors founder, joiner; opens root; requires personal_root_seed AND fleet_roster AND ledger_heads; produces persona_cert_fleet_sync

**Source:** `tools/dashboard/static/js/ceremony/fleet-enrollment.js:mintFleetRuntimeCredential` (ceremony)

**Crib:** §10, §12

Helpers: mintRuntimeCredential, mintReachabilityCert, mintOrgSyncCerts. One mint, two call sites (sign-on and first publication) through fleetRuntimePost since b3e67994. The payload is POSTed to /api/fleet/runtime (fleet_enrollment_routes._activate_runtime), which verifies it, peels the serving seeds and org sync certificates, installs the org channels, arms every connector cache, and caches the whole payload in ramfs for replay after a restart; a reboot clears ramfs and fails closed to a sign-on. Recorded 2026-09-20 after the three certificates were found absent from this registry (keyreg-forensics.md, session auto-0919-212441).

<a id="workflow-ceremony-member_claim_mint"></a>
## ceremony.member_claim_mint

**Status:** built

**Authority:** persona_signing_key

**Preconditions**

- Parents are the context heads (claim.js:234-247); a submit whose parents are not the founder's current heads is refused stale-heads (claim_service.py:170-171).

**Writes**

- member.claim {invite_ref, persona_pub, profile, approvals, kem_credential, token?}

**Workflow:** actors joiner; opens persona; requires persona_signing_key AND join_context; produces member_claim

**Source:** `tools/dashboard/static/js/ceremony/claim.js:mintMemberClaim` (ceremony)

**Crib:** §8

Step J3.

<a id="workflow-ceremony-org_found"></a>
## ceremony.org_found

**Status:** built

**Authority:** personal_root_seed, org_root_signing_key, persona_signing_key

**Writes**

- the org root sealed to the personal root's KEM key (POST /api/network/org-key/sealed, network_routes.py:post_sealed_org_key)
- the founding batch genesis, role.define, invite, member.claim (POST /api/network/ledger/found, network_routes.py:post_ledger_found)
- the organization KEM key and the storage delegate with the membership:checkpoint scope (vault-unlock.js submitVault)

**Workflow:** actors founder; opens root; requires founding_batch AND registry_binding AND checkpoint_seed AND org_shell; produces sealed_org_root, ledger_heads, checkpoint_delegate_grant

**Source:** `tools/dashboard/static/js/ceremony/founding.js:createOrganization` (ceremony)

**Crib:** §7, §8

The local half of the one founding window, after the registry holds the binding and the seed (auto-awyxd): sealed org root, org persona anchor, founding batch, vault hand-off, the binding row and the adopted seed, each step run once (founding.js:createOrganization LOCAL_STEPS). A failure here keeps the founding in memory (FoundingIncomplete) and the same dialog's retry resumes at the failed step. The seed and the org root are zeroed when it completes or is abandoned.

<a id="workflow-ceremony-org_found_prepare"></a>
## ceremony.org_found_prepare

**Status:** built

**Authority:** personal_root_seed, org_root_signing_key, persona_signing_key

**Mints**

- org_root_signing_key
- org_recovery_signing_key

**Seals**

- org_recovery_signing_key to the founder's recovery_slot_recipient

**Writes**

- nothing; the org root and the signed founding batch exist only in the browser's memory

**Workflow:** actors founder; opens root; requires personal_identity; produces founding_batch

**Source:** `tools/dashboard/static/js/ceremony/founding.js:prepareFounding` (ceremony)

**Crib:** §7

Founding's first step (auto-awyxd): one personal-root opening ("Set up organization authority") mints the org root and signs the genesis, role.define, invite and member.claim in memory. Registration and the checkpoint seed follow before anything is stored; a refusal at registration discards all of it (founding.js:discardFounding). It also mints the organization's recovery key and seals it to the founder's recovery-code recipient, read from the personal armor's recovery slot and checked against the root just unlocked (auto-60mc9). A founder with no recovery code is refused before the unlock (founding.js:RecoveryCodeRequired).

<a id="workflow-ceremony-org_invite_mint"></a>
## ceremony.org_invite_mint

**Status:** built

**Authority:** persona_signing_key

**Preconditions**

- Parents are the founder's current heads (GET /api/network/ledger/heads).

**Writes**

- invite event {granted_role, expiry, sponsor, token_hash|invite_pub, max_uses?} appended through POST /api/network/ledger/invite

**Workflow:** actors founder; opens persona; requires persona_signing_key AND ledger_heads; produces invite_event

**Source:** `tools/dashboard/static/js/ceremony/org-invite.js:mintOrgInvite` (ceremony)

**Crib:** §8

Step F1. Root opened at tools/dashboard/static/js/org-membership.js:861; the seed is zeroed at :886 after the publish chain settles, and is not passed to publishMint (:1008), so F2 opens the root again.

<a id="workflow-ceremony-organization_grant_recovery"></a>
## ceremony.organization_grant_recovery

**Status:** built

**Authority:** persona_kem_private, persona_signing_key

**Writes**

- memory-held generation secrets; optional initial signed public KEM credential; no grants or storage states

**Source:** `tools/dashboard/unlock_routes.py:_accept_organization_kem_key` (ceremony)

**Crib:** §1c, §12, §14

graph://35308bf7-584. Organization sign-in validates scoped KEM keys against current credentials and consumes the existing grant opener. The same opener recovers addressed, unheld states at read time and after RAM-only reload retention (auto-a1pub). Root stays in browser; networking resumes only after cleanup. Live receiver proof is tracked by auto-hwlcy. Initial setup (graph://dc405ba4-eef) may publish a missing current member credential using the founding signer and existing KeyControlStore. It never replaces an existing credential or persists a KEM private key.

<a id="workflow-ceremony-organization_storage_delegate"></a>
## ceremony.organization_storage_delegate

**Status:** built

**Authority:** persona_signing_key

**Mints**

- agent_delegate_signing_key when absent or below thirty days remaining

**Writes**

- ninety-day signed delegate event and personal audited seed on re-mint only

**Workflow:** actors founder, joiner; opens persona; requires persona_signing_key AND ledger_heads; produces delegate_grant, checkpoint_delegate_grant

**Source:** `tools/dashboard/static/js/ceremony/org-storage-delegate.js:prepareStorageDelegate` (ceremony)

**Crib:** §7, §11

A reuse sign-in adds no ledger event. Workflow graph://b437ecfb-e23. For a checkpointer the grant also carries membership:checkpoint (storage_delegate_scopes(checkpointer=True); operator ruling 1, 2026-09-25; built c7d6992a), and a recorded grant without it is re-minted at the next sign-on (org_storage_delegate.prepare remint_required). The proof-of-possession form is unchanged.

<a id="workflow-ceremony-personal_identity_create"></a>
## ceremony.personal_identity_create

**Status:** built

**Authority:** personal_root_seed

**Mints**

- personal_root_seed

**Writes**

- the armored personal root and its root_pub (POST /api/identity/personal
- identity_routes.py:post_personal)

**Workflow:** actors founder, joiner; opens root; requires nothing; produces personal_identity

**Source:** `tools/dashboard/static/js/network-onboarding.js:_createIdentity` (ceremony)

**Crib:** §2

The seed is generated and armored in this window; opens root models the human ceremony that creates it.

<a id="workflow-ceremony-personal_serve_cert_mint"></a>
## ceremony.personal_serve_cert_mint

**Status:** built

**Authority:** personal_root_seed

**Mints**

- serving_delegate_key

**Writes**

- personal-org bootstrap cert, legacy viewer_cert, dns01_cert over one child
- the serving key as autonomy.machine.vault.audited row serving-key.<org_uuid>; the certificates as the autonomy.machine.serve-cert row keyed by org_uuid (graph://67d0aa5f-885 D4, D5)

**Source:** `tools/dashboard/static/js/network-signon.mjs:_mintServeCredential` (ceremony)

**Crib:** §8

Existing personal branch still emits viewer_cert; do not infer organization content-viewer certificate use from this bootstrap field. Subject (auto-8sdrr, decision 2026-09-27): the personal scope's persona, which is the personal root itself (runtime personal_persona_pub), deterministic across every machine of one identity; personal Services are reserved under it and the registry binds their labels to the tunnel's subject. A stored delegate naming anything else stays ok for fleet sync and reports remint_required, so the next sign-on re-mints it without an outage.

<a id="workflow-ceremony-recovery_policy_change"></a>
## ceremony.recovery_policy_change

**Status:** designed

**Authority:** personal_root_seed, recovery_signing_key

**Writes**

- recovery policy transition

**Source:** `tools/network/registry/app.py` (ceremony)

**Crib:** §8, §9

<a id="workflow-ceremony-registration"></a>
## ceremony.registration

**Status:** built

**Authority:** org_root_signing_key, personal_root_seed

**Writes**

- registry binding
- including the recovery policy declaration when pinned

**Workflow:** actors founder; opens root; requires founding_batch; produces registry_binding

**Source:** `tools/network/registry/app.py` (route)

**Crib:** §8, §9

Founding registers FIRST, before anything is stored on the machine (auto-awyxd, registry first): the in-memory founding batch's root signs the registration, and the dashboard forwards it without writing anything (network_routes.py:post_founding_registry, from founding.js:registerAndSeed); the binding row is written later in the same founding, by the same registration re-sent. A root-direct POST /v1/orgs {org_uuid, root_pub, recovery_policy}. An organization's registration is signed by its ORG root (network-signon.mjs:_signRootRequest, network-identity.js:signRegistration), reached in a personal-root window by unsealing sealed_org_root with the personal seed (openSealedArmor) or, inside founding, by the root the founding just minted; only the personal org's registration is signed by the personal root (provisionPersonalNetworkIdentity). The workflow fields model the organization form. A first registration never runs in sign-on maintenance: signon_preparation.organization_plans and _maintainBinding skip an organization with no binding (they renew or reclaim only).

<a id="workflow-ceremony-serve_cert_mint"></a>
## ceremony.serve_cert_mint

**Status:** built

**Authority:** persona_signing_key

**Mints**

- serving_delegate_key

**Writes**

- registry tunnel certificate and DNS01 certificate over the same child
- the serving key as autonomy.machine.vault.audited row serving-key.<org_uuid>; the certificates as the autonomy.machine.serve-cert row keyed by org_uuid (graph://67d0aa5f-885 D4, D5)

**Workflow:** actors founder, joiner; opens persona; requires persona_signing_key AND registry_binding AND checkpoint_seed; produces serve_cert

**Source:** `tools/dashboard/static/js/network-signon.mjs:_mintServeCredentialPersona` (ceremony)

**Crib:** §8

Organization branch; no content viewer certificate.

<a id="workflow-ceremony-vault_master_read"></a>
## ceremony.vault_master_read

**Status:** built

**Authority:** persona_kem_private

**Writes**

- memory-held generation secrets recovered from CapabilityGrants

**Source:** `tools/vault/unlock.py:open_generation_keys` (ceremony)

**Crib:** §8, §18

Grant opening primitive, not a human-factor authorization or an audited-object release. Its consumer is organization grant recovery (ceremony.organization_grant_recovery); personal values no longer use grants (personal sign-in recovery removed 2026-10-02).

<a id="workflow-delegate-checkpoint_publish"></a>
## delegate.checkpoint_publish

**Status:** built

**Authority:** agent_delegate_signing_key

**Writes**

- advancing checkpoint signed by the checkpoint-scoped delegate at admission
- no ceremony

**Workflow:** actors founder; opens delegate; requires agent_delegate_signing_key AND checkpoint_delegate_grant AND member_admitted AND ledger_heads AND checkpoint_seed; produces checkpoint_including_joiner, adopted_checkpoint

**Source:** `tools/dashboard/membership_checkpoint.py:publish_after_membership_change` (module-op)

**Crib:** §8, §11

Checkpoint at admission with a hot signer (operator ruling 1, 2026-09-25; built c7d6992a..3f15ea10): after a claim admits, a revocation or a role change, when either root of the fold differs from the newest retained record, the delegate-signed record is posted and retained; a registry seq/prev refusal re-reads and re-assembles, bounded; chaining uses the registry's signed bytes kept beside the adopted tuple.

<a id="workflow-fleet-distribute_kem"></a>
## fleet.distribute_kem

**Status:** designed

**Authority:** personal_root_seed

**Seals**

- persona_kem_private to per_machine_key
- one seal per fleet machine not removed

**Source:** `tools/network/storagekit/tamarin/VaultFleetDist.spthy` (module-op)

**Crib:** §1d, §1e

The KEM-distribution record is the unbuilt half of the fleet layer (bead auto-pw9bs.6); the cited theory is its formal spec.

<a id="workflow-fleet-enroll"></a>
## fleet.enroll

**Status:** built

**Authority:** personal_root_seed

**Writes**

- root-signed RosterEntry addressing one machine

**Source:** `tools/network/fleet_roster.py:enroll` (module-op)

**Crib:** §1b, §10

Renewal is a new entry with a higher sequence number superseding the old.

<a id="workflow-fleet-kick"></a>
## fleet.kick

**Status:** built

**Authority:** personal_root_seed

**Revokes**

- per_machine_key

**Writes**

- root-signed kick tombstone; stops future distribution to that machine

**Source:** `tools/network/fleet_roster.py:kick` (module-op)

**Crib:** §1b, §1d, §10

<a id="workflow-fold-checkpoint"></a>
## fold.checkpoint

**Status:** built

**Authority:** holders of checkpoint

**Writes**

- checkpoint record

**Refusals**

- checkpoint-unauthorized

**Source:** `tools/network/ledger/fold.py:_h_checkpoint` (fold)

**Crib:** §8

Checkpoint is decided-removed from the design vocabulary; the handler remains in code, so it remains in this inventory.

<a id="workflow-fold-delegate"></a>
## fold.delegate

**Status:** built

**Authority:** persona_signing_key, browser_session_key

**Preconditions**

- The delegated scope set never exceeds the delegator's (no scope escalation).
- A non-redelegable certificate cannot mint children.

**Mints**

- agent_delegate_signing_key

**Writes**

- delegation certificate

**Refusals**

- scope-escalation
- not-redelegable
- delegate-unproven
- delegate-nonce-reused

**Source:** `tools/network/ledger/fold.py:_h_delegate` (fold)

**Crib:** §8, §11

<a id="workflow-fold-genesis"></a>
## fold.genesis

**Status:** built

**Authority:** org_root_signing_key

**Writes**

- genesis record
- org recovery_pub declaration

**Refusals**

- recovery-equals-root

**Source:** `tools/network/ledger/fold.py:_h_genesis` (fold)

**Crib:** §7, §8

<a id="workflow-fold-invite"></a>
## fold.invite

**Status:** built

**Authority:** holders of invite:<role>

**Writes**

- invite record

**Refusals**

- invite-overreach
- invite-sponsor-mismatch
- invite-not-in-ancestry
- invite-expired
- invite-dead

**Source:** `tools/network/ledger/fold.py:_h_invite` (fold)

**Crib:** §8

<a id="workflow-fold-key_epoch"></a>
## fold.key_epoch

**Status:** built

**Authority:** org_root_signing_key

**Writes**

- key epoch marker

**Refusals**

- key-epoch-unauthorized

**Source:** `tools/network/ledger/fold.py:_h_key_epoch` (fold)

**Crib:** §8

<a id="workflow-fold-key_rotate"></a>
## fold.key_rotate

**Status:** built

**Authority:** org_root_signing_key, recovery_signing_key

**Preconditions**

- Under recovery policy recovery-key, the declared recovery key co-signs the exact transition.
- The new key proves control through the continuity signature.

**Mints**

- org_root_signing_key

**Revokes**

- org_root_signing_key

**Writes**

- rotation record

**Refusals**

- not-root
- rotate-wrong-old
- bad-continuity
- recovery-not-enrolled
- recovery-sig-bad
- recovery-continuity-missing
- bad-recovery-continuity
- recovery-continuity-not-declared

**Source:** `tools/network/ledger/fold.py:_h_key_rotate` (fold)

**Crib:** §8, §9

<a id="workflow-fold-member_admission"></a>
## fold.member_admission

**Status:** built

**Authority:** approver persona key, org_root_signing_key

**Preconditions**

- The carried member.claim verifies under the invitee's key and its parents are in this event's ancestry (its staged position).
- The author is one of the carried approvers, or the root.
- No removal of the persona at or after the claim's timestamp.
- Every member.claim rule, with the carried approvals in place of the claim's own.

**Writes**

- member claim (record keyed by the admission event id)
- member recovery_pub enrollment
- history scope (designed; FULL is the only scope built by auto-r2lpw.6)

**Refusals**

- admission-bad-claim
- admission-claim-position
- admission-unauthorized
- admission-after-removal
- claim-wrong-key
- claim-bad-token
- claim-bad-credential
- invite-already-claimed
- persona-exists
- approval-missing

**Source:** `tools/network/ledger/fold.py:_h_member_admission` (fold)

**Crib:** §8, §9

OrgAdmission.tla admission event (auto-qrmlg.12; operator ruling 2026-09-25): the approver admits without a second invitee ceremony.

<a id="workflow-fold-member_claim"></a>
## fold.member_claim

**Status:** built

**Authority:** invited persona key

**Preconditions**

- The claim's recovery enrollment is validated here; recovery_pub equal to the org root is refused.

**Writes**

- member claim
- member recovery_pub enrollment

**Refusals**

- claim-wrong-key
- claim-bad-token
- claim-bad-credential
- invite-already-claimed
- persona-exists

**Source:** `tools/network/ledger/fold.py:_h_member_claim` (fold)

**Crib:** §8, §9

<a id="workflow-fold-member_credential"></a>
## fold.member_credential

**Status:** built

**Authority:** persona_signing_key

**Preconditions**

- The persona is a current member and its own current key signs the event (not rekeyed).
- The carried credential is version 2, the persona's, bound to this organization, and its signature verifies.
- The member's current credential has no recipient (version 1, or none for a claim that carried no credential); once a recipient is published, no further member.credential is valid.
- Over a version-1 credential the new one keeps its kem_public_key; over none, the first is trusted on the persona's signature, as a claim's credential is. Its authority heads are exactly the event's parents.

**Writes**

- one-way upgrade of the PersonaKemCredential publishing org_persona_class_recipient

**Refusals**

- unknown-persona
- credential-unauthorized
- credential-bad
- credential-recipient-already-published
- credential-not-an-upgrade

**Source:** `tools/network/ledger/fold.py:_h_member_credential` (fold)

**Crib:** §5

<a id="workflow-fold-member_rekey"></a>
## fold.member_rekey

**Status:** built

**Authority:** persona_signing_key, org_root_signing_key, member_recovery_key

**Preconditions**

- The cited old key must be the persona's current key.
- A revoked key cannot self-authorize its own rekey.
- The new key proves control through the continuity signature.
- Under recovery policy none, a recovery-authorized rekey is refused, never ignored.

**Mints**

- persona_signing_key

**Revokes**

- persona_signing_key

**Writes**

- rekey record
- implicit revoke of the departed key on the recovery door

**Refusals**

- rekey-wrong-key
- rekey-unauthorized
- rekey-revoked-key
- recovery-not-enrolled
- recovery-sig-bad
- bad-continuity
- persona-exists
- unknown-persona
- bad-approval

**Source:** `tools/network/ledger/fold.py:_h_member_rekey` (fold)

**Crib:** §8, §9

<a id="workflow-fold-revoke"></a>
## fold.revoke

**Status:** built

**Authority:** persona_signing_key, org_root_signing_key

**Revokes**

- agent_delegate_signing_key
- persona_signing_key

**Writes**

- revocation record

**Refusals**

- revoke-unauthorized
- revoke-bad-target
- revoke-target-not-in-ancestry

**Source:** `tools/network/ledger/fold.py:_h_revoke` (fold)

**Crib:** §8

Removing a member removes them from every group with no group event (the group fold intersects the roster). For each private group they were in, the revoke triggers group.rewrite (designed; operator ruling 2026-11-05, OQ3 = (b)).

<a id="workflow-fold-role_define"></a>
## fold.role_define

**Status:** built

**Authority:** holders of role:define

**Writes**

- role definition

**Refusals**

- role-define-unauthorized
- role-define-overreach

**Source:** `tools/network/ledger/fold.py:_h_role_define` (fold)

**Crib:** §8

<a id="workflow-fold-role_grant"></a>
## fold.role_grant

**Status:** built

**Authority:** holders of role:grant:<role>

**Writes**

- role grant

**Refusals**

- role-grant-unauthorized
- role-undefined
- approval-missing
- bad-approval

**Source:** `tools/network/ledger/fold.py:_h_role_grant` (fold)

**Crib:** §8

<a id="workflow-fold-role_revoke"></a>
## fold.role_revoke

**Status:** built

**Authority:** holders of role:grant:<role>

**Writes**

- role revocation

**Refusals**

- role-revoke-unauthorized

**Source:** `tools/network/ledger/fold.py:_h_role_revoke` (fold)

**Crib:** §8

<a id="workflow-group-add"></a>
## group.add

**Status:** built

**Authority:** persona_signing_key

**Preconditions**

- The charter is a valid group.charter in the event's causal ancestry.
- Valid only under the charter's admission predicate - admin-set, so the author is a charter admin - and the author is a current organization member.
- The subject is in the group only while also on the roster (the fold intersects the roster).

**Writes**

- organization ledger event group.add carrying a GroupEvent (op add)

**Refusals**

- group-unknown-charter
- group-unauthorized
- group-author-not-member

**Source:** `tools/network/ledger/fold.py:_h_group_add` (fold)

**Crib:** §7, §15, §18

Provisions the newcomer's CapabilityGrants to the group's current storage generation through storage.provision_missing with the group fold as the member set (unlock_routes.provision_organization_members, every audience; bridges give full history). Wrapping the newcomer into the group's secured layer (vault.extend_secured_layer) is auto-189ri (graph://52d41773-fb9 §5.5, §7.2 flow 5).

<a id="workflow-group-charter"></a>
## group.charter

**Status:** built

**Authority:** persona_signing_key

**Preconditions**

- The author is a current organization member (any current member may charter in version one; delegated chartering is auto-tjd1c).
- Every charter admin is a current organization member.
- Version one only - public placement, admin-set admission.

**Writes**

- organization ledger event group.charter carrying a GroupCharter (public name and description
- admins
- initial members)

**Refusals**

- group-bad-record
- group-author-not-member
- group-admin-not-member

**Source:** `tools/network/ledger/fold.py:_h_group_charter` (fold)

**Crib:** §7, §18

Creates a secret group: an audience whose membership is replay_group(group events) ∩ roster (FoldState.group_members) and whose content lives in its own storage domain (group_content_domain_id), which key control accepts (storagekit.groups.audience_for_domain). The group id is the signed charter's record id, so an edited copy is another, empty group; a group is live if any event carrying its charter is. A charter or group event whose author's membership is revoked concurrently has no effect. Signing in the admin's browser is auto-bwfsh (graph://52d41773-fb9 §5.2, §7.1, §7.2 flow 9). Helpers: storagekit.groups.record_from_ledger_payload, verify_charter.

<a id="workflow-group-content"></a>
## group.content

**Status:** built

**Authority:** agent_delegate_signing_key

**Preconditions**

- The group is chartered in the entry's causal ancestry.
- The row's signer (payload.signer) and the entry's author both resolve, through the delegation edges at the entry's ancestry, to the same current member of the group there.

**Writes**

- private group log event group.content naming one row (content or secured-layer generation) by its digest and signer
- and the slot it writes (object)
- sealed into the envelope pool; never the organization ledger

**Refusals**

- group-unknown-charter
- group-content-not-member

**Source:** `tools/network/ledger/fold.py:_h_group_content` (fold)

**Crib:** §7, §16

Payload {group_id, digest, signer, object}, every field required, no compatibility (auto-owoib). object names the slot: a content row's header object id, random at a name's first write and reused by every later write of it, never object_id_for(G, set_id, key), which would let a manager who is not a member test a guessed name (a manager learns only which rows are revisions of one secret, graph://912cc9da-fb3 D4); a class generation names its own digest, so it is its own slot and is never superseded. A content row counts only when its header object id is its entry's object. A row of a private group counts only through its entry (auto-9wy3r.1). An entry stops counting when a removal of its member from the group (a group.remove) or from the organization (a revoke) is concurrent with it, so a removed member's later write is refused whether it cites the removal or branches beside it, and every entry the removal descends from stays valid with nothing rewritten. The causally newest counted revision of a name wins, and the current secured-layer generation of a private group is the causal maximum of its counted generations; no timestamp decides either. A superseded row is deleted at once by its superseding writer (PrivateView.delete_superseded) and its entry stays as a deletion marker; the winner is chosen over entries (markers included), by causal height then lowest event id (entry_rank), a slot whose winning entry's row has not arrived is pending, never an older row, concurrent first writes of one name are merged by the same order, and a row is deleted only by a machine that stores a row of an entry outranking it (graph://cf0d6b23-7ee; TLA+ PrivateSlotSync).

<a id="workflow-group-delete"></a>
## group.delete

**Status:** designed

**Authority:** pool_row_deletion_signing_key

**Preconditions**

- The deleter holds the roster key of every epoch of the group (a current member walks the bridges back).

**Writes**

- one group.delete_row tombstone for every row of the group
- under every epoch

**Source:** `tools/network/storagekit/tamarin/VaultPrivateRowDeletion.spthy:Sign_Delete` (module-op)

**Crib:** §3, §7

Step 5 of the mechanism: deleting a private group is deleting every row of it. A removed member keeps the power to delete the rows of its own epochs (removed_member_deletes_old). The tombstone burst links the deleted rows as one group's to any pool observer.

<a id="workflow-group-delete_row"></a>
## group.delete_row

**Status:** built

**Authority:** pool_row_deletion_signing_key

**Preconditions**

- The signer holds the roster key R_e of the epoch the row was written under (a manager or member of that epoch, or a member removed after it).
- Every receiving machine, member or not, accepts the tombstone only if its signature verifies under the lock (del) of the row it stores under that key.

**Writes**

- tombstone {key, sig} recorded and forwarded; the pool row it names deleted

**Refusals**

- tombstone-signature-invalid

**Source:** `tools/network/storagekit/private_pool.py:delete_row` (module-op)

**Crib:** §3, §7

Operator's mechanism (2026-11-03). The record is a row of autonomy.org.private-deletion, stored in the same transaction that removes the row; every receiver applies the removal only when a record it admits verifies against the lock its stored row carries (fleet_sync.materialize _locked_tombstone_verdict), and refuses a later copy of a row a held record verifies against (_sealed_row_verdict), so a record that arrives before its row deletes it on arrival. A superseded row is deleted by its superseding writer at once; its group.content entry stays as a deletion marker (graph://cf0d6b23-7ee). A tombstone that arrives before its row is held and verified when the row arrives; a row whose tombstone a machine verified is refused (TLA+ PrivateSlotSync).

<a id="workflow-group-remove"></a>
## group.remove

**Status:** built

**Authority:** persona_signing_key

**Preconditions**

- The charter is a valid group.charter in the event's causal ancestry.
- Valid only under the charter's admission predicate - admin-set, so the author is a charter admin - and the author is a current organization member.

**Writes**

- organization ledger event group.remove carrying a GroupEvent (op remove)

**Refusals**

- group-unknown-charter
- group-unauthorized
- group-author-not-member

**Source:** `tools/network/ledger/fold.py:_h_group_remove` (fold)

**Crib:** §7, §16, §18

A contraction of the group's storage domain: the group's loss heads are the organization's plus its valid removals, maximal under ancestry (projections.build_loss_heads with the group's domain), so the next write to the group mints a new storage generation granted only to the remaining members. The secured layer shows cycle pending until vault.cycle_secured_layer runs. Future-only: the removed member keeps every revision sealed before. For a private group the removal also triggers group.rewrite (designed): every live row re-sealed under the new epoch and the old rows deleted, so the removed member can delete no stored row. Leaving the organization (the ledger revoke) removes a person from every group with no group event, and rewrites every private group they were in the same way (operator ruling 2026-11-05, OQ3 = (b)).

<a id="workflow-group-rewrite"></a>
## group.rewrite

**Status:** built

**Authority:** private_group_roster_key, pool_row_deletion_signing_key

**Preconditions**

- A row of the group lies under a stale epoch - one whose recipients include someone who is no longer a manager or member of the group, whether removed from the group or from the organization.
- The rewriter is a current manager or member of the group, holding the current epoch's key and, through the bridges, every earlier one.

**Writes**

- every log event, key-control row, class generation (in pool order) and live content revision of the group re-sealed byte for byte under the current epoch, each with a fresh row key and a lock from that epoch's deletion root
- then one group.delete_row tombstone per row under every earlier epoch, each with its own lock, once its copy is in the rewriter's store

**Source:** `tools/vault/private_domain.py:rewrite_group` (module-op)

**Crib:** §3, §7

Operator rulings 2026-11-03 and 2026-11-05 (OQ3 = (b)): a removal from a private group, or from the organization, revokes the authority to delete, not the old ciphertext; for the organization case because a tombstone signed with the old lock is valid from any source, so a remaining member could relay it. Run unattended by the remover's dashboard after the group.remove event, or after the ledger revoke for each private group the revoker is a manager or member of (no root: it needs only the epoch keys the dashboard holds), and again by any manager's or member's dashboard at refresh while a stale row remains, which covers a group the revoker is not in, an interrupted rewrite and a late old-epoch row. Nothing is re-signed; the chain is unchanged. Secured values are not re-encrypted; the removal's unlock mints the survivors' class generation (vault.cycle_secured_layer). Decision graph://cf0d6b23-7ee.

<a id="workflow-host-org_serving_mint"></a>
## host.org_serving_mint

**Status:** built

**Authority:** host_persona_signing_key

**Preconditions**

- The host joined the organization (tools/fleet/hostsvc/join.joined) and holds its host role; no person is present.

**Mints**

- serving_delegate_key

**Writes**

- org sync certificate (host_persona_signing_key -> host_serving_signing_key, scope fleet:sync, org = genesis id), as fleet-enrollment.js mintOrgSyncCerts
- tunnel serve certificate (host_persona_signing_key -> a fresh serving delegate, scope tunnel:serve, org = registry org_uuid), as network-signon.mjs _mintServeCredentialPersona (revision 3); no serve:dns-01 sibling, a host publishes no links
- both held in the host service's memory and installed on its org channel; renewed by org_serving_certs.needs_renewal, the dashboard's own rule

**Source:** `tools/fleet/hostsvc/org_serving.py:arm` (module-op)

**Crib:** §8, §10

Helpers: mint_fleet_sync, mint_tunnel_serve. The host's own serving certificates (auto-yhsbs.3, decision note graph://d8214670-eb6 §7.3 item 4): the browser's two organization serving mints, made in Python by tools/network/org_serving_certs over idkit's issue_cert, from the host's organization persona. Recorded 2026-11-21 (auto-2v0f4), after the certificate-mint lint found the module unanchored.

<a id="workflow-link-mint_channel_key"></a>
## link.mint_channel_key

**Status:** built

**Authority:** agent_delegate_signing_key

**Mints**

- link_channel_signing_key

**Writes**

- org audited channel-key Setting; public half returned for grant and fragment

**Source:** `tools/dashboard/link_channel_key.py:mint_channel_key` (module-op)

**Crib:** §8

<a id="workflow-module-org_reachability_publish"></a>
## module.org_reachability_publish

**Status:** built

**Authority:** serving_machine_signing_key

**Writes**

- the machine's reachability row in the org scope
- replicated by org sync

**Workflow:** actors founder, joiner; opens none; requires persona_cert_fleet_sync; produces reachability_row

**Source:** `tools/network/fleet_sync_scheduler.py:_publish_org_reachability` (module-op)

**Crib:** §10

A co-member reads the row only after a pull, so it cannot seed a first contact.

<a id="workflow-passkey-enroll"></a>
## passkey.enroll

**Status:** built

**Authority:** personal_root_seed

**Writes**

- root-signed enrollment statement binding the per_credential_wrapping_key public half

**Source:** `tools/network/idkit/enrollment.py:mint` (ceremony)

**Crib:** §2, §8

<a id="workflow-passkey-revoke"></a>
## passkey.revoke

**Status:** built

**Authority:** personal_root_seed

**Revokes**

- per_credential_wrapping_key
- browser_session_key

**Writes**

- root-signed revocation record

**Source:** `tools/network/idkit/revocation.py:RevocationRecord` (ceremony)

**Crib:** §2, §8

<a id="workflow-recovery-succession"></a>
## recovery.succession

**Status:** designed

**Authority:** personal_root_seed, recovery_signing_key

**Preconditions**

- Completion requires the elapsed witness window over a chain containing the declaration and no cancellation and no veto.

**Mints**

- recovery_signing_key

**Revokes**

- recovery_signing_key

**Writes**

- witnessed declaration
- then completion attestation

**Source:** `tools/network/storagekit/tamarin/VaultRecoverySuccession.spthy` (module-op)

**Crib:** §9

<a id="workflow-rekey-frontier_marker"></a>
## rekey.frontier_marker

**Status:** designed

**Authority:** persona_signing_key

**Writes**

- fold-inert frontier marker citing all locally current authority heads

**Source:** `tools/network/storagekit/tamarin/VaultRekeyMarker.spthy` (module-op)

**Crib:** §1d

Without the marker the re-key achieves nothing (the F-001 defect); the calibration theory VaultRekeyF001 demonstrates exactly that.

<a id="workflow-root-rotation"></a>
## root.rotation

**Status:** built

**Authority:** personal_root_seed, recovery_signing_key

**Preconditions**

- Three signatures — old root, enrolled recovery key, and new root. The succession convinces its relying parties, not the local machine - the fleet accepts a successor only against root-signed RosterEntry material, and the auto.network registry rebinds only for a request signed by the recovery key it pinned at enrollment, at once when the current root co-signs the exact transition, otherwise as a pending rebind it announces and completes after a 7-day window unless the current root cancels it (auto-4zwwg).

**Mints**

- personal_root_seed

**Revokes**

- personal_root_seed

**Writes**

- succession record

**Source:** `tools/network/idkit/root_rotation.py:make_rotation` (module-op)

**Crib:** §9

A local verification has no relying party (crib section 0: the owner rewriting their own store is a feature); the load-bearing checks are the registry rebind gate (tools/network/registry/app.py, which resolves the pinned recovery key server-side) and the fleet's root-signed RosterEntry acceptance (tools/network/fleet_roster.py).

<a id="workflow-route-checkpoint_adopt"></a>
## route.checkpoint_adopt

**Status:** built

**Authority:** registry membership state; this node's own ledger

**Preconditions**

- Skip when the cached seq >= the registry seq (network_routes.py:756-758).
- Fold the local ledger at the registry's ledger_head and require members_root equality; an id the local ledger lacks raises in ancestry/get and nothing is adopted (network_routes.py:759-768, fold.py:499-500, ledger.py:36-42, 66-77).

**Writes**

- adopted checkpoint cache row (membership_checkpoint.py:record_adopted)

**Refusals**

- no registry binding
- registry unreachable
- head absent from the local ledger
- members_root mismatch

**Workflow:** actors joiner; opens none; requires checkpoint_including_joiner AND ledger_heads; produces adopted_checkpoint

**Source:** `tools/dashboard/network_routes.py:_adopt_registry_checkpoint` (route)

**Crib:** §8

Never signs (docstring, network_routes.py:724-733). Callers: join install (:945), sign-on preparation (signon_preparation.py:140), and the route POST /api/network/membership-checkpoint/adopt; no background caller. The head-presence precondition is not monotone and is not expressed in requires; OrgAdmission.tla models it: under these rules a member bootstrapped before a later admission that the next checkpoint covers can never adopt it, and no pull is admitted (OrgAdmissionCurrent.cfg, EveryAdmittedMemberPulls violated). The proposed adopt-by-verification rule (signer in the previous checkpointers root, prev chain, no local head) with checkpoint-at-admission removes the deadlock (OrgAdmissionProposed.cfg). Under that rule the prover's own inclusion path cannot come from a local fold at the head (org_sync_channels.py:173-179, 197-205); it must arrive with the checkpoint.

<a id="workflow-route-claim_admission"></a>
## route.claim_admission

**Status:** built

**Authority:** approver persona key

**Writes**

- member.admission appended to the founder's ledger; the staged claim dropped; the checkpoint reflecting the member published (P2)

**Workflow:** actors founder; opens none; requires admission_event; produces member_admitted

**Source:** `tools/dashboard/claim_service.py:admit` (route)

**Crib:** §8

Step F3, admit half, on the founder's machine (POST /api/network/ledger/admission).

<a id="workflow-route-claim_submit_admit"></a>
## route.claim_submit_admit

**Status:** built

**Authority:** invited persona key

**Writes**

- member.claim appended to the founder's ledger (claim_service.py:172-175)

**Workflow:** actors founder; opens none; requires member_claim AND policy_self_admit; produces member_admitted

**Source:** `tools/dashboard/claim_service.py:submit` (route)

**Crib:** §8

Step J3, submit half, on the founder's machine: the fold admits a key-bound self-admitting claim at once. Under an approval role the claim is staged (route.claim_submit_stage) and route.claim_admission admits it. The admitting append publishes the checkpoint (P2).

<a id="workflow-route-claim_submit_stage"></a>
## route.claim_submit_stage

**Status:** built

**Authority:** invited persona key

**Writes**

- pending claim staged (claim_service.py:189-193); returns pending {have, need}

**Workflow:** actors founder; opens none; requires (member_claim AND policy_approval); produces claim_staged

**Source:** `tools/dashboard/claim_service.py:submit` (route)

**Crib:** §8

Step J3 under a role whose policy requires approvals.

<a id="workflow-route-invite_resolve"></a>
## route.invite_resolve

**Status:** built

**Authority:** bearer of the org:join link

**Writes**

- nothing durable; returns {org, invite_ref} from the registry envelope

**Workflow:** actors joiner; opens none; requires join_link_grant; produces invite_ref_resolved

**Source:** `tools/dashboard/network_routes.py:post_invite_resolve` (route)

**Crib:** §8

Step J1.

<a id="workflow-route-join_bootstrap"></a>
## route.join_bootstrap

**Status:** built

**Authority:** admitted persona

**Preconditions**

- The fold must show the persona as a valid member; otherwise pending (claim_service.py:228-231).

**Writes**

- nothing durable; returns {events, more, binding, member_profiles, reachability_rows, brand} as of this moment (claim_service.py:233-235)

**Workflow:** actors founder; opens none; requires member_admitted; produces bootstrap_snapshot

**Source:** `tools/dashboard/claim_service.py:bootstrap` (route)

**Crib:** §8

Step J5, served half, on the founder's machine.

<a id="workflow-route-join_context"></a>
## route.join_context

**Status:** built

**Authority:** bearer of the org:join link

**Preconditions**

- Served by the founder's connector over the link channel; the founder machine must be online (link_serving.py:1007-1033).

**Writes**

- nothing durable; returns {genesis_id, heads, max_hlc, granted_role, binding, invite_expiry, sponsor_pub, brand, sponsor profile}

**Workflow:** actors founder; opens none; requires invite_ref_resolved AND invite_event; produces join_context

**Source:** `tools/dashboard/claim_service.py:context` (route)

**Crib:** §8

Step J2. Executes on the founder's machine.

<a id="workflow-route-join_install"></a>
## route.join_install

**Status:** built

**Authority:** admitted persona

**Writes**

- org DB, ledger re-folded from genesis, binding, persona row, directory row, install seed (profiles and the sponsor's addresses)
- adoption BY FOLD of the checkpoint carried in the join bundle, bounded by the registry's record, atomically with the snapshot (OrgAdmission.tla bundle_adopt; OrgAdmissionBundleBound.tla)

**Workflow:** actors joiner; opens none; requires bootstrap_snapshot AND checkpoint_including_joiner; produces ledger_heads, registry_binding, install_seed_addresses, adopted_checkpoint

**Source:** `tools/dashboard/network_routes.py:post_join_outcome` (route)

**Crib:** §8

Step J5 (built 6d6f04ec..3f15ea10). The page forwards the bootstrap's reachability_rows and the bundled checkpoint; the route seeds the addresses and adopts the checkpoint by fold. Deferred here: storage delegate, serve cert, fleet runtime, sync cert (C6).

<a id="workflow-route-link_publish"></a>
## route.link_publish

**Status:** built

**Authority:** agent_delegate_signing_key

**Preconditions**

- Serving must be startable for the org (link_approvals.py:_require_startable_serving).

**Writes**

- grant row {grant_id, target_uuid, target_type, meta, subject, issued_at, channel_pub, invite_ref}, relay create-link, invite bearer (POST ledger/invite/bearer)

**Workflow:** actors founder; opens delegate; requires agent_delegate_signing_key AND link_publish_approval AND serve_cert; produces join_link_grant

**Source:** `tools/dashboard/link_approvals.py:_execute_link_publish` (route)

**Crib:** §8

Step F2, executor half. The channel key is minted by link.mint_channel_key.

<a id="workflow-route-org_shell_create"></a>
## route.org_shell_create

**Status:** built

**Authority:** the operator's authenticated dashboard session

**Writes**

- the local organization shell (slug
- identity) with founded false

**Workflow:** actors founder; opens none; requires personal_identity; produces org_shell

**Source:** `tools/dashboard/server.py:api_orgs_create` (route)

**Crib:** §7

<a id="workflow-route-relay_connect"></a>
## route.relay_connect

**Status:** built

**Authority:** serving_delegate_key

**Writes**

- a live serving slot at the org's relay

**Workflow:** actors founder, joiner; opens none; requires serve_cert; produces relay_slot

**Source:** `tools/network/relaykit/connector.py:TunnelConnector` (module-op)

**Crib:** §8

Slots are read for peer selection through org_sync_channels.relay_slots_provider. Whether the relay's per-org serve_machine_keys allow-set admits a new member's machine is an open question (relay.py:973-1000, store.py:1576-1583); unproven.

<a id="workflow-storage-advance_state"></a>
## storage.advance_state

**Status:** built

**Authority:** agent_delegate_signing_key, persona_signing_key

**Mints**

- generation_secret

**Writes**

- StorageStateDescriptor
- ParentBridge

**Refusals**

- StateAdvanceRequired on a stale write

**Source:** `tools/network/storagekit/lifecycle.py:advance_state` (module-op)

**Crib:** §1d, §6, §7

<a id="workflow-storage-issue_grant"></a>
## storage.issue_grant

**Status:** built

**Authority:** agent_delegate_signing_key, persona_signing_key

**Seals**

- generation_secret to persona_kem_private

**Writes**

- CapabilityGrant

**Source:** `tools/network/storagekit/capability.py:issue` (module-op)

**Crib:** §6, §7

<a id="workflow-storage-issue_receipt"></a>
## storage.issue_receipt

**Status:** built

**Authority:** persona_kem_private

**Writes**

- CapabilityReceipt — proof of knowledge
- not an assertion

**Source:** `tools/network/storagekit/capability.py:issue_receipt` (module-op)

**Crib:** §6, §16

<a id="workflow-storage-mint_credential"></a>
## storage.mint_credential

**Status:** built

**Authority:** persona_signing_key

**Mints**

- persona_kem_private

**Writes**

- PersonaKemCredential citing the current authority frontier

**Source:** `tools/network/storagekit/credentials.py:build` (module-op)

**Crib:** §1d, §6, §13

<a id="workflow-storage-provision_missing"></a>
## storage.provision_missing

**Status:** built

**Authority:** persona_kem_private, agent_delegate_signing_key

**Seals**

- generation_secret to an unprovisioned member's current PersonaKemCredential

**Writes**

- repair CapabilityGrant

**Source:** `tools/network/storagekit/distribution.py:provision_missing` (module-op)

**Crib:** §15

Built as a library function, not wired: no production caller until admission calls it (auto-r2lpw.6, crib §15: grant issuance fused into the admission countersignature, observation as repair).

<a id="workflow-vault-create_class"></a>
## vault.create_class

**Status:** built

**Authority:** personal_root_seed

**Preconditions**

- A member class without the root-anchor wrap is refused at creation and again at the store (put_class, put_root_class_once).

**Mints**

- class_key

**Seals**

- class_key to factor recipients and to root_anchor_seed

**Writes**

- PolicyClassRecord generation

**Source:** `tools/vault/policy_class.py:create_class` (module-op)

**Crib:** §18

<a id="workflow-vault-cycle_secured_layer"></a>
## vault.cycle_secured_layer

**Status:** designed

**Authority:** persona_signing_key

**Preconditions**

- The author is a current audience member at the frontier the new generation cites.
- Its wraps are exactly the audience's remaining members with a published org_persona_class_recipient at that frontier.

**Mints**

- class_key

**Seals**

- class_key to the remaining audience members' org_persona_class_recipient

**Writes**

- new secured-layer generation record of the audience; applies at the next write
- existing sealed material untouched

**Source:** `tools/vault/policy_class.py:revoke_factor` (module-op)

**Crib:** §16, §18

revoke_factor semantics after an audience contraction (ledger revoke or group.remove). Run inside the member-removal ceremony for every audience the remover belongs to (auto-r2lpw.18); other audiences show cycle pending until their next unlocking member. Future-only: the removed member keeps every revision sealed before; resealing yields a revision they cannot open (graph://52d41773-fb9 §5.6).

<a id="workflow-vault-delete_orphan"></a>
## vault.delete_orphan

**Status:** designed

**Authority:** persona_signing_key

**Preconditions**

- The secret group is orphaned - its group fold intersected with the roster yields no current organization member - computed from the group fold and roster at the cited frontier, so every replica agrees.
- The signer holds the ledger role owner (the signer need not be a group member).

**Writes**

- deletion of the orphaned secret group's secrets

**Source:** `tools/network/storagekit/groups.py:group_member_keys` (module-op)

**Crib:** §16, §18

Refused while the group is not orphaned. The member-removal flow warns before a removal would orphan a group (graph://52d41773-fb9 §5.7).

<a id="workflow-vault-extend_secured_layer"></a>
## vault.extend_secured_layer

**Status:** designed

**Authority:** persona_signing_key, org_persona_class_recipient

**Preconditions**

- The author is a current audience member whose root unlock opens the class keys.
- The newcomer is a current audience member with a published org_persona_class_recipient; the added wraps are accepted under the same audience check as a generation.

**Seals**

- class_key of every secured-layer generation of the audience to the newcomer's org_persona_class_recipient

**Writes**

- the newcomer's wraps in every secured-layer generation of the audience

**Source:** `tools/vault/policy_class.py:extend_class` (module-op)

**Crib:** §16, §18

Full history in the secured layer. Runs inside the approver's admission ceremony (organization audience) or the admin's group-add unlock for every audience the approver belongs to that now includes the newcomer; otherwise at the next unlock of any audience member. A member who rotates their PersonaKemCredential re-wraps themselves the same way (graph://52d41773-fb9 §5.5, §7.2 flows 5 and 7).

<a id="workflow-vault-mint_secured_layer"></a>
## vault.mint_secured_layer

**Status:** designed

**Authority:** persona_signing_key

**Preconditions**

- The author is a current member of the audience (the organization or a secret group) at the ledger frontier the generation cites.
- Its wraps are exactly the audience's members with a published org_persona_class_recipient at that frontier, each wrap's public key equal to that member's published recipient; no personal-root anchor wrap.

**Mints**

- class_key

**Seals**

- class_key to each audience member's org_persona_class_recipient

**Writes**

- first secured-layer generation record of the audience (class_id = the audience
- cited frontier
- sealing_public_key
- wraps)

**Source:** `tools/vault/policy_class.py:_mint_generation` (module-op)

**Crib:** §7, §18

The secured layer has no membership or authority of its own; the audience fold is the authority, and there is no predecessor chain. Checked at the write API and at fleet-sync ingest (auto-189ri, graph://52d41773-fb9 §5.2, §5.7, §7.1).

<a id="workflow-vault-revoke_class_factor"></a>
## vault.revoke_class_factor

**Status:** built

**Authority:** personal_root_seed

**Preconditions**

- The root-anchor wrap cannot be dropped.

**Mints**

- class_key

**Seals**

- class_key to surviving factors and to root_anchor_seed

**Writes**

- next PolicyClassRecord generation; applies at next write
- existing sealed material untouched

**Source:** `tools/vault/policy_class.py:revoke_factor` (module-op)

**Crib:** §3, §18
