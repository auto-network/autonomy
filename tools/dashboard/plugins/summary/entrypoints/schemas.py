"""Setting schemas owned by the ``summary`` plugin.

Designed per How to Write a Setting:

SCOPE — an overview and its renders describe a session, and a session belongs
to an organization, so both history sets are organization-homed: they are
agent-written records of that organization's work, readable by its members,
and the future cross-session rollup reads them where they already are. They
never publish beyond the organization (band raw..raw). The renderer config is
the operator's preference, so it is personal (replicates across the
operator's machines).

CARDINALITY / KEY — one row per overview revision, keyed
``<session>@<machine>:<rev>`` (rev zero-padded, so keys sort); one row per
generation, keyed ``<session>@<machine>:<gen>``. ``read_set(prefix=...)``
returns one session's history. Rows are written once and never rewritten,
except that operator feedback is appended to a generation row.

WRITE RATE — the 2026-09-29 flood (4,925 org writes, 20 minutes down) is why
overview writes are coalesced server-side (at most one revision per
``min_interval_s`` per session) and renders are change-driven: a render
happens only when a revision lands, so the generation rate is bounded by the
revision rate, never by a timer.

No row names a machine-local file: every row carries its content.

WRITERS — the overview, generation and ask sets are @written_by("dashboard"):
a session cannot write them with `graph set` (which would let it forge an
"answered" ask, or rewrite another session's question or section title); the
dashboard writes them in process, from the session's authenticated request.
This is the only protection against a session on the same dashboard (its
generic write would be signed by the dashboard's delegate, i.e. as the
operator). Readers additionally keep only rows signed for this dashboard's
operator, which protects against rows other members' machines wrote
(runtime.own_rows).
"""
from __future__ import annotations

from tools.graph.db import is_org_slug
from tools.graph.schemas.registry import (
    SchemaValidationError,
    SettingSchema,
    field,
    home,
    keyed_per_entity,
    own_computers_only,
    publication_band,
    singleton,
    written_by,
)

OVERVIEW_SET_ID = "session.overview"
GENERATION_SET_ID = "session.summary.generation"
CONFIG_SET_ID = "session.summary.config"
CONFIG_LISTS = ("page_orgs", "unattended_orgs")
CONFIG_KEY = "default"
SCHEMA_REVISION = 1

MODES = ("keyframe", "delta")
REVIEW_ON = ("openrouter", "compare", "plan")
STATUS_MODES = ("off", "manual", "on")
WAITING_MODES = ("off", "shadow")
ATTENTION_MODES = ("off", "shadow")
OUTCOMES = ("ok", "escalated", "drift", "error", "rejected")


@publication_band(min="raw", max="raw")
@home("organization")
@own_computers_only
@keyed_per_entity(key_strategy="subject:rev")
@written_by("dashboard")
class SessionOverviewV1(SettingSchema):
    """One revision of a session's markdown overview — the session's own
    account of its current state, written with ``graph overview``. The
    history of revisions is what lets the renderer apply changes rather
    than rewrite the page."""

    set_id = OVERVIEW_SET_ID
    schema_revision = SCHEMA_REVISION

    session: str = field(required=True, description="tmux name of the session")
    rev: int = field(required=True, description="Revision number, 1-based, per session")
    markdown: str = field(required=True, description="The overview, secrets redacted, ≤ 16 KB")
    sha: str = field(required=True, description="sha256 prefix of the markdown")
    at: str = field(required=True, description="ISO-8601 time the revision was stored")
    coalesced: int = field(default=1, description="How many writes this revision absorbed")


@publication_band(min="raw", max="raw")
@home("organization")
@own_computers_only
@keyed_per_entity(key_strategy="subject:gen")
@written_by("dashboard")
class SummaryGenerationV1(SettingSchema):
    """One render of an overview revision into the summary page: a dataset
    row for evaluating and training renderers (contract summary-render/1,
    tools/summaryview/contract.py). Inputs and outputs are stored inline,
    secrets redacted, so a row replays without any other row."""

    set_id = GENERATION_SET_ID
    schema_revision = SCHEMA_REVISION

    session: str = field(required=True, description="tmux name of the session")
    gen: int = field(required=True, description="Generation number, 1-based, per session")
    at: str = field(required=True, description="ISO-8601 time the generation finished")
    contract: str = field(required=True, description="Renderer contract version")
    mode: str = field(required=True, enum=list(MODES), description="keyframe = full page; delta = operations")
    reason: str = field(default="", description="Why this mode was chosen")
    outcome: str = field(required=True, enum=list(OUTCOMES),
                         description="ok = shown; escalated = delta drifted, a keyframe replaced it; "
                                     "error / rejected = nothing shown from this row")
    error: str = field(default="", description="Failure detail")
    renderer: str = field(default="", description="Renderer id")
    model: str = field(default="", description="Model the provider reports")
    provider: str = field(default="", description="openrouter | openai-compatible | local | …")
    latency_ms: int = field(default=0, description="Renderer wall time")
    usage: dict = field(default_factory=dict, description="input_tokens, output_tokens, cached_tokens")
    cost_usd: float = field(default=0.0, description="Provider-reported cost; left out when it reported none")
    kit_version: str = field(default="", description="Kit (css + script + vocabulary) version")
    primer_version: str = field(default="", description="Primer version")
    overview_rev: int = field(default=0, description="The overview revision rendered")
    base_gen: int = field(default=0, description="Delta: the generation it patched")
    base_rev: int = field(default=0, description="Delta: the overview revision of that generation")
    deltas_since_keyframe: int = field(default=0, description="0 for a keyframe")
    input_hashes: dict = field(default_factory=dict, description="sha256 prefixes of every input")
    inputs: dict = field(default_factory=dict,
                         description="new_markdown, prev_markdown, diff, prev_html (redacted)")
    output: dict = field(default_factory=dict, description="raw (renderer reply, redacted), html (sanitized page)")
    lint: dict = field(default_factory=dict, description="ok, violations, count — the vocabulary lint")
    ops: dict = field(default_factory=dict, description="Delta: applied, failed")
    feedback: list = field(default_factory=list,
                           description="Operator verdicts on this render: {verdict: up|down, note, at, by}")


@publication_band(min="raw", max="raw")
@home("personal")
@singleton(key=CONFIG_KEY)
class SummaryConfigV1(SettingSchema):
    """Which renderer draws each tier, and the keyframe cadence. A renderer
    is an OpenAI-compatible endpoint + model (OpenRouter today, llama-server
    on the Home RTX 5080 later), or ``contract:<url>`` for a renderer that speaks
    the summary-render contract directly."""

    set_id = CONFIG_SET_ID
    schema_revision = SCHEMA_REVISION

    enabled: bool = field(default=False, description="Run the markup renderer (approach A; dropped 2026-12-22, kept for the eval corpus)")
    keyframe_model: str = field(default="anthropic/claude-sonnet-5.6", description="Keyframe (full page) model")
    keyframe_endpoint: str = field(default="https://openrouter.ai/api/v1",
                                   description="OpenAI-compatible base URL; contract:<url> for a renderer speaking summary-render/1; echo for the model-free renderer")
    delta_model: str = field(default="anthropic/claude-haiku-5.5", description="Delta (operations) model")
    delta_endpoint: str = field(default="https://openrouter.ai/api/v1", description="As keyframe_endpoint")
    credential: str = field(default="autonomy:openrouter.api-key",
                            description="Audited-vault key of the endpoint's API key; empty = none")
    keyframe_every: int = field(default=10, description="N: a fresh keyframe at least every N generations")
    min_interval_s: int = field(default=15, description="Overview writes closer together than this coalesce")
    debounce_s: float = field(default=2.0, description="Wait this long after a revision before rendering")
    review_on: str = field(default="openrouter", enum=list(REVIEW_ON),
                           description="Who reviews questions and updates: openrouter; compare = openrouter decides and the "
                                       "Claude plan reviews the same ones beside it, on Activity; plan = the Claude plan, "
                                       "with the fixed checks alone when it cannot, and never openrouter")
    aims: dict = field(default_factory=dict,
                       description="What each organization is for, in the operator's words: {org: {text, said, goal?}}; said = "
                                   "where and when they said it; goal = {text, epic}: what it works towards now, and the "
                                   "task whose children are its parts. Never written by a job")
    status_mode: str = field(default="off", enum=list(STATUS_MODES),
                             description="Project status cards: off; manual = sections are projects, and a status is "
                                         "written only when the operator asks; on = also by itself, within its limits")

    waiting_mode: str = field(default="off", enum=list(WAITING_MODES),
                              description="Reviews of sessions waiting on the operator: off; shadow = recorded and shown "
                                          "on Activity, nobody is messaged")
    attention_mode: str = field(default="off", enum=list(ATTENTION_MODES),
                                description="Reviews of whether what the operator said was dealt with: off; shadow = "
                                            "recorded, nobody is messaged")
    rechecks: bool = field(default=True, description="Ask sessions whether their open questions still need an answer, and remind "
                                                     "those whose cards went quiet (recheck.py); false = no session is messaged")
    document_review: bool = field(default=True, description="Read each document a session writes against the rules for writing and send its "
                                                            "writer the sentences that break one (document_review.py), in unattended_orgs")
    page_orgs: list = field(default_factory=list, description="The only organizations the front page shows and takes questions from, by slug; "
                                                              "empty = every one the operator belongs to, and personal")
    unattended_orgs: list = field(default_factory=list, description="The organizations, by slug, for which the dashboard writes project summaries and the overview and "
                                                                    "reviews sessions and documents by itself, which uses the operator's plan, as far as document_review, status_mode, waiting_mode "
                                                                    "and attention_mode say; empty = none. Reminders to sessions (rechecks) are not among them")

    @classmethod
    def validate(cls, payload: dict) -> None:
        super().validate(payload)
        if not 1 <= int(payload.get("keyframe_every", 10)) <= 100:
            raise SchemaValidationError("keyframe_every must be 1-100")
        for name in CONFIG_LISTS:
            orgs = payload.get(name, [])
            if not isinstance(orgs, list) or not all(isinstance(o, str) and is_org_slug(o) and o != "machine" for o in orgs):
                raise SchemaValidationError(f"{name} is a list of organization slugs")
        if not 0 <= int(payload.get("min_interval_s", 15)) <= 3600:
            raise SchemaValidationError("min_interval_s must be 0-3600")


ASK_SET_ID = "session.ask"
ASK_STATES = ("review", "returned", "shown", "answered", "withdrawn", "decided")


@publication_band(min="raw", max="raw")
@home("organization")
@own_computers_only
@keyed_per_entity(key_strategy="subject:ask_id")
@written_by("dashboard")
class SessionAskV1(SettingSchema):
    """One question a session asks the operator, from `graph ask` to its
    answer. Never deleted: every state change is kept in ``history``, so an
    ask cannot be lost between the session, the librarian's review and the
    summary page. Key: ``<session>@<machine>:<ask_id>``."""

    set_id = ASK_SET_ID
    schema_revision = SCHEMA_REVISION

    session: str = field(required=True, description="tmux name of the asking session")
    session_ref: str = field(required=True, description="name@machine, where answers are delivered")
    session_label: str = field(default="", description="The session's working title when it asked")
    ask_id: str = field(required=True, description="Stable id the session chose (or derived)")
    state: str = field(required=True, enum=list(ASK_STATES),
                       description="review → shown → answered; returned = sent back for another try")
    ask: str = field(required=True, description="The question as shown")
    why: str = field(default="", description="What it unblocks")
    default: str = field(default="", description="Option id the session will act on if not answered")
    options: list = field(default_factory=list, description="[{id, label, text?}]")
    peek: dict = field(default_factory=dict, description="{label, block} — opens the full screen at a block")
    detail: list = field(default_factory=list, description="Detail blocks: text | quotes | facts (slice 1)")
    submitted: dict = field(default_factory=dict, description="The ask exactly as the session last sent it")
    returns: int = field(default=0, description="How many times the librarian sent it back")
    review: dict = field(default_factory=dict, description="{by, at, verdict, notes, edited, named_difference, readings_differed}; the last = called unnecessary, sent "
                                                            "again with --changes and shown")
    answer: dict = field(default_factory=dict,
                         description="{option, text, at, by, delivery: pending|delivered|waiting, "
                                     "delivered_at, attempts, to, late}; late: withdrawn | reworded, what the session was "
                                     "doing to the question as they answered; old = that was found out hours later; "
                                     "worth: {at, why} the newest report that is for them; back: {of, at, why} the dismissal "
                                     "it ended, once; opens: links and designs its reports brought; instead_of: {label, option, begun} the "
                                     "earlier answer its session had already got, when they edited it")
    history: list = field(default_factory=list, description="[{at, state, note}]")
    section: str = field(default="", description="Plain two- or three-word name of the page section it belongs to")
    holds_up: str = field(default="", description="What stands still until this is answered, in one sentence; puts it first")
    needed_by: str = field(default="", description="ISO-8601 (UTC), when the answer is needed at the latest; empty = any time")
    link: dict = field(default_factory=dict, description="{label, href}: something to open before answering; "
                                                         "a dashboard path or https")
    design: str = field(default="", description="The design or deck it is about, as the session named it: an id or path")
    preview: dict = field(default_factory=dict,
                          description="That design as the dashboard knows it: {id, kind, title, machine, revision, "
                                      "picture, since} (previews.py)")
    open_question: bool = field(default=False, description="No options: answered only in the operator's own words")
    look_first: bool = field(default=False, description="First tap opens the full screen; the second answers")
    was_shown: dict = field(default_factory=dict,
                            description="The card as the operator last saw it, while its session puts it differently: the question's own "
                                        "fields; replaced = the new words are shown now")
    better: dict = field(default_factory=dict, description="They asked for better choices: {met: ids of the requests this version answers, "
                                                            "rounds, at: when it was asked again} (better.py)")
    dismissed: bool = field(default=False, description="The operator dismissed the card")
    dismissed_at: str = field(default="", description="ISO-8601, when it was dismissed")
    reverted: list = field(default_factory=list,
                           description="Answers the operator took back: [{option, label, at, reverted_at}]")
    successor: str = field(default="", description="Before session.successor: the session named to carry on")
    worth_returned: bool = field(default=False, description="The librarian called it unnecessary; sent again, it must name what the answer changes")
    decided: dict = field(default_factory=dict,
                          description="Not put to the operator: {option, label, at, by, reason}; option empty = nothing was set")
    adopted_by: str = field(default="", description="Session that took the ask over")
    recheck: dict = field(default_factory=dict,
                          description="Whether its session still stands by it (recheck.py): {since, asked_at, why, delivered_at, waited, kept_at, "
                                      "waits_for, keeps, new_at, state: silent|ended|kept, log}; none = asked before rechecks existed")
    owner: str = field(default="", description="Tag of the machine that writes this row, when it is no longer the key's")
    created_at: str = field(required=True, description="ISO-8601")
    updated_at: str = field(required=True, description="ISO-8601")


SEEN_SET_ID = "session.ask.seen"


@publication_band(min="raw", max="raw")
@home("personal")
@keyed_per_entity(key_strategy="subject:ask")
@written_by("dashboard")
class AskSeenV1(SettingSchema):
    """When the operator last saw one card of their summary page: a card that
    changed after this shows as new. The operator's own, so personal: it
    follows them between machines, and no member of the organization reads it.
    One row per card, keyed as the ask (``<session>@<machine>:<ask_id>``);
    removed once the card has left the page. Write rate: held in memory and
    written together, at most one write per card per pass of the asks loop."""

    set_id = SEEN_SET_ID
    schema_revision = SCHEMA_REVISION

    at: str = field(required=True, description="ISO-8601 (UTC, seconds): the card's newest change the operator saw; for "
                                               "looked:<card>, when it last lay on top before them, which the order of the cards goes by; for "
                                               "away:asked:<request>, when it was dismissed and its state then, <time>/<state>; for any away: mark that was undone, "
                                               "<time>/open/<what counts instead, mostly nothing> (seen.py)")


PROJECT_SET_ID = "summary.project"
OVERVIEW_ORG_SET_ID = "summary.overview"
OVERVIEW_KEY = "overview"


class _StatusRecord(SettingSchema):
    """What the status librarian writes about one thing, and the run record
    its limits count."""

    name: str = field(required=True, description="Plain name, shown as the section")
    members: list = field(default_factory=list, description="[{session: name@machine_pub, first_seen, last_seen}]")
    board_groups: list = field(default_factory=list, description="Session Board groups it was seeded from")
    created_at: float = field(default=0.0, description="Epoch seconds")
    last_active: float = field(default=0.0, description="Epoch seconds: membership last changed or refreshed")
    status: dict = field(default_factory=dict,
                         description="{where, where_refs, changed, next, risks}; each line {text, refs: [{label, href}]}")
    status_at: str = field(default="", description="ISO-8601, when the status was written")
    status_run: dict = field(default_factory=dict,
                             description="The newest job: {id, started_at, running_at, state: open|done|failed, posts, dropped}. "
                                         "Only the session named by id may write the status")
    runs: list = field(default_factory=list, description="Ledger the limits count: [{at, fingerprint, outcome, reason}]")
    failures: int = field(default=0, description="Failed runs in a row; three stop the job")
    stopped: dict = field(default_factory=dict, description="{at, reason} while the job is stopped for this project")
    fingerprint: str = field(default="", description="The inputs the current status was written from")
    fingerprint_pending: str = field(default="", description="The inputs of the run under way")
    last_commit: str = field(default="", description="The project's newest landed commit a run was given; kept so that "
                                                      "a commit growing old is not taken for a change")
    limit_reported: str = field(default="", description="UTC day a tripped limit was last put on Activity")
    into: str = field(default="", description="Another project's slug this one was put into: it has no section and no status of its own")


@publication_band(min="raw", max="raw")
@home("organization")
@own_computers_only
@keyed_per_entity(key_strategy="slug")
@written_by("dashboard")
class SummaryProjectV1(_StatusRecord):
    """One project of the organization, as the front page shows it: which
    sessions work on it, its status card, and the run record the status
    librarian's limits count. Seeded from the Session Board's groups, and kept
    when the board forgets an ended session. Key: the project's slug.

    Write rate: membership at most hourly; the status job at most 8 runs a day
    per project, a few writes each. One machine writes (projects.StatusService)."""

    set_id = PROJECT_SET_ID
    schema_revision = SCHEMA_REVISION


@publication_band(min="raw", max="raw")
@home("organization")
@own_computers_only
@singleton(key=OVERVIEW_KEY)
@written_by("dashboard")
class SummaryOverviewV1(_StatusRecord):
    """What has been happening across one organization: the summary of its
    projects' statuses, landed work and answered questions. One row. Its
    ``status`` holds {where, where_refs, now, waiting, done, next}, each line
    {text, topic, refs, at?, ask?}; ``members`` stays empty."""

    set_id = OVERVIEW_ORG_SET_ID
    schema_revision = SCHEMA_REVISION


AREAS_SET_ID = "summary.areas"
AREAS_KEY = "areas"


@publication_band(min="raw", max="raw")
@home("organization")
@own_computers_only
@singleton(key=AREAS_KEY)
@written_by("dashboard")
class SummaryAreasV1(SettingSchema):
    """The areas of what the organization works towards, as the first card of
    its page: where each stands and which session directs it. One session keeps
    them (`graph overview areas FILE`); checked by areas.py. One row, written
    whole; an empty list takes them off the page.

    Write rate: a few times a day, by one session."""

    set_id = AREAS_SET_ID
    schema_revision = SCHEMA_REVISION

    title: str = field(default="", description="The card's headline; {days} counts to day")
    under: str = field(default="", description="One line under it")
    day: str = field(default="", description="ISO date the goal is for")
    areas: list = field(default_factory=list, description="[{name, stands, state: threat|you|way|rest, session, ask?, runs, built, missing, questions}]")
    at: str = field(default="", description="ISO-8601, when it was written")
    by: str = field(default="", description="name@machine of the session that wrote it")


AUTO_SET_ID = "summary.auto"
AUTO_KEY = "auto"


@publication_band(min="raw", max="raw")
@home("personal")
@singleton(key=AUTO_KEY)
class SummaryAutoV1(SettingSchema):
    """Which session is Auto on the operator's front page, and the switch for
    it (auto.py). Theirs, so personal: it holds on all their computers, and
    only they write it."""

    set_id = AUTO_SET_ID
    schema_revision = SCHEMA_REVISION

    on: bool = field(default=False, description="Whether Auto is on the front page")
    session: str = field(default="", description="name@machine of the session")
    org: str = field(default="", description="The organization it runs in")
    design: str = field(default="", description="The stable id of its one design, whose newest version is its surface")
    opens: bool = field(default=False, description="Whether the front page opens on it, instead of keeping it behind its face")


LOOK_SET_ID = "summary.look"
LOOK_KEY = "look"
VOICES = ("warm", "clear", "lively")
DIALS = ("light", "warmth", "weight")          # numbers from 0 to 1; add a name here to add a slider


@publication_band(min="raw", max="raw")
@home("personal")
@singleton(key=LOOK_KEY)
@written_by("dashboard")
class SummaryLookV1(SettingSchema):
    """How the operator likes their front page to look: the voice of its
    headlines and a few dials. Theirs, so personal: it follows them between
    devices. One row, with the last few looks so that a change, above all one a
    session made for them, can be taken back."""

    set_id = LOOK_SET_ID
    schema_revision = SCHEMA_REVISION

    voice: str = field(default="", enum=["", *VOICES], description="Typeface of the headlines; empty = the page's own")
    dials: dict = field(default_factory=dict, description="{light | warmth | weight: 0..1}; a missing one = the page's own")
    by: str = field(default="", description="Who made the last change: empty = the operator, else name@machine")
    at: str = field(default="", description="ISO-8601, the last change")
    before: list = field(default_factory=list, description="Earlier looks, newest last: [{voice, dials, by, at}]")

    @classmethod
    def validate(cls, payload: dict) -> None:
        super().validate(payload)
        for name, v in (payload.get("dials") or {}).items():
            if name not in DIALS or isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1:
                raise SchemaValidationError(f"dials: {name!r} must be one of {', '.join(DIALS)}, from 0 to 1")


SPEECH_SET_ID = "document.speech"
SPEECH_KEY = "speech"


@publication_band(min="raw", max="raw")
@home("personal")
@singleton(key=SPEECH_KEY)
@written_by("dashboard")
class DocumentSpeechV1(SettingSchema):
    """Whether the answers they get while talking about a document are read
    aloud. Theirs, so personal: one switch for every device. Without a row
    they are not: it is off until it is switched on. The last switch counts."""

    set_id = SPEECH_SET_ID
    schema_revision = SCHEMA_REVISION

    aloud: bool = field(required=True, description="true = read aloud; false = the words are only shown")
    at: str = field(required=True, description="ISO-8601, when it was switched")


MESSAGE_SET_ID = "session.message"


@publication_band(min="raw", max="raw")
@home("organization")
@own_computers_only
@keyed_per_entity(key_strategy="subject:message")
@written_by("dashboard")
class SessionMessageV1(SettingSchema):
    """One message the operator wrote to a session from their front page, and
    what it replied. In the session's organization, as its questions are. Key:
    ``<session>@<machine it was written on>:<id>``; that machine retries it."""

    set_id = MESSAGE_SET_ID
    schema_revision = SCHEMA_REVISION

    to: str = field(required=True, description="name@machine of the session it is for; its successor's after a handover")
    text: str = field(required=True, description="What the operator wrote, whole; empty when they sent only files")
    files: list = field(default_factory=list, description="Photos and files added to it: [{name, path, rel_path, mime, session}]; "
                                                          "session = name@machine whose run directory holds the file")
    place: dict = field(default_factory=dict,
                        description="Where it was written: {kind: card | line | section, ref: ask key or section id, about}, "
                                    "with inside where they saw it stand when they sent it; "
                                    "on a card with a page: page {n: the change that stood there, place?: the line they mean, words?: what it said}; "
                                    "on a card with taken_back: the time of the answer these words were, and withdrawn; or "
                                    "{kind: better, ref: ask key, about, wrote} (better.py), or "
                                    "{kind: line, ref, about, line: request id, of: the session it was with, if that has ended}, "
                                    "{kind: check | closed, ref: request id, about, of, back} (lines.py), or "
                                    "{kind: page_back, ref: ask key, about, n: the change they put back} (page_words.py), or "
                                    "{kind: told, ref: here where its session runs, about: marks of what it tells} (told.py), or "
                                    "{kind: passage, ref: note id, title, about, start, end, version, source, prefix, suffix, paragraph, whole, follows, "
                                    "waiting, part, decided: {state: kept | put_back, comment}} (documents.py); "
                                    "everything: true, with an empty passage, when it is about the whole document; aloud: true when the answer is read to them")
    showing: dict = field(default_factory=dict,
                          description="The question on the card when they began to write: {ask: its key, revision: when it was last "
                                      "worded}, so that an answer that crosses a new question belongs to what they saw")
    by: str = field(default="", description="The operator's identity")
    at: str = field(required=True, description="ISO-8601, when it was written")
    delivery: str = field(default="pending", enum=["pending", "delivered", "waiting"],
                          description="waiting = the session was not running; retried every minute")
    delivered_at: str = field(default="", description="ISO-8601")
    attempts: int = field(default=0, description="Delivery attempts")
    last_attempt_at: str = field(default="", description="ISO-8601")
    reminded_at: str = field(default="", description="ISO-8601, when its session was reminded of it (better.py)")
    comment: dict = field(default_factory=dict,
                          description="Set when it was written to nobody in particular (comments.py): {until, offered: [{ref, at, sent}], "
                                      "idle_at, taken: {ref, at}, handed_at, cancelled_at}. ``to`` is then who gets it when nobody takes it")


ANSWER_SET_ID = "session.ask.answer"


@publication_band(min="raw", max="raw")
@home("organization")
@own_computers_only
@keyed_per_entity(key_strategy="subject:ask_id")
@written_by("dashboard")
class AskAnswerV1(SettingSchema):
    """What the operator did with one card: their answer, that they took it
    back, that they put the card away. Keyed as the ask. Written only where
    they act, so it never shares a writer with the session's machine, which
    owns the ask's own row (answers.py)."""

    set_id = ANSWER_SET_ID
    schema_revision = SCHEMA_REVISION

    option: str = field(default="", description="Id of the option, or own-words, or dismissed")
    dismissal: bool = field(default=False, description="They dismissed the open question: it isn't needed any more. Written only by the "
                                                       "dismissal, because a session chooses the ids of its options")
    label: str = field(default="", description="What the card quotes")
    text: str = field(default="", description="The whole answer the session receives")
    files: list = field(default_factory=list, description="Photos and files added to it: [{name, path, rel_path, mime, session}]; "
                                                          "session = name@machine whose run directory holds the file")
    page: dict = field(default_factory=dict, description="They said yes to the page on the card: {n, revision, words: {place: its words}} as it stood "
                                                         "on theirs (page_words.py)")
    asked: str = field(default="", description="The question as it read when they answered")
    at: str = field(default="", description="ISO-8601; names this answer, and always moves forward on one card")
    by: str = field(default="", description="The operator's identity")
    replaces: str = field(default="", description="They edited their answer: the `at` of the one this stands instead of")
    taken_back_at: str = field(default="", description="ISO-8601; the answer no longer stands")
    dismissed_at: str = field(default="", description="ISO-8601; the card is put away until a newer answer")
    good_at: str = field(default="", description="ISO-8601; the open question is good for now: hidden until it needs them (good.py); empty = it stands there")
    good_face: str = field(default="", description="Digest of the question and its choices as they were then: another one shows")
    good_said: str = field(default="", description="ISO-8601 of the newest reply they had seen on it then")
    good_held: bool = field(default=False, description="Work stood still on it already then")
    remark: bool = field(default=False, description="Taken back, and the words went to the session as a message on the card, which says so")
    remark_from: str = field(default="", description="Tag of the machine they were at then: it writes that message, now or on its next look")
    past: list = field(default_factory=list, description="Their earlier answers on this card, for its conversation: [{option, label, at, how: back | changed | '', "
                                                         "text?, files?, remark?}], oldest first")
    did: list = field(default_factory=list, description="What they did to this card in the last two days, each under the number their page gave it: "
                                                        "[{n, what: answered | reverted | dismissed | put_back | good | not_good, of: digest of the answer, at}]; the same number again changes nothing")


MESSAGE_REPLY_SET_ID = "session.message.reply"


@publication_band(min="raw", max="raw")
@home("organization")
@own_computers_only
@keyed_per_entity(key_strategy="subject:message")
@written_by("dashboard")
class SessionMessageReplyV1(SettingSchema):
    """The session's side of one message from the operator, keyed as the
    message and written only by the session's machine; the message's own row is
    written only where the operator wrote it."""

    set_id = MESSAGE_REPLY_SET_ID
    schema_revision = SCHEMA_REVISION

    replies: list = field(default_factory=list, description="The last nine: [{text, at}]; about a passage also {sub, wording, over}; "
                                                           "to a check {found: still | changed | over} (lines.py)")
    returned: bool = field(default=False, description="A reply came back once for its words; the next shows")
    to: str = field(default="", description="Before session.successor: name@machine of the successor")


REQUEST_SET_ID = "session.request"


@publication_band(min="raw", max="raw")
@home("organization")
@own_computers_only
@keyed_per_entity(key_strategy="subject:request")
@written_by("dashboard")
class SessionRequestV1(SettingSchema):
    """One thing the operator asked for, as the session that heard it named it
    (asked.py). Where it stands is worked out when read and is not stored.
    Key: ``<session>@<its machine>:<id>``; only that session, or the one that
    carries on its work, changes it."""

    set_id = REQUEST_SET_ID
    schema_revision = SCHEMA_REVISION

    session_ref: str = field(required=True, description="name@machine of the session that does it")
    named_by: str = field(default="", description="name@machine of the session that named it, where that is another one")
    begun: str = field(default="", description="ISO-8601, when its session said it had begun; for one without a task")
    line: str = field(required=True, description="A short version of the operator's words")
    words: str = field(required=True, description="The operator's own sentence")
    message: str = field(default="", description="Id of the front page message it came from, if any")
    bead: str = field(default="", description="The task that does it")
    commits: list = field(default_factory=list, description="[{id, patch}]: the commits that do it; patch = git patch-id --stable, "
                                                            "which landing does not change")
    waits_for: str = field(default="", description="What comes first, in words")
    waits_now: bool = field(default=False, description="waits_for was said after the newest commit, so it is true of what is built too")
    declined: str = field(default="", description="Why it will not be done")
    over: bool = field(default=False, description="declined because the operator doesn't need it any more; it stays closed")
    result: str = field(default="", description="What they got, for a request that needed no code and no task; done with it")
    at: str = field(required=True, description="ISO-8601, when the session named it")
    said_at: str = field(default="", description="ISO-8601, when the operator said it, where that is known and earlier")
    same_as: str = field(default="", description="Id of the request this repeats; it is not shown on its own")
    updated_at: str = field(required=True, description="ISO-8601, the session's last word on it")


SUCCESSOR_SET_ID = "session.successor"


@publication_band(min="raw", max="raw")
@home("organization")
@own_computers_only
@keyed_per_entity(key_strategy="subject")
@written_by("dashboard")
class SessionSuccessorV1(SettingSchema):
    """Who carries on a session's work. Key: ``<session>@<machine>``, the
    session that was succeeded; written only by its machine, on a handover and
    when the successor takes over (successor.py)."""

    set_id = SUCCESSOR_SET_ID
    schema_revision = SCHEMA_REVISION

    ref: str = field(required=True, description="name@machine of the session that was succeeded")
    to: str = field(required=True, description="The successor: its name when named, name@machine once it has taken over")
    tag: str = field(default="", description="Tag of the successor's machine, which writes the cards from then on")
    named_at: str = field(default="", description="ISO-8601, when the old session named it")
    taken_at: str = field(default="", description="ISO-8601, when the successor last took over; empty = not yet")
    by_name: bool = field(default=False, description="The old session itself had named this successor; false = it took over from one that had ended")


WAITING_SET_ID = "summary.waiting-review"
WAITING_STATES = ("starting", "open", "done", "failed")


@publication_band(min="raw", max="raw")
@home("organization")
@own_computers_only
@keyed_per_entity(key_strategy="started_at")
@written_by("dashboard")
class WaitingReviewV1(SettingSchema):
    """One review of the organization's waiting sessions: which were looked
    at, what the reader said, and what sending would have done. Shadow only:
    nothing is sent. Key: the UTC start time, YYYYMMDD-HHMMSS.

    Write rate: two runs a day, a few writes each. One machine writes
    (waiting.WaitingService)."""

    set_id = WAITING_SET_ID
    schema_revision = SCHEMA_REVISION

    state: str = field(required=True, enum=list(WAITING_STATES), description="starting → open → done | failed")
    running_at: float = field(default=0.0, description="Epoch seconds: the job left the queue")
    finished_at: float = field(default=0.0, description="Epoch seconds")
    run_id: str = field(default="", description="The job; only the session named by it may write verdicts")
    posts: int = field(default=0, description="How many times the job sent its verdicts")
    reason: str = field(default="", description="Why it failed")
    code: str = field(default="", description="Hash of waiting.py that ran it; a change to the file lifts a stop")
    stopped: bool = field(default=False, description="This failure was the third in a row: nothing starts after it")
    cleared: bool = field(default=False, description="The operator reset it after this failure")
    sessions: list = field(default_factory=list,
                           description="[{session_ref, ask_key, question, fingerprint, context_tokens, pack_chars, "
                                       "verdict, why, evidence, message, unblocks, risk, question, value, "
                                       "would: send|hold|silent|rejected, would_why}]")


ATTENTION_SET_ID = "summary.attention"


@publication_band(min="raw", max="raw")
@home("organization")
@own_computers_only
@keyed_per_entity(key_strategy="subject")
@written_by("dashboard")
class AttentionRecordV1(SettingSchema):
    """What the attention review knows about one session: up to where the
    operator's messages were looked at, what was still open, and the flags it
    would have raised. Shadow only: nothing is sent.

    In the session's organization, because it quotes what was said there, as
    the operator's messages to it are (SessionMessageV1). Key:
    ``<session>@<machine>``.

    Write rate: a handful of writes a run, at most 40 runs a day in an
    organization. One machine writes (attention_review.AttentionService)."""

    set_id = ATTENTION_SET_ID
    schema_revision = SCHEMA_REVISION

    session_ref: str = field(required=True, description="name@machine")
    reviewed_to: float = field(default=0.0, description="Epoch seconds: the operator's messages up to here were looked at")
    source: str = field(default="", description="Its transcript's id, to find it by once it has ended")
    left: str = field(default="", description="The handover already looked at: its successor's name@machine, or \"ended\"")
    whole_to: float = field(default=0.0, description="Epoch seconds: how far a handover's look at the whole session has come, "
                                                     "while it takes several runs")
    open: list = field(default_factory=list,
                       description="Not finished at the last look: [{id, turn, at, what, kind, state, evidence, quote, since, "
                                   "looked_at, looks}]; state not_judged holds a message no look has judged, whole")
    flags: list = field(default_factory=list,
                        description="[{id, at, turn, quote, why, reminder, permission, verdict}]; verdict is the judge's")
    runs: list = field(default_factory=list,
                       description="Newest last: [{id, kind, state: starting|open|done|failed, started_at, running_at, "
                                   "finished_at, run_id, to, messages, bytes, more, posts, items, states, flags, dropped, "
                                   "skipped, let_go, reason, code, cleared, left, unread, result}]. Only the session named by "
                                   "run_id may write its result, "
                                   "which stays here until the run is settled")


SAY_SET_ID = "session.say"


@publication_band(min="raw", max="raw")
@home("organization")
@keyed_per_entity(key_strategy="subject")
@own_computers_only
@written_by("dashboard")
class SessionSayV1(SettingSchema):
    """What one session said to the operator on their front page (say.py): its
    last 50 lines. Key: ``<session>@<machine>``; written only by that machine,
    on ``graph say``. The operator's side is ``session.message``."""

    set_id = SAY_SET_ID
    schema_revision = SCHEMA_REVISION

    ref: str = field(required=True, description="name@machine of the session")
    lines: list = field(default_factory=list, description="[{n, id, text, more, at, on, read_on?}], oldest first; n counts up by one; on = overview, or the key of a card; "
                                                           "read_on = there is a long text, in session.say.read")
    n: int = field(default=0, description="How many lines it has said: the number of the newest")
    returned: str = field(default="", description="Where a line came back once for its words; the next shows as it is")


SAY_READ_SET_ID = "session.say.read"


@publication_band(min="raw", max="raw")
@home("organization")
@keyed_per_entity(key_strategy="subject:line")
@own_computers_only
@written_by("dashboard")
class SessionSayReadV1(SettingSchema):
    """The long text behind one line, opened with "Read on". Key:
    ``<session>@<machine>:<line id>``; written once, with its line."""

    set_id = SAY_READ_SET_ID
    schema_revision = SCHEMA_REVISION

    text: str = field(required=True, description="Markdown, up to 20,000 characters")
    at: str = field(required=True, description="ISO-8601")


PAGE_SET_ID = "session.ask.page"


@publication_band(min="raw", max="raw")
@home("organization")
@keyed_per_entity(key_strategy="subject:ask_id")
@own_computers_only
@written_by("dashboard")
class AskPageV1(SettingSchema):
    """The page on a card whose words change while they talk about it
    (page_words.py): one version of a design, the words by their places as it
    began, and what its session changed. Key: the ask's, ``<session>@<machine>:<ask_id>``;
    written only by that machine, on ``graph ask page`` and ``graph ask words``."""

    set_id = PAGE_SET_ID
    schema_revision = SCHEMA_REVISION

    session_ref: str = field(required=True, description="name@machine of the session whose card it is")
    design: str = field(required=True, description="The design's id")
    machine: str = field(required=True, description="Label of the machine that has it")
    revision: str = field(required=True, description="The version that is shown: its page never changes")
    title: str = field(default="", description="The design's title")
    state: str = field(default="", description="The named state of its fixture it began with; empty = the fixture itself")
    begin: dict = field(required=True, description="{place: words} as it began: Before. Up to 40 places of 600 characters")
    settled: dict = field(default_factory=dict, description="{place: words} of the changes that are too old to be kept one by one")
    changes: list = field(default_factory=list, description="[{n, at, words: {place: [before, after]}}], oldest first, the last 60")
    n: int = field(default=0, description="Number of the newest change; goes on when another page takes the place of this one")
    since: int = field(default=0, description="The number before this page's first change")
    at: str = field(required=True, description="ISO-8601, when it was handed over")


PAGE_BACK_SET_ID = "session.ask.page.back"


@publication_band(min="raw", max="raw")
@home("organization")
@keyed_per_entity(key_strategy="subject:ask_id")
@own_computers_only
@written_by("dashboard")
class AskPageBackV1(SettingSchema):
    """Which changes of a card's page the operator put back. Key: the ask's.
    Written on the machine where they tap, so it needs neither the session nor
    its machine."""

    set_id = PAGE_BACK_SET_ID
    schema_revision = SCHEMA_REVISION

    put_back: list = field(default_factory=list, description="[{n, at}]: numbers of changes that session.ask.page still has")


WRITER_SET_ID = "document.writer"


@publication_band(min="raw", max="raw")
@home("organization")
@keyed_per_entity(key_strategy="persona:note")
@own_computers_only
@written_by("dashboard")
class DocumentWriterV1(SettingSchema):
    """The session that answers one person when they talk about a document from
    their front page. Key: ``<persona>:<note id>``, that person's persona in
    the organization. A session of theirs says so itself, with ``graph document
    take``; the last to do so answers them (documents.py)."""

    set_id = WRITER_SET_ID
    schema_revision = SCHEMA_REVISION

    session: str = field(required=True, description="name@machine; a handover is followed from session.successor")
    at: str = field(required=True, description="ISO-8601, when it took the document")


REVIEW_SET_ID = "document.review"


@publication_band(min="raw", max="raw")
@home("organization")
@keyed_per_entity(key_strategy="note")
@own_computers_only
@written_by("dashboard")
class DocumentReviewV1(SettingSchema):
    """What the review of a document found (document_review.py). Key: the note id."""

    set_id = REVIEW_SET_ID
    schema_revision = SCHEMA_REVISION

    text: str = field(required=True, description="sha256 prefix of the text that was read last")
    state: str = field(required=True, enum=["read", "failed"], description="failed = no reply that can be read; it is tried again")
    at: float = field(required=True, description="Epoch seconds of that reading")
    failures: int = field(default=0, description="Readings of this text that failed")
    lists: list = field(default_factory=list, description="Epoch seconds of the lists sent to the writer in the last day")
    on_card: list = field(default_factory=list, description="[{text, at, why}]: texts that stood on an open card while their writer was not "
                                                            "told of the findings; why = rests | ended")
    findings: list = field(default_factory=list, description="[{n, quote, rule, instead, unsure, told, stays, by}]: instead empty = delete the sentence, "
                                                             "or with unsure = no proposal, because it could change a fact; "
                                                             "told = the writer has it; stays = why the session *by* leaves the sentence")
    fine: list = field(default_factory=list, description="Sentences that were named and that a second look found fine; nobody is told of them, "
                                                         "and they are not named again")
    pace: dict = field(default_factory=dict, description="{units, looks, feedback, followed}: when it is read again (plugins/librarians/pace.py); "
                                                         "units = a short hash of each sentence that was read")


ANSWERING_SET_ID = "session.answering"


@publication_band(min="raw", max="raw")
@home("organization")
@keyed_per_entity(key_strategy="persona")
@own_computers_only
@written_by("dashboard")
class SessionAnsweringV1(SettingSchema):
    """Which session answers one person who writes to the organization from their
    front page. Key: that person's persona in the organization; written only by
    their own answer to a card, and naming only a session of theirs.
    Another member's row is not read here: rows count only when signed for this
    dashboard's operator."""

    set_id = ANSWERING_SET_ID
    schema_revision = SCHEMA_REVISION

    session: str = field(required=True, description="name@machine of the session; empty = nobody, and the box is not shown")
    at: str = field(required=True, description="ISO-8601")
    by: str = field(default="", description="The session that asked for it on a card they answered (answering.py)")
    before: str = field(default="", description="Who answered before, restored when they take the answer back")
