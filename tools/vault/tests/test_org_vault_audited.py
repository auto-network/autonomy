"""auto-r2lpw.7: an organization's audited secrets are rows of its own store
(``autonomy.org.vault.audited``, graph://52d41773-fb9 §7.1)."""

from __future__ import annotations

from tools.graph.schemas import registry
from tools.graph.schemas.vault_credential import ORG_VAULT_AUDITED_SET_ID as SET_ID


def test_the_set_is_an_organization_audited_vault_signed_by_the_delegate():
    assert registry.declared_home(SET_ID) == "organization"
    assert registry.declared_vault_tier(SET_ID) == "audited"
    assert registry.signer_declaration(SET_ID, 1) == {"tier": "delegate", "explicit": True}
    # The store is the organization's: the key is the bare credential name.
    assert registry.declared_org_writeback_key_strategy(SET_ID) is None
