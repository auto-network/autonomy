"""A key the dashboard itself uses, for its own calls (auto-6naqg).

The launcher hands a key to a session and so refuses one whose access is
"dashboard" (``session_launcher._resolve_credential``). Here nothing is handed
on: whoever calls this sends the key to its provider and to nobody else. So a
key can be marked, sessions never get it, and the dashboard still works with it.

The search is the launcher's: ``<org>:<name>`` is the organization's own row
when it is sealed to the organization itself, then the operator's row of that
name; a bare name is the operator's own.
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


class Closed(RuntimeError):
    """The key is there and doesn't open here."""


class Locked(Closed):
    """It doesn't open because the vault is locked: unlocking helps."""


def read(key: str) -> str | None:
    """The key, or None when there is none. Never logs or formats it."""
    from agents.session_launcher import _sealed_to_organization
    from tools.graph import settings_ops
    from tools.graph.db import GraphDBMissing
    from tools.graph.settings_ops import VAULT_NO_KEY_HOLDER
    from tools.graph.schemas.vault_credential import ORG_VAULT_AUDITED_SET_ID, VAULT_AUDITED_SET_ID

    org, sep, name = key.partition(":")
    places = [(ORG_VAULT_AUDITED_SET_ID, org, name)] if sep and org and name else []
    for set_id, where, stored in [*places, (VAULT_AUDITED_SET_ID, None, key)]:
        try:
            if where is not None and not _sealed_to_organization(set_id, where, stored):
                continue                        # a group's inside the organization, not for everybody in it
            row = settings_ops.read_set_key(set_id, stored, org=where, peers=[])
        except GraphDBMissing:
            continue                            # this computer holds no copy of that organization
        if row is None:
            continue
        error = row.get("vault_error")
        if error is not None:
            reason = str(error.get("reason") if isinstance(error, dict) else "") or "unknown"
            if reason == VAULT_NO_KEY_HOLDER:
                raise Locked("the vault is locked")
            logger.error("a key of the dashboard's own doesn't open (%s)", reason)
            raise Closed("the key doesn't open here")
        payload = row.get("payload")
        value = payload.get("value") if isinstance(payload, dict) else None
        return value if isinstance(value, str) and value else None
    return None
