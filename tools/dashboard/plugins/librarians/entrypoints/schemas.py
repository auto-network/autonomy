"""The librarians' Settings sets."""
from __future__ import annotations

from tools.graph.schemas.registry import (
    SchemaValidationError, SettingSchema, field, home, keyed_per_entity, publication_band, written_by,
)

SCHEMA_REVISION = 1
SETUP_SET_ID, FINDING_SET_ID, DAY_SET_ID = "librarian.setup", "librarian.finding", "librarian.day"
STATES = ("new", "asked", "right", "wrong")


@publication_band(min="raw", max="raw")
@home("machine")
@keyed_per_entity(key_strategy="engine | librarian")
class LibrarianSetupV1(SettingSchema):
    """How librarians run on this computer. Key ``engine``: the local model.
    Key ``<librarian>``: whether that one runs here. Without a row it doesn't."""

    set_id = SETUP_SET_ID
    schema_revision = SCHEMA_REVISION

    on: bool = field(default=False, description="Whether this librarian runs on this computer")
    endpoint: str = field(default="", description="engine: base address of an OpenAI-compatible server on this computer, ending in /v1")
    model: str = field(default="", description="engine: the model's name there")
    at_once: int = field(default=1, description="engine: how many calls it takes at a time")
    yields_to_dictation: bool = field(default=True, description="engine: whether a run stops while a microphone is open on this computer")

    @classmethod
    def validate(cls, payload: dict) -> None:
        super().validate(payload)
        if not 1 <= int(payload.get("at_once", 1)) <= 32:
            raise SchemaValidationError("at_once is 1 to 32")


@publication_band(min="raw", max="raw")
@home("machine")
@keyed_per_entity(key_strategy="librarian:fingerprint")
@written_by("dashboard")
class LibrarianFindingV1(SettingSchema):
    """One result of a librarian, on the computer whose text it is about. Key:
    ``<librarian>:<fingerprint>``, keyed with a secret of this computer: the
    row never holds what was found when that is a secret itself."""

    set_id = FINDING_SET_ID
    schema_revision = SCHEMA_REVISION

    state: str = field(required=True, enum=list(STATES), description="new; asked = a request stands in Central; right | wrong = the operator's answer")
    first_at: float = field(required=True, description="Epoch seconds when it was found first")
    org: str = field(default="", description="The organization whose text it stands in")
    keep: dict = field(default_factory=dict, description="What the librarian stores of it; never a secret")
    places: list = field(default_factory=list, description="Where it stands: [{session, file, line_at, said_at, …}]")
    request: str = field(default="", description="The request in Central")
    done: dict = field(default_factory=dict, description="What was done after the answer")


@publication_band(min="raw", max="raw")
@home("personal")
@keyed_per_entity(key_strategy="day:machine:librarian")
@written_by("dashboard")
class LibrarianDayV1(SettingSchema):
    """One librarian's day (UTC) on one computer. What it cost is in the token
    ledger, under its use."""

    set_id = DAY_SET_ID
    schema_revision = SCHEMA_REVISION

    runs: int = field(default=0, description="Runs that read something")
    seconds: float = field(default=0.0, description="Their duration together")
    characters: int = field(default=0, description="New text")
    calls: int = field(default=0, description="Calls to a model")
    unread: int = field(default=0, description="Calls without a reply that could be read")
    waited: int = field(default=0, description="Runs that stopped because nobody could read")
    found: int = field(default=0, description="New results")
    right: int = field(default=0, description="Results the operator confirmed that day")
    wrong: int = field(default=0, description="Results the operator called wrong that day")
