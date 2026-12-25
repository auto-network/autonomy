"""The dollar accounts and their last readings, as Settings rows, and how a
reading is taken (tools.dashboard.billing)."""
from __future__ import annotations

import logging
import re
import time
from typing import Any, Callable

from tools.dashboard import billing
from tools.graph.schemas.registry import SchemaValidationError, SettingSchema, field, home, keyed_per_entity, publication_band, written_by

logger = logging.getLogger(__name__)

ACCOUNT_SET_ID, READING_SET_ID, REVISION, ORG = "dashboard.billing.account", "dashboard.billing.reading", 1, "personal"
#: An account's name is part of its key's name in the vault, where a ":" would mean an organization.
NAME = re.compile("[a-z0-9][a-z0-9-]{0,39}")
#: A company is asked this often at most.
FRESH_S = 15 * 60
#: Unchanged figures get a new time this often: each write goes to all machines.
SAME_S = 3600


@written_by("dashboard")
@publication_band(max="raw")
@home(ORG)
@keyed_per_entity(key_strategy="account")
class DashboardBillingAccountV1(SettingSchema):
    """One account at a company that is paid in dollars.

    Key: a short name for it (:data:`NAME`), chosen once. Without a row for a company nothing
    is asked of it, except where its key is in use already (``implied``).
    """

    set_id = ACCOUNT_SET_ID
    schema_revision = REVISION

    provider: str = field(required=True, enum=sorted(billing.PROVIDERS), description="The company, as billing.PROVIDERS names it.")
    credential: str = field(required=True, description="The NAME of its key in the vault, never the key: billing.<company>.<this account>, or the name of the key that is in use there already. No other one is opened.")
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

    @classmethod
    def validate_member_key(cls, key: str) -> None:
        if not NAME.fullmatch(key or ""):
            raise SchemaValidationError(f"{cls.__name__}: an account's name has only a-z, 0-9 and '-', up to 40 of them, got {key!r}")


@written_by("dashboard")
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

    as_of: int = field(required=False, description="What moment the figures are about, in epoch seconds: when they were read, or up to when the company says they are complete.")
    read_at: int = field(required=False, description="When the company was last asked and answered.")
    today: dict = field(required=False, description="Spent today, by the company's day.")
    month: dict = field(required=False, description="Spent this month.")
    limit: dict = field(required=False, description="What the company lets this key spend.")
    left_of_limit: dict = field(required=False, description="What is left of the limit.")
    balance: dict = field(required=False, description="What is left of what was paid or given beforehand.")
    every: str = field(required=False, description="How often limit or credit begin anew: daily, weekly, monthly.")
    resets_at: str = field(required=False, description="When they do next, ISO 8601.")
    limit_by: str = field(required=False, description="What sets the limit, in the company's words.")
    trouble: dict = field(required=False, description="{since, why}: since when it can't be read; why is 'refused', 'failed' or 'no-key'.")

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
    """Every account by its key: the rows, and the key of a company that is in
    use already, unless a row is about that one."""
    out = {key: row for key, row in _rows(ACCOUNT_SET_ID).items() if row.get("provider") in billing.PROVIDERS and NAME.fullmatch(key)}
    for name in billing.PROVIDERS:
        credential = in_use(name)
        if credential and not any((a["provider"], a["credential"]) == (name, credential) for a in out.values()):
            out[name if name not in out else f"{name}-in-use"] = {"provider": name, "credential": credential}
    return out


def in_use(company: str) -> str | None:
    """The name of the key that is used there already, apart from any account."""
    implied = getattr(billing.provider(company), "implied", None)
    return implied() if implied else None


def readings() -> dict[str, dict[str, Any]]:
    return _rows(READING_SET_ID)


def _open(credential: str, *, own: bool) -> str | None:
    """An account's *own* key, also one that no session may have: it goes to its
    company and to nobody else. The key in use is named by a setting that isn't
    about accounts, so it is opened as for a session: one that is for the
    dashboard alone doesn't open by it."""
    from agents.session_launcher import _resolve_credential
    from tools.dashboard import own_key
    from tools.graph import settings_ops
    try:
        if own:
            return own_key.read(credential)
        if getattr(settings_ops, "_vault_key_holder", None) is None:
            raise own_key.Locked("the vault is locked")
        return _resolve_credential(credential)
    except own_key.Locked:
        raise
    except Exception as exc:  # noqa: BLE001 — never format it: it may name the value
        logger.warning("billing: a key could not be opened (%s)", type(exc).__name__)
        return None


def take(key: str, account: dict[str, Any], last: dict[str, Any] | None, *, now: float, upsert_by_key: Callable[..., Any],
         opened: Callable[..., str | None] = _open) -> dict[str, Any] | None:
    """Read one account and keep what it says. None when nothing new was read:
    it is too soon, the vault is locked, or it failed, which its row then says."""
    from tools.dashboard import own_key
    last = last or _before(account) or {}
    module, trouble = billing.provider(account["provider"]), last.get("trouble")
    if not trouble and last.get("read_at") and 0 <= now - last["read_at"] < FRESH_S:
        return None
    try:
        # Whatever a row names, and however it came here: only its own key, or the one in use.
        own = account["credential"] == billing.credential_name(account["provider"], key)
        secret = opened(account["credential"], own=own) if own or account["credential"] == in_use(account["provider"]) else None
    except own_key.Locked:
        return None

    def keep(payload: dict[str, Any]) -> None:
        payload = {k: v for k, v in payload.items() if v is not None}
        what = lambda reading: {k: v for k, v in reading.items() if k not in ("as_of", "read_at") and v is not None}        # noqa: E731
        if what(payload) != what(last) or (payload.get("read_at") or 0) - (last.get("read_at") or 0) >= SAME_S:
            upsert_by_key(READING_SET_ID, REVISION, key, payload, org=ORG, state="raw")
    def failed(why: str) -> None:
        keep({**last, "trouble": {"since": (trouble or {}).get("since") or int(now), "why": why}})
    if not secret:
        # The name of a key in use is there from the start, on a computer that never had one, too: that is no account.
        return None if not last and account["credential"] == in_use(account["provider"]) else failed("no-key")
    try:
        got = {"as_of": int(now), **module.read(secret, account=account, now=now), "read_at": int(now)}
    except billing.Failed as exc:
        logger.warning("billing: %s was not read: %s", key, exc)
        return failed("refused" if isinstance(exc, billing.Refused) else "failed")
    keep(got)
    return got


def tick(*, updated_at: str, upsert_by_key: Callable[..., Any], now: float | None = None, opened: Callable[..., str | None] = _open) -> None:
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
            # What hangs on the key in use, one row and one set of cards, is not for another account to change.
            if got is not None and after is not None and account["credential"] == in_use(account["provider"]):
                after(got, updated_at=updated_at, upsert_by_key=upsert_by_key)
        except Exception:  # noqa: BLE001
            logger.exception("billing: %s was not read", key)


# ---- for whoever shows them ----------------------------------------------------

def _last(key: str, account: dict[str, Any], seen: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    """An account's last reading; before its first one, what the company's
    module still knows from the time before there were accounts."""
    return seen[key] if key in seen else _before(account)


def _before(account: dict[str, Any]) -> dict[str, Any] | None:
    before = getattr(billing.provider(account["provider"]), "before", None)
    return before() if before and account["credential"] == in_use(account["provider"]) else None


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
