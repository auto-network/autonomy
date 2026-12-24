"""What a person is told of the keys a running session started without
(auto-7xk6f): one quiet line for all of them, and what can be done.

The launch keeps on the session's row which vault entries its workspace names
and this computer didn't have (``dashboard_db.set_missing_keys``): names, never
a value. What is said of them is made when it is read, because a key may have
come since."""

from __future__ import annotations

import logging

from tools.dashboard.dao import dashboard_db

logger = logging.getLogger(__name__)


def _listed(names: list[str]) -> str:
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)


def _here(entry: str, group_id: str | None) -> bool:
    """Whether this computer has *entry* by now. Lists names, opens nothing."""
    from agents.session_launcher import _sealed_to_organization
    from tools.graph import ops, settings_ops
    from tools.graph.db import GraphDBMissing
    from tools.graph.schemas.vault_credential import ORG_VAULT_AUDITED_SET_ID, VAULT_AUDITED_SET_ID

    places = [(VAULT_AUDITED_SET_ID, None, entry)]
    org, sep, name = entry.partition(":")
    if sep and org and name:
        places.append((ORG_VAULT_AUDITED_SET_ID, org, name))
        if group_id and settings_ops.read_private(org, ORG_VAULT_AUDITED_SET_ID, name, group_id) is not None:
            return True
    for set_id, place, key in places:
        try:
            if any(row.key == key for row in ops.read_set(set_id, org=place, peers=[]).members) \
                    and (place is None or _sealed_to_organization(set_id, place, key)):
                return True
        except GraphDBMissing:
            continue
    return False


def _put_away(kept: dict) -> set[str]:
    from tools.graph import ops
    from tools.graph.schemas.missing_keys_put_away import SET_ID

    row = ops.read_set_key(SET_ID, f"{kept['org']}:{kept['workspace']}", org="machine", peers=[])
    return set(((row or {}).get("payload") or {}).get("entries") or ())


def put_away(row: dict) -> None:
    """Say no more of the keys *row*'s session is missing, in any session of
    its workspace on this computer."""
    from tools.graph import ops
    from tools.graph.schemas.missing_keys_put_away import SCHEMA_REVISION, SET_ID

    kept = dashboard_db.missing_keys(row)
    if kept:
        entries = _put_away(kept) | {key["entry"] for key in kept["keys"]}
        ops.upsert_by_key(SET_ID, SCHEMA_REVISION, f"{kept['org']}:{kept['workspace']}",
                          {"entries": sorted(entries)}, org="machine")


def told(row: dict) -> dict | None:
    """``{"text", "add", "again"}`` of the session *row*, or None. *add*: the
    entries this person can add, ``[{"entry", "secret", "label"}]``; *again*:
    one is here by now, and the session has it once it is started again."""
    kept = dashboard_db.missing_keys(row)
    if not kept:
        return None
    try:
        return _told(kept)
    except Exception:  # noqa: BLE001 — a session's page never fails for a notice
        logger.warning("the missing keys of a session could not be described", exc_info=True)
        return None


def _told(kept: dict) -> dict | None:
    from agents.workspace_manager import _secret_names
    from tools.graph.schemas import vault_definition

    org, away = kept["org"], _put_away(kept)
    here, add, coming, unsaid, organization = [], [], [], [], org
    for entry in dict.fromkeys(key["entry"] for key in kept["keys"]):
        if entry in away:
            continue
        about, member_adds = _secret_names(org, entry)
        organization, secret = about["org"], about["secret"]
        if _here(entry, kept.get("group")):
            here.append(secret)
        elif member_adds:
            add.append({"entry": entry, "secret": secret})
        elif entry.startswith(f"{org}:") and vault_definition.read_definition(org, entry.removeprefix(f"{org}:")):
            coming.append(secret)
        else:
            unsaid.append(secret)
    says = []
    if add:
        says.append(f"{_listed([a['secret'] for a in add])} {'is' if len(add) == 1 else 'are'} missing here.")
    if coming:
        says.append(f"{_listed(coming)} {'hasn’t' if len(coming) == 1 else 'haven’t'} arrived on this computer yet.")
    if unsaid:
        says.append(f"{_listed(unsaid)} {'is' if len(unsaid) == 1 else 'are'} missing here. "
                    f"Somebody who manages {organization} can add {'it' if len(unsaid) == 1 else 'them'}.")
    if here:
        says.append(f"{_listed(here)} {'is' if len(here) == 1 else 'are'} here now.")
    several = len(add) + len(coming) + len(unsaid) + len(here) > 1
    for key in add:
        key["label"] = f"Add {key['secret']}" if several else "Add it now"
    return {"text": " ".join(says), "add": add, "again": bool(here)} if says else None
