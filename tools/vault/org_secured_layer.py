"""The secured layer of an organization audience (auto-189ri).

Every audience (the organization, or a chartered secret group) has one
secured layer: an ``organization`` policy class whose generations are rows
of ``autonomy.org.vault.class-generation``, each wrapped to the audience's
members' ORG persona class recipients (graph://52d41773-fb9 §5.2, §7.1).
The class has no membership and no authority of its own: a row is valid
only against the audience at the ledger frontier it cites (§5.7), and the
current generation is the newest valid one. A later row naming the same
``gen_id`` is that generation extended to a newcomer; it keeps every wrap
it had, so a member who left still holds what they held (§5.6).

Minting, extending and cycling happen in the member's browser; this module
only verifies the rows and resolves the class a secured write seals to.
Refusing an invalid row at the write API and at ingest is auto-r2lpw.11.

A PRIVATE group's generation rows are not org rows: they travel in the
envelope pool, and a member reads them from their private view
(``tools.vault.private_domain``, graph://912cc9da-fb3 §2d item 1). Every
function here takes that *view*; with one, its rows join the org set's and
all rows are judged at the view's augmented fold, which folds a public
frontier exactly as the public ledger does.
"""

from __future__ import annotations

from tools.graph.schemas.vault_class_generation import CLASS_GENERATION_SET_ID
from tools.vault.policy_class import ORGANIZATION_POLICY, Generation, PolicyClassRecord


def _rows(org: str) -> list:
    """Every live generation row of *org*'s own store (one per
    ``<audience>:<gen_id>``, its newest): ``(payload, signing_key, created_at)``."""
    from tools.graph import settings_ops

    members = settings_ops.read_owned_set(CLASS_GENERATION_SET_ID, org=org).members
    rows = []
    for m in members:
        class_id, gen_id = m.key.split(":", 1)      # the key names the generation
        rows.append(({**m.payload, "class_id": class_id, "gen_id": gen_id},
                     m.signing_key, m.created_at))
    return rows


def _audience_members(fold, audience_id: str):
    """``{current_key: MemberView}`` of the audience *audience_id* in *fold*
    (``storagekit.groups``: the organization by its genesis id, or a
    chartered group), or None when the fold has no such audience."""
    from tools.network.storagekit.groups import group_audience, organization_audience

    if audience_id == fold.genesis_id:
        audience = organization_audience(fold)
    elif audience_id in fold.groups:
        audience = group_audience(fold, audience_id)
    else:
        return None
    return {m.current_key: m for m in fold.members.values()
            if m.current_key in audience.members}


def _recipient(member) -> str | None:
    """The member's published ORG persona class recipient, or None (a
    version-1 credential publishes none until the member's next unlock
    supersedes it with a version-2 ``member.credential``, auto-biqme)."""
    credential = member.kem_credential or {}
    return credential.get("org_persona_class_recipient") or None


def ever_members(fold, audience_id: str):
    """The personas that were ever members of the audience *audience_id* at
    or before *fold*'s heads, or None when the fold has no such audience:
    for the organization every validly claimed persona, removed ones
    included; for a group its charter's initial members and the subject of
    every valid add (a later remove does not undo that they were members)."""
    from tools.network.storagekit.groups import event_valid

    if audience_id == fold.genesis_id:
        return frozenset(fold.claimed_personas)
    view = fold.groups.get(audience_id)
    if view is None:
        return None
    keys = [*view.charter.initial_members,
            *(e.subject for e in view.events if e.op == "add" and event_valid(view.charter, e))]
    return frozenset(p for p in map(fold.persona_for_key, keys) if p)


def generation_valid(row: dict, author: str | None, fold_at) -> bool:
    """§5.6, §5.7: the author is a current member of the audience at the
    cited frontier; every current member with a published recipient has a
    wrap at that recipient, and there is at least one (a generation that
    wraps no current member opens for nobody, auto-biqme); every wrap is of someone who was a member at or
    before that frontier (the current members are among them). Removal
    is future-only: a generation keeps the wraps of members who left, and
    only a new generation excludes them. ``fold_at(heads)`` folds the
    organization ledger at *heads*."""
    try:
        fold = fold_at(list(row["frontier"]))
    except Exception:  # noqa: BLE001 — a frontier this ledger cannot fold is not valid
        return False
    members = _audience_members(fold, row["class_id"])
    if members is None or author not in members:
        return False
    expected = {(m.persona, _recipient(m)) for m in members.values() if _recipient(m)}
    wraps = row["wraps"]
    actual = {(w.get("factor_id"), w.get("public_key")) for w in wraps}
    return (bool(expected) and len(actual) == len(wraps) and expected <= actual
            and {factor for factor, _key in actual} <= ever_members(fold, row["class_id"]))


def _valid_generations(org: str, fold_at, view=None) -> dict:
    """``{audience_id: [(gen_id, minted_at, row), ...]}``: each audience's
    valid generations, the current one last (§7.1: the current generation is
    the newest valid one).

    An organization audience's rows are ordered by ``minted_at``. A PRIVATE
    group's rows count only through an entry in the group's chain
    (auto-9wy3r.1), so a generation minted by someone the group removed is
    no generation at all, and their order is causal, never a timestamp: a
    generation's place is its first entry, its wraps are those of its latest
    entry (an extension to a newcomer), and the current one is the causal
    maximum, the lowest entry id among concurrent maxima."""
    out: dict = {}
    for row, author, _created_at in _rows(org):
        if generation_valid(row, author, fold_at):
            out.setdefault(row["class_id"], {})[row["gen_id"]] = row
    result = {aid: sorted(((gid, row["minted_at"], row) for gid, row in gens.items()),
                          key=lambda g: g[1])
              for aid, gens in out.items()}
    if view is not None:
        result.update(_private_generations(view, fold_at))
    return result


def _private_generations(view, fold_at) -> dict:
    frontier = view.seams()[0]
    by_gen: dict = {}
    for row, author, eid in view.generation_rows(frontier):
        if generation_valid(row, author, fold_at):
            by_gen.setdefault(row["class_id"], {}).setdefault(row["gen_id"], []).append((eid, row))
    out: dict = {}
    for audience_id, gens in by_gen.items():
        placed = []
        for gen_id, entries in gens.items():
            ids = [eid for eid, _row in entries]
            first = sorted(e for e in ids if not any(frontier.precedes(o, e) for o in ids))[0]
            latest = sorted(e for e in ids if not any(frontier.precedes(e, o) for o in ids))[0]
            placed.append((first, gen_id, dict(entries)[latest]))
        firsts = [first for first, _gid, _row in placed]
        current = sorted(e for e in firsts if not any(frontier.precedes(e, o) for o in firsts))[0]
        earlier = sorted((p for p in placed if p[0] != current),
                         key=lambda p: (sum(frontier.precedes(o, p[0]) for o in firsts), p[0]))
        ordered = [*earlier, next(p for p in placed if p[0] == current)]
        out[audience_id] = [(gen_id, row["minted_at"], row) for _first, gen_id, row in ordered]
    return out


def _ledger_fold_at(org: str):
    from tools.network.ledger import LedgerStore, org_ledger_db_path

    def fold_at(heads):
        with LedgerStore(org_ledger_db_path(org)) as store:
            return store.fold(heads=heads)

    return fold_at


def _fold_at_for(org: str, fold_at, view):
    return fold_at or (view.seams()[1] if view is not None else _ledger_fold_at(org))


def current_class(org: str, audience_id: str, *, fold_at=None, view=None) -> PolicyClassRecord | None:
    """The audience's secured layer as a class whose current generation is
    the newest valid one, or None when it has no valid generation yet."""
    gens = _valid_generations(org, _fold_at_for(org, fold_at, view), view).get(audience_id)
    if not gens:
        return None
    return PolicyClassRecord(
        class_id=audience_id,
        policy=ORGANIZATION_POLICY,
        generations=tuple(Generation.from_dict({
            "gen_id": row["gen_id"], "wraps": row["wraps"],
            "sealing_public_key": row["sealing_public_key"],
        }) for _gid, _minted, row in gens),
        created_at=gens[-1][1],
    )


def current_generations(org: str, *, fold_at=None, view=None) -> dict:
    """Per audience with a valid generation, its newest one:
    ``{audience_id: {"gen_id", "generation", "minted_at", "cycle_pending"}}``.
    ``generation`` is its 1-based position among the audience's valid
    generations; ``minted_at`` the ISO-8601 UTC time its minting browser
    recorded; ``cycle_pending`` whether it still wraps someone who is no
    longer in the audience (§7.2 flow 7a: derived, and no person is named).
    ``fold_at(None)`` is the ledger at its current heads."""
    # The view's fold_at folds at given heads only; its current frontier is
    # the augmented fold itself.
    current = view.seams()[0] if fold_at is None and view is not None else None
    fold_at = _fold_at_for(org, fold_at, view)
    current = current if current is not None else fold_at(None)
    out = {}
    for audience_id, gens in _valid_generations(org, fold_at, view).items():
        gen_id, minted_at, row = gens[-1]
        members = _audience_members(current, audience_id) or {}
        personas = {m.persona for m in members.values()}
        out[audience_id] = {
            "gen_id": gen_id,
            "generation": len(gens),
            "minted_at": minted_at,
            "cycle_pending": any(w["factor_id"] not in personas for w in row["wraps"]),
        }
    return out


def viewer_is_member(fold, viewer: str | None, group_id: str) -> bool:
    """Whether the key *viewer* (a member's own key or a delegate of it, such
    as the dashboard's storage delegate) is a CURRENT member of group
    *group_id* in *fold*. A manager who is not a member is not
    (graph://912cc9da-fb3 §2d item 3, §2f; coordinator ruling Q1)."""
    from tools.network.storagekit.acceptance import resolve_member_key

    if viewer is None or group_id not in fold.groups:
        return False
    return resolve_member_key(fold, viewer, fold.group_members(group_id)) is not None


def audience_state(org: str, view=None, *, viewer: str | None = None) -> dict:
    """What a member's browser needs to mint, extend or cycle: per audience
    its current members with their published recipients (None until a
    version-1 credential is superseded) and its valid generation rows in minting
    order, at the ledger's current heads, which a new row cites.

    Only audiences the viewer is in are listed (§2d item 3): the
    organization, then each group of which the key *viewer* (the
    dashboard's storage delegate) is a current member. No viewer, no group.
    With *view*, the member's private groups follow, each with its own
    ``heads``: the organization's public heads plus that group's own private
    events (``PrivateView.seams_for``), never another group's, which a member
    of only this group could not fold and whose deletion would strand the
    row (auto-2y17c). Only a private group's rows cite them."""
    from tools.network.ledger import LedgerStore, org_ledger_db_path

    with LedgerStore(org_ledger_db_path(org)) as store:
        heads = list(store.heads())
        fold = store.fold(heads=heads)
    entries = [(fold, fold.genesis_id, None)]
    entries += [(fold, gid, None) for gid in fold.groups if viewer_is_member(fold, viewer, gid)]
    fold_at = _ledger_fold_at(org)
    if view is not None:
        from tools.vault.private_domain import private_groups

        view.refresh()
        frontier, fold_at, _ancestry = view.seams()
        entries += [(frontier, gid, sorted(view.seams_for(gid)[0].heads))
                    for gid in private_groups(frontier)
                    if viewer_is_member(frontier, viewer, gid)]
    generations = _valid_generations(org, fold_at, view)
    audiences = []
    for at, audience_id, own_heads in entries:
        members = _audience_members(at, audience_id) or {}
        audiences.append({
            "audience_id": audience_id,
            "members": [{"persona": m.persona, "recipient": _recipient(m)}
                        for m in members.values()],
            "generations": [row for _gid, _minted, row in generations.get(audience_id, [])],
            **({"heads": own_heads} if own_heads is not None else {}),
        })
    return {"org": org, "genesis_id": fold.genesis_id, "heads": heads,
            "audiences": audiences}
