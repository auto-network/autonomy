"""Every production Setting schema declares its payload's fields.

Declared fields are the contract. They are what ``validate_payload``
enforces, what ``graph set schema`` prints, what the exported JSON schema
and the generated TypeScript are built from. A schema declaring none
publishes nothing any of those can use, and enforcement has nothing to
enforce — the payload's shape then lives only in whatever its ``validate``
method happens to check, where no consumer can read it.

This is a check over the LIVE REGISTRY rather than a guard in
``__init_subclass__``. Tests legitimately define minimal throwaway schemas
with no fields, and ``test_no_annotations_is_fine`` asserts that stays
allowed; enforcing at construction breaks that contract and ~135 test
schemas with it. The guarantee that matters is about schemas the product
ships, and that is exactly what this asserts.
"""
from __future__ import annotations

import importlib
import pathlib

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]


def _import_all_production_schema_modules() -> None:
    for path in list((REPO_ROOT / "tools").rglob("*.py")) + list(
        (REPO_ROOT / "agents").rglob("*.py")
    ):
        s = str(path)
        if "/tests/" in s or path.name.startswith("test_"):
            continue
        try:
            if "SettingSchema)" not in path.read_text(errors="ignore"):
                continue
        except OSError:
            continue
        module = str(path.relative_to(REPO_ROOT))[:-3].replace("/", ".")
        try:
            importlib.import_module(module)
        except Exception:  # pragma: no cover - a module that cannot import
            continue        # is another test's problem, not this one's


@pytest.fixture(scope="module")
def registered_schemas():
    from tools.graph.schemas import registry as R

    _import_all_production_schema_modules()
    out = []
    for set_id in R.list_registered_set_ids():
        for revision in range(1, 12):
            cls = R.get_schema(set_id, revision)
            if cls is None:
                continue
            # The registry is process-global and other tests register throwaway
            # schemas into it. Only schemas defined in production modules are
            # shipped contracts; a class defined inside a test module is not.
            module = cls.__module__ or ""
            if ".tests." in module or module.rsplit(".", 1)[-1].startswith("test_"):
                continue
            out.append((set_id, revision, cls))
    assert out, "no schemas registered — the import sweep found nothing"
    return out


def _declares_fields(cls) -> bool:
    """Its own fields, or -- for a payload_union -- every shape's."""
    shapes = getattr(cls, "_union_shapes", None)
    if shapes:
        return all(getattr(shape, "_field_metadata", None) for shape in shapes.values())
    return bool(getattr(cls, "_field_metadata", None))


def test_every_schema_declares_at_least_one_field(registered_schemas):
    undeclared = [
        f"{set_id}#{revision} ({cls.__module__}.{cls.__name__})"
        for set_id, revision, cls in registered_schemas
        if not _declares_fields(cls)
    ]
    assert not undeclared, (
        "these schemas declare no fields, so nothing can enforce, print or "
        "generate from their payload shape:\n  " + "\n  ".join(undeclared)
    )


def test_declared_types_are_recognised(registered_schemas):
    """A field's declared type must be one the enforcement layer understands.

    An unrecognised type name is not inert: ``enforce_declared_fields`` skips
    the check for it, so the field silently loses its type constraint. The
    fallback that produced ``"string"`` for a generic and for ``Any`` is the
    same failure wearing a different hat.
    """
    from tools.graph.schemas.registry import _JSON_TYPE_TO_PY

    known = set(_JSON_TYPE_TO_PY) | {"any"}
    bad = [
        f"{set_id}#{revision} {name}: {spec.get('type')!r}"
        for set_id, revision, cls in registered_schemas
        for name, spec in (getattr(cls, "_field_metadata", None) or {}).items()
        if spec.get("type") not in known
    ]
    assert not bad, "unrecognised declared type(s):\n  " + "\n  ".join(bad)


def test_every_declared_field_has_a_description(registered_schemas):
    """A declared field is a published contract; this is where it says what it means.

    It appears in ``graph set schema``, in the exported JSON schema and in the
    generated TypeScript, and the description is the only thing there telling a
    reader what the field is for. A field name is rarely self-explanatory to
    someone who did not write it.

    Asserted here rather than raised from ``field()`` for the same reason as the
    check above: a throwaway schema in a test publishes no contract, and
    enforcing at construction breaks those without protecting anything shipped.
    """
    undescribed = [
        f"{set_id}#{revision} {name}"
        for set_id, revision, cls in registered_schemas
        for name, spec in (getattr(cls, "_field_metadata", None) or {}).items()
        if not str(spec.get("description") or "").strip()
    ]
    assert not undescribed, (
        "these declared fields state no meaning, so nothing that renders the "
        "schema can explain them:\n  " + "\n  ".join(undescribed)
    )


def test_every_declared_remediation_resolves_to_a_registered_contract(
    registered_schemas,
):
    """Semantic remediation lookup is a CI ratchet, never an import gate."""
    from tools.graph.remediation import validate_registered_ref

    bad: list[str] = []

    def walk_spec(prefix: str, spec: dict) -> None:
        remediation = spec.get("remediation")
        if remediation is not None:
            for error in validate_registered_ref(remediation):
                bad.append(f"{prefix}: {error}")
        element = spec.get("element")
        if isinstance(element, dict):
            for child, child_spec in element.items():
                if isinstance(child_spec, dict):
                    walk_spec(f"{prefix}.{child}", child_spec)

    for set_id, revision, cls in registered_schemas:
        for name, spec in (getattr(cls, "_field_metadata", None) or {}).items():
            walk_spec(f"{set_id}#{revision} {name}", spec)

    assert not bad, "invalid shipped remediation declaration(s):\n  " + "\n  ".join(bad)


def test_every_schema_declares_its_cardinality(registered_schemas):
    """How many rows exist at once is the first thing a schema must answer.

    The access-pattern decorator is that answer, and it is what tells a reader
    -- and codegen -- whether to expect one row, one per entity, or an
    append-only stream. Undeclared, the question was simply never asked, and
    the key strategy that follows from it cannot have been chosen either.

    A typed payload contract that is not a Setting row declares
    ``internal = True`` and stays out of the registry, so it is not asked a
    question it cannot answer.
    """
    undeclared = [
        f"{set_id}#{revision} ({cls.__module__}.{cls.__name__})"
        for set_id, revision, cls in registered_schemas
        if getattr(cls, "_access_pattern", None) is None
    ]
    assert not undeclared, (
        "these schemas declare no cardinality, so nothing states how many "
        "rows they have or what their key means:\n  " + "\n  ".join(undeclared)
    )


def test_internal_schemas_stay_out_of_the_registry(registered_schemas):
    """``internal = True`` means a payload contract, not a stored Setting.

    Anything walking the registry treats what it finds as a Setting -- the
    schema-meta flush writes every registered schema into every org database
    as a row. A payload shape that only borrows the field metadata must not
    be swept up in that.
    """
    leaked = [
        f"{set_id}#{revision} ({cls.__module__}.{cls.__name__})"
        for set_id, revision, cls in registered_schemas
        if getattr(cls, "internal", False)
    ]
    assert not leaked, (
        "these are marked internal but registered as Settings:\n  "
        + "\n  ".join(leaked)
    )


def test_no_schema_leaves_its_entity_unnamed(registered_schemas):
    """``natural`` means "the caller picks", which asserts nothing.

    A per-entity schema whose entity is unnamed has not decided its
    cardinality: the key strategy follows from the entity, and if nobody can
    say what the entity is, nobody chose the key either. Naming it is what
    makes the declaration carry information — and what lets a reader tell
    ``workspace_id`` from ``session_name`` without reading the writers.

    A genuinely caller-chosen key is legitimate, but it has to be stated:
    pass ``key_strategy="natural"`` explicitly and say why in the docstring,
    rather than taking it by default.
    """
    unnamed = [
        f"{set_id}#{revision} ({cls.__module__}.{cls.__name__})"
        for set_id, revision, cls in registered_schemas
        if getattr(cls, "_key_strategy", None) == "natural"
    ]
    assert not unnamed, (
        "these declare a per-entity key without naming the entity:\n  "
        + "\n  ".join(unnamed)
    )


# Schemas whose payload repeats a segment of their own key, grandfathered.
#
# The rule is that the key is returned with the row -- ``read_set_key``
# gives the base row including ``key``, every ``read_set`` member carries
# ``.key`` -- so repeating it in the payload is redundant and can drift: when
# the two disagree, nothing says which wins.
#
# These predate the rule and cannot be fixed by editing a schema. The
# duplicated fields are read at roughly a hundred production sites between
# them (``design_id`` 54, ``participant_id`` 38, ``credential_id`` 13), so
# removing one is a consumer migration, not a declaration change. Each is
# recorded here rather than silently skipped, so the debt is countable and a
# NEW collision still fails.
#
# ``autonomy.network.persona`` was on this list and is not: its duplication
# was removed rather than excused. Its schema claimed ``genesis_id`` was a
# derivation input that a payload read alone must still state -- but no
# consumer read it from the payload, the reader looks the row up BY that
# value, and the writer passed the same variable as key and field in one
# call. Zero rows existed, so removing it cost nothing. A duplicated
# derivation input is worse than a duplicated label, not better: if the two
# ever disagree you derive against the wrong org.
_KEY_DUPLICATION_GRANDFATHERED = {
    # Landed revisions stay registered so their rows upconvert; revision 2 of
    # each dropped the field (2026-09-22).
    #
    # Both reachability sets were once excused here on the grounds that the
    # machine signs the row and so must carry machine_pub in it. That reason
    # was wrong, and the entry outlived a check of it: the signature is
    # computed over the body WITH machine_pub, and the verifier reinserts the
    # field FROM THE ROW KEY before checking, so a revision-1 row and a
    # revision-2 row produce identical signed bytes. A signed field that the
    # verifier already knows is not a reason to store it twice.
    ("autonomy.personal.fleet-reachability", 1, "machine_pub"),
    ("autonomy.org.fleet-reachability", 1, "machine_pub"),
    # Revision 2 dropped persona_pub (2026-10-01, auto-ctunt).
    ("autonomy.org.session-runner", 1, "persona_pub"),
    ("autonomy.machine.serving-connector", 1, "org_uuid"),
    ("dashboard.voice-notes.note", 1, "note_id"),
    ("autonomy.identity.passkey", 1, "credential_id"),
    ("autonomy.network.ledger-projection", 1, "projection"),
    ("autonomy.network.ledger-state", 1, "genesis_id"),
    ("dashboard.harness.usage", 1, "harness"),
    ("dashboard.harness.usage", 1, "identity_id"),
    # auto-elxua: the organization's copy of the row above carries the
    # identical payload, so one parser and one usage view serve both.
    ("autonomy.org.harness-usage", 1, "harness"),
    ("autonomy.org.harness-usage", 1, "identity_id"),
    ("dashboard.plugin-owned-setting", 1, "plugin_id"),
    ("dashboard.plugin-owned-setting", 1, "set_id"),
    ("dashboard.presentation.deck", 1, "design_id"),
    ("dashboard.surface.presence", 1, "surface_id"),
    ("dashboard.surface.presence", 1, "participant_id"),
    # The front page's sets (2026-12-22). They cannot disagree: every read goes
    # through one place that takes the value from the key
    # (summary/runtime.py key_wins, tested). A revision 2 without the field was
    # tried and dropped: a new revision of a key is a second base row, so while
    # two machines run different code an operator's answer written by one could
    # be hidden behind the other's copy.
    ("session.ask", 1, "ask_id"),
    ("session.overview", 1, "rev"),
    ("session.summary.generation", 1, "gen"),
}


def test_no_new_schema_repeats_its_own_key_in_the_payload(registered_schemas):
    """The key comes back with the row; repeating it invites drift.

    Only strategies that name an entity are checked. ``fixed:``, ``uuid_v4``
    and ``natural`` name no segment to collide with.
    """
    import re

    unexpected = []
    for set_id, revision, cls in registered_schemas:
        strategy = getattr(cls, "_key_strategy", None) or ""
        if (not strategy or strategy in ("natural", "uuid_v4", "snowflake_id")
                or strategy.startswith("fixed:")):
            continue
        segments = [seg.strip("[]") for seg in re.split(r"[:/]", strategy)]
        fields = set(getattr(cls, "_field_metadata", None) or {})
        for segment in segments:
            if segment in fields and (set_id, revision, segment) not in _KEY_DUPLICATION_GRANDFATHERED:
                unexpected.append(f"{set_id}#{revision} field {segment!r} repeats its key")
    assert not unexpected, (
        "payload repeats a key segment; the key is already returned with the "
        "row:\n  " + "\n  ".join(unexpected)
    )

# Schemas registered before ``home`` existed, and not yet put through the
# decision.
#
# Which database a Setting lives in is not something to leave to whichever
# org a caller happened to pass: the operator's own store holds their
# identity and their credentials, an organization's store is what federates,
# and a value in the wrong one is either invisible to everyone who needs it
# or visible to everyone who should not have it.
#
# Every entry here is a set_id whose home nobody has stated yet. Deciding one
# is a re-home, not an edit: the declaration has to match where the rows
# actually are, or the assertion in the resolver starts refusing live reads.
# So they are listed rather than skipped -- the debt is countable, it shrinks
# by one line per set_id decided, and a NEW schema still cannot be registered
# without saying.
_HOME_UNDECLARED_GRANDFATHERED = {
    "autonomy.network.ledger-projection",
    "autonomy.network.ledger-state",
    "autonomy.org.peer-subscription",
    "dashboard.feature_flags",
    "dashboard.operator-message-to-coordinator",
    "dashboard.surface.ping",
    "dashboard.worktree.watch",
}


def test_a_new_schema_states_which_database_it_lives_in(registered_schemas):
    """The one thing a Setting cannot be silent about is where it is.

    Not defaulted, because there is no answer that is right often enough to
    be worth guessing: getting it wrong in one direction hides a value from
    everyone who needs it, and in the other direction shows it to everyone
    who should not have it.
    """
    from tools.graph.schemas.registry import declared_home

    undeclared = sorted(
        {
            set_id
            for set_id, _revision, _cls in registered_schemas
            if declared_home(set_id) is None
            and set_id not in _HOME_UNDECLARED_GRANDFATHERED
        }
    )
    assert not undeclared, (
        "these schemas do not say which database they live in; add "
        "``@home(...)`` above the access-pattern decorator:\n  "
        + "\n  ".join(undeclared)
    )


def test_the_grandfathered_list_does_not_outlive_its_entries(registered_schemas):
    """A set_id that HAS been decided must be struck from the list.

    Otherwise the list stops measuring anything: it would keep counting
    settled schemas as debt, and the number would never come down even as
    the work got done.
    """
    from tools.graph.schemas.registry import declared_home

    settled = sorted(
        set_id
        for set_id in _HOME_UNDECLARED_GRANDFATHERED
        if declared_home(set_id) is not None
    )
    assert not settled, (
        "these now declare a home and must be removed from "
        "_HOME_UNDECLARED_GRANDFATHERED:\n  " + "\n  ".join(settled)
    )


def test_every_declared_reference_points_at_a_real_set(registered_schemas):
    """A reference to a set that does not exist can never be satisfied.

    It is indistinguishable at runtime from a row nobody has provisioned yet,
    so it reads as "go and create it" — and creating it is impossible, since
    a write to an unregistered schema is refused. That is a loop with no exit,
    and a typo is all it takes. Caught here, where the answer is knowable.
    """
    from tools.graph.schemas import registry as R

    known = set(R.list_registered_set_ids())
    bad = []
    for set_id, revision, cls in registered_schemas:
        for name, spec in (getattr(cls, "_field_metadata", None) or {}).items():
            for shape in (spec, *(
                    (spec.get("element") or {}).values()
                    if isinstance(spec.get("element"), dict) else ())):
                if not isinstance(shape, dict):
                    continue
                target = shape.get("references")
                if target and target not in known:
                    bad.append(f"{set_id}#{revision} {name} → {target!r}")
    assert not bad, (
        "these fields reference a set_id that is not registered — nothing can "
        "ever satisfy them:\n  " + "\n  ".join(bad)
    )
