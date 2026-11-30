"""Your own member profile in one organization: read, edit, photo (auto-334wu).

The routes' boundaries are stubbed: the storage-delegate index (persona),
the signer, the settings store (in memory) and the Personal profile. What is
exercised is the route's own contract: the Personal default before a row
exists, merge-on-edit, refusal without a signer, and catalog refusals.
"""

from __future__ import annotations

import io
import json
import types

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import member_profile_routes, operator_messages

PERSONA = "ab" * 32
AVATAR = "0192a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b"
COPIED = "0192a1b2-c3d4-7e5f-8a9b-000000000001"   # the Personal photo, copied into the org


@pytest.fixture
def env(monkeypatch):
    from tools.dashboard import api_auth, org_storage_delegate, personal_profile
    from tools.graph import ops as graph_ops, settings_ops

    state = {"rows": {}, "persona": PERSONA, "signer": True, "attached": []}
    monkeypatch.setattr(api_auth, "require_global_api_authority", lambda request: None)
    monkeypatch.setattr(org_storage_delegate, "prepare", lambda slug: {
        "delegate_metadata": {"persona_pub": state["persona"]} if state["persona"] else {}})
    monkeypatch.setattr(org_storage_delegate, "signing_context",
                        lambda slug: object() if state["signer"] else None)
    state["personal"] = {"display_name": "Alex Rivera", "biography": "Builds things.",
                         "avatar_attachment_id": AVATAR}
    monkeypatch.setattr(personal_profile, "get_effective_profile", lambda: dict(state["personal"]))
    from tools.dashboard import member_directory

    def presentation(slug):
        name = state["personal"]["display_name"]
        return {"display_name": name, "byline": state["personal"]["biography"],
                "avatar": COPIED, "color": ""} if name else None

    monkeypatch.setattr(member_directory, "presentation_from_personal_profile", presentation)

    def read_set_key(set_id, key, *, org=None, **kwargs):
        payload = state["rows"].get((org, key))
        return {"payload": dict(payload)} if payload is not None else None

    def upsert_by_key(set_id, revision, key, payload, *, org=None, state=None, **kwargs):
        rows[(org, key)] = dict(payload)

    rows = state["rows"]
    monkeypatch.setattr(settings_ops, "read_set_key", read_set_key)
    monkeypatch.setattr(settings_ops, "upsert_by_key", upsert_by_key)

    def attach_file(path, *, org, **kwargs):
        state["attached"].append(org)
        return {"id": AVATAR}

    monkeypatch.setattr(graph_ops, "attach_file", attach_file)
    client = TestClient(Starlette(routes=member_profile_routes.ROUTES))
    return types.SimpleNamespace(client=client, state=state)


def _codes(response):
    return [m["code"] for m in response.json()["messages"]]


def test_before_a_row_exists_the_personal_profile_is_the_unpersisted_default(env):
    r = env.client.get("/api/orgs/acme/member-profile")
    assert r.status_code == 200
    profile = r.json()["profile"]
    assert profile["persisted"] is False
    assert (profile["display_name"], profile["byline"]) == ("Alex Rivera", "Builds things.")
    assert profile["avatar_url"] == f"/api/attachment/{AVATAR}?org=personal"
    assert env.state["rows"] == {}, "reading writes nothing"


def test_a_first_edit_starts_from_what_was_shown(env):
    """No row yet: changing only the byline keeps the Personal name and
    photo the form showed, as the first row write_own would have written."""
    r = env.client.put("/api/orgs/acme/member-profile", json={"byline": "Ops at Acme"})
    assert r.status_code == 200, r.text
    assert env.state["rows"][("acme", PERSONA)] == {
        "display_name": "Alex Rivera", "byline": "Ops at Acme", "avatar": COPIED, "color": ""}


def test_an_edit_merges_into_the_row_and_keeps_the_photo(env):
    env.state["rows"][("acme", PERSONA)] = {"display_name": "Alex", "byline": "x",
                                            "avatar": AVATAR, "color": ""}
    r = env.client.put("/api/orgs/acme/member-profile", json={"byline": "Ops at Acme"})
    assert r.status_code == 200
    assert env.state["rows"][("acme", PERSONA)] == {
        "display_name": "Alex", "byline": "Ops at Acme", "avatar": AVATAR, "color": ""}
    profile = r.json()["profile"]
    assert profile["persisted"] is True
    assert profile["avatar_url"] == f"/api/attachment/{AVATAR}?org=acme"


def test_a_row_is_written_only_in_its_own_organization(env):
    env.client.put("/api/orgs/acme/member-profile", json={"display_name": "Alex at Acme"})
    assert list(env.state["rows"]) == [("acme", PERSONA)]


def test_without_the_signer_an_edit_is_refused_and_nothing_is_written(env):
    env.state["signer"] = False
    r = env.client.put("/api/orgs/acme/member-profile", json={"display_name": "Alex"})
    assert r.status_code == 409
    assert _codes(r) == ["member_profile.signer_unavailable"]
    assert env.state["rows"] == {}


def test_no_persona_in_the_organization_is_a_catalog_refusal(env):
    env.state["persona"] = None
    r = env.client.get("/api/orgs/acme/member-profile")
    assert r.status_code == 404
    assert _codes(r) == ["member_profile.no_persona"]
    assert operator_messages.render(r.json()["messages"][0]).startswith(
        "This dashboard has no identity for you in acme")


def test_a_blank_name_is_refused(env):
    r = env.client.put("/api/orgs/acme/member-profile", json={"display_name": "  "})
    assert r.status_code == 400
    assert _codes(r) == ["member_profile.name_required"]


@pytest.mark.parametrize("body", [{}, {"avatar": AVATAR}, {"display_name": "A", "color": "red"}, []])
def test_an_edit_takes_only_name_and_byline(env, body):
    r = env.client.put("/api/orgs/acme/member-profile", json=body)
    assert r.status_code == 400


def test_a_photo_is_stored_in_the_organization_and_set_on_the_row(env, monkeypatch):
    from tools.dashboard import profile_image

    monkeypatch.setattr(profile_image, "process_profile_image",
                        lambda data, crop: types.SimpleNamespace(canonical_webp=b"webp"))
    r = env.client.post(
        "/api/orgs/acme/member-profile/avatar",
        files={"avatar": ("me.png", io.BytesIO(b"png"), "image/png")},
        data={"crop": json.dumps({"x": 0, "y": 0, "size": 1})},
    )
    assert r.status_code == 200, r.text
    assert env.state["attached"] == ["acme"]
    row = env.state["rows"][("acme", PERSONA)]
    assert row["avatar"] == AVATAR
    assert row["display_name"] == "Alex Rivera", "a first row starts from Personal"


def test_a_photo_with_no_name_to_go_with_it_is_refused_before_it_is_stored(env, monkeypatch):
    from tools.dashboard import profile_image

    env.state["personal"]["display_name"] = ""
    monkeypatch.setattr(profile_image, "process_profile_image",
                        lambda data, crop: types.SimpleNamespace(canonical_webp=b"webp"))
    r = env.client.post(
        "/api/orgs/acme/member-profile/avatar",
        files={"avatar": ("me.png", io.BytesIO(b"png"), "image/png")},
        data={"crop": json.dumps({"x": 0, "y": 0, "size": 1})},
    )
    assert r.status_code == 400
    assert _codes(r) == ["member_profile.name_required"]
    assert env.state["attached"] == [], "no attachment left behind in the organization"


def test_removing_the_photo_clears_only_the_photo(env):
    env.state["rows"][("acme", PERSONA)] = {"display_name": "Alex", "byline": "b",
                                            "avatar": AVATAR, "color": ""}
    r = env.client.delete("/api/orgs/acme/member-profile/avatar")
    assert r.status_code == 200
    assert env.state["rows"][("acme", PERSONA)] == {
        "display_name": "Alex", "byline": "b", "avatar": "", "color": ""}
