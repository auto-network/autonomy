"""Isolation: a workspace defined in one organization must not change what
another organization's launches and dispatches resolve (sweep findings E7, E8).

The fixture is a real per-org Settings tree: ``anchore.db`` (sorts before
``autonomy``), ``autonomy.db`` and ``personal.db``. Workspace rows are written
with the real Settings writer and read back through the real
``agents.workspace_settings`` / ``agents.dispatcher`` functions.
"""

from __future__ import annotations

import pytest

from agents import dispatcher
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


# ── E8: dispatch routing by dispatch_labels ─────────────────────────


def test_bead_is_not_routed_to_foreign_workspace_sharing_a_label(two_orgs):
    """A bead belonging to organization A is routed only to a workspace of
    organization A, even if a workspace in organization B declares a
    matching dispatch label."""
    _workspace(ORG_A, "autonomy-rig", A_IMAGE, labels=("area:core",))
    _workspace(ORG_B, "anchore-rig", B_IMAGE, labels=("area:core",))

    ws = dispatcher.project_for_bead({"labels": ["org:autonomy", "area:core"]})

    assert ws is not None
    assert (ws.id, ws.graph_project) == ("autonomy-rig", ORG_A), (
        f"{ORG_A} bead routed to {ws.graph_project}'s workspace {ws.id!r}"
    )
    assert dispatcher.image_for_bead(
        {"labels": ["org:autonomy", "area:core"]}
    ) == A_IMAGE


def test_a_store_listed_twice_does_not_hide_its_own_workspaces(two_orgs):
    """A slug is one store. The inventory lists ``personal`` twice when a
    legacy ``orgs/personal.db`` sits beside the relocated local store
    (``data/personal.db``), and every read of the slug resolves to the same
    file, so its workspaces are one organization's, not a collision."""
    from tools.graph import org_ops

    GraphDB.create_org_db("personal", type_="personal",
                          path=two_orgs.parent / "personal.db").close()
    GraphDB.close_all_pooled()
    _workspace("personal", "getting-started", "autonomy/getting-started")
    assert [r.slug for r in org_ops.list_orgs()].count("personal") == 2   # the case

    assert load_workspaces()["getting-started"].image == "autonomy/getting-started"
    assert get_workspace("getting-started").graph_project == "personal"
