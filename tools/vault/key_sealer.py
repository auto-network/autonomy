"""Organization storage-domain sealer — the seam ``settings_ops`` uses there.

The write-direction twin of :mod:`tools.vault.key_holder`. ``settings_ops``
asks a registered *sealer* for the locator a ``@vaulted`` row stores in place
of its payload; in tests that sealer is injected, and in production nothing
built one, so every vaulted write failed closed with ``VaultSealerMissing``
and no vault row could ever be CREATED — the exact mirror of the read-side gap
``key_holder`` closed (``auto-a1pub``).

Personal secured Settings deliberately do not enter this module. They seal
directly to their owner policy class through ``personal_object`` and therefore
remain cold-writable without an organization delegate or fold. Organization
objects still fail closed here: there is no path that writes plaintext because
storage-domain sealing was unavailable.

## Three things this needs that the read side did not

Opening never mints. Sealing does — the first write after an access removal
advances the generation — so a sealer needs the material to author that
advance, which a holder never touches:

* an **author**, to sign,
* a **frontier**, the org's folded ledger, for its ``genesis_id``,
* an **ancestry** provider over the authority ledger.

## The author is the DELEGATE, never the persona

Crib ``1e005d5c-c11`` §12: the dashboard may hold domain content keys and the
agent delegate's signing key, and MUST NOT hold a persona signing key. So the
author here is the attenuated agent delegate (``auto-pw9bs.2``) whose chain
resolves to the member persona — not the persona itself.

That is not a style preference. Authoring as the persona would require a key
this process is forbidden to hold, so it would fail closed; the delegate is
what makes an unattended seal legitimate rather than a hole. The delegate is
scope-attenuated to exactly the two storage scopes and TTL-bounded, and
over-reach is refused by the FOLD rather than by an in-process check.

## Cold until a human unlocks, and that is the design

The delegate is MEMORY-class: empty after reboot until an unlock
re-provisions it. Crib §10 — "a reboot requiring a human to sign in and
reactivate the node is the ACCEPTED cost, not a defect to engineer around.
There is NO mode where a machine resumes usable without an unlock." So a
sealer registered before the first unlock has no author and refuses, and that
refusal is the system working.

Unattended operation on a fresh node therefore comes from the AGENT
performing the unlock — a throwaway persona whose factor the agents hold — and
never from the vault being warm across a restart. Do not add a provisioning
path that bypasses unlock; that is the hot-key-surviving-restart shape §10
retired.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from tools.graph import settings_ops
from tools.graph.schemas.registry import declared_home
from tools.network.storagekit.keycontrol import KeyControlStore
from tools.network.storagekit.credentials import select_current_credential
from tools.network.storagekit.groups import group_audience, organization_audience
from tools.vault.storage_object import Holdings, seal_revision
from tools.vault.store import VaultStore


def member_credentials(frontier, members, key_control, authority_ancestry) -> tuple:
    """The grant recipients a mint seals to — crib §line-167.

    ``∀ p ∈ domain principals: seal(G_new, p.current_credential)``. The
    recipients are the CURRENT members of the audience — *members*, read
    from the fold: the roster (``domain_member_keys``) for the organization,
    ``FoldState.group_members`` for a secret group — each resolved to its ONE
    current credential
    (``select_current_credential``) — not every credential the store has ever
    held. A removed member is absent from the fold and receives nothing, which
    is how revocation (R6) holds; a superseded credential loses the tie-break,
    which is how a KEM rotation holds. Granting to ``accepted_credentials()``
    instead re-grants the new generation to removed and rotated-out keys — the
    crib's F-001 warns that "the re-key achieves NOTHING."
    """
    # Claims may arrive through admission or replicated ledger Settings.
    # Register their verified public credentials before selecting recipients.
    for member in frontier.members.values():
        if member.roles and member.kem_credential:
            key_control.accept_credential(member.kem_credential)
    recipients = []
    for persona in sorted(members):
        candidates = key_control.credentials_for_persona(persona)
        if not candidates:
            continue  # a current member who has not published a credential yet
        recipients.append(select_current_credential(candidates, authority_ancestry))
    return tuple(recipients)


class VaultSealerNotReady(RuntimeError):
    """No author is available, so nothing can be sealed.

    Raised rather than returned so the write aborts with the plaintext
    unwritten — ``_seal_vault_payload`` treats a raising sealer exactly like a
    missing one, which is what we want: the only outcomes are a real locator
    or no row.
    """


class NoSecuredLayer(VaultSealerNotReady):
    """A secured write names an audience that has no secured layer yet: no
    class public key exists to seal to. Only a member's browser can mint the
    first generation (auto-8xaro), so the write waits for that member's
    signature rather than being refused outright."""




def build_vault_sealer(
    cache,
    author_provider: Callable[[str], object],
    ledger_provider: Callable[[str, "str | None"], object],
    private_view_provider: Callable[[str], object] = lambda org: None,
) -> Callable[..., str]:
    """Return the sealer callable ``settings_ops`` invokes on a vaulted write.

    There are no store paths. A vault set's ciphertext and key-control records
    land in the SAME database file ``settings_ops`` writes the row to, resolved
    per call by :func:`~tools.vault.db_content_store.vault_db_path_for`. A
    single path here would have put every scope's secrets in one sidecar —
    both a store the design does not have, and a routing leak between
    organizations.

    ``cache`` is the same :class:`~tools.vault.key_holder.VaultKeyCache` the
    holder reads. The ``Holdings`` built here is deliberately byte-identical to
    the holder's: one shape, constructed the same way in both directions, so a
    value sealed by this process is opened by the same material that sealed it
    and a divergence cannot hide in a second construction.

    ``author_provider(org)`` returns that organization's delegate SIGNING KEY,
    or ``None`` before an unlock has provisioned one — not the
    ``StorageDelegate`` wrapper, which carries the public facts around it.
    ``seal_revision`` signs with what it is given (``creator.sign_hex``), and
    the public half is what the fold resolves up the delegation chain to the
    member persona.

    A callable rather than a value because the delegate is renewed and revoked
    over a process's life, and a captured one would go stale exactly when it
    matters.

    ``ledger_provider(set_id, org)`` returns ``(frontier, fold_at,
    authority_ancestry)`` or ``None``. It takes the SET as well as the org
    for organization storage. Personal-homed Settings bypass this sealer and
    encrypt directly through personal_object. Three seams rather than one,
    because they are not
    interchangeable and conflating them is silently wrong:

    * ``frontier`` is a folded VALUE, for :func:`seal_revision`.
    * ``fold_at`` is a CALLABLE — ``accept_state`` folds at the descriptor's
      own cited ``authority_heads``, not at ours.
    * ``authority_ancestry`` is the LEDGER's ancestry, and BOTH calls take it.
      Neither takes the storage DAG. The rule is the argument, not the callee:
      both seams resolve LOSS HEADS, and a loss head is a ledger event, so the
      closure has to be over ledger ids. ``keycontrol`` says it outright —
      acceptance runs with the ledger ancestry, "never this store's, which
      closes over storage ``state_id``s and is a different DAG over a different
      identifier space". The storage DAG is internal to the store's own
      reachability and is not an argument to anything here.

    A provider rather than captured values for the same reason the author is:
    the fold advances, and sealing against a stale frontier mints into a
    generation the org has moved past.

    ``private_view_provider(org)`` returns this member's
    :class:`~tools.vault.private_domain.PrivateView` of the organization, or
    None before an unlock has built one. A write naming a PRIVATE group is
    refused here: its row is written whole by :class:`PrivateWriter`
    (graph://912cc9da-fb3 §2b). Every other write keeps the provider's
    public seams.
    """
    def sealer(
        *,
        set_id: str,
        schema_revision: int,
        key: str,
        setting_id: str,
        payload: dict,
        tier: str,
        org: "str | None",
        policy_class_id: "str | None" = None,
        group_id: "str | None" = None,
        access: "str | None" = None,
    ) -> str:
        author = author_provider(org)
        if author is None:
            raise VaultSealerNotReady(
                f"{set_id} is a vault set, but this process holds no agent "
                f"delegate to author the seal. The delegate is provisioned at "
                f"unlock and does not survive a restart, so unlock this node "
                f"before writing. This is storage authorship, not a vault "
                f"factor gesture or per-write operator approval."
            )
        ledger = ledger_provider(set_id, org)
        if ledger is None:
            raise VaultSealerNotReady(
                f"{set_id} is a vault set, but organization {org!r} has no "
                f"folded ledger to seal against — a secret is addressed by its "
                f"genesis, so an unfounded organization cannot hold one."
            )
        frontier, fold_at, authority_ancestry = ledger
        # A private group's row is its whole signed record inside its
        # content object, written by :class:`PrivateWriter` through
        # ``write_by_key``; a value sealed here would need a replicated row
        # naming its domain (graph://912cc9da-fb3 §2b).
        view = private_view_provider(org) if group_id is not None else None
        if view is not None:
            from tools.vault.private_domain import is_private_group

            view.refresh()
            if is_private_group(view.seams()[0], group_id):
                raise VaultSealerNotReady(
                    f"{set_id} names private group {group_id[:12]}, whose rows are "
                    "written through its private view, not sealed into this store"
                )
        if group_id is not None and group_id in frontier.groups \
                and frontier.groups[group_id].charter.visibility == "private":
            raise VaultSealerNotReady(
                f"{set_id} names private group {group_id!r}, whose key control "
                "lives only in a member's private view, which this process has "
                "not built: unlock this node first"
            )
        # The audience: the organization unless the write names a secret
        # group, which must be chartered in this fold (§5.2).
        if group_id is None:
            audience = organization_audience(frontier)
        elif group_id in frontier.groups:
            audience = group_audience(frontier, group_id)
        else:
            raise VaultSealerNotReady(
                f"{set_id} names secret group {group_id!r}, which organization "
                f"{org!r} has not chartered at this frontier"
            )
        from tools.vault.key_holder import _scoped_db

        policy_class = None
        if tier == "secured" and declared_home(set_id) == "organization":
            # An organization audience's secured layer (auto-189ri): the
            # newest valid generation of the audience's class, read from the
            # organization store (graph://52d41773-fb9 §7.2 flow 2).
            from tools.vault.org_secured_layer import current_class

            audience_id = group_id or frontier.genesis_id
            policy_class = current_class(org, audience_id, fold_at=fold_at)
            if policy_class is None:
                raise NoSecuredLayer(
                    f"{set_id}: audience {audience_id!r} of organization {org!r} "
                    "has no secured layer yet: deposit this secret once through "
                    "Central, which mints it in your browser, or ask a member to"
                )
        elif tier == "secured":
            if not isinstance(policy_class_id, str) or not policy_class_id:
                raise VaultSealerNotReady(
                    "a secured Setting write must name the policy class whose "
                    "public key receives it"
                )
            from tools.graph.schemas.vault_policy_class import (
                VAULT_POLICY_CLASS_SET_ID,
            )

            class_db = _scoped_db(VAULT_POLICY_CLASS_SET_ID, org)
            with VaultStore(class_db) as class_store:
                policy_class = class_store.get_class(policy_class_id)
        # Resolve the content store through the same declared-home rule as
        # Settings. Direct callers also use this to read historical formats.
        from tools.vault.db_content_store import DbContentStore

        scoped = _scoped_db(set_id, org)
        with KeyControlStore(scoped) as key_control, DbContentStore(scoped) as content_store:
            holdings = Holdings(
                secrets=cache.secrets,
                descriptors=key_control.states,
                bridges=list(key_control.accepted_bridges()),
            )
            sealed = seal_revision(
                author=author,
                frontier=frontier,
                set_id=set_id,
                key=key,
                setting_id=setting_id,
                payload=payload,
                holdings=holdings,
                # AUTHORITY-ledger ancestry, the same one accept_state takes.
                # Both resolve LOSS HEADS, which are ledger events: this one
                # reaches state_covers(descriptor, frontier.loss_heads,
                # ancestry) -> ancestry(descriptor.covered_loss_heads). The
                # storage DAG is a different identifier space and appears in
                # neither top-level call — it is internal to the key-control
                # store's own reachability.
                ancestry=authority_ancestry,
                content_store=content_store,
                audience=audience,
                tier=tier,
                policy_class=policy_class,
                # Every current audience member's credential receives a grant
                # when this write mints a generation — the durable recovery
                # copy _land_advance persists. Without this, advance.grants
                # is () and grant persistence keeps nothing: the generation
                # dies with the process cache (graph://991c3b85-06e).
                recipient_credentials=member_credentials(
                    frontier, audience.members, key_control, authority_ancestry
                ),
                access=access,
            )
            if sealed.advance is not None:
                _land_advance(
                    sealed.advance, cache, key_control, fold_at,
                    authority_ancestry,
                )
            return sealed.locator

    return sealer


def _land_advance(advance, cache, key_control, fold_at, authority_ancestry) -> None:
    """Persist and cache the generation a write just minted.

    Sealing MINTS on the first vault write and on the first write after an
    access removal, and ``seal_revision`` deliberately does not publish what it
    minted: "its descriptor, bridges and grants are the caller's to hand to the
    broker." Dropping it does not fail the write — it writes an object sealed
    under a generation whose descriptor is in no store and whose secret is in
    no cache, so the row is written and CANNOT BE READ BACK, and the next write
    re-mints because it cannot find the first.

    Three things are load-bearing:

    * The DESCRIPTOR is accepted into the key-control store, so the holder —
      which builds its ``Holdings`` from exactly that store — finds the
      generation on the way back.
    * The SECRET is fed to the cache. ``seal_revision`` did add it to the
      holdings we passed, but ``VaultKeyCache.secrets`` hands out a COPY, so
      that mutation lands on a dict that dies with this call.
    * The GRANTS are persisted into the key-control store. Each seals the new
      generation's secret to a member's KEM credential; for a personal store —
      one member, the operator — that is a self-grant. It is the ONLY DURABLE
      copy of the generation secret: the cache is in-memory and dies on
      restart, so without the persisted grant a reboot loses the key and the
      secret can never be reopened. At the next unlock the operator re-derives
      their KEM key from the root and opens the grant to rebuild the cache
      (``open_generation_keys``). Grants for OTHER fleet members still reach
      them through the broker (``auto-pw9bs.3``); persisting here — the local
      recipient's own recovery copy — does not replace that.
    """
    key_control.accept_state(
        advance.descriptor,
        fold_at,
        authority_ancestry,
        bridges=tuple(advance.bridges),
    )
    cache.add(advance.descriptor.state_id, advance.secret)
    for grant in advance.grants:
        key_control.accept_grant(grant)


@dataclass(frozen=True)
class PreparedPrivateRow:
    """A private row prepared for its member's persona signature: the record
    to sign and what its outer seal must reuse (the object and revision its
    inner body binds, and the storage state, for a secured row)."""

    org: str
    group_id: str
    setting_id: str
    object_id: str
    revision_id: str
    state_id: "str | None"
    record: dict


class PrivateWriter:
    """Writes a private group's rows from this member's dashboard (B4,
    graph://912cc9da-fb3 §2b, §2c).

    A row is its whole signed Settings record sealed by the group's storage
    generation into a content object, which goes into the envelope pool with
    any generation the write minted. Authority is judged at the member's
    augmented fold (``private_row_refused``). Nothing is written to the
    organization's replicated Settings, key-control or content tables.
    """

    def __init__(self, cache, author_provider: Callable[[str], object],
                 private_view_provider: Callable[[str], object]):
        self._cache = cache
        self._author = author_provider
        self._views = private_view_provider

    def view(self, org: str, group_id: "str | None" = None):
        """This member's view of *org*, refreshed, when it holds private
        group *group_id* (or any view, without one); else None."""
        from tools.vault.private_domain import is_private_group

        view = self._views(org) if org else None
        if view is None:
            return None
        view.refresh()
        if group_id is not None and not is_private_group(view.seams()[0], group_id):
            return None
        return view

    def _require_view(self, org: str, group_id: str):
        view = self.view(org, group_id)
        if view is None:
            raise VaultSealerNotReady(
                f"private group {group_id[:12]} is not in this dashboard's private view"
            )
        return view

    def _refuse(self, frontier, org, group_id, set_id, schema_revision, key, signing_key):
        from tools.network.settingskit.authority import private_row_refused
        from tools.network.settingskit.boundary import resolve_signer_persona

        reason = private_row_refused(frontier, group_id=group_id, set_id=set_id,
                                     schema_revision=schema_revision, key=key,
                                     signing_key=signing_key)
        if reason is not None:
            raise settings_ops.SettingsSignerRefused(
                org, set_id, key, reason, resolve_signer_persona(frontier, signing_key))

    def _seal(self, org, view, group_id, *, object_id, revision_id, plaintext, state_id=None):
        from tools.vault.storage_object import seal_private_row

        author = self._author(org)
        if author is None:
            raise VaultSealerNotReady(
                "this process holds no agent delegate to author the seal; unlock this node"
            )
        seams = view.seams()
        frontier, fold_at, ancestry = seams
        audience = group_audience(frontier, group_id)
        key_control = view.key_control
        holdings = Holdings(secrets=self._cache.secrets, descriptors=key_control.states,
                            bridges=list(key_control.accepted_bridges()))
        header, body, advance = seal_private_row(
            author=author, frontier=frontier, audience=audience, holdings=holdings,
            ancestry=ancestry, object_id=object_id, revision_id=revision_id,
            plaintext=plaintext, state_id=state_id,
            recipient_credentials=member_credentials(frontier, audience.members, key_control,
                                                     ancestry),
        )
        if advance is not None:
            _land_advance(advance, self._cache, key_control, fold_at, ancestry)
        view.content.put_object(header, body)
        view.publish_row(group_id, advance, header, body, author, seams)

    @staticmethod
    def _ids(genesis_id: str) -> tuple:
        """``(setting_id, object_id, revision_id)`` of a new row. The object id
        is random: one derived from the name would let anyone holding only
        the header (a manager who is not a member) test a guessed name."""
        import secrets
        from uuid import uuid4

        from tools.vault.storage_object import revision_id_for

        setting_id = str(uuid4())
        return setting_id, secrets.token_hex(32), revision_id_for(genesis_id, setting_id)

    def write(self, org: str, group_id: str, *, set_id: str, schema_revision: int, key: str,
              payload, state: str, signer) -> str:
        """Write one row signed by *signer* (a ``SigningContext``: the member's
        storage delegate). *payload* is the record's payload as stored (a
        vaulted row's :func:`~tools.vault.private_domain.stored_form`, or None
        for a tombstone). Returns the row's setting id."""
        from tools.network.clock import now_ms
        from tools.network.settingskit.envelope import build_record, sign_record
        from tools.vault.private_domain import row_plaintext

        view = self._require_view(org, group_id)
        frontier = view.seams()[0]
        self._refuse(frontier, org, group_id, set_id, schema_revision, key, signer.key.public_hex)
        setting_id, object_id, revision_id = self._ids(frontier.genesis_id)
        record = build_record(
            org=frontier.genesis_id, set_id=set_id, key=key, schema_revision=int(schema_revision),
            publication_state=state, deprecated=False, successor_id=None, payload=payload,
            signed_at=int(now_ms()), signing_key=signer.key.public_hex, witness=signer.witness,
        )
        self._seal(org, view, group_id, object_id=object_id, revision_id=revision_id,
                   plaintext=row_plaintext(record, sign_record(signer.key, record)))
        return setting_id

    def prepare(self, org: str, group_id: str, *, set_id: str, schema_revision: int, key: str,
                payload, state: str, tier: "str | None", access, signing_key: str,
                witness) -> PreparedPrivateRow:
        """A row the member's persona signs in their browser. A secured value
        is sealed now under the group's secured layer, bound to the storage
        state its outer seal will use; a generation minted for it goes into
        the pool now, so no later write is sealed under one the pool lacks."""
        from tools.network.clock import now_ms
        from tools.network.settingskit.envelope import build_record
        from tools.vault.private_domain import stored_form
        from tools.vault.storage_object import secured_inner_body

        view = self._require_view(org, group_id)
        seams = view.seams()
        frontier, fold_at, ancestry = seams
        self._refuse(frontier, org, group_id, set_id, schema_revision, key, signing_key)
        setting_id, object_id, revision_id = self._ids(frontier.genesis_id)
        state_id, stored = None, payload
        if tier == "secured" and payload is not None:
            from tools.vault.org_secured_layer import current_class

            policy_class = current_class(org, group_id, fold_at=fold_at, view=view)
            if policy_class is None:
                raise NoSecuredLayer(
                    f"{set_id}: private group {group_id[:12]} has no secured layer yet: "
                    "deposit this secret once through Central, which mints it in your browser"
                )
            author = self._author(org)
            if author is None:
                raise VaultSealerNotReady(
                    "this process holds no agent delegate to author the seal; unlock this node"
                )
            audience = group_audience(frontier, group_id)
            key_control = view.key_control
            holdings = Holdings(secrets=self._cache.secrets, descriptors=key_control.states,
                                bridges=list(key_control.accepted_bridges()))
            envelope, state_id, advance = secured_inner_body(
                author=author, frontier=frontier, audience=audience, holdings=holdings,
                ancestry=ancestry, object_id=object_id, revision_id=revision_id,
                payload=payload, policy_class=policy_class,
                recipient_credentials=member_credentials(frontier, audience.members,
                                                         key_control, ancestry),
            )
            if advance is not None:
                _land_advance(advance, self._cache, key_control, fold_at, ancestry)
                view.publish_advance(group_id, advance, author, seams)
            stored = stored_form("secured", envelope, access=access, policy_class=policy_class)
        elif tier is not None:
            stored = stored_form(tier, payload, access=access)
        record = build_record(
            org=frontier.genesis_id, set_id=set_id, key=key, schema_revision=int(schema_revision),
            publication_state=state, deprecated=False, successor_id=None, payload=stored,
            signed_at=int(now_ms()), signing_key=signing_key, witness=witness,
        )
        return PreparedPrivateRow(org=org, group_id=group_id, setting_id=setting_id,
                                  object_id=object_id, revision_id=revision_id,
                                  state_id=state_id, record=record)

    def commit(self, prepared: PreparedPrivateRow, signature: str) -> str:
        """Seal *prepared*'s row with its persona *signature* and put it into
        the pool, judged again at the member's current augmented fold. A
        secured row's outer seal is offered only the state its inner body
        binds; a state no longer safe fails closed in the selection."""
        from tools.network.idkit.errors import SignatureError
        from tools.network.settingskit.envelope import EnvelopeFormatError, verify_record
        from tools.vault.private_domain import row_plaintext

        record, org = prepared.record, prepared.org
        try:
            verify_record(record, signature)
        except (SignatureError, EnvelopeFormatError, ValueError, TypeError):
            raise settings_ops.SettingsSignerRefused(
                org, record["set_id"], record["key"], "signature_invalid") from None
        view = self._require_view(org, prepared.group_id)
        self._refuse(view.seams()[0], org, prepared.group_id, record["set_id"],
                     int(record["schema_revision"]), record["key"], record["signing_key"])
        self._seal(org, view, prepared.group_id, object_id=prepared.object_id,
                   revision_id=prepared.revision_id, plaintext=row_plaintext(record, signature),
                   state_id=prepared.state_id)
        return prepared.setting_id

    def reconcile(self, org: str, signer) -> int:
        """Adopt by reseal (§2c, D3): reseal under *signer* each live revision
        this machine accepted before its signer left the group. Audited and
        plain rows only; a secured row is resealed in the member's browser at
        their next root unlock (B6). Returns how many were resealed."""
        view = self.view(org)
        if view is None or signer is None:
            return 0
        _live, adoptable = view.judge(self._cache)
        adopted = 0
        for row in adoptable:
            if row.tier == "secured":
                continue
            self.write(org, row.group_id, set_id=row.set_id, schema_revision=row.schema_revision,
                       key=row.key, payload=row.payload,
                       state=row.record["publication_state"], signer=signer)
            adopted += 1
        return adopted


def register_vault_sealer(
    cache,
    author_provider: Callable[[str], object],
    ledger_provider: Callable[[str, "str | None"], object],
    private_view_provider: Callable[[str], object] = lambda org: None,
) -> Callable[..., str]:
    """Build the sealer and install it as the process's vault sealer.

    Call once per process, alongside
    :func:`~tools.vault.key_holder.register_key_holder`. Registering before the
    first unlock is correct and intended: the providers are read live, so a
    write attempted before unlock fails with "no delegate to author the seal"
    — which says what to do — rather than with "no sealer registered", which
    reads like a missing installation.
    """
    sealer = build_vault_sealer(cache, author_provider, ledger_provider, private_view_provider)
    settings_ops.set_vault_sealer(sealer)
    settings_ops.set_private_writer(PrivateWriter(cache, author_provider, private_view_provider))
    return sealer
