"""Shared L2 harness for organization vault tests: a founded multi-member
organization (the storagekit ``World``), a test-only organization-homed vaulted
set, and the production seams a member's dashboard uses to seal, provision and
open.

A plain module, not a test file: pytest imports test files under a name rooted
at the first directory without ``__init__.py`` (``vault.tests...``), so a test
importing another test module by its full name loads it twice and registers
its schema twice. Every importer reaches this module under one name.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_SK = Path(__file__).resolve().parents[2] / "network" / "storagekit" / "tests"
sys.path.insert(0, str(_SK))

# Load the storagekit multi-member org harness under a unique name — a bare
# ``import conftest`` resolves to the repo-root conftest, not this one.
_spec = importlib.util.spec_from_file_location("sk_org_conftest", _SK / "conftest.py")
_sk = importlib.util.module_from_spec(_spec)
sys.modules["sk_org_conftest"] = _sk
_spec.loader.exec_module(_sk)
World = _sk.World  # noqa: E402

from tools.graph.schemas.registry import (  # noqa: E402
    SettingSchema, field, home, keyed_per_entity, publication_band, vaulted,
)
from tools.network.storagekit.keycontrol import KeyControlStore  # noqa: E402
from tools.vault.key_holder import VaultKeyCache, build_key_holder, _scoped_db  # noqa: E402
from tools.vault.storage_object import open_revision  # noqa: E402
from tools.vault.unlock import open_generation_keys  # noqa: E402


TEST_SET = "test.vault.org.audited"
ORG = "acme"


@home("organization")
@publication_band(max="raw")
@keyed_per_entity(key_strategy="setting_name")
@vaulted("audited")
class _OrgVaultedTestSet(SettingSchema):
    """A test-only org-homed vaulted set, so the sealer routes to an org store."""

    set_id = TEST_SET
    schema_revision = 1
    value: str = field(required=True, description="the secret")


def _ledger_provider(world):
    def provider(_set_id, _org):
        return (
            world.fold(),
            lambda heads: world.fold(heads=list(heads)),
            world.ancestry,
        )
    return provider


def _member_reads(locator, kem_private):
    """What a member holding *kem_private* can read at *locator*, or None.

    Exactly the login-recovery path: open every grant addressed to this
    member's credential into generation keys, then read the revision. A member
    with no grant for the revision's generation recovers nothing for it and
    cannot open — which is what removal must produce."""
    with KeyControlStore(_scoped_db(TEST_SET, ORG)) as kc:
        gens = open_generation_keys(kem_private, kc.accepted_grants(), kc.states)
    cache = VaultKeyCache()
    for state_id, generation_key in gens.items():
        cache.add(state_id, generation_key)
    control = build_key_holder(cache)(set_id=TEST_SET, org=ORG)
    try:
        return open_revision(
            locator, holdings=control.holdings, content_store=control.content_store
        )
    except Exception:
        return None


def _admission_dashboard(monkeypatch, world, grantor, cache):
    """The approver's dashboard seams, as its unlock leaves them.

    Provisioning then runs the PRODUCTION helper that ``claim_service.admit``
    and the sign-in repair both call; only its process seams — the shared
    key cache, the storage author and the fold — point at this world."""
    from tools.dashboard import unlock_routes

    monkeypatch.setattr(unlock_routes, "_VAULT_CACHE", {"cache": cache})
    monkeypatch.setattr(unlock_routes, "_agent_delegate", lambda org: grantor)
    monkeypatch.setattr(
        unlock_routes, "_fold_for", lambda slug: _ledger_provider(world)(TEST_SET, slug)
    )
    return lambda: unlock_routes.provision_organization_members(ORG)


def _publish(world, persona):
    """The member publishes their KEM credential into key control."""
    with KeyControlStore(_scoped_db(TEST_SET, ORG)) as kc:
        kc.accept_credential(world.principals[persona.public_hex]["credential"])
