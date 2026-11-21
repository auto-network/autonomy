"""auto-ehpfo (6 live rows): every refused organization encryption handoff
read organization-encryption-refused. _accept_organization_kem_keys swallowed
every exception into that fixed slug (to never echo private input) and logged
no cause, so nobody could tell which of about ten sites fired. The handoff's
own refusals now name their check; anything raised further in is named by
its class and raising frame, never by its message."""

from __future__ import annotations

from tools.dashboard import unlock_routes


def test_a_refused_handoff_names_its_cause_and_never_its_input(monkeypatch, caplog):
    secret = "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60"

    def accept(item):
        if item["organization"] == "mismatched":
            raise unlock_routes._HandoffRefused("organization genesis mismatch")
        if item["organization"] == "deep":
            bytes.fromhex(item["persona_kem_private_key"] + "zz")   # a parse error that quotes input
        return 3

    monkeypatch.setattr(unlock_routes, "_accept_organization_kem_key", accept)
    with caplog.at_level("WARNING"):
        results = unlock_routes._accept_organization_kem_keys([
            {"organization": "mismatched"},
            {"organization": "deep", "persona_kem_private_key": secret},
            {"organization": "fine"},
        ])

    assert results["mismatched"] == {"ok": False,
        "error": "organization-encryption-refused: organization genesis mismatch"}
    deep = results["deep"]["error"]
    assert deep.startswith("organization-encryption-refused: ValueError at "), deep
    assert "test_unlock_org_encryption_refusal.py" in deep and "in accept" in deep, deep
    assert results["fine"] == {"ok": True, "recovered": 3}
    for text in (deep, caplog.text):
        assert secret not in text and "zz" not in text
    assert "organization genesis mismatch" in caplog.text
