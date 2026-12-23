"""Which files a computer asks a peer for, and when again."""
from types import SimpleNamespace

from tools.network import fleet_sync_scheduler as fss
from tools.network.fleet_sync.blob_transport import MAX_BLOB_REQUEST_DIGESTS

MIB = 1024 * 1024


def entries(**sizes):
    return [SimpleNamespace(digest=name, size=size) for name, size in sizes.items()]


def waits(chance=0.0):
    now = [1000.0]
    return fss._AttachmentWaits(clock=lambda: now[0], chance=lambda: chance), now


def test_smallest_first_and_a_direct_road_takes_every_size():
    asks, _ = waits()
    some = entries(big=900 * MIB, small=1, middle=2 * MIB)
    assert asks.choose(some, over_relay=False) == ["small", "middle", "big"]
    assert asks.choose(some, over_relay=True) == ["small", "middle"]


def test_a_round_over_the_relay_is_bounded_and_so_is_one_request():
    asks, _ = waits()
    assert asks.choose(entries(a=7 * MIB, b=7 * MIB, c=7 * MIB), over_relay=True) == ["a", "b"]
    many = entries(**{f"f{i:03}": 1 for i in range(MAX_BLOB_REQUEST_DIGESTS + 5)})
    assert len(asks.choose(many, over_relay=False)) == MAX_BLOB_REQUEST_DIGESTS


def test_the_same_file_named_by_two_rows_is_asked_for_once():
    asks, _ = waits()
    assert asks.choose(entries(a=1) + entries(a=1), over_relay=True) == ["a"]


def test_a_failed_file_waits_twice_as_long_each_time_and_holds_up_nobody():
    asks, now = waits()
    some = entries(bad=1, good=2)
    for wait in (60, 120, 240):
        asks.note([], ["bad"])
        now[0] += wait - 1
        assert asks.choose(some, over_relay=True) == ["good"]
        now[0] += 1
        assert asks.choose(some, over_relay=True) == ["bad", "good"]
    for _ in range(40):
        asks.note([], ["bad"])
    now[0] += fss.FILE_RETRY_MAX_S
    assert asks.choose(some, over_relay=True) == ["bad", "good"]


def test_computers_that_failed_together_do_not_come_back_together():
    early, now = waits(chance=0.0)
    late, later = waits(chance=0.9)
    for asks in (early, late):
        asks.note([], ["bad"])
    now[0] += 60
    later[0] += 60
    assert early.choose(entries(bad=1), over_relay=True) == ["bad"]
    assert late.choose(entries(bad=1), over_relay=True) == []


def test_what_arrived_or_is_no_longer_named_is_forgotten():
    asks, _ = waits()
    asks.note([], ["a", "b"])
    asks.note(["a"], [])
    asks.choose(entries(a=1), over_relay=True)
    assert asks._failed == {}
