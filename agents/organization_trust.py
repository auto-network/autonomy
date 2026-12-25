"""Whether the person trusts an organization fully on their own computers.

Full: its workspaces run as their rows say, with a Docker that controls the
computer and with the person's own keys where a row names them. Otherwise they
run too, but in a box: :func:`boxed` takes out of a workspace what only a
trusted one gets, where every workspace is read
(agents/workspace_settings.py), and the last look at the finished command
(agents/machine_reach.py) starts nothing that gets it all the same.

The person's own store and an organization they founded are theirs. For one
they joined there is a row (tools/graph/schemas/organization_trust.py); without
a row it isn't full. When it can't be told, that is no answer: :class:`CantTell`.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import replace
from datetime import datetime, timezone

from agents.env_sources import parse_capability_env_source, parse_workspace_env_source

logger = logging.getLogger(__name__)


class CantTell(RuntimeError):
    """The stores gave no answer just now. Never taken for a no, and kept for a moment at most."""

    #: tools/dashboard/launch_failures.py
    kind = "trust-unknown"

    def __init__(self, org: str) -> None:
        super().__init__(f"this computer couldn't check how far {org} is trusted; try again")
        self.about = {"organization": org}


def _ids_of(org: str) -> tuple[str | None, str | None]:
    """The id of *org*'s first ledger event, None while it has no ledger here,
    and the one its store was made with."""
    from tools.graph import org_ops, settings_ops
    from tools.network.fleet_sync.materialize import LEDGER_EVENT_SET_ID, store_genesis_id

    db = settings_ops._open_read(org, LEDGER_EVENT_SET_ID)
    try:
        # Both answer None to an error as well, so first whether it can be read.
        events = db.conn.execute("SELECT COUNT(*) FROM settings WHERE set_id=?", (LEDGER_EVENT_SET_ID,)).fetchone()[0]
        genesis, made = store_genesis_id(db.conn), (org_ops._read_orgs_row(db) or {}).get("id")
        if (events and genesis is None) or not (genesis or made):
            raise LookupError("its ids can't be read")
        return genesis, made
    finally:
        db.close()


def _row(set_id: str, key: str) -> dict | None:
    from tools.graph import settings_ops

    payload = getattr(settings_ops.read_set_member(set_id, key, org="personal"), "payload", None)
    return payload if isinstance(payload, dict) else None


def is_full(org: str | None) -> bool:
    """:class:`CantTell` when the stores give no answer."""
    return told(org)[0]


def told(org: str | None) -> tuple[bool, bool]:
    """Whether *org* is trusted fully, and whether that can be kept until one
    of the rows it was read from changes: not while its ledger is on its way.
    Only reads: it is asked on the event loop, too."""
    if org == "personal":
        return True, True
    if not org:
        return False, True
    try:
        genesis, made = _ids_of(org)
        full = _is_full(genesis, made)
        looked = full is not None or _has_looked()
    except Exception as exc:
        raise CantTell(org) from exc
    if not looked:
        raise CantTell(org)
    return full is True, full is True or genesis is not None


def _is_full(genesis: str | None, made: str | None) -> bool | None:
    """None: nothing is said about it."""
    from tools.graph.schemas.network_identity import NETWORK_PERSONA_SET_ID
    from tools.graph.schemas.organization_trust import BEFORE_SET_ID, SET_ID

    ids = [i for i in (genesis, made) if i]
    for said in (_row(SET_ID, i) for i in ids):
        if said is not None:
            return said.get("full") is True
    if genesis and (_row(NETWORK_PERSONA_SET_ID, genesis) or {}).get("source") == "found":
        return True
    return True if any(_row(BEFORE_SET_ID, i) is not None for i in ids) else None


def say(org: str, full: bool) -> None:
    """The person's word for *org*."""
    genesis, made = _ids_of(org)
    _say(genesis or made, full, "person")


def choose(invite_ref: str, full: bool) -> None:
    """The person's choice while they ask to join by that invitation."""
    from tools.graph import settings_ops
    from tools.graph.schemas.organization_trust import ASKED_SET_ID, SCHEMA_REVISION

    settings_ops.upsert_by_key(ASKED_SET_ID, SCHEMA_REVISION, invite_ref, {"full": full, "at": _now()}, org="personal")


def chosen(invite_ref: str) -> bool | None:
    """None as well for a choice that ended when they left the organization
    they had joined with it: what is shown is what they'd get."""
    from tools.graph.schemas.organization_trust import SET_ID

    choice = _choice(invite_ref)
    if choice is None:
        return None
    said = _row(SET_ID, choice["genesis"]) if choice.get("genesis") else None
    if said is not None and said.get("by") == "left" and not _later(choice, said):
        return None
    return choice.get("full") is True


def _later(choice: dict, said: dict) -> bool:
    return datetime.fromisoformat(choice["at"]) > datetime.fromisoformat(said["said_at"])


def _choice(invite_ref: str) -> dict | None:
    from tools.graph.schemas.organization_trust import ASKED_SET_ID

    return _row(ASKED_SET_ID, invite_ref)


def joined(genesis: str, invite_ref: str | None = None) -> None:
    """The person is about to join the organization with that id: as they chose
    when they asked by *invite_ref*, else not trusted fully. Said before
    anything of it lies here, so that no computer of theirs takes it for one
    that was here before. Of two words of their own the later one counts, for
    a joining can end more than once, and what they chose before they left it
    ended with leaving."""
    from tools.graph import settings_ops
    from tools.graph.schemas.organization_trust import ASKED_SET_ID, SCHEMA_REVISION, SET_ID

    choice, said = _choice(invite_ref) if invite_ref else None, _row(SET_ID, genesis)
    if choice is not None and choice.get("genesis") != genesis:  # proven only now
        settings_ops.upsert_by_key(ASKED_SET_ID, SCHEMA_REVISION, invite_ref, {**choice, "genesis": genesis}, org="personal")
    if choice is not None and (said is None or said.get("by") not in ("person", "left")
                               or _later(choice, said)):
        _say(genesis, choice.get("full") is True, "person")
    elif said is None:
        _say(genesis, False, "join")


def joined_their_own(genesis: str) -> None:
    """The joining is through, and by the verified ledger they are its founder:
    full, unless they have said something themselves."""
    from tools.graph.schemas.organization_trust import SET_ID

    if (_row(SET_ID, genesis) or {}).get("by") in ("join", "left"):
        _say(genesis, True, "founder")


def left(org: str) -> None:
    """The person leaves *org*, whose store is still here: what they said of it
    ends, so that it isn't trusted fully when they join it again. A mark of its
    own, for it is no word about the organization: a founder who comes back has
    theirs trusted fully, as in a first joining."""
    try:
        genesis, made = _ids_of(org)
    except LookupError:
        return  # no id: nothing can have been said of it
    _say(genesis or made, False, "left")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _say(genesis: str, full: bool, by: str) -> None:
    from tools.graph import settings_ops
    from tools.graph.schemas.organization_trust import SCHEMA_REVISION, SET_ID

    settings_ops.upsert_by_key(SET_ID, SCHEMA_REVISION, genesis, {"full": full, "by": by, "said_at": _now()}, org="personal")


_looked: str | None = None
_looking = threading.Lock()
_said_why = False


def _where() -> str:
    from tools.graph.cross_org import _orgs_root

    return str(_orgs_root())


def _has_looked() -> bool:
    """Whether :func:`look_once` is through on this computer. Only reads."""
    global _looked
    from tools.graph import settings_ops
    from tools.graph.schemas.organization_trust import BEGAN_SET_ID

    where = _where()
    if _looked != where and settings_ops.read_set_member(BEGAN_SET_ID, "default", org="machine") is not None:
        _looked = where
    return _looked == where


def look_once() -> bool:
    """Once on each of the person's computers, before anything starts there:
    the organizations that are here keep what they have had. It writes, so
    whoever starts something calls it, off an event loop: the dashboard and the
    dispatcher as they start, and the command that starts a session. False: it
    couldn't be told for all of them. The log says so once, and it has to be
    called again; until then :func:`told` gives no answer about those."""
    global _looked, _said_why

    with _looking:
        try:
            if _has_looked():
                return True
            done = _those_already_here()
        except Exception:  # noqa: BLE001
            _say_once("which organizations were here before can't be told yet; it is tried again")
            done = False
        if done:
            _looked, _said_why = _where(), False
        return done


def _say_once(text: str) -> None:
    global _said_why
    logger.log(logging.DEBUG if _said_why else logging.ERROR, text, exc_info=True)
    _said_why = True


def _those_already_here() -> bool:
    from tools.graph import org_ops, settings_ops
    from tools.graph.schemas.organization_trust import BEFORE_SET_ID, BEGAN_SET_ID, SCHEMA_REVISION

    done = True
    for ref in org_ops.list_orgs():
        if ref.slug in ("personal", "machine") or ref.type == "followed":
            continue
        try:
            genesis, made = _ids_of(ref.slug)
            key = genesis or made
            if _row(BEFORE_SET_ID, key) is None:
                settings_ops.upsert_by_key(BEFORE_SET_ID, SCHEMA_REVISION, key, {"at": _now()}, org="personal")
                logger.info("%s was here before and stays trusted", ref.slug)
        except Exception:  # noqa: BLE001 - the others don't wait for it
            _say_once(f"that {ref.slug} was here before couldn't be noted; it is tried again")
            done = False
    if done:
        settings_ops.upsert_by_key(BEGAN_SET_ID, SCHEMA_REVISION, "default", {"at": _now()}, org="machine")
    return done


def is_its_own(key: str, org: str | None) -> bool:
    """Whether *key*, an entry of a vault, is *org*'s own and not the person's
    or another organization's."""
    if org == "personal":
        return ":" not in key
    return bool(org) and key.startswith(f"{org}:")


def boxed(workspace, *, brought: bool = False):
    """*workspace* for an organization that isn't trusted fully: without what
    is the person's own, and in a box where it would have run with all rights.
    *brought*: its keys come with the start, from the member who starts it."""
    org = workspace.graph_project
    box = replace(workspace, network_host=False, host_root_mount_reason=None,
                  session_runtime="sysbox" if workspace.session_runtime == "privileged" else workspace.session_runtime)
    if brought:
        return box

    def stays(source) -> bool:
        return source.kind != "host" and not (source.kind == "credential" and not is_its_own(source.locator, org))
    return replace(
        box,
        env={k: v for k, v in box.env.items() if stays(parse_workspace_env_source(v))},
        env_from_host=(),
        vault_links=tuple(link for link in box.vault_links if is_its_own(link.key, org)),
        capabilities=tuple(
            replace(cap, env_bindings={k: v for k, v in cap.env_bindings.items() if stays(parse_capability_env_source(v))})
            for cap in box.capabilities))
