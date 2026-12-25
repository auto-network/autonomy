"""The deterministic fold — the ledger's security policy.

The fold turns a DAG of signed events into an authority state. Its output
is a pure function of the event set: replicas holding the same events
compute identical state no matter what order events arrived in (L1).

Three layers, from the spec (§3):

**1. Issuance validity (per event, causal-ancestry only).** An event is
valid iff its author held the required authority *in the state derived
from the event's own causal ancestry*. An overreaching delegate/invite
(L2), an unauthorized revoke, a claim against a dead invite — all are
marked invalid and inert; they stay in the DAG (replicas must exchange
them to converge) but never have effects.

**2. Revocation (safety-biased, L3).** A revocation kills targets that are
*causally ancestral or concurrent* to it — so a revoke racing a grant
always wins, in every replay order — while an explicit re-grant issued
causally *after* the revoke survives (L4 "re-grants are explicit").
Additionally, a grant whose author's supporting authority was broken by a
*concurrent* revocation is permanently void: it does not spring back to
life if its author is later re-granted. Equal-rank conflicts (two
concurrent claims of one invite, concurrent role.define at one version,
concurrent rotations) break deterministically by event hash.

**3. Liveness / cascade (L4).** Standing authority (delegations, unclaimed
invites) is live only while a chain of live grants connects it to the root
lineage — revoking a delegation silently de-authorizes every descendant
that lacks another live path. Facts (memberships, role grants) persist
once established: they die only by explicit revocation or by losing a
race, never because their granter was later demoted (the sponsor trail is
provenance, not a liveness dependency).

Roles carry scopes: holders of a role hold its ``scope_set`` (non-
delegable) via their current persona key. To keep that attenuation-only,
``role.define`` requires the definer's *delegable* authority to cover the
role's scope set (L2 applies to role definitions like any other hop).
"""

from __future__ import annotations

import hashlib
import heapq
import sys
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Dict, FrozenSet, List, Optional, Tuple

from tools.network.idkit import canonical_json, verify_signature
from tools.network.idkit.errors import IdkitError

from .events import (
    Event,
    KEM_CREDENTIAL_DOMAIN,
    approval_signing_input,
    delegate_proof_input,
    rotate_continuity_input,
    rekey_continuity_input,
    rekey_recovery_input,
    rotate_recovery_input,
)
from .ledger import Ledger
from .scopes import (
    UNIVERSE,
    attenuates,
    covered_subset,
    self_delegable_exact,
    set_covers,
)

# Stable invalidity reasons (pinned by tests).
R_SCOPE_ESCALATION = "scope-escalation"
R_NOT_REDELEGABLE = "not-redelegable"
R_DELEGATE_UNPROVEN = "delegate-unproven"
R_DELEGATE_NONCE_REUSED = "delegate-nonce-reused"

R_REVOKE_UNAUTHORIZED = "revoke-unauthorized"
R_REVOKE_BAD_TARGET = "revoke-bad-target"
R_REVOKE_NOT_IN_ANCESTRY = "revoke-target-not-in-ancestry"
R_ROLE_DEFINE_UNAUTHORIZED = "role-define-unauthorized"
R_ROLE_DEFINE_OVERREACH = "role-define-overreach"
R_ROLE_UNDEFINED = "role-undefined"
R_ROLE_GRANT_UNAUTHORIZED = "role-grant-unauthorized"
R_ROLE_REVOKE_UNAUTHORIZED = "role-revoke-unauthorized"
R_INVITE_OVERREACH = "invite-overreach"
R_INVITE_SPONSOR_MISMATCH = "invite-sponsor-mismatch"
R_INVITE_NOT_IN_ANCESTRY = "invite-not-in-ancestry"
R_INVITE_DEAD = "invite-dead"
R_INVITE_EXPIRED = "invite-expired"
R_INVITE_ALREADY_CLAIMED = "invite-already-claimed"
R_INVITE_EXHAUSTED = "invite-exhausted"
R_CLAIM_WRONG_KEY = "claim-wrong-key"
R_CLAIM_NOT_PERSONA = "claim-not-persona"
R_CLAIM_BAD_TOKEN = "claim-bad-token"
R_CLAIM_BAD_CREDENTIAL = "claim-bad-credential"
R_CREDENTIAL_BAD = "credential-bad"
R_CREDENTIAL_UNAUTHORIZED = "credential-unauthorized"
R_CREDENTIAL_PUBLISHED = "credential-recipient-already-published"
R_CREDENTIAL_NOT_UPGRADE = "credential-not-an-upgrade"
R_PERSONA_EXISTS = "persona-exists"
R_APPROVAL_BAD = "bad-approval"
R_APPROVAL_MISSING = "approval-missing"
R_ADMISSION_BAD_CLAIM = "admission-bad-claim"
R_ADMISSION_POSITION = "admission-claim-position"
R_ADMISSION_UNAUTHORIZED = "admission-unauthorized"
R_ADMISSION_AFTER_REMOVAL = "admission-after-removal"
R_UNKNOWN_PERSONA = "unknown-persona"
R_REKEY_WRONG_KEY = "rekey-wrong-key"
R_REKEY_UNAUTHORIZED = "rekey-unauthorized"
R_REKEY_REVOKED_KEY = "rekey-revoked-key"
R_NOT_ROOT = "not-root"
R_ROTATE_WRONG_OLD = "rotate-wrong-old"
R_BAD_CONTINUITY = "bad-continuity"
R_RECOVERY_EQUALS_ROOT = "recovery-equals-root"
R_RECOVERY_NOT_ENROLLED = "recovery-not-enrolled"
R_RECOVERY_SIG_BAD = "recovery-sig-bad"
R_RECOVERY_CONTINUITY_MISSING = "recovery-continuity-missing"
R_BAD_RECOVERY_CONTINUITY = "bad-recovery-continuity"
R_RECOVERY_NOT_DECLARED = "recovery-continuity-not-declared"
R_CHECKPOINT_UNAUTHORIZED = "checkpoint-unauthorized"
R_KEY_EPOCH_UNAUTHORIZED = "key-epoch-unauthorized"
# Secret-group events (decision note graph://52d41773-fb9 §5.7, §7.1).
R_GROUP_BAD_RECORD = "group-bad-record"
R_GROUP_AUTHOR_NOT_MEMBER = "group-author-not-member"
R_GROUP_ADMIN_NOT_MEMBER = "group-admin-not-member"
R_GROUP_UNKNOWN_CHARTER = "group-unknown-charter"
R_GROUP_UNAUTHORIZED = "group-unauthorized"
#: A content entry whose signer or author is not one group member at the
#: entry's own ancestry (auto-9wy3r.1).
R_GROUP_CONTENT_NOT_MEMBER = "group-content-not-member"
#: A public charter: residue of the retired public placement
#: (graph://912cc9da-fb3 §2g), kept on the ledger and inert in the fold.
R_GROUP_PUBLIC_RETIRED = "group-public-placement-retired"

INVITE_LIVE = "live"
INVITE_CLAIMED = "claimed"
INVITE_REVOKED = "revoked"
INVITE_DEAD = "dead"
INVITE_EXPIRED = "expired"
#: A multi-use (max_uses > 1) invite whose surviving claims have reached its
#: bound. Single-use invites keep INVITE_CLAIMED at their bound (byte-identical
#: to pre-multi-use behavior); both are terminal and rank at the same tier.
INVITE_EXHAUSTED = "exhausted"

SCOPE_ROLE_DEFINE = "role:define"
SCOPE_CHECKPOINT = "checkpoint"


def scope_role_grant(role: str) -> str:
    return f"role:grant:{role}"


def admitting_approvers(approver_keys, *, root, sponsor, role, holds) -> frozenset:
    """The distinct approvers that count toward admitting a claim: root,
    the invite's sponsor (vouch counts as one — D16), or a holder of
    ``role:grant:<role>`` per the *holds(key, scope)* callable."""
    return frozenset(
        key
        for key in approver_keys
        if key == root or key == sponsor or holds(key, scope_role_grant(role))
    )


def claim_requirement_status(
    *, requires, key_bound, approver_keys, threshold, root, sponsor, role, holds
) -> tuple:
    """``(have, need)`` under the claim-acceptance rule; admitted when
    ``have >= need``.

    THE single source of the acceptance core (B6 bearer safety, sponsor,
    admin-ack, D16 threshold counting): ``_check_approvals`` applies it
    at fold time and ``LedgerStore.evaluate_pending_claim`` applies it
    to a staged body with merged approvals, so route-side readiness can
    never drift from the fold's verdict. ``need`` is the TOTAL required
    count (the "N of M" view); a key-bound ``self`` claim needs zero.
    """
    if requires == "self" and key_bound:
        return (0, 0)  # a key binding establishes the redeemer (B6)
    if requires == "sponsor":
        return (1 if sponsor in approver_keys else 0, 1)
    # admin-ack, and any TOKEN-bound claim (bearer safety): threshold
    # distinct approvers from {root, sponsor, role:grant holders}.
    admitting = admitting_approvers(
        approver_keys, root=root, sponsor=sponsor, role=role, holds=holds
    )
    return (len(admitting), threshold)


def scope_invite(role: str) -> str:
    return f"invite:{role}"


# -- internal records ----------------------------------------------------------


@dataclass(frozen=True)
class _Grant:
    id: str
    author: str
    child: str
    scopes: FrozenSet[str]
    can_redelegate: bool
    expiry: Optional[int]
    by_root: bool
    hlc_ts: int


@dataclass(frozen=True)
class _Revoke:
    id: str
    author: str
    target_event: Optional[str]
    target_key: Optional[str]


@dataclass(frozen=True)
class _RoleDef:
    id: str
    name: str
    version: int
    scope_set: FrozenSet[str]
    claim_requires: str
    #: Resolved static approver count (D16 tagged value; v1 = static only).
    approver_threshold: int = 1
    #: Whether holding the role makes a member a content reader (contract §4).
    content_granting: bool = True


@dataclass(frozen=True)
class _RoleGrant:
    id: str
    author: str
    persona: str
    role: str
    by_root: bool


@dataclass(frozen=True)
class _RoleRevoke:
    id: str
    persona: str
    role: str


@dataclass(frozen=True)
class _Invite:
    id: str
    author: str
    role: str
    invite_pub: Optional[str]
    token_hash: Optional[str]
    expiry: int
    by_root: bool
    #: How many members this invite may admit. Absent on the event means 1
    #: (every legacy invite is single-use, byte-identically). Only token_hash
    #: invites may exceed 1 (the validator refuses max_uses with invite_pub).
    max_uses: int = 1


@dataclass(frozen=True)
class _Claim:
    id: str
    invite_ref: str
    persona_pub: str
    hlc_ts: int
    kem_credential: Optional[dict] = None
    #: The member's enrolled recovery key (auto-c3yl1), or None under policy
    #: "none". Authorises the third door on member.rekey.
    recovery_pub: Optional[str] = None
    #: The claim's open ``profile`` object as signed ({} when it carried
    #: none). The fold does not interpret it (auto-yhsbs.2).
    profile: Optional[dict] = None


@dataclass(frozen=True)
class _Rekey:
    id: str
    persona: str
    old_pub: str
    new_pub: str
    self_authorized: bool  # signed by the old key itself (not root)


@dataclass(frozen=True)
class _Rotation:
    id: str
    old_pub: str
    new_pub: str


# -- public views ---------------------------------------------------------------


@dataclass(frozen=True)
class RoleDefView:
    name: str
    version: int
    scope_set: tuple
    claim_requires: str
    event_id: str
    approver_threshold: int = 1
    content_granting: bool = True


@dataclass(frozen=True)
class MemberView:
    persona: str  # persona id == the persona_pub bound at claim time
    current_key: str
    roles: tuple
    sponsor: str
    claim_id: str
    invite_id: str
    #: The claim-carried KEM credential; None when absent or implicitly
    #: retired by a rekey (validity follows the current signing key, §5).
    kem_credential: Optional[dict] = None
    #: The member's claim's ``profile``, a copy ({} when it carried none):
    #: open data the claimant wrote, never authority. A host's names its
    #: address in the organization ({kind, machine_id, serving_pub},
    #: auto-yhsbs.2); being a host is the role, never this field. Not in
    #: :meth:`FoldState.fingerprint`: ``claim_id`` there already fixes it.
    profile: dict = field(default_factory=dict)


@dataclass(frozen=True)
class GroupView:
    """One chartered secret group at a frontier (``storagekit.groups``).

    ``events`` are the group's valid add/remove records still in effect;
    ``loss_heads`` the contractions a write to its domain must cover: the
    organization's plus the group's valid removals, maximal under ancestry.
    A group whose membership is empty stays listed: that is an orphan, and
    there is no group-delete event.
    """

    group_id: str
    charter: object  # storagekit.groups.GroupCharter
    charter_event_id: str
    domain_id: str
    events: tuple
    loss_heads: tuple


class FoldState:
    """The folded authority state at a set of heads. Read-only."""

    def __init__(self, folder: "_Folder"):
        ctx = folder.ctx
        self._folder = folder
        self.heads: tuple = folder.heads
        self.org: str = folder.org
        self.genesis_id: str = folder.genesis_id
        self.root: str = folder.root_at(ctx)
        self.lineage: tuple = tuple(folder.lineage_at(ctx))
        self.valid: Dict[str, bool] = dict(folder.valid)
        self.reasons: Dict[str, str] = dict(folder.reasons)
        held, deleg = folder.authority(ctx, ref_ts=folder.now)
        self._held = held
        self._deleg = deleg
        self.role_defs: Dict[str, RoleDefView] = {
            name: RoleDefView(
                name=d.name,
                version=d.version,
                scope_set=tuple(sorted(d.scope_set)),
                claim_requires=d.claim_requires,
                event_id=d.id,
                approver_threshold=d.approver_threshold,
                content_granting=d.content_granting,
            )
            for name, d in folder.role_defs_at(ctx).items()
        }
        members, persona_roles = folder.members_at(ctx)
        self.members: Dict[str, MemberView] = {}
        for pid, rec in members.items():
            claim, invite, current_key = rec
            self.members[pid] = MemberView(
                persona=pid,
                current_key=current_key,
                roles=tuple(sorted(persona_roles.get(pid, frozenset()))),
                sponsor=invite.author,
                claim_id=claim.id,
                invite_id=invite.id,
                kem_credential=(folder.credential_at(claim, ctx)
                                if current_key == pid else None),
                profile=dict(claim.profile or {}),
            )
        self._bare_roles = {
            pid: tuple(sorted(roles))
            for pid, roles in persona_roles.items()
            if pid not in members
        }
        self.invites: Dict[str, str] = folder.invite_statuses(ctx)
        #: Per-invite use accounting {id: {max_uses, used, remaining}} — how the
        #: Membership projection renders remaining capacity of a multi-use link.
        self.invite_uses: Dict[str, dict] = folder.invite_capacities(ctx)
        self.checkpoints: tuple = folder.checkpoints_at(ctx)
        self.loss_heads: tuple = folder.loss_heads_at(ctx)
        #: Chartered secret groups by group id (graph://52d41773-fb9 §7.1).
        self.groups: Dict[str, GroupView] = folder.groups_at(ctx, self.loss_heads)
        self.delegation_parents: Dict[str, tuple] = folder.delegation_parents_at(ctx)
        #: Private-group content entries in effect here (auto-9wy3r.1):
        #: event id -> (group id, digest, signer, member key).
        self.group_contents: Dict[str, tuple] = folder.group_contents_at(ctx)

        # Backward key resolution (auto-7c7po): every key a persona has ever
        # validly held, from the rekey continuity chain the folder already
        # computed. A valid claim binds the persona id itself; every VALID and
        # ALIVE rekey binds its new_pub — including a rekey that lost a
        # concurrent race (its continuity signature is a genuine statement
        # that the persona controlled the key; only current_key follows the
        # winner), and excluding a self-authorized rekey that lost to the
        # revocation of its authorizing key (_rekey_alive — there the binding
        # never held). Sorted iteration + setdefault makes the theoretical
        # collision (one key continuity-signed for two personas at once)
        # resolve identically in every store. Membership and continuity never
        # consult ref_ts, so this maps caches safely with the heads-keyed
        # view; delegation authority does and must not.
        key_personas: Dict[str, str] = {}
        claimed = set()
        for cid in sorted(folder.claims):
            claim = folder.claims[cid]
            if cid in ctx and folder.valid[cid]:
                key_personas.setdefault(claim.persona_pub, claim.persona_pub)
                claimed.add(claim.persona_pub)
        #: Every persona with a valid claim at these heads, removed members
        #: included: everyone who was ever a member of the organization.
        self.claimed_personas: frozenset = frozenset(claimed)
        for rid in sorted(folder.rekeys):
            rekey = folder.rekeys[rid]
            if (
                rid in ctx
                and folder.valid[rid]
                and folder._rekey_alive(rekey, ctx)
            ):
                key_personas.setdefault(rekey.new_pub, rekey.persona)
        self._key_personas = key_personas
        self._revoked_keys = frozenset(
            r.target_key
            for r in folder._kills(ctx)
            if r.target_key is not None
        )

    # -- queries ---------------------------------------------------------------

    def authority(self, key: str) -> frozenset:
        """Scope patterns *key* currently holds (root holds ``{'*'}``)."""
        return self._held.get(key, frozenset())

    def authority_map(self) -> Dict[str, frozenset]:
        """Every key with any held authority → its scope patterns (the
        live-key set; projection layers read this)."""
        return {k: frozenset(v) for k, v in self._held.items() if v}

    def delegable_map(self) -> Dict[str, frozenset]:
        return {k: frozenset(v) for k, v in self._deleg.items() if v}

    @property
    def bare_roles(self) -> Dict[str, tuple]:
        """Role grants to keys that are not claimed member personas."""
        return dict(self._bare_roles)

    def delegable(self, key: str) -> frozenset:
        """Scope patterns *key* may re-delegate."""
        return self._deleg.get(key, frozenset())

    def persona_for_key(self, key: str) -> Optional[str]:
        """The stable persona that held *key*, or ``None`` for no binding.

        Answers "was this ever this persona's key", never "is it their
        current key" — continuity verifies the past, currency authorizes
        the present, and a caller asking the second question compares
        against ``members[persona].current_key``. ``None`` is an ordinary
        answer (a key the ledger has never seen), not an error. Verification
        resolves a member key through here; a DELEGATE key resolves upward
        through :attr:`delegation_parents` first, which is deliberately a
        separate, public view.
        """
        return self._key_personas.get(key)

    def key_revoked(self, key: str) -> bool:
        """Whether *key* ITSELF is revoked — independent of membership and
        of key strategy.

        A key revocation leaves ``members`` intact and suppresses the key
        only inside ``authority()``, so a membership check cannot see it.
        Needed together with :meth:`persona_for_key` by the same caller: a
        boundary holding one without the other passes rows signed by a
        compromised key belonging to a member in good standing. A revoked
        key still RESOLVES to its persona — what it signed stays
        attributable — the two facts are independent.
        """
        return key in self._revoked_keys

    def holds(self, key: str, scope: str) -> bool:
        return set_covers(self._held.get(key, frozenset()), scope)

    def claim_revoked(self, persona: str) -> bool:
        """Whether *persona*'s membership was explicitly revoked and stays so:
        a valid revoke at these heads targets one of its admitted claims, and
        no admitted claim of it came after that revoke (a re-admission carries
        the removal in its ancestry). As opposed to a claim that died
        otherwise (an invite revoked or an inviter demoted concurrently with
        it, a lost max_uses race), including one admitted after a removal."""
        folder = self._folder
        view = folder.ctx
        claims = {cid for cid, claim in folder.claims.items()
                  if claim.persona_pub == persona and cid in view and folder.valid.get(cid)}
        return any(r.target_event in claims
                   and not any(r.id in folder.anc[cid] for cid in claims)
                   for r in folder._kills(view))

    def may_revoke_member(self, author: str, claim_id: str) -> bool:
        """The fold's own revoke rule for a member's claim, at this state."""
        return self._folder.may_revoke_member(author, claim_id, self._folder.ctx)

    def precedes(self, earlier: str, later: str) -> bool:
        """Whether event *earlier* is a causal ancestor of event *later*."""
        return earlier in self._folder.anc.get(later, frozenset())

    def group_members(self, group_id: str) -> frozenset:
        """A group's effective membership: ``replay_group`` ∩ the roster."""
        view = self.groups[group_id]
        return _groups().group_member_keys(self, view.charter, view.events)

    def group_roster(self, group_id: str) -> frozenset:
        """A group's managers ∪ members, ∩ the roster (``group_roster_keys``)."""
        view = self.groups[group_id]
        return _groups().group_roster_keys(self, view.charter, view.events)

    def roles(self, persona: str) -> tuple:
        member = self.members.get(persona)
        if member is not None:
            return member.roles
        return self._bare_roles.get(persona, ())

    def let_go(self, ledger: Optional[Ledger] = None) -> None:
        """Drop what only the folding needed: every entry's whole ancestry,
        which grows with the square of the chain, and the folder's own caches.
        Whoever keeps a state calls this; the queries still answer, from the
        ledger. *ledger*: read from this one from now on, which must hold the
        state's heads too, so that kept states don't each hold one."""
        folder = self._folder
        if ledger is not None:
            folder.ledger = ledger
        folder.anc = _AncestryAsked(folder)
        folder._auth_cache, folder._members_cache = {}, {}
        folder._lineage_cache, folder._race_cache = {}, {}

    def fingerprint(self) -> str:
        """SHA-256 over a canonical rendering of the whole state (L1)."""
        state = {
            "org": self.org,
            "root": self.root,
            "lineage": list(self.lineage),
            "heads": list(self.heads),
            "authority": {k: sorted(v) for k, v in sorted(self._held.items()) if v},
            "delegable": {k: sorted(v) for k, v in sorted(self._deleg.items()) if v},
            "role_defs": {
                name: {
                    "version": d.version,
                    "scope_set": list(d.scope_set),
                    "claim_requires": d.claim_requires,
                    "event_id": d.event_id,
                    # Committed in the full TAGGED form so a future kind
                    # changes the state hash by construction (L1).
                    "approver_threshold": {
                        "kind": "static",
                        "count": d.approver_threshold,
                    },
                }
                for name, d in sorted(self.role_defs.items())
            },
            "members": {
                pid: {
                    "current_key": m.current_key,
                    "roles": list(m.roles),
                    "sponsor": m.sponsor,
                    "claim_id": m.claim_id,
                    "invite_id": m.invite_id,
                }
                for pid, m in sorted(self.members.items())
            },
            "bare_roles": {k: list(v) for k, v in sorted(self._bare_roles.items())},
            "invites": dict(sorted(self.invites.items())),
            "checkpoints": list(self.checkpoints),
            "invalid": sorted(i for i, ok in self.valid.items() if not ok),
        }
        return hashlib.sha256(canonical_json(state)).hexdigest()


# -- the folder -----------------------------------------------------------------


class _AncestryAsked:
    """:attr:`_Folder.anc` of a state that let go: worked out when asked."""

    def __init__(self, folder: "_Folder"):
        self._folder = folder

    def __getitem__(self, eid: str) -> FrozenSet[str]:
        if eid not in self._folder.ctx:
            raise KeyError(eid)
        return self._folder.ledger.ancestry([eid]) - {eid}

    def get(self, eid: str, default=None):
        return self[eid] if eid in self._folder.ctx else default


class _Folder:
    def __init__(self, ledger: Ledger, heads: Optional[Tuple[str, ...]], now: Optional[int]):
        self.ledger = ledger
        self.now = now
        genesis = ledger.genesis  # raises GenesisError if absent
        self.org = genesis.payload["org"]
        self.genesis_root = genesis.payload["root_pub"]
        self.genesis_id = genesis.event_id
        # The org's declared recovery policy. Version one reads it fixed at
        # genesis; when the recovery epic adds policy-change events, a
        # policy_at(ctx) walk over the event's ancestry replaces this direct
        # read and the genesis declaration becomes the chain's first state.
        _recovery = genesis.payload.get("recovery")
        if isinstance(_recovery, dict):
            self.recovery_policy: str = _recovery.get("policy", "none")
            self.recovery_pub: Optional[str] = _recovery.get("recovery_pub")
        else:
            self.recovery_policy = "none"
            self.recovery_pub = None

        self.heads = tuple(sorted(set(heads))) if heads is not None else ledger.heads()
        self.ctx = ledger.ancestry(self.heads)
        if self.genesis_id not in self.ctx:
            # Disconnected heads cannot happen structurally, but be explicit.
            self.ctx = self.ctx | frozenset({self.genesis_id})

        self.anc: Dict[str, FrozenSet[str]] = {}
        self.valid: Dict[str, bool] = {}
        self.reasons: Dict[str, str] = {}

        self.grants: Dict[str, _Grant] = {}
        self.revokes: Dict[str, _Revoke] = {}
        self.role_defs: List[_RoleDef] = []
        self.role_grants: Dict[str, _RoleGrant] = {}
        self.role_revokes: Dict[str, _RoleRevoke] = {}
        self.invites: Dict[str, _Invite] = {}
        self.claims: Dict[str, _Claim] = {}
        self.rekeys: Dict[str, _Rekey] = {}
        #: Valid member.credential events: event id -> (persona, credential).
        self.credentials: Dict[str, tuple] = {}
        self.rotations: Dict[str, _Rotation] = {}
        self.checkpoint_ids: List[str] = []
        self.group_charters: Dict[str, object] = {}
        self.group_events: Dict[str, object] = {}
        #: Valid private-group content entries: event id -> (group id,
        #: digest, signer, the member key both signer and author resolve to).
        self.group_contents: Dict[str, tuple] = {}

        self._ttl_present = False
        # Single-use grant nonces (auto-le0kg v2): one ADMITTED delegate
        # event per (child_pub, grant_nonce). Only admitted events burn a
        # nonce — a grant refused for any other reason must not block the
        # corrected re-issue that follows it. Topo order (ties by event id)
        # makes the winner of a concurrent duplicate deterministic on
        # every replica.
        self._used_grant_nonces: set = set()
        self._auth_cache: Dict[tuple, tuple] = {}
        self._members_cache: Dict[tuple, tuple] = {}
        self._lineage_cache: Dict[frozenset, list] = {}
        self._race_cache: Dict[tuple, bool] = {}

        self._run()

    # -- main pass ---------------------------------------------------------------

    def _topo_order(self) -> List[str]:
        """Parents-first order over ctx, ties broken by event id."""
        pending = {eid: [p for p in self.ledger.get(eid).parents if p in self.ctx] for eid in self.ctx}
        children: Dict[str, List[str]] = {eid: [] for eid in self.ctx}
        indegree: Dict[str, int] = {}
        for eid, parents in pending.items():
            indegree[eid] = len(parents)
            for p in parents:
                children[p].append(eid)
        ready = [eid for eid, d in indegree.items() if d == 0]
        heapq.heapify(ready)
        order = []
        while ready:
            eid = heapq.heappop(ready)
            order.append(eid)
            for child in children[eid]:
                indegree[child] -= 1
                if indegree[child] == 0:
                    heapq.heappush(ready, child)
        return order

    def _run(self) -> None:
        # Nested ancestry evaluations recurse one level per DAG generation.
        limit = 1000 + 20 * len(self.ctx)
        if sys.getrecursionlimit() < limit:
            sys.setrecursionlimit(limit)
        for eid in self._topo_order():
            event = self.ledger.get(eid)
            parent_anc = frozenset()
            for p in event.parents:
                parent_anc = parent_anc | self.anc[p] | {p}
            self.anc[eid] = parent_anc
            handler = getattr(self, "_h_" + event.type.replace(".", "_"))
            reason = handler(event, parent_anc)
            if reason is None:
                self.valid[eid] = True
            else:
                self.valid[eid] = False
                self.reasons[eid] = reason

    def _mark_grant(self, event, by_root: bool) -> None:
        p = event.payload
        expiry = None
        if "ttl" in p:
            expiry = event.hlc.ts + p["ttl"]
            self._ttl_present = True
        self.grants[event.event_id] = _Grant(
            id=event.event_id,
            author=event.author_key,
            child=p["child_pub"],
            scopes=frozenset(p["scope"]),
            can_redelegate=p["can_redelegate"],
            expiry=expiry,
            by_root=by_root,
            hlc_ts=event.hlc.ts,
        )

    # -- per-type handlers (return None when valid, else a reason) ---------------

    def _h_genesis(self, event, ctx) -> Optional[str]:
        return None  # structural rules enforced at Ledger.add

    def _h_delegate(self, event, ctx) -> Optional[str]:
        p = event.payload
        # Proof of possession AND consent by the named child key over the
        # FULL grant terms, verified here rather than in payload validation
        # because the binding needs the genesis and the issuing member's
        # key, which the payload alone does not carry (auto-le0kg; same
        # placement as the recovery-rotation continuity proof). Without
        # possession, any member with delegation authority could publish a
        # grant over a public key they merely observed and take
        # attribution for every row it writes; without the terms, a grant
        # the child consented to could be reissued with wider authority
        # under the child's own signature.
        try:
            verify_signature(
                p["child_pub"],
                p["proof"],
                delegate_proof_input(
                    self.genesis_id, event.author_key, p["child_pub"],
                    p["scope"],
                    can_redelegate=p["can_redelegate"],
                    ttl=p.get("ttl"),
                    grant_nonce=p["grant_nonce"],
                ),
            )
        except IdkitError:
            return R_DELEGATE_UNPROVEN
        by_root = event.author_key == self.root_at(ctx)
        held, deleg = self.authority(ctx, ref_ts=event.hlc.ts)
        scopes = frozenset(p["scope"])
        if attenuates(scopes, deleg.get(event.author_key, frozenset())):
            # Ordinary delegation — unchanged. Root passes HERE, via its
            # UNIVERSE delegable authority (auto-wrkaq decided the root
            # branch explicitly: its behaviour is unchanged by that bead;
            # whether the fold should refuse root-authored delegates at
            # all is a separate, unsettled question).
            pass
        else:
            # Bounded self-delegation (auto-wrkaq): a member holding
            # self-delegable scopes — through a role, typically — may mint
            # a strictly weaker, NON-redelegable, EXPIRING instrument of
            # itself. The persona condition is what actually terminates
            # the chain at depth one: a non-redelegable grant still puts
            # its scopes in held[child] (can_redelegate gates deleg only),
            # so without it, delegate A would mint B under this very
            # exception and B would resolve upward to the same member. A
            # delegate is not a persona.
            members, _ = self.members_at(ctx)
            author_is_persona = any(
                rec[2] == event.author_key for rec in members.values()
            )
            if (
                author_is_persona
                and self_delegable_exact(scopes)
                and attenuates(scopes, held.get(event.author_key, frozenset()))
                and p["can_redelegate"] is False
                and "ttl" in p
            ):
                pass
            elif attenuates(scopes, held.get(event.author_key, frozenset())):
                return R_NOT_REDELEGABLE
            else:
                return R_SCOPE_ESCALATION
        # Single-use nonce, checked LAST so only an otherwise-admissible
        # grant burns one. This is what makes consent revocable rather
        # than perpetual: a revoked grant republished with its original
        # proof carries the revocation in its ancestry — the kill check
        # never reaches the republication, so the nonce is the only thing
        # standing between the child and a withdrawal that does not stick.
        nonce_key = (p["child_pub"], p["grant_nonce"])
        if nonce_key in self._used_grant_nonces:
            return R_DELEGATE_NONCE_REUSED
        self._used_grant_nonces.add(nonce_key)
        self._mark_grant(event, by_root)
        return None

    def _h_revoke(self, event, ctx) -> Optional[str]:
        p = event.payload
        author = event.author_key
        is_root = author == self.root_at(ctx)

        if "target_key" in p:
            target_key = p["target_key"]
            if not (is_root or author == target_key or self._upstream(author, target_key, ctx)):
                return R_REVOKE_UNAUTHORIZED
            self.revokes[event.event_id] = _Revoke(
                id=event.event_id, author=author, target_event=None, target_key=target_key
            )
            return None

        target_id = p["target_event"]
        if target_id not in ctx:
            return R_REVOKE_NOT_IN_ANCESTRY
        if not self.valid.get(target_id, False):
            return R_REVOKE_BAD_TARGET
        target = self.ledger.get(target_id)

        if target.type == "delegate":
            grant = self.grants[target_id]
            allowed = (
                is_root
                or author == grant.author
                or author == grant.child
                or self._upstream(author, grant.author, ctx)
            )
        elif target.type == "invite":
            invite = self.invites[target_id]
            allowed = is_root or author == invite.author or self._upstream(author, invite.author, ctx)
        elif target.type == "role.grant":
            rg = self.role_grants[target_id]
            allowed = (
                is_root
                or author == rg.author
                or author == rg.persona
                or self._upstream(author, rg.author, ctx)
            )
        elif target.type in ("member.claim", "member.admission"):
            # A member admitted by an admission event is recorded under
            # that event's id; revoking it removes the member the same way.
            allowed = self.may_revoke_member(author, target_id, ctx)
        else:
            return R_REVOKE_BAD_TARGET

        if not allowed:
            return R_REVOKE_UNAUTHORIZED
        self.revokes[event.event_id] = _Revoke(
            id=event.event_id, author=author, target_event=target_id, target_key=None
        )
        return None

    def may_revoke_member(self, author: str, claim_id: str, ctx: frozenset) -> bool:
        """May *author* revoke the member recorded under *claim_id*: the
        root, the member, their sponsor, or a key upstream of the sponsor."""
        claim = self.claims[claim_id]
        sponsor = self.invites[claim.invite_ref].author
        return (
            author == self.root_at(ctx)
            or author == claim.persona_pub
            or author == sponsor
            or self._upstream(author, sponsor, ctx)
        )

    def _h_role_define(self, event, ctx) -> Optional[str]:
        p = event.payload
        by_root = event.author_key == self.root_at(ctx)
        if not by_root:
            held, deleg = self.authority(ctx, ref_ts=event.hlc.ts)
            if not set_covers(held.get(event.author_key, frozenset()), SCOPE_ROLE_DEFINE):
                return R_ROLE_DEFINE_UNAUTHORIZED
            # Role scopes flow to holders, so defining a role is a delegation
            # hop: the definer's delegable authority must cover the set (L2).
            if not attenuates(frozenset(p["scope_set"]), deleg.get(event.author_key, frozenset())):
                return R_ROLE_DEFINE_OVERREACH
        self.role_defs.append(
            _RoleDef(
                id=event.event_id,
                name=p["name"],
                version=p["version"],
                scope_set=frozenset(p["scope_set"]),
                claim_requires=p["claim_requires"],
                approver_threshold=p.get(
                    "approver_threshold", {"kind": "static", "count": 1}
                )["count"],
                content_granting=p.get("content_granting", True),
            )
        )
        return None

    def _h_role_grant(self, event, ctx) -> Optional[str]:
        p = event.payload
        if p["role"] not in self.role_defs_at(ctx):
            return R_ROLE_UNDEFINED
        by_root = event.author_key == self.root_at(ctx)
        if not by_root:
            held, _ = self.authority(ctx, ref_ts=event.hlc.ts)
            if not set_covers(held.get(event.author_key, frozenset()), scope_role_grant(p["role"])):
                return R_ROLE_GRANT_UNAUTHORIZED
        self.role_grants[event.event_id] = _RoleGrant(
            id=event.event_id,
            author=event.author_key,
            persona=p["persona"],
            role=p["role"],
            by_root=by_root,
        )
        return None

    def _h_role_revoke(self, event, ctx) -> Optional[str]:
        p = event.payload
        author = event.author_key
        if (
            author != self.root_at(ctx)
            and author != p["persona"]  # self-renounce
            and author != self._current_key_at(p["persona"], ctx)
        ):
            held, _ = self.authority(ctx, ref_ts=event.hlc.ts)
            if not set_covers(held.get(author, frozenset()), scope_role_grant(p["role"])):
                return R_ROLE_REVOKE_UNAUTHORIZED
        self.role_revokes[event.event_id] = _RoleRevoke(
            id=event.event_id, persona=p["persona"], role=p["role"]
        )
        return None

    def _h_invite(self, event, ctx) -> Optional[str]:
        p = event.payload
        if p["sponsor"] != event.author_key:
            return R_INVITE_SPONSOR_MISMATCH
        if p["granted_role"] not in self.role_defs_at(ctx):
            return R_ROLE_UNDEFINED
        by_root = event.author_key == self.root_at(ctx)
        if not by_root:
            held, _ = self.authority(ctx, ref_ts=event.hlc.ts)
            if not set_covers(
                held.get(event.author_key, frozenset()), scope_invite(p["granted_role"])
            ):
                return R_INVITE_OVERREACH
        self.invites[event.event_id] = _Invite(
            id=event.event_id,
            author=event.author_key,
            role=p["granted_role"],
            invite_pub=p.get("invite_pub"),
            token_hash=p.get("token_hash"),
            expiry=p["expiry"],
            by_root=by_root,
            max_uses=p.get("max_uses", 1),
        )
        return None

    def _h_member_claim(self, event, ctx) -> Optional[str]:
        return self._admit_claim(
            event, ctx, approvals=event.payload["approvals"], record_id=event.event_id,
        )

    def _h_member_admission(self, event, ctx) -> Optional[str]:
        """An approver admits a staged claim (OrgAdmission.tla admission
        event; auto-qrmlg.12): the carried member.claim must verify under
        the invitee's key at its staged position (its parents are in this
        event's ancestry), the author must be one of the carried approvers
        (or the root), the persona's latest removal must precede the claim,
        and then every claim rule applies with the CARRIED approvals in
        place of the claim's own. The member record takes this event's id,
        so revocation and the admission floor address the admission."""
        p = event.payload
        try:
            claim = Event.from_json(p["claim"])
            claim.verify_sig()
        except Exception:
            return R_ADMISSION_BAD_CLAIM
        if claim.type != "member.claim":
            return R_ADMISSION_BAD_CLAIM
        # Needed for kept states too: the carried claim is no entry of the chain,
        # so only this keeps its ancestry, read below, within ctx. Without it a
        # state would depend on more than its heads' ancestors.
        if any(parent not in ctx for parent in claim.parents):
            return R_ADMISSION_POSITION
        if claim.hlc.ts > event.hlc.ts:
            return R_ADMISSION_POSITION
        author = event.author_key
        if author != self.root_at(ctx) and author not in {a["key"] for a in p["approvals"]}:
            return R_ADMISSION_UNAUTHORIZED
        # AdmissionRespectsRemoval, CAUSALLY: every removal of this persona
        # in this admission's ancestry must be in the carried claim's own
        # ancestry, i.e. the invitee signed the claim after seeing it. A
        # timestamp would be the invitee's word (reviewer A1 on 8038f999).
        persona = claim.payload["persona_pub"]
        claim_view = self.ledger.ancestry(claim.parents)
        for kill in self._kills(ctx):
            target = kill.target_event
            removed = (
                (target is not None and target in self.claims
                 and self.claims[target].persona_pub == persona)
                or kill.target_key == persona
            )
            if removed and kill.id not in claim_view:
                return R_ADMISSION_AFTER_REMOVAL
        return self._admit_claim(
            claim, ctx, approvals=p["approvals"], record_id=event.event_id,
        )

    def _admit_claim(self, event, ctx, *, approvals, record_id) -> Optional[str]:
        """The claim rules, for a claim appended by its invitee (approvals in
        its payload) or carried by an admission event (approvals beside
        it). *event* is the member.claim; *record_id* is the ledger id the
        member record takes."""
        p = event.payload
        invite_id = p["invite_ref"]
        if invite_id not in ctx or invite_id not in self.invites:
            return R_INVITE_NOT_IN_ANCESTRY
        invite = self.invites[invite_id]

        if event.hlc.ts > invite.expiry:
            return R_INVITE_EXPIRED
        if not self._invite_usable(invite, ctx, frozenset(), event.hlc.ts):
            return R_INVITE_DEAD

        if invite.invite_pub is not None:
            if event.author_key != invite.invite_pub:
                return R_CLAIM_WRONG_KEY
            # Possession: the persona signs its own claim, as on the token
            # path; an invite-key signer naming another persona_pub could
            # take over a removed member (auto-q9f2v).
            if event.author_key != p["persona_pub"]:
                return R_CLAIM_NOT_PERSONA
        else:
            token = p.get("token")
            if (
                token is None
                or hashlib.sha256(token.encode("utf-8")).hexdigest() != invite.token_hash
                or event.author_key != p["persona_pub"]
            ):
                return R_CLAIM_BAD_TOKEN

        # Use bound: an invite admits up to max_uses members. Count the
        # surviving claims of this invite in the ancestry; refuse once they
        # reach the bound. max_uses defaults to 1, so a single-use invite
        # refuses its second claim exactly as before (R_INVITE_ALREADY_CLAIMED),
        # and only a genuine multi-use invite reports R_INVITE_EXHAUSTED.
        used = sum(
            1
            for claim in self.claims.values()
            if claim.invite_ref == invite_id
            and claim.id in ctx
            and self._claim_alive(claim, ctx, frozenset())
        )
        if used >= invite.max_uses:
            return (
                R_INVITE_ALREADY_CLAIMED if invite.max_uses == 1
                else R_INVITE_EXHAUSTED
            )

        members, _ = self.members_at(ctx)
        taken = set(members)
        taken.update(rec[2] for rec in members.values())
        if p["persona_pub"] in taken:
            return R_PERSONA_EXISTS

        # Embedded KEM credential (contract §5): no admitted claim carries
        # a credential the fold could not verify with idkit alone.
        credential = p.get("kem_credential")
        if credential is not None and not self._credential_verifies(credential, p["persona_pub"]):
            return R_CLAIM_BAD_CREDENTIAL

        reason = self._check_approvals(event, ctx, invite, approvals)
        if reason is not None:
            return reason

        # Recovery enrollment (auto-c3yl1). Shape and recovery_pub != persona_pub
        # are payload-validated; the != root guard needs the fold, which knows
        # the current root. A recovery key equal to the org root is the genesis
        # self-defeat one level down (events.py:_v_genesis_recovery) — refuse it.
        recovery = p.get("recovery")
        recovery_pub = None
        if recovery is not None and recovery.get("policy") == "recovery-key":
            recovery_pub = recovery.get("recovery_pub")
            if recovery_pub == self.root_at(ctx):
                return R_RECOVERY_EQUALS_ROOT

        self.claims[record_id] = _Claim(
            id=record_id,
            invite_ref=invite_id,
            persona_pub=p["persona_pub"],
            hlc_ts=event.hlc.ts,
            kem_credential=credential,
            recovery_pub=recovery_pub,
            profile=dict(p.get("profile") or {}),
        )
        return None

    def _credential_verifies(self, credential: dict, persona: str) -> bool:
        """Whether *credential* is *persona*'s, bound to this organization:
        its ``kem_key_id`` is the hash of its binding and *persona* signed it
        (contract §5). The fold verifies with idkit alone."""
        binding = {k: v for k, v in credential.items() if k not in ("kem_key_id", "signature")}
        if hashlib.sha256(canonical_json(binding)).hexdigest() != credential["kem_key_id"]:
            return False
        signed = {**binding, "kem_key_id": credential["kem_key_id"]}
        try:
            verify_signature(persona, credential["signature"],
                             KEM_CREDENTIAL_DOMAIN + canonical_json(signed))
        except IdkitError:
            return False
        return credential["genesis_id"] == self.genesis_id

    def _check_approvals(self, event, ctx, invite: _Invite, approvals) -> Optional[str]:
        p = event.payload
        for entry in approvals:
            try:
                verify_signature(
                    entry["key"], entry["sig"], approval_signing_input("member.claim", p)
                )
            except IdkitError:
                return R_APPROVAL_BAD
        # The acceptance core is claim_requirement_status — shared with
        # the pending-claim readiness seam so the two can never diverge.
        # Bearer safety (register B6) is enforced HERE because the fold is
        # the one layer a headless client cannot bypass: the fold cannot
        # distinguish an email-delivered token from a raw bearer token, so
        # a token-bound claim never self-completes regardless of the
        # role's claim_requires. approver_keys is duplicate-free at
        # validation; authority is evaluated lazily at the claim's ts.
        role_def = self.role_defs_at(ctx)[invite.role]
        held_cache: list = []

        def holds(key: str, scope: str) -> bool:
            if not held_cache:
                held_cache.append(self.authority(ctx, ref_ts=event.hlc.ts)[0])
            return set_covers(held_cache[0].get(key, frozenset()), scope)

        have, need = claim_requirement_status(
            requires=role_def.claim_requires,
            key_bound=invite.invite_pub is not None,
            approver_keys=[entry["key"] for entry in approvals],
            threshold=role_def.approver_threshold,
            root=self.root_at(ctx),
            sponsor=invite.author,
            role=invite.role,
            holds=holds,
        )
        if have >= need:
            return None
        return R_APPROVAL_MISSING

    def _h_member_rekey(self, event, ctx) -> Optional[str]:
        p = event.payload
        for entry in p["approvals"]:
            try:
                verify_signature(
                    entry["key"], entry["sig"], approval_signing_input("member.rekey", p)
                )
            except IdkitError:
                return R_APPROVAL_BAD
        members, _ = self.members_at(ctx)
        if p["persona"] not in members:
            return R_UNKNOWN_PERSONA
        claim = members[p["persona"]][0]
        current = members[p["persona"]][2]
        if p["old_pub"] != current:
            return R_REKEY_WRONG_KEY
        self_authorized = event.author_key == current
        by_root = event.author_key == self.root_at(ctx)
        # Third door (auto-c3yl1): the member's ENROLLED RECOVERY KEY co-signs
        # the move, so the owner recovers a stolen persona WITHOUT ever holding
        # the current (stolen) key. Distinct domain from the continuity proof, so
        # the two signatures can never substitute. Under policy "none" (no
        # recovery key enrolled) a recovery-authorised rekey is REFUSED, never
        # ignored — an attacker must not be able to fall through to a softer
        # path by simply omitting enrollment.
        recovery_authorized = False
        if not self_authorized and not by_root:
            sig = p.get("recovery_sig")
            if sig is None:
                return R_REKEY_UNAUTHORIZED
            if claim.recovery_pub is None:
                return R_RECOVERY_NOT_ENROLLED
            try:
                verify_signature(
                    claim.recovery_pub,
                    sig,
                    rekey_recovery_input(
                        self.genesis_id, p["persona"], p["old_pub"], p["new_pub"]
                    ),
                )
            except IdkitError:
                return R_RECOVERY_SIG_BAD
            recovery_authorized = True
        # Fail closed: a revoked key cannot authorize its own rekey — that
        # would let it rotate to a fresh key and carry its authority out of
        # the revocation. Root- and recovery-authorized rekey of a compromised
        # member remains valid (that IS the recovery path).
        if self_authorized and self._key_revoked(current, ctx):
            return R_REKEY_REVOKED_KEY
        taken = set(members)
        taken.update(rec[2] for rec in members.values())
        if p["new_pub"] in taken:
            return R_PERSONA_EXISTS
        # The new key must prove it controls the rotation — like key.rotate,
        # but over member.rekey's OWN domain and bound to the persona — so a
        # rekey can never strand the persona on a key nobody holds, and a
        # key.rotate proof can never be replayed here (or vice versa) (x97iz).
        try:
            verify_signature(
                p["new_pub"],
                p["continuity"],
                rekey_continuity_input(p["persona"], p["old_pub"], p["new_pub"]),
            )
        except IdkitError:
            return R_BAD_CONTINUITY
        self.rekeys[event.event_id] = _Rekey(
            id=event.event_id,
            persona=p["persona"],
            old_pub=p["old_pub"],
            new_pub=p["new_pub"],
            self_authorized=self_authorized,
        )
        # Item 4 (auto-c3yl1): a recovery-authorized rekey implicitly REVOKES the
        # key it leaves, so the attacker who still holds old_pub cannot rekey
        # again from it — and, crucially, a concurrent self-authorized rekey the
        # attacker forks off old_pub loses via _rekey_alive (a self-authorized
        # rekey cannot outrun a concurrent revocation of its own key). This
        # rekey is recovery-authorized, hence NOT self_authorized, so it never
        # race-loses to its own revoke. Expressed as a revocation, not a
        # precedence rule — the member analogue of _rotation_race. The revoke is
        # keyed to THIS event's id so the ancestry checks in _rekey_alive resolve
        # against a node the causal map already knows.
        if recovery_authorized:
            self.revokes[event.event_id] = _Revoke(
                id=event.event_id,
                author=event.author_key,
                target_event=None,
                target_key=p["old_pub"],
            )
        return None

    def _h_key_rotate(self, event, ctx) -> Optional[str]:
        p = event.payload
        if event.author_key != self.root_at(ctx):
            return R_NOT_ROOT
        if p["old_pub"] != event.author_key:
            return R_ROTATE_WRONG_OLD
        try:
            verify_signature(
                p["new_pub"],
                p["continuity"],
                rotate_continuity_input(p["old_pub"], p["new_pub"]),
            )
        except IdkitError:
            return R_BAD_CONTINUITY
        # The org's declared recovery factor must co-sign an in-possession
        # rotation, so a stolen root alone cannot rotate (and two competing
        # rotations would both need the recovery factor, collapsing the fork
        # race). Under policy "recovery-key" the co-signature is required and
        # verified against the exact transition; under "none" a recovery
        # co-signature the ledger cannot validate is refused, never ignored.
        if self.recovery_policy == "recovery-key":
            if "recovery_continuity" not in p:
                return R_RECOVERY_CONTINUITY_MISSING
            try:
                verify_signature(
                    self.recovery_pub,
                    p["recovery_continuity"],
                    rotate_recovery_input(
                        self.genesis_id, p["old_pub"], p["new_pub"]
                    ),
                )
            except IdkitError:
                return R_BAD_RECOVERY_CONTINUITY
        elif "recovery_continuity" in p:
            return R_RECOVERY_NOT_DECLARED
        self.rotations[event.event_id] = _Rotation(
            id=event.event_id, old_pub=p["old_pub"], new_pub=p["new_pub"]
        )
        return None

    def _h_key_epoch(self, event, ctx) -> Optional[str]:
        """Mark a new key epoch, and change nothing else (F-001).

        A re-key that cites the same authority frontier as the credential it
        replaces does not supersede it: neither strictly descends the other,
        so both stay current and the winner is the greater ``kem_key_id`` --
        a hash, with no notion of recency. Against a fixed incumbent that
        happens to hash high, a re-key can therefore lose EVERY time, and
        every new grant keeps going to the credential a removed machine still
        holds. Contraction writes a ledger event and escapes this by itself;
        disenrollment and opportunistic refresh write nothing, so they need
        something to advance the frontier. This is that something.

        It is deliberately INERT: it grants nothing, revokes nothing, and
        touches no authority state, so it can never appear in the state
        fingerprint. Its whole contribution is causal -- it exists, so what
        follows it descends it.

        Self-only, like a rekey: a member may mark an epoch for their own
        persona, and the root may do it for a member. Otherwise the ledger
        would accept epoch markers from strangers, which buys them nothing
        but costs everyone the append volume.
        """
        p = event.payload
        members, _ = self.members_at(ctx)
        if p["persona"] not in members:
            return R_UNKNOWN_PERSONA
        current = members[p["persona"]][2]
        if event.author_key != current and event.author_key != self.root_at(ctx):
            return R_KEY_EPOCH_UNAUTHORIZED
        return None

    def _h_member_credential(self, event, ctx) -> Optional[str]:
        """A member's one-way upgrade of a version-1 PersonaKemCredential to
        version 2, publishing their ORG persona class recipient (auto-biqme,
        graph://52d41773-fb9 §5.4). Nothing else: it is not a rotation.

        Valid only when, in the event's own ancestry:

        - the persona, as its own current key, signs the event (a rekeyed
          persona cannot: a rekey retires its credentials, as before);
        - the member's current credential has no recipient: version 1, or
          none (a claim from before claims carried a credential, whose
          counter-0 credential sign-in provisioning published to key control
          only). A member who has a recipient can never publish again, and an
          older version-2 credential can never be re-embedded to roll them back;
        - over a version-1 credential, the new one keeps its
          ``kem_public_key`` (rotating the key is the storage re-key, the
          rest of auto-biqme). Over none, the fold holds no KEM key to
          compare: the first is trusted on the persona's signature, exactly
          as a claim's credential is. KEM continuity therefore holds against
          a holder of the KEM private key or a delegate, never against the
          persona key (graph://52d41773-fb9 §5.4);
        - the credential cites exactly the event's parents as its authority
          heads, so it is bound to this event and cannot be replayed later.

        Two concurrent upgrades can each pass; :meth:`credential_at` picks
        one deterministically, and both keep the member's KEM key.
        """
        p = event.payload
        members, _ = self.members_at(ctx)
        persona = p["persona"]
        if persona not in members:
            return R_UNKNOWN_PERSONA
        claim, _invite, current_key = members[persona]
        if event.author_key != persona or current_key != persona:
            return R_CREDENTIAL_UNAUTHORIZED
        new = p["kem_credential"]
        if not self._credential_verifies(new, persona):
            return R_CREDENTIAL_BAD
        current = self.credential_at(claim, ctx)
        if current is not None and current.get("org_persona_class_recipient"):
            return R_CREDENTIAL_PUBLISHED
        if sorted(new["authority_heads"]) != sorted(event.parents):
            return R_CREDENTIAL_NOT_UPGRADE
        # A claim that carried none (founded or joined before claims carried
        # a credential) has no ledger-recorded KEM key to keep: its counter-0
        # credential lives in key control only, which the fold cannot read.
        # The first ledger credential is trusted on the persona's signature.
        if current is not None and (current["version"] != 1
                                    or new["kem_public_key"] != current["kem_public_key"]):
            return R_CREDENTIAL_NOT_UPGRADE
        self.credentials[event.event_id] = (persona, new)
        return None

    def credential_at(self, claim: _Claim, ctx: frozenset) -> Optional[dict]:
        """The member's current credential at *ctx*: the causal maximum of
        the valid ``member.credential`` events issued after their current
        *claim* (concurrent maxima: the lowest event id, as everywhere in
        the fold), else the claim's own. A re-admission's new claim starts
        afresh, carrying its own credential."""
        issued = [eid for eid, (persona, _c) in self.credentials.items()
                  if eid in ctx and persona == claim.persona_pub and claim.id in self.anc[eid]]
        newest = sorted(e for e in issued if not any(e in self.anc[o] for o in issued))
        return self.credentials[newest[0]][1] if newest else claim.kem_credential

    def _h_checkpoint(self, event, ctx) -> Optional[str]:
        if event.author_key != self.root_at(ctx):
            held, _ = self.authority(ctx, ref_ts=event.hlc.ts)
            if not set_covers(held.get(event.author_key, frozenset()), SCOPE_CHECKPOINT):
                return R_CHECKPOINT_UNAUTHORIZED
        self.checkpoint_ids.append(event.event_id)
        return None

    # -- secret groups ---------------------------------------------------------------
    #
    # The records are storagekit.groups'; the fold adds what a record cannot
    # carry: that its author is a current organization member in the event's
    # own causal ancestry, and (for a charter) that every admin is one.

    def _member_keys_at(self, ctx: frozenset, extra: frozenset = frozenset()) -> frozenset:
        """``domain_member_keys`` at *ctx*: current keys of the members holding
        at least one content-granting role
        (``storagekit.credentials.domain_member_keys`` is the same rule)."""
        members, persona_roles = self.members_at(ctx, extra)
        withheld = {name for name, d in self.role_defs_at(ctx).items() if not d.content_granting}
        return frozenset(
            current for pid, (_c, _i, current) in members.items()
            if persona_roles.get(pid, frozenset()) - withheld
        )

    def _h_group_charter(self, event, ctx) -> Optional[str]:
        from tools.network.storagekit.errors import StorageError

        groups = _groups()
        charter = groups.record_from_ledger_payload(event.payload)
        if charter.visibility == "public":
            return R_GROUP_PUBLIC_RETIRED
        try:
            groups.verify_charter(charter)
        except StorageError:
            return R_GROUP_BAD_RECORD
        members = self._member_keys_at(ctx)
        if charter.author not in members:
            return R_GROUP_AUTHOR_NOT_MEMBER
        if not set(charter.admins) <= members:
            return R_GROUP_ADMIN_NOT_MEMBER
        self.group_charters[event.event_id] = charter
        return None

    def _h_group_add(self, event, ctx) -> Optional[str]:
        return self._group_change(event, ctx)

    def _h_group_remove(self, event, ctx) -> Optional[str]:
        return self._group_change(event, ctx)

    def _group_change(self, event, ctx) -> Optional[str]:
        groups = _groups()
        record = groups.record_from_ledger_payload(event.payload)
        charter = next(
            (
                c
                for cid, c in sorted(self.group_charters.items())
                if cid in ctx and c.charter_id == record.charter_id
            ),
            None,
        )
        if charter is None:
            return R_GROUP_UNKNOWN_CHARTER
        if not groups.event_valid(charter, record):
            return R_GROUP_UNAUTHORIZED
        if record.author not in self._member_keys_at(ctx):
            return R_GROUP_AUTHOR_NOT_MEMBER
        self.group_events[event.event_id] = record
        return None

    def _h_group_content(self, event, ctx) -> Optional[str]:
        """A private group's content entry (auto-9wy3r.1). Valid when its
        group is chartered in *ctx* and the row's signer and the entry's
        author both resolve, through the delegation edges at *ctx*, to the
        same current member of the group there. Whether it is still in
        effect at a later frontier is :meth:`_content_alive`'s."""
        p = event.payload
        groups = _groups()
        view = self.groups_at(ctx, ()).get(p["group_id"])
        if view is None:
            return R_GROUP_UNKNOWN_CHARTER
        from tools.network.storagekit.acceptance import resolve_member_key

        members = groups.replay_group(view.charter, view.events) & self._member_keys_at(ctx)
        at = SimpleNamespace(delegation_parents=self.delegation_parents_at(ctx))
        member = resolve_member_key(at, p["signer"], members)
        if member is None or resolve_member_key(at, event.author_key, members) != member:
            return R_GROUP_CONTENT_NOT_MEMBER
        self.group_contents[event.event_id] = (p["group_id"], p["digest"], p["signer"], member,
                                               p["object"])
        return None

    def _content_alive(self, eid: str, view: frozenset) -> bool:
        """A content entry loses to a removal of its member concurrent with
        it: an organization revocation ending the membership (the existing
        revoke-beats-concurrent rule), or a valid ``group.remove`` of that
        member from the entry's group. An entry citing the removal was
        already refused (not a member at its ancestry); an entry beside it is
        refused here. An entry the removal cites stays in effect."""
        group_id, _digest, _signer, member, _object = self.group_contents[eid]
        if not self._group_record_alive(eid, member, view):
            return False
        for rid in view:
            record = self.group_events.get(rid)
            if (record is None or record.op != "remove" or record.subject != member
                    or record.charter_id != group_id or not self.valid.get(rid)):
                continue
            if rid not in self.anc[eid] and eid not in self.anc[rid]:
                return False
        return True

    def group_contents_at(self, ctx: frozenset) -> Dict[str, tuple]:
        """The content entries in effect at *ctx*."""
        return {eid: entry for eid, entry in sorted(self.group_contents.items())
                if eid in ctx and self._content_alive(eid, ctx)}

    def _group_record_alive(self, eid: str, author: str, view: frozenset) -> bool:
        """A group event loses a race with a revocation concurrent with it that
        ends its author's membership (revoke beats concurrent grant, L3): an
        admin's event signed before the admin's removal but not seen by the
        remover has no effect."""
        concurrent = self._concurrent_revocations(eid, view)
        if not concurrent:
            return True
        return author in self._member_keys_at(self.anc[eid], concurrent)

    def groups_at(self, ctx: frozenset, org_loss_heads: tuple) -> Dict[str, "GroupView"]:
        groups = _groups()
        chartered: Dict[str, tuple] = {}
        # A group id is its charter's record id, so two charters never share
        # one. A group is live if ANY ledger event carrying its charter record
        # is valid and alive; the records are identical, so which carrier is
        # named does not matter.
        for cid in sorted(self.group_charters):
            charter = self.group_charters[cid]
            if cid in ctx and self._group_record_alive(cid, charter.author, ctx):
                chartered.setdefault(charter.group_id, (cid, charter))
        views: Dict[str, GroupView] = {}
        for group_id, (cid, charter) in sorted(chartered.items()):
            events, removals = [], set()
            for eid in sorted(self.group_events):
                record = self.group_events[eid]
                if eid not in ctx or record.charter_id != charter.charter_id:
                    continue
                if record.op == "remove":
                    removals.add(eid)  # over-inclusive: every valid removal counts
                if self._group_record_alive(eid, record.author, ctx):
                    events.append(record)
            candidates = set(org_loss_heads) | removals
            views[group_id] = GroupView(
                group_id=group_id,
                charter=charter,
                charter_event_id=cid,
                domain_id=groups.group_content_domain_id(self.genesis_id, group_id),
                events=tuple(events),
                loss_heads=tuple(
                    sorted(
                        c
                        for c in candidates
                        if not any(c in self.anc[o] for o in candidates if o != c)
                    )
                ),
            )
        return views

    # -- root lineage --------------------------------------------------------------

    def lineage_at(self, ctx: frozenset) -> list:
        cached = self._lineage_cache.get(ctx)
        if cached is not None:
            return cached
        lineage = [self.genesis_root]
        used = set()
        while True:
            candidates = [
                rot
                for rid, rot in self.rotations.items()
                if rid in ctx and rid not in used and self.valid[rid] and rot.old_pub == lineage[-1]
            ]
            if not candidates:
                break
            # Concurrent rotations from one root: lowest event hash wins.
            winner = min(candidates, key=lambda r: r.id)
            used.add(winner.id)
            lineage.append(winner.new_pub)
        self._lineage_cache[ctx] = lineage
        return lineage

    def root_at(self, ctx: frozenset) -> str:
        return self.lineage_at(ctx)[-1]

    # -- revocation predicates -------------------------------------------------------

    def _kills(self, view: frozenset) -> List[_Revoke]:
        return [r for rid, r in self.revokes.items() if rid in view and self.valid[rid]]

    def _key_revoked(self, key: str, view: frozenset) -> bool:
        return any(r.target_key == key for r in self._kills(view))

    def _rotation_race(self, eid: str, author: str, view: frozenset) -> bool:
        """A valid rotation moving the root lineage off *author*, concurrent
        with event *eid*. Root-anchored effects lose that race permanently:
        a stolen root key cannot outrun its own rotation (safety bias)."""
        for rid, rot in self.rotations.items():
            if (
                rid in view
                and self.valid[rid]
                and rot.old_pub == author
                and rid not in self.anc[eid]
                and eid not in self.anc[rid]
            ):
                return True
        return False

    def _grant_usable(
        self, g: _Grant, ctx: frozenset, extra: frozenset, ref_ts: Optional[int]
    ) -> bool:
        if g.expiry is not None and ref_ts is not None and g.expiry < ref_ts:
            return False
        view = ctx | extra
        for r in self._kills(view):
            if r.target_event == g.id:
                return False
            # A key-revoke kills every grant to the key except grants issued
            # causally after it (an explicit re-grant survives — L4).
            if r.target_key == g.child and r.id not in self.anc[g.id]:
                return False
        if g.by_root and self._rotation_race(g.id, g.author, view):
            return False
        return not self._race_killed(g, view)

    def _race_killed(self, g: _Grant, view: frozenset) -> bool:
        """Permanently void: a revocation *concurrent* with this grant broke
        its author's supporting authority (revoke beats grant — L3)."""
        if g.by_root:
            return False
        concurrent = frozenset(
            rid
            for rid in view
            if (rid in self.revokes or rid in self.role_revokes)
            and self.valid[rid]
            and rid not in self.anc[g.id]
            and g.id not in self.anc[rid]
        )
        if not concurrent:
            return False
        cache_key = (g.id, concurrent)
        cached = self._race_cache.get(cache_key)
        if cached is not None:
            return cached
        _, deleg = self.authority(self.anc[g.id], extra=concurrent, ref_ts=g.hlc_ts)
        result = not attenuates(g.scopes, deleg.get(g.author, frozenset()))
        self._race_cache[cache_key] = result
        return result

    def _fact_race_killed(self, fact_id: str, author: str, required_scope: str, view: frozenset) -> bool:
        concurrent = frozenset(
            rid
            for rid in view
            if (rid in self.revokes or rid in self.role_revokes)
            and self.valid[rid]
            and rid not in self.anc[fact_id]
            and fact_id not in self.anc[rid]
        )
        if not concurrent:
            return False
        held, _ = self.authority(self.anc[fact_id], extra=concurrent)
        return not set_covers(held.get(author, frozenset()), required_scope)

    def _invite_usable(
        self, invite: _Invite, ctx: frozenset, extra: frozenset, ref_ts: Optional[int]
    ) -> bool:
        view = ctx | extra
        for r in self._kills(view):
            if r.target_event == invite.id:
                return False
            if invite.invite_pub is not None and r.target_key == invite.invite_pub:
                return False
        if ref_ts is not None and invite.expiry < ref_ts:
            return False
        if invite.by_root:
            return not self._rotation_race(invite.id, invite.author, view)
        held, _ = self.authority(ctx, extra=extra, ref_ts=ref_ts)
        return set_covers(held.get(invite.author, frozenset()), scope_invite(invite.role))

    def _concurrent_revocations(self, eid: str, view: frozenset) -> frozenset:
        return frozenset(
            rid
            for rid in view
            if (rid in self.revokes or rid in self.role_revokes)
            and self.valid[rid]
            and rid not in self.anc[eid]
            and eid not in self.anc[rid]
        )

    def _claim_alive(self, claim: _Claim, ctx: frozenset, extra: frozenset) -> bool:
        view = ctx | extra
        for r in self._kills(view):
            if r.target_event == claim.id:
                return False  # membership explicitly revoked
            if r.target_event == claim.invite_ref and claim.id not in self.anc[r.id]:
                return False  # claim-vs-revoke race: revoke wins
        invite = self.invites[claim.invite_ref]
        concurrent = self._concurrent_revocations(claim.id, view)
        # Inviter demotion racing the claim also kills it (safety bias);
        # demotion causally after the claim does not unmake the member.
        return self._invite_usable(invite, self.anc[claim.id], concurrent, claim.hlc_ts)

    def _role_grant_alive(self, rg: _RoleGrant, ctx: frozenset, extra: frozenset) -> bool:
        view = ctx | extra
        for r in self._kills(view):
            if r.target_event == rg.id:
                return False
        for rid, rr in self.role_revokes.items():
            if (
                rid in view
                and self.valid[rid]
                and rr.persona == rg.persona
                and rr.role == rg.role
                and rid not in self.anc[rg.id]  # re-grant after revoke survives
            ):
                return False
        if rg.by_root:
            return not self._rotation_race(rg.id, rg.author, view)
        return not self._fact_race_killed(rg.id, rg.author, scope_role_grant(rg.role), view)

    # -- members & roles ---------------------------------------------------------------

    def members_at(self, ctx: frozenset, extra: frozenset = frozenset()) -> tuple:
        """(members, persona_roles) alive in *ctx*.

        members: persona_id -> (claim, invite, current_key)
        persona_roles: persona-or-bare-key -> frozenset of role names
        """
        cache_key = (ctx, extra)
        cached = self._members_cache.get(cache_key)
        if cached is not None:
            return cached

        alive_by_invite: Dict[str, List[_Claim]] = {}
        for claim in self.claims.values():
            if claim.id in ctx and self._claim_alive(claim, ctx, extra):
                alive_by_invite.setdefault(claim.invite_ref, []).append(claim)

        # Surviving claims of one invite: the lowest event hashes win, up to the
        # invite's max_uses. For a single-use invite (max_uses == 1) this is the
        # min-hash winner, byte-identical to before; a multi-use invite admits
        # its first max_uses claims and a concurrent overflow past the bound
        # loses deterministically (highest hashes dropped).
        winners: List[_Claim] = []
        for invite_id in sorted(alive_by_invite):
            bound = self.invites[invite_id].max_uses
            ordered = sorted(alive_by_invite[invite_id], key=lambda c: c.id)
            winners.extend(ordered[:bound])

        # Two concurrent winners binding the same persona key: lowest id wins.
        members: Dict[str, tuple] = {}
        for claim in sorted(winners, key=lambda c: c.id):
            if claim.persona_pub in members:
                continue
            members[claim.persona_pub] = (claim, self.invites[claim.invite_ref])

        # Apply rekey chains (concurrent rekeys: lowest event hash wins).
        result: Dict[str, tuple] = {}
        view = ctx | extra
        for pid, (claim, invite) in members.items():
            current = pid
            used = set()
            while True:
                candidates = [
                    rk
                    for rid, rk in self.rekeys.items()
                    if rid in ctx
                    and rid not in used
                    and self.valid[rid]
                    and rk.persona == pid
                    and rk.old_pub == current
                    and self._rekey_alive(rk, view)
                ]
                if not candidates:
                    break
                winner = min(candidates, key=lambda r: r.id)
                used.add(winner.id)
                current = winner.new_pub
            result[pid] = (claim, invite, current)

        persona_roles: Dict[str, set] = {}
        for pid, (claim, invite, _current) in result.items():
            if self._claim_role_alive(claim, invite, ctx, extra):
                persona_roles.setdefault(pid, set()).add(invite.role)
        for rg in self.role_grants.values():
            if rg.id in ctx and self.valid[rg.id] and self._role_grant_alive(rg, ctx, extra):
                persona_roles.setdefault(rg.persona, set()).add(rg.role)

        out = (result, {k: frozenset(v) for k, v in persona_roles.items()})
        self._members_cache[cache_key] = out
        return out

    def _rekey_alive(self, rk: _Rekey, view: frozenset) -> bool:
        """A self-authorized rekey loses a race with the revocation of its
        authorizing key (a revoked key cannot outrun revocation by rekeying);
        an ancestral revoke already made it issuance-invalid, and a revoke
        causally *after* the rekey targets an abandoned key — a no-op.
        Root-authorized rekeys are the recovery path and never race-lose."""
        if not rk.self_authorized:
            return True
        for r in self._kills(view):
            if (
                r.target_key == rk.old_pub
                and r.id not in self.anc[rk.id]
                and rk.id not in self.anc[r.id]
            ):
                return False
        return True

    def _claim_role_alive(self, claim: _Claim, invite: _Invite, ctx, extra) -> bool:
        """The invite-granted role can be stripped by role.revoke without
        unmaking the membership."""
        view = ctx | extra
        for rid, rr in self.role_revokes.items():
            if (
                rid in view
                and self.valid[rid]
                and rr.persona == claim.persona_pub
                and rr.role == invite.role
                and rid not in self.anc[claim.id]
            ):
                return False
        return True

    def role_defs_at(self, ctx: frozenset) -> Dict[str, _RoleDef]:
        """LWW per name: highest version wins; equal versions break by hash."""
        best: Dict[str, _RoleDef] = {}
        for d in self.role_defs:
            if d.id not in ctx or not self.valid[d.id]:
                continue
            cur = best.get(d.name)
            if cur is None or (d.version, _neg_id(d.id)) > (cur.version, _neg_id(cur.id)):
                best[d.name] = d
        return best

    # -- the authority fixpoint ---------------------------------------------------------

    def authority(
        self, ctx: frozenset, extra: frozenset = frozenset(), ref_ts: Optional[int] = None
    ) -> tuple:
        """(held, deleg) maps key -> frozenset of scope patterns, at *ctx*.

        Standing delegations contribute only while a live chain connects
        them to the root lineage (the cascade, L4). *extra* injects
        revocation events from outside *ctx* for race evaluation.
        """
        if not self._ttl_present:
            ref_ts = None
        cache_key = (ctx, extra, ref_ts)
        cached = self._auth_cache.get(cache_key)
        if cached is not None:
            return cached

        held: Dict[str, frozenset] = {}
        deleg: Dict[str, frozenset] = {}
        root = self.root_at(ctx)
        held[root] = held.get(root, frozenset()) | UNIVERSE
        deleg[root] = deleg.get(root, frozenset()) | UNIVERSE

        # Role-held scopes (non-delegable) attach to current persona keys.
        members, persona_roles = self.members_at(ctx, extra)
        defs = self.role_defs_at(ctx)
        view = ctx | extra
        for pid, roles in persona_roles.items():
            key = members[pid][2] if pid in members else pid
            if self._key_revoked(key, view):
                continue
            scopes = frozenset()
            for role in roles:
                d = defs.get(role)
                if d is not None:
                    scopes |= d.scope_set
            if scopes:
                held[key] = held.get(key, frozenset()) | scopes

        usable = [
            g
            for gid, g in self.grants.items()
            if gid in ctx and self.valid[gid] and self._grant_usable(g, ctx, extra, ref_ts)
        ]
        changed = True
        while changed:
            changed = False
            for g in usable:
                if g.by_root:
                    eff = g.scopes
                else:
                    d = deleg.get(g.author)
                    if not d:
                        continue
                    eff = covered_subset(g.scopes, d)
                if not eff:
                    continue
                if not eff <= held.get(g.child, frozenset()):
                    held[g.child] = held.get(g.child, frozenset()) | eff
                    changed = True
                if g.can_redelegate and not eff <= deleg.get(g.child, frozenset()):
                    deleg[g.child] = deleg.get(g.child, frozenset()) | eff
                    changed = True

        result = (held, deleg)
        self._auth_cache[cache_key] = result
        return result

    def _upstream(self, author: str, key: str, ctx: frozenset) -> bool:
        """Provenance: is *key* downstream of *author* — via delegations
        or sponsored claims? An invite's ``invite_pub`` is not an edge: the
        invite does not prove the key is held; the claim signed by it does.

        Follows issuance-valid edges regardless of later revocation —
        revocation authority tracks who granted what, and stays with the
        granter even after intermediate links were themselves revoked
        (attenuation-safe: revoking can only remove authority).
        """
        edges: Dict[str, set] = {}
        for gid, g in self.grants.items():
            if gid in ctx and self.valid[gid]:
                edges.setdefault(g.author, set()).add(g.child)
        for cid, claim in self.claims.items():
            if cid in ctx and self.valid[cid]:
                sponsor = self.invites[claim.invite_ref].author
                edges.setdefault(sponsor, set()).add(claim.persona_pub)
        frontier = {author}
        seen = set()
        while frontier:
            cur = frontier.pop()
            if cur == key:
                return True
            if cur in seen:
                continue
            seen.add(cur)
            frontier.update(edges.get(cur, set()) - seen)
        return False

    def _current_key_at(self, persona: str, ctx: frozenset) -> Optional[str]:
        members, _ = self.members_at(ctx)
        rec = members.get(persona)
        return rec[2] if rec is not None else None

    # -- final-state views -----------------------------------------------------------------

    def invite_statuses(self, ctx: frozenset) -> Dict[str, str]:
        members, _ = self.members_at(ctx)
        # Admitted members per invite. members_at already caps this at each
        # invite's max_uses, so an invite is at its bound exactly when its count
        # reaches max_uses — single-use invites reach it at one member.
        used_by_invite: Dict[str, int] = {}
        for rec in members.values():
            used_by_invite[rec[1].id] = used_by_invite.get(rec[1].id, 0) + 1
        # Every key that is a member now: its persona key and its current key.
        member_keys = set(members) | {rec[2] for rec in members.values()}
        statuses: Dict[str, str] = {}
        for iid, invite in self.invites.items():
            if iid not in ctx or not self.valid[iid]:
                continue
            # Terminal at the bound (ranks where 'claimed' ranked, above
            # revoked/expired/dead). A multi-use invite with remaining uses is
            # NOT terminal here and falls through to the live/revoked/... ladder.
            if used_by_invite.get(iid, 0) >= invite.max_uses:
                statuses[iid] = (
                    INVITE_CLAIMED if invite.max_uses == 1 else INVITE_EXHAUSTED
                )
                continue
            # A key-bound invite whose key is already a member is spent, even
            # if this invite was not the one claimed: members_at admits one
            # membership per key, so a claim through it could admit no one.
            # The bound key has joined, so the invitation is no longer open
            # (auto-f7brg: a second invitation to a host that had already
            # joined showed as live on Membership's Invitations).
            if invite.invite_pub is not None and invite.invite_pub in member_keys:
                statuses[iid] = INVITE_CLAIMED
                continue
            directly_revoked = any(
                r.target_event == iid
                or (invite.invite_pub is not None and r.target_key == invite.invite_pub)
                for r in self._kills(ctx)
            )
            if directly_revoked:
                statuses[iid] = INVITE_REVOKED
            elif self.now is not None and invite.expiry < self.now:
                statuses[iid] = INVITE_EXPIRED
            elif not self._invite_usable(invite, ctx, frozenset(), self.now):
                statuses[iid] = INVITE_DEAD  # unclaimed invites die with their inviter
            else:
                statuses[iid] = INVITE_LIVE
        return statuses

    def invite_capacities(self, ctx: frozenset) -> Dict[str, dict]:
        """Per-invite use accounting for presentation: id -> {max_uses, used,
        remaining}. ``used`` is admitted members from the invite (members_at,
        already capped at max_uses), so ``remaining`` never goes negative. Every
        invite is single-use unless its event set max_uses, so a legacy invite
        reports {max_uses: 1, used: 0|1, remaining: 1|0}."""
        members, _ = self.members_at(ctx)
        used_by_invite: Dict[str, int] = {}
        for rec in members.values():
            used_by_invite[rec[1].id] = used_by_invite.get(rec[1].id, 0) + 1
        caps: Dict[str, dict] = {}
        for iid, invite in self.invites.items():
            if iid not in ctx or not self.valid[iid]:
                continue
            used = used_by_invite.get(iid, 0)
            caps[iid] = {
                "max_uses": invite.max_uses,
                "used": used,
                "remaining": max(0, invite.max_uses - used),
            }
        return caps

    def checkpoints_at(self, ctx: frozenset) -> tuple:
        return tuple(sorted(cid for cid in self.checkpoint_ids if cid in ctx and self.valid[cid]))

    def delegation_parents_at(self, ctx: frozenset) -> Dict[str, tuple]:
        """Delegation edges the authority fixpoint admits: each grant child
        key -> the sorted authors of its issuance-valid, usable grants at
        *ctx*. Read-only view for chain resolution (storage acceptance
        resolves a delegated actor key upward to a member persona)."""
        parents: Dict[str, set] = {}
        for gid, g in self.grants.items():
            if gid in ctx and self.valid[gid] and self._grant_usable(g, ctx, frozenset(), self.now):
                parents.setdefault(g.child, set()).add(g.author)
        return {child: tuple(sorted(authors)) for child, authors in parents.items()}

    def loss_heads_at(self, ctx: frozenset) -> tuple:
        """The maximal valid access contractions in *ctx* (RequiredLossHeads).

        Candidates: every valid ``revoke`` (event- and key-target),
        ``role.revoke``, ``member.rekey``, and ``key.rotate``, plus each
        valid ``role.define`` that drops at least one scope relative to
        ANY same-name definition in *ctx* it outranks in the LWW order
        ``(version, lower-hash-wins)`` — judged against the frontier, not
        the candidate's own ancestry, so a narrowing that only becomes
        effective at a merge (concurrent branches, equal-version
        tie-breaks) is still a contraction. Scope removal is decided by
        the coverage order (``attenuates``), not raw set difference, so a
        redefinition to a covering pattern is not a contraction. A
        definition that stops granting content (``content_granting`` true
        to false) is a contraction on the same terms.
        Deliberately over-inclusive in the safe direction (§6). These are
        the organization domain's loss heads, and every secret group's
        include them (:meth:`groups_at`).
        Maximality is over the causal-ancestry map: a candidate ancestral
        to another candidate is dominated. Sorted by event id.
        """
        candidates = set()
        for group in (self.revokes, self.role_revokes, self.rekeys, self.rotations):
            candidates.update(eid for eid in group if eid in ctx and self.valid[eid])
        defs_in_ctx = [d for d in self.role_defs if d.id in ctx and self.valid[d.id]]
        for d in defs_in_ctx:
            d_rank = (d.version, _neg_id(d.id))
            if any(
                p.name == d.name
                and p.id != d.id
                and (p.version, _neg_id(p.id)) < d_rank
                and (not attenuates(p.scope_set, d.scope_set)
                     # A version that stops granting content removes its
                     # holders from the reader set, as a removed scope does.
                     or (p.content_granting and not d.content_granting))
                for p in defs_in_ctx
            ):
                candidates.add(d.id)
        return tuple(
            sorted(
                c
                for c in candidates
                if not any(c in self.anc[o] for o in candidates if o != c)
            )
        )


def _groups():
    """``storagekit.groups``, imported on first use: storagekit imports the
    ledger at load, so the ledger reaches back only at fold time."""
    from tools.network.storagekit import groups

    return groups


def _neg_id(event_id: str) -> tuple:
    """Sort helper: makes 'lower hash wins' usable inside a max()."""
    return tuple(-b for b in bytes.fromhex(event_id))


def fold(ledger: Ledger, heads=None, now: Optional[int] = None) -> FoldState:
    """Fold *ledger* into an authority state.

    - *heads*: fold only the ancestry of these event ids (default: all
      current heads — the full DAG).
    - *now*: optional unix-ms timestamp for expiry evaluation (invite
      expiry, delegation TTLs). Omitted ⇒ time-independent state; the fold
      never reads the wall clock itself (L1 determinism).
    """
    return FoldState(_Folder(ledger, tuple(heads) if heads is not None else None, now))
