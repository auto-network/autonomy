# Proof coverage — generated from registry.yaml by gen.py; do not edit.

One row per key and per mutation: the recorded model references,
or GAP where no reference is recorded. Gap rows feed the modeling queue on tracker note
8277c76c-ad1.

References locate evidence under a model's assumptions; this generator does not run proofs.
A GAP is a missing reference, not a demonstrated vulnerability. Counts are inventory
counts, not a percentage of system security proved. See [MODEL.md](../../storagekit/tamarin/MODEL.md).

| entry | kind | proofs |
|---|---|---|
| agent_delegate_signing_key | key | VaultDelegateChain: write_resolves_to_current_member<br>VaultDelegateChain: delegate_scopes_only<br>VaultDelegateChain: write_requires_live_delegate |
| browser_session_key | key | **GAP** |
| class_key | key | VaultPolicyClass: revoked_factor_excluded_forward<br>VaultPolicyClass: revoked_factor_keeps_old<br>VaultOrgPolicyClass: excluded_member_forward<br>VaultOrgPolicyClass: excluded_member_keeps_old<br>VaultOrgPolicyClass: subset_non_member_excluded |
| delegate_audited_recipient | key | **GAP** |
| factor_access_signing_key | key | **GAP** |
| factor_recipient | key | **GAP** |
| factor_seed | key | VaultFactorPolicy: password_alone_no_root<br>VaultFactorPolicy: passkeys_both_no_root<br>VaultFactorPolicy: unlock_only_no_root |
| fleet_operating_signing_key | key | **GAP** |
| fleet_process_signing_key | key | **GAP** |
| generation_secret | key | VaultRekeyMarker: exclusion_forward<br>VaultConcurrentRekey: concurrent_grant_secret |
| host_persona_signing_key | key | **GAP** |
| host_seed | key | **GAP** |
| host_serving_signing_key | key | **GAP** |
| k_index_k_meta | key | **GAP** |
| link_channel_signing_key | key | **GAP** |
| member_recovery_key | key | VaultRecoveryRace: recovery_key_secret<br>VaultRecoveryRace: recovery_beats_thief<br>RecoveryUnlink: Observational_equivalence |
| object_cek | key | **GAP** |
| object_wrap_key | key | **GAP** |
| org_persona_class_anchor_seed | key | VaultOrgPolicyClass: member_root_reaches_every_generation |
| org_persona_class_recipient | key | VaultOrgPolicyClass: member_root_reaches_every_generation<br>VaultOrgPolicyClass: subset_non_member_excluded |
| org_recovery_signing_key | key | **GAP** |
| org_root_signing_key | key | **GAP** |
| pepper | key | VaultDeniability: Observational_equivalence |
| per_credential_wrapping_key | key | VaultOpenStore: no_key_to_forged_pk |
| per_machine_key | key | VaultFleetDist: machine_key_yields_nothing_undistributed<br>VaultFleetDist: kicked_machine_excluded |
| persona_kem_private | key | VaultFleetDist: persona_kem_snapshot_total<br>VaultRekeyMarker: exclusion_forward<br>VaultRekeyMarkerChain: exclusion_through_chain<br>VaultD006Window: post_rekey_excluded |
| persona_personal_signing_key | key | **GAP** |
| persona_signing_key | key | **GAP** |
| personal_root_seed | key | VaultOpenStore: root_secret_open_store<br>VaultRekeyMarker: root_secret<br>VaultFactorPolicy: password_and_passkey1_release_root<br>VaultRootRotation: owner_rotates_away_from_stolen_root |
| pool_row_deletion_seed | key | VaultPrivateRowDeletion: deletion_authentic<br>VaultPrivateRowDeletionNoSalt: deletion_authentic |
| pool_row_deletion_signing_key | key | VaultPrivateRowDeletion: deletion_authentic<br>VaultPrivateRowDeletion: removal_record_survives_removed<br>VaultPrivateRowDeletionNoVerify: deletion_authentic<br>VaultPrivateRowDeletionUnlink: Observational_equivalence |
| private_delete_root | key | VaultPrivateRowDeletion: roster_key_one_way<br>VaultPrivateRowDeletion: removed_member_cannot_delete_forward<br>VaultPrivateRowDeletionGroupSecret: removed_member_cannot_delete_forward |
| private_group_roster_key | key | VaultPrivateGroupEpoch: removed_member_no_post_removal_epoch_key<br>VaultPrivateGroupEpoch: non_member_no_epoch_key<br>VaultPrivateRowDeletion: roster_key_one_way |
| recovery_code | key | **GAP** |
| recovery_signing_key | key | VaultRootRotation: thief_cannot_rotate<br>VaultRootRotation: code_finder_cannot_rotate |
| recovery_slot_recipient | key | **GAP** |
| root_anchor_seed | key | VaultPolicyClass: root_reaches_every_generation |
| sealed_index | key | VaultDeniability: Observational_equivalence |
| serving_delegate_key | key | **GAP** |
| serving_machine_signing_key | key | **GAP** |
| vault_factor_recipient | key | **GAP** |
| approval.link_publish | mutation | **GAP** |
| armor.enroll_factor | mutation | **GAP** |
| armor.replace_recovery_slot | mutation | **GAP** |
| armor.revoke_factor | mutation | **GAP** |
| armor.set_recovery | mutation | **GAP** |
| ceremony.admission_event | mutation | OrgAdmissionEvent: ApproverCannotForgeClaim<br>OrgAdmissionEvent: NoDoubleAdmission<br>OrgAdmissionEvent: AdmissionRespectsRemoval<br>OrgAdmissionEvent: AdmissionHasThreshold<br>OrgAdmissionEvent: ApprovalPublishesCheckpoint<br>OrgAdmission: ApprovedIsAdmitted |
| ceremony.checkpoint_publish | mutation | OrgAdmission: EveryAdmittedMemberPulls |
| ceremony.checkpoint_seed | mutation | **GAP** |
| ceremony.claim_approval | mutation | **GAP** |
| ceremony.fleet_runtime_mint | mutation | **GAP** |
| ceremony.member_claim_mint | mutation | **GAP** |
| ceremony.org_found | mutation | **GAP** |
| ceremony.org_found_prepare | mutation | **GAP** |
| ceremony.org_invite_mint | mutation | **GAP** |
| ceremony.organization_grant_recovery | mutation | **GAP** |
| ceremony.organization_storage_delegate | mutation | DelegateCheckpoint: checkpoint_attributable<br>DelegateCheckpoint: no_attribution_without_grant |
| ceremony.personal_identity_create | mutation | **GAP** |
| ceremony.personal_serve_cert_mint | mutation | **GAP** |
| ceremony.recovery_policy_change | mutation | **GAP** |
| ceremony.registration | mutation | **GAP** |
| ceremony.serve_cert_mint | mutation | **GAP** |
| ceremony.vault_master_read | mutation | **GAP** |
| delegate.checkpoint_publish | mutation | OrgAdmission: EveryAdmittedMemberPulls<br>DelegateCheckpoint: checkpoint_unforgeable<br>DelegateCheckpoint: checkpoint_attributable<br>DelegateCheckpoint: signer_in_previous_checkpointers |
| fleet.distribute_kem | mutation | VaultFleetDist: machine_key_yields_nothing_undistributed |
| fleet.enroll | mutation | **GAP** |
| fleet.kick | mutation | VaultFleetDist: kicked_machine_excluded<br>VaultD006Window: halt_window_confidential |
| fold.checkpoint | mutation | **GAP** |
| fold.delegate | mutation | VaultDelegateChain: delegate_scopes_only |
| fold.genesis | mutation | **GAP** |
| fold.invite | mutation | **GAP** |
| fold.key_epoch | mutation | **GAP** |
| fold.key_rotate | mutation | **GAP** |
| fold.member_admission | mutation | **GAP** |
| fold.member_claim | mutation | **GAP** |
| fold.member_credential | mutation | **GAP** |
| fold.member_rekey | mutation | VaultRecoveryRace: recovery_beats_thief<br>VaultRecoveryRace: recovery_key_secret |
| fold.revoke | mutation | VaultDelegateChain: write_requires_live_delegate<br>VaultPrivateGroupRewriteOrgRevoke: rewritten_rows_beyond_removed |
| fold.role_define | mutation | **GAP** |
| fold.role_grant | mutation | **GAP** |
| fold.role_revoke | mutation | **GAP** |
| group.add | mutation | **GAP** |
| group.charter | mutation | **GAP** |
| group.content | mutation | **GAP** |
| group.delete | mutation | VaultPrivateRowDeletion: executable_group_delete |
| group.delete_row | mutation | VaultPrivateRowDeletion: deletion_authentic<br>VaultPrivateRowDeletion: removed_member_cannot_delete_forward<br>VaultPrivateRowDeletion: removal_record_survives_removed<br>VaultPrivateRowDeletion: executable<br>PrivateSlotSync: NoResurrection<br>PrivateSlotSync: HonestDeletesOnlySuperseded<br>PrivateSlotSync: EveryMachineHoldsLive<br>PrivateSlotSync: Convergence |
| group.remove | mutation | **GAP** |
| group.rewrite | mutation | VaultPrivateGroupRewrite: rewritten_rows_beyond_removed<br>VaultPrivateGroupRewrite: executable_rewrite<br>VaultPrivateGroupRewriteNoRewrite: rewritten_rows_beyond_removed<br>VaultPrivateGroupRewriteOldLock: rewritten_rows_beyond_removed<br>VaultPrivateGroupRewriteOrgRevoke: rewritten_rows_beyond_removed<br>VaultPrivateGroupRewriteOrgRevokeNoRewrite: rewritten_rows_beyond_removed<br>PrivateSlotSync: OldRowsEventuallyGone |
| host.org_serving_mint | mutation | **GAP** |
| link.mint_channel_key | mutation | **GAP** |
| module.org_reachability_publish | mutation | **GAP** |
| passkey.enroll | mutation | VaultOpenStore: no_key_to_forged_pk |
| passkey.revoke | mutation | **GAP** |
| recovery.succession | mutation | VaultRecoverySuccession: window_cannot_be_fast_forwarded<br>VaultRecoverySuccession: cancellation_blocks_completion<br>VaultRecoverySuccession: veto_blocks_completion<br>VaultWitnessAccountability: poll_yields_alert_or_fraud_proof |
| rekey.frontier_marker | mutation | VaultRekeyMarker: exclusion_forward<br>VaultRekeyMarkerChain: exclusion_through_chain |
| root.rotation | mutation | VaultRootRotation: thief_cannot_rotate<br>VaultRootRotation: owner_rotates_away_from_stolen_root |
| route.checkpoint_adopt | mutation | OrgAdmission: EveryAdmittedMemberPulls<br>OrgAdmission: NoPullWithoutInclusion<br>OrgAdmission: AdoptedIsAuthentic |
| route.claim_admission | mutation | **GAP** |
| route.claim_submit_admit | mutation | **GAP** |
| route.claim_submit_stage | mutation | **GAP** |
| route.invite_resolve | mutation | **GAP** |
| route.join_bootstrap | mutation | **GAP** |
| route.join_context | mutation | **GAP** |
| route.join_install | mutation | OrgAdmission: EveryAdmittedMemberPulls<br>OrgAdmissionBundleBound: NotAboveRegistry |
| route.link_publish | mutation | **GAP** |
| route.org_shell_create | mutation | **GAP** |
| route.relay_connect | mutation | **GAP** |
| storage.advance_state | mutation | **GAP** |
| storage.issue_grant | mutation | VaultRekeyMarker: exclusion_forward |
| storage.issue_receipt | mutation | **GAP** |
| storage.mint_credential | mutation | VaultConcurrentRekey: concurrent_grant_secret |
| storage.provision_missing | mutation | **GAP** |
| vault.create_class | mutation | VaultPolicyClass: root_reaches_every_generation |
| vault.cycle_secured_layer | mutation | VaultOrgPolicyClass: excluded_member_forward<br>VaultOrgPolicyClass: excluded_member_keeps_old |
| vault.delete_orphan | mutation | **GAP** |
| vault.extend_secured_layer | mutation | VaultOrgPolicyClass: late_joiner_history_full |
| vault.mint_secured_layer | mutation | VaultOrgPolicyClass: member_root_reaches_every_generation<br>VaultOrgPolicyClass: subset_non_member_excluded |
| vault.revoke_class_factor | mutation | VaultPolicyClass: revoked_factor_excluded_forward<br>VaultPolicyClass: revoked_factor_keeps_old |

44 of 118 entries carry at least one model reference; 74 gaps.
