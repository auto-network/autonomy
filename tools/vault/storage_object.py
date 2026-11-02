"""A setting revision as a storage-domain object.

An ordinary setting keeps its payload as plain JSON in the organization's
database. That is right for almost everything and wrong for a credential:
whatever can read the file can read the secret, and the file is readable by
design — a host process opens it directly and the repository is mounted into
containers on purpose. Access control cannot close that surface, so the answer
is that the bytes in the row stop being the secret.

A vault setting stores a **locator**. The payload is encrypted once as a
content object under the organization's current key generation
(``0c206bd8-1c6`` §7, §9), and the row keeps only what finds it again. No key
material and no ciphertext: a row carrying either would put the secret back in
the file this exists to keep it out of.

**The mapping.** One setting is one object and one row is one revision, and
both identifiers are DERIVED rather than stored: the object from genesis,
set_id and key, the revision from the row id. A change REPLACES the row -- a
new row for the same key is the same object at a new revision, and the old
row is removed in the same transaction (``settings_ops.write_by_key``); a
vaulted setting is never stacked under overrides. Two nodes agree on the
object without asking each other.

**Two tiers, nested in this order** (§9.2). The storage state governs
membership — holding its secret means "I am an authorized member of this
domain". The policy class governs the human factor — holding its key means a
password (or, when the factor exists, a passkey PRF) was presented.

* ``audited``  — the storage state alone yields the content key. Released to
  any authorized session, so the boundary is ACCOUNTABILITY, not
  confidentiality. This is what the dashboard's cached state secret (§6)
  releases with no human present.
* ``secured``  — the object body is the policy-wrapped content key and the
  ciphertext it opens. A member holding the state opens the object and gets
  the wrapped key and nothing else; opening THAT needs the class, which needs
  the factor. The nesting is what makes a cached state secret insufficient by
  construction rather than by a check code could omit.

Composes built code and adds no cryptographic construction: object creation,
selection and advancement come from ``tools/network/storagekit``, the class
wrap from ``tools.vault.policy_class``, and the inner body seal is the same
``object_header.seal_body`` the outer layer uses, under a different key.
"""

from __future__ import annotations


import base64
import hashlib
import json
import os
from dataclasses import dataclass, field as dataclass_field, replace as dataclass_replace

from tools.network.idkit.canonical import canonical_json
from tools.network.storagekit import (
    acceptance,
    bridge as bridge_mod,
    distribution,
    lifecycle,
    object_header,
    objects,
    state as state_mod,
    suites,
)
from tools.network.storagekit.errors import StorageError
from tools.network.storagekit.lifecycle import StateAdvanceRequired

from .errors import VaultError
from .policy_class import open_cek, seal_cek

#: TIER (design of record §4.1) — WHO MUST PARTICIPATE. Distinct from the
#: policy class, which is the human-factor key and a separate axis; conflating
#: them is how a setting ends up labelled password-protected while nothing
#: enforces a password.
AUDITED = "audited"
SECURED = "secured"
TIERS = frozenset({AUDITED, SECURED})

#: Version tag opening every locator. The locator is an OPAQUE SCALAR, so this
#: is a prefix on a string rather than a field in an object — see
#: :func:`build_locator` for why that distinction is load-bearing.
LOCATOR_PREFIX = "autonomy.vault.v1."

#: Domain separation for the two derived identifiers. Distinct strings, so an
#: object id can never collide with a revision id derived from the same row.
_OBJECT_ID_DOMAIN = "autonomy/vault/object-id/v1"
_REVISION_ID_DOMAIN = "autonomy/vault/revision-id/v1"

#: The envelope version for a ``secured`` object body.
_SECURED_ENVELOPE_VERSION = 1

#: The one body suite a ``secured`` payload is sealed and opened under:
#: ChaCha20-Poly1305, which the browser performs the inner open with. The
#: OUTER storage-state object keeps ``suites.BODY_SUITE_DEFAULT``
#: (AES-256-GCM-SIV), as do audited bodies; only the policy layer differs.
SECURED_BODY_SUITE = suites.BODY_SUITE_LARGE


_LOCATOR_FIELDS = frozenset(
    {
        "genesis_id",
        "domain_id",
        "object_id",
        "revision_id",
        "storage_state_id",
        "tier",
        "policy_class_id",
        "required_policy",
    }
)

#: Who may receive a secret (graph://52d41773-fb9 §5.9, auto-r2lpw.12): only
#: the member's dashboard, sessions, or both -- the registry's one enum.
#: A row that names none is ``all``: a code default every existing row hits.
DEFAULT_ACCESS = "all"
#: The one value a session is refused.
DASHBOARD_ONLY = "dashboard"


def check_access(access) -> str:
    """``access`` if it is one of the registry's ``ACCESS`` values, else a refusal."""
    from tools.graph.schemas.vault_definition import ACCESS

    if access not in ACCESS:
        raise VaultError(f"vault access must be one of {ACCESS}, got {access!r}")
    return access


_ID_FIELDS = (
    "genesis_id",
    "domain_id",
    "object_id",
    "revision_id",
    "storage_state_id",
)


# ── the derived identifiers ───────────────────────────────────────────────


def object_id_for(genesis_id: str, set_id: str, key: str) -> str:
    """The object every revision of one setting belongs to.

    A function of the organization and the setting's identity, so it is stable
    across revisions, distinct across settings, and distinct across
    organizations — and two nodes compute the same value without coordinating.
    """
    return hashlib.sha256(
        canonical_json(
            {
                "domain": _OBJECT_ID_DOMAIN,
                "genesis_id": genesis_id,
                "set_id": set_id,
                "key": key,
            }
        )
    ).hexdigest()


def revision_id_for(genesis_id: str, setting_id: str) -> str:
    """The identity of ONE revision — one settings row.

    Derived from the row's own id, which is unique per row, so writing the
    same setting twice yields two revisions of one object. That is what an
    append-only history should look like, and it is why a vault setting is
    written by appending a row rather than rewriting one: rewriting a row
    would re-derive the same revision, and a committed revision admits only a
    byte-identical replay (``storagekit.store``, contract Invariant 7).
    """
    return hashlib.sha256(
        canonical_json(
            {
                "domain": _REVISION_ID_DOMAIN,
                "genesis_id": genesis_id,
                "setting_id": setting_id,
            }
        )
    ).hexdigest()


# ── the locator ───────────────────────────────────────────────────────────


def build_locator(
    *,
    genesis_id: str,
    domain_id: str,
    object_id: str,
    revision_id: str,
    storage_state_id: str,
    tier: str,
    policy_class_id: str | None = None,
    required_policy: str | None = None,
    access: str | None = None,
) -> str:
    """The OPAQUE SCALAR a vault setting stores in place of its payload.

    A scalar, and that is a correctness requirement rather than a preference.
    Settings resolution merges candidate rows with RFC 7386 ``json_merge_patch``
    BEFORE anything is decrypted (crib §17), and merge-patch RECURSES INTO
    OBJECTS. A locator shaped as an object would be merged field by field, so
    a partial override could yield one carrying the object id from one write
    and the revision id from another — addressing an object that was never
    written and deriving a wrap key for it. As a scalar it can only be
    replaced whole, which is the behaviour that step must have.

    The tier and the class reference travel INSIDE for the same reason: a
    sibling field could be merged in from another row, and a tier that can be
    overridden separately from the thing it describes is a downgrade waiting
    to happen.
    """
    if tier not in TIERS:
        raise VaultError(f"unknown tier {tier!r}; this build provides {sorted(TIERS)}")
    for name, value in (
        ("genesis_id", genesis_id),
        ("domain_id", domain_id),
        ("object_id", object_id),
        ("revision_id", revision_id),
        ("storage_state_id", storage_state_id),
    ):
        if not isinstance(value, str) or not value:
            raise VaultError(f"vault locator {name} must be a non-empty string")
    if tier == SECURED:
        if not policy_class_id or not required_policy:
            raise VaultError(
                "a secured locator names its policy class and the policy it "
                "requires; without them nothing states which human factor opens it"
            )
    elif policy_class_id is not None or required_policy is not None:
        raise VaultError(
            "an audited locator carries no policy class — the storage state "
            "alone yields its content key, and naming a class it does not use "
            "would assert a human factor nothing enforces"
        )
    fields = {
        "genesis_id": genesis_id,
        "domain_id": domain_id,
        "object_id": object_id,
        "revision_id": revision_id,
        "storage_state_id": storage_state_id,
        "tier": tier,
        "policy_class_id": policy_class_id,
        "required_policy": required_policy,
    }
    if access is not None:
        # Outside the AEAD, inside the scalar: the release check reads it
        # without opening the secret, and no merge can split it from its row.
        fields["access"] = check_access(access)
    body = canonical_json(fields)
    return LOCATOR_PREFIX + base64.urlsafe_b64encode(body).decode("ascii").rstrip("=")


def is_vault_locator(payload) -> bool:
    """Whether a settings payload is a locator rather than a value."""
    return isinstance(payload, str) and payload.startswith(LOCATOR_PREFIX)


def parse_locator(payload) -> dict:
    """Strictly read a locator back.

    Closed to an exact field set, like the armor body: a tolerated extra field
    would be somewhere to smuggle something into a row that resolution trusts.
    """
    if not is_vault_locator(payload):
        raise VaultError("this settings payload is not a vault locator")
    encoded = payload[len(LOCATOR_PREFIX) :]
    padding = "=" * (-len(encoded) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode(encoded + padding))
    except Exception as exc:  # noqa: BLE001 — any decode failure is one refusal
        raise VaultError(f"vault locator does not decode: {exc}") from exc
    if not isinstance(data, dict) or set(data) - {"access"} != _LOCATOR_FIELDS:
        raise VaultError(
            f"a vault locator must carry exactly {sorted(_LOCATOR_FIELDS)} — got "
            f"{sorted(data) if isinstance(data, dict) else type(data).__name__}"
        )
    if data["tier"] not in TIERS:
        raise VaultError(
            f"unknown tier {data['tier']!r}; refusing to resolve a secret whose "
            "release rule this build does not implement"
        )
    for name in _ID_FIELDS:
        if not isinstance(data[name], str) or not data[name]:
            raise VaultError(f"vault locator {name} must be a non-empty string")
    if "access" in data:
        check_access(data["access"])
    if data["tier"] == SECURED:
        if not data["policy_class_id"] or not data["required_policy"]:
            raise VaultError("a secured locator must name its policy class")
    elif data["policy_class_id"] is not None or data["required_policy"] is not None:
        raise VaultError("an audited locator must not name a policy class")
    return data


# ── what a writer holds ───────────────────────────────────────────────────


@dataclass
class Holdings:
    """Exactly what this writer has of the domain's key control.

    ``secrets`` are the state secrets it holds directly (mint seeds and
    accepted capability grants); ``descriptors`` and ``bridges`` are the
    public records it has seen. Kept as one object because the storage layer
    takes all three at once and separating them at every call site is how they
    drift apart.
    """

    secrets: dict = dataclass_field(default_factory=dict)
    descriptors: dict = dataclass_field(default_factory=dict)
    bridges: list = dataclass_field(default_factory=list)

    def reachable_secrets(self) -> dict:
        """Every state secret this writer can produce — held directly, or
        recovered backward from a held descendant through parent bridges,
        each hop commitment-checked inside the bridge module."""
        reachable = dict(self.secrets)
        for state_id, secret in sorted(self.secrets.items()):
            try:
                reachable.update(
                    bridge_mod.recover_ancestors(
                        state_id, secret, self.bridges, self.descriptors
                    )
                )
            except StorageError:
                # A poisoned or unopenable bridge body costs its edge, not the
                # write: the states still reachable by other paths remain.
                continue
        return reachable

    def usable_states(self) -> dict:
        """The descriptors whose secret this writer can actually produce.

        ``select_safe_state`` picks the smallest identifier among the states
        it is offered, with no view of what the caller holds — so offering it
        a safe state whose secret is unreachable makes the write fail on a
        state that was never a candidate for THIS writer. Selection is a
        property of the writer, so the candidate set is too.
        """
        reachable = self.reachable_secrets()
        return {
            state_id: descriptor
            for state_id, descriptor in self.descriptors.items()
            if state_id in reachable
        }

    def usable_heads(self, domain_id: "str | None" = None) -> list:
        """The maximal usable states — the ones to bridge a new state to.

        A state that some other usable state already names as a parent is
        reachable through it, so bridging to it as well adds an edge that
        carries nothing. *domain_id* keeps only one audience's states: a
        bridge never crosses storage domains.
        """
        usable = {
            state_id: descriptor
            for state_id, descriptor in self.usable_states().items()
            if domain_id is None or descriptor.domain_id == domain_id
        }
        covered = {
            parent
            for descriptor in usable.values()
            for parent in descriptor.parent_state_ids
        }
        return [d for state_id, d in sorted(usable.items()) if state_id not in covered]


@dataclass(frozen=True)
class StateAdvance:
    """A key generation minted in line with a write.

    ``descriptor`` and ``bridges`` are public and go to the broker;
    ``secret`` is the generation key itself and goes only into sealed
    capability grants. ``grants`` are already sealed to their recipients.
    """

    descriptor: object
    secret: bytes
    bridges: tuple
    grants: tuple = ()


@dataclass(frozen=True)
class SealedRevision:
    """One setting revision, encrypted. ``locator`` is what the row keeps."""

    locator: str
    header: object
    body: bytes
    advance: StateAdvance | None = None


# ── the write path (contract §10) ──────────────────────────────────────────


def _advance_in_line(author, audience, genesis_id, frontier, holdings, recipient_credentials):
    """Mint the generation this write needs, here, now.

    The gate is precisely that the writer holds the secret of a state whose
    covered-loss set includes every access contraction in its cited authority
    frontier (§7.4). Everything that gate requires is LOCAL: the fold is
    already computed, the key is 256 bits from the OS CSPRNG, and the
    descriptor is signed by the writer. So the writer holds the new secret by
    construction, having just generated it, and the write proceeds in the same
    operation — no round trip, no quorum, no waiting on a recipient existing.

    Bridges and grants are produced here but gate nothing: bridges are about
    reading old content and grants about other members reading the new
    content. Both are handed onward; neither is awaited.
    """
    domain_id = audience.domain_id
    required = sorted(audience.loss_heads)
    parents = holdings.usable_heads(domain_id)
    parent_secrets = holdings.reachable_secrets()
    authority_heads = sorted(frontier.heads)
    digest = acceptance.loss_projection_digest(frontier, domain_id)

    if required:
        descriptor, secret, bridges = lifecycle.advance_state(
            author,
            domain_id,
            genesis_id,
            required,
            digest,
            parents,
            {p.state_id: parent_secrets[p.state_id] for p in parents},
            authority_heads,
        )
    elif any(d.domain_id == domain_id for d in holdings.descriptors.values()):
        # Nothing is outstanding, yet no state was usable: this writer holds
        # no secret that reaches one. That is the unprovisioned member, which
        # is already broken for reading and is the capability-grant gap (§8),
        # not a contraction to cover. Minting here would strand an orphan
        # generation nobody can bridge to.
        raise StateAdvanceRequired(
            "no held secret reaches any state of this domain: this member has "
            "not been granted a capability yet"
        )
    else:
        # The domain has no generation at all — the first write founds one.
        descriptor, secret = state_mod.generate(
            author, genesis_id, domain_id, (), authority_heads, required, digest
        )
        bridges = ()

    grants = tuple(
        distribution.grant_current_head(
            author, domain_id, credential, descriptor, secret, authority_heads
        )
        for credential in recipient_credentials
    )
    return StateAdvance(descriptor, secret, tuple(bridges), grants)


def seal_revision(
    *,
    author,
    frontier,
    set_id: str,
    key: str,
    setting_id: str,
    payload,
    holdings: Holdings,
    ancestry,
    content_store,
    audience,
    tier: str = AUDITED,
    policy_class=None,
    recipient_credentials=(),
    body_suite_id: str = suites.BODY_SUITE_DEFAULT,
    access: str | None = None,
) -> SealedRevision:
    """Encrypt one setting revision and return the locator the row keeps.

    *holdings* is MUTATED when a generation is minted, so the next write in
    the same session finds it rather than minting a second one.

    *audience* (``storagekit.groups.Audience``) names who the secret is for:
    its storage domain, its members and the contractions a write to that
    domain must cover. The organization and a secret group take this one
    path; ``recipient_credentials`` are that audience's members' current
    credentials.

    Returns the sealed revision, including the :class:`StateAdvance` when one
    happened — its descriptor, bridges and grants are the caller's to hand to
    the broker. They are deliberately not published from here: publishing is
    not a precondition of the write, and a write that awaited it would have
    the outage the design spends §7.4 removing.
    """
    if tier not in TIERS:
        raise VaultError(f"unknown tier {tier!r}; this build provides {sorted(TIERS)}")
    genesis_id = frontier.genesis_id
    domain_id = audience.domain_id
    object_id = object_id_for(genesis_id, set_id, key)
    revision_id = revision_id_for(genesis_id, setting_id)

    plaintext = canonical_json(payload)
    inner = None
    if tier == SECURED:
        if policy_class is None:
            raise VaultError(
                "a secured setting is sealed under a policy class; without one "
                "the storage state alone would open it, which is the audited tier"
            )
        inner = _SecuredBody(policy_class, object_id, genesis_id)

    header, body, advance = _create_with_inline_advance(
        author=author,
        audience=audience,
        genesis_id=genesis_id,
        frontier=frontier,
        holdings=holdings,
        ancestry=ancestry,
        object_id=object_id,
        revision_id=revision_id,
        body_suite_id=body_suite_id,
        plaintext=plaintext,
        inner=inner,
        recipient_credentials=recipient_credentials,
    )
    content_store.put_object(header, body)
    return SealedRevision(
        locator=build_locator(
            genesis_id=genesis_id,
            domain_id=domain_id,
            object_id=object_id,
            revision_id=revision_id,
            storage_state_id=header.storage_state_id,
            tier=tier,
            policy_class_id=policy_class.class_id if tier == SECURED else None,
            required_policy=policy_class.policy if tier == SECURED else None,
            access=access,
        ),
        header=header,
        body=body,
        advance=advance,
    )


class _SecuredBody:
    """The policy layer, applied beneath the storage state.

    The object body is not the payload: it is the payload's content key sealed
    under the policy class, together with the ciphertext that key opens. A
    member holding the storage state opens the object and reaches exactly
    that, which proves membership and nothing else (§9.2).

    The content key is bound to its object through the same body associated
    data the outer layer uses, so a sealed key lifted to another object,
    revision or generation does not open there. ``setting_name`` in the class
    wrap is the object id — the setting's derived identity in this domain, and
    the only name for it a reader holding just the locator can reconstruct.
    """

    def __init__(self, policy_class, object_id, genesis_id):
        self.policy_class = policy_class
        self.object_id = object_id
        self.genesis_id = genesis_id

    def wrap(self, plaintext: bytes, **context) -> bytes:
        content_key = os.urandom(object_header.CEK_LEN)
        nonce = os.urandom(object_header.NONCE_LEN)
        ciphertext = object_header.seal_body(
            content_key,
            plaintext,
            body_suite_id=SECURED_BODY_SUITE,
            body_nonce=nonce,
            **context,
        )
        sealed = seal_cek(
            self.policy_class,
            content_key,
            genesis_id=self.genesis_id,
            setting_name=self.object_id,
            required_policy=self.policy_class.policy,
        )
        return canonical_json(
            {
                "v": _SECURED_ENVELOPE_VERSION,
                "sealed_cek": sealed,
                "body_suite_id": SECURED_BODY_SUITE,
                "nonce": nonce.hex(),
                "ciphertext": ciphertext.hex(),
            }
        )


def _create_with_inline_advance(
    *,
    author,
    audience,
    genesis_id,
    frontier,
    holdings,
    ancestry,
    object_id,
    revision_id,
    body_suite_id,
    plaintext,
    inner,
    recipient_credentials,
):
    """``create_object`` under a covering generation, minting one if needed.

    The mint is retried into the SAME call rather than reported to the caller,
    because the design's whole claim about this path is that the safe state
    comes into existence inside the writer's own operation.
    """
    domain_id = audience.domain_id
    context = dict(
        genesis_id=genesis_id,
        domain_id=domain_id,
        object_id=object_id,
        revision_id=revision_id,
    )

    def _create():
        selected_states = holdings.usable_states()
        body_plaintext = plaintext
        if inner is not None:
            # The inner seal binds the storage state, so it can only be built
            # once that state is chosen — which is why the safety selection
            # runs first and the payload is wrapped against its result.
            state_id = lifecycle.select_safe_state(
                domain_id, audience.loss_heads, selected_states.values(), ancestry
            ).state_id
            body_plaintext = inner.wrap(
                plaintext,
                storage_state_id=state_id,
                **context,
            )
        return objects.create_object(
            author,
            domain_id,
            body_plaintext,
            frontier,
            holdings.secrets,
            selected_states,
            ancestry=ancestry,
            bridges=list(holdings.bridges),
            descriptors=dict(holdings.descriptors),
            object_id=object_id,
            revision_id=revision_id,
            body_suite_id=body_suite_id,
        )

    try:
        header, body = _create()
        return header, body, None
    except StateAdvanceRequired:
        pass

    advance = _advance_in_line(
        author, audience, genesis_id, frontier, holdings, recipient_credentials
    )
    holdings.secrets[advance.descriptor.state_id] = advance.secret
    holdings.descriptors[advance.descriptor.state_id] = advance.descriptor
    holdings.bridges.extend(advance.bridges)
    header, body = _create()
    return header, body, advance


# ── a private group's rows (graph://912cc9da-fb3 §2b) ──────────────────────
#
# A private group's content object is its whole signed Settings row, sealed by
# the storage generation, so the name opens only to the group's members. A
# secured row is made in two phases around its member's persona signature: the
# inner body is sealed under the class at the storage state the outer seal will
# use, the member signs the row carrying it, and the outer seal is then made
# under exactly that state.


def secured_inner_body(
    *,
    author,
    frontier,
    audience,
    holdings: Holdings,
    ancestry,
    object_id: str,
    revision_id: str,
    payload,
    policy_class,
    recipient_credentials=(),
) -> tuple:
    """Phase one of a secured private row: ``(envelope, storage_state_id,
    advance)``. *envelope* is the ``_SecuredBody`` of *payload* bound to the
    storage state the writer selects (minting one in line when none is safe,
    as :func:`seal_revision` does; *holdings* is mutated then)."""
    genesis_id = frontier.genesis_id
    domain_id = audience.domain_id

    def select():
        state = lifecycle.select_safe_state(
            domain_id, audience.loss_heads, holdings.usable_states().values(), ancestry
        )
        return state.state_id

    advance = None
    try:
        state_id = select()
    except StateAdvanceRequired:
        advance = _advance_in_line(
            author, audience, genesis_id, frontier, holdings, recipient_credentials
        )
        holdings.secrets[advance.descriptor.state_id] = advance.secret
        holdings.descriptors[advance.descriptor.state_id] = advance.descriptor
        holdings.bridges.extend(advance.bridges)
        state_id = select()
    envelope = _SecuredBody(policy_class, object_id, genesis_id).wrap(
        canonical_json(payload),
        genesis_id=genesis_id,
        domain_id=domain_id,
        object_id=object_id,
        revision_id=revision_id,
        storage_state_id=state_id,
    )
    return json.loads(envelope), state_id, advance


def seal_private_row(
    *,
    author,
    frontier,
    audience,
    holdings: Holdings,
    ancestry,
    object_id: str,
    revision_id: str,
    plaintext: bytes,
    state_id: "str | None" = None,
    recipient_credentials=(),
    body_suite_id: str = suites.BODY_SUITE_DEFAULT,
) -> tuple:
    """``(header, body, advance)``: one private row's content object.

    With *state_id* (phase two of a secured row) only that state is offered,
    the one the inner body binds, so a write it no longer covers fails closed
    with :class:`StateAdvanceRequired` in ``create_object``'s own selection.
    Without, a generation is minted in line as :func:`seal_revision` does."""
    if state_id is None:
        return _create_with_inline_advance(
            author=author, audience=audience, genesis_id=frontier.genesis_id,
            frontier=frontier, holdings=holdings, ancestry=ancestry,
            object_id=object_id, revision_id=revision_id, body_suite_id=body_suite_id,
            plaintext=plaintext, inner=None, recipient_credentials=recipient_credentials,
        )
    descriptor = holdings.descriptors.get(state_id)
    header, body = objects.create_object(
        author, audience.domain_id, plaintext, frontier, holdings.secrets,
        {} if descriptor is None else {state_id: descriptor},
        ancestry=ancestry, bridges=list(holdings.bridges),
        descriptors=dict(holdings.descriptors), object_id=object_id,
        revision_id=revision_id, body_suite_id=body_suite_id,
    )
    return header, body, None


def open_object(header, body, holdings: Holdings) -> bytes:
    """The plaintext of one content object under *holdings*."""
    return objects.read_object(
        header, body, holdings.secrets, list(holdings.bridges), dict(holdings.descriptors)
    )


def secured_envelope_parts(envelope: dict, header, *, policy_class_id: str,
                           required_policy: str) -> tuple:
    """``(SealedContentKey, secured body)`` of a secured private row's inner
    envelope, in the shapes :func:`open_revision_for_member` and
    :func:`secured_body_for_member` return for a locator."""
    if not isinstance(envelope, dict) or envelope.get("v") != _SECURED_ENVELOPE_VERSION:
        raise VaultError("unsupported secured envelope")
    suites.require_suite(envelope["body_suite_id"], (SECURED_BODY_SUITE,))
    return (
        SealedContentKey(policy_class_id=policy_class_id, required_policy=required_policy,
                         sealed_cek=envelope["sealed_cek"]),
        {
            "body_suite_id": envelope["body_suite_id"],
            "nonce": envelope["nonce"],
            "ciphertext": envelope["ciphertext"],
            "version": header.version,
            "genesis_id": header.genesis_id,
            "domain_id": header.domain_id,
            "object_id": header.object_id,
            "revision_id": header.revision_id,
            "storage_state_id": header.storage_state_id,
        },
    )


# ── the read path (contract §9) ────────────────────────────────────────────


@dataclass(frozen=True)
class SealedContentKey:
    """A ``secured`` revision, opened as far as membership alone reaches.

    Holding the storage state proves membership and yields exactly this: the
    content key still sealed under the policy class, and nothing else (§9.2).
    Opening THAT needs the class, which needs the human factor — so what a
    member without one holds is a key it cannot use, which is the nesting
    working rather than a check something could omit.

    Carries no ciphertext. A reader that gets this has learned the secret's
    release rule and no part of the secret.
    """

    policy_class_id: str
    required_policy: str
    sealed_cek: dict


def _open_object(locator, holdings: Holdings, content_store):
    """The locator's object, opened under the storage state.

    Every read of a vault revision goes through here, so the storage layer is
    entered at exactly one place and ``objects.read_object`` performs the whole
    sequence — content address, secret recovery through bridges, descriptor
    commitment, unwrap, open.
    """
    reference = parse_locator(locator)
    header, body = content_store.get_object(
        reference["object_id"], reference["revision_id"]
    )
    opened = objects.read_object(
        header, body, holdings.secrets, list(holdings.bridges), dict(holdings.descriptors)
    )
    return reference, header, opened


def open_revision_for_member(locator, *, holdings: Holdings, content_store):
    """What the storage state ALONE yields — a payload, or a sealed key.

    ``audited`` returns the payload; ``secured`` returns a
    :class:`SealedContentKey` rather than refusing, because a member with no
    human factor has still legitimately opened the object. What it found there
    is a sealed key, and reporting that is not a downgrade — handing back a
    value would be.

    :func:`open_revision` is the call for a reader that HAS the factor and
    wants the value; this one is for a resolver that must serve every reader
    and holds no factor for any of them.
    """
    reference, _header, opened = _open_object(locator, holdings, content_store)
    if reference["tier"] == AUDITED:
        return json.loads(opened)
    envelope = json.loads(opened)
    if envelope.get("v") != _SECURED_ENVELOPE_VERSION:
        raise VaultError(f"unsupported secured envelope version {envelope.get('v')!r}")
    return SealedContentKey(
        policy_class_id=reference["policy_class_id"],
        required_policy=reference["required_policy"],
        sealed_cek=envelope["sealed_cek"],
    )


def secured_body_for_member(locator, *, holdings: Holdings, content_store) -> dict:
    """A ``secured`` revision's sealed inner body and its non-secret AAD context.

    What the storage state yields beneath :class:`SealedContentKey`: the
    ciphertext the sealed key opens, with the header fields the body seal
    binds, so the operator's browser can open it once its policy-class open
    has produced the content key. Ciphertext only — no key of any kind.
    """
    reference, header, opened = _open_object(locator, holdings, content_store)
    if reference["tier"] == AUDITED:
        raise VaultError("an audited revision has no sealed inner body")
    envelope = json.loads(opened)
    if envelope.get("v") != _SECURED_ENVELOPE_VERSION:
        raise VaultError(f"unsupported secured envelope version {envelope.get('v')!r}")
    suites.require_suite(envelope["body_suite_id"], (SECURED_BODY_SUITE,))
    return {
        "body_suite_id": envelope["body_suite_id"],
        "nonce": envelope["nonce"],
        "ciphertext": envelope["ciphertext"],
        "version": header.version,
        "genesis_id": header.genesis_id,
        "domain_id": header.domain_id,
        "object_id": header.object_id,
        "revision_id": header.revision_id,
        "storage_state_id": header.storage_state_id,
    }


def holds_a_descendant_of(state_id: str, holdings: Holdings) -> bool:
    """Whether this reader holds a generation DESCENDED from *state_id*.

    The storage layer refuses both cases the same way — no held secret reached
    the state — and they are different faults. A reader holding a descendant
    should have recovered the ancestor backward through parent bridges, so its
    failure says an edge is absent or unopenable. A reader holding nothing that
    descends from the state was simply never given a key that reaches it.

    Walks ``parent_state_ids`` in the public descriptors only: this is routing
    metadata, and answering it must not need a key.
    """
    descriptors = holdings.descriptors
    for held_id in sorted(holdings.secrets):
        held = descriptors.get(held_id)
        if held is None:
            continue
        seen = {held_id}
        frontier = list(held.parent_state_ids)
        while frontier:
            current = frontier.pop()
            if current == state_id:
                return True
            if current in seen:
                continue
            seen.add(current)
            descriptor = descriptors.get(current)
            if descriptor is not None:
                frontier.extend(descriptor.parent_state_ids)
    return False


def open_revision(
    locator,
    *,
    holdings: Holdings,
    content_store,
    content_key=None,
):
    """Resolve a locator back to the setting's payload.

    The storage state (the org's warm generation) opens the OUTER object here;
    the inner policy-class open — the human-factor step — happens in the
    operator's browser (B-1), which hands over ``content_key``: this one
    revision's already-unwrapped CEK, which opens nothing else. Opener seeds and
    the class key never reach the server. Audited objects need no ``content_key``
    (the storage state alone yields their plaintext).

    Raises :class:`VaultError` when the locator itself is unusable and lets
    the storage layer's own refusals through untouched — a reader who cannot
    reach the key must see that, not an empty value indistinguishable from a
    setting that was never written.
    """
    reference, header, opened = _open_object(locator, holdings, content_store)
    if reference["tier"] == AUDITED:
        return json.loads(opened)

    if content_key is None:
        raise VaultError(
            "this secret is secured: the storage state opened the object and "
            "yielded the wrapped content key, which opens only in the browser"
        )
    return open_secured_envelope(json.loads(opened), header, content_key)


def open_secured_envelope(envelope: dict, header, content_key) -> dict:
    """A secured inner *envelope*'s payload under its browser-unwrapped
    *content_key* (zeroed here), bound to the object *header* it was sealed
    in. Shared by an organization locator and a private row (§2b)."""
    if not isinstance(envelope, dict) or envelope.get("v") != _SECURED_ENVELOPE_VERSION:
        raise VaultError(f"unsupported secured envelope version {envelope.get('v')!r}")
    content_key = bytearray(content_key)
    try:
        suites.require_suite(envelope["body_suite_id"], (SECURED_BODY_SUITE,))
        inner_header = _replace_body(header, envelope)
        try:
            plaintext = object_header.open_body(
                inner_header, content_key, bytes.fromhex(envelope["ciphertext"])
            )
        except StorageError as exc:
            # A wrong content key or a tampered body fails the body AEAD; report
            # it at the vault boundary as a fail-closed VaultError, never as a
            # bare storage fault or an empty value.
            raise VaultError(
                "secured vault body does not open with this content key"
            ) from exc
    finally:
        content_key[:] = b"\x00" * len(content_key)
    return json.loads(plaintext)


def _replace_body(header, envelope):
    """The header as it applies to the INNER ciphertext.

    ``open_body`` reads the context it authenticates from a header, and the
    inner layer was sealed under the same context with its own nonce and its
    own content address. Rather than restate that context by hand — where a
    field could be forgotten and the binding silently weakened — the outer
    header is copied with exactly the two fields that differ replaced.
    """
    ciphertext = bytes.fromhex(envelope["ciphertext"])
    return dataclass_replace(
        header,
        body_suite_id=envelope["body_suite_id"],
        body_nonce=base64.b64encode(bytes.fromhex(envelope["nonce"])).decode("ascii"),
        ciphertext_hash=hashlib.sha256(ciphertext).hexdigest(),
    )
