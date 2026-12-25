"""The dollar accounts and their last readings, as Settings rows, and how a
reading is taken (tools.dashboard.billing)."""
from __future__ import annotations

import logging
import time
from typing import Any, Callable

from tools.dashboard import billing
from tools.graph.schemas.registry import SchemaValidationError, SettingSchema, field, home, keyed_per_entity, publication_band

logger = logging.getLogger(__name__)

ACCOUNT_SET_ID, READING_SET_ID, REVISION, ORG = "dashboard.billing.account", "dashboard.billing.reading", 1, "personal"
#: A company is asked this often at most.
FRESH_S = 15 * 60
#: Unchanged figures get a new time this often: each write goes to all machines.
SAME_S = 3600


@publication_band(max="raw")
@home(ORG)
@keyed_per_entity(key_strategy="account")
class DashboardBillingAccountV1(SettingSchema):
    """One account at a company that is paid in dollars.

    Key: a short name for it, chosen once. Without a row for a company nothing
    is asked of it, except where its key is in use already (``implied``).
    """

    set_id = ACCOUNT_SET_ID
    schema_revision = REVISION

    provider: str = field(required=True, enum=sorted(billing.PROVIDERS), description="The company, as billing.PROVIDERS names it.")
    credential: str = field(required=True, description="The NAME of its key in the vault, never the key. Only the dashboard opens it.")
    label: str = field(required=False, description="What tells it from another account at the same company.")
    credit_usd: float = field(required=False, description="The credit that is given anew each month, where the company doesn't report a balance.")
    credit_day: int = field(required=False, description="The day of the month it is given anew, 1 to 28.")

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        credit, day = payload.get("credit_usd"), payload.get("credit_day")
        if (credit is None) != (day is None) or credit is not None and (credit <= 0 or not 1 <= day <= 28):
            raise SchemaValidationError(f"{cls.__name__}: a credit needs dollars above 0 and a day from 1 to 28")


@publication_band(max="raw")
@home(ORG)
@keyed_per_entity(key_strategy="account")
class DashboardBillingReadingV1(SettingSchema):
    """The last figures of one account. Key: the account's.

    Written by the one machine that takes the plan readings. A read that fails
    leaves the figures and their time as they were and says so in ``trouble``.
    """

    set_id = READING_SET_ID
    schema_revision = REVISION

    as_of: int = field(required=False, description="When the figures were read, in epoch seconds; None when they never were.")
    today: dict = field(required=False, description="Spent today, by the company's day.")
    month: dict = field(required=False, description="Spent this month.")
    limit: dict = field(required=False, description="What the company lets this key spend.")
    left_of_limit: dict = field(required=False, description="What is left of the limit.")
    balance: dict = field(required=False, description="What is left of what was paid or given beforehand.")
    every: str = field(required=False, description="How often limit or credit begin anew: daily, weekly, monthly.")
    resets_at: str = field(required=False, description="When they do next, ISO 8601.")
    limit_by: str = field(required=False, description="What sets the limit, in the company's words.")
    trouble: dict = field(required=False, description="{since, why}: since when it can't be read; why is 'refused' or 'failed'.")

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        for name in billing.FIGURES:
            value = payload.get(name) if isinstance(payload, dict) else None
            if value is not None and (not isinstance(value, dict) or set(value) != {"usd", "from"} or isinstance(value["usd"], bool)
                                      or not isinstance(value["usd"], (int, float)) or value["from"] not in (billing.REPORTED, billing.ESTIMATED)):
                raise SchemaValidationError(f"{cls.__name__}: {name!r} must be {{usd, from: reported | estimated}} or null")


def _rows(set_id: str) -> dict[str, dict[str, Any]]:
    from tools.graph import settings_ops
    return {m.key: m.payload for m in settings_ops.read_set(set_id, org=ORG, peers=[]).members if isinstance(m.payload, dict)}


def accounts() -> dict[str, dict[str, Any]]:
    """Every account by its key: the rows, and for a company without one the
    key that is in use there already."""
    out = {key: row for key, row in _rows(ACCOUNT_SET_ID).items() if row.get("provider") in billing.PROVIDERS}
    for name in billing.PROVIDERS:
        if any(a["provider"] == name for a in out.values()):
            continue
        implied = getattr(billing.provider(name), "implied", None)
        credential = implied() if implied else None
        if credential:
            out[name] = {"provider": name, "credential": credential}
    return out


def readings() -> dict[str, dict[str, Any]]:
    return _rows(READING_SET_ID)


def _open(credential: str) -> str | None:
    from agents.session_launcher import _resolve_credential
    try:
        return _resolve_credential(credential)
    except Exception as exc:  # noqa: BLE001 — never format it: it may name the value
        logger.warning("billing: a key could not be opened (%s)", type(exc).__name__)
        return None


def take(key: str, account: dict[str, Any], last: dict[str, Any] | None, *, now: float, upsert_by_key: Callable[..., Any],
         opened: Callable[[str], str | None] = _open) -> dict[str, Any] | None:
    """Read one account and keep what it says. None when nothing new was read:
    it is too soon, or its key can't be opened just now."""
    last = last or {}
    module, trouble = billing.provider(account["provider"]), last.get("trouble")
    if not trouble and last.get("as_of") and 0 <= now - last["as_of"] < FRESH_S:
        return None
    secret = opened(account["credential"])
    if not secret:
        return None

    def keep(payload: dict[str, Any]) -> None:
        payload = {k: v for k, v in payload.items() if v is not None}
        same = {k: v for k, v in payload.items() if k != "as_of"} == {k: v for k, v in last.items() if k != "as_of" and v is not None}
        if not same or (payload.get("as_of") or 0) - (last.get("as_of") or 0) >= SAME_S:
            upsert_by_key(READING_SET_ID, REVISION, key, payload, org=ORG, state="raw")
    try:
        got = {**module.read(secret, account=account, now=now), "as_of": int(now)}
    except billing.Failed as exc:
        why = "refused" if isinstance(exc, billing.Refused) else "failed"
        logger.warning("billing: %s was not read: %s", key, exc)
        keep({**last, "trouble": {"since": (trouble or {}).get("since") or int(now), "why": why}})
        return None
    keep(got)
    return got


def tick(*, updated_at: str, upsert_by_key: Callable[..., Any], now: float | None = None, opened: Callable[[str], str | None] = _open) -> None:
    """One pass over all accounts. Never raises, and one that fails leaves the
    others alone."""
    now = time.time() if now is None else now
    try:
        known, last = accounts(), readings()
    except Exception:  # noqa: BLE001
        logger.exception("billing: the accounts could not be read")
        return
    for key, account in sorted(known.items()):
        try:
            got = take(key, account, last.get(key), now=now, upsert_by_key=upsert_by_key, opened=opened)
            after = getattr(billing.provider(account["provider"]), "after", None)
            if got is not None and after is not None:
                after(got, updated_at=updated_at, upsert_by_key=upsert_by_key)
        except Exception:  # noqa: BLE001
            logger.exception("billing: %s was not read", key)


# ---- for whoever shows them ----------------------------------------------------

def _last(key: str, account: dict[str, Any], seen: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    """An account's last reading; before its first one, what the company's
    module still knows from the time before there were accounts."""
    if key in seen:
        return seen[key]
    before = getattr(billing.provider(account["provider"]), "before", None)
    return before() if before else None


def read_at() -> dict[str, float]:
    """When each company's figures were read, where one account has them: to be
    set beside what the ledger recorded up to then."""
    seen = readings()
    of: dict[str, list[float]] = {}
    for key, account in accounts().items():
        of.setdefault(account["provider"], []).append((_last(key, account, seen) or {}).get("as_of") or 0)
    return {name: times[0] for name, times in of.items() if len(times) == 1 and times[0]}


def shown(recorded: list[dict[str, dict[str, Any]] | None] | None = None) -> list[dict[str, Any]]:
    """Every account that has a reading, as a page draws it. *recorded*: what
    each machine's calls to a company cost on the day of its reading, up to
    then. ``unexplained`` is what no recorded call accounts for; None when a
    machine did not say, or with two accounts at one company."""
    known, seen = accounts(), readings()
    out = []
    for key, account in sorted(known.items()):
        reading = _last(key, account, seen)
        if reading is None:
            continue
        name = account["provider"]
        said = [(r or {}).get(name) for r in recorded or [None]]
        alone = sum(a["provider"] == name for a in known.values()) == 1
        today, unexplained = billing.usd(reading, "today"), None
        if alone and today is not None and all(isinstance(r, dict) for r in said):
            unexplained = round(max(0.0, today - sum(r["cost_usd"] for r in said)), 6)
        about = billing.provider(name).describe()
        out.append({"id": key, "name": about["name"], "icon": about["icon"], "label": account.get("label"), "credit": account.get("credit_usd"),
                    "unexplained": unexplained, **{k: reading.get(k) for k in ("as_of", *billing.FIGURES, "every", "resets_at", "limit_by", "trouble")}})
    return out


def words(a: dict[str, Any]) -> str:
    """One account of :func:`shown` on one line, for a terminal."""
    def money(name: str) -> str:
        value = a.get(name)
        return "unknown" if value is None else ("about " if value["from"] == billing.ESTIMATED else "") + f"${value['usd']:.2f}"
    cap = "no limit" if a["limit"] is None else f"{money('left_of_limit')} left of {money('limit')} {a['every'] or 'in total'} ({a['limit_by']})"
    out = f"{a['name']}{' ' + a['label'] if a['label'] else ''}: {money('today')} today, {money('month')} this month, {cap}, balance {money('balance')}"
    if a["unexplained"] is not None:
        out += f"; ${a['unexplained']:.2f} of today is not explained by a recorded call"
    if a["as_of"]:
        out += f" (read {time.strftime('%m-%d %H:%M', time.gmtime(a['as_of']))}Z)"
    return out + (f"; can't be read since {time.strftime('%m-%d %H:%M', time.gmtime(a['trouble']['since']))}Z ({a['trouble']['why']})" if a["trouble"] else "")
