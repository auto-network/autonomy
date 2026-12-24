"""Settings schemas behind the Session Board (/sessions/board).

Two sets, both homed in the operator's ``personal`` store so that fleet sync
replicates them and every desktop shows the same board:

``dashboard.session.group`` — a session group, one member per slug. A group
is sessions working one effort right now: its title is the board column's
title, ``members`` is who sits in that column. Agents write their own
membership from ``graph group``; the operator writes it by dragging a card.
Both arrive through server routes that act on the caller's behalf in the
personal store (an org-bound agent token cannot select ``personal`` itself).

``dashboard.session.board.layout`` — the operator's arrangement of the
board: presentation, column order, column widths, card heights. One member
per operator; the dashboard is single-operator today, so the key is
``default``.

Durable operator state lives here and nowhere else. ``dashboard.db`` and
browser storage never hold a copy of these records (see the workspace primer
block ``settings-first``).
"""
from __future__ import annotations

import logging
import re
import time

from tools.graph import settings_ops
from tools.graph.schemas.registry import (
    SettingSchema,
    field,
    home,
    keyed_per_entity,
    publication_band,
    singleton,
)

MODEL_SWITCH_SET_ID = "dashboard.session.model-switch"
GROUP_SET_ID = "dashboard.session.group"
LAYOUT_SET_ID = "dashboard.session.board.layout"
SCHEMA_REVISION = 1
STORE = "personal"
LAYOUT_KEY = "default"
_STATE = "raw"

logger = logging.getLogger(__name__)

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")

SYNOPSIS = {
    MODEL_SWITCH_SET_ID: (
        "What the model badge offers, and exactly what it types. One member per "
        "switchable model: the harness it belongs to, the label shown, the "
        "argument passed to that harness's switch command, and the key that "
        "answers a confirmation if one appears. The arguments a harness's "
        "in-session command accepts are NOT the dispatcher's model aliases, so "
        "they live here where they can be corrected without a code change."
    ),
    GROUP_SET_ID: (
        "Session groups — the columns of the Session Board. One member per "
        "group slug: title, colour, purpose, rationale, and the sessions that "
        "belong to it (one group per live session). Written by agents through "
        "`graph group` and by the operator by dragging cards; the dashboard "
        "server writes on their behalf into the personal store so the record "
        "replicates across the fleet."
    ),
    LAYOUT_SET_ID: (
        "The operator's arrangement of the Session Board: card presentation, "
        "column order, column widths and card heights. One member per operator "
        "(key `default`), replicated by fleet sync so every desktop shows the "
        "same board."
    ),
}


@publication_band(min="raw", max="canonical")
@home(STORE)
@keyed_per_entity(key_strategy="harness_and_model")
class SessionModelSwitchV1(SettingSchema):
    """One model the badge can switch a session to. Key is ``<harness>:<name>``."""

    set_id = MODEL_SWITCH_SET_ID
    schema_revision = SCHEMA_REVISION

    harness: str = field(required=True, description="Harness this applies to, e.g. claude or codex.")
    label: str = field(required=True, description="What the menu shows, e.g. Opus.")
    argument: str = field(required=True, description="Typed after the switch command. The harness's OWN vocabulary, which differs from the dispatcher's model aliases.")
    command: str = field(default="/model", description="The harness's in-session switch command.")
    model: str = field(default="", description="Resolved model id, used only to tick the one a session is already running.")
    confirm_key: str = field(default="", description="Sent after the command when that harness asks to confirm. Empty means no confirmation is expected.")
    kind: str = field(default="model", enum=["model", "effort"], description="model switches the model; effort sets the thinking level (e.g. Claude's `/effort high`).")
    order: int = field(default=100, description="Menu order, ascending.")
    enabled: bool = field(default=True, description="Set false to hide a model without deleting its row.")


@publication_band(min="raw", max="canonical")
@home(STORE)
@keyed_per_entity(key_strategy="group_slug")
class SessionGroupV1(SettingSchema):
    """One session group. The key is the slug that `graph group join <slug>`
    and `graph crosstalk send group:<slug>` use."""

    set_id = GROUP_SET_ID
    schema_revision = SCHEMA_REVISION

    name: str = field(required=True, description="Group title, in the operator's words; the board column's title.")
    short: str = field(default="", description="Short name (up to 12 characters) for chips and CrossTalk tabs.")
    color: str = field(default="", description="Hex colour for the column swatch; empty means the members' org colour.")
    purpose: str = field(default="", description="One sentence: what the lane delivers.")
    why: str = field(default="", description="One sentence of rationale, shown under the column title (the auto-organize librarian writes this).")
    coordinator_session: str = field(default="", description="Session that speaks for the group, if any.")
    refs: list = field(default_factory=list, element=str, description="References such as bead:auto-xxxx or mission:<uuid>.")
    members: list = field(
        default_factory=list, element=dict,
        description="Sessions in the group: [{session, tab, joined_at, joined_by}]. A session is in at most one group.",
    )
    created_at: float = field(default=0.0, description="Unix time the group was created.")
    created_by: str = field(default="", description="Session name or 'operator' that created the group.")
    updated_at: float = field(default=0.0, description="Unix time of the last write.")


@publication_band(min="raw", max="canonical")
@home(STORE)
@singleton(key=LAYOUT_KEY)
class SessionBoardLayoutV1(SettingSchema):
    """The operator's board arrangement. Membership is NOT here — columns are
    derived from the groups; this only says how they are laid out."""

    set_id = LAYOUT_SET_ID
    schema_revision = SCHEMA_REVISION

    presentation: str = field(default="transcript", enum=["transcript", "stats"], description="Default card presentation for cards the operator has not set individually.")
    presentations: dict = field(default_factory=dict, description="Per-card face by session name: 'transcript' or 'stats'. Only cards the operator flipped individually.")
    column_order: list = field(default_factory=list, element=str, description="Group slugs left to right; 'solo' is the Ungrouped column.")
    widths: dict = field(default_factory=dict, description="Column width in CSS px by slug, only for columns the operator resized.")
    heights: dict = field(default_factory=dict, description="Card height in CSS px by session name, only for cards the operator resized.")
    focus_session: str = field(default="", description="The session shown full height in its column, or empty. Its column is wherever that session sits.")
    focus_sessions: list = field(default_factory=list, element=str, description="Full-height session names, at most one per column.")
    boards: list = field(
        default_factory=list, element=dict,
        description="Named boards the columns are spread across, like macOS Spaces: [{id, name}]. Empty means one implicit board holding every column.",
    )
    active_board: str = field(default="", description="Which board is showing. Empty selects the first.")
    board_of: dict = field(
        default_factory=dict,
        description="Column slug to board id. A column with no entry lives on the first board; the Ungrouped column is pinned to every board and never appears here.",
    )
    updated_at: float = field(default=0.0, description="Unix time of the last write.")


# ── Model switching ─────────────────────────────────────────────────────
#
# Seeded from what the operator verified in live use, NOT from
# agents.dispatcher.MODEL_ALIASES — those are the launcher's ``--model``
# names and the harness's in-session command rejects them (``fable-5-1``
# came back unknown; the bare ``fable`` was accepted but asked to confirm).
# Every value here is overridable per member, so a name that turns out to be
# wrong is a Settings edit rather than a release.

MODEL_SWITCH_DEFAULTS: list[dict] = [
    {"key": "claude:opus", "harness": "claude", "label": "Opus", "argument": "opus",
     "model": "claude-opus-5-6", "order": 10},
    {"key": "claude:sonnet", "harness": "claude", "label": "Sonnet", "argument": "sonnet",
     "model": "claude-sonnet-4-6", "order": 20},
    {"key": "claude:haiku", "harness": "claude", "label": "Haiku", "argument": "haiku",
     "model": "claude-haiku-4-5-20251001", "order": 30},
    # Verified by the operator: the bare name is accepted and then asks to
    # confirm with "1"; the versioned name is rejected outright.
    {"key": "claude:fable", "harness": "claude", "label": "Fable", "argument": "fable",
     "model": "claude-fable-5-1", "confirm_key": "1", "order": 40},
    # Grok Build: `/model <id>` switches within the session's catalog. These
    # are xAI's first-party ids; a gateway workspace's catalog keys differ
    # (e.g. `x-ai-grok-4-6`) and the operator adds those as Settings rows.
    {"key": "grok:grok-4.6", "harness": "grok", "label": "Grok 4.6", "argument": "grok-4.6",
     "model": "grok-4.6", "order": 10},
    {"key": "grok:grok-4.5", "harness": "grok", "label": "Grok 4.5", "argument": "grok-4.5",
     "model": "grok-4.5", "order": 20},
    # Claude Code: `/effort <level>` takes the level as a plain argument and
    # answers "Set effort level to <level>" at once (verified 2026-10-04 on
    # 2.1.284). No arrow keys: bare `/effort` opens a slider; this does not.
    *[{"key": f"claude:effort-{lv}", "harness": "claude", "kind": "effort",
       "label": lv.capitalize() if lv != "xhigh" else "Extra high",
       "command": "/effort", "argument": lv, "order": 10 * (i + 1)}
      for i, lv in enumerate(("low", "medium", "high", "xhigh", "max"))],
]


def list_model_switches(harness: str, kind: str = "model") -> list[dict]:
    """Choices the badge offers for ``harness`` — models, or with
    ``kind="effort"`` thinking levels: the defaults, with any Settings member
    of the same key overriding it, plus any the operator added."""
    harness = (harness or "").strip().lower()
    rows: dict[str, dict] = {}
    for d in MODEL_SWITCH_DEFAULTS:
        rows[d["key"]] = dict(d)
    try:
        for member in settings_ops.read_set(MODEL_SWITCH_SET_ID, org=STORE, peers=[]).members:
            payload = dict(member.payload or {})
            payload["key"] = member.key
            rows[member.key] = {**rows.get(member.key, {}), **payload}
    except Exception:
        pass   # defaults still serve; a broken store must not hide the menu
    out = [r for r in rows.values()
           if (r.get("harness") or "").lower() == harness
           and (r.get("kind") or "model") == kind
           and r.get("enabled", True)
           and (r.get("argument") or "").strip()]
    out.sort(key=lambda r: (r.get("order", 100), r.get("label", "")))
    return out


# ── Groups ──────────────────────────────────────────────────────────────

_GROUP_FIELDS = ("name", "short", "color", "purpose", "why", "coordinator_session", "refs")
_SUMMARY_FIELDS = ("slug", "name", "short", "color", "why")


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").strip().lower()).strip("-")[:40]
    return slug or f"g-{int(time.time()) % 100000:05d}"


# ── Session identity ────────────────────────────────────────────────────
#
# The group record replicates to every machine, so a member must name its
# session the same way on all of them: ``<tmux name>@<machine_pub>``, the
# address the remote-session layer already gives a session on another
# machine. A bare tmux name means a different session on each machine, which
# is how a card the operator placed on one machine came back ungrouped from
# the machine that runs it. Every name is turned into this key once, where it
# enters (a write, or a local tmux name being looked up), and keys are only
# ever compared to keys. Display is the UI's: it shows name@<machine name>.

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_local_pub_cache: str | None = None
_legacy_checked: set[str] = set()


def _local_pub() -> str | None:
    """This machine's durable key, or None before it is enrolled (one machine,
    where a bare name is unambiguous)."""
    global _local_pub_cache
    if _local_pub_cache:
        return _local_pub_cache
    try:
        from tools.dashboard import session_presence
        local = session_presence.local_machine()
    except Exception:
        local = None
    if local and local.machine_pub:
        _local_pub_cache = local.machine_pub
    return _local_pub_cache


def session_key(name: str) -> str:
    """The one identity a group stores for a session: ``name@machine_pub``.

    A bare name is a session on this machine. ``name@<machine>`` given by
    display name or key prefix resolves to the machine's full key; one that
    resolves to nothing is kept as given rather than guessed at."""
    name = (name or "").strip()
    if not name:
        return name
    base, at, machine = name.rpartition("@")
    if not at:
        pub = _local_pub()
        return f"{name}@{pub}" if pub else name
    if _HEX64.match(machine):
        return name
    try:
        from tools.dashboard import session_control_client
        pub = session_control_client.resolve_machine(machine)
    except Exception:
        pub = None
    return f"{base}@{pub}" if pub else name


def local_name(key: str) -> str | None:
    """The tmux name of *key* when that session runs on this machine, else None."""
    base, at, machine = (key or "").rpartition("@")
    if not at:
        return key or None
    return base if machine == _local_pub() else None


def _upgrade_legacy_members(rows: dict[str, dict]) -> list[str]:
    """Rewrite in *rows* bare member names that are this machine's sessions
    into keys; which rows it changed. Rows written before members were keyed hold
    bare names; only the machine that knows the session can say whose it is,
    so a name no local session answers to is left for its own machine."""
    pub, upgraded = _local_pub(), []
    if not pub:
        return upgraded
    try:
        from tools.dashboard.dao import dashboard_db
    except Exception:
        return upgraded
    for slug, row in rows.items():
        members = row.get("members") or []
        changed = False
        for m in members:
            name = m.get("session") or ""
            if not name or "@" in name or name in _legacy_checked:
                continue
            try:
                known = dashboard_db.get_session(name) is not None
            except Exception:
                continue
            _legacy_checked.add(name)
            if known:
                m["session"] = f"{name}@{pub}"
                changed = True
        if changed:
            seen, kept = set(), []
            for m in members:
                if m.get("session") not in seen:
                    seen.add(m.get("session"))
                    kept.append(m)
            row["members"] = kept
            upgraded.append(slug)
    return upgraded


def _write_upgraded() -> None:
    """Upgrade the rows in the store, as they are there now."""
    _legacy_checked.clear()
    rows = _stored()
    for slug in _upgrade_legacy_members(rows):
        _write(slug, rows[slug])


def _stored() -> dict[str, dict]:
    out = {}
    for member in settings_ops.read_set(GROUP_SET_ID, org=STORE, peers=[]).members:
        payload = dict(member.payload or {})
        payload["slug"] = member.key
        payload["_id"] = member.id
        out[member.key] = payload
    return out


def _rows() -> dict[str, dict]:
    """slug → stored payload (own store, every state)."""
    out = _stored()
    if _upgrade_legacy_members(out):
        from tools.dashboard import store_saves

        store_saves.beside(_write_upgraded, "session groups: naming old members by their machine")
    return out


def _public(row: dict) -> dict:
    return {k: v for k, v in row.items() if k != "_id"}


def _write(slug: str, payload: dict) -> dict:
    payload = {k: v for k, v in payload.items() if k not in ("slug", "_id")}
    payload["updated_at"] = time.time()
    settings_ops.write_by_key(GROUP_SET_ID, SCHEMA_REVISION, slug, payload, org=STORE, state=_STATE)
    return get_group(slug)


def list_groups() -> list[dict]:
    rows = sorted(_rows().values(), key=lambda r: (r.get("created_at") or 0, r["slug"]))
    return [_public(r) for r in rows]


def get_group(slug: str) -> dict | None:
    row = _rows().get(slug)
    return _public(row) if row else None


def upsert_group(slug: str, fields: dict, created_by: str = "") -> dict:
    """Create or update a group. Only the group's own fields are written here;
    membership goes through :func:`set_session_group`."""
    existing = _rows().get(slug)
    data = {k: fields[k] for k in _GROUP_FIELDS if k in fields and fields[k] is not None}
    if existing is None:
        payload = {"name": (data.get("name") or slug).strip() or slug, "created_at": time.time(), "created_by": created_by, "members": []}
        payload.update({k: v for k, v in data.items() if k != "name"})
    else:
        payload = dict(existing)
        payload.update(data)
    return _write(slug, payload)


def delete_group(slug: str) -> int:
    """Dissolve a group. Returns how many sessions it released."""
    row = _rows().get(slug)
    if not row:
        return 0
    released = len(row.get("members") or [])
    settings_ops.remove_setting(row["_id"], org=STORE)
    return released


def group_members(slug: str, live_only: bool = True) -> list[str]:
    """Member keys; with ``live_only``, the tmux names of the members live on
    THIS machine — the sessions a local tmux delivery can reach."""
    row = _rows().get(slug)
    if not row:
        return []
    keys = [m.get("session") for m in (row.get("members") or []) if m.get("session")]
    if not live_only:
        return keys
    names = [n for n in (local_name(k) for k in keys) if n]
    live = _live_session_names()
    return names if live is None else [n for n in names if n in live]


def _live_session_names() -> set[str] | None:
    try:
        from tools.dashboard.dao import dashboard_db
        return {s["tmux_name"] for s in dashboard_db.get_live_sessions()}
    except Exception:
        return None


def set_session_group(session: str, group_id: str | None, tab: str = "", joined_by: str = "") -> None:
    """Place ``session`` in ``group_id`` (or nowhere). One group per session:
    it is removed from any other group in the same write, and a group it
    leaves empty is dissolved. ``session`` may be
    a local tmux name or ``name@machine``; it is stored as its key."""
    session = session_key(session)
    rows = _rows()
    for slug, row in rows.items():
        members = row.get("members") or []
        kept = [m for m in members if m.get("session") != session]
        if slug == group_id:
            kept.append({"session": session, "tab": (tab or "")[:12], "joined_at": time.time(), "joined_by": joined_by or ""})
        elif members and not kept:
            # Its last session left: the group is gone, as its column is.
            # Kept, it is a row no screen shows and nothing ever removes.
            settings_ops.remove_setting(row["_id"], org=STORE)
            continue
        if len(kept) != len(members) or slug == group_id:
            row = dict(row)
            row["members"] = kept
            _write(slug, row)


# A session keeps its group while it is ended — Restart passes through
# ENDED, and a resumed session returns to its column — but not for ever: a
# member that has been ended this long leaves, and a group it leaves empty is
# dissolved. Each machine prunes only its own sessions; only it knows when
# they ended.
ENDED_MEMBER_TTL_S = 7 * 86400
_PRUNE_EVERY_S = 3600
_last_prune = 0.0


def prune_ended_members(now: float | None = None) -> int:
    """Remove this machine's members ended over :data:`ENDED_MEMBER_TTL_S`
    ago. Only members keyed to this machine are judged: a bare legacy name
    may be another machine's session, and a session this machine has no row
    for proves nothing. Returns how many left."""
    from tools.dashboard.dao import dashboard_db
    from tools.dashboard.session_lifecycle_worker import derive_lifecycle_state

    now = time.time() if now is None else now
    stale = []
    for row in _rows().values():
        for m in row.get("members") or []:
            key = m.get("session") or ""
            name = local_name(key) if "@" in key else None
            if not name:
                continue
            session = dashboard_db.get_session(name)
            if session is not None and derive_lifecycle_state(session) in ("ENDED", "FAILED"):
                ended = session.get("ended_at") or session.get("last_activity") or session.get("created_at") or 0
                if now - float(ended) > ENDED_MEMBER_TTL_S:
                    stale.append(name)
    for name in stale:
        set_session_group(name, None)
    return len(stale)


def _prune_now_and_then() -> None:
    global _last_prune
    if time.time() - _last_prune < _PRUNE_EVERY_S:
        return
    _last_prune = time.time()

    def prune():
        try:
            n = prune_ended_members()
            if n:
                logger.info("session groups: %d long-ended member(s) left their groups", n)
        except Exception:
            logger.warning("session groups: ended-member prune failed", exc_info=True)
    from tools.dashboard import store_saves

    store_saves.beside(prune, "session groups: ended-member prune")


def group_summaries() -> dict[str, dict]:
    """slug → {slug, name, short, color, why}: what the registry carries per session."""
    return {slug: {k: row.get(k, "") for k in _SUMMARY_FIELDS} for slug, row in _rows().items()}


def session_group_index() -> dict[str, dict]:
    """session key → {group_id, group_tab, group}: the per-session projection
    the registry and the active-sessions DAO stamp onto every row. Look a
    local session up with ``index.get(session_key(tmux_name))``."""
    _prune_now_and_then()
    out: dict[str, dict] = {}
    for slug, row in _rows().items():
        summary = {k: row.get(k, "") for k in _SUMMARY_FIELDS}
        for m in row.get("members") or []:
            name = m.get("session")
            if not name:
                continue
            out[name] = {"group_id": slug, "group_tab": (m.get("tab") or "")[:12], "group": summary}
    return out


# ── Layout ──────────────────────────────────────────────────────────────

_LAYOUT_FIELDS = ("presentation", "presentations", "column_order", "widths", "heights", "focus_session", "focus_sessions",
                  "boards", "active_board", "board_of")


def read_layout(key: str = LAYOUT_KEY) -> dict:
    row = settings_ops.read_set_key(LAYOUT_SET_ID, key, org=STORE, peers=[])
    payload = dict((row or {}).get("payload") or {})
    return {
        "presentation": payload.get("presentation") or "transcript",
        "presentations": dict(payload.get("presentations") or {}),
        "column_order": list(payload.get("column_order") or []),
        "widths": dict(payload.get("widths") or {}),
        "heights": dict(payload.get("heights") or {}),
        "focus_session": payload.get("focus_session") or "",
        "focus_sessions": list(payload.get("focus_sessions", [payload["focus_session"]] if payload.get("focus_session") else [])),
        "boards": list(payload.get("boards") or []),
        "active_board": payload.get("active_board") or "",
        "board_of": dict(payload.get("board_of") or {}),
        "updated_at": payload.get("updated_at") or 0,
    }


def write_layout(fields: dict, key: str = LAYOUT_KEY) -> dict:
    current = read_layout(key)
    for k in _LAYOUT_FIELDS:
        if k in fields and fields[k] is not None:
            current[k] = fields[k]
    current["updated_at"] = time.time()
    settings_ops.write_by_key(LAYOUT_SET_ID, SCHEMA_REVISION, key, current, org=STORE, state=_STATE)
    return read_layout(key)
