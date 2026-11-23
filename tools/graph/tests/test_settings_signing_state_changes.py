"""A state change to a signed organization row signs it again.

The signed envelope covers ``publication_state``, ``deprecated`` and
``successor_id``. ``promote_setting``, ``deprecate_setting`` and
``undeprecate_setting`` rewrote those columns in place and kept the old
signature, so the row still resolved on the machine that changed it while
every other machine refused it at sync apply (``settings_signature_invalid``)
— and, because publication state is part of a row's sync address, lost the
old copy too. That is how the autonomy ``browser`` capability contract and
implementation, promoted to ``published`` on one machine on 2026-09-30,
never existed on another.

Each test checks the row the way a receiving machine does:
``materialize._verify_settings_row``, the first step of sync apply.
"""

from __future__ import annotations

import json

import pytest

from tools.graph import settings_ops
from tools.graph.tests.settings_signing_harness import (  # noqa: F401 - fixture
    ORG,
    SET_ID,
    _provider_for,
    _rows,
    founded_org,
)
from tools.network.fleet_sync.materialize import _verify_settings_row


def _row(sid):
    return {r["id"]: r for r in _rows(ORG)}[sid]


def _a_peer_accepts(row, founded):
    return _verify_settings_row(row, founded.genesis_id) is None


def test_promote_signs_the_row_again_so_a_peer_accepts_it(founded_org):
    settings_ops.install_signer_provider(_provider_for(founded_org))
    sid = settings_ops.add_setting(SET_ID, 1, "contract", {"label": "browser"}, org=ORG)
    before = _row(sid)
    assert before["publication_state"] == "raw" and _a_peer_accepts(before, founded_org)

    settings_ops.promote_setting(sid, "published", org=ORG)

    after = _row(sid)
    assert after["publication_state"] == "published"
    assert after["signing_key"] == founded_org.delegate.public_hex
    assert after["signed_at"] >= before["signed_at"] and after["signature"] != before["signature"]
    assert json.loads(after["payload"]) == {"label": "browser"}
    assert _a_peer_accepts(after, founded_org)


def test_the_old_signature_does_not_cover_the_new_state(founded_org):
    """What a promote that kept the signature produced: a peer refuses it."""
    settings_ops.install_signer_provider(_provider_for(founded_org))
    sid = settings_ops.add_setting(SET_ID, 1, "stale", {"label": "x"}, org=ORG)
    stale = dict(_row(sid), publication_state="published")
    assert _verify_settings_row(stale, founded_org.genesis_id) == "settings_signature_invalid"


def test_deprecate_and_undeprecate_sign_the_row_again(founded_org):
    settings_ops.install_signer_provider(_provider_for(founded_org))
    old = settings_ops.add_setting(SET_ID, 1, "old", {"label": "old"}, org=ORG)
    new = settings_ops.add_setting(SET_ID, 1, "new", {"label": "new"}, org=ORG)

    settings_ops.deprecate_setting(old, org=ORG, successor_id=new)
    row = _row(old)
    assert row["deprecated"] == 1 and row["successor_id"] == new
    assert _a_peer_accepts(row, founded_org)

    settings_ops.undeprecate_setting(old, org=ORG)
    row = _row(old)
    assert row["deprecated"] == 0 and row["successor_id"] is None
    assert _a_peer_accepts(row, founded_org)


def test_promote_signs_a_row_written_before_a_signer_was_held(founded_org):
    settings_ops.install_signer_provider(lambda org: None)
    sid = settings_ops.add_setting(SET_ID, 1, "legacy", {"label": "x"}, org=ORG)
    assert _row(sid)["signature"] is None

    settings_ops.install_signer_provider(_provider_for(founded_org))
    settings_ops.promote_setting(sid, "published", org=ORG)

    row = _row(sid)
    assert row["signing_key"] == founded_org.delegate.public_hex
    assert _a_peer_accepts(row, founded_org)


def test_another_signers_row_is_not_re_signed_in_place(founded_org):
    """A signed row is its signer's statement (upsert_by_key's rule): the
    state change is refused, and the row is left exactly as it was."""
    their_member, theirs = founded_org.storage_member()
    settings_ops.install_signer_provider(_provider_for(founded_org, theirs, their_member.public_hex))
    sid = settings_ops.add_setting(SET_ID, 1, "theirs", {"label": "theirs"}, org=ORG)
    before = _row(sid)

    settings_ops.install_signer_provider(_provider_for(founded_org))
    with pytest.raises(settings_ops.SettingsSignerRefused) as refused:
        settings_ops.promote_setting(sid, "published", org=ORG)
    assert refused.value.reason == "signed_by_another_signer"
    with pytest.raises(settings_ops.SettingsSignerRefused):
        settings_ops.deprecate_setting(sid, org=ORG)

    assert _row(sid) == before
    assert _a_peer_accepts(before, founded_org)


def test_a_process_with_no_signer_still_changes_state(founded_org):
    """Unchanged for an unsigned destination: no signer held, the change is
    written and the row stays unsigned, as every write without one is."""
    settings_ops.install_signer_provider(lambda org: None)
    sid = settings_ops.add_setting(SET_ID, 1, "nosigner", {"label": "x"}, org=ORG)
    settings_ops.promote_setting(sid, "published", org=ORG)
    row = _row(sid)
    assert row["publication_state"] == "published" and row["signature"] is None
