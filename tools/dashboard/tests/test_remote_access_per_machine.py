"""The remote-access row is one per machine, keyed by its fleet machine id.

It was a fleet-replicated singleton: each machine's write overwrote the
others', so every machine linked to whichever origin was written last (SJC
read Home's Tailnet origin as its own, 2026-10-04).
"""

from __future__ import annotations

import importlib

import pytest

from tools.graph import settings_ops
from tools.graph.db import GraphDB
from tools.graph.schemas.registry import SchemaValidationError, validate_key

HOME = "aa" * 32
SJC = "bb" * 32
HOME_ORIGIN = "https://desktop.tail1234.ts.net"
SJC_ORIGIN = "https://sjc-2.tail1234.ts.net"


@pytest.fixture
def ra(tmp_path, monkeypatch):
    GraphDB.close_all_pooled()
    orgs = tmp_path / "orgs"
    orgs.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_API", raising=False)
    monkeypatch.delenv("GRAPH_ORG", raising=False)
    GraphDB.create_org_db("personal", type_="personal", path=orgs / "personal.db").close()
    GraphDB.close_all_pooled()
    importlib.import_module("tools.graph.schemas.dashboard_remote_access")
    module = importlib.import_module("tools.dashboard.remote_access")
    monkeypatch.setattr(module, "_status_cache", None)
    yield module
    GraphDB.close_all_pooled()


def _as(monkeypatch, ra, machine_id, served_names=()):
    """Act as one machine: its fleet id and the names its certificate serves."""
    monkeypatch.setattr(ra, "_this_machine_id", lambda: machine_id)
    monkeypatch.setattr(ra, "_served_tailnet_names", lambda cert_path=None: list(served_names))


def _row(origin):
    return {"mode": "tailscale", "origin": origin, "published_at": "2026-10-04T00:00:00.000Z"}


def _legacy(origin):
    from tools.graph.schemas.dashboard_remote_access import (
        REMOTE_ACCESS_KEY, REMOTE_ACCESS_REVISION, REMOTE_ACCESS_SET_ID)

    settings_ops.write_by_key(REMOTE_ACCESS_SET_ID, REMOTE_ACCESS_REVISION,
                              REMOTE_ACCESS_KEY, _row(origin), org=None)


def test_two_machines_keep_their_own_origins(ra, monkeypatch):
    _as(monkeypatch, ra, HOME, ["desktop.tail1234.ts.net"])
    ra.record(_row(HOME_ORIGIN))
    _as(monkeypatch, ra, SJC, ["sjc-2.tail1234.ts.net"])
    ra.record(_row(SJC_ORIGIN))

    assert ra.current()["origin"] == SJC_ORIGIN
    _as(monkeypatch, ra, HOME, ["desktop.tail1234.ts.net"])
    assert ra.current()["origin"] == HOME_ORIGIN
    from tools.graph.schemas.dashboard_remote_access import REMOTE_ACCESS_SET_ID
    keys = {m.key for m in settings_ops.read_owned_set(REMOTE_ACCESS_SET_ID, org=None).members}
    assert keys == {HOME, SJC}


def test_a_legacy_row_counts_only_on_the_machine_whose_certificate_serves_it(ra, monkeypatch):
    _legacy(HOME_ORIGIN + ":8080")
    _as(monkeypatch, ra, SJC, ["sjc-2.tail1234.ts.net"])
    assert ra.current() is None, "SJC must not read Home's origin as its own"
    _as(monkeypatch, ra, HOME, ["desktop.tail1234.ts.net"])
    assert ra.current()["origin"] == HOME_ORIGIN + ":8080"


def test_a_local_mode_legacy_row_is_attributed_to_no_machine(ra, monkeypatch):
    from tools.graph.schemas.dashboard_remote_access import (
        REMOTE_ACCESS_KEY, REMOTE_ACCESS_REVISION, REMOTE_ACCESS_SET_ID)

    settings_ops.write_by_key(REMOTE_ACCESS_SET_ID, REMOTE_ACCESS_REVISION, REMOTE_ACCESS_KEY,
                              {"mode": "local", "origin": "http://localhost:8080",
                               "published_at": "2026-10-04T00:00:00.000Z"}, org=None)
    _as(monkeypatch, ra, HOME, ["desktop.tail1234.ts.net"])
    assert ra.current() is None


def test_before_fleet_enrollment_the_shared_key_is_used(ra, monkeypatch):
    _as(monkeypatch, ra, None)
    ra.record(_row(HOME_ORIGIN))
    assert ra.current()["origin"] == HOME_ORIGIN
    from tools.graph.schemas.dashboard_remote_access import REMOTE_ACCESS_SET_ID
    keys = {m.key for m in settings_ops.read_owned_set(REMOTE_ACCESS_SET_ID, org=None).members}
    assert keys == {"default"}


def test_startup_moves_the_owners_legacy_row_to_its_machine_key(ra, monkeypatch):
    _legacy(HOME_ORIGIN)
    _as(monkeypatch, ra, HOME, ["desktop.tail1234.ts.net"])
    assert ra.seed_origin_from_certificate(environ={}) is None
    assert ra._read_row(HOME)["origin"] == HOME_ORIGIN


def _legacy_payload(payload):
    from tools.graph.schemas.dashboard_remote_access import (
        REMOTE_ACCESS_KEY, REMOTE_ACCESS_REVISION, REMOTE_ACCESS_SET_ID)

    settings_ops.write_by_key(REMOTE_ACCESS_SET_ID, REMOTE_ACCESS_REVISION,
                              REMOTE_ACCESS_KEY, payload, org=None)


def _seed_with_tailnet_certificate(ra, monkeypatch):
    monkeypatch.setattr(ra, "_tailnet_origin_verified_or_false", lambda origin, cert_path=None: True)
    return ra.seed_origin_from_certificate(environ={"DASHBOARD_DOMAIN": "sjc-2.tail1234.ts.net",
                                                  "DASHBOARD_PORT": "443"})


def test_startup_seeds_its_own_origin_past_another_machines_tailscale_row(ra, monkeypatch):
    # Home's synced Tailscale row names a host this certificate does not serve:
    # provably not ours, so this machine records its own origin.
    _legacy(HOME_ORIGIN)
    _as(monkeypatch, ra, SJC, ["sjc-2.tail1234.ts.net"])
    row = _seed_with_tailnet_certificate(ra, monkeypatch)
    assert row["origin"] == SJC_ORIGIN
    assert ra.current()["origin"] == SJC_ORIGIN
    assert ra._read_row("default")["origin"] == HOME_ORIGIN


def test_startup_keeps_a_local_mode_choice_unreplaced(ra, monkeypatch):
    _legacy_payload({"mode": "local", "origin": "http://localhost:8080",
                     "published_at": "2026-10-04T00:00:00.000Z"})
    _as(monkeypatch, ra, SJC, ["sjc-2.tail1234.ts.net"])
    assert _seed_with_tailnet_certificate(ra, monkeypatch) is None
    assert ra._read_row(SJC) is None
    assert ra._read_row("default")["mode"] == "local"


def test_startup_keeps_a_relay_choice_unreplaced(ra, monkeypatch):
    _legacy_payload({"mode": "autonomy", "origin": "https://dash.example.serve.auto.network",
                     "publisher": "personal", "reservation_id": "0b6a1f3e-2c4d-4e5f-8a9b-0c1d2e3f4a5b",
                     "app_label": "dash", "published_at": "2026-10-04T00:00:00.000Z"})
    _as(monkeypatch, ra, SJC, ["sjc-2.tail1234.ts.net"])
    assert _seed_with_tailnet_certificate(ra, monkeypatch) is None
    assert ra._read_row(SJC) is None
    assert ra._read_row("default")["reservation_id"] == "0b6a1f3e-2c4d-4e5f-8a9b-0c1d2e3f4a5b"


def test_startup_seeds_its_own_origin_when_no_row_exists(ra, monkeypatch):
    _as(monkeypatch, ra, SJC, ["sjc-2.tail1234.ts.net"])
    row = _seed_with_tailnet_certificate(ra, monkeypatch)
    assert row["origin"] == SJC_ORIGIN
    assert ra._read_row(SJC)["origin"] == SJC_ORIGIN


def test_startup_drops_the_old_listener_port_from_this_machines_tailnet_row(ra, monkeypatch):
    _as(monkeypatch, ra, HOME, ["desktop.tail1234.ts.net"])
    ra.record(_row(HOME_ORIGIN + ":8080"))
    _as(monkeypatch, ra, SJC, ["sjc-2.tail1234.ts.net"])
    ra.record(_row(SJC_ORIGIN + ":8080"))

    _as(monkeypatch, ra, HOME, ["desktop.tail1234.ts.net"])
    assert ra.seed_origin_from_certificate(environ={}) is None
    assert ra._read_row(HOME)["origin"] == HOME_ORIGIN
    assert ra._read_row(SJC)["origin"] == SJC_ORIGIN + ":8080", "only this machine's own row"


def test_startup_moves_and_corrects_the_owners_legacy_tailnet_row(ra, monkeypatch):
    _legacy(HOME_ORIGIN + ":8080")
    _as(monkeypatch, ra, HOME, ["desktop.tail1234.ts.net"])
    ra.seed_origin_from_certificate(environ={})
    assert ra._read_row(HOME)["origin"] == HOME_ORIGIN


def test_keys_are_machine_ids_or_the_pre_enrollment_key():
    importlib.import_module("tools.graph.schemas.dashboard_remote_access")
    validate_key("autonomy.dashboard.remote-access", 1, HOME)
    validate_key("autonomy.dashboard.remote-access", 1, "default")
    with pytest.raises(SchemaValidationError):
        validate_key("autonomy.dashboard.remote-access", 1, "sjc-2")
