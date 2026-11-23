"""A signer whose own row exists rewrites it even when another signer's row
for the same key is newer (P0 run 10: 17 sign-ins failed with
UNIQUE constraint failed ... terminal_persona while recording the adopted
checkpoint, because the upsert saw another member's newer row and inserted a
second slot for this member)."""
from __future__ import annotations

import time

from tools.graph import settings_ops
from tools.graph.tests.settings_signing_harness import (  # noqa: F401 (fixture)
    ORG, SET_ID, _provider_for, _rows, founded_org,
)


def test_own_slot_is_rewritten_when_another_signers_row_is_newest(founded_org, monkeypatch):
    other_member, other_delegate = founded_org.storage_member()

    monkeypatch.setattr(settings_ops, "_SIGNER_PROVIDER", _provider_for(founded_org))
    settings_ops.upsert_by_key(SET_ID, 1, "k", {"label": "mine-1"}, org=ORG)
    time.sleep(0.01)
    monkeypatch.setattr(settings_ops, "_SIGNER_PROVIDER",
                        _provider_for(founded_org, other_delegate, other_member.public_hex))
    settings_ops.upsert_by_key(SET_ID, 1, "k", {"label": "theirs"}, org=ORG)
    time.sleep(0.01)
    monkeypatch.setattr(settings_ops, "_SIGNER_PROVIDER", _provider_for(founded_org))
    settings_ops.upsert_by_key(SET_ID, 1, "k", {"label": "mine-2"}, org=ORG)   # raised IntegrityError

    rows = [r for r in _rows(ORG) if r["key"] == "k" and r["supersedes"] is None]
    by_persona = {r["terminal_persona"]: r for r in rows}
    assert len(rows) == 2
    assert '"mine-2"' in by_persona[founded_org.member.public_hex]["payload"]
    assert '"theirs"' in by_persona[other_member.public_hex]["payload"]
