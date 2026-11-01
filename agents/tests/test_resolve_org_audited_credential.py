"""auto-r2lpw.7: a workspace vault link ``<org>:<name>`` delivers the
organization's own audited secret first, then the personal ``<org>:`` row
(operator 2026-10-23: "Arguably it should search the org vault first!").
The fail-closed cases are unchanged."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from agents import session_launcher
from tools.graph import ops, settings_ops
from tools.graph.db import GraphDBMissing
from tools.graph.schemas.vault_credential import (
    ORG_VAULT_AUDITED_SET_ID as ORG_SET,
    VAULT_AUDITED_SET_ID as PERSONAL_SET,
)


def _row(key, value=None, vault_error=None):
    return SimpleNamespace(key=key, payload=None if value is None else {"value": value},
                           vault_error=vault_error)


@pytest.fixture
def stores(monkeypatch):
    """``{(set_id, org): [rows]}``; an org absent from ``present`` has no
    database on this machine."""
    data: dict = {}
    present = {"anchore"}
    reads: list = []

    def read_set(set_id, *, org=None, peers=None, key_equals=None):
        reads.append((set_id, org, key_equals))
        if org is not None and org not in present:
            raise GraphDBMissing(f"no database for {org}")
        rows = [r for r in data.get((set_id, org), []) if r.key == key_equals]
        return SimpleNamespace(members=rows)

    monkeypatch.setattr(ops, "read_set", read_set)
    monkeypatch.setattr(settings_ops, "_vault_key_holder", object(), raising=False)
    return SimpleNamespace(data=data, present=present, reads=reads)


def test_the_organization_row_wins_over_the_personal_one(stores):
    stores.data[(ORG_SET, "anchore")] = [_row("jira.token", "from-org")]
    stores.data[(PERSONAL_SET, None)] = [_row("anchore:jira.token", "from-personal")]
    assert session_launcher._resolve_credential("anchore:jira.token") == "from-org"
    assert stores.reads[0] == (ORG_SET, "anchore", "jira.token")


def test_without_an_organization_row_the_personal_row_is_delivered(stores):
    stores.data[(PERSONAL_SET, None)] = [_row("anchore:jira.token", "from-personal")]
    assert session_launcher._resolve_credential("anchore:jira.token") == "from-personal"


def test_an_organization_this_machine_does_not_hold_falls_through_to_personal(stores):
    stores.present.clear()
    stores.data[(PERSONAL_SET, None)] = [_row("anchore:jira.token", "from-personal")]
    assert session_launcher._resolve_credential("anchore:jira.token") == "from-personal"


def test_an_organization_row_that_does_not_open_fails_closed(stores):
    stores.data[(ORG_SET, "anchore")] = [
        _row("jira.token", vault_error=SimpleNamespace(reason="VAULT_NO_KEY_HOLDER"))]
    stores.data[(PERSONAL_SET, None)] = [_row("anchore:jira.token", "from-personal")]
    assert session_launcher._resolve_credential("anchore:jira.token") is None


def test_a_bare_key_reads_only_the_personal_set(stores):
    stores.data[(PERSONAL_SET, None)] = [_row("github.token", "gh")]
    assert session_launcher._resolve_credential("github.token") == "gh"
    assert [r[0] for r in stores.reads] == [PERSONAL_SET]
