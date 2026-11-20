#!/usr/bin/env python3
"""Self-validating Tamarin harness for the storagekit re-key models.

Contract (mirrors tools/dashboard/TLA/run_tlc.py's green/calibration
discipline): the green theory must fully verify AND the calibration
theory — the same protocol with the frontier marker deleted — must
falsify exclusion_forward by finding the F-001 attack trace. A harness
where the calibration passes is broken and exits nonzero exactly like a
failed proof.

Usage:
    python3 run_tamarin.py            # run both, enforce expectations
    python3 run_tamarin.py --trace    # also dump the calibration attack

Requires tamarin-prover and maude on PATH (override with TAMARIN_BIN /
add maude's dir to PATH). Install: see MODEL.md.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent

# theory file -> {lemma: expected result}
EXPECTATIONS = {
    "VaultRekeyMarker.spthy": {
        "executable_end_to_end": "verified",
        "exclusion_forward": "verified",
        "root_secret": "verified",
        "old_generation_stays_readable": "verified",
    },
    "VaultRekeyF001.spthy": {
        "executable_end_to_end": "verified",
        "exclusion_forward": "falsified",
        "root_secret": "verified",
        "old_generation_stays_readable": "verified",
    },
    "VaultFleetDist.spthy": {
        "executable_end_to_end": "verified",
        "machine_key_yields_nothing_undistributed": "verified",
        "kicked_machine_excluded": "verified",
        "persona_kem_snapshot_total": "verified",
        "root_secret": "verified",
        "machine_key_reach_via_distribution": "verified",
    },
    "VaultFleetDistNoGuard.spthy": {
        "executable_end_to_end": "verified",
        "machine_key_yields_nothing_undistributed": "verified",
        "kicked_machine_excluded": "falsified",
        "persona_kem_snapshot_total": "verified",
        "root_secret": "verified",
        "machine_key_reach_via_distribution": "verified",
    },
    "VaultOpenStore.spthy": {
        "executable": "verified",
        "root_secret_open_store": "verified",
        "no_key_to_forged_pk": "verified",
        "unlock_only_yields_no_root": "verified",
        "session_only_for_enrolled_factor": "verified",
    },
    "VaultOpenStoreNoArmorVerify.spthy": {
        "executable": "verified",
        "root_secret_open_store": "verified",
        "no_key_to_forged_pk": "verified",
        "unlock_only_yields_no_root": "verified",
        "session_only_for_enrolled_factor": "falsified",
    },
    "VaultOpenStoreNoTierVerify.spthy": {
        "executable": "verified",
        "root_secret_open_store": "verified",
        "no_key_to_forged_pk": "falsified",
        "unlock_only_yields_no_root": "verified",
        "session_only_for_enrolled_factor": "verified",
    },
    "VaultRecoveryRace.spthy": {
        "executable": "verified",
        "thief_self_rekey_possible": "verified",
        "recovery_key_secret": "verified",
        "recovery_beats_thief": "verified",
    },
    "VaultRecoveryRaceNoRevoke.spthy": {
        "executable": "verified",
        "thief_self_rekey_possible": "verified",
        "recovery_key_secret": "verified",
        "recovery_beats_thief": "falsified",
    },
    "VaultConcurrentRekey.spthy": {
        "executable": "verified",
        "concurrent_grant_secret": "verified",
        "loser_converges": "verified",
        "either_can_win": "verified",
        "b_can_win": "verified",
    },
    "VaultConcurrentRekeyNoConverge.spthy": {
        "executable": "verified",
        "concurrent_grant_secret": "verified",
        "loser_converges": "falsified",
        "either_can_win": "verified",
        "b_can_win": "verified",
    },
    "VaultRecoverySuccession.spthy": {
        "executable": "verified",
        "veto_possible": "verified",
        "window_cannot_be_fast_forwarded": "verified",
        "cancellation_blocks_completion": "verified",
        "veto_blocks_completion": "verified",
        "completion_implies_witnessed_declaration": "verified",
    },
    "VaultRecoverySuccessionNoCancel.spthy": {
        "executable": "verified",
        "veto_possible": "verified",
        "window_cannot_be_fast_forwarded": "verified",
        "cancellation_blocks_completion": "falsified",
        "veto_blocks_completion": "verified",
        "completion_implies_witnessed_declaration": "verified",
    },
    "VaultFactorPolicy.spthy": {
        "executable": "verified",
        "password_and_passkey1_release_root": "verified",
        "password_and_passkey2_release_root": "verified",
        "password_alone_no_root": "verified",
        "passkey1_alone_no_root": "verified",
        "passkey2_alone_no_root": "verified",
        "passkeys_both_no_root": "verified",
        "unlock_only_no_root": "verified",
    },
    "VaultFactorPolicyNoSplit.spthy": {
        "executable": "verified",
        "password_and_passkey1_release_root": "verified",
        "password_and_passkey2_release_root": "verified",
        "password_alone_no_root": "falsified",
        "passkey1_alone_no_root": "verified",
        "passkey2_alone_no_root": "verified",
        "passkeys_both_no_root": "verified",
        "unlock_only_no_root": "verified",
    },
    "VaultPolicyClass.spthy": {
        "executable": "verified",
        "revoked_factor_excluded_forward": "verified",
        "revoked_factor_keeps_old": "verified",
        "root_reaches_every_generation": "verified",
    },
    "VaultPolicyClassNoReseal.spthy": {
        "executable": "verified",
        "revoked_factor_excluded_forward": "falsified",
        "revoked_factor_keeps_old": "verified",
        "root_reaches_every_generation": "verified",
    },
    "VaultPolicyClassNoAnchor.spthy": {
        "executable": "verified",
        "revoked_factor_excluded_forward": "verified",
        "revoked_factor_keeps_old": "verified",
        "root_reaches_every_generation": "falsified",
    },
    "VaultOrgPolicyClass.spthy": {
        "member_root_reaches_every_generation": "verified",
        "excluded_member_forward": "verified",
        "excluded_member_keeps_old": "verified",
        "late_joiner_history_full": "verified",
        "subset_non_member_excluded": "verified",
    },
    "VaultOrgPolicyClassNoMemberWrap.spthy": {
        "member_root_reaches_every_generation": "falsified",
        "excluded_member_forward": "verified",
        "excluded_member_keeps_old": "verified",
        "late_joiner_history_full": "verified",
        "subset_non_member_excluded": "verified",
    },
    "VaultOrgPolicyClassNoReseal.spthy": {
        "member_root_reaches_every_generation": "verified",
        "excluded_member_forward": "falsified",
        "excluded_member_keeps_old": "verified",
        "late_joiner_history_full": "verified",
        "subset_non_member_excluded": "verified",
    },
    "VaultOrgPolicyClassNoHistory.spthy": {
        "member_root_reaches_every_generation": "verified",
        "excluded_member_forward": "verified",
        "excluded_member_keeps_old": "verified",
        "late_joiner_history_full": "falsified",
        "subset_non_member_excluded": "verified",
    },
    "VaultOrgPolicyClassNoSubset.spthy": {
        "member_root_reaches_every_generation": "verified",
        "excluded_member_forward": "verified",
        "excluded_member_keeps_old": "verified",
        "late_joiner_history_full": "verified",
        "subset_non_member_excluded": "falsified",
    },
    "VaultRootRotation.spthy": {
        "owner_rotates_away_from_stolen_root": "verified",
        "thief_cannot_rotate": "verified",
        "code_finder_cannot_rotate": "verified",
        "both_secrets_suffice": "verified",
        "recovery_pk_is_declared": "verified",
    },
    "VaultRootRotationNoCosign.spthy": {
        "owner_rotates_away_from_stolen_root": "verified",
        "thief_cannot_rotate": "falsified",
        "code_finder_cannot_rotate": "verified",
        "both_secrets_suffice": "verified",
        "recovery_pk_is_declared": "verified",
    },
    "VaultRootRotationNoDeclaredPk.spthy": {
        "owner_rotates_away_from_stolen_root": "verified",
        "thief_cannot_rotate": "falsified",
        "code_finder_cannot_rotate": "verified",
        "both_secrets_suffice": "verified",
        "recovery_pk_is_declared": "verified",
    },
    "VaultDelegateChain.spthy": {
        "executable": "verified",
        "write_resolves_to_current_member": "verified",
        "delegate_scopes_only": "verified",
        "write_requires_live_delegate": "verified",
        "stolen_delegate_write_witness": "verified",
        "revocation_and_expiry_possible": "verified",
    },
    "VaultDelegateChainNoResolve.spthy": {
        "executable": "verified",
        "write_resolves_to_current_member": "falsified",
        "delegate_scopes_only": "verified",
        "write_requires_live_delegate": "verified",
        "stolen_delegate_write_witness": "verified",
        "revocation_and_expiry_possible": "verified",
    },
    "DelegateCheckpoint.spthy": {
        "executable": "verified",
        "checkpoint_unforgeable": "verified",
        "checkpoint_attributable": "verified",
        "no_attribution_without_grant": "verified",
        "signer_in_previous_checkpointers": "verified",
        "stolen_delegate_witness": "verified",
        "compromised_checkpointer_witness": "verified",
    },
    "DelegateCheckpointNoPoP.spthy": {
        "executable": "verified",
        "checkpoint_unforgeable": "verified",
        "checkpoint_attributable": "falsified",
        "no_attribution_without_grant": "verified",
        "signer_in_previous_checkpointers": "verified",
        "stolen_delegate_witness": "verified",
        "compromised_checkpointer_witness": "verified",
    },
    # Model 18 (auto-yhsbs.8): a member holding only non-content-granting
    # roles (a host) never obtains the vault key; the calibration
    # provisions for any held role (version one) and must lose all four.
    "VaultContentGrantingRole.spthy": {
        "executable": "verified",
        "non_granting_member_never_obtains_vault_key": "verified",
        "non_granting_member_reads_no_content": "verified",
        "non_granting_member_never_provisioned": "verified",
        "non_granting_member_opens_nothing": "verified",
        "one_granting_role_suffices": "verified",
    },
    "VaultContentGrantingRoleNoWithhold.spthy": {
        "executable": "verified",
        "non_granting_member_never_obtains_vault_key": "falsified",
        "non_granting_member_reads_no_content": "falsified",
        "non_granting_member_never_provisioned": "falsified",
        "non_granting_member_opens_nothing": "falsified",
        "one_granting_role_suffices": "verified",
    },
    "VaultD006Window.spthy": {
        "executable_halt": "verified",
        "executable_continue": "verified",
        "halt_window_confidential": "verified",
        "continue_window_reaches_removed": "verified",
        "post_rekey_excluded": "verified",
        "removed_machine_keeps_prior": "verified",
    },
    "VaultD006WindowNoHaltGate.spthy": {
        "executable_halt": "verified",
        "executable_continue": "verified",
        "halt_window_confidential": "falsified",
        "continue_window_reaches_removed": "verified",
        "post_rekey_excluded": "verified",
        "removed_machine_keeps_prior": "verified",
    },
    "VaultWitnessAccountability.spthy": {
        "executable": "verified",
        "fraud_story_executable": "verified",
        "poll_yields_alert_or_fraud_proof": "verified",
        "honest_window_cannot_be_fast_forwarded": "verified",
        "honest_cancellation_blocks_completion": "verified",
        "honest_veto_blocks_completion": "verified",
        "honest_completion_implies_witnessed_declaration": "verified",
        "cancel_possible": "verified",
        "veto_possible": "verified",
    },
    # fraud_story_executable is deliberately absent below: its subject IS the
    # deleted position binding (see the theory header and MODEL.md model 12).
    "VaultWitnessAccountabilityNoChainBind.spthy": {
        "executable": "verified",
        "poll_yields_alert_or_fraud_proof": "falsified",
        "honest_window_cannot_be_fast_forwarded": "verified",
        "honest_cancellation_blocks_completion": "verified",
        "honest_veto_blocks_completion": "verified",
        "honest_completion_implies_witnessed_declaration": "verified",
        "cancel_possible": "verified",
        "veto_possible": "verified",
    },
    "VaultRekeyMarkerChain.spthy": {
        "root_secret": "verified",
        "key_only_via_removal": "verified",
        "executable_chain": "verified",
        "exclusion_through_chain": "verified",
        "later_removal_reads_earlier_grant": "verified",
    },
    "VaultRekeyMarkerChainOneHop.spthy": {
        "root_secret": "verified",
        "key_only_via_removal": "verified",
        "executable_chain": "verified",
        "exclusion_through_chain": "falsified",
        "later_removal_reads_earlier_grant": "verified",
    },
    "VaultPrivateGroupEpoch.spthy": {
        "open_sources": "verified",
        "executable": "verified",
        "removed_member_no_post_removal_epoch_key": "verified",
        "non_member_no_epoch_key": "verified",
        "forged_epoch_never_written_under": "verified",
        "non_member_no_content": "verified",
        "removed_member_keeps_old": "verified",
        "stale_frontier_writer_reaches_removed": "verified",
    },
    # Model 15 calibrations prove only the lemmas listed (PROVE_LISTED_ONLY).
    # A [reuse] lemma is assumed by every later lemma whether or not it holds,
    # so once a calibration falsifies non_member_no_epoch_key or
    # forged_epoch_never_written_under, a later "verified" leans on a false
    # assumption and proves nothing. Each calibration therefore lists only the
    # lemmas its mutation must falsify: a falsification is a concrete trace,
    # and a "verified" here would stay green with the mutation reverted.
    "VaultPrivateGroupEpochNoFrontierMatch.spthy": {
        "forged_epoch_never_written_under": "falsified",
    },
    "VaultPrivateGroupEpochNoSignerAuthority.spthy": {
        "forged_epoch_never_written_under": "falsified",
    },
    "VaultPrivateGroupEpochBridgeForward.spthy": {
        "removed_member_no_post_removal_epoch_key": "falsified",
        "non_member_no_epoch_key": "falsified",
    },
    "VaultPrivateGroupEpochGrantToOrg.spthy": {
        "removed_member_no_post_removal_epoch_key": "falsified",
        "non_member_no_epoch_key": "falsified",
        "non_member_no_content": "falsified",
    },
    # Model 16 (pool-row deletion). roster_key_one_way, the only [reuse]
    # lemma, verifies in every calibration, so each runs in full.
    "VaultPrivateRowDeletion.spthy": {
        "executable": "verified",
        "executable_group_delete": "verified",
        "roster_key_one_way": "verified",
        "leaks_fire_without_roster_key": "verified",
        "deletion_authentic": "verified",
        "removed_member_cannot_delete_forward": "verified",
        "removal_record_survives_removed": "verified",
        "removed_member_deletes_old": "verified",
    },
    "VaultPrivateRowDeletionNoVerify.spthy": {
        "executable": "verified",
        "executable_group_delete": "verified",
        "roster_key_one_way": "verified",
        "leaks_fire_without_roster_key": "verified",
        "deletion_authentic": "falsified",
        "removed_member_cannot_delete_forward": "falsified",
        "removal_record_survives_removed": "falsified",
        "removed_member_deletes_old": "verified",
    },
    # The deletion root is no longer droot(R_e), so the guard's
    # K(droot(R_e)) has no trace: "falsified" there is the absent leak,
    # not an attack.
    "VaultPrivateRowDeletionGroupSecret.spthy": {
        "executable": "verified",
        "executable_group_delete": "verified",
        "roster_key_one_way": "verified",
        "leaks_fire_without_roster_key": "falsified",
        "deletion_authentic": "falsified",
        "removed_member_cannot_delete_forward": "falsified",
        "removal_record_survives_removed": "falsified",
        "removed_member_deletes_old": "verified",
    },
    "VaultPrivateRowDeletionNoSalt.spthy": {
        "executable": "verified",
        "executable_group_delete": "verified",
        "roster_key_one_way": "verified",
        "leaks_fire_without_roster_key": "verified",
        "deletion_authentic": "falsified",
        "removed_member_cannot_delete_forward": "falsified",
        "removal_record_survives_removed": "falsified",
        "removed_member_deletes_old": "verified",
    },
    # Model 17 (removal rewrites the group). roster_key_one_way, the only
    # [reuse] lemma, verifies in both calibrations, so each runs in full.
    "VaultPrivateGroupRewrite.spthy": {
        "roster_key_one_way": "verified",
        "executable_rewrite": "verified",
        "rewritten_rows_beyond_removed": "verified",
        "delete_after_copy": "verified",
        "copy_is_same_content": "verified",
        "removed_member_keeps_old_content": "verified",
        "removed_member_deletes_stale_copy_only": "verified",
    },
    # No rewrite: no copy exists, so the exists-trace lemmas about a copy
    # have no trace ("falsified - no trace found"), not an attack.
    "VaultPrivateGroupRewriteNoRewrite.spthy": {
        "roster_key_one_way": "verified",
        "executable_rewrite": "falsified",
        "rewritten_rows_beyond_removed": "falsified",
        "delete_after_copy": "verified",
        "copy_is_same_content": "verified",
        "removed_member_keeps_old_content": "falsified",
        "removed_member_deletes_stale_copy_only": "falsified",
    },
    "VaultPrivateGroupRewriteOldLock.spthy": {
        "roster_key_one_way": "verified",
        "executable_rewrite": "verified",
        "rewritten_rows_beyond_removed": "falsified",
        "delete_after_copy": "verified",
        "copy_is_same_content": "verified",
        "removed_member_keeps_old_content": "verified",
        "removed_member_deletes_stale_copy_only": "verified",
    },
    # Model 17 with the organization revoke as the trigger (OQ3 = (b)).
    "VaultPrivateGroupRewriteOrgRevoke.spthy": {
        "roster_key_one_way": "verified",
        "executable_rewrite": "verified",
        "rewritten_rows_beyond_removed": "verified",
        "delete_after_copy": "verified",
        "copy_is_same_content": "verified",
        "removed_member_keeps_old_content": "verified",
        "removed_member_deletes_stale_copy_only": "verified",
    },
    "VaultPrivateGroupRewriteOrgRevokeNoRewrite.spthy": {
        "roster_key_one_way": "verified",
        "executable_rewrite": "falsified",
        "rewritten_rows_beyond_removed": "falsified",
        "delete_after_copy": "verified",
        "copy_is_same_content": "verified",
        "removed_member_keeps_old_content": "falsified",
        "removed_member_deletes_stale_copy_only": "falsified",
    },
}

# Theories run with one --prove=<lemma> per expected lemma instead of a bare
# --prove (see the model 15 calibration comment above).
PROVE_LISTED_ONLY = {
    "VaultPrivateGroupEpochNoFrontierMatch.spthy",
    "VaultPrivateGroupEpochNoSignerAuthority.spthy",
    "VaultPrivateGroupEpochBridgeForward.spthy",
    "VaultPrivateGroupEpochGrantToOrg.spthy",
}

SUMMARY_RE = re.compile(
    r"^\s{2}(\w+) \((?:all-traces|exists-trace)\): (verified|falsified)", re.M
)

# Observational-equivalence theories (privacy pairs, bead auto-u8pcx).
# Run with --diff; the summary line has a different shape, parsed by
# DIFF_SUMMARY_RE. The single pseudo-lemma is Observational_equivalence.
DIFF_EXPECTATIONS = {
    "RecoveryUnlink.spthy": {"Observational_equivalence": "verified"},
    "RecoveryUnlinkNoContext.spthy": {"Observational_equivalence": "falsified"},
    "VaultDeniability.spthy": {"Observational_equivalence": "verified"},
    "VaultDeniabilityPlainAddr.spthy": {"Observational_equivalence": "falsified"},
    "VaultPrivateRowDeletionUnlink.spthy": {"Observational_equivalence": "verified"},
    "VaultPrivateRowDeletionUnlinkNoSalt.spthy": {"Observational_equivalence": "falsified"},
}

DIFF_SUMMARY_RE = re.compile(
    r"^\s{2}DiffLemma:\s+(\w+) : (verified|falsified)", re.M
)


def run_theory(
    path: Path, extra: list[str] | None = None, summary_re: re.Pattern = None,
    prove: list[str] | None = None,
) -> tuple[dict, str]:
    bin_ = os.environ.get("TAMARIN_BIN", "tamarin-prover")
    env = dict(os.environ)
    # tamarin's GHC runtime needs a UTF-8 locale to read the .spthy files
    env.setdefault("LC_ALL", "C.UTF-8")
    env.setdefault("LANG", "C.UTF-8")
    proc = subprocess.run(
        [bin_, *(prove or ["--prove"]), *(extra or []), str(path)],
        capture_output=True,
        text=True,
        env=env,
        timeout=600,
    )
    out = proc.stdout + proc.stderr
    pattern = summary_re or SUMMARY_RE
    results = {m.group(1): m.group(2) for m in pattern.finditer(out)}
    if not results:
        print(out[-4000:])
        raise SystemExit(f"{path.name}: no lemma summary parsed (see output above)")
    return results, out


def main() -> int:
    show_trace = "--trace" in sys.argv
    failures = []
    tables = [
        (EXPECTATIONS, [], SUMMARY_RE),
        (DIFF_EXPECTATIONS, ["--diff"], DIFF_SUMMARY_RE),
    ]
    for table, extra, pattern in tables:
      for fname, expected in table.items():
        prove = ([f"--prove={lemma}" for lemma in expected]
                 if fname in PROVE_LISTED_ONLY else None)
        started = time.monotonic()
        results, out = run_theory(HERE / fname, extra, pattern, prove)
        print(f"  {fname} ({time.monotonic() - started:.1f} s wall)")
        for lemma, want in expected.items():
            got = results.get(lemma, "MISSING")
            ok = got == want
            mark = "ok " if ok else "FAIL"
            print(f"  [{mark}] {fname:26s} {lemma:32s} want={want:9s} got={got}")
            if not ok:
                failures.append((fname, lemma, want, got))
        if show_trace and fname == "VaultRekeyF001.spthy":
            # the derivation section of the falsified lemma is the F-001 trace
            idx = out.find("exclusion_forward")
            print(out[idx : idx + 3000])
    if failures:
        print(f"\nHARNESS FAILED: {len(failures)} expectation(s) violated.")
        if any(want == "falsified" and got == "verified" for _, _, want, got in failures):
            print(
                "NOTE: a calibration lemma VERIFIED where an attack was expected — the\n"
                "model has lost the defended behaviour and the green proof is not\n"
                "trustworthy. Fix the model, do not celebrate."
            )
        return 1
    n = sum(len(v) for v in EXPECTATIONS.values()) + sum(
        len(v) for v in DIFF_EXPECTATIONS.values()
    )
    n_theories = len(EXPECTATIONS) + len(DIFF_EXPECTATIONS)
    print(
        f"\nAll {n} expectations hold across {n_theories} theories: "
        "every green theory proves, every calibration falsifies its headline lemma."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
