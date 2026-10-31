"""Reading a vaulted Setting: one client path (auto-u0q28).

For any set whose schema is ``@vaulted`` the dashboard never returns the
value inline. A read is a delivery into this session's private ramfs at
``/run/secrets/<set-id>/<key>``, and what the caller prints is the path:

* audited tier -- delivered at once (``POST /api/vault/credential/.../deliver``);
* secured tier -- delivered after the operator approves (``vault_open``).

``graph set read`` on a vaulted set and ``graph vault read`` both call
:func:`release` and :func:`print_release`. The one exception is the
in-process client (``--force-host``): there is no dashboard to deliver, so
an audited value is read here and printed only to a terminal (operator
decision B, 2026-10-31).
"""

from __future__ import annotations

import json
import sys

from tools.graph import schemas


def delivered_value(set_id: str, payload: dict) -> str:
    """What a release of *set_id* hands over (operator decision A,
    2026-10-31): its one declared field when the schema declares exactly
    one, otherwise the whole document as JSON. Keyed on the schema, never on
    the set's name. Raises ValueError when there is nothing to hand over."""
    if not isinstance(payload, dict):
        raise ValueError("a vault Setting payload must be an object")
    declared = schemas.registered_schemas(set_id)
    fields = list(getattr(declared[-1], "_field_metadata", None) or {}) if declared else []
    if len(fields) == 1:
        value = payload.get(fields[0])
        if not isinstance(value, str) or not value:
            raise ValueError(f"this Setting's payload does not carry a non-empty {fields[0]!r}")
        return value
    if not payload:
        raise ValueError("this Setting's payload is empty")
    return json.dumps(payload, indent=2, sort_keys=True)


def released_name(set_id: str, key: str) -> str:
    """The file a release of *key* lands in under the session's ramfs:
    ``<set-id>/<key>`` (operator decision 2026-10-31). A key whose
    ``<org>:`` prefix the server derives (the set declares the
    ``org_slug:credential_name`` namespace) is named by its credential name,
    so the path is the same in every session that reads it."""
    if schemas.declared_org_writeback_key_strategy(set_id) == "org_slug:credential_name":
        key = key.rsplit(":", 1)[-1]
    return f"{set_id}/{key}"


def release(client, set_id: str, key: str, *, org, ttl_seconds: int = 0,
            wait_seconds: int | None = None) -> dict:
    """Release *key* of the vaulted *set_id* to this caller. Returns the
    receipt: ``{"path": ...}`` once delivered, ``{"pending": True, ...}``
    while a secured release awaits the operator, or ``{"value": ...}`` from
    the in-process client. Raises RuntimeError naming why it cannot."""
    tier = schemas.declared_vault_tier(set_id)
    if tier is None:
        raise ValueError(f"{set_id!r} is not a vaulted set")
    if not (hasattr(client, "deliver_vault_credential")
            or hasattr(client, "request_vault_open")):
        return _read_in_process(client, set_id, key, org, tier)
    if tier == "audited":
        return client.deliver_vault_credential(set_id, key, org=org,
                                               ttl_seconds=ttl_seconds)
    wait = {} if wait_seconds is None else {"wait_seconds": wait_seconds}
    return client.request_vault_open(set_id, key, org=org, ttl_seconds=ttl_seconds, **wait)


def _read_in_process(client, set_id: str, key: str, org, tier: str) -> dict:
    if tier != "audited":
        raise RuntimeError("secured secrets require dashboard approval; "
                           "retry without --force-host")
    members = client.read_set(set_id, org=org, peers=[], key_equals=key).members
    member = next((m for m in members if getattr(m, "key", None) == key), None)
    if member is None:
        raise RuntimeError(f"no vault secret {set_id}/{key}")
    failure = getattr(member, "vault_error", None)
    if failure is not None:
        raise RuntimeError(f"{failure.reason}: {failure.message}")
    try:
        return {"value": delivered_value(set_id, member.payload)}
    except ValueError as exc:
        raise RuntimeError(str(exc)) from None


def print_release(receipt: dict, name: str) -> None:
    """Print what a caller may see of a release: the path, the pending
    approval, or -- from the in-process client, on a terminal only -- the
    value. Exits non-zero when nothing may be printed."""
    if receipt.get("pending"):
        print(
            f"⧖ Vault release pending — approval {receipt['approval_id']} "
            f"for {receipt.get('name') or name!r}.\n"
            "  You will be notified when the operator decides; on approval the "
            f"secret is placed at {receipt['path']}\n"
            "  (do not read it until the notification arrives)."
        )
        return
    if "value" in receipt:
        if not sys.stdout.isatty():
            print("Error: an in-process vault read prints only to a terminal",
                  file=sys.stderr)
            sys.exit(1)
        print(receipt["value"])
        return
    print(receipt["path"])
