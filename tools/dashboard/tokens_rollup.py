"""The durable half of the token ledger: one settled row per day per machine.

``token_usage`` (auto-pbrhs) records each billed call on this machine, but it is
a node-local operational store that nothing replicates. This module turns it
into a durable, fleet-visible record of spend per day.

The split is deliberate and was settled with the operator (design
graph://d6744fce-929, correction comment 535785ea-d7a):

* The live counter stays local and unsynchronised. It is written on every drain
  acknowledgement, several times a minute per session, and Settings is not a
  write-hot store.
* A day is promoted into Settings when it closes, and again only if its
  totals change afterwards -- a backfill, or a session whose transcript was
  read late. Each write is the whole day recomputed from the calls, so a
  rewrite corrects the row and can never replace it with a part of the day.
  (The counter-and-watermark settler this replaces rewrote a day with only the
  sessions that turned up after its first write: 65 of 99 rows, 2026-11-05.)

Promoting on close rather than on a timer is the point. ``personal.db``
replicates across the operator's fleet, and
``tools/graph/schemas/fleet_sync_telemetry.py`` rejects the alternative in as
many words: a high-frequency row in the personal store "would turn observation
into more replicated work and create a feedback loop". A settled row is written
when its day closes and touched again only to correct it, the discipline
``tools/network/accounting/rollups.py`` enforces for its own tiers.

Each machine writes only its own rows, so there is no merge and no lost update:
the machine is part of the key, and a reader sums across machines.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import logging
from typing import Any, Callable

from tools.graph.schemas.registry import (
    publication_band,
    home,
    SchemaValidationError,
    SettingSchema,
    field,
    keyed_per_entity,
)

logger = logging.getLogger(__name__)

TOKENS_ROLLUP_SET_ID = "dashboard.tokens.rollup"
TOKENS_ROLLUP_SCHEMA_REVISION = 1

#: The operator's own store, like every other row about the operator's own
#: accounts. It replicates across the operator's OWN fleet and never onto
#: another user's machine, which is exactly the reach a spend record needs.
#: ``machine`` would have been wrong: it replicates nowhere, so it could not
#: back a fleet-wide view at all.
TOKENS_ROLLUP_ORG = "personal"

#: The counters carried per entry: ``dashboard_db.USAGE_COMPONENTS`` plus
#: ``turns``, the number of billed calls. Components rather than one total: an input token, a
#: cache write and a cache read are priced an order of magnitude apart, so a
#: single number could not be turned back into money.
ENTRY_COUNTERS = (
    "input_tokens",
    "cache_creation_tokens",
    "cache_read_tokens",
    "output_tokens",
    "turns",
)

#: Who pays for a call. Entries of different payers are never added together.
PAYERS = ("plan", "api", "local")

#: Days rewritten in one pass, newest first. When a change touches every past
#: day, as naming the use of earlier calls did, they are sent over hours, not
#: all at once: each is a replicated write.
MAX_DAYS_PER_PASS = 20

#: Calls from sessions whose launch recorded no credential. They are counted
#: under their own bucket rather than attributed to an account that may not
#: have served them.
UNATTRIBUTED_ACCOUNT = "unattributed"


# NOTE: deliberately NO @cache(ttl=...). The decorator stamps an expiry and
# `cache_gc` really does delete, but nothing triggers that sweep on this
# platform -- measured 2026-09-08, with rows from a retired set still resident
# four months past their expiry (bead auto-r95da). Declaring a lifetime here
# would claim a retention that does not happen. Retention is explicit instead:
# fold a closed month into a monthly row, then drop the dailies with
# `settings_ops.remove_settings_by_key_prefix`.
@publication_band(max="raw")
@home(TOKENS_ROLLUP_ORG)
@keyed_per_entity(key_strategy="day:machine_id")
class DashboardTokensRollupV1(SettingSchema):
    """One settled day of token spend, as observed by one machine.

    Key: ``<YYYY-MM-DD>:<machine_id>``, the UTC day and this machine's 64-hex
    identity.

    The day leads because prefixes read left to right: ``2026-09-`` selects a
    month and ``2026-`` a year, so a date window is one or two queries rather
    than a scan of every day ever recorded. Reverse the segments and every
    date question becomes a full-set read.

    The machine is in the key because ``personal.db`` replicates. If every
    machine wrote the same day key, each flush would clobber the others and
    the fleet total would be whichever machine wrote last. Disjoint keys mean
    nothing has to merge, and a reader sums across machines.

    Neither key segment is repeated in the payload; readers recover both from
    the member key.
    """

    set_id = TOKENS_ROLLUP_SET_ID
    schema_revision = TOKENS_ROLLUP_SCHEMA_REVISION

    flushed_at: str = field(
        required=True,
        description=(
            "ISO-8601 instant this day was settled. Provenance for the write, "
            "not a date dimension -- the day itself is the key."
        ),
    )
    entries: list = field(
        required=True,
        description=(
            "Flat records of spend, one per (organization, account, model, "
            "use, payer) seen that day. 'use' is the kind of work, and is left "
            "out when no call said. 'paid_by' is plan, api or local; an entry "
            "without it is from before the others were recorded and is plan. "
            "An api entry has 'cost_usd', what the provider reported, and "
            "'cost_unknown', its calls that reported none. Never add entries "
            "of different payers into one number. Organization, account and model are content, not "
            "addressing: no read fetches one account's single day directly, "
            "and lifting them into the key would multiply the row count for a "
            "lookup nobody performs. NOTE for readers: account may be the "
            "literal string 'unattributed', which is a real bucket and not a "
            "null -- those sessions launched without recording a credential, "
            "so their spend is genuine but cannot be charged to an account "
            "(bead auto-7fm71). Render it as its own row; never coalesce it "
            "into another account and never drop it."
        ),
    )

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        entries = payload.get("entries")
        if not isinstance(entries, list):
            raise SchemaValidationError(
                f"{cls.__name__}: 'entries' must be a list"
            )
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                raise SchemaValidationError(
                    f"{cls.__name__}: entries[{index}] must be an object"
                )
            for name in ("org", "account", "model"):
                if not isinstance(entry.get(name), str) or not entry[name]:
                    raise SchemaValidationError(
                        f"{cls.__name__}: entries[{index}].{name} must be a "
                        f"non-empty string"
                    )
            for name in ENTRY_COUNTERS:
                value = entry.get(name)
                if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                    raise SchemaValidationError(
                        f"{cls.__name__}: entries[{index}].{name} must be a "
                        f"non-negative integer"
                    )
            if entry.get("paid_by", "plan") not in PAYERS:
                raise SchemaValidationError(
                    f"{cls.__name__}: entries[{index}].paid_by must be one of {list(PAYERS)}")
            if "use" in entry and (not isinstance(entry["use"], str) or not entry["use"]):
                raise SchemaValidationError(
                    f"{cls.__name__}: entries[{index}].use must be a non-empty string")
            cost = entry.get("cost_usd", 0.0)
            if isinstance(cost, bool) or not isinstance(cost, (int, float)) or cost < 0:
                raise SchemaValidationError(
                    f"{cls.__name__}: entries[{index}].cost_usd must be a number, not negative")
            if "sessions" in entry:
                value = entry["sessions"]
                if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                    raise SchemaValidationError(
                        f"{cls.__name__}: entries[{index}].sessions must be a "
                        f"positive integer"
                    )


def make_rollup_key(day: str, machine_id: str) -> str:
    return f"{day}:{machine_id}"


def day_of(moment: datetime) -> str:
    """The UTC day a moment falls in, as the key's leading segment."""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d")


def day_entries(day: str, *, conn: Any) -> list[dict[str, Any]]:
    """One UTC day's entries from ``token_usage``: one record per
    (organization, account, model, use, payer), in a stable order."""
    rows = conn.execute(
        "SELECT COALESCE(org, 'unknown') AS org,"
        "       COALESCE(NULLIF(account, ''), ?) AS account,"
        "       COALESCE(NULLIF(model, ''), 'unknown') AS model,"
        "       SUM(input_tokens), SUM(cache_creation_tokens),"
        "       SUM(cache_read_tokens), SUM(output_tokens),"
        "       COUNT(*), COUNT(DISTINCT NULLIF(tmux_name, '')),"
        "       COALESCE(use, '') AS use, paid_by, SUM(cost_usd), SUM(cost_usd IS NULL)"
        "  FROM token_usage"
        " WHERE kind = 'usage' AND at >= CAST(strftime('%s', ?) AS INTEGER) AND at < CAST(strftime('%s', ?, '+1 day') AS INTEGER)"
        " GROUP BY 1, 2, 3, use, paid_by ORDER BY 1, 2, 3, 10, 11",
        (UNATTRIBUTED_ACCOUNT, day, day),
    ).fetchall()
    entries: list[dict[str, Any]] = []
    for (org, account, model, inp, cw, cr, out, turns, sessions, use, paid_by, cost,
         unknown) in rows:
        entries.append({
            "org": org, "account": account, "model": model,
            "input_tokens": int(inp), "cache_creation_tokens": int(cw),
            "cache_read_tokens": int(cr), "output_tokens": int(out),
            "turns": int(turns), **({"sessions": int(sessions)} if sessions else {}),
            **({"use": use} if use else {}), "paid_by": paid_by,
            **({"cost_usd": round(float(cost or 0.0), 6), "cost_unknown": int(unknown)} if paid_by == "api" else {}),
        })
    return entries


def _digest(entries: list[dict[str, Any]]) -> str:
    return hashlib.sha256(json.dumps(entries, sort_keys=True).encode()).hexdigest()


def machine_identity() -> str | None:
    """This machine's 64-hex id, or None if it has none yet.

    Read through ``machine_boot`` in the process that owns the live machine
    store. A session container reading its own store gets None, which is a
    seat artifact rather than an absent identity -- the same class of mistake
    as reading credential rows from a container's empty personal store.
    """
    try:
        from tools.network import machine_boot
        return machine_boot.machine_id(org="machine")
    except Exception:
        logger.exception("tokens rollup: machine identity unavailable")
        return None


def promote_closed_days(
    *,
    now: datetime | None = None,
    conn: Any = None,
    upsert_by_key: Callable[..., Any] | None = None,
    machine_id: str | None = None,
) -> list[str]:
    """Write each closed day whose totals differ from what was last written.

    Only days a call was added to or corrected in since are read again
    (``token_usage_settled.touched``, counted by the database itself), so a pass
    doesn't get slower with the ledger. The digest of what was written is kept
    beside it, so a day that comes out the same is not a replicated write. A digest
    is stored only after its row is accepted: a failed write is re-sent next
    tick. Returns the days written.

    Deliberately not gated on operator idleness -- a day must settle whether
    or not anyone is watching -- and deliberately not gated on the Fleet
    singular-ownership check, because every machine settles its OWN rows and
    a gate would silently drop the others' spend.
    """
    now = now or datetime.now(timezone.utc)
    machine_id = machine_id or machine_identity()
    if not machine_id:
        logger.debug("tokens rollup: no machine identity yet; nothing settled")
        return []
    if conn is None:
        from tools.dashboard.dao import dashboard_db
        conn = dashboard_db.get_conn()
    upsert_by_key = upsert_by_key or _default_upsert
    touched = conn.execute("SELECT day, digest, touched FROM token_usage_settled WHERE touched > 0 AND day < ? ORDER BY day DESC", (day_of(now),)).fetchall()
    flushed_at = now.astimezone(timezone.utc).replace(
        microsecond=0).isoformat().replace("+00:00", "Z")
    written: list[str] = []
    # Done only if nothing came meanwhile: else the day is read once more next time.
    done = "UPDATE token_usage_settled SET digest = ?, touched = CASE WHEN touched = ? THEN 0 ELSE touched END WHERE day = ?"
    for day, before, seen in touched:
        entries = day_entries(day, conn=conn)
        digest = _digest(entries)
        if before == digest or not (entries or before):
            conn.execute(done, (before, seen, day))
            conn.commit()
            continue
        if len(written) == MAX_DAYS_PER_PASS:
            break
        upsert_by_key(
            TOKENS_ROLLUP_SET_ID,
            TOKENS_ROLLUP_SCHEMA_REVISION,
            make_rollup_key(day, machine_id),
            {"flushed_at": flushed_at, "entries": entries},
            org=TOKENS_ROLLUP_ORG,
            state="raw",
        )
        conn.execute(done, (digest, seen, day))
        conn.commit()
        written.append(day)
        logger.info(
            # Ellipsis on purpose: the KEY carries the full 64-hex id, and a bare
            # 12-char prefix here reads like a different value to anyone comparing
            # the log against the row by eye.
            "tokens rollup: settled %s for machine %s… (%d entries, %d calls)",
            day, machine_id[:12], len(entries),
            sum(int(e.get("turns") or 0) for e in entries),
        )
    return written


def _default_upsert(*args: Any, **kwargs: Any) -> Any:
    from tools.graph import ops as graph_ops
    return graph_ops.upsert_by_key(*args, **kwargs)
