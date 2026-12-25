"""Ingestion pipeline for the Autonomy Knowledge Graph.

Parses markdown conversation files, musings, and Claude Code sessions
into structured graph objects.
"""

from __future__ import annotations
import json
import os
import hashlib
import logging
import re
from datetime import datetime
import subprocess
from pathlib import Path

from .models import Source, Thought, Derivation, Entity, Edge, now_iso
from .db import GraphDB, GraphDBMissing, resolve_caller_db_path
from tools.data_paths import DATA_ROOT, HOST_HOME_MOUNT, is_session_file, open_session_file, read_session_file

logger = logging.getLogger(__name__)


# ── Frontmatter Parser ───────────────────────────────────────

def parse_frontmatter(text: str) -> tuple[dict, str]:
    """Split YAML frontmatter from markdown body."""
    if not text.startswith("---"):
        return {}, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, text
    meta = {}
    for line in parts[1].strip().splitlines():
        if ":" in line:
            key, _, value = line.partition(":")
            value = value.strip().strip('"').strip("'")
            if value.isdigit():
                value = int(value)
            meta[key.strip()] = value
    return meta, parts[2]


# ── Conversation Parser ─────────────────────────────────────

TURN_PATTERN = re.compile(
    r"^## Turn (\d+)\s*—\s*(USER|ASSISTANT)\s*$",
    re.MULTILINE,
)
MESSAGE_ID_PATTERN = re.compile(r"<!--\s*message_id:\s*(\S+)\s*-->")
THINKING_PATTERN = re.compile(r"^>\s*\*\*Thinking:\*\*.*$", re.MULTILINE)


def parse_conversation(text: str) -> tuple[dict, list[dict]]:
    """Parse a conversation markdown file into metadata and turns."""
    meta, body = parse_frontmatter(text)

    turns = []
    matches = list(TURN_PATTERN.finditer(body))

    for i, match in enumerate(matches):
        turn_num = int(match.group(1))
        role = match.group(2).lower()

        start = match.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        content = body[start:end].strip()

        # Extract message_id if present
        msg_match = MESSAGE_ID_PATTERN.search(content)
        message_id = msg_match.group(1) if msg_match else None
        if msg_match:
            content = content[:msg_match.start()] + content[msg_match.end():]
            content = content.strip()

        # Strip thinking annotations from assistant turns
        if role == "assistant":
            content = THINKING_PATTERN.sub("", content).strip()

        turns.append({
            "turn_number": turn_num,
            "role": role,
            "content": content,
            "message_id": message_id,
        })

    return meta, turns


# ── Musings Parser ───────────────────────────────────────────

def parse_musing(text: str, file_path: str) -> tuple[dict, list[str]]:
    """Parse a musing file into sections split on blank lines."""
    meta, body = parse_frontmatter(text)

    # Split on triple+ newlines (section breaks used in musings)
    sections = re.split(r"\n{3,}", body.strip())
    sections = [s.strip() for s in sections if s.strip()]

    if not meta.get("title"):
        # Use filename as title
        meta["title"] = Path(file_path).stem

    return meta, sections


# ── Ingestion Pipeline ───────────────────────────────────────

def ingest_conversation(db: GraphDB, file_path: str | Path, force: bool = False) -> dict:
    """Ingest a conversation markdown file into the graph."""
    file_path = Path(file_path)
    abs_path = str(file_path.resolve())

    # Check for existing
    existing = db.get_source_by_path(abs_path)
    if existing and not force:
        return {"status": "skipped", "source_id": existing["id"], "reason": "already ingested"}
    if existing:
        db.delete_source(existing["id"])

    text = file_path.read_text(encoding="utf-8")
    meta, turns = parse_conversation(text)

    # Create source
    source = Source(
        type="conversation",
        platform=meta.get("source", "unknown"),
        title=meta.get("title"),
        url=meta.get("url"),
        file_path=abs_path,
        metadata={k: v for k, v in meta.items() if k not in ("title", "source", "url")},
        created_at=meta.get("extracted_at", now_iso()),
    )
    db.insert_source(source)

    thoughts = []
    derivations = []
    last_thought_id = None

    for turn in turns:
        if turn["role"] == "user":
            t = Thought(
                source_id=source.id,
                content=turn["content"],
                turn_number=turn["turn_number"],
                message_id=turn.get("message_id"),
            )
            db.insert_thought(t)
            thoughts.append(t)
            last_thought_id = t.id

        elif turn["role"] == "assistant":
            d = Derivation(
                source_id=source.id,
                thought_id=last_thought_id,
                content=turn["content"],
                model=meta.get("source", "unknown"),
                turn_number=turn["turn_number"],
                message_id=turn.get("message_id"),
            )
            db.insert_derivation(d)
            derivations.append(d)

            # Edge: derivation responds_to thought
            if last_thought_id:
                db.insert_edge(Edge(
                    source_id=d.id, source_type="derivation",
                    target_id=last_thought_id, target_type="thought",
                    relation="responds_to",
                ))

    db.commit()
    return {
        "status": "ingested",
        "source_id": source.id,
        "thoughts": len(thoughts),
        "derivations": len(derivations),
    }


def ingest_musing(db: GraphDB, file_path: str | Path, force: bool = False) -> dict:
    """Ingest a musing markdown file into the graph."""
    file_path = Path(file_path)
    abs_path = str(file_path.resolve())

    existing = db.get_source_by_path(abs_path)
    if existing and not force:
        return {"status": "skipped", "source_id": existing["id"], "reason": "already ingested"}
    if existing:
        db.delete_source(existing["id"])

    text = file_path.read_text(encoding="utf-8")
    meta, sections = parse_musing(text, abs_path)

    source = Source(
        type="musing",
        platform="local",
        title=meta.get("title"),
        file_path=abs_path,
        metadata=meta,
    )
    db.insert_source(source)

    thoughts = []

    for i, section in enumerate(sections):
        t = Thought(
            source_id=source.id,
            content=section,
            role="user",
            turn_number=i + 1,
        )
        db.insert_thought(t)
        thoughts.append(t)

    db.commit()
    return {
        "status": "ingested",
        "source_id": source.id,
        "thoughts": len(thoughts),
    }


def ingest_directory(db: GraphDB, dir_path: str | Path, force: bool = False) -> list[dict]:
    """Ingest all markdown files in a directory."""
    dir_path = Path(dir_path)
    results = []

    for md_file in sorted(dir_path.glob("*.md")):
        # Skip TOOL.md, CLAUDE.md, README.md (non-content files)
        if md_file.name.upper() in ("TOOL.MD", "CLAUDE.MD"):
            continue

        # Detect type by parent directory or content
        text = md_file.read_text(encoding="utf-8")
        if "## Turn " in text and ("— USER" in text or "— ASSISTANT" in text):
            result = ingest_conversation(db, md_file, force)
        else:
            result = ingest_musing(db, md_file, force)

        result["file"] = str(md_file)
        results.append(result)

    return results


# ── Claude Code Session Parser ───────────────────────────────

# Strip system-injected XML tags from content
SYSTEM_NOISE = re.compile(
    r"<(?:command-name|command-message|command-args|local-command-\w+|"
    r"system-reminder|available-deferred-tools|persisted-output)"
    r"[^>]*>[\s\S]*?</[^>]+>",
    re.DOTALL,
)
REQUEST_INTERRUPTED = re.compile(r"\[Request interrupted by user.*?\]")
_CODEX_NOISE_PREFIXES = (
    "<crosstalk ",
    "<system-",
    "<local-command",
    "<task-notification",
    "<command-name>",
    "<command-message>",
    "<command-args>",
)


#: Messages shorter than this were dropped until auto-3bw0t. Turn numbers are
#: positions, and beads and notes cite them, so counting these now would move
#: every later turn of a transcript that is read again.
SHORT_TURN_CHARS = 5


def _number_turn(state: dict, text: str) -> dict:
    """The next turn's number. A short message ("Ok", "Yes") shares the number
    of the turn before it and is marked, so no other turn's number changes."""
    if len(text) < SHORT_TURN_CHARS:
        return {"turn_number": state["turn_number"], "shares_number": True}
    state["turn_number"] += 1
    return {"turn_number": state["turn_number"]}


def _clean(text: str) -> str:
    """*text* without what the program put around the words."""
    text = REQUEST_INTERRUPTED.sub("", SYSTEM_NOISE.sub("", text))
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _said(text: str) -> str:
    """What the queue remembers of a message: enough to know it again."""
    return hashlib.sha1(_clean(text).encode("utf-8", "replace")).hexdigest()[:16]


#: An entry follows the row that takes it from the queue within some hundredths
#: of a second (110 of 110 in one long session); this is for a busy computer.
TAKEN_UP_S = 60.0


def _seconds(before: str, after: str) -> float:
    """Between two rows of a transcript; without end when it can't be told."""
    try:
        first, then = (datetime.fromisoformat(t.replace("Z", "+00:00")) for t in (before, after))
        return (then - first).total_seconds()
    except (ValueError, TypeError, AttributeError):
        return float("inf")


def _timers(had: list | None, new: list | None) -> list[str]:
    """What timers said in one session, each text once."""
    return sorted({*(had or []), *(new or [])})


def _filed_once(meta: dict) -> None:
    """Note on a transcript's *meta*, once and before it is brought up to date,
    since when a message typed during work is filed once: from what the reader
    before this one had read. "" is from the beginning. What is older stands
    twice, and attention.py puts it together."""
    meta.setdefault("filed_once_since", meta.get("ended_at") or "")


def _keep(state: dict, name: str, those: list) -> None:
    if those:
        state[name] = those
    else:
        state.pop(name, None)


class ClaudeTurnExtractor:
    """Stateful incremental extractor for Claude Code JSONL turns (W1).

    ``feed(entry)`` consumes one already-parsed JSONL line at a time and
    returns the turn dict to append, or ``None`` if the entry produced no
    turn (tool noise, sidechain, compaction metadata, low-signal text,
    etc.). All cross-entry state — running turn number, token totals,
    first/last timestamp, and the pending compact-metadata carry-over —
    lives in ``.state``, a JSON-serializable dict.

    ``parse_claude_code_session`` batch-feeds every line through a fresh
    extractor. The tail appender (W3) instead resumes via
    ``ClaudeTurnExtractor.from_state(saved_state)`` and feeds only the
    newly appended lines — the state carries everything needed (in
    particular ``pending_compact_meta``, which bridges a ``system`` entry
    to the ``isCompactSummary`` entry that may arrive in a later batch) to
    make that produce byte-identical turns to a full reparse.

    What is typed while the assistant works stands in the transcript more than
    once: as it is queued (``enqueue``), and again when it is taken up, either
    into the running turn (``remove``, with its text) or as an entry of its own
    (``dequeue``, without it, then the entry). It is one message and one turn,
    the first. The queue is taken from its front, so a repetition is known by
    its place in it and not only by its words: the same words said again are
    another message. A repetition uses up its number as it always did, so the
    numbers of the turns after it stay what they are.
    """

    def __init__(self, state: dict | None = None):
        self._s: dict = {
            "turn_number": 0,
            "total_input_tokens": 0,
            "total_output_tokens": 0,
            "model": None,
            "first_ts": None,
            "last_ts": None,
            "pending_compact_meta": None,
        }
        if state:
            self._s.update(state)

    @property
    def state(self) -> dict:
        return dict(self._s)

    @classmethod
    def from_state(cls, state: dict) -> "ClaudeTurnExtractor":
        return cls(state=state)

    def _queued(self, op: str | None, text: str, filed: bool, at: str) -> bool:
        """Follow the queue; whether this row repeats a message that is filed."""
        s, waiting = self._s, self._s.get("waiting") or []
        said = _said(text)
        again = False
        if op == "enqueue":
            waiting = [*waiting, [said, filed]]
        elif op == "dequeue" and waiting:
            s["taken_up"] = [*(s.get("taken_up") or []), [*waiting[0], at]]
            waiting = waiting[1:]
        elif waiting and waiting[0][0] == said:
            again, waiting = waiting[0][1], waiting[1:]
        _keep(s, "waiting", waiting)
        return again

    def _was_queued(self, text: str, at: str) -> bool:
        """Whether this entry is one just taken from the queue, and filed there.
        The end of the answer before it can stand between the two rows, so it
        goes by the time: they are written together."""
        taken = [one for one in self._s.get("taken_up") or [] if _seconds(one[2], at) <= TAKEN_UP_S]
        _keep(self._s, "taken_up", taken)
        found = next((one for one in taken if one[0] == _said(text)), None)
        if found is not None:
            _keep(self._s, "taken_up", [one for one in taken if one is not found])
        return found is not None and found[1]

    def feed(self, entry: dict) -> dict | None:
        s = self._s
        etype = entry.get("type")
        ts = entry.get("timestamp", "")

        # Track timestamps
        if ts:
            if s["first_ts"] is None:
                s["first_ts"] = ts
            s["last_ts"] = ts

        # Context-compaction boundary: Claude writes a `type=system` entry with
        # `compactMetadata`, followed by a user-role entry with `isCompactSummary`
        # carrying the multi-thousand-char summary of the prior session. Capture
        # the metadata so it can ride along with the summary turn.
        if etype == "system" and entry.get("compactMetadata"):
            s["pending_compact_meta"] = entry["compactMetadata"]
            return None

        # Skip non-conversation entries (but keep queue-operation = human mid-work input)
        if etype not in ("user", "assistant", "queue-operation"):
            return None

        # Skip sidechain (subagent) entries
        if entry.get("isSidechain"):
            return None

        # Compact-summary turns: Claude's continuation boilerplate. Ingest with a
        # distinct role so role='user' filters (attention, title probe) skip them,
        # while keeping the content indexed in FTS.
        if entry.get("isCompactSummary") or entry.get("isVisibleInTranscriptOnly"):
            msg = entry.get("message", {})
            content_raw = msg.get("content", "")
            if isinstance(content_raw, list):
                content_raw = "\n".join(
                    c.get("text", "") for c in content_raw
                    if isinstance(c, dict) and c.get("type") == "text"
                )
            if not isinstance(content_raw, str) or len(content_raw) < 5:
                return None
            s["turn_number"] += 1
            turn_entry = {
                "turn_number": s["turn_number"],
                "role": "compact_summary",
                "content": content_raw,
                "message_id": entry.get("uuid"),
                "parent_uuid": entry.get("parentUuid"),
                "timestamp": ts,
            }
            if s["pending_compact_meta"] is not None:
                turn_entry["compact_metadata"] = s["pending_compact_meta"]
                s["pending_compact_meta"] = None
            return turn_entry

        # Skip isMeta system entries. A timer's text is one, but it also stood in
        # the queue, unmarked, and is filed from there: remember that it is a
        # timer's, so that it is not taken for the operator's (attention.py).
        if entry.get("isMeta"):
            if entry.get("turnOrigin") == "scheduled":
                raw = (entry.get("message") or {}).get("content", "")
                if isinstance(raw, list):
                    raw = "\n".join(c.get("text", "") for c in raw if isinstance(c, dict) and c.get("type") == "text")
                if isinstance(raw, str) and raw.strip():
                    self._was_queued(raw, ts)
                    s["timers"] = _timers(s.get("timers"), [_said(raw)])
            return None

        # Queue operations are human messages sent while agent was working
        if etype == "queue-operation":
            qcontent = entry.get("content", entry.get("message", {}).get("content", ""))
            text = qcontent if isinstance(qcontent, str) else ""
            # Task notifications and command outputs are skipped
            filed = bool(text.strip()) and not text.startswith(("<task-notification", "<local-command", "<command-name"))
            again = self._queued(entry.get("operation"), text, filed, ts)
            if filed:
                from tools.dashboard.session_harness import claude_queue_message_id

                # Queue rows of exactly 5 characters were dropped too.
                number = _number_turn(s, qcontent if len(qcontent) > SHORT_TURN_CHARS else "")
                if again:
                    return None
                return {
                    **number,
                    "role": "user",
                    "content": qcontent,
                    "message_id": claude_queue_message_id(entry, qcontent, ts),
                    "parent_uuid": entry.get("parentUuid"),
                    "timestamp": ts,
                    "queued": True,
                }
            return None

        msg = entry.get("message", {})
        content = msg.get("content", "")

        # Extract text content
        text = ""
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            text_parts = []
            has_tool_result = False
            has_tool_use = False
            for c in content:
                if not isinstance(c, dict):
                    continue
                if c.get("type") == "text":
                    text_parts.append(c["text"])
                elif c.get("type") == "tool_result":
                    has_tool_result = True
                elif c.get("type") == "tool_use":
                    has_tool_use = True

            # Skip pure tool_result/tool_use entries with no text
            if not text_parts and (has_tool_result or has_tool_use):
                return None

            text = "\n".join(text_parts)

        # Clean system noise from content
        text = _clean(text)

        if not text:
            return None

        # Track model. Skip placeholder ids ("<synthetic>" on error /
        # local-command entries): persisting one poisons the source metadata,
        # which session resume uses as its model fallback.
        if etype == "assistant" and msg.get("model") \
                and not str(msg["model"]).startswith("<"):
            s["model"] = msg["model"]

        # Track tokens
        usage = msg.get("usage", {})
        s["total_input_tokens"] += usage.get("input_tokens", 0)
        s["total_output_tokens"] += usage.get("output_tokens", 0)

        number = _number_turn(s, text)
        if etype == "user" and self._was_queued(text, ts):
            return None
        return {
            **number,
            "role": etype if etype == "user" else "assistant",
            "content": text,
            "message_id": entry.get("uuid"),
            "parent_uuid": entry.get("parentUuid"),
            "timestamp": ts,
        }


def parse_claude_code_session(file_path: Path) -> tuple[dict, list[dict]]:
    """Parse a Claude Code JSONL session into metadata and content turns.

    Filters out tool_use, tool_result, file-history-snapshot, progress entries.
    Only keeps actual user prompts and assistant text responses.
    Skips sidechain (subagent) entries.

    Thin batch wrapper over :class:`ClaudeTurnExtractor` — feeds every line
    through a fresh extractor and reads the running totals back out of
    its final state.
    """
    meta = {
        "session_id": file_path.stem,
        "platform": "claude-code",
    }
    extractor = ClaudeTurnExtractor()
    turns: list[dict] = []

    with open_session_file(file_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            turn = extractor.feed(entry)
            if turn is not None:
                turns.append(turn)

    s = extractor.state
    meta["started_at"] = s["first_ts"]
    meta["ended_at"] = s["last_ts"]
    meta["model"] = s["model"]
    meta["total_input_tokens"] = s["total_input_tokens"]
    meta["total_output_tokens"] = s["total_output_tokens"]
    meta["total_turns"] = len(turns)
    meta["timers"] = s.get("timers")

    return meta, turns


def _safe_int(value: object, default: int = 0) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return default


def _clean_codex_text(text: str) -> str:
    return re.sub(r"\n{3,}", "\n\n", str(text or "")).strip()


def _is_codex_noise_text(text: str) -> bool:
    stripped = str(text or "").strip()
    return stripped.startswith(_CODEX_NOISE_PREFIXES)


def _codex_message_id(
    payload: dict, entry: dict, role: str, text: str, timestamp: str | None = None,
) -> str | None:
    """Return the deterministic message_id for a Codex event_msg chat turn.

    Mirrors :func:`tools.dashboard.session_harness.codex_message_id` so the
    live overlay path and graph ingest agree on the same identity for
    ``event_msg`` user/agent rows that lack a payload UUID. The shared
    ``codex-<role>:<sha1[:16]>`` fallback is what lets accepted turn
    corrections on those turns resolve back to the ingested thought.

    Falls back to ``entry.uuid`` when the shared rule yields nothing — keeps
    behaviour stable for legacy rollouts where the outer entry carried a
    UUID but the payload did not.
    """
    from tools.dashboard.session_harness import codex_message_id

    msg_id = codex_message_id(payload, role, text, timestamp)
    if msg_id:
        return msg_id
    outer = entry.get("uuid") if isinstance(entry, dict) else None
    if isinstance(outer, str) and outer:
        return outer
    return None


class CodexTurnExtractor:
    """Stateful incremental extractor for Codex rollout JSONL turns (W1).

    Same contract as :class:`ClaudeTurnExtractor` — ``feed(entry)`` returns
    a turn dict or ``None``; ``.state`` / ``from_state()`` carry everything
    needed to resume mid-file. Codex token totals are *absolute* snapshots
    reported by each ``token_count`` event (not deltas), so unlike Claude's
    running sum, resuming just needs the most recent value, which state
    already holds.

    W1 §12.3: ``user_message`` text matching :data:`_CODEX_NOISE_PREFIXES`
    (operator briefs injected into the session) is no longer dropped — it's
    ingested with ``role='injected'`` so it stays searchable via FTS while
    remaining filtered out of attention/title-probe (role != 'user'). The
    ``message_id`` is still computed with role="user" to match the live
    viewer overlay's identity (see :func:`_codex_message_id`), so accepted
    turn-corrections keep resolving correctly regardless of which role the
    graph stored.
    """

    def __init__(self, state: dict | None = None):
        self._s: dict = {
            "turn_number": 0,
            "total_input_tokens": 0,
            "total_output_tokens": 0,
            "model": None,
            "first_ts": None,
            "last_ts": None,
            "originator": None,
            "model_provider": None,
            "cli_version": None,
        }
        if state:
            self._s.update(state)
        # Retired key from the two-shapes dedupe era; drop it from restored
        # states so it stops being re-persisted.
        self._s.pop("recent_ids", None)

    @property
    def state(self) -> dict:
        return dict(self._s)

    @classmethod
    def from_state(cls, state: dict) -> "CodexTurnExtractor":
        return cls(state=state)

    # Chat is extracted from ONE shape: ``response_item.message``. Codex's
    # ``event_msg`` chat stream has flip-flopped across versions (<0.147
    # both shapes, 0.147.0 response_item only, 0.148+ both again) while
    # response_item — the record ``codex resume`` itself replays — has
    # carried 100% of chat in every measured rollout. Reading one shape
    # needs no version gate and no two-shapes dedupe window; the batch
    # committer's message_id identity filters (stages 2/3 below) still
    # guard against re-ingest across passes.
    def _chat_turn(
        self, *, role: str, text: str, payload: dict, entry: dict, ts: str,
    ) -> dict | None:
        """Build one chat turn, or ``None`` if it is empty or a duplicate.

        ``role`` is the *wire* role; the stored role may become ``injected``
        for operator briefs (W1 §12.3), while ``message_id`` stays computed
        with the wire role so the live viewer overlay and accepted turn
        corrections resolve to the same identity.
        """
        text = _clean_codex_text(text)
        if not text:
            return None
        message_id = _codex_message_id(payload, entry, role, text, ts)
        stored_role = role
        if role == "user" and _is_codex_noise_text(text):
            stored_role = "injected"
        return {
            **_number_turn(self._s, text),
            "role": stored_role,
            "content": text,
            "message_id": message_id,
            "timestamp": ts,
        }

    def feed(self, entry: dict) -> dict | None:
        s = self._s
        ts = entry.get("timestamp", "")
        if ts:
            if s["first_ts"] is None:
                s["first_ts"] = ts
            s["last_ts"] = ts

        etype = entry.get("type")
        payload = entry.get("payload") or {}
        if not isinstance(payload, dict):
            return None

        if etype == "session_meta":
            if payload.get("cli_version"):
                s["cli_version"] = str(payload["cli_version"])
            if payload.get("originator"):
                s["originator"] = payload["originator"]
            if payload.get("model_provider"):
                s["model_provider"] = payload["model_provider"]
            if payload.get("model"):
                s["model"] = str(payload["model"])
            return None

        if etype == "compacted":
            return None

        if etype == "response_item":
            if payload.get("type") != "message":
                return None
            role = payload.get("role")
            if role not in ("user", "assistant"):
                # 'developer' is the injected skills/AGENTS.md preamble —
                # never operator-visible, and not a turn.
                return None
            content = payload.get("content")
            if not isinstance(content, list):
                return None
            text = "".join(
                str(part.get("text") or "")
                for part in content
                if isinstance(part, dict)
            )
            return self._chat_turn(
                role=role, text=text, payload=payload, entry=entry, ts=ts,
            )

        if etype != "event_msg":
            return None

        event_type = payload.get("type")
        if event_type == "token_count":
            info = payload.get("info") or {}
            total_usage = info.get("total_token_usage") or {}
            s["total_input_tokens"] = _safe_int(
                total_usage.get("input_tokens"), s["total_input_tokens"]
            )
            s["total_output_tokens"] = _safe_int(
                total_usage.get("output_tokens"), s["total_output_tokens"]
            )
            return None

        # user_message / agent_message are deliberately ignored: they are
        # the duplicate UI-view shape of the chat already extracted from
        # response_item.message above (see the single-shape note there).
        return None


def parse_codex_session(file_path: Path) -> tuple[dict, list[dict]]:
    """Parse a Codex rollout JSONL session into metadata and content turns.

    Keeps only operator-visible chat text from ``response_item.message``.
    Tool use/results, progress items, event_msg duplicates, and compaction
    metadata are excluded from graph content ingest.

    Thin batch wrapper over :class:`CodexTurnExtractor` — feeds every line
    through a fresh extractor and reads the running totals back out of its
    final state.
    """
    meta = {
        "session_id": file_path.stem,
        "platform": "codex-cli",
    }
    extractor = CodexTurnExtractor()
    turns: list[dict] = []

    with open_session_file(file_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            turn = extractor.feed(entry)
            if turn is not None:
                turns.append(turn)

    s = extractor.state
    if s["originator"]:
        meta["originator"] = s["originator"]
    if s["model_provider"]:
        meta["model_provider"] = s["model_provider"]
    meta["started_at"] = s["first_ts"]
    meta["ended_at"] = s["last_ts"]
    meta["model"] = s["model"]
    meta["total_input_tokens"] = s["total_input_tokens"]
    meta["total_output_tokens"] = s["total_output_tokens"]
    meta["total_turns"] = len(turns)

    return meta, turns


# Repo root for scanning agent-run session directories
_REPO_ROOT = Path(__file__).resolve().parent.parent.parent


_META_WALK_MAX_DEPTH = 5



# ── Grok Build (xAI) ────────────────────────────────────────────────────────

GROK_TRANSCRIPT_NAME = "updates.jsonl"


def _grok_session_id(file_path: Path) -> str:
    """Every Grok transcript is ``updates.jsonl``; the directory is the UUID."""
    return file_path.parent.name if file_path.name == GROK_TRANSCRIPT_NAME else file_path.stem


def _grok_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        if content.get("type") == "text":
            return str(content.get("text") or "")
        if content.get("type") == "content":
            return _grok_text(content.get("content"))
        return ""
    if isinstance(content, list):
        return "".join(_grok_text(c) for c in content)
    return ""


def _grok_iso_ts(entry: dict, meta: dict) -> str:
    from datetime import datetime, timezone
    ms = meta.get("agentTimestampMs")
    try:
        if isinstance(ms, (int, float)) and ms > 0:
            return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).isoformat(
                timespec="milliseconds").replace("+00:00", "Z")
        ts = entry.get("timestamp")
        if isinstance(ts, (int, float)) and ts > 0:
            return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat(
                timespec="milliseconds").replace("+00:00", "Z")
    except (OverflowError, OSError, ValueError):
        pass
    return ""


def _grok_message_id(meta: dict, role: str, text: str) -> str:
    """The ACP ``eventId`` (unique per line) when present, else a content
    digest — the same shape the viewer overlay computes for this harness."""
    event_id = meta.get("eventId")
    if isinstance(event_id, str) and event_id:
        return event_id
    digest = hashlib.sha1(f"{role}\n{text}".encode("utf-8")).hexdigest()[:16]
    return f"grok-{role}:{digest}"


class GrokTurnExtractor:
    """Stateful incremental extractor for Grok Build ``updates.jsonl`` turns.

    Same contract as :class:`ClaudeTurnExtractor` — ``feed(entry)`` returns
    a turn dict or ``None``; ``.state`` / ``from_state()`` carry everything
    needed to resume mid-file. Chat comes from ``user_message_chunk`` and
    ``agent_message_chunk`` updates (persisted whole, one per message
    segment). Token totals accumulate from each ``turn_completed.usage`` —
    one per turn, so the running sum is the session's spend. Operator briefs
    (the orientation paste and CrossTalk envelopes) are stored with
    ``role='injected'`` exactly as Codex's are, so they stay searchable
    without polluting attention.
    """

    def __init__(self, state: dict | None = None):
        self._s: dict = {
            "turn_number": 0,
            "total_input_tokens": 0,
            "total_output_tokens": 0,
            "model": None,
            "first_ts": None,
            "last_ts": None,
        }
        if state:
            self._s.update(state)

    @property
    def state(self) -> dict:
        return dict(self._s)

    @classmethod
    def from_state(cls, state: dict) -> "GrokTurnExtractor":
        return cls(state=state)

    def feed(self, entry: dict) -> dict | None:
        s = self._s
        if not isinstance(entry, dict):
            return None
        if entry.get("method") not in ("session/update", "_x.ai/session/update"):
            return None
        params = entry.get("params")
        if not isinstance(params, dict):
            return None
        update = params.get("update")
        if not isinstance(update, dict):
            return None
        meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
        ts = _grok_iso_ts(entry, meta)
        if ts:
            if s["first_ts"] is None:
                s["first_ts"] = ts
            s["last_ts"] = ts

        inner_meta = update.get("_meta") if isinstance(update.get("_meta"), dict) else {}
        model = inner_meta.get("modelId")
        if isinstance(model, str) and model:
            s["model"] = model

        kind = update.get("sessionUpdate")
        if kind == "turn_completed":
            usage = update.get("usage") or {}
            if isinstance(usage, dict):
                s["total_input_tokens"] += _safe_int(usage.get("inputTokens"))
                s["total_output_tokens"] += _safe_int(usage.get("outputTokens"))
                per_model = usage.get("modelUsage")
                if isinstance(per_model, dict) and per_model:
                    s["model"] = str(list(per_model.keys())[-1])
            return None

        if kind == "user_message_chunk":
            role = "user"
        elif kind == "agent_message_chunk":
            role = "assistant"
        else:
            return None

        text = _clean_codex_text(_grok_text(update.get("content")))
        # The agent's text streams in chunks, so a short one is a fragment.
        if not text or (role == "assistant" and len(text) < SHORT_TURN_CHARS):
            return None
        message_id = _grok_message_id(meta, role, text)
        stored_role = role
        if role == "user" and _is_codex_noise_text(text):
            stored_role = "injected"
        return {
            **_number_turn(s, text),
            "role": stored_role,
            "content": text,
            "message_id": message_id,
            "timestamp": ts,
        }


def parse_grok_session(file_path: Path) -> tuple[dict, list[dict]]:
    """Parse a Grok Build ``updates.jsonl`` session into metadata and turns.

    Keeps only operator-visible chat text; tool calls, tool results, plans
    and turn accounting are excluded from graph content ingest.
    """
    meta = {
        "session_id": _grok_session_id(file_path),
        "platform": "grok-build",
    }
    extractor = GrokTurnExtractor()
    turns: list[dict] = []
    with open_session_file(file_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            turn = extractor.feed(entry)
            if turn is not None:
                turns.append(turn)
    state = extractor.state
    meta["turn_count"] = len(turns)
    meta["total_input_tokens"] = state["total_input_tokens"]
    meta["total_output_tokens"] = state["total_output_tokens"]
    if state["model"]:
        meta["model"] = state["model"]
    if state["first_ts"]:
        meta["started_at"] = state["first_ts"]
    if state["last_ts"]:
        meta["ended_at"] = state["last_ts"]
    return meta, turns

def _load_session_meta(file_path: Path) -> dict:
    """Look upward from *file_path* for a ``.session_meta.json``.

    Walks ``file_path.parent`` and successive ancestors until the meta
    is found, the ancestor is named ``agent-runs`` (run-tree boundary),
    or :data:`_META_WALK_MAX_DEPTH` ancestors have been checked. Codex
    rollouts live three directories below their meta
    (``<run>/sessions/YYYY/MM/DD/rollout-*.jsonl`` vs.
    ``<run>/sessions/.session_meta.json``); the deepest meta wins so
    nested layouts route correctly. Returns ``{}`` if nothing is found.
    """
    current = file_path.parent
    for _ in range(_META_WALK_MAX_DEPTH):
        meta_file = current / ".session_meta.json"
        if meta_file.exists():
            try:
                return json.loads(read_session_file(meta_file))
            except (json.JSONDecodeError, OSError):
                return {}
        if current.name == "agent-runs" or current.parent == current:
            break
        current = current.parent
    return {}


def _encode_project_cwd(path: str) -> str:
    """Slugify an absolute cwd the way Claude Code names its project dirs.

    Claude Code stores host sessions under ``~/.claude/projects/-<encoded-cwd>/``
    where the encoded form replaces every ``/`` with ``-`` (so a leading slash
    becomes a leading dash).
    """
    return path.replace("/", "-")


# Claude Code project-dir → org slug. Host sessions live at
# ``~/.claude/projects/-<encoded-cwd>/<uuid>.jsonl`` and carry no
# ``.session_meta.json``, so the only routing signal is the encoded cwd.
# Keys derive from the operator's home (``AUTONOMY_HOST_HOME``, else
# ``Path.home()``) so the table stays
# correct regardless of the host user; set AUTONOMY_HOST_PROJECT_ORGS to a JSON
# ``{"<abs-cwd>": "<org>"}`` object to override/extend it on other deployments
# (see DEPLOY.md). Add repos below when a new on-host project starts producing
# sessions.
def _build_host_project_to_org() -> dict[str, str]:
    # The OPERATOR's home: a containerized observer's own home is not it.
    home = os.environ.get("AUTONOMY_HOST_HOME") or str(Path.home())
    by_cwd = {
        # Client-organization repos are not listed here: a deployment maps
        # them through AUTONOMY_HOST_PROJECT_ORGS.
        # No ~/workspace/autonomy row: it named an org a fresh node lacks and
        # overrode the ruling below (a host terminal files under personal).
        # A deployment that wants it sets AUTONOMY_HOST_PROJECT_ORGS
        # (auto-2v6ay.2, D5).
        f"{home}/infra": "blindhash",
        f"{home}/blindhash": "blindhash",
        f"{home}/jira": "personal",
        f"{home}/boatlore": "personal",
        f"{home}/boatlore-chartroom": "personal",
        f"{home}/boatlore-compendium": "personal",
        f"{home}/boatlore-passage": "personal",
        f"{home}/ai-pres-my-video": "personal",
    }
    # The node's own repo, wherever this install keeps it, in HOST form
    # (AUTONOMY_HOST_ROOT when the observer is containerized, the running
    # checkout otherwise). A host terminal has no real organization — it
    # files under personal, which every install has by construction
    # (operator ruling 2026-08-31). setdefault: an explicit row above or
    # the overlay below still wins.
    repo_host = os.environ.get("AUTONOMY_HOST_ROOT") or str(_REPO_ROOT)
    by_cwd.setdefault(repo_host, "personal")
    overlay = os.environ.get("AUTONOMY_HOST_PROJECT_ORGS")
    if overlay:
        try:
            parsed = json.loads(overlay)
            if isinstance(parsed, dict):
                by_cwd.update(parsed)
        except json.JSONDecodeError:
            pass
    return {_encode_project_cwd(cwd): org for cwd, org in by_cwd.items()}


_HOST_PROJECT_TO_ORG: dict[str, str] = _build_host_project_to_org()


def _org_from_host_project_path(file_path: Path) -> str | None:
    """Return the org slug for a Claude-Code host .jsonl, or ``None``.

    Recognises the ``~/.claude/projects/-<encoded-cwd>/<uuid>.jsonl`` layout
    and looks the encoded-cwd segment up in :data:`_HOST_PROJECT_TO_ORG`.
    Returns ``None`` for unknown projects or non-host paths — the caller
    will fall back to its other signals.
    """
    parent_name = file_path.parent.name
    if not parent_name.startswith("-"):
        return None
    return _HOST_PROJECT_TO_ORG.get(parent_name)


def _org_from_codex_rollout_cwd(file_path: Path) -> str | None:
    """Return the org slug for a Codex rollout by the cwd it recorded, or ``None``.

    A rollout's directory is only a date, so the routing signal is the
    working directory in its leading ``session_meta`` line (``payload.cwd``,
    present in codex-cli 0.155.0), looked up in :data:`_HOST_PROJECT_TO_ORG`.
    Reads the first line only.
    """
    if detect_session_format(file_path) != "codex":
        return None
    try:
        with open_session_file(file_path, "r", encoding="utf-8") as f:
            raw = json.loads(f.readline())
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict) or raw.get("type") != "session_meta":
        return None
    payload = raw.get("payload")
    cwd = payload.get("cwd") if isinstance(payload, dict) else None
    if not isinstance(cwd, str) or not cwd.startswith("/"):
        return None
    return _HOST_PROJECT_TO_ORG.get(_encode_project_cwd(cwd.rstrip("/") or "/"))


def _host_home_mount() -> Path | None:
    """The operator-home mount (:data:`HOST_HOME_MOUNT`) when present and
    distinct from this process's own home (natively the two roots are the
    same tree). Its transcripts are the operator's own pre-existing history,
    recorded under the host-canonical home (``AUTONOMY_HOST_HOME``)."""
    try:
        if not HOST_HOME_MOUNT.is_dir():
            return None
        if HOST_HOME_MOUNT.resolve() == Path.home().resolve():
            return None
    except OSError:
        return None
    return HOST_HOME_MOUNT


def _token_org_for_run(file_path: Path) -> str | None:
    """The org a launched session's token was minted for, for a transcript
    in its ``<data>/agent-runs/<session>[-YYYYMMDD-HHMMSS]/`` run dir. The session
    can write everything in that dir, ``.session_meta.json`` included, so
    its own ``org`` there is not believed when this record exists (E12)."""
    try:
        # The session's own run dir, directly under the data root: a session
        # can create agent-runs/<another session>/ inside its own output.
        parts = file_path.relative_to(DATA_ROOT / "agent-runs").parts
    except ValueError:
        return None
    if len(parts) < 2:
        return None
    name = re.sub(r"-\d{8}-\d{6}$", "", parts[0])
    from tools.dashboard.dao import auth_db

    return auth_db.org_for_session(name)


#: What :func:`_microvm_org_for_run` answers for a transcript that is not a
#: microvm session's (the resolution goes on).
NOT_MICROVM = object()


def _microvm_org_for_run(file_path: Path):
    """For a transcript in a microvm session's
    ``<data>/agent-runs/<session>-YYYYMMDD-HHMMSS/`` run dir: the org of
    Home's own session record (its workspace's organization), or None when
    the record names none -- and then the transcript is not ingested,
    never filed by a meta file there, which the guest controls
    (auto-2uxol.10, §11 P18). :data:`NOT_MICROVM` for any other file."""
    try:
        parts = file_path.relative_to(DATA_ROOT / "agent-runs").parts
    except ValueError:
        return NOT_MICROVM
    if len(parts) < 2:
        return NOT_MICROVM
    match = re.fullmatch(r"(.+)-\d{8}-\d{6}", parts[0])
    if match is None:
        return NOT_MICROVM
    from agents import workspace_settings
    from tools.dashboard.dao import dashboard_db

    name = match.group(1)
    row = dashboard_db.get_session(name)
    if not row or row.get("backend") != dashboard_db.BACKEND_MICROVM:
        return NOT_MICROVM
    try:
        org = workspace_settings.get_workspace(row.get("project") or "").graph_project
    except KeyError:
        org = None
    if not org:
        logger.warning("ingest: microvm session %s has no organization on its record "
                       "(workspace %r); its transcript is not ingested", name,
                       row.get("project"))
        return None
    return org


def session_target_org(file_path: Path | str, default: str | None = None) -> str | None:
    """Return the org slug a session file should land in, or ``None``.

    Resolution order:

    0. For a transcript in a launched session's run dir, the org its
       session token was minted for (:func:`_token_org_for_run`); for a
       microvm session's, which has no token, the org of Home's own
       session record (:func:`_microvm_org_for_run`).
    1. ``.session_meta.json`` near *file_path* (container sessions) —
       returns ``org`` (canonical, auto-nuupw).
    2. Claude-Code host project dir lookup
       (:data:`_HOST_PROJECT_TO_ORG`) — for bare host ``.jsonl`` files
       that have no meta alongside them.
    2b. A Codex rollout's recorded ``payload.cwd``, looked up in the same
       table (a rollout's directory is only a date).
    3. ``personal`` for any other transcript under the operator-home mount
       (:data:`HOST_HOME_MOUNT`): the operator's own history, filed where
       only they read it.
    4. *default*.

    The default is ``None`` so callers fail-closed (skip ingest) for
    sessions without org context, rather than silently routing to
    ``personal.db``.

    Helper for per-org DB write routing. Pure read; no mutation.
    """
    file_path = Path(file_path)
    from_token = _token_org_for_run(file_path)
    if from_token:
        return from_token
    from_record = _microvm_org_for_run(file_path)
    if from_record is not NOT_MICROVM:
        # A microvm session never falls through to a meta file: its
        # record's org, or not ingested at all (None).
        return from_record
    meta = _load_session_meta(file_path)
    from_meta = meta.get("org")
    if from_meta:
        return from_meta
    from_host = _org_from_host_project_path(file_path)
    if from_host:
        return from_host
    from_cwd = _org_from_codex_rollout_cwd(file_path)
    if from_cwd:
        return from_cwd
    mount = _host_home_mount()
    if mount is not None and file_path.is_relative_to(mount):
        return "personal"
    return default


def _open_db_for_session(
    file_path: Path, *, default_org: str | None = None,
) -> GraphDB | None:
    """Open the GraphDB that *file_path*'s session should write to.

    Returns ``None`` when the session has no resolvable org (no meta or
    meta lacking ``org``). The caller is expected
    to skip ingest in that case so an unscoped session can never be
    silently filed in ``personal.db``. ``None`` as well while the person has
    left its organization: nothing counts as filed, the transcript stays.
    """
    org = session_target_org(file_path, default=default_org)
    if org is None:
        return None
    try:
        return GraphDB(resolve_caller_db_path(org))
    except GraphDBMissing:
        return None


# Patterns for low-signal first-turn content that should NOT become a title.
_HANDSHAKE_RE = re.compile(r"\[dashboard\] confirming terminal link", re.IGNORECASE)
_IMAGE_PLACEHOLDER_RE = re.compile(r"^\s*\[Image #\d+\]\s*$", re.IGNORECASE)
_TASK_HEADER_RE = re.compile(r"^\s*#\s+Task:\s*", re.IGNORECASE)


def _is_low_signal_title(text: str) -> bool:
    """True if a candidate title is a placeholder/handshake we should skip."""
    if not text:
        return True
    if _IMAGE_PLACEHOLDER_RE.match(text):
        return True
    if _HANDSHAKE_RE.search(text):
        return True
    return False


def _lookup_dashboard_label(file_path: Path, session_uuid: str | None) -> str | None:
    """Return the user-set label from dashboard.db for a session, if any.

    Looks the session up by session_uuid first, then by jsonl_path. Tries
    both live and dead session tables. Best-effort: returns None on any
    error (DB missing, dashboard.db not initialised, etc.).
    """
    abs_path = str(file_path.resolve())
    try:
        from tools.dashboard.dao.dashboard_db import find_live_session, find_dead_session
        for finder in (find_live_session, find_dead_session):
            row = finder(session_uuid=session_uuid, file_path=abs_path)
            if row and (row.get("label") or "").strip():
                return row["label"].strip()
        return None
    except Exception:
        return None


def _lookup_bead_title(bead_id: str) -> str | None:
    """Best-effort lookup of a bead title from the beads (Dolt) DB.

    Legacy fallback only — dispatch sessions stamp ``bead_title`` into
    ``.session_meta.json`` at launch (see ``launch_session_cli.py``), so
    ``_derive_session_title`` reads that first and only reaches here for
    sessions launched before that field existed.

    Returns None if Dolt is unreachable or the bead does not exist.
    Cached per-call only — callers ingest one session at a time.
    """
    if not bead_id:
        return None
    try:
        from tools.dashboard.dao.beads import get_bead_title_priority
        info = get_bead_title_priority([bead_id]).get(bead_id)
        if info and info.get("title"):
            return info["title"].strip()
    except Exception:
        pass
    return None


def _derive_session_title(meta: dict, file_path: Path, session_meta: dict,
                          turns: list[dict]) -> str | None:
    """Pick the best human-readable title for a session source.

    Preference order:
    1. dashboard.db.tmux_sessions.label (the working title the user set)
    2. For dispatch/librarian: bead_id + bead title (joined from beads DB)
    3. tmux_name / container_name (matches what active cards show)
    4. First text turn that isn't an image placeholder or handshake
    """
    session_uuid = _grok_session_id(file_path)
    label = _lookup_dashboard_label(file_path, session_uuid)
    if label:
        return label

    bead_id = session_meta.get("bead_id")
    if bead_id:
        bead_title = session_meta.get("bead_title") or _lookup_bead_title(bead_id)
        if bead_title:
            return f"{bead_id}: {bead_title}"
        return bead_id

    container_name = session_meta.get("container_name")
    if container_name:
        return container_name

    for t in turns:
        if t.get("role") != "user" or t.get("shares_number"):
            continue
        content = (t.get("content") or "").strip()
        if not content or _is_low_signal_title(content):
            continue
        title = content[:80].replace("\n", " ").strip()
        if len(content) > 80:
            title += "…"
        return title

    return None


def _build_summary_meta(existing_meta: dict, parsed_meta: dict, file_path: Path,
                       session_meta: dict, current_size: int) -> dict:
    """Compose the metadata blob written on every (re)ingest.

    Preserves existing fields (so user-curated keys like `tags` survive),
    overwrites the summary fields the ingester owns.
    """
    out = dict(existing_meta) if existing_meta else {}
    _filed_once(out)
    out.update({
        "session_id": parsed_meta.get("session_id") or out.get("session_id") or _grok_session_id(file_path),
        "session_uuid": _grok_session_id(file_path),
        "model": parsed_meta.get("model") or out.get("model"),
        "total_input_tokens": parsed_meta.get("total_input_tokens", 0),
        "total_output_tokens": parsed_meta.get("total_output_tokens", 0),
        "total_turns": parsed_meta.get("total_turns", 0),
        "started_at": parsed_meta.get("started_at") or out.get("started_at"),
        "ended_at": parsed_meta.get("ended_at"),
        "file_size": current_size,
    })
    if parsed_meta.get("timers"):
        out["timers"] = _timers(out.get("timers"), parsed_meta["timers"])
    # Overlay session_meta fields (session_type, bead_id, etc.) — these are
    # immutable across the session lifetime, so write them every time in case
    # .session_meta.json appeared after first ingest.
    for key in ("type", "bead_id", "job_id", "job_type", "context_id",
                "container_name", "launched_at", "org", "graph_project", "graph_tags"):
        if key in session_meta:
            out[f"session_{key}" if key == "type" else key] = session_meta[key]
    return out


def _session_path_rewrites() -> list[tuple[str, str]]:
    """Container-mount → host-canonical prefix rewrites for session paths.

    A session trace is observed from different vantage points: an agent sees it
    under its container mounts, while the host sees the same file under the real
    repo/home. Rewriting to the host's canonical prefixes keeps ONE identity per
    session regardless of who observed it. Defaults derive from the running repo
    (``Path(__file__)``) and home (``Path.home()``), so a plain clone needs no
    configuration; the four AUTONOMY_* env vars override each side (see
    DEPLOY.md). Order matches the historical behaviour: home prefix first.
    """
    host_root = os.environ.get("AUTONOMY_HOST_ROOT") or str(_REPO_ROOT)
    host_home = os.environ.get("AUTONOMY_HOST_HOME") or str(Path.home())
    container_root = os.environ.get("AUTONOMY_CONTAINER_ROOT", "/workspace/repo")
    container_home = os.environ.get("AUTONOMY_CONTAINER_HOME", "/home/agent")

    def _slash(p: str) -> str:
        return p.rstrip("/") + "/"

    return [
        (_slash(container_home), _slash(host_home)),
        (_slash(container_root), _slash(host_root)),
        (_slash(str(HOST_HOME_MOUNT)), _slash(host_home)),
    ]


def _normalize_session_path(file_path: Path) -> str:
    """Canonicalize a session trace path to the host's absolute form.

    Rewrites container-mount prefixes to the host's repo/home so the same
    session ingested from inside a container and from the host resolves to one
    identity. With no env overrides the mapping derives from the running repo
    and home, so a fresh clone needs no configuration.
    """
    abs_path = str(file_path.resolve())
    for src, dst in _session_path_rewrites():
        abs_path = abs_path.replace(src, dst)
    return abs_path


def detect_session_format(file_path: Path) -> str:
    """Return the JSONL harness format for *file_path*."""
    session_meta = _load_session_meta(file_path)
    harness = str(session_meta.get("harness") or "").strip().lower()
    if harness == "codex":
        return "codex"
    if harness == "grok":
        return "grok"
    if harness == "claude":
        return "claude"
    if file_path.name.startswith("rollout-"):
        return "codex"
    if file_path.name == GROK_TRANSCRIPT_NAME:
        return "grok"
    try:
        with open_session_file(file_path, "r", encoding="utf-8") as f:
            first_line = f.readline().strip()
    except OSError:
        return "claude"
    if not first_line:
        return "claude"
    try:
        raw = json.loads(first_line)
    except json.JSONDecodeError:
        return "claude"
    payload = raw.get("payload") or {}
    if raw.get("type") == "session_meta" and isinstance(payload, dict):
        if payload.get("originator") == "codex-tui":
            return "codex"
    return "claude"


def _ingest_agentic_session(
    db: GraphDB,
    *,
    file_path: Path,
    abs_path: str,
    parser,
    default_model: str,
    existing_source: dict,
    session_meta: dict,
    force: bool,
) -> dict:
    """Append agentic-session turns onto an existing eager-created source.

    The dashboard's ``api_agent_action_dispatch`` (auto-pqgrl, Round 5)
    inserts a ``type='agentic'`` source row when the action launches.
    The agent's JSONL is later appended onto THAT row by this function
    rather than creating a fresh ``type='session'`` row by file_path.

    Differences from the generic session ingest path:

    * Source resolved by ``agentic_source_id`` from
      ``.session_meta.json``, not by ``file_path``.
    * Title is preserved (the dispatch endpoint set it to the action's
      label, e.g. "Update Title & Summary"); ``_derive_session_title``
      is intentionally NOT called.
    * ``file_path`` on the source row is left as-is (the dashboard
      stores ``agentic:<slug>`` there to keep the row uniquely
      addressable independent of the JSONL location).
    * Returns ``status='agentic_updated'`` so callers can distinguish
      this branch in logs.

    Mirrors the incremental-append logic of ``_ingest_text_session``'s
    "existing" branch — turns whose ``turn_number`` is greater than the
    current max are appended; older turns are skipped to keep the call
    idempotent.
    """
    source_id = existing_source["id"]
    current_size = file_path.stat().st_size
    existing_meta = (
        json.loads(existing_source["metadata"]) if existing_source.get("metadata") else {}
    )

    if not force:
        last_size = existing_meta.get("file_size", 0)
        if last_size and current_size == last_size:
            return {
                "status": "skipped",
                "source_id": source_id,
                "reason": "already up to date (agentic)",
            }

    meta, turns = parser(file_path)
    if not turns:
        return {
            "status": "skipped",
            "source_id": source_id,
            "reason": "no content turns found (agentic)",
        }

    max_turn = db.get_max_turn(source_id)
    new_turns = _dedup_new_turns(db, source_id, turns, max_turn)

    thoughts, derivations = _write_new_turns(
        db, source_id, new_turns, model=meta.get("model", default_model),
        persona_id=_ingest_persona(), session_id=Path(file_path).stem,
    )

    new_meta = _build_summary_meta(
        existing_meta, meta, file_path, session_meta, current_size,
    )
    db.update_source_summary(
        source_id,
        title=None,  # preserve dashboard-set title
        metadata=new_meta,
        last_activity_at=meta.get("ended_at") or existing_source.get("last_activity_at"),
    )
    db.commit()

    if not new_turns:
        return {
            "status": "agentic_refreshed",
            "source_id": source_id,
            "reason": "summary refreshed",
        }
    return {
        "status": "agentic_updated",
        "source_id": source_id,
        "session_id": meta["session_id"],
        "new_thoughts": len(thoughts),
        "new_derivations": len(derivations),
        "from_turn": max_turn + 1,
        "to_turn": turns[-1]["turn_number"],
    }


def _dedup_new_turns(
    db: GraphDB, source_id: str, turns: list[dict], max_turn: int,
) -> list[dict]:
    """Filter ``turns`` down to the ones genuinely new for ``source_id``.

    Three stages, all required:

    1. The coarse/cheap ``turn_number > max_turn`` filter. Still correct
       on its own for *finding* candidates — a renumbering can only ever
       shift turn numbers upward (entries that used to be dropped now get
       counted), so every genuinely-new turn still clears this bar — but
       it is NOT sufficient to exclude duplicates (see below).
    2. An identity filter dropping any candidate whose ``message_id``
       already exists among this source's thoughts/derivations (rows
       already committed from an earlier pass).
    3. A within-batch identity filter dropping any candidate whose
       ``message_id`` already appeared *earlier in this same batch*.

    Why stage 2 is needed (auto-cpg1x): ``turn_number`` is POSITIONAL, not
    a stable identity. W1's codex ``role='injected'`` change made
    previously-dropped noise ``user_message`` entries start consuming
    turn-number slots. A codex source ingested *before* that change and
    grown *after* it re-parses with every turn after the first noise
    entry shifted to a higher number — the positional cursor alone reads
    those shifted positions as new content and duplicates already-
    ingested turns (confirmed prod damage: source e26143b6-a08 duplicated
    turns 76-84). Codex ``message_id``s are content hashes (see
    ``_codex_message_id``), so a genuine duplicate collides exactly.

    Why stage 3 is needed (auto-4y579): stage 2 only ever compares against
    rows already committed to the DB — it has no way to catch two copies
    of the *same* event arriving in the *same* batch, before either has
    been written. A codex rollout can genuinely double-emit an event
    (~5ms apart, confirmed by raw-file grep on auto-0702-143334's
    rollout) — both copies parse to the same message_id, both clear
    stages 1 and 2 (neither is in the DB yet), and without stage 3 both
    would insert (source e26143b6-a08 turns 181/182, message_id
    codex-user:482480cedc6f0041). Stage 3 keeps the first occurrence in
    file order and drops the rest.

    A turn with no ``message_id`` (rare) has no identity to check and is
    trusted to the turn_number filter alone — unchanged from before this
    fix, and never deduped against itself even if several NULL-id turns
    land in one batch. This is also the at-least-once idempotency the
    tail-primary ``GraphAppender`` (W3) needs for crash-safe redelivery,
    so it reuses this exact function rather than reimplementing the
    check. Stage 2's DB round-trip and the UNIQUE(source_id, message_id)
    partial index (auto-4y579 migration) are defense-in-depth on top of
    this, not a substitute for it — the index catches what a future
    within-process caller might still get wrong; this function is what
    keeps a single call's own batch clean.
    """
    # A short message shares an earlier turn's number, so only its identity can
    # tell whether it is new. This also brings in the ones dropped before.
    candidates = [t for t in turns if t["turn_number"] > max_turn
                  or (t.get("shares_number") and t.get("message_id"))]
    if not candidates:
        return candidates
    existing_ids = {
        row["message_id"] for row in db.conn.execute(
            "SELECT message_id FROM thoughts WHERE source_id = ? AND message_id IS NOT NULL "
            "UNION SELECT message_id FROM derivations WHERE source_id = ? AND message_id IS NOT NULL",
            (source_id, source_id),
        ).fetchall()
    }
    deduped: list[dict] = []
    seen_in_batch: set[str] = set()
    for t in candidates:
        mid = t.get("message_id")
        if not mid:
            deduped.append(t)
            continue
        if mid in existing_ids or mid in seen_in_batch:
            continue
        seen_in_batch.add(mid)
        deduped.append(t)
    return deduped


def _ingest_persona() -> str | None:
    """The operator's one configured persona to stamp on ingested content.

    Read once per ingest by the callers and threaded through as the
    ``persona_id`` for every Thought/Derivation/Source. Fail-closed to None so
    a missing/unreadable persona never breaks ingestion.
    """
    try:
        from .org_ops import local_persona_pub
        return local_persona_pub()
    except Exception:
        return None


def _thought_before(db: GraphDB, source_id: str, turn: dict) -> str | None:
    """The operator's message a reply found late had followed, or None."""
    row = db.conn.execute(
        "SELECT id FROM thoughts WHERE source_id = ? AND role = 'user' "
        "AND (turn_number < ? OR (turn_number = ? AND created_at <= ?)) "
        "ORDER BY turn_number DESC, created_at DESC LIMIT 1",
        (source_id, turn["turn_number"], turn["turn_number"], turn.get("timestamp") or ""),
    ).fetchone()
    return row["id"] if row else None


def _write_new_turns(
    db: GraphDB, source_id: str, new_turns: list[dict], *, model: str | None,
    persona_id: str | None = None, session_id: str | None = None,
) -> tuple[list[Thought], list[Derivation], dict]:
    """Write a batch of new turns (thoughts/derivations/edges) onto
    an existing source. Shared by the full-reparse incremental path
    (``_ingest_text_session``'s existing branch) and the tail-primary
    ``GraphAppender`` (W3) — identical writes, identical role branching
    (compact_summary/injected/user/assistant), identical ``last_thought_id``
    threading for derivation→thought edges, so a tail-fed batch and a
    sweep-fed batch land byte-identical content regardless of which path
    got there first (the W3 soak's dedup guarantee depends on this).

    ``new_turns`` must already have been through ``_dedup_new_turns`` —
    this function does no deduping of its own beyond the message-id/turn-
    number identity SQLite enforces via each turn's own insert.

    Returns ``(thoughts, derivations)``. Caller owns the transaction
    (commit/rollback); this function only executes/queues writes on
    ``db.conn``.
    """
    thoughts: list[Thought] = []
    derivations: list[Derivation] = []
    if not new_turns:
        return thoughts, derivations

    last_thought_row = db.conn.execute(
        "SELECT id, turn_number FROM thoughts WHERE source_id = ? "
        "ORDER BY turn_number DESC, created_at DESC LIMIT 1",
        (source_id,)
    ).fetchone()
    last_thought_id = last_thought_row["id"] if last_thought_row else None
    last_thought_turn = (last_thought_row["turn_number"] or 0) if last_thought_row else 0

    for turn in new_turns:
        if turn["role"] == "compact_summary":
            t_meta = {"timestamp": turn.get("timestamp", "")}
            if turn.get("compact_metadata"):
                t_meta["compact_metadata"] = turn["compact_metadata"]
            t = Thought(
                source_id=source_id,
                content=turn["content"],
                role="compact_summary",
                turn_number=turn["turn_number"],
                message_id=turn.get("message_id"),
                metadata=t_meta,
                created_at=turn.get("timestamp") or now_iso(),
                persona_id=persona_id,
                session_id=session_id,
            )
            db.insert_thought(t)
            thoughts.append(t)
            continue

        if turn["role"] == "injected":
            # Codex operator briefs (W1 §12.3) — kept searchable via FTS
            # but role-filtered out of attention/title-probe like
            # compact_summary. No thread edge: these aren't part of the
            # user<->assistant exchange.
            t = Thought(
                source_id=source_id,
                content=turn["content"],
                role="injected",
                turn_number=turn["turn_number"],
                message_id=turn.get("message_id"),
                metadata={"timestamp": turn.get("timestamp", "")},
                created_at=turn.get("timestamp") or now_iso(),
                persona_id=persona_id,
                session_id=session_id,
            )
            db.insert_thought(t)
            thoughts.append(t)
            continue

        if turn["role"] == "user":
            t = Thought(
                source_id=source_id,
                content=turn["content"],
                turn_number=turn["turn_number"],
                message_id=turn.get("message_id"),
                metadata={"timestamp": turn.get("timestamp", "")},
                created_at=turn.get("timestamp") or now_iso(),
                persona_id=persona_id,
                session_id=session_id,
            )
            db.insert_thought(t)
            thoughts.append(t)
            # A short message found late is older than the last thought: a new
            # reply does not answer it.
            if turn["turn_number"] >= last_thought_turn:
                last_thought_id = t.id

        elif turn["role"] == "assistant":
            answers = last_thought_id
            if turn["turn_number"] < last_thought_turn:
                answers = _thought_before(db, source_id, turn)
            d = Derivation(
                source_id=source_id,
                thought_id=answers,
                content=turn["content"],
                model=model,
                turn_number=turn["turn_number"],
                message_id=turn.get("message_id"),
                metadata={"timestamp": turn.get("timestamp", "")},
                created_at=turn.get("timestamp") or now_iso(),
            )
            db.insert_derivation(d)
            derivations.append(d)

            if answers:
                db.insert_edge(Edge(
                    source_id=d.id, source_type="derivation",
                    target_id=answers, target_type="thought",
                    relation="responds_to",
                ))

    return thoughts, derivations


def _ingest_text_session(
    db: GraphDB,
    file_path: str | Path,
    *,
    parser,
    platform: str,
    default_model: str,
    force: bool = False,
) -> dict:
    """Shared ingest path for text-only JSONL session harnesses."""
    file_path = Path(file_path)
    abs_path = _normalize_session_path(file_path)

    # Content attribution stamped on every row this ingest writes. session_id is
    # the session's UUID (the JSONL transcript filename stem — or, for Grok,
    # the transcript directory); persona_id is the operator's one configured
    # persona. Read once, threaded through.
    session_uuid = _grok_session_id(file_path)
    persona_id = _ingest_persona()

    session_meta = _load_session_meta(file_path)

    # ── Agentic session routing (auto-gh2iv) ────────────────────
    # When .session_meta.json carries type='agentic' + agentic_source_id,
    # the source row was eager-created by the dashboard's
    # api_agent_action_dispatch endpoint at launch time. The ingest must
    # APPEND turns to that existing row — not create a new source —
    # so /graph/<agentic_source_id> renders the agent's work after
    # completion. The title is set by the dispatch endpoint (the
    # action's label) and must NOT be overwritten by _derive_session_title.
    if session_meta.get("type") == "agentic":
        agentic_source_id = session_meta.get("agentic_source_id")
        if agentic_source_id:
            existing_agentic = db.get_source(agentic_source_id)
            if existing_agentic is not None:
                return _ingest_agentic_session(
                    db,
                    file_path=file_path,
                    abs_path=abs_path,
                    parser=parser,
                    default_model=default_model,
                    existing_source=existing_agentic,
                    session_meta=session_meta,
                    force=force,
                )
            # If the source row doesn't exist yet (race / mismatched org),
            # fall through to the legacy create-by-file_path path so the
            # session content isn't dropped.

    existing = db.get_source_by_path(abs_path)

    current_size = file_path.stat().st_size
    if existing and not force:
        existing_meta = json.loads(existing["metadata"]) if existing["metadata"] else {}
        last_size = existing_meta.get("file_size", 0)
        if last_size and current_size == last_size:
            return {"status": "skipped", "source_id": existing["id"], "reason": "already up to date"}

    meta, turns = parser(file_path)

    if not turns:
        return {"status": "skipped", "source_id": existing["id"] if existing else None, "reason": "no content turns found"}

    if existing and force:
        db.delete_source(existing["id"])
        existing = None

    if existing:
        source_id = existing["id"]
        max_turn = db.get_max_turn(source_id)
        new_turns = _dedup_new_turns(db, source_id, turns, max_turn)

        thoughts, derivations = _write_new_turns(
            db, source_id, new_turns, model=meta.get("model", default_model),
            persona_id=persona_id, session_id=session_uuid,
        )

        existing_meta = json.loads(existing["metadata"]) if existing["metadata"] else {}
        new_meta = _build_summary_meta(existing_meta, meta, file_path, session_meta, current_size)
        # Title derivation runs at source creation only (W5) — incremental
        # passes leave the title column untouched (title=None here means
        # "don't SET it", not "set it to NULL" — see update_source_summary).
        # Dashboard label renames reach the title via write-through
        # (server.py's update_source_title), not by re-deriving here on
        # every tick. Passing the re-read existing["title"] instead would be
        # a read-modify-write race: write-through can rename the source
        # mid-pass (a big delta takes seconds to write) and this
        # update would then clobber the new title with the stale value.
        #
        # W2 exception: a source eager-created at session init (before any
        # JSONL content existed) has no title to preserve — it's None, not
        # yet-derived. The first pass that lands real content owes it one
        # derivation; every pass after that falls back to the W5 rule above
        # once existing["title"] is truthy.
        new_title = None
        if not existing.get("title") and existing_meta.get("eager"):
            new_title = _derive_session_title(meta, file_path, session_meta, turns)
        db.update_source_summary(
            source_id,
            title=new_title,
            metadata=new_meta,
            last_activity_at=meta.get("ended_at") or existing.get("last_activity_at"),
        )
        db.commit()

        if not new_turns:
            return {"status": "refreshed", "source_id": source_id, "reason": "summary refreshed"}

        return {
            "status": "updated",
            "source_id": source_id,
            "session_id": meta["session_id"],
            "new_thoughts": len(thoughts),
            "new_derivations": len(derivations),
            "from_turn": max_turn + 1,
            "to_turn": turns[-1]["turn_number"],
        }

    title = _derive_session_title(meta, file_path, session_meta, turns)
    source_meta = _build_summary_meta({}, meta, file_path, session_meta, current_size)

    source = Source(
        type="session",
        platform=platform,
        title=title,
        file_path=abs_path,
        metadata=source_meta,
        created_at=meta.get("started_at", now_iso()),
        last_activity_at=meta.get("ended_at") or meta.get("started_at") or now_iso(),
        persona_id=persona_id,
        session_id=session_uuid,
    )
    db.insert_source(source)

    thoughts = []
    derivations = []
    last_thought_id = None

    # The same in-batch dedup the incremental path runs: a source's first
    # batch can hold the CLI's double-write of one event, and inserting both
    # would drop the copy under UNIQUE(source_id, message_id) and leave the
    # next assistant turn pointing at a thought that was never stored.
    for turn in _dedup_new_turns(db, source.id, turns, 0):
        if turn["role"] == "compact_summary":
            t_meta = {"timestamp": turn.get("timestamp", "")}
            if turn.get("compact_metadata"):
                t_meta["compact_metadata"] = turn["compact_metadata"]
            t = Thought(
                source_id=source.id,
                content=turn["content"],
                role="compact_summary",
                turn_number=turn["turn_number"],
                message_id=turn.get("message_id"),
                metadata=t_meta,
                created_at=turn.get("timestamp") or now_iso(),
                persona_id=persona_id,
                session_id=session_uuid,
            )
            db.insert_thought(t)
            thoughts.append(t)
            continue

        if turn["role"] == "injected":
            # Codex operator briefs (W1 §12.3) — kept searchable via FTS but
            # role-filtered out of attention/title-probe like compact_summary.
            # No thread edge: these aren't part of the user<->assistant
            # exchange.
            t = Thought(
                source_id=source.id,
                content=turn["content"],
                role="injected",
                turn_number=turn["turn_number"],
                message_id=turn.get("message_id"),
                metadata={"timestamp": turn.get("timestamp", "")},
                created_at=turn.get("timestamp") or now_iso(),
                persona_id=persona_id,
                session_id=session_uuid,
            )
            db.insert_thought(t)
            thoughts.append(t)
            continue

        if turn["role"] == "user":
            t = Thought(
                source_id=source.id,
                content=turn["content"],
                turn_number=turn["turn_number"],
                message_id=turn.get("message_id"),
                metadata={"timestamp": turn.get("timestamp", "")},
                created_at=turn.get("timestamp") or now_iso(),
                persona_id=persona_id,
                session_id=session_uuid,
            )
            db.insert_thought(t)
            thoughts.append(t)
            last_thought_id = t.id

        elif turn["role"] == "assistant":
            d = Derivation(
                source_id=source.id,
                thought_id=last_thought_id,
                content=turn["content"],
                model=meta.get("model", default_model),
                turn_number=turn["turn_number"],
                message_id=turn.get("message_id"),
                metadata={"timestamp": turn.get("timestamp", "")},
                created_at=turn.get("timestamp") or now_iso(),
            )
            db.insert_derivation(d)
            derivations.append(d)

            if last_thought_id:
                db.insert_edge(Edge(
                    source_id=d.id, source_type="derivation",
                    target_id=last_thought_id, target_type="thought",
                    relation="responds_to",
                ))

    db.commit()
    return {
        "status": "ingested",
        "source_id": source.id,
        "session_id": meta["session_id"],
        "title": title,
        "thoughts": len(thoughts),
        "derivations": len(derivations),
        "model": meta.get("model"),
        "tokens": meta.get("total_input_tokens", 0) + meta.get("total_output_tokens", 0),
    }


def ingest_claude_code_session(
    db: GraphDB, file_path: str | Path, force: bool = False,
) -> dict:
    """Ingest a Claude Code JSONL session into the graph."""
    return _ingest_text_session(
        db,
        file_path,
        parser=parse_claude_code_session,
        platform="claude-code",
        default_model="claude-code",
        force=force,
    )


def ingest_codex_session(
    db: GraphDB, file_path: str | Path, force: bool = False,
) -> dict:
    """Ingest a Codex rollout JSONL session into the graph."""
    return _ingest_text_session(
        db,
        file_path,
        parser=parse_codex_session,
        platform="codex-cli",
        default_model="codex-cli",
        force=force,
    )


def ingest_grok_session(
    db: GraphDB, file_path: str | Path, force: bool = False,
) -> dict:
    """Ingest a Grok Build ``updates.jsonl`` session into the graph."""
    return _ingest_text_session(
        db,
        file_path,
        parser=parse_grok_session,
        platform="grok-build",
        default_model="grok-build",
        force=force,
    )


def ingest_session_file(
    db: GraphDB, file_path: str | Path, force: bool = False,
) -> dict:
    """Ingest a JSONL session file, routing by detected harness format."""
    path = Path(file_path)
    fmt = detect_session_format(path)
    if fmt == "codex":
        return ingest_codex_session(db, path, force=force)
    if fmt == "grok":
        return ingest_grok_session(db, path, force=force)
    return ingest_claude_code_session(db, path, force=force)


def refresh_session_source(source: dict) -> dict:
    """Best-effort refresh for one existing session source."""
    if source.get("type") != "session":
        return source

    source_id = str(source.get("id") or "").strip()
    home_org = str(source.get("org") or "").strip()
    file_path = str(source.get("file_path") or "").strip()
    if not source_id or not home_org or not file_path:
        return source

    jsonl_path = Path(file_path)
    if not jsonl_path.exists():
        return source

    try:
        current_size = jsonl_path.stat().st_size
        existing_meta = (
            json.loads(source.get("metadata") or "{}")
            if isinstance(source.get("metadata"), str)
            else (source.get("metadata") or {})
        )
    except (OSError, TypeError, ValueError):
        current_size = None
        existing_meta = {}
    if current_size is not None and existing_meta.get("file_size") == current_size:
        return source

    db = GraphDB.open_org_db(home_org, mode="rw")
    try:
        ingest_session_file(db, jsonl_path, force=False)
        refreshed = db.get_source(source_id) or source
        refreshed.setdefault("org", home_org)
        return refreshed
    finally:
        db.close()


def _ingest_session_routed(jsonl_file: Path, force: bool) -> dict:
    """Open the right per-org DB for *jsonl_file* and ingest.

    Separate from :func:`ingest_claude_code_session` so tests and explicit
    callers (single-session CLI, tests pinning ``GRAPH_DB``) keep passing
    a ``db`` handle. Batch entry points below call this helper so each
    session lands in the DB named by its own ``.session_meta.json``.

    Fail-closed: if the session has no resolvable org (missing meta or
    meta without ``org``), the file is skipped
    rather than dumped into ``personal.db``. This prevents the cross-org
    duplicates we got when re-ingest passes filed autonomy sessions
    twice — once routed correctly at session-end, once into personal
    on a later sweep that couldn't find the meta.
    """
    db = _open_db_for_session(jsonl_file)
    if db is None:
        return {"status": "skipped", "reason": "no org in meta"}
    try:
        return ingest_session_file(db, jsonl_file, force=force)
    finally:
        db.close()


def ingest_claude_code_project(
    db: GraphDB | None = None,
    project_path: str | Path = None,
    force: bool = False,
) -> list[dict]:
    """Ingest all Claude Code sessions for a project (or the current one).

    ``db=None`` (the norm) routes each session to its own per-org DB based
    on ``.session_meta.json``'s ``org``. Passing a ``db`` handle forces
    every session into that connection — legacy / test behaviour.
    """
    if project_path is None:
        # Default: this repo's Claude Code project dir, derived from the repo
        # root so it resolves correctly regardless of the operator's home.
        project_path = (
            Path.home() / ".claude" / "projects"
            / _encode_project_cwd(str(_REPO_ROOT))
        )
    project_path = Path(project_path)

    results = []
    for jsonl_file in sorted(project_path.glob("*.jsonl")):
        if db is None:
            result = _ingest_session_routed(jsonl_file, force)
        else:
            result = ingest_session_file(db, jsonl_file, force)
        result["file"] = str(jsonl_file)
        results.append(result)

    return results


def home_session_files() -> dict[Path, list[Path]]:
    """The operator's own conversations from their home, by the folder they
    are in: ``.claude/projects`` and ``.codex/sessions`` under the home mount.
    They are from before Autonomy or beside it, so only the operator's own
    request takes them in (``graph sessions --home``)."""
    host_home = _host_home_mount()
    if host_home is None:
        return {}
    projects, rollouts = host_home / ".claude" / "projects", host_home / ".codex" / "sessions"
    found = {projects: [f for d in sorted(projects.iterdir()) if d.is_dir() for f in sorted(d.glob("*.jsonl"))]
             if projects.is_dir() else [],
             rollouts: sorted(rollouts.rglob("*.jsonl")) if rollouts.is_dir() else []}
    return {folder: files for folder, files in found.items() if files}


def _scan_session_files() -> list[Path]:
    """Every session JSONL that Autonomy started, as a flat list.

    1. ~/.claude/projects/ — chatwith and terminal containers
    2. data/agent-runs/*/sessions/ — every node-launched session

    Never the operator's home: :func:`home_session_files`. (1) is the home of
    the container the dashboard runs in, as every installation does; a
    dashboard run as a process of the machine would find its person's there.

    Shared by :func:`ingest_all_claude_code` (legacy full-reparse sweep)
    and :func:`catch_up_sweep` (W4 manifest-driven sweep) so both agree
    on exactly what "the estate" means.
    """
    files: list[Path] = []

    projects_dir = Path.home() / ".claude" / "projects"
    if projects_dir.exists():
        for project_dir in sorted(projects_dir.iterdir()):
            if not project_dir.is_dir():
                continue
            files.extend(sorted(project_dir.glob("*.jsonl")))

    agent_runs_dir = DATA_ROOT / "agent-runs"
    if agent_runs_dir.exists():
        for run_dir in sorted(agent_runs_dir.iterdir()):
            if not run_dir.is_dir():
                continue
            sessions_dir = run_dir / "sessions"
            if not sessions_dir.is_dir():
                continue
            files.extend(f for f in sorted(sessions_dir.rglob("*.jsonl")) if is_session_file(f))

    return files


def ingest_all_claude_code(
    db: GraphDB | None = None, force: bool = False,
) -> list[dict]:
    """Ingest all Claude Code sessions across all projects.

    Org routing comes from each session's ``.session_meta.json``
    (``org`` field). Sessions launched
    via the autonomy infrastructure always carry meta; sessions without
    meta default to ``personal.db`` (auto-txg5.3 scopeless convergence).
    Passing an explicit ``db`` short-circuits routing — every session is
    written to that connection (legacy / test behaviour).

    Full-reparse sweep — opens a GraphDB per file regardless of whether
    it changed since the last pass. Superseded as the steady-state sweep
    by :func:`catch_up_sweep` (W4); kept for explicit ``--force`` full
    reparse and for callers that pass an explicit ``db`` (tests, single-
    connection legacy behavior).
    """
    results = []
    for jsonl_file in _scan_session_files():
        if db is None:
            result = _ingest_session_routed(jsonl_file, force)
        else:
            result = ingest_session_file(db, jsonl_file, force)
        result["file"] = str(jsonl_file)
        results.append(result)
    return results


def catch_up_sweep(*, force: bool = False, home: bool = False) -> dict:
    """Manifest-driven catch-up sweep (W4 §FS-4).

    Steady state (nothing changed since the last pass): scandir + stat
    only, comparing against ``ingest_manifest`` — zero ``GraphDB`` opens.
    Changed or new files are grouped by org and ingested with ONE
    ``GraphDB`` connection per org for the whole batch (org resolved
    once per file via :func:`session_target_org`, not re-resolved per
    write). Sealed rows (files this sweep no longer finds on disk — the
    session ended and nothing further will change) are skipped by future
    passes unless ``force=True``, which also unseals anything it
    successfully re-ingests.

    With *home* it takes in the operator's own conversations from their home
    and nothing else.

    This is the function ``/api/graph/sessions --all`` and the CLI's
    ``graph sessions --all`` call — the replacement for
    ``ingest_all_claude_code`` as the routine/timer-driven sweep.
    ``ingest_all_claude_code`` remains available for explicit full
    reparse and tests.

    Returns ``{"scanned", "unchanged", "changed", "sealed", "db_opens",
    "orgs_touched", "results"}``.
    """
    from tools.dashboard.dao.dashboard_db import (
        get_active_manifest_paths,
        get_manifest_entry,
        get_sealed_manifest_paths,
        seal_manifest_entry,
        upsert_manifest_entry,
    )

    files = [f for found in home_session_files().values() for f in found] if home else _scan_session_files()
    scanned_paths: set[str] = set()
    sealed_paths = get_sealed_manifest_paths()

    by_org: dict[str, list[Path]] = {}
    unchanged = 0

    for f in files:
        abs_path = _normalize_session_path(f)
        scanned_paths.add(abs_path)
        if not force and abs_path in sealed_paths:
            continue
        try:
            st = f.stat()
        except OSError:
            continue
        entry = get_manifest_entry(abs_path)
        if not force and entry and entry["size"] == st.st_size and entry["mtime"] == st.st_mtime:
            unchanged += 1
            continue
        org = session_target_org(f)
        if not org:
            continue
        by_org.setdefault(org, []).append(f)

    results: list[dict] = []
    db_opens = 0
    for org, org_files in by_org.items():
        try:
            db = GraphDB(resolve_caller_db_path(org))
        except GraphDBMissing:      # left: they are filed when it is here again
            continue
        db_opens += 1
        try:
            for f in org_files:
                try:
                    result = ingest_session_file(db, f, force=force)
                except OSError as exc:          # gone, or no file of its run any more: the others go on
                    result = {"status": "skipped", "reason": str(exc)}
                result["file"] = str(f)
                results.append(result)
                try:
                    st = f.stat()
                except OSError:
                    continue
                abs_path = _normalize_session_path(f)
                upsert_manifest_entry(
                    abs_path, size=st.st_size, mtime=st.st_mtime,
                    inode=getattr(st, "st_ino", None), org=org,
                    source_id=result.get("source_id"),
                    ingest_offset=st.st_size, state="active",
                )
        finally:
            db.close()

    # Seal manifest rows for files this pass no longer finds on disk —
    # the session's file went away (moved/deleted); nothing more will
    # ever change about it. Rows already sealed are left alone (no-op
    # UPDATE avoided).
    sealed = 0
    # Each pass speaks for the files it looks at: those of the home, or the rest.
    in_home = tuple(_normalize_session_path(HOST_HOME_MOUNT / d) + "/" for d in (".claude/projects", ".codex/sessions")) \
        if _host_home_mount() is not None else ()
    for stale_path in get_active_manifest_paths() - scanned_paths:
        if in_home and stale_path.startswith(in_home) != home:
            continue
        seal_manifest_entry(stale_path)
        sealed += 1

    return {
        "scanned": len(files),
        "unchanged": unchanged,
        "changed": sum(len(v) for v in by_org.values()),
        "sealed": sealed,
        "db_opens": db_opens,
        "orgs_touched": len(by_org),
        "results": results,
    }


# ── Status File Ingestion ────────────────────────────────────

def _extract_status_category(file_path: Path) -> str:
    """Extract the status category (active/complete/pending/archived/consolidated) from path."""
    parts = file_path.parts
    for p in reversed(parts):
        if p in ("active", "complete", "completed", "pending", "archived", "consolidated"):
            return p
    return "unknown"


def documents_at(path: str | Path) -> list[Path]:
    """The documents that *path* names: that markdown file, or those in that folder."""
    path = Path(path)
    if path.is_file():
        if path.suffix.lower() != ".md":
            raise ValueError(f"{path} is not a markdown document (.md)")
        return [path]
    if not path.is_dir():
        raise ValueError(f"{path} not found")
    patterns = ("**/TOOL.md", "**/CLAUDE.md", "**/README.md", "**/ABOUT.md", "**/docs/**/*.md")
    return list(dict.fromkeys(f for pattern in patterns for f in sorted(path.glob(pattern)) if f.is_file()))


def ingest_doc_file(db: GraphDB, file_path: str | Path, force: bool = False) -> dict:
    """Ingest a documentation markdown file (TOOL.md, CLAUDE.md, README.md) as a searchable source."""
    abs_path = str(Path(file_path).resolve())
    return ingest_document(db, abs_path, Path(abs_path).read_text(encoding="utf-8", errors="replace"), force)


def ingest_document(db: GraphDB, abs_path: str, text: str, force: bool = False) -> dict:
    """Ingest the document *text*, known by *abs_path*, its place where it was
    read. That is a name here: nothing is opened."""
    file_path = Path(abs_path)
    existing = db.get_source_by_path(abs_path)
    if existing and existing["type"] != "docs":
        return {"status": "skipped", "reason": "something else goes by that name"}
    if existing and not force:
        return {"status": "skipped", "source_id": existing["id"], "reason": "already ingested"}
    if existing:
        db.delete_source(existing["id"])

    if len(text.strip()) < 10:
        return {"status": "skipped", "reason": "empty file"}

    # Title from first heading or filename
    title_match = re.match(r"^#\s+(.+)", text)
    title = title_match.group(1).strip() if title_match else file_path.name

    source = Source(
        type="docs",
        platform="local",
        title=title,
        file_path=abs_path,
        metadata={"filename": file_path.name, "authorship": "human"},
        created_at=now_iso(),
    )
    db.insert_source(source)

    # Split on ## headings to create one thought per section
    sections = re.split(r"\n(?=## )", text.strip())
    if len(sections) == 1:
        # No ## headings — split on blank-line-separated blocks
        sections = re.split(r"\n{3,}", text.strip())
    sections = [s.strip() for s in sections if s.strip() and len(s.strip()) > 10]

    thoughts = []

    for i, section in enumerate(sections):
        t = Thought(
            source_id=source.id,
            content=section,
            role="user",
            turn_number=i + 1,
        )
        db.insert_thought(t)
        thoughts.append(t)

    db.commit()
    return {
        "status": "ingested",
        "source_id": source.id,
        "title": title,
        "thoughts": len(thoughts),
    }


def ingest_status_file(db: GraphDB, file_path: str | Path, authorship: str = "mixed", force: bool = False) -> dict:
    """Ingest a status markdown file into the graph."""
    file_path = Path(file_path)
    abs_path = str(file_path.resolve())

    existing = db.get_source_by_path(abs_path)
    if existing and not force:
        return {"status": "skipped", "source_id": existing["id"], "reason": "already ingested"}
    if existing:
        db.delete_source(existing["id"])

    text = file_path.read_text(encoding="utf-8", errors="replace")
    if len(text.strip()) < 10:
        return {"status": "skipped", "reason": "empty file"}

    category = _extract_status_category(file_path)

    # Try to extract date from filename (common patterns: 20251024_000659_NAME.md or 2026-01-14-name.md)
    fname = file_path.stem
    date_match = re.match(r"(\d{4})(\d{2})(\d{2})", fname) or re.match(r"(\d{4})-(\d{2})-(\d{2})", fname)
    created_at = None
    if date_match:
        y, m, d = date_match.groups()
        created_at = f"{y}-{m}-{d}T00:00:00Z"

    # Title from first heading or filename
    title_match = re.match(r"^#\s+(.+)", text)
    title = title_match.group(1).strip() if title_match else fname.replace("_", " ")

    source = Source(
        type="status",
        platform="local",
        title=title,
        file_path=abs_path,
        metadata={"category": category, "filename": file_path.name, "authorship": authorship},
        created_at=created_at or now_iso(),
    )
    db.insert_source(source)

    # Split into sections on ## headings, or paragraph blocks
    sections = re.split(r"\n(?=## )", text.strip())
    if len(sections) == 1:
        sections = re.split(r"\n{3,}", text.strip())
    sections = [s.strip() for s in sections if s.strip() and len(s.strip()) > 10]

    thoughts = []

    for i, section in enumerate(sections):
        t = Thought(
            source_id=source.id,
            content=section,
            role="user",
            turn_number=i + 1,
        )
        db.insert_thought(t)
        thoughts.append(t)

    db.commit()
    return {
        "status": "ingested",
        "source_id": source.id,
        "title": title,
        "category": category,
        "thoughts": len(thoughts),
    }


def ingest_status_dir(db: GraphDB, dir_path: str | Path, authorship: str = "mixed", force: bool = False) -> list[dict]:
    """Recursively ingest all status markdown files under a directory."""
    dir_path = Path(dir_path)
    results = []

    for md_file in sorted(dir_path.rglob("*.md")):
        result = ingest_status_file(db, md_file, authorship=authorship, force=force)
        result["file"] = str(md_file)
        results.append(result)

    return results


# ── Git Commit Ingestion ─────────────────────────────────────

def parse_git_log(repo_path: Path, since: str | None = None) -> list[dict]:
    """Parse git log into structured commits."""
    cmd = [
        "git", "-C", str(repo_path), "log",
        "--format=%H%x00%an%x00%ae%x00%aI%x00%s%x00%b%x1e",
    ]
    if since:
        cmd.append(f"--since={since}")

    result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if result.returncode != 0:
        return []

    commits = []
    for entry in result.stdout.split("\x1e"):
        entry = entry.strip()
        if not entry:
            continue
        parts = entry.split("\x00")
        if len(parts) < 5:
            continue
        commits.append({
            "hash": parts[0],
            "author": parts[1],
            "email": parts[2],
            "date": parts[3],
            "subject": parts[4],
            "body": parts[5].strip() if len(parts) > 5 else "",
        })

    return commits


def ingest_git_commits(
    db: GraphDB, repo_path: str | Path,
    since: str | None = None, force: bool = False,
) -> dict:
    """Ingest git commit history as a source with thoughts."""
    repo_path = Path(repo_path).resolve()
    # Use repo path as the source file_path for dedup
    source_key = f"git:{repo_path}"

    existing = db.get_source_by_path(source_key)

    commits = parse_git_log(repo_path, since=since)
    if not commits:
        return {"status": "skipped", "reason": "no commits found"}

    if existing and not force:
        # Incremental: check if we have new commits
        existing_meta = json.loads(existing["metadata"]) if existing["metadata"] else {}
        last_hash = existing_meta.get("latest_hash")
        if last_hash:
            new_commits = []
            for c in commits:
                if c["hash"] == last_hash:
                    break
                new_commits.append(c)
            if not new_commits:
                return {"status": "skipped", "source_id": existing["id"], "reason": "already up to date"}
            commits = new_commits
        else:
            # First incremental run — skip, already ingested
            return {"status": "skipped", "source_id": existing["id"], "reason": "already ingested"}

    if existing and force:
        db.delete_source(existing["id"])
        existing = None

    if not existing:
        source = Source(
            type="git-log",
            platform="git",
            title=f"Git log: {repo_path.name}",
            file_path=source_key,
            metadata={
                "repo_path": str(repo_path),
                "latest_hash": commits[0]["hash"],
                "commit_count": len(commits),
            },
            created_at=commits[-1]["date"] if commits else now_iso(),
        )
        db.insert_source(source)
        source_id = source.id
    else:
        source_id = existing["id"]
        # Update latest hash
        existing_meta = json.loads(existing["metadata"]) if existing["metadata"] else {}
        existing_meta["latest_hash"] = commits[0]["hash"]
        existing_meta["commit_count"] = existing_meta.get("commit_count", 0) + len(commits)
        db.update_source_metadata(source_id, existing_meta)

    thoughts = []

    # Commits are newest-first from git log; reverse for chronological turn numbering
    base_turn = db.get_max_turn(source_id) if existing else 0
    for i, commit in enumerate(reversed(commits)):
        content = f"**{commit['subject']}**"
        if commit["body"]:
            content += f"\n\n{commit['body']}"
        content += f"\n\n_commit {commit['hash'][:12]} by {commit['author']} on {commit['date'][:10]}_"

        t = Thought(
            source_id=source_id,
            content=content,
            role="user",
            turn_number=base_turn + i + 1,
            message_id=commit["hash"],
            metadata={"author": commit["author"], "date": commit["date"]},
        )
        db.insert_thought(t)
        thoughts.append(t)

    db.commit()
    return {
        "status": "ingested" if not existing else "updated",
        "source_id": source_id,
        "commits": len(commits),
        "repo": str(repo_path),
    }
