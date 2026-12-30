"""How a removed computer's connection to the network is ended by the others
(tools/dashboard/removed_computers.py).

``autonomy.fleet.connection-cert#1``: the public certificate a computer connects
its owner's personal area with, one row for each certificate, written before it
is first used. ``autonomy.fleet.ended-connection#1``: the personal root's word
that a certificate's key is ended, as the registry takes it.

Both are personal, so every computer of the owner holds them, and permanent logs
keyed by the certificate's key: nothing is rewritten or deleted. Every row is
checked against the personal root, when written and when it arrives.
"""

from __future__ import annotations

import json
from typing import Any

from tools.graph.schemas.registry import (
    SchemaValidationError,
    SettingSchema,
    append_only_log,
    field,
    home,
    publication_band,
)

CONNECTION_CERT_SET_ID = "autonomy.fleet.connection-cert"
ENDED_CONNECTION_SET_ID = "autonomy.fleet.ended-connection"
REVISION = 1

SYNOPSIS = {
    "summary": "The certificates a person's computers connect to the network with, and which were ended",
    "nouns": ["fleet", "removed computer", "connection", "certificate", "revocation"],
    "related_set_ids": ["autonomy.fleet.roster#2"],
}

#: What the proof beside an ended key may be used for: nothing.
ENDED_SCOPE = "tunnel:ended"
SERVE_SCOPE = "tunnel:serve"


def check(set_id: str, key: object, payload: dict, *, root_pub: str) -> None:
    """Raise ValueError unless *payload* is signed by *root_pub* for its own
    personal area and stored under the key it names."""
    from tools.network.fleet_runtime import personal_org_uuid
    from tools.network.idkit import DelegationCert, IdkitError
    from tools.network.idkit.revocation import RevocationRecord, verify_revocation
    from tools.network.idkit.verify import walk_chain

    org = personal_org_uuid(root_pub)
    try:
        cert = DelegationCert.from_json(payload["cert"])
        if tuple(cert.scope) != ((SERVE_SCOPE,) if set_id == CONNECTION_CERT_SET_ID else (ENDED_SCOPE,)):
            raise ValueError("the certificate says something else")
        if cert.parent_cert is not None:
            raise ValueError("not signed by the personal root itself")
        walk_chain(cert, root_pub, org=org, check_time=False)
        if set_id == ENDED_CONNECTION_SET_ID:
            verify_revocation(RevocationRecord.from_json(payload["record"]), root_pub,
                              org=org, revoked_cert=cert)
    except (IdkitError, KeyError, TypeError) as exc:
        raise ValueError(f"{type(exc).__name__}: {exc}") from None
    if key is not None and key != cert.child_pub:
        raise ValueError("stored under another key")


def _validate(cls: type, payload: Any) -> None:
    if not isinstance(payload, dict):
        return
    machine = payload.get("machine_id")
    if not isinstance(machine, str) or len(machine) != 64 or set(machine) - set("0123456789abcdef"):
        raise SchemaValidationError(f"{cls.__name__}: 'machine_id' must be 64 lowercase hex chars")
    from tools.network.fleet_tunnel_server import _personal_root_pub

    try:
        root_pub = _personal_root_pub() or json.loads(payload["cert"])["subject"]["id"]
        check(cls.set_id, None, payload, root_pub=root_pub)
    except (ValueError, TypeError, KeyError) as exc:
        raise SchemaValidationError(f"{cls.__name__}: {exc}") from None


@home("personal")
@publication_band(max="raw")
@append_only_log(key="child_pub", strict=True, permanent=True)
class FleetConnectionCertV1(SettingSchema):
    """One certificate of one computer. Key: the certificate's key."""

    set_id = CONNECTION_CERT_SET_ID
    schema_revision = REVISION

    machine_id: str = field(required=True, description="The computer that connects with it (64 hex).")
    cert: str = field(required=True, description="The tunnel:serve certificate, canonical JSON. Public.")

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        _validate(cls, payload)


@home("personal")
@publication_band(max="raw")
@append_only_log(key="child_pub", strict=True, permanent=True)
class FleetEndedConnectionV1(SettingSchema):
    """One ended key. Key: the ended key."""

    set_id = ENDED_CONNECTION_SET_ID
    schema_revision = REVISION

    machine_id: str = field(required=True, description="The removed computer (64 hex).")
    record: str = field(required=True, description="The signed revocation, canonical JSON.")
    cert: str = field(required=True, description="Its proof: a certificate over the same key that opens nothing.")

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        _validate(cls, payload)
