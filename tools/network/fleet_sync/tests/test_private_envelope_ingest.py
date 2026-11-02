"""Fleet-sync ingest of the private-group envelope pool (auto-lx8bh,
graph://912cc9da-fb3 §2a): a pool row is unsigned by design and lands in a
founded organization store with the unsigned refusal on, while an ordinary
unsigned row beside it is still refused."""

from __future__ import annotations

import base64
import json
import uuid

from tools.graph.schemas.org_private_envelope import PRIVATE_ENVELOPE_SET_ID as POOL
from tools.network.fleet_sync import materialize as materialize_module
from tools.network.fleet_sync.tests.test_signed_settings_boundary import (  # noqa: F401 - fixtures
    SET_ID,
    _exchange,
    _fresh_fold_cache,
    _member,
    _quarantine,
    _write_ledger,
    pair,
)
from tools.network.ledger.tests.conftest import Sim


def test_an_unsigned_pool_row_lands_where_unsigned_rows_are_refused(pair, monkeypatch):
    a_db, a, b_db, b = pair
    sim = Sim()
    _member(sim, "member")
    _write_ledger(a_db, a, 10, sim)
    _write_ledger(b_db, b, 11, sim)
    monkeypatch.setattr(materialize_module, "REQUIRE_SIGNED_ORG_ROWS", True)
    pool_key = uuid.uuid4().hex + uuid.uuid4().hex
    ct = base64.b64encode(bytes(512)).decode()
    with a.transaction(100, "unsigned-100"):
        a_db.conn.execute(
            "INSERT INTO settings (id,set_id,schema_revision,key,payload,publication_state)"
            " VALUES (?,?,1,?,?,'raw')", (str(uuid.uuid4()), POOL, pool_key, json.dumps({"ct": ct})),
        )
        a_db.conn.execute(
            "INSERT INTO settings (id,set_id,schema_revision,key,payload,publication_state)"
            " VALUES (?,?,1,'k',?,'raw')", (str(uuid.uuid4()), SET_ID, json.dumps({"v": "plain"})),
        )

    _exchange(a, "a" * 64, b)

    landed = b_db.conn.execute(
        "SELECT key, payload, signature, terminal_persona FROM settings WHERE set_id=?", (POOL,),
    ).fetchall()
    assert [(r[0], json.loads(r[1]), r[2], r[3]) for r in landed] == [(pool_key, {"ct": ct}, None, None)]
    assert b_db.conn.execute("SELECT COUNT(*) FROM settings WHERE set_id=?", (SET_ID,)).fetchone()[0] == 0
    assert _quarantine(b_db) == [("settings_unsigned", 0)]
