"""Which machine this dashboard is, and which machines a task may be put
on: this operator's own fleet (plan of record §4: ``fire_on`` must be in
the enabling persona's own fleet — only P's machines act as P)."""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def local_pub() -> str | None:
    try:
        from tools.dashboard import session_presence
        local = session_presence.local_machine()
        return getattr(local, "machine_pub", None)
    except Exception:
        logger.debug("scheduler: local machine unknown", exc_info=True)
        return None


def fleet() -> list[dict]:
    """``[{pub, label, local}]``: this machine first, then its roster."""
    try:
        from tools.dashboard import fleet_machines
        local, roster, names, _last = fleet_machines._context()
    except Exception:
        logger.debug("scheduler: fleet unknown", exc_info=True)
        pub = local_pub()
        return [{"pub": pub, "label": "this machine", "local": True}] if pub else []
    if local is None:
        return []
    out = [{"pub": local.machine_pub, "label": fleet_machines._label(local.machine_pub, roster, names),
            "local": True}]
    for pub in sorted(p for p in roster if p != local.machine_pub):
        out.append({"pub": pub, "label": fleet_machines._label(pub, roster, names), "local": False})
    return out
