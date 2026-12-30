"""The computer that created an organization signs the row with its key.

The founding stores the organization's root, sealed to the owner, before the
ledger exists (seal first, then fold: a founding cut off in between loses
nothing). It is signed as soon as this computer holds its key for the
organization: right after the founding, or at the next sign-in. Then it
travels to the owner's other computers; ``@own_computers_only`` keeps it from
everybody else's.

Only the row this computer wrote itself, and only while the root it names is
the one the ledger names. Beside the founding, never in it: a failure is
logged and the next sign-in tries again.
"""

from __future__ import annotations

import json
import logging

from tools.graph import org_ops, settings_ops
from tools.graph.schemas.network_identity import NETWORK_ORG_KEY_SET_ID

logger = logging.getLogger(__name__)


def _written_here(conn, row) -> bool:
    """Whether this computer wrote *row*: the sync catalog names the writer. A
    store that was never synchronized has rows of this computer alone."""
    from tools.network.fleet_sync.catalog import MutationCatalog

    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE name IN ('fleet_sync_catalog','fleet_sync_state')")}
    here = conn.execute("SELECT origin_incarnation FROM fleet_sync_state").fetchone() if len(tables) == 2 else None
    if here is None:
        return True
    noted = conn.execute(
        "SELECT o.incarnation FROM fleet_sync_catalog c "
        "JOIN fleet_sync_transactions t ON t.id=c.transaction_ref "
        "JOIN fleet_sync_origins o ON o.id=t.origin_id WHERE c.address=? AND c.tombstone=0",
        (MutationCatalog._encode_key("settings", row["id"], NETWORK_ORG_KEY_SET_ID, int(row["schema_revision"]),
                                     row["key"], row["publication_state"], None, None, None),)).fetchone()
    return noted is not None and str(noted[0]) == str(here[0])


def sign(org: str) -> bool:
    """Sign *org*'s key row if it waits for that and this computer may.
    True when it was signed now."""
    db = settings_ops._open(org, NETWORK_ORG_KEY_SET_ID)
    try:
        row = db.conn.execute(
            "SELECT id, schema_revision, key, payload, publication_state FROM settings "
            "WHERE set_id=? AND signature IS NULL AND supersedes IS NULL AND excludes IS NULL AND deprecated=0",
            (NETWORK_ORG_KEY_SET_ID,)).fetchone()
        if row is None or not _written_here(db.conn, row):
            return False
        payload = json.loads(row["payload"])
        root = org_ops.current_root_pub(org)
        if root is None or payload.get("root_pub") != root:
            return False
        prepared = settings_ops.prepare_signer(db, org)
        if prepared.context is None:
            return False
        envelope = settings_ops._envelope_columns(
            db, org, NETWORK_ORG_KEY_SET_ID, int(row["schema_revision"]), row["key"],
            row["publication_state"], payload, prepared=prepared)
        # Only what was read: a root replaced meanwhile wrote its own row.
        db.conn.execute("BEGIN IMMEDIATE")
        done = db.conn.execute(
            "UPDATE settings SET signed_at=?, signing_key=?, signature=?, witness=?, terminal_persona=? "
            "WHERE id=? AND signature IS NULL AND payload=?", (*envelope, row["id"], row["payload"])).rowcount
        db.conn.commit()
        return done == 1
    except BaseException:
        db.conn.rollback()
        raise
    finally:
        db.close()


def sign_all() -> None:
    """Every organization of this computer. Never raises."""
    try:
        slugs = [ref.slug for ref in org_ops.list_orgs()
                 if ref.slug not in ("personal", "machine") and ref.type != "followed"]
    except Exception:  # noqa: BLE001
        logger.warning("organizations' key rows were not looked at", exc_info=True)
        return
    for slug in slugs:
        try:
            if sign(slug):
                logger.info("the key row of %r is signed", slug)
        except Exception:  # noqa: BLE001 - one organization's trouble is not the others'
            logger.warning("the key row of %r was not signed; the next sign-in tries again", slug, exc_info=True)
