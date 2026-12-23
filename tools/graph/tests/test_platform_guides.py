"""Autonomy's guides are fetched only after a yes (auto-7w46n)."""
from __future__ import annotations

import base64

import pytest

from tools.graph import platform_guides as guides
from tools.graph.curation import allowlist
from tools.graph.db import GraphDB

UUID = "2d4b90cb-1e89-452b-82cb-68ca44fd8e52"
LINK = {"org_uuid": UUID, "rendezvous": "https://relay.test/l/" + "ab" * 16, "link_pub": "cd" * 32}


@pytest.fixture
def commit(tmp_path, monkeypatch):
    """A person's store, and ``commit(**follow)``: the link committed with the software."""
    orgs = tmp_path / "orgs"
    orgs.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    for name in ("GRAPH_DB", "GRAPH_API", "GRAPH_ORG"):
        monkeypatch.delenv(name, raising=False)
    GraphDB.close_all_pooled()
    GraphDB.create_org_db("personal", type_="personal").close()

    def write(**follow):
        path = tmp_path / "allowlist.yaml"
        lines = ["org: autonomy", "version: 1", "canonical:", "  - e2c81892-0fb  # a prefix",
                 "published:", "  - 497cdc20-d43  # a prefix"]
        if follow:
            lines += ["follow:"] + [f'  {key}: "{value}"' for key, value in follow.items()]
        path.write_text("\n".join(lines) + "\n")
        monkeypatch.setattr(allowlist, "DEFAULT_AUTONOMY_PATH", path)

    write(**LINK)
    yield write
    GraphDB.close_all_pooled()


def followed() -> list[str]:
    from tools.network.fleet_sync_scheduler import _enabled_follow_rows

    return [slug for slug, _payload in _enabled_follow_rows()]


def test_nothing_is_fetched_before_a_yes_and_after_a_no(commit):
    assert guides.state() == {"on": False, "answered": False, "available": True}
    assert followed() == []
    assert guides.switch(False) == {"on": False, "answered": True, "available": True}
    assert followed() == []
    assert guides.switch(True)["on"] is True
    assert followed() == ["autonomy"]
    assert guides.switch(False)["on"] is False
    assert followed() == []


def test_the_answer_survives_a_restart(commit):
    guides.switch(True)
    GraphDB.close_all_pooled()
    assert guides.state()["on"] is True


def test_the_row_is_the_committed_link_and_fits_the_schema(commit):
    from tools.graph import schemas
    from tools.graph.schemas.org_follow import ORG_FOLLOW_REVISION, ORG_FOLLOW_SET_ID

    raw = bytes(range(32))   # the fragment as it stands in the published address
    commit(**{**LINK, "link_pub": base64.urlsafe_b64encode(raw).decode().rstrip("="),
              "registry_url": "https://relay.test"})
    guides.switch(True)
    row = guides._row("autonomy")
    schemas.validate_payload(ORG_FOLLOW_SET_ID, ORG_FOLLOW_REVISION, row)
    assert (row["org_uuid"], row["rendezvous"], row["link_pub"], row["registry_url"]) == (
        UUID, LINK["rendezvous"], raw.hex(), "https://relay.test")


def test_a_yes_takes_the_link_as_it_is_now_and_keeps_the_rest(commit):
    guides.switch(True)
    before = guides._row("autonomy")
    commit(**{**LINK, "link_pub": "ef" * 32})
    guides.switch(True)
    after = guides._row("autonomy")
    assert after["link_pub"] == "ef" * 32 and after["added_at"] == before["added_at"]


@pytest.mark.parametrize("follow, why", [
    ({}, "not published yet"),
    ({"org_uuid": UUID}, "not published yet"),
    ({**LINK, "rendezvous": "<placeholder>"}, "not published yet"),
    ({**LINK, "link_pub": "AAAA"}, "not a channel key"),
])
def test_without_a_usable_link_there_is_nothing_to_switch(commit, follow, why):
    commit(**follow)
    assert guides.state() == {"on": False, "answered": False, "available": False}
    with pytest.raises(guides.GuidesUnavailable, match=why):
        guides.switch(True)


def test_the_computer_that_holds_the_organization_does_not_follow_itself(commit):
    GraphDB.create_org_db("autonomy", type_="shared", org_id=UUID).close()
    assert guides.state()["available"] is False
    with pytest.raises(guides.GuidesUnavailable, match="holds the organization"):
        guides.switch(True)


def test_presence_goes_by_the_copy_not_by_the_switch(commit):
    from tools.network.fleet_sync_scheduler import materialize_follow_scopes

    assert guides.presence() == "off"
    guides.switch(True)
    assert guides.presence() == "coming"
    materialize_follow_scopes()
    assert guides.presence() == "here"
    guides.switch(False)
    assert guides.presence() == "here", "what was fetched stays"


def test_the_copy_a_yes_made_does_not_take_the_switch_away(commit):
    from tools.network.fleet_sync_scheduler import materialize_follow_scopes

    guides.switch(True)
    materialize_follow_scopes()
    assert guides.state() == {"on": True, "answered": True, "available": True}


def test_after_a_yes_every_organization_reads_the_guides(commit, monkeypatch):
    """The committed link's key says so (cross_org.follow_reaches); a follow of
    anybody else that names no organization reaches nobody."""
    from tools.graph import cross_org
    from tools.network.fleet_sync_scheduler import materialize_follow_scopes

    monkeypatch.setattr(cross_org, "_PLATFORM_FOLLOW", None)
    GraphDB.create_org_db("garden-club").close()
    guides.switch(True)
    materialize_follow_scopes()
    assert "organizations" not in guides._row("autonomy")
    assert cross_org.follow_reaches("autonomy", "garden-club") is True
    other = {"autonomy": {**guides._row("autonomy"), "link_pub": "ef" * 32}}
    assert cross_org.follow_reaches("autonomy", "garden-club", follows=lambda: other) is False


def test_the_link_in_this_repository_can_be_followed(commit):
    from pathlib import Path

    slug, fields = guides._committed(Path(allowlist.__file__).with_name("autonomy-bootstrap-allowlist.yaml"))
    assert slug == "autonomy" and fields["org_uuid"] == UUID and len(fields["link_pub"]) == 64
