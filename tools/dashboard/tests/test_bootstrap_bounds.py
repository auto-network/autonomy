"""The org:join bootstrap reply is bounded (operator ruling 2026-09-13).

A joiner is seeded with SOME peers to dial, not the whole directory: the
sponsor's own rows first, then the machines this node most recently
synced with, capped at BOOTSTRAP_ROW_CAP. Photos never ride the bootstrap;
they replicate with the directory row on the joiner's first org pull.
"""
from __future__ import annotations

from tools.dashboard import claim_service, member_directory
from tools.network import fleet_org_reachability


def _row(i: int, persona: str, updated_at: int) -> tuple[str, dict]:
    key = f"{i:064x}"
    return key, {"machine_pub": key, "persona_pub": persona,
                 "addresses": [f"ws://m{i}:9410"], "updated_at": updated_at}


def test_reachability_rows_are_capped_own_first_then_most_recently_synced(monkeypatch):
    own = "a" * 64
    rows = dict(_row(i, f"{i:064x}", updated_at=1_000 + i) for i in range(1, 2001))
    rows.update([_row(0, own, updated_at=1)])  # own row: oldest, must lead
    recency = {f"{i:064x}": 5_000_000 - i for i in range(1, 1_500)}  # 1 synced most recently
    monkeypatch.setattr(fleet_org_reachability, "read_rows", lambda path: rows)
    monkeypatch.setattr(claim_service, "_peer_recency", lambda path: recency)
    monkeypatch.setattr("tools.graph.db._org_db_path", lambda org: "/nonexistent")

    out = claim_service._reachability_rows("acme", own)

    assert len(out) == claim_service.BOOTSTRAP_ROW_CAP == 1024
    assert out[0]["persona_pub"] == own
    synced = [r["key"] for r in out[1:]]
    assert synced == [f"{i:064x}" for i in range(1, 1024)]


def test_reachability_rows_under_the_cap_never_touch_peer_state(monkeypatch):
    rows = dict(_row(i, f"{i:064x}", updated_at=i) for i in range(1, 4))
    monkeypatch.setattr(fleet_org_reachability, "read_rows", lambda path: rows)
    monkeypatch.setattr("tools.graph.db._org_db_path", lambda org: "/nonexistent")
    monkeypatch.setattr(claim_service, "_peer_recency",
                        lambda path: (_ for _ in ()).throw(AssertionError("read")))
    assert len(claim_service._reachability_rows("acme", None)) == 3


def test_member_profiles_drop_photos_follow_reachability_order_and_cap(monkeypatch):
    own = "a" * 64
    directory = [{"persona_pub": f"{i:064x}", "display_name": f"m{i}",
                  "avatar": "data:image/png;base64,AAAA"} for i in range(1, 1_300)]
    directory.append({"persona_pub": own, "display_name": "Alice",
                      "avatar": "data:image/png;base64,BBBB"})
    monkeypatch.setattr(member_directory, "rows", lambda slug: directory)
    reachability = [{"persona_pub": f"{i:064x}"} for i in (7, 3, 9)]

    out = claim_service._member_profiles("acme", reachability, own)

    assert len(out) == claim_service.BOOTSTRAP_ROW_CAP
    assert [r["display_name"] for r in out[:4]] == ["Alice", "m7", "m3", "m9"]
    assert all("avatar" not in r for r in out)
    assert all(r["display_name"] for r in out)


class _Member:
    claim_id = "claim"


class _State:
    members = {"f" * 64: _Member()}
    valid = {"claim": True}


class _Event:
    def __init__(self, i: int):
        self.i = i

    def to_json(self) -> bytes:
        return f'{{"i":{self.i}}}'.encode()


class _Ledger:
    genesis_id = "b" * 64

    def __init__(self, n: int):
        self.n = n

    def __len__(self) -> int:
        return self.n


class _Store:
    def __init__(self, n: int):
        self.ledger = _Ledger(n)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def fold(self, now):
        return _State()

    def events(self):
        return [_Event(i) for i in range(self.ledger.n)]


def _admitted_bootstrap(monkeypatch, n: int):
    monkeypatch.setattr(claim_service, "_open", lambda org: _Store(n))
    # These tests are about paging; the persona's proof is tested elsewhere.
    monkeypatch.setattr(claim_service, "_bootstrap_proof_ok", lambda *a: True)
    monkeypatch.setattr(claim_service, "_own_persona", lambda genesis: None)
    monkeypatch.setattr(claim_service, "_reachability_rows", lambda org, own: [])
    monkeypatch.setattr(claim_service, "_member_profiles", lambda org, rows, own: [])


def test_bootstrap_pages_the_ledger(monkeypatch):
    page = claim_service.BOOTSTRAP_EVENT_PAGE
    _admitted_bootstrap(monkeypatch, page + 3)
    first = claim_service.bootstrap("acme", "e" * 64, "f" * 64)
    assert first["status"] == "ok" and first["more"] is True
    assert len(first["events"]) == page
    second = claim_service.bootstrap("acme", "e" * 64, "f" * 64, after=page)
    assert second["more"] is False
    assert [e for e in second["events"]] == [f'{{"i":{i}}}' for i in range(page, page + 3)]
    past = claim_service.bootstrap("acme", "e" * 64, "f" * 64, after=page + 3)
    assert past["events"] == [] and past["more"] is False


def test_bootstrap_small_ledger_is_one_page(monkeypatch):
    _admitted_bootstrap(monkeypatch, 4)
    reply = claim_service.bootstrap("acme", "e" * 64, "f" * 64)
    assert len(reply["events"]) == 4 and reply["more"] is False


def test_bootstrap_carries_the_sponsor_current_checkpoint(monkeypatch):
    """The joiner adopts by folding the bundled events at the served
    checkpoint's head (OrgAdmission.tla rule bundle_adopt), so the bundle
    must carry the sponsor's currently adopted record; None when the sponsor
    has adopted nothing yet."""
    from tools.dashboard import membership_checkpoint as cp
    _admitted_bootstrap(monkeypatch, 3)
    record = {"org": "u" * 36, "seq": 4, "members_root": "m" * 64,
              "checkpointers_root": "c" * 64, "ledger_head": "h" * 64}
    monkeypatch.setattr(cp, "_cached_adopted", lambda org: record)
    reply = claim_service.bootstrap("acme", "e" * 64, "f" * 64)
    assert reply["checkpoint"] == record
    monkeypatch.setattr(cp, "_cached_adopted", lambda org: None)
    assert claim_service.bootstrap("acme", "e" * 64, "f" * 64)["checkpoint"] is None


def test_bootstrap_reads_the_checkpoint_before_the_events(monkeypatch):
    """The served record's ledger_head must be inside the served events. The
    sponsor's ledger is append-only, so reading the adopted record BEFORE the
    events guarantees it; reading after could name a head adopted mid-page
    (reviewer deviation D1 on b01b938e)."""
    from tools.dashboard import membership_checkpoint as cp
    order = []
    _admitted_bootstrap(monkeypatch, 2)
    real_open = claim_service._open

    def opening(org):
        order.append("events")
        return real_open(org)

    def cached(org):
        order.append("checkpoint")
        return {"seq": 1, "members_root": "m" * 64, "checkpointers_root": "c" * 64,
                "ledger_head": "h" * 64}
    monkeypatch.setattr(claim_service, "_open", opening)
    monkeypatch.setattr(cp, "_cached_adopted", cached)
    claim_service.bootstrap("acme", "e" * 64, "f" * 64)
    assert order == ["checkpoint", "events"]
