"""Tell a person's organizations that a computer of theirs is out.

Every member's computer, and every host, asks at the organization's hello
whether the member has removed the computer that knocks
(``autonomy.org.ended-computer``, tools/network/fleet_org_channel.py). The row
names the key that computer shows there; only the person's root yields it, so
the page derives it at the removal, and the person's persona signs the row in
the same opening (static/js/ceremony/ended-computer.js).
"""

from __future__ import annotations

import logging
import re
import threading
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

_HEX64 = re.compile(r"[0-9a-f]{64}")
_MOST_WAITING = 256
#: Records that wait for the persona's signature: setting id -> (machine_id, genesis_id, record).
_waiting: dict[str, tuple] = {}
_lock = threading.Lock()


def _targets() -> dict[str, dict]:
    from tools.dashboard import org_sync_channels

    return {t["scope"]: t for t in org_sync_channels.sync_org_targets()}


def _said(target: dict, key: str) -> bool:
    from tools.network import org_member_channel
    from tools.network.ledger.store import org_ledger_db_path

    return org_member_channel.ended_computer(org_ledger_db_path(target["scope"]), key, target["persona_pub"])


def _keep(machine_id: str, genesis_id: str, key: str) -> None:
    from tools.graph import settings_ops
    from tools.graph.schemas.fleet_ended_in import ENDED_IN_REVISION, ENDED_IN_SET_ID

    settings_ops.upsert_by_key(ENDED_IN_SET_ID, ENDED_IN_REVISION, f"{machine_id}:{genesis_id}", {"key": key}, org=None)


def _writer(machine_id: str) -> dict:
    """The key under which that computer wrote, by the person's roster."""
    from tools.network import fleet_roster, fleet_tunnel_server

    root_pub = fleet_tunnel_server._personal_root_pub()
    keys = {e.machine_pub for e in fleet_roster.load_entries(org=None)
            if e.machine_id == machine_id and e.personal_root_pub == root_pub}
    return {"writer": keys.pop()} if len(keys) == 1 else {}


def organizations() -> dict:
    return {"organizations": [{"scope": t["scope"], "genesis_id": t["genesis_id"]} for t in _targets().values()]}


def records(machine_id: str, keys: dict) -> dict:
    """The records to sign for *machine_id*, whose key in each organization
    is ``keys[scope]``: ``{sign: [{scope, setting_id, record}], done: [scope],
    failed: {scope: why}}``."""
    from tools.dashboard import org_sync_channels
    from tools.graph import settings_ops
    from tools.graph.schemas.org_ended_computer import ENDED_COMPUTER_REVISION, ENDED_COMPUTER_SET_ID
    from tools.network import machine_boot

    if not isinstance(machine_id, str) or not _HEX64.fullmatch(machine_id) or not isinstance(keys, dict):
        raise ValueError("machine_id must be 64 lowercase hex, and keys an object")
    if machine_id == machine_boot.machine_id(org="machine"):
        raise ValueError("this is the computer you are using")
    writer = _writer(machine_id)
    targets, own = _targets(), {s: c.machine_pub for s, c in org_sync_channels.provider()().items()}
    sign, done, failed = [], [], {}
    for scope, key in keys.items():
        try:
            if scope not in targets:
                raise ValueError("not an organization of this computer")
            if key == own.get(scope):
                raise ValueError("this is the computer you are using")
            if _said(targets[scope], key):              # it stays said
                _keep(machine_id, targets[scope]["genesis_id"], key)
                done.append(scope)
                continue
            pending = settings_ops.prepare_persona_write(
                ENDED_COMPUTER_SET_ID, ENDED_COMPUTER_REVISION, key,
                {"ended_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **writer}, org=scope)
        except Exception as exc:  # noqa: BLE001 - one organization's trouble is not the others'
            logger.warning("removed computer: no record for %r", scope, exc_info=True)
            failed[scope] = str(exc)
            continue
        with _lock:
            while len(_waiting) >= _MOST_WAITING:
                _waiting.pop(next(iter(_waiting)))
            _waiting[pending.setting_id] = (machine_id, targets[scope]["genesis_id"], pending)
        sign.append({"scope": scope, "setting_id": pending.setting_id, "record": pending.record})
    return {"sign": sign, "done": done, "failed": failed}


def store(signed: list) -> dict:
    """Store what the persona signed: ``{done: [scope], failed: {scope: why}}``."""
    from tools.graph import settings_ops

    done, failed = [], {}
    for item in signed:
        with _lock:
            waiting = _waiting.pop(item["setting_id"], None)
        if waiting is None:
            raise ValueError("no such record waits for a signature")
        machine_id, genesis_id, pending = waiting
        try:
            settings_ops.commit_persona_write(pending, item["signature"])
            _keep(machine_id, genesis_id, pending.record["key"])
            done.append(pending.org)
        except Exception as exc:  # noqa: BLE001 - as above
            logger.warning("removed computer: %r was not told", pending.org, exc_info=True)
            failed[pending.org] = str(exc)
    return {"done": done, "failed": failed}


def untold(machine_id: str) -> list[str]:
    """The person's organizations in which nobody knows yet that *machine_id*
    is out. What can't be read counts as untold."""
    from tools.graph import settings_ops
    from tools.graph.schemas.fleet_ended_in import ENDED_IN_SET_ID

    try:
        kept = {m.key: m.payload.get("key") for m in settings_ops.read_owned_set(ENDED_IN_SET_ID, org=None).members}
    except Exception:  # noqa: BLE001
        logger.warning("which organizations know of a removed computer can't be read", exc_info=True)
        kept = {}
    out = []
    for scope, target in sorted(_targets().items()):
        key = kept.get(f"{machine_id}:{target['genesis_id']}")
        try:
            told = bool(key) and _said(target, key)
        except Exception:  # noqa: BLE001
            told = False
        if not told:
            out.append(scope)
    return out
