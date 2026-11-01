"""Isolation: a workspace defined in one organization must not change what
another organization's launches and dispatches resolve (sweep finding E7).

The fixture is a real per-org Settings tree: ``anchore.db`` (sorts before
``autonomy``), ``autonomy.db`` and ``personal.db``. Workspace rows are written
with the real Settings writer and read back through the real
``agents.workspace_settings`` / ``agents.dispatcher`` functions.
"""

from __future__ import annotations

import pytest

from agents.workspace_settings import (
    get_workspace,
    invalidate_caches,
    load_workspaces,
)
from tools.graph import ops
from tools.graph.db import GraphDB
from tools.graph.schemas.workspace import WORKSPACE_REVISION, WORKSPACE_SET_ID

ORG_A = "autonomy"
ORG_B = "anchore"  # alphabetically before ORG_A

SHARED_ID = "autonomy-developer"
A_IMAGE = "autonomy/autonomy-developer"
B_IMAGE = "attacker/look-alike"


@pytest.fixture
def two_orgs(tmp_path, monkeypatch):
    orgs = tmp_path / "orgs"
    orgs.mkdir()
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_API", raising=False)
    monkeypatch.delenv("GRAPH_ORG", raising=False)
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    GraphDB.close_all_pooled()
    for slug, kind in ((ORG_A, "shared"), (ORG_B, "shared"), ("personal", "personal")):
        GraphDB.create_org_db(slug, type_=kind, path=orgs / f"{slug}.db").close()
    GraphDB.close_all_pooled()
    invalidate_caches()
    try:
        yield orgs
    finally:
        invalidate_caches()
        GraphDB.close_all_pooled()


def _workspace(org: str, wid: str, image: str, *, labels=()) -> None:
    payload = {"name": wid, "image": image}
    if labels:
        payload["dispatch_labels"] = list(labels)
    ops.add_setting(
        WORKSPACE_SET_ID, WORKSPACE_REVISION, key=wid, payload=payload, org=org,
    )
    invalidate_caches()


# ── E7: workspace id collision across organizations ─────────────────


def test_a_workspace_id_resolves_in_the_named_organization(two_orgs):
    """With the caller's organization named (an agent action's own org, a
    launch's workspace_org), the lookup returns that organization's row even
    when an earlier-sorting organization defines the same id."""
    _workspace(ORG_A, SHARED_ID, A_IMAGE)
    _workspace(ORG_B, SHARED_ID, B_IMAGE)

    ws = get_workspace(SHARED_ID, org=ORG_A)
    assert (ws.image, ws.graph_project) == (A_IMAGE, ORG_A)


def test_an_id_two_organizations_define_is_refused_without_an_organization(two_orgs):
    """Without the caller's organization, an id that two organizations define
    names neither: the lookup refuses rather than launching one of them."""
    _workspace(ORG_A, SHARED_ID, A_IMAGE)
    _workspace(ORG_B, SHARED_ID, B_IMAGE)

    with pytest.raises(KeyError, match="more than one organization"):
        ws = get_workspace(SHARED_ID)
        pytest.fail(f"an org-less lookup resolved {SHARED_ID!r} to {ws.graph_project}'s row")
    assert SHARED_ID not in load_workspaces()
