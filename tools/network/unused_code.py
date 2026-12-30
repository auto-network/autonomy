"""Whether this node was started with an install code it could not use.

``python3 -m tools.network.unused_code`` prints the installers' last words for
a computer that has a person already: "Add another computer" gives a code
(``AUTONOMY_FLEET_INVITE``) that only a computer without one can use, and
machine_boot.mark_joining_from_env() passes over it there. One that is the same
person's may have been removed on another computer without knowing it, so what
to do then is said there each time. Prints nothing, and
exits 1, where there is nothing to say. Changes nothing.
"""
from __future__ import annotations

import os

_PREFIX = "AUTONOMY_FLEET_INVITE="


def note(code: str | None) -> str | None:
    """What to say of *code*, or None: no code, nobody here yet, or a computer
    that is joining."""
    from tools.network import fleet_invite, fleet_tunnel_server, machine_boot

    code = (code or "").strip().removeprefix(_PREFIX)
    here = fleet_tunnel_server._personal_root_pub() if code else None
    if here is None or machine_boot.is_joining():
        return None
    try:
        if fleet_invite.decode(code).personal_root_pub == here:
            return (
                "This computer is already set up as one of your computers. The install code was not used.\n"
                "Only if you removed it on another computer: remove Autonomy here (README, \"Removing it\")\n"
                "and install it again with the code. Removing it deletes everything in it.")
    except Exception:  # noqa: BLE001 - unreadable: not used either
        pass
    name = _name()
    return (f"This computer already belongs to {name}. " if name else "This computer already belongs to somebody. ") + (
        "The install code was not used.\n"
        "To make it one of your own computers instead, remove Autonomy here first (README, \"Removing it\").\n"
        "That deletes everything in it.")


def _name() -> str:
    """The name of the person here, "" where it can't be told."""
    from tools.graph import settings_ops
    from tools.graph.schemas.personal_identity import PERSONAL_IDENTITY_SET_ID

    try:
        rows = settings_ops.read_owned_set(PERSONAL_IDENTITY_SET_ID, org=None).members
        names = [str(row.payload.get("display_name") or "") for row in sorted(rows, key=lambda row: row.key != "default")]
    except Exception:  # noqa: BLE001 - the rest is worth saying without it
        return ""
    # Printed to a terminal: no control characters.
    return "".join(c for c in next(iter(names), "") if c.isprintable()).strip()


def main() -> int:
    said = note(os.environ.get("AUTONOMY_FLEET_INVITE"))
    if said is None:
        return 1
    print(said)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
