# Tamarin models — storagekit re-key (pilot)

Machine-checked symbolic verification (Dolev-Yao) of the §1d
disenrollment re-key from the vault + storage design of record
(crib sheet `graph://1e005d5c-c11`). First model of the formal-methods
track chosen 2026-08-28 (session auto-0827-232652): Tamarin was picked
over ProVerif/Verifpal because the design is *stateful* (KeyControlStore,
frontier markers, an append-only store) — multiset rewriting models that
natively — and because F-001 gives a known, hand-found bug to calibrate
against.

## Files

| file | role | expectation |
|---|---|---|
| `VaultRekeyMarker.spthy` | model 1 green: re-key **with** the frontier marker | all lemmas verified |
| `VaultRekeyF001.spthy` | model 1 calibration: identical, marker **deleted** | `exclusion_forward` falsified (the F-001 attack), rest verified |
| `VaultFleetDist.spthy` | model 2 green: fleet KEM distribution + §9 snapshot lemmas (bead auto-loxsf) | all lemmas verified |
| `VaultFleetDistNoGuard.spthy` | model 2 calibration: **kick guard deleted** from distribution | `kicked_machine_excluded` falsified, rest verified |
| `VaultOpenStore.spthy` | model 3 green: open-write-store adversary vs armor + Tier-2 (bead auto-djh2m) | all lemmas verified |
| `VaultOpenStoreNoArmorVerify.spthy` | model 3 calibration A: **envelope check deleted** | `session_only_for_enrolled_factor` falsified, rest verified |
| `VaultOpenStoreNoTierVerify.spthy` | model 3 calibration B: **enrollment-statement check deleted** | `no_key_to_forged_pk` falsified, rest verified |
| `VaultRecoveryRace.spthy` | model 4 green: member.rekey recovery race (bead auto-cpbkf) | all lemmas verified |
| `VaultRecoveryRaceNoRevoke.spthy` | model 4 calibration: **implicit revoke deleted** from the recovery rekey | `recovery_beats_thief` falsified, rest verified |
| `VaultConcurrentRekey.spthy` | model 5 green: §1e concurrent re-key convergence (bead auto-veal7) | all lemmas verified |
| `VaultConcurrentRekeyNoConverge.spthy` | model 5 calibration: **winner→loser seal deleted** | `loser_converges` falsified, rest verified |
| `VaultRecoverySuccession.spthy` | model 6 green: recovery-code succession witness window (bead auto-loov7) | all lemmas verified |
| `VaultRecoverySuccessionNoCancel.spthy` | model 6 calibration: **no-cancellation precondition deleted** | `cancellation_blocks_completion` falsified, rest verified |
| `VaultFactorPolicy.spthy` | model 7 green: root-factor-policy AND/OR share algebra (bead auto-5wpjm) | all lemmas verified |
| `VaultFactorPolicyNoSplit.spthy` | model 7 calibration: **AND node's fresh blind deleted** | `password_alone_no_root` falsified, rest verified |
| `VaultPolicyClass.spthy` | model 8 green: policy-class generation lifecycle (bead auto-ncokx) | all lemmas verified |
| `VaultPolicyClassNoReseal.spthy` | model 8 calibration A: **revocation reuses the old class_key** | `revoked_factor_excluded_forward` falsified, rest verified |
| `VaultPolicyClassNoAnchor.spthy` | model 8 calibration B: **anchor wrap deleted from the new generation** | `root_reaches_every_generation` falsified, rest verified |
| `VaultOrgPolicyClass.spthy` | model 14 green: organization policy classes (bead auto-r2lpw.4) | all lemmas verified |
| `VaultOrgPolicyClassNoMemberWrap.spthy` | model 14 calibration A: **a remaining member's wrap deleted from the exclusion generation** | `member_root_reaches_every_generation` falsified, rest verified |
| `VaultOrgPolicyClassNoReseal.spthy` | model 14 calibration B: **exclusion reuses the old class_key** | `excluded_member_forward` falsified, rest verified |
| `VaultOrgPolicyClassNoHistory.spthy` | model 14 calibration C: **FULL admission wraps only the current class_key** | `late_joiner_history_full` falsified, rest verified |
| `VaultOrgPolicyClassNoSubset.spthy` | model 14 calibration D: **class wrapped to every organization member** | `subset_non_member_excluded` falsified, rest verified |
| `VaultPrivateGroupEpoch.spthy` | model 15 green: private-group roster epochs (bead auto-pguoq) | all lemmas verified |
| `VaultPrivateGroupEpochNoFrontierMatch.spthy` | model 15 calibration A: **writer's frontier check deleted** | `forged_epoch_never_written_under` falsified |
| `VaultPrivateGroupEpochNoSignerAuthority.spthy` | model 15 calibration B: **signer authority at the cited heads deleted** | `forged_epoch_never_written_under` falsified |
| `VaultPrivateGroupEpochBridgeForward.spthy` | model 15 calibration C: **new key also sealed under the previous epoch** | `removed_member_no_post_removal_epoch_key` falsified |
| `VaultPrivateGroupEpochGrantToOrg.spthy` | model 15 calibration D: **grants to an org member outside the roster** | `non_member_no_content` falsified |
| `VaultPrivateRowDeletion.spthy` | model 16 green: authenticated pool-row deletion (operator's mechanism, 2026-11-03; design only) | all lemmas verified |
| `VaultPrivateRowDeletionNoVerify.spthy` | model 16 calibration A: **receiver's signature check deleted** | `deletion_authentic`, both forward lemmas falsified |
| `VaultPrivateRowDeletionGroupSecret.spthy` | model 16 calibration B: **deletion root from a non-rotating group secret** | `removed_member_cannot_delete_forward` (and `deletion_authentic`, `removal_record_survives_removed`) falsified |
| `VaultPrivateRowDeletionNoSalt.spthy` | model 16 calibration C: **sk_s derived without the row salt** | `deletion_authentic` (and both forward lemmas) falsified |
| `VaultPrivateRowDeletionUnlink.spthy` | model 16 privacy pair (diff mode): deletion locks of two rows do not reveal a shared epoch | equivalence verified |
| `VaultPrivateRowDeletionUnlinkNoSalt.spthy` | model 16 privacy calibration: **no salt** | equivalence falsified |
| `VaultPrivateGroupRewrite.spthy` | model 17 green: removal from a private group rewrites the group (operator ruling 2026-11-03; design only) | all lemmas verified |
| `VaultPrivateGroupRewriteNoRewrite.spthy` | model 17 calibration A: **removal writes only the new epoch; old rows stay live** | `rewritten_rows_beyond_removed` falsified |
| `VaultPrivateGroupRewriteOldLock.spthy` | model 17 calibration B: **rows re-sealed under the new key, locks from the old deletion root** | `rewritten_rows_beyond_removed` falsified |
| `VaultPrivateGroupRewriteOrgRevoke.spthy` | model 17, organization revoke as the trigger (OQ3 = (b), 2026-11-05) | all lemmas verified |
| `VaultPrivateGroupRewriteOrgRevokeNoRewrite.spthy` | its calibration: **an organization revoke rewrites nothing** | `rewritten_rows_beyond_removed` falsified |
| `VaultRootRotation.spthy` | model 9 green: personal-root rotation dual authority (bead auto-lythl) | all lemmas verified |
| `VaultRootRotationNoCosign.spthy` | model 9 calibration A: **recovery co-signature check deleted** | `thief_cannot_rotate` falsified, rest verified |
| `VaultRootRotationNoDeclaredPk.spthy` | model 9 calibration B: **recovery pk read from In() not the pinned declaration** | `thief_cannot_rotate` falsified, rest verified |
| `VaultDelegateChain.spthy` | model 10 green: delegate-chain resolution at use (bead auto-9ldpx) | all lemmas verified |
| `VaultDelegateChainNoResolve.spthy` | model 10 calibration: **roster resolution deleted from acceptance** | `write_resolves_to_current_member` falsified, rest verified |
| `VaultD006Window.spthy` | model 11 green: D-006 halt/continue window (bead auto-rjonx) | all lemmas verified |
| `VaultD006WindowNoHaltGate.spthy` | model 11 calibration: **HALT gate deleted from the window grant** | `halt_window_confidential` falsified, rest verified |
| `VaultWitnessAccountability.spthy` | model 12 green: witness split-view accountability (bead auto-fogkg) | all lemmas verified |
| `VaultWitnessAccountabilityNoChainBind.spthy` | model 12 calibration: **position binding deleted from served views** | `poll_yields_alert_or_fraud_proof` falsified, rest verified |
| `VaultRekeyMarkerChain.spthy` | chain extension of model 1: exclusion through UNBOUNDED marker chains (bead auto-szsw1) | all lemmas verified |
| `VaultRekeyMarkerChainOneHop.spthy` | chain calibration: **descent check compares only the immediate parent** | `exclusion_through_chain` falsified, rest verified |
| `RecoveryUnlink.spthy` | privacy pair A green (diff mode): one recovery code, a different recovery key in each org (bead auto-u8pcx) | equivalence verified |
| `RecoveryUnlinkNoContext.spthy` | privacy pair A calibration: **genesis context deleted from the derivation** | equivalence falsified |
| `VaultDeniability.spthy` | privacy pair B green (diff mode): sealed-store dump deniability (bead auto-u8pcx) | equivalence verified |
| `VaultDeniabilityPlainAddr.spthy` | privacy pair B calibration: **deterministic plaintext row addresses** | equivalence falsified |
| `DelegateCheckpoint.spthy` | model 13 green: delegate-signed advancing checkpoint, attributed through the grant (bead auto-qrmlg.5) | all lemmas verified |
| `DelegateCheckpointNoPoP.spthy` | model 13 calibration: **grant proof of possession deleted from verification** | `checkpoint_attributable` falsified, rest verified |
| `VaultContentGrantingRole.spthy` | model 18 green: a role may withhold the vault; a member reads only if a held role grants (auto-yhsbs.8) | all lemmas verified |
| `VaultContentGrantingRoleNoWithhold.spthy` | model 18 calibration: **provisioning ignores the role definition** (every role grants) | the four host lemmas falsified; `executable`, `one_granting_role_suffices` verified |
| `run_tamarin.py` | harness enforcing every expectation above | exit 0 iff all hold |

The pairing is the point: a green proof is only trusted because the
calibration variant demonstrably fails. If the calibration ever starts
verifying, the model has lost the behaviour the marker exists to kill —
treat it as a broken harness, never as good news.

## What is proved

- **`exclusion_forward`** (main): after a marker-writing re-key, a
  generation secret minted and granted afterwards is unreachable to the
  removed machine, even though that machine keeps `kem_priv(C_old)`,
  `G_old`, and a full copy of the replicated store. This is the §9
  "snapshot" discipline mechanized: the adversary literally receives the
  removed machine's snapshot (`RevealRemovedMachine`) plus every public
  record, and secrecy of the post-re-key generation is proved against
  that knowledge.
- **`executable_end_to_end`**: kick → re-key → advance/grant → an honest
  remaining machine opens the grant and walks the ParentBridge back to
  `G_old`. Guards the security lemmas against vacuous truth.
- **`root_secret`**: the protocol itself never exposes the root.
- **`old_generation_stays_readable`** (exists-trace, deliberately):
  the §3 renounced non-claim — the removed machine keeps everything it
  already had. Stated as a theorem so it stays renounced (§22: "any
  claim that ANY key rotation reclaims a shared secret" is prohibited).

## Abstraction register

Honesty ledger — every simplification, and why it does not weaken the
result:

1. **HPKE → `aenc`/`adec`** (builtin). Symbolic perfect encryption; the
   computational gap is covered by consuming the RFC 9180 CryptoVerif
   proof, not by this model (crib §5's shared primitive).
2. **Frontier ancestry → one marker edge** (models 1-2 as written).
   `strictly_descends` (credentials.py:302-311) is modeled as: a grant
   may not target a credential whose cited frontier some marker has
   advanced past (`selector_drops_descended`). LIFTED (auto-szsw1):
   `VaultRekeyMarkerChain.spthy` proves the UNBOUNDED-chain result —
   see its section below — so the one-edge limitation no longer bounds
   the machine-checked exclusion claim; models 1-2 stay as the minimal
   single-step exhibits.
3. **`max(kem_key_id)` tie-break → adversarial choice.** The restriction
   models only the *drop* step. Any candidate surviving the drop may be
   chosen by the adversary — a strict superset of every fixed hash
   order, so proofs are conservative and the calibration attack does not
   depend on which credential a real hash order would pick.
4. **Byte-identical multi-machine derivation (§14)** is why
   `RevealRemovedMachine` yields the *persona's* `sk1`: every machine
   holds the same KEM secret, which is exactly the D-006 weakness the
   re-key exists to heal.
5. **Bounded scenario**: one persona, one removed machine, one re-key,
   one new generation (`Once*` restrictions). Sufficient to exhibit
   F-001 and its fix; concurrency (§1e) is a separate planned model.
6. **HLC, receipts, fold verification, TTLs**: out of scope here; the
   fold's signing-key checks are assumed (caller pre-filters retired
   signing keys — credentials.py:294).

## Running

```bash
# toolchain (one-time; ~30 MB total)
curl -sL -o /tmp/tamarin.tar.gz https://github.com/tamarin-prover/tamarin-prover/releases/download/1.12.0/tamarin-prover-1.12.0-linux64-ubuntu.tar.gz
mkdir -p /tmp/tamarin && tar xzf /tmp/tamarin.tar.gz -C /tmp/tamarin && chmod +x /tmp/tamarin/tamarin-prover
curl -sL -o /tmp/maude.zip https://github.com/maude-lang/Maude/releases/download/Maude3.5.1/Maude-3.5.1-linux-x86_64.zip
unzip -q /tmp/maude.zip -d /tmp/maude-dist && chmod +x /tmp/maude-dist/maude
export PATH=/tmp/maude-dist:/tmp/tamarin:$PATH

python3 tools/network/storagekit/tamarin/run_tamarin.py
```

Verified 2026-08-29 with tamarin-prover 1.12.0 + Maude 3.5.1: twelve
models, the chain extension, and two observational-equivalence privacy
pairs (33 theories, 163 expectations) green — each green theory
fully verifies and each calibration falsifies exactly its headline
lemma. Whole suite runs in a few seconds. NOTE: the toolchain needs a
UTF-8 locale (`LC_ALL=C.UTF-8`); `run_tamarin.py` sets it.

INDEPENDENT RE-AUDIT (2026-08-28, session auto-0828-112630): models 3-6
were re-audited from a fresh seat for lemma non-vacuity and abstraction
fidelity against the crib + `idkit/root_factor_policy.py` +
`ledger/fold.py` (models 1-2 already had same-seat review). Verdict:
sound; the abstraction registers below were sharpened, three vacuity /
statement gaps were fixed in place (model 5 `b_can_win`, model 6
`veto_possible`, model 3 MAIN C quantifier), and one framing point now
stated explicitly: in models 4 and 6 the ordering/precedence lemmas are
CONTRACT-CONSISTENCY checks — the fold winner-rule and the completion
guards are encoded as restrictions, so those lemmas certify that the
stated contract entails the claim (and the calibrations certify which
element is load-bearing), not that the property emerges from a modeled
mechanism. The genuinely derived (Dolev-Yao) results are the secrecy
lemmas: `root_secret_open_store`, `no_key_to_forged_pk`,
`session_only_for_enrolled_factor` (model 3), `recovery_key_secret`
(model 4), `concurrent_grant_secret` (model 5). Mechanism-level
derivation of the fold's causal-merge behaviour is the TLA+ side-track
(auto-xtt5v).

## Model 2 — fleet distribution + §9 snapshot lemmas

Extends model 1 with the fleet layer BEFORE the KEM-distribution record
(auto-pw9bs.6) is built: machine keypairs `machkey(root, machine_id)`
(§10: derived, never stored; machine_id public), an honest roster
(enroll/kick), and the §1d distribution rule
`seal(kem_priv(C_new), m.machine_public_key)` for `m ∈ fleet∖removed` —
the guard *is* the design element under test. Distribution ciphertexts
are globally visible (conservative; the real records ride fleet_sync).

Proved (green, 1.2 s, 6/6):
- **`machine_key_yields_nothing_undistributed`** — §9 snapshot ZERO
  mechanized: a stolen machine key + every visible record yields a
  generation secret ONLY via a distribution addressed to that machine.
- **`kicked_machine_excluded`** — the kicked machine's complete
  snapshot (machine key + old persona KEM secret + G_old + all public
  records + distributions addressed to others) cannot reach any
  post-re-key generation.
- **`machine_key_reach_via_distribution`** (exists-trace) — the §9
  "reaches" line is real: key theft + an addressed distribution DOES
  open the new generation. The accepted DISK-class damage, bounded by
  fleet membership; proves the ZERO lemma's conditional isn't vacuous.
- **`persona_kem_snapshot_total`** (exists-trace) — the §9 contrast
  class: reveal the current persona KEM secret and everything opens.
- Executability (kick → re-key → distribute → survivor machine reads
  G_new) and root secrecy.

Calibration (`VaultFleetDistNoGuard.spthy`): delete only the kick
guard → `kicked_machine_excluded` falsified (11-step trace: the kicked
machine receives `aenc(kem_priv(C_new), machine_pub)` like any fleet
member and opens every new grant); every other lemma unchanged.

Design-feedback note for auto-pw9bs.6: the whole exclusion property of
the fleet layer rests on the distribution writer consulting the roster
at seal time. The record format matters less than that check — and the
check must read the roster's post-kick state, not a cached fleet list.

## Model 3 — B1 open-write-store adversary (bead auto-djh2m)

A DIFFERENT trust model from models 1-2: the adversary can WRITE
arbitrary rows into the store, modeled by having every honest consumer
read its policy / factor / enrollment inputs from `In()`. Verify-at-use
is modeled structurally — an honest rule pattern-matches
`sign(row, ~rs)` against the true root seed, so only a genuinely
root-signed row is accepted; each calibration relaxes exactly one such
pattern to "accept the row by presence."

Proved (green, 0.7 s, 5/5):
- **`root_secret_open_store`** — the B1 thesis itself: no sequence of
  injected rows ever leaks the root seed. Holds in all three theories
  (both calibrations included) — the store being open is never a threat
  to the root, only to decisions that skip their verify.
- **`session_only_for_enrolled_factor`** — a dashboard session is
  granted only for an access key carried in a genuinely root-signed
  envelope (the `root_factor_policy.py:14` "signature verified before
  any factor material is used" property).
- **`no_key_to_forged_pk`** — Tier-2: a fresh session key is sealed only
  to a root-enrolled wrapping pk; an injected pk row never receives a
  seal ("AN UNVERIFIED pk ROW MUST NEVER RECEIVE A SEAL").
- **`unlock_only_yields_no_root`** — revealing the unlock-only factor in
  full never reconstructs the root (it derives a session signer, not a
  root share). AUDIT NOTE: in this bounded model the full factor has no
  reveal rule, so this is a labeled corollary of `root_secret_open_store`
  — it would only ever fail together with it. Its independent content
  (root survives unlock-reveal even when the full factor is separately
  compromised) needs a full-factor-compromise variant, where root
  secrecy itself intentionally falls. Kept as the named design claim.
  RESOLVED BY MODEL 7: `unlock_only_no_root` in VaultFactorPolicy.spthy
  is exactly that variant — full-factor reveal rules exist there and
  root release is reachable, so the claim now has independent force.
- Executability of all three honest ceremonies.

Two calibrations, each a single deleted verify:
- `VaultOpenStoreNoArmorVerify.spthy` (envelope check dropped) →
  `session_only_for_enrolled_factor` falsified in 4 steps: an injected
  factor row with the attacker's access key authorizes a session as the
  user. Every other lemma — including root secrecy — unchanged.
- `VaultOpenStoreNoTierVerify.spthy` (enrollment check dropped) →
  `no_key_to_forged_pk` falsified in 7 steps: renewal seals a fresh
  signing key to the attacker's injected wrapping pk.

The clean separation (each calibration breaks exactly one lemma, root
secrecy survives both) is the evidence the two verify points are
independent and each load-bearing. Related live defects in this exact
class: jh59f (forged `excludes`/base row wins selection) and c6z70
(crib §17) — the settings resolver branching on unsigned fields is the
same "trust presence" mistake this model isolates.

## Model 4 — member.rekey recovery race (bead auto-cpbkf)

The crib §9 claim "the recovery-authorized path additionally REVOKES the
key it moves away from, so a stolen key cannot outrun its own recovery"
as a race. Grounded in `ledger/fold.py:_h_member_rekey` (three doors;
Item 4's implicit revoke; `_rekey_alive`). Two parts:
- crypto authorization — the enrolled recovery key never leaks, so the
  thief (holding the stolen current signing key + all public material)
  cannot forge a recovery-authorized rekey;
- the causal winner-rule — once a recovery rekey revokes old_pub, no
  self-authorized rekey off old_pub is ever the effective authority.

Signature checks use the Eq idiom (`Equal(verify(sig,m,pk), true)` + a
generic `Equal(x,y) ⇒ x=y` restriction), because the fold verifies
against a public key whose secret it does not hold — unlike models 1-3.

Proved (green, 4/4): executability of a recovery rekey, the thief-can-
self-rekey sanity trace (guards vacuity), `recovery_key_secret`, and
**`recovery_beats_thief`** — no trace has both a recovery rekey revoking
k and an effective self-rekey off k.

Calibration (`VaultRecoveryRaceNoRevoke.spthy`): delete the implicit
revoke → `recovery_beats_thief` falsified (11-step trace: the thief's
self-rekey survives concurrently with recovery — Item 4's exact
failure). The thief-sanity and executability traces still verify, so the
falsification is the revoke's absence, not a broken model.

FOLD ABSTRACTION (honesty, sharpened by the 2026-08-28 re-audit): the
fold's partial-order resolution is abstracted to
`self_rekey_loses_to_revoke` — a self-rekey off k cannot occur in any
trace where k is recovery-revoked. That one restriction bundles THREE
code paths verified against `fold.py`: an ancestral revoke refuses the
rekey at issuance (`R_REKEY_REVOKED_KEY`), a causally CONCURRENT revoke
race-kills it (`_rekey_alive`), and the revoke-strictly-after case
cannot arise because by then old_pub is no longer current
(`R_REKEY_WRONG_KEY` refuses the recovery rekey citing it) — so the
order-independent restriction matches the code's net observable
behaviour, covering the concurrent case the crib specifically claims.
CONSEQUENCE: `recovery_beats_thief` is a one-step corollary of this
restriction plus the revoke marking on the recovery rule — a contract-
consistency check whose calibration shows the implicit revoke is the
load-bearing trigger; the independently DERIVED result in this model is
`recovery_key_secret`. Mechanism-level fold fidelity is the TLA+
side-track (auto-xtt5v). Door 2 (root-authorized rekey) is not modeled
— the race under test is door 1 vs door 3. recovery_pub SUCCESSION
(swapping the enrolled recovery key) is deliberately deferred to model
6, whose witness-chain window is its native home.

## Model 5 — §1e concurrent re-key convergence (bead auto-veal7)

Completes the re-key trilogy (model 1 incumbent exclusion, model 2 fleet
distribution, model 5 concurrent convergence). Two machines re-key from
the SAME authority view with distinct counters → divergent keypairs at
concurrent (incomparable) frontiers; the selector's `max(kem_key_id)`
tie-break IS reached (unlike model 1, where the marker makes the
successor descend). Modeled as a NONDETERMINISTIC pick between the two
honest credentials, so safety is proved for every possible winner.

Proved (green, 5/5): executability of the concurrent re-key + grant,
`concurrent_grant_secret` (whichever honest credential wins, the new
generation is secret from the network adversary — SAFETY for any pick),
`loser_converges` (the non-winning machine reads the new generation via
the winner's kem_priv sealed to its machine key), and the two winner
witnesses `either_can_win` + `b_can_win` (one grant per trace, so each
winner needs its own exists-trace; added by the 2026-08-28 re-audit —
the original single witness only showed A could win).

Calibration (`VaultConcurrentRekeyNoConverge.spthy`): delete the
winner→loser convergence seal → `loser_converges` falsified (the loser
is stranded, forced re-login) while safety AND executability still hold.
This is the crisp availability/confidentiality split the design makes:
FleetMachineCredential purpose (2) (D-013) provides convergence; without
it the loser loses availability, never confidentiality.

## Model 6 — recovery-code succession witness window (bead auto-loov7)

The fully-unbuilt (🪦) regenerate-with-lost-code flow (crib §9 FINAL
STATE): a root-signed declaration of a NEW recovery_pub enters the
witnessed head-set at t_D; completion requires a witness attestation at
t ≥ t_D + W over a chain containing the declaration and no cancellation;
a cancellation by the old code or a root veto before completion kills
it. Design verification before code exists.

MONOTONIC CLOCK: Tamarin's trace order is the witness chain's never-
decreasing entry time; a `Tick` action is one chain position and the
window W is "at least two ticks strictly between declaration and
completion" (qualitative, not the literal 7 days).

Proved (green, 6/6): executability, `veto_possible` (a vacuity witness
that the root veto can fire — added by the 2026-08-28 re-audit; the
cancel's fireability was already witnessed by the calibration's attack
trace, the veto's by nothing), `window_cannot_be_fast_forwarded`
(every completion is preceded by its declaration + a full window of
ticks), `cancellation_blocks_completion` (an old-code cancel before
completion always stops it), `veto_blocks_completion`, and
`completion_implies_witnessed_declaration` (the announcement cannot be
hidden).

CONTRACT-CONSISTENCY framing (re-audit): the window / cancel / veto
guards are encoded as restrictions on the completion rule, so the three
corresponding lemmas certify that the specified completion contract
entails the safety claims — the right shape for a fully-unbuilt flow,
where the model IS the spec. The non-trivial content is: `executable`
(the guarded contract is satisfiable — over-restriction would dead-end
the flow), `completion_implies_witnessed_declaration` (derived from
fact flow, not a restriction), and the calibration (the no-cancel guard
alone carries MAIN B). Authorization is by possession of the secret
facts, not signature terms — equivalent at this level of abstraction.

Calibration (`VaultRecoverySuccessionNoCancel.spthy`): delete the
no-cancellation precondition → `cancellation_blocks_completion` falsified
(6-step trace: completion proceeds despite the true owner's cancel)
while window and veto lemmas still hold.

ACCOUNTABILITY SCOPE (honesty): this proves the WINDOW SAFETY. The
split-view-as-self-contained-fraud-proof property (a dishonest witness
showing two conflicting chains is caught) is a genuine accountability
property (Künnemann et al.) modeled here only as an honest monotonic
log; the adversarial-witness increment is the next step. Model 6 also
absorbs the recovery_pub-succession swap-resistance deferred from model
4: a completed succession IS a recovery-key swap, and here it requires
the window + no cancellation, so a thief cannot silently swap it.

## Model 7 — root-factor-policy share algebra (bead auto-5wpjm)

The AND/OR algebra of the root factor policy itself (crib §2, §18;
`root_factor_policy.py`), which model 3 deliberately did not test: one
concrete policy with both operators — password AND (passkey1 OR
passkey2) — compiled the way `_compile_node` does. AND XOR-splits its
node secret (here the root seed): the OR branch's share is a fresh
blind, the password's share is the seed XORed with that blind; OR gives
both passkey leaves the same share; each leaf seals its share to the
factor's seed-derived recipient (`derive_encapsulation_keypair` under
`autonomy/root-factor-recipient/v1`). A fourth, unlock-only factor
derives only the dashboard access signer (`factor_access_keypair`) and
holds no share.

The adversary holds the full public armor and per-factor reveal rules;
each secrecy lemma pins one NAMED non-satisfying subset, so a failure
names the broken policy branch. There is deliberately NO blanket
root-secrecy lemma: releasing the root to a satisfying set is the
design, and the two release witnesses prove it happens.

Proved (green, 1.9 s, 8/8):
- `executable` — both satisfying opens (password+passkey1,
  password+passkey2) reconstruct the true root seed via `_open_node`'s
  XOR, and the unlock-only access path is live.
- `password_and_passkey1_release_root` /
  `password_and_passkey2_release_root` (exists-trace) — a satisfying
  seed set yields the root seed to its holder, each OR branch alone
  completing the AND. These are the vacuity guards for every secrecy
  lemma below.
- `password_alone_no_root`, `passkey1_alone_no_root`,
  `passkey2_alone_no_root`, `passkeys_both_no_root` — every named
  non-satisfying subset leaves the root seed secret. All four are
  genuine Dolev-Yao derivations (the adversary has the ciphertexts,
  the XOR theory, and the revealed seeds; nothing is
  restriction-encoded).
- `unlock_only_no_root` — the unlock-only factor never yields the
  root, in a model where full-factor reveals exist and root release is
  reachable. This supplies the independent force model 3's
  `unlock_only_yields_no_root` lacked (see the RESOLVED note there).

Calibration (`VaultFactorPolicyNoSplit.spthy`): the AND node's fresh
blind is deleted (`zero` replaces it), so the password's sealed share
normalizes to the node secret → `password_alone_no_root` falsified in
5 steps (the password leaf alone opens the root; trace via
`tamarin-prover --prove VaultFactorPolicyNoSplit.spthy`), all seven
other lemmas unchanged. ENCODING NOTE: the naive "hand both children
the node secret" variant would falsify five lemmas at once (either
passkey leaf would open straight to the root, and the honest opener's
XOR of two identical shares collapses to zero, killing `executable`) —
a calibration that breaks everything demonstrates nothing about which
element is load-bearing. Deleting only the blind's freshness
(`os.urandom(32)` degrading to a zero buffer in `_compile_node`) is
the minimal single-element deletion under which the AND stops
splitting knowledge, and it isolates the failure to exactly the
password branch.

Abstraction register:

1. **HPKE seal → `aenc`/`adec`** (builtin), as in every model; the
   computational gap is covered by the RFC 9180 CryptoVerif proof
   (crib §5's shared primitive).
2. **XOR is the real operator, not an abstraction.** `builtins: xor`
   gives the adversary the full equational theory (AC + cancellation +
   unit), so share-recombination attacks are in scope — this is the
   point of the model.
3. **Envelope signature verification out of scope.** Model 3 owns
   verify-at-use of the policy row; here every row is genuine, so no
   signing is modeled. The two models compose: model 3 shows only a
   root-signed envelope is consumed, model 7 shows what a genuine
   envelope's share tree releases.
4. **One recipient per factor.** A synced passkey's per-device PRF
   slots (crib §2) are one recipient here: slots of one factor hold
   identical shares, so collapsing them loses no adversary knowledge.
5. **Factor seeds are atoms.** The password's PBKDF2 wrapping of its
   seed is below this model (password guessing is computational);
   revealing a factor means revealing its 32-byte seed, exactly what
   `open_password_factor` / a PRF evaluation returns.
6. **Wrap-purpose path labels omitted.** `_wrap_purpose` binds digest
   and tree path to each seal against cross-generation share mixing;
   with one bounded generation (`OnceEnroll`) there is nothing to mix.
7. **The access signer is a free function.** `accesskey/1` and
   `recipientkey/1` model `factor_access_keypair`'s HKDF independence
   from the recipient derivation; holding the seed yields both, as in
   code.
8. **Bounded scenario:** one enrollment, three full factors in one
   fixed two-operator policy, one unlock-only factor. Deeper
   expressions repeat the same two compiled node shapes; the
   independence rule (every factor id occurs once,
   root_factor_policy.py:25) keeps the elementary XOR construction
   sound at any depth.

## Model 8 — policy-class generation lifecycle (bead auto-ncokx)

The vault policy-class key-generation discipline (crib §3, §18;
`tools/vault/policy_class.py`): one password-policy class with two
member factors and the mandatory personal-root anchor. Each Generation
is a fresh class_key sealed to the members admitted at mint time plus
the anchor (`_mint_generation`); the generation publishes the sealing
public key derived from the class_key (`CLASS_SEAL_KEY_PURPOSE` →
`sealkey/1`), so `seal_cek` writes with no factor present and only
reads derive the private half. `revoke_factor` APPENDS the next
generation sealed to the survivor plus the anchor; generation 1 stays
byte-identical. Scenario: enroll → write cek1 → revoke f2 → write
cek2; every wrap, sealed CEK, and public key is Out at mint time, so a
revealed seed models a holder with a full replicated store copy (the
§9 snapshot discipline).

Proved (green, 1.0 s, 4/4):
- **`revoked_factor_excluded_forward`** (MAIN, derived Dolev-Yao) —
  the revoked factor's seed plus the full public store never opens a
  CEK sealed under the post-revocation generation, unless a surviving
  credential also leaked. "Applies at the next write" mechanized.
- **`revoked_factor_keeps_old`** (exists-trace, deliberately) — the
  §3 renounced non-claim as a theorem, the model-1
  `old_generation_stays_readable` move: the revoked seed alone opens
  pre-revocation content. Doubles as the MAIN premise's vacuity guard.
- **`root_reaches_every_generation`** (exists-trace) — the anchor seed
  alone, no member factor revealed, reaches CEKs under BOTH
  generations: crib §18 widen-only, the wrap `put_class` refuses to
  drop.
- Executability: enroll → write → revoke → write, survivor reads both
  CEKs (`open_cek`'s survivor-still-reads-old behaviour included).
  Post-revocation ordering is structural: `Write_Gen2` needs
  `!Gen2Key`, which only the revocation mints.

Two calibrations, each deleting one element of the revocation mint:
- `VaultPolicyClassNoReseal.spthy` (old class_key reused) →
  `revoked_factor_excluded_forward` falsified in 7 steps: the revoked
  factor opens its generation-1 wrap, recovers the still-current key,
  derives the sealing private key, reads every new write. Everything
  else holds.
- `VaultPolicyClassNoAnchor.spthy` (anchor wrap deleted from the new
  generation) → `root_reaches_every_generation` falsified: the root
  opens generation 1 but has no route into generation 2 — exactly the
  enclave record `put_class` refuses to persist. Forward exclusion and
  old-readability are anchor-independent and hold.

The split is the evidence the two mint-time elements are independent
and each load-bearing: fresh key ⇒ forward exclusion; anchor wrap ⇒
root reach.

Abstraction register:

1. **HPKE seal → `aenc`** (builtin), both for factor wraps
   (`idkit.sealing.seal`) and the class→CEK public seal — the suite's
   standard §5 abstraction.
2. **Wrap purposes omitted.** `_wrap_purpose` /
   `_cek_public_seal_purpose` bind class, generation, policy, role,
   and setting into every HPKE info string against cross-context
   replay; with one class, distinct per-generation keys, and no role
   split there is nothing to confuse. Cross-class/cross-role confusion
   is a purpose-label property consumed from the sealing layer, not
   re-derived here.
3. **Password policy only (single wrap).** The `both` policy's XOR
   split is exactly model 7's AND-node algebra — proved there, not
   repeated. One member survives, one is revoked; more members add
   symmetric copies of the same wraps.
4. **The derived sealing keypair is `pk(sealkey(k))`.** Faithful to
   `derive_encapsulation_keypair(class_key, ...)`: knowing the
   class_key yields the private half (the adversary can apply
   `sealkey`), publishing the public half lets anyone write.
5. **Revocation is ceremony-free** as in code: the mint consumes only
   public keys; the model's premise on seed facts is scope-binding
   only, nothing secret flows into the new generation's outputs.
6. **`created_at`, governance records, store refusal logic**: out of
   scope. `put_class`'s refusal is mechanized by its consequence — the
   NoAnchor calibration shows what the refused record would cost — not
   by modeling the store.
7. **Bounded scenario:** one class, two generations, one revocation,
   one write per generation (`Once*` on enroll/revoke; writes may
   repeat). Longer generation chains repeat the same mint shape.

## Model 9 — personal-root rotation dual authority (bead auto-lythl)

`idkit/root_rotation.py`'s own security argument, machine-checked: a
personal-root succession record carries three signatures over one
binding — the OLD root (`rotation_input`: the author opens the armor),
the enrolled RECOVERY key (`rotation_recovery_input`: the author holds
the printed code), and the NEW root (`rotation_continuity_input`: the
successor is controlled). Neither the thief (armor + password, i.e.
the old root seed) nor a code finder (recovery key alone) can rotate;
the owner, holding both, rotates away from a stolen root. Signature
checks use the model-4 Eq idiom (the verifier holds no secrets); the
three distinct signing domains are structural tags.

WHO THIS MODEL IS ABOUT (framing corrected 2026-08-29 after operator
review; two earlier drafts of this paragraph were wrong and are
superseded). This model verifies a personal-root succession, and a
succession only has meaning once a party other than the machine that
produced it accepts it. A machine that checks a succession against a
key it read from the same request checks nothing, because an attacker
who holds that machine controls both sides. Under the governing threat
model (crib §0: host write access is out of scope; "the OWNER
REWRITING THEIR OWN STORE IS A FEATURE") a local self-check is not a
security boundary. The two parties that decide whether a new root is
you are your FLEET machines and the RELAY (the auto.network registry).
A fleet machine accepts another machine as you only against root-signed
roster material — a `RosterEntry` is root-signed (`fleet_roster.py`),
and producing that signature needs the root seed, released only by a
satisfying set of your factors (`VaultFactorPolicy`, model 7). The
registry rebinds your identity to a new root only for a request signed
by the recovery key it pinned at enrollment (`registry/app.py:823`:
"the ONLY key that can sign a rebind is the pre-declared cold recovery
key"). An attacker who steals your data but not your factors, and who
edits their own machine's code to accept a recovery key they minted,
convinces neither: the fabricated root is root-signed into no honest
fleet machine's roster, and the registry keeps pointing at the old
root. So `idkit/root_rotation.py`'s `verify_rotation` is not a relying
party — it is a local helper with no party on the other side — and its
caller-supplied `recovery_pub` is not a defect and needs no change.
The model represents the honest relying party as a verifier that reads
the recovery pk from a pinned binding (`!DeclaredRecoveryPk`), never
from `In()`; `recovery_pk_is_declared` states that the verifier uses
its pinned key. crib §9 marks the 🪦 flow unbuilt, but both the
armor-layer code (`make_rotation`, `verify_rotation`,
`resolve_current_root`) and the recovery-key pin exist: the registry's
`orgs` table (`registry/store.py`) stores `recovery_pub` per identity,
personal and organizational, and the rebind path enforces it. There is
no wiring gap in `verify_rotation` to close, because a personal local
`verify_rotation` has no relying party; the enforced property lives in
the fleet's roster acceptance and in the registry rebind, which
already resolve the recovery key from their own records.

Proved (green, 0.6 s, 5/5):
- **`thief_cannot_rotate`** (MAIN, derived Dolev-Yao) — while the
  recovery key is unrevealed, every accepted rotation is
  owner-authored, even with the old root fully public: recovery
  co-signature unforgeability over the exact `<old_pub, new_pub>`
  binding (an owner co-signature for one successor cannot be replayed
  for another).
- **`code_finder_cannot_rotate`** (MAIN, derived) — the symmetric
  direction: while the old root is unrevealed, the printed code alone
  produces no accepted rotation the owner did not author.
- **`owner_rotates_away_from_stolen_root`** (exists-trace; the model's
  executability lemma) — with the old root already revealed and the
  code safe, the owner completes an accepted rotation: the elegant
  wipe runs under exactly the compromise it exists for.
- **`both_secrets_suffice`** (exists-trace) — with BOTH secrets
  revealed the adversary forges an accepted rotation the owner never
  made. Rotation authority is exactly the pair; guards both MAIN
  premises against vacuity.
- **`recovery_pk_is_declared`** (contract-consistency, restriction-
  level) — states that the honest relying party resolves the recovery
  key from its own pinned binding; carries no derived force and models
  what the registry rebind (`registry/app.py:823`) and the fleet's
  roster acceptance already do.

Derived vs encoded, explicitly: the two `*_cannot_rotate` lemmas and
both witnesses are derived from the modeled signature mechanism;
`recovery_pk_is_declared` restates the honest-binding assumption.

Calibration (`VaultRootRotationNoCosign.spthy`): the recovery
co-signature check is deleted from `Accept_Rotation` →
`thief_cannot_rotate` falsified in 8 steps (the adversary mints its
own successor, signs 'rot' with the stolen old root and 'cont' with
its key, and is accepted); the owner reachability, the code-finder
direction (old_sig still checked), and the binding lemma all hold —
the co-signature is load-bearing only against the thief.

Calibration B (`VaultRootRotationNoDeclaredPk.spthy`): a relying party
reads `recovery_pub` from `In()` instead of its own pinned binding →
`thief_cannot_rotate` falsified in 9 steps (the thief supplies a
recovery key it controls and co-signs with it — a check correctly
performed against a key the relying party did not pin). Distinct defect
from NoCosign: there the co-signature check is skipped, here it runs
against an unpinned key; both yield the thief win. The registry rebind
already implements the defended behaviour — `registry/app.py:823` reads
`recovery_pub` from the stored binding and rejects a signer mismatch —
so this calibration models why that server-side resolution matters,
not a missing check.

Abstraction register:

1. **Ed25519 → `signing` builtin**; the three domain strings →
   structural tags `'rot'`/`'cont'`/`'rec'` in the signed message,
   preserving the no-cross-substitution property the domains exist
   for.
2. **Single lineage, single step.** `origin_pub` and `seq` bind a
   co-signature to one step of one person's lineage;
   `resolve_current_root`'s walk (order, no gaps, chain-start) is
   collapsed to the one-step chain-start check `old_pub = origin`.
   Multi-step succession and cross-lineage replay need the chain walk
   modeled with induction — future work, and the reason `seq` exists
   in the record.
3. **The armor is the reveal.** "Thief holds armor + password" is
   modeled as revealing the old root SEED directly — strictly
   conservative (the armor's factor policy is model 7's subject).
4. **`make_rotation`'s `new_pub != old_pub` refusal** is not modeled;
   no lemma depends on it (a self-rotation would still need both
   signatures).
5. **`rotated_at`, record-shape validation, version checks**: out of
   scope — parser hygiene, not authority.

## Model 10 — delegate-chain resolution at use (bead auto-9ldpx)

The PIN 6b acceptance rule (crib §7, §11; `storagekit/acceptance.py`,
`ledger/fold.py:_h_delegate`/`_h_revoke`): a delegated key authorizes
by resolving its chain to a member persona and checking that persona's
CURRENT membership; a chain terminating outside the roster is void;
generic scope-holding is never consulted for `storage:state:advance` /
`storage:capability:grant`. Personas enroll and are removed; personas
mint delegate certificates for arbitrary public scopes; delegates
(agents, possibly coopted) sign write requests for arbitrary public
scopes; a delegate key can be stolen outright (DISK-class, §9);
revocation folding and TTL expiry end liveness.

DERIVED vs ENCODED, explicitly: the acceptor's two STATE READS —
roster currency and delegate liveness — are restrictions on the
acceptance action (`roster_read_current`, `liveness_read`), the
model-4/6 contract-consistency convention: they are reads of folded
state, not cryptographic steps. The DERIVED Dolev-Yao content is the
chain itself — the `Delegated` conjunct of the MAIN lemma (persona-
signature unforgeability: an accepted write's certificate was
genuinely minted by the enrolled persona it names, so a fabricated
chain resolves onto no member and is void) — plus scope confinement,
which is structural (acceptance rules exist for exactly the two
storage scopes; the model-3 verify-at-use idiom). A first encoding
carried the roster as consume-and-restore linear facts to make the
membership conjunct derived too; the Accept→Accept token regression
diverged for every search heuristic, and the restriction encoding is
the suite's documented convention for folded-state reads.

Proved (green, 1.0 s, 6/6):
- **`write_resolves_to_current_member`** (MAIN) — every accepted
  write's chain ends at the persona that minted the delegate
  (derived), and that persona is enrolled and not removed at
  acceptance (contract). Covers the bead's scenario: a delegate minted
  during membership yields nothing after its persona's removal.
- **`delegate_scopes_only`** — accepted writes carry exactly the two
  storage execution scopes, in a model where delegates for intent
  scopes ARE minted and writes under them ARE signed (mint and sign
  take an arbitrary `$scope`).
- **`write_requires_live_delegate`** — no accepted write after the
  delegate's revocation folds or its TTL lapses (contract over the
  liveness read). With the MAIN lemma this is the stolen-delegate
  bound: theft yields writes only inside the persona's membership and
  only until revocation — after it, none.
- **`stolen_delegate_write_witness`** (exists-trace) — a revealed
  delegate key yields an attacker-authored accepted write (payload is
  the adversary's public constant; honest payloads are fresh). The
  bead-required premise witness: theft is live, revocation ends it.
- **`revocation_and_expiry_possible`** (exists-trace) — both
  liveness-ending events fire; vacuity guard for the liveness lemma.
- Executability: one persona's delegates advance a generation and
  issue a capability grant, both accepted.

Calibration (`VaultDelegateChainNoResolve.spthy`): the RosterRead
action — and with it the roster contract — is deleted from both
acceptance rules; the liveness read stays →
`write_resolves_to_current_member` falsified in 8 steps (a chain
terminating outside the roster is accepted; the removed-persona
scenario follows identically, since nothing re-reads the roster at
use). All five other lemmas hold.

Abstraction register:

1. **Ed25519 → `signing` builtin; Eq idiom** for both certificate and
   write verification (the acceptor holds no secrets).
2. **Chain depth 1.** The fold terminates storage chains at a persona
   one hop up (the bounded self-delegation persona condition,
   fold.py:_h_delegate — "a delegate is not a persona"). Multi-hop
   `_upstream` resolution is not modeled.
3. **One scope per certificate.** The real agent delegate carries the
   two-scope set; splitting it into two single-scope certs changes
   neither confinement nor resolution.
4. **TTL is nondeterministic expiry.** `Expired` may fire at any time
   after mint — every accepted write must therefore tolerate the
   strictest timing; the literal clock is out of scope (model 6's
   monotonic-clock note applies).
5. **Delegate proof-of-possession, grant nonces, attenuation lattice**
   (`_h_delegate`'s consent proof, `R_DELEGATE_NONCE_REUSED`,
   `attenuates`): out of scope — they govern which delegate EVENTS
   fold, not how a folded delegate authorizes a storage write. The
   fold's admission is collapsed into the honest `Mint_Delegate` rule.
6. **Roster and liveness as trace conditions**, not fact state — see
   the encoding note above; the calibration certifies the roster read
   is load-bearing.

## Model 11 — D-006 halt/continue window (bead auto-rjonx)

The settled D-006 consequence (crib §1d), bounded: every machine of
one person derives the byte-identical persona KEM keypair (§14), so
excluding one machine needs a new PersonaKemCredential, which needs
the root — absent unattended. Between an unattended removal fact and
the next root-present login the writer chooses HALT (no new grants;
confidentiality) or CONTINUE (grant to the still-shared credential;
the removed machine reads along). Models 1-2 prove the post-re-key
exclusion; this model bounds the leak in the window BEFORE it.

WINDOW BOUNDARY ENCODING, explicitly: the timeline is a linear
three-phase machine (StPre → removal → StWindow → re-key → StPost,
each transition once), and the policy is fixed by WHICH removal rule
consumed StPre — HALT and CONTINUE traces are mutually exclusive by
fact flow. The removal hands the adversary the removed machine's
snapshot (the shared KEM secret; ciphertexts were always public — the
§9 discipline). Write timing is RESTRICTION-ENCODED (model-6
convention): `granted_old_is_pre_removal` pins pre-grants,
`window_content_in_window` pins window content, and
`window_grant_gate` pins window grants to CONTINUE-and-before-re-key —
its PolicyContinue conjunct IS the HALT gate under test.

Derived vs encoded, per lemma: given that timing contract, every
lemma's content is a derived Dolev-Yao (non-)derivability result —
`halt_window_confidential`, `post_rekey_excluded`, and the three
reachability witnesses all reason from the adversary's snapshot;
none is itself a restriction restatement. The contract's load-bearing
conjunct is certified by the calibration instead.

Proved (green, 0.3 s, 6/6):
- **`halt_window_confidential`** (MAIN) — in a HALT trace, no
  generation minted during the window reaches the removed machine,
  though it holds the shared KEM secret and every public record.
  Content exists in the window (a write REQUEST is not a grant), so
  the secret is a real term the adversary provably cannot derive.
- **`continue_window_reaches_removed`** (exists-trace) — the accepted
  CONTINUE leak, stated honestly: a window grant to the still-shared
  credential opens on the removed machine.
- **`post_rekey_excluded`** — under EITHER policy, nothing granted
  after the re-key reaches the removed machine: the leak is exactly
  the window's grants, no more. Composes with model 1
  (`exclusion_forward`: the selector drops C_old) and model 2
  (`kicked_machine_excluded`: distribution skips the removed machine).
- **`removed_machine_keeps_prior`** (exists-trace, deliberately) — the
  §3 renounced non-claim: even under HALT, pre-removal grants stay
  readable to the removed machine. Stays a theorem so it stays
  renounced.
- `executable_halt` / `executable_continue` — both policy branches run
  end to end: pre-grant → removal+policy → window activity → re-key →
  post-grant, in order.

Calibration (`VaultD006WindowNoHaltGate.spthy`): the PolicyContinue
conjunct is deleted from `window_grant_gate` (the before-re-key bound
stays) → `halt_window_confidential` falsified in 10 steps: the writer
grants straight through a HALT window and the removed machine opens
it. All five other lemmas hold — the policy check is the ENTIRE
difference between HALT and CONTINUE, which is the D-006 point.

Abstraction register:

1. **HPKE grant seal → `aenc`** to the persona KEM public key — the
   suite's standard §5 abstraction.
2. **One shared credential, one removed machine.** §14's
   byte-identical derivation makes per-machine distinction
   meaningless pre-re-key; the removed machine IS the adversary
   (snapshot reveal at removal).
3. **The re-key is collapsed to minting the new credential.** The
   frontier marker, selector discipline, and fleet distribution are
   models 1-2; here only the new key's existence and its
   non-distribution to the removed machine matter (structural:
   `~kem2` is never output).
4. **Write timing as restrictions**, phases as linear tokens — see
   the encoding note above. The gate's policy conjunct is certified
   load-bearing by the calibration.
5. **HALT models "no new grants"**: window content is minted and held
   (`!PendingContent`), never sealed — matching D-006's "HALT new
   content and grants"; the request/grant split is what keeps the
   MAIN lemma non-vacuous.
6. **Bounded scenario**: one setup, one removal, one policy choice,
   one re-key; writes repeat freely within each phase.

## Model 12 — witness split-view accountability (bead auto-fogkg)

The model-6 increment its ACCOUNTABILITY SCOPE note promised
(Künnemann/Esiyok/Backes framing): the witness may now EQUIVOCATE.
The crib §9 claim under test: a witness that serves two conflicting
chain views produces a SELF-CONTAINED fraud proof — hiding the
declaration from the victim while completing for the attacker is
detectable from the two signed statements alone.

STRUCTURE: the witness is a principal with a signing key, and
completion IS the witness attestation (the crib's own wording). Every
witness behaviour has an honest and a dishonest rule; dishonest rules
carry `WitnessCheated()`, so trace-honesty is the single premise
`not(Ex #w. WitnessCheated()@w)`. Model 6's three completion
restrictions move onto the HONEST attestation (`honest_attest_*`);
the fraud attestation ignores window, cancellation, and veto. Served
views sign the chain position they speak for — `<'at', pos, v>` — and
the completion attestation `<'ok', P, nrk, pos>` places the
declaration at its position. The `<message, signature>` wire pairs
keep every rule variable premise-bound.

Proved (green, 1.4 s, 9/9):
- **`poll_yields_alert_or_fraud_proof`** (MAIN, derived) — the
  dichotomy the bead asks for, containing its fraud-proof claim as
  the `v = 'empty'` instance: for a completed succession, a device
  that polled the declaration's chain position either saw the
  declaration (the blocking alert — it can cancel; Cancel_Succession
  is its rule) or two witness-signed statements exist whose claims
  about that position conflict. No third outcome. Derived: the
  witness key never leaks, so both statements are signature-
  unforgeability results.
- **`fraud_story_executable`** (exists-trace, green-only) — the full
  fraud arc with the judge convicting: declaration hidden, completion
  attested, `Judge_Conflict` verifies both signatures and needs
  nothing else — the "self-contained, third-party-verifiable" half of
  the claim, and the vacuity witness for the MAIN's fraud arm.
- **`honest_window_cannot_be_fast_forwarded` /
  `honest_cancellation_blocks_completion` /
  `honest_veto_blocks_completion` /
  `honest_completion_implies_witnessed_declaration`** — model 6's
  four MAIN lemmas verify again unchanged under the honesty premise:
  the extension strictly generalizes the base rather than replacing
  it (the bead's collapse requirement).
- `executable` (honest end-to-end with a truthful poll),
  `cancel_possible`, `veto_possible` (vacuity guards).

Calibration (`VaultWitnessAccountabilityNoChainBind.spthy`): the two
SERVE rules sign `<'at', v>` — each signed head stands alone —
→ `poll_yields_alert_or_fraud_proof` falsified in 8 steps: the
victim's positionless 'empty' view is perfectly consistent with an
honest chain that acquired the declaration later; equivocation
without conflicting evidence. All other lemmas hold. DELIBERATE
DEVIATION: `fraud_story_executable` is omitted from the calibration
rather than listed as a second falsification — its entire subject is
the deleted binding; a second falsified lemma would only restate the
headline failure. The harness comment marks it.

Abstraction register:

1. **Chain-history binding → per-position claims.** A real head
   signature commits to the whole hash chain; two conflicting FULL
   histories always disagree at SOME position, so per-position signed
   claims are the pointwise projection of prefix-consistency, and
   same-position conflict is the projection of split-view. Hash-chain
   extension proofs (prefix verification) are below this model.
2. **Positions are fresh names, public as structure** (chain lengths
   visible; entries served on demand). One declaration per position
   by freshness.
3. **Declaration authenticity is by possession** (model 6's
   convention): only the root-key holder's rule declares. A witness
   INVENTING a declaration would be forging a root-signed record —
   out of scope, as in model 6.
4. **The hiding fraud is modeled; cancel-suppression is not.** A
   witness that hides a CANCELLATION from the completion check is the
   analogous fraud one level up; modeling it needs cancellations as
   chain entries with their own served views. Noted as future work.
5. **UNMODELED (the bead's known-omission list): receipt-time
   clock-skew checks** — a real device cross-checks the witness's
   entry-time stamps against local time to bound how stale a served
   view may be; here trace order is the only clock, so freshness of
   served views is not modeled, only their consistency.
6. **Honesty as rule choice** (`WitnessCheated` on dishonest rules) —
   what "honest witness" means is exactly model 6's restrictions; the
   collapse lemmas certify that correspondence.
7. **One witness** (`OnceWitness`); multi-witness quorums and
   cross-witness gossip are future work.

## Chain extension — exclusion through unbounded marker chains (bead auto-szsw1)

Lifts the one-marker-edge abstraction of models 1-2: disenrollment
re-keys now REPEAT without bound. Re-key n consumes the current
frontier head, writes marker f_n with parent f_{n-1} (each new
marker's parents contain the previous marker), mints C_n, and removes
one machine — whose snapshot hands the adversary the pre-re-key key,
so after n re-keys the adversary holds EVERY retired key and every
public record: the deep-chain adversary the single-step models never
faced.

Proved UNBOUNDED, with genuine induction (green, 1.3 s, 5/5):
- **`exclusion_through_chain`** (MAIN, derived) — a granted generation
  reaches the adversary ONLY via a removal AFTER the grant.
  Equivalently: a machine removed before the grant — excluded by a
  marker ANY number of steps back — never reads it, at any chain
  depth. NOT bounded: the result holds for arbitrarily long chains.
- **`root_secret`** and **`key_only_via_removal`** (`[use_induction,
  reuse]`) — the inductive helpers: no re-key chain exposes the root,
  and a derived persona key reaches the adversary only through a
  removal. Both diverge without the induction annotation (the
  unbounded FrontierHead chain regression); with it, instant.
- **`executable_chain`** — depth ≥ 2 genuinely exercised: two chained
  re-keys, then a grant, then an honest read.
- **`later_removal_reads_earlier_grant`** (exists-trace) — the §3
  non-claim at chain scale and the MAIN conclusion's vacuity witness:
  a machine removed AFTER a grant was fleet when it was made, and
  reads it.

Calibration (`VaultRekeyMarkerChainOneHop.spthy`): the drop check
compares only against the immediate parent (the target is dropped only
when the marker over its frontier is the LATEST marker) →
`exclusion_through_chain` falsified at depth 2 in a 16-step trace: one
further re-key silently expires the exclusion and the first-removed
machine reads new content. All other lemmas hold.

Abstraction register:

1. **Key ← cited frontier.** The credential key is
   `kemsk(root, f_cited)` instead of `kemsk(root, counter)` — the
   counter and the frontier advance in lockstep, so this is a
   relabeling, and it puts the key↔frontier correlation into term
   structure where induction can use it (the counter encoding needs a
   separate injectivity invariant that defeats the prover).
2. **Linear chain.** The marker chain is a linear token
   (`FrontierHead`); on it, "inside the current ancestry closure" is
   exactly "some marker was ever written over fr", which is what
   `selector_drops_descended` quantifies over. Branching frontiers
   (concurrent markers) are model 5's territory.
3. **Every re-key is a disenrollment**, so per-step reveals of the
   pre-re-key key accumulate to the full multi-key snapshot; a
   removed machine's older keys were revealed by the earlier removals.
4. **No ParentBridge / old-generation walk** — the pilot owns those;
   this theory isolates the selector-vs-chain-depth question.
5. **Grant bookkeeping carries the credential secret** (`!Cred(skC,
   frC)`, sealed to `pk(skC)`) — symbolic bookkeeping only; nothing
   secret flows anywhere the pilot's encoding did not send it.

## Privacy pairs — observational equivalence (bead auto-u8pcx; spike auto-pdvu6)

The suite's trace lemmas cannot state privacy claims — statements that
two WORLDS are indistinguishable. tamarin-prover's native diff mode
can (bi-systems via `diff(left, right)` terms, run with
`tamarin-prover --diff --prove`; `run_tamarin.py`'s
`DIFF_EXPECTATIONS` table drives it and parses the
`DiffLemma: Observational_equivalence` summary line). No
ProVerif/DeepSec backend is installed or needed; the `-m=proverif` /
`-m=deepsec` export paths remain the escalation route if a future
equivalence outgrows diff mode's mirror-based comparison.

**Pair A — one recovery code, a different recovery key in each
organization (crib §9, `idkit/recovery.py:member_recovery_key`).** The observer holds both
organizations' ledgers (genesis ids, both recovery public keys). LEFT:
one printed code produced both keys; RIGHT: two independent codes.
Verified (87 steps, 0.3 s): the two worlds are equivalent in the model,
which holds only these two keys and the genesis ids. Calibration
(`RecoveryUnlinkNoContext.spthy`): context deleted → falsified in 7
steps — both ledgers then hold the same public key.

**Pair B — sealed-store deniability (crib §24).** A dump row of a
secret vault — `<h(<pepper, name>), senc(payload, key)>` — against a
same-shaped pure-noise row. Verified (81 steps, 0.3 s): with the
pepper sealed, a dump containing a secret vault is indistinguishable
from one without. Calibration (`VaultDeniabilityPlainAddr.spthy`):
deterministic plaintext addresses → falsified in 8 steps — the
observer compares the address to the known store name.

Abstraction register:

1. **Derivations are free functions** (`mrk/2` for the HKDF-based
   `member_recovery_key`; builtin `h`/`senc` for the row) — the
   computational PRF/KDF gap is the suite's standard §5 consumption.
2. **One row stands for the dump.** §24 states row COUNT is revealed;
   the bi-system compares same-shaped rows, so count leakage is out of
   scope by construction. Multi-row dumps and pepper-compromise
   variants are future increments.
3. **The twins are the calibrations** — a twin whose equivalence
   verifies is a broken harness, exactly as for trace models.
4. **Diff-mode caveats to watch as these grow**: strict mirror-based
   bi-process comparison, no mid-trace corruption switching worlds.
   Neither bit at this scale (spike finding, tracker comment
   d75c8a17 on graph://8277c76c-ad1).

## Roadmap (tracker note graph://8277c76c-ad1; beads filed)

All twelve Tamarin models DONE (auto-loxsf, -djh2m, -cpbkf, -veal7,
-loov7, -5wpjm, -ncokx, -lythl, -9ldpx, -rjonx, -fogkg, plus the
pilot). Remaining:

1. **TLA+ side-track (auto-xtt5v)**: c6z70 settings-resolution
   discriminator + fleet-roster OR-set convergence — attacker-free
   convergence, belongs in the existing TLA+ practice, parallelizable.
2. ~~Model 6 increment: adversarial-witness split-view accountability~~
   — DONE as model 12 (auto-fogkg); cancel-suppression fraud and
   receipt-time clock-skew remain its open increments.
3. ~~Transitive frontier descent w/ induction~~ — DONE, unbounded, as
   the chain extension (auto-szsw1).
4. ~~D-006 halt/continue window~~ — DONE as model 11 (auto-rjonx).
5. ~~SAPIC+ port for equivalence properties~~ — DONE natively: the
   spike (auto-pdvu6) found tamarin's built-in diff mode sufficient,
   and the privacy pairs landed in-suite (auto-u8pcx); ProVerif/
   DeepSec export remains the escalation route.

## Model 13 — delegate-signed checkpoint (`DelegateCheckpoint.spthy`)

Bead auto-qrmlg.5; operator ruling 1 (2026-09-25) accepts a checkpoint
scope on the hot delegate; design graph://25d07566-32c. Proposed, not
built: a hot delegate with the checkpoint scope signs the advancing
checkpoint at admission; a verifier resolves the delegate key to its
grant (persona-signed, with the child's proof of possession over
genesis, issuer, child, scope and nonce — the built grant form,
ledger/fold.py:_h_delegate) and requires the granting persona in the
previous checkpointers root.

Proved: `checkpoint_unforgeable` (an accepted checkpoint was signed by
its delegate, unless that delegate or the attributed persona was
compromised first); `checkpoint_attributable` (a checkpoint an honest
delegate signed is attributed only to the persona it was minted for,
unless the delegate key was stolen); `no_attribution_without_grant`;
`signer_in_previous_checkpointers` (restriction contract, the model-10
encoding). Vacuity guards: `executable`, `stolen_delegate_witness`,
`compromised_checkpointer_witness`.

Calibration `DelegateCheckpointNoPoP.spthy` deletes the proof-of-
possession check: a compromised checkpointer publishes a grant over an
honest checkpointer's delegate public key and is attributed that
delegate's checkpoint (9-step trace).

Abstractions: the record's content (seq, prev, roots, ledger_head) is one
fresh term; the previous checkpointers root is a restriction-certified
read; TTL, revocation and the single-use nonce's replay role are out of
scope (model 10 covers delegate liveness); the record does not name its
grant — a record binding its grant's hash would move part of the
attribution defence into the record, which is unbuilt and not assumed.

## Model 14 — organization policy classes (`VaultOrgPolicyClass.spthy`)

Bead auto-r2lpw.4; decision graph://52d41773-fb9 §5.2, §5.5, §5.6,
§5.7.
Model 8 proves one person's classes; this model proves classes whose
recipients are organization members. Each member has a personal root
and an ORG persona class anchor sealed under it; the anchor derives the
member's ORG persona class recipient, whose public half the member's
`PersonaKemCredential` publishes. An organization class generation
wraps its class_key to the recipient of every class member and carries
no personal-root anchor wrap, so every route to a class key is root →
anchor record → recipient → wrap.

Scenario, one class (the secured layer of one audience, a secret
group) over four organization members: create {A, B} (g1) → write →
exclude B (g2, fresh key to A) → write → admit C with history FULL
(g2 re-wrapped to C, g1 wrapped to C: `extend_class`, §5.5, §5.7) →
write. E is an organization member never added to the audience. Every record is Out when made, so a
revealed root is that member's full snapshot of both stores.

Proved (green, 5/5):
- **`member_root_reaches_every_generation`** (exists-trace) — with no
  root revealed, each member's own browser read (root → anchor →
  recipient → wrap → class key → CEK) opens every generation minted
  while they are a class member: A g1–g2, B g1, C g2.
- **`excluded_member_forward`** (MAIN, derived Dolev-Yao) — B's root,
  even with E's, never yields the class key of g2 unless the root of a
  member of that generation fell.
- **`excluded_member_keeps_old`** (exists-trace, deliberately) — the
  §5.6 future-only non-claim, and the vacuity guard for the MAIN
  premise: B's root alone opens what was sealed under g1.
- **`late_joiner_history_full`** (exists-trace) — C's root alone opens
  content written under g1 and g2 before C's admission.
- **`subset_non_member_excluded`** — E's root never yields any class
  key of the audience unless an audience member's root fell.

Four calibrations, each deleting one rule:
- `VaultOrgPolicyClassNoMemberWrap.spthy` (A's wrap omitted from g2) →
  `member_root_reaches_every_generation` falsified: A has no route into
  g2. auto-189ri's rule that a generation wraps to every member it lists.
- `VaultOrgPolicyClassNoReseal.spthy` (g2 reuses g1's key) →
  `excluded_member_forward` falsified in 9 steps: B opens its own g1
  wrap and holds the current key.
- `VaultOrgPolicyClassNoHistory.spthy` (FULL admission re-wraps only
  the current key) → `late_joiner_history_full` falsified: C reaches g2
  but nothing sealed before the exclusion.
- `VaultOrgPolicyClassNoSubset.spthy` (g1 also wrapped to E) →
  `subset_non_member_excluded` falsified in 10 steps.

Abstraction register:

1. **HPKE seal → `aenc`**, for the anchor record, member wraps and the
   class → CEK seal; signatures (root-signed anchor record, persona-
   signed class rows, the audience-fold validity check of §5.7
   (auto-r2lpw.11)) are not modeled — class-change authority is auto-r2lpw.11 and its review is
   auto-r2lpw.5. The admitting and excluding member's `!Persona('A')`
   premises bind scope only.
2. **Storage layer public.** The storage-state wrap around each sealed
   CEK is omitted: the class-sealed CEK is Out, a strict
   over-approximation of what any organization member holding the
   storage grants sees (S9: "C … gets only the still-sealed content
   key").
3. **The persona KEM key is not modeled.** §5.3's rule that the class
   recipient is not the `PersonaKemCredential` key is a custody fact
   (the dashboard holds that key); with no wrap to it, nothing here
   could reach a class key through it.
4. **Bounded scenario:** one class, two generations, one exclusion,
   one admission, four members (`Once*` restrictions; writes and reads
   repeat). Re-admission (M8), credential rotation and orphan deletion
   are out of scope.

## Model 15 — private-group roster epochs (`VaultPrivateGroupEpoch.spthy`)

Bead auto-pguoq (B8 of epic auto-9wy3r); design of record
graph://912cc9da-fb3 §2a "Roster epochs", §4 B8. Model 14 proves the
secured layer's class keys; this model proves the roster-key layer every
private-group row is sealed under. The rule under test (§2a): "any write
for group g must be sealed under an epoch whose recipients equal managers
∪ members at the writer's frontier. If they differ, the writer first mints
a new epoch, its grants and its bridge."

Scenario: four personas — A and B, members throughout; C, a member removed
at head h2; E, an organization member never in the group. The fold is
given: roster {A, B, C} at h1, {A, B} at h2 (h2 descends from h1). One
first epoch at h1, one chained epoch (`Once*`); opens, writes, reads and
compromise repeat.

Attackers (operator's model, coordinator ruling 2026-11-02):
- **B-class**, a compromised fleet machine of any persona: every machine of
  a persona derives the same persona KEM keypair (crib §14 / D-006), so it
  holds that persona's KEM private key (`Reveal_Kem`) and reads whatever
  that member reads — the declared D-006 limit. The pool is the network:
  every row is `Out`, every honest read is `In`, so rows are injected,
  dropped, reordered and replayed at will.
- **C-class**, another organization member, including a removed one: its
  own KEM and signing keys (`Reveal_Kem` + `Reveal_Sig`) and, the pool
  being public, everything it was ever granted.
- A's own dashboard (A-class) is out of scope; its keys may still be
  revealed and every lemma names the reveals it tolerates.

How the model maps to the code:

| Code fact | Model |
|---|---|
| `private_envelope.mint_epoch` :363 — fresh R_e; statement signed by the minter's storage delegate; one grant per recipient | `Mint_First`, `Mint_Next`: `Fr(~R)`, `st = <'g', prev, recipients, cited, commit(~R), pk(sk)>`, `eid = h(<st, sign(st, sk)>)`, one `aenc(<'grant', eid, ~R>, kem_pk)` per roster member |
| `EpochStatement.epoch_id` :149 (SHA-256 of the signing input) | `eid = h(<st, sig>)` |
| `key_commitment` :185, HMAC(R_e, label) | `commit/1`, one-way, computable by any holder of R |
| `epoch_aead` :246, HKDF of R_e bound to epoch_id | `ek(eid, R)`; every non-grant row is `senc(…, ek(eid, R))` |
| `seal_grant` :272, constant-size `{epoch_id, R_e}` by anonymous HPKE | `aenc(<'grant', eid, R>, pk(kem))` |
| `bridge_body` :313, sealed under the NEW epoch, carrying R_{e-1} | `senc(<'bridge', st, sig, R_prev>, ek(eid, R))` |
| `_open_bridge` :325 + `verify_statement` :189 — epoch_id matches, signature verifies, commitment is to the R that opened it | `Open_Epoch` pattern-matches the grant's `eid` against `h(<st, sign(st, ssk)>)`, the statement's own signer key `pk(ssk)`, and `commit(R)` with the R from the grant |
| `PoolReader._try_epochs` :493 — a verified bridge teaches R_{e-1} | `Walk_Back` |
| `_roster_personas` :84 / `member_credentials` — recipients = managers ∪ members at the minter's frontier | `!Roster(h, <…>)`, one mint rule per roster size |
| `epoch_for_write` :435 prev = an authorized tip the minter holds | `Mint_Next` requires `!Holds` of an epoch passing (a), (b) and `Le(cited, h)` |
| `_authorized_epochs` :418 — `resolve_member_key(fold, signer, roster)` at the cited heads | `Write` (a): `!InRoster(cited, S), !Spk(S, spk)` |
| `_authorized_epochs` :420 — recipients = roster at the cited heads | `Write` (b): `!Roster(cited, rec)` |
| `epoch_matches(s, required)` :449 — recipients = roster at the WRITER's frontier | `Write` (c): `!Roster(h, rec)` |
| `fold_at(cited_heads)` succeeds only for heads the writer holds | `Write`: `!Le(cited, h)` |
| `emit` / `seal_under_epoch` — the content row | `Write`: `Out(senc(<'content', ~m>, ek(eid, R)))` |
| the fold (B1) | `Charter`, `Remove_C`: rosters per head, given |

Proved (green, 8/8; about 4.5 min in the toolchain container):
- **`open_sources`** (`[sources]`, proof-search typing): a key a reader
  accepts is an honest mint's for that epoch, or already known to the
  adversary together with the epoch id.
- **`executable`** (exists-trace): first epoch minted and written under,
  C reads; C removed; next epoch at h2 minted and written under, B reads
  it and walks its bridge back to the first epoch. No compromise.
- **`removed_member_no_post_removal_epoch_key`** (MAIN): an epoch minted
  at a frontier whose roster excludes C never reaches C — with C's and
  E's KEM and signing keys and the whole pool — unless A's or B's KEM key
  fell.
- **`non_member_no_epoch_key`**: any epoch's key is known only if the KEM
  key of a roster member at its minting frontier fell.
- **`forged_epoch_never_written_under`**: every write at frontier h is
  sealed under an epoch an honest member minted at h, unless a member of
  h's roster had its signing key fall. A removed C, or a forger who knows
  the group id but no member key, never gets a write sealed under a
  statement of theirs.
- **`non_member_no_content`**: content written at frontier h is known only
  if a member of h's roster had its KEM or signing key fall.
- **`removed_member_keeps_old`** (exists-trace, deliberately): C's own
  KEM key alone opens what was written under the h1 epoch — the §3
  non-claim, and the vacuity guard for the MAIN premise.
- **`stale_frontier_writer_reaches_removed`** (exists-trace,
  deliberately; coordinator ruling R3): a member whose frontier has not
  yet received C's removal writes AFTER it under an epoch that still
  includes C, and C reads it. The guarantee is relative to the writer's
  frontier, not to the moment of removal — the concurrent-revoke residue.

Four calibrations, each deleting one code check. `run_tamarin.py` proves
only the lemmas whose result is sound in each (`PROVE_LISTED_ONLY`): a
`[reuse]` lemma is assumed by every later lemma whether it holds or not,
so after a calibration falsifies one, a later "verified" proves nothing
and is not run. A falsification is a concrete trace and stands either way.

| Calibration | Deleted (code) | Falsified (trace length) |
|---|---|---|
| `VaultPrivateGroupEpochNoFrontierMatch.spthy` | Write (c), `epoch_matches` against the writer's frontier (private_domain.py:449) | `forged_epoch_never_written_under` (11 steps): after C's removal A writes under an h1-authorized epoch C holds |
| `VaultPrivateGroupEpochNoSignerAuthority.spthy` | Write (a), `resolve_member_key` at the cited heads (:418) | `forged_epoch_never_written_under` (21 steps): a non-member signs a statement naming the right roster and grants its own key — the roster-matching forgery of auto-sngit |
| `VaultPrivateGroupEpochBridgeForward.spthy` | adds the new key sealed under the PREVIOUS epoch (the bridge direction of `mint_epoch` reversed) | `removed_member_no_post_removal_epoch_key` (9 steps), and `non_member_no_epoch_key` |
| `VaultPrivateGroupEpochGrantToOrg.spthy` | grants to an org member outside the roster (`_roster_personas` / `member_credentials`) | `non_member_no_epoch_key` (5), `non_member_no_content` (10), and `removed_member_no_post_removal_epoch_key` (7; it tolerates only A's and B's reveals) |

Every calibration still verifies `open_sources`, `executable`,
`removed_member_keeps_old` and `stale_frontier_writer_reaches_removed`.

Key commitment, stated plainly. Deleting the commitment check (the
reader no longer requires `commit(R)` in the statement to match the R
that opened it; ad-hoc probe, not in the harness) leaves `open_sources`,
`executable`, `removed_member_no_post_removal_epoch_key`,
`non_member_no_epoch_key` and `forged_epoch_never_written_under`
verified; `non_member_no_content` did not terminate in 300 s there, so
for content the probe is inconclusive, not a proof. Against B- and C-class
attackers the commitment is not what excludes anyone: the S_e signature,
the epoch_id hash over the statement, and the three Write checks do.
What it adds beyond the signature is binding the signed statement to ONE
roster key: without it, a party that knows an epoch's statement (its
recipients, or a fleet machine of one) can grant another recipient a key
of its own choosing for that epoch, and that recipient seals under a key
the rest of the roster does not hold — a split, an availability and
attribution property, not confidentiality. Whether to keep it is the
coordinator's decision.

Abstraction register:

1. **The fold is given.** Rosters per head are facts (`Charter`,
   `Remove_C`); the fold's own correctness (cascade, concurrent revoke,
   admin rules) is B1's and the TLA+ side-track's. Heads are public
   constants — an over-approximation: real heads include private event
   ids, sealed in the pool.
2. **Delegate chains → the member's own signing key.** `resolve_member_key`
   walking delegation edges is model 10's result.
3. **Perfect primitives.** HPKE → `aenc`, ChaCha20-Poly1305 → `senc`,
   SHA-256 → `h`, HMAC → `commit`, HKDF → `ek`. Bucket padding, the fresh
   curve point every row begins with and kind indistinguishability (D4)
   are a privacy property, outside these trace lemmas.
4. **Storage layer public.** A content row's plaintext stands for what
   the epoch protects; the storage-generation layer inside (B3) is not
   modeled — the same over-approximation as model 14 item 2.
5. **Bounded scenario.** One group, rosters of three and two, one
   removal, one chained epoch, no newcomer (a newcomer is granted the
   current epoch and walks back through history by design, so "only the
   roster at the minting frontier learns R" holds here because h2's
   roster ⊆ h1's). Re-admission and credential rotation are out.
6. **One key per epoch per reader.** `PoolReader._learn` keeps the first
   key it sees for an epoch id, and `PrivateView._epoch_key` :424 returns
   the key of the first reader (KEM credential) that holds the id, which
   need not be the reader whose bridge verified. The model seals under
   the key that verified the statement. Under B- and C-class attackers
   the difference cannot leak (planting a key needs the epoch id, known
   only to the epoch's recipients); recorded, not modeled.
7. **Heuristic.** `heuristic: i`: the default ranking loops on
   `executable` and `non_member_no_content`. Tamarin's derivation-check
   lint times out at its default 5 s on these theories; it is a
   wellformedness lint, not a proof result.

## Model 16 — private-group pool-row deletion (`VaultPrivateRowDeletion.spthy`)

Mechanism specified by the operator and relayed by the vault coordinator
(host-1020-220308, 2026-11-03); design only, no production code. Design of
record graph://912cc9da-fb3 (the deletion lock); registry entries
`private_group_roster_key`, `private_delete_root`,
`pool_row_deletion_seed`, `pool_row_deletion_signing_key`, mutations
`group.delete_row`, `group.delete`.

The mechanism (R_e roster key of epoch e, s the pool row key, G the
genesis id):

| Step | Mechanism | Model |
|---|---|---|
| 1 | D_e = HKDF(R_e, salt="", info="autonomy/private-delete/v1") | `droot(R)`, free (one-way) function |
| 2 | seed_s = HKDF(D_e, salt=s, info="row"); (sk_s, pk_s) = Ed25519.KeyGen(seed_s); row = {s, Seal(R_e, body), del: pk_s} | `Write`: `<~s, senc(…, ek(eid, R)), pk(rowseed(droot(R), ~s))>` |
| 3 | a holder of R_e signs "autonomy/private-delete/v1" \|\| G \|\| s | `Sign_Delete`: any persona holding a key for the epoch signs for any row key the pool names |
| 4 | any receiver accepts iff Verify(stored_row.del, m, sig); deletes, records, forwards | `Store_Row` (first row per key per receiver) + `Accept_Tombstone` (`Eq(verify(…), true)`, then `Out`) |
| 5 | deleting a group = step 3 for every row | `executable_group_delete` |

Scenario: A, B members throughout; C a member of e1 = {A, B, C} removed
before e2 = {A, B}; E an organization member never in the group. The
removal record is the first row of e2 (`private_domain.emit_event` seals
an event under the epoch of the roster it produces). Attackers, all at
once: the pool is the network (every row and tombstone `Out`, every
replicated input `In` — injection, replay, forwarding by a compromised
machine); E with its own keys; C with every key it ever held (hence every
R_e of its epochs); any member machine (`Reveal_Kem`); any D_e and any
sk_s handed out (`Reveal_DeleteRoot`, `Reveal_RowKey`).

Proved (green, 8/8, about 9 s):
- **`executable`**, **`executable_group_delete`** (exists-trace): an
  honest write then delete at a non-member receiver; a remaining member
  deletes an e1 row and e2's removal record. No compromise.
- **`roster_key_one_way`** (`[reuse]`): an epoch's R_e is known only if
  the KEM key of a member of its roster fell — with every D_e and sk_s
  published. Guard **`leaks_fire_without_roster_key`**: the attacker does
  learn D_e and a row key with no KEM key revealed.
- **`deletion_authentic`** (MAIN): a row written under e is deleted by any
  receiver only if a holder of that very R_e signed its tombstone, or a
  roster member of e had its KEM key fall (a removed member of e
  included), or e's D_e or that row's own sk_s was handed out. Another
  row's leaked key is not enough.
- **`removed_member_cannot_delete_forward`**: no row of e2 is deleted
  except by A's or B's signature, their machines falling, or e2's deletion
  material handed out — against C's and E's keys and the whole pool.
- **`removal_record_survives_removed`**: the same for the row announcing
  C's removal.
- **`removed_member_deletes_old`** (exists-trace, deliberately): C, after
  removal, deletes A's e1 row with only its own key. Deletion power over an
  epoch is not revoked by removal, as reading is not (§3) — the non-claim,
  and the vacuity guard for the forward lemmas.

Calibrations (each runs in full: the only `[reuse]` lemma,
`roster_key_one_way`, verifies in all three):

| Calibration | Changed | Falsified (trace length) |
|---|---|---|
| `…NoVerify` | `Accept_Tombstone` without the `Eq(verify)` check | `deletion_authentic` (10), forward (10), removal record (9) |
| `…GroupSecret` | D from a charter-time group secret sealed to A, B, C, never rotated | forward (14: honest C signs for e2's removal record), `deletion_authentic` (14), removal record (13); `leaks_fire_without_roster_key` has no trace (D is no longer droot(R_e)) |
| `…NoSalt` | seed = HKDF(D_e, info="row"), one key per epoch | `deletion_authentic` (13: the leaked key of the removal record's sibling row deletes it), forward (13), removal record (12) |

Unlinkability (`VaultPrivateRowDeletionUnlink.spthy`, diff mode, 1229
steps, about 4 s): a non-member holding two rows' keys, both locks, both
tombstones and one row's sk_s cannot tell whether the rows share an epoch
(LEFT: one D_e; RIGHT: two). The no-salt twin is falsified in 8 steps (one
lock for both). Stated plainly what it cannot state: it compares two rows,
not a pool, and bytes, not traffic. Which tombstones arrive together, and
when, is outside the symbolic model — a group deletion's burst of
tombstones names its rows as one group's whatever the locks hide. Row
ciphertexts are left out (their indistinguishability is the envelope's
padding and fresh point, D4, not this mechanism's).

Abstraction register:

1. **Epoch authorization consumed from model 15.** A persona opens any
   grant the pool delivers to it, a forged key included, but an honest
   write is sealed only under an epoch an honest mint made for the
   writer's roster (`forged_epoch_never_written_under`). Statements,
   signatures and frontiers are not re-modelled.
2. **HKDF → free functions, Ed25519 → builtin signing.** One-wayness of
   `droot`/`rowseed` is the symbolic absence of a destructor; the
   computational PRF gap is the suite's standard §5 consumption.
3. **First row wins per receiver and key** (`once_store`). A second row
   under a stored key is not stored over the first. An attacker that
   delivers its own row under an honest key FIRST can later delete its own
   row at that receiver — an availability race on a random 32-byte key the
   attacker learns only once the honest row is public; the honest row is
   then never stored there. Recorded, not a deletion of the honest row.
4. **Tombstone before row, row after tombstone** (hold or drop; resurrect
   or refuse) are left to the implementation; the model's receiver deletes
   only a row it stores.
5. **Bounded scenario**: one group, two epochs, one removal; rows, signs,
   receivers and reveals repeat.

## Model 17 — removal rewrites a private group (`VaultPrivateGroupRewrite.spthy`)

Operator ruling 2026-11-03, relayed by the vault coordinator
(host-1020-220308): a member removed from a private group who stays in the
organization must lose the authority to delete the group's rows, not the
ciphertext they already hold. The removal therefore rewrites the group:
a new epoch key and deletion root sealed only to the remaining members;
every live row re-sealed under the new epoch with a fresh row key and a
new lock; every old row deleted with its old lock once its copy exists.
Design of record graph://912cc9da-fb3 §2(i), decision graph://cf0d6b23-7ee; design only.

The model is model 16 with two rules added and content recorded on rows:

| Rule | Mechanism |
|---|---|
| `Rewrite_Row` | after the removal, a holder of R_e1 and R_e2 re-seals one live e1 row under e2: fresh row key s2, the same plaintext (so the same signed record, entry and digest), lock pk(rowseed(droot(R_e2), s2)) |
| `Rewrite_Delete_Old` | the old row's tombstone, signed with its old lock, only after its copy exists |
| `Member_Read` | a member reads a content row of an epoch it holds |

Both rules repeat without bound: the rewrite is a reconciliation any holder
of both keys may run again, which is how a ceremony that stops halfway, or
an offline member's late row under the old epoch, is finished.

Proved (green, 7/7, about 64 s):
- **`executable_rewrite`** (exists-trace): A writes m under e1; C removed;
  the row is copied under e2 and the old row deleted at a receiver; B reads
  m from the copy. No compromise.
- **`rewritten_rows_beyond_removed`** (MAIN): every row the removal leaves
  holding live content is deleted on any replica only by A's or B's
  signature, their machines falling, or e2's deletion material (or that
  row's key) handed out — never by C, with every key C ever held, the
  outsider E and the whole pool.
- **`delete_after_copy`**, **`copy_is_same_content`**: contract checks of
  the two rules (stated, not derived).
- **`roster_key_one_way`** (`[reuse]`): model 16's, here e2's key reaches
  only A or B.
- **`removed_member_keeps_old_content`** (exists-trace, deliberately): C
  still knows what it was granted — by the ruling, ciphertext handed out
  earlier need not be taken back.
- **`removed_member_deletes_stale_copy_only`** (exists-trace,
  deliberately): until the rewriter's tombstone arrives, C can delete the
  OLD row at a replica after its copy exists; the copy survives.

| Calibration | Changed | Falsified (trace length) |
|---|---|---|
| `…NoRewrite` | removal writes only the new epoch and its record; each e1 row stays the live row (`Keep_Row`) | `rewritten_rows_beyond_removed` (10: C's own e1 key deletes A's row). The exists-trace lemmas about a copy have no trace — no copy exists |
| `…OldLock` | copies sealed under R_e2 but locked from D_e1 | `rewritten_rows_beyond_removed` (14: C deletes the copy) |

**The organization revoke as the trigger** (operator ruling 2026-11-05,
OQ3 = (b)): removing C from the organization rewrites every private group C
was in, exactly as a removal from the group. The registry stops C's own
sync, but a tombstone signed with C's old lock is valid from any source, so
a remaining member or any replica can relay it; the model's In is that
relay. `VaultPrivateGroupRewriteOrgRevoke.spthy` is model 17 with the
trigger changed — the revoke writes no record into the group, and e2 is
minted by a remaining member's first reconciliation
(`Mint_E2_After_Revoke`) — and verifies all 7 lemmas (about 58 s). Its
calibration `…OrgRevokeNoRewrite` (the rule before the ruling: an
organization revoke rewrites nothing) falsifies
`rewritten_rows_beyond_removed` in 10 steps (about 5 s).

What it does not state, plainly. Completeness — that every live row is
eventually rewritten — is a liveness property trace lemmas cannot state;
the MAIN lemma covers every row the rewrite leaves live, and the
reconciliation rule (any member re-seals any live row it finds under a
stale epoch) is what makes the set complete, to be tested at L2. Rows of
kinds other than content (events, key control, class generations) share
the content row's mechanism and are not modelled separately; grants and
bridges carry no lock in models 16 and 17. Content validity after the
rewrite (a copy keeps its chain entry because its digest is unchanged) is
graph://bcb3e06d-a57's rule, not modelled here.

## Model 18 — content-granting roles (`VaultContentGrantingRole.spthy`)

Bead auto-yhsbs.8; operator's option A (2026-11-20); contract
graph://bb971a32-ed1 §4 "content-granting role"; decision
graph://d8214670-eb6 §7.4. `role.define` carries `content_granting`
(absent = true). A member is a reader of the organization's storage
domain only if at least one role it holds grants
(`storagekit.credentials.domain_member_keys`, the fold's
`_member_keys_at`). Grant provisioning, credential acceptance and the
commit threshold read that set.

No earlier model names a role: each treats every organization member as
a reader. The new rule only removes members from the reader set, and no
earlier lemma depends on it, so every one of them stands unchanged; this
model proves the new claim on its own.

Scenario (the fold, given): role `member` grants, role `host` withholds.
A holds {member} and provisions. H holds {host} only (a host service).
M holds {host, member}. Every grant and content row is Out, and
`Reveal_Kem` gives any member's KEM private key. H publishes a KEM
credential, which is conservative: the attacker gets a key nobody should
seal to.

Proved (green, 6/6):
- **`non_granting_member_never_obtains_vault_key`** (MAIN, derived
  Dolev-Yao): the vault generation secret is never known to the
  attacker, H's key revealed included, unless a reader's (A's or M's)
  key fell.
- **`non_granting_member_reads_no_content`**: no row written under the
  organization's generation reaches the attacker under the same
  condition.
- **`non_granting_member_never_provisioned`**: provisioning never seals
  a grant to H.
- **`non_granting_member_opens_nothing`**: H never opens a grant of the
  organization's generation unless a reader's key fell (whoever holds G
  can seal it to any public key).
- **`executable`** (exists-trace): A and M each read a row the other
  wrote, with no reveals.
- **`one_granting_role_suffices`** (exists-trace; the vacuity guard for
  MAIN): with H's and M's keys revealed and A's not, the attacker learns
  G through M. M holds the withholding role too, and is still a reader.

Calibration `VaultContentGrantingRoleNoWithhold.spthy` (Provision reads
no role definition, version one) falsifies all four host lemmas; the
exists-trace lemmas stay verified.

Abstraction register:
1. **HPKE → `aenc`**. G stands for every storage generation; the re-key
   is model 1's subject.
2. **One fold head.** Role definitions and held roles are fixed. A role
   version that turns `content_granting` off is a loss head (a
   contraction, re-keyed as a removed scope is); that is fold logic,
   tested in the ledger suite and not modelled here.
3. **Grant authenticity is not modelled.** The attacker can seal a grant
   of its OWN key to H's public key. The content and open lemmas
   therefore quantify over the organization's generation only. Signer
   resolution is model 10's subject.

