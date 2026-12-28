"""Whose records a domain carries, read from answers as they come on the wire."""
from __future__ import annotations

import socket
import struct
import threading
import time

import pytest

from tools.network.registry import dns_lookup as dl

OURS = ["org.ns1.auto.network", "org.ns2.auto.network"]
PROVIDER = "192.0.9.53"         # a public address, which nobody asks for real


def _answer(raw, *, answers=(), authority=(), aa=False, rcode=0, tc=False):
    qid, = struct.unpack(">H", raw[:2])
    flags = 0x8000 | (0x0400 if aa else 0) | (0x0200 if tc else 0) | rcode

    def rr(owner, qtype, value):
        data = {dl.TYPE_NS: dl._encode_name, dl.TYPE_A: socket.inet_aton,
                dl.TYPE_TXT: lambda t: bytes([len(t)]) + t.encode()}[qtype](value)
        return dl._encode_name(owner) + struct.pack(">HHIH", qtype, 1, 60, len(data)) + data
    return struct.pack(">HHHHHH", qid, flags, 1, len(answers), len(authority), 0) + raw[12:] \
        + b"".join(rr(*r) for r in answers) + b"".join(rr(*r) for r in authority)


class World:
    """Resolvers that know *zones* (name -> server), and those servers, which
    know what is *delegated*."""

    def __init__(self):
        self.zones, self.delegated = {"example.com": PROVIDER}, {}
        self.silent, self.asked = set(), []
        self.lies = {}          # resolver -> what it says is delegated

    def exchange(self, how):
        def run(server, raw, until):
            dl._left(until)
            name, at = dl._decode_name(raw, 12)
            qtype, = struct.unpack(">H", raw[at:at + 2])
            self.asked.append((how, server, name, qtype))
            if {(server, name), (server, None), (None, name)} & self.silent:
                raise TimeoutError("silent")
            if server in dl.PUBLIC_RESOLVERS:
                if qtype == dl.TYPE_NS and name in self.zones:
                    return _answer(raw, answers=[(name, qtype, f"ns.{name}")])
                if qtype == dl.TYPE_A:
                    where = self.lies.get(server, self.zones[name[3:]])
                    return _answer(raw, answers=[(name, qtype, where)])
                return _answer(raw, rcode=3)
            delegated = self.delegated.get(server, {}).get(name)
            if delegated:
                return _answer(raw, authority=[(name, qtype, n) for n in delegated])
            return _answer(raw, aa=True, rcode=3)
        return run


@pytest.fixture
def world(monkeypatch):
    world = World()
    monkeypatch.setattr(dl, "_exchange_udp", world.exchange("udp"))
    monkeypatch.setattr(dl, "_exchange_tcp", world.exchange("tcp"))
    return world


def _look(name, *, certain=False, seconds=5.0):
    return dl.look("delegation", name, certain=certain, until=time.monotonic() + seconds)


@pytest.mark.parametrize("certain", [False, True])
@pytest.mark.parametrize("name", ["maya.example.com", "maya.home.example.com", "a.maya.home.example.com"])
def test_records_are_found_however_far_down_they_lie(world, name, certain):
    world.delegated[PROVIDER] = {name: OURS}
    assert _look(name, certain=certain) == OURS
    assert _look("ben.home.example.com", certain=certain) == []


def test_a_zone_of_its_own_in_between_is_the_one_asked(world):
    world.zones["lab.example.com"] = "192.0.9.54"
    world.delegated = {PROVIDER: {"maya.lab.example.com": ["old.example.net"]},
                       "192.0.9.54": {"maya.lab.example.com": OURS}}
    assert _look("maya.lab.example.com") == OURS


def test_silence_on_the_way_up_is_not_an_empty_answer(world):
    world.delegated[PROVIDER] = {"maya.home.example.com": OURS}
    for silent in ((None, "home.example.com"), (None, "example.com"), (PROVIDER, None)):
        world.silent = {silent}
        for certain in (False, True):
            with pytest.raises(dl.LookupError_):
                _look("maya.home.example.com", certain=certain)


def test_a_certain_answer_is_tcp_all_the_way_and_two_agree(world):
    name = "maya.home.example.com"
    world.delegated = {PROVIDER: {name: OURS}, "192.0.9.66": {name: ["x.ns1.auto.network"]}}
    first, second, third = dl.PUBLIC_RESOLVERS
    assert _look(name, certain=True) == OURS
    assert {how for how, *_ in world.asked} == {"tcp"}
    world.silent = {(first, None)}                      # the third steps in
    assert _look(name, certain=True) == OURS
    world.silent = {(first, None), (second, None)}      # one alone isn't enough
    with pytest.raises(dl.LookupError_):
        _look(name, certain=True)
    world.silent, world.lies = set(), {second: "192.0.9.66"}
    with pytest.raises(dl.LookupError_):
        _look(name, certain=True)


@pytest.mark.parametrize("inside", ["10.0.0.5", "127.0.0.1", "169.254.169.254", "192.168.1.1"])
def test_a_name_server_that_is_not_public_is_not_asked(world, inside):
    world.zones["example.com"] = inside
    with pytest.raises(dl.LookupError_):
        _look("maya.example.com")
    assert inside not in {server for _how, server, *_ in world.asked}


def test_only_the_answer_to_this_question_counts():
    raw, qid = dl._build_query("maya.example.com", dl.TYPE_NS, recursive=False)

    def parsed(msg, *, qid=qid, recursive=False):
        return dl._parse(msg, qid, "maya.example.com", dl.TYPE_NS, recursive=recursive)
    ns = ("maya.example.com", dl.TYPE_NS, OURS[0])
    assert parsed(_answer(raw, authority=[ns])) == OURS[:1]
    # A referral for the zone above says nothing about this name.
    above = _answer(raw, authority=[("example.com", dl.TYPE_NS, "ns.example.com")])
    other = dl._build_query("ben.example.com", dl.TYPE_NS)[0]
    for wrong in (above, raw, _answer(raw[:2] + other[2:], authority=[ns]), _answer(raw)):
        with pytest.raises(ValueError):
            parsed(wrong)
    with pytest.raises(ValueError):
        parsed(_answer(raw, authority=[ns]), qid=qid ^ 1)


def test_a_packet_from_somebody_else_is_not_taken(monkeypatch):
    asked = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    asked.bind(("127.0.0.1", 0))
    stranger = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    asked.settimeout(5)
    real = socket.socket.connect
    monkeypatch.setattr(dl.socket, "socket", type("S", (socket.socket,), {
        "connect": lambda self, _to: real(self, asked.getsockname())}))

    def serve():
        _data, back = asked.recvfrom(4096)
        stranger.sendto(b"forged", back)
        time.sleep(0.1)
        asked.sendto(b"real", back)
    thread = threading.Thread(target=serve)
    thread.start()
    assert dl._exchange_udp("127.0.0.1", b"?", time.monotonic() + 5) == b"real"
    thread.join()
    asked.close(), stranger.close()


def test_a_look_ends_when_its_time_is_up(world):
    with pytest.raises(dl.LookupError_):
        _look("maya.example.com", seconds=0)
    assert world.asked == []
