"""Minimal stdlib DNS lookups for zone-binding verification (no dnspython).

Enough to answer two questions: to which name servers is ``<zone>``
delegated, and what TXT strings sit at ``_autonomy.<parent>``. An answer
decides who has a domain, so only one from the server that was asked, to the
question that was asked, counts; ``certain`` asks over TCP only, through two
resolvers that have to agree. Never used on the query path.
"""
from __future__ import annotations

import ipaddress
import secrets
import socket
import struct
import time

PUBLIC_RESOLVERS = ("1.1.1.1", "8.8.8.8", "9.9.9.9")
TYPE_A, TYPE_NS, TYPE_TXT = 1, 2, 16
_TIMEOUT = 2.0
#: One whole look, whatever the servers do; under the 20 s a dashboard waits.
LOOK_SECONDS = 15.0
#: How many of a zone's name servers are asked before it counts as silent.
MAX_PARENT_SERVERS = 4


class LookupError_(Exception):
    """No resolver answered usefully."""


def _encode_name(name: str) -> bytes:
    out = b""
    for label in name.rstrip(".").split("."):
        raw = label.encode("idna") if label else b""
        out += bytes([len(raw)]) + raw
    return out + b"\x00"


def _decode_name(msg: bytes, offset: int) -> tuple[str, int]:
    labels: list[str] = []
    jumped = False
    end = offset
    hops = 0
    while True:
        length = msg[offset]
        if length & 0xC0 == 0xC0:
            pointer = struct.unpack(">H", msg[offset:offset + 2])[0] & 0x3FFF
            if not jumped:
                end = offset + 2
            jumped = True
            offset = pointer
            hops += 1
            if hops > 64:
                raise ValueError("compression loop")
            continue
        offset += 1
        if length == 0:
            if not jumped:
                end = offset
            break
        labels.append(msg[offset:offset + length].decode("ascii", "replace"))
        offset += length
    return ".".join(labels).lower(), end


def _build_query(name: str, qtype: int, *, recursive: bool = True) -> tuple[bytes, int]:
    qid = secrets.randbelow(0x10000)
    header = struct.pack(">HHHHHH", qid, 0x0100 if recursive else 0x0000, 1, 0, 0, 0)
    return header + _encode_name(name) + struct.pack(">HH", qtype, 1), qid


def _parse(msg: bytes, qid: int, qname: str, qtype: int, *, recursive: bool) -> list[str]:
    rid, flags, qd, an, ns, _ar = struct.unpack(">HHHHHH", msg[:12])
    if rid != qid or not flags & 0x8000 or qd != 1:
        raise ValueError("not the answer to this question")
    asked, offset = _decode_name(msg, 12)
    if (asked, *struct.unpack(">HH", msg[offset:offset + 4])) != (qname, qtype, 1):
        raise ValueError("not the answer to this question")
    offset += 4
    if flags & 0x0200:
        raise ValueError("truncated")
    rcode = flags & 0x0F
    if rcode not in (0, 3):
        raise ValueError(f"rcode {rcode}")
    values: list[str] = []
    # A parent's non-recursive answer for a delegated name is a REFERRAL: the
    # NS set sits in the authority section with an empty answer section. One
    # for another name (the zone further up, say) is no answer for this one.
    for section, count in (("answer", an), ("authority", ns)):
        for _ in range(count):
            owner, offset = _decode_name(msg, offset)
            rtype, _rclass, _ttl, rdlen = struct.unpack(">HHIH", msg[offset:offset + 10])
            offset += 10
            rdata = msg[offset:offset + rdlen]
            if rtype == qtype == TYPE_NS and owner == qname:
                values.append(_decode_name(msg, offset)[0])
            elif rtype == qtype == TYPE_A and section == "answer" and rdlen == 4:
                values.append(socket.inet_ntoa(rdata))
            elif rtype == qtype == TYPE_TXT and section == "answer":
                pos, parts = 0, []
                while pos < len(rdata):
                    n = rdata[pos]
                    parts.append(rdata[pos + 1:pos + 1 + n].decode("utf-8", "replace"))
                    pos += 1 + n
                values.append("".join(parts))
            offset += rdlen
        if values and section == "answer":
            break
    if not values and not recursive and not flags & 0x0400:
        raise ValueError("a server that doesn't speak for the zone")
    return values


def _left(until: float) -> float:
    left = until - time.monotonic()
    if left <= 0:
        raise TimeoutError("the look took too long")
    return min(left, _TIMEOUT)


def _exchange_udp(server: str, query: bytes, until: float) -> bytes:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(_left(until))
        sock.connect((server, 53))      # nobody else's packet is taken
        sock.send(query)
        return sock.recv(4096)


def _exchange_tcp(server: str, query: bytes, until: float) -> bytes:
    until = min(until, time.monotonic() + _TIMEOUT)
    with socket.create_connection((server, 53), timeout=_left(until)) as sock:
        def take(length: int) -> bytes:
            data = b""
            while len(data) < length:
                sock.settimeout(_left(until))
                chunk = sock.recv(length - len(data))
                if not chunk:
                    raise ValueError("the answer broke off")
                data += chunk
            return data

        sock.sendall(struct.pack(">H", len(query)) + query)
        return take(struct.unpack(">H", take(2))[0])


def query(name: str, rtype: str, *, servers=PUBLIC_RESOLVERS, recursive: bool = True,
          tcp: bool = False, until: float | None = None) -> list[str]:
    """Return NS target names (lowercase, no trailing dot), TXT strings or
    IPv4 addresses.

    Raises :class:`LookupError_` when no server answers; an authoritative
    empty answer (NODATA/NXDOMAIN) is ``[]``.
    """
    until = time.monotonic() + LOOK_SECONDS if until is None else until
    qtype = {"A": TYPE_A, "NS": TYPE_NS, "TXT": TYPE_TXT}[rtype]
    qname = name.rstrip(".").lower()
    last: Exception | None = None
    for server in servers:
        for exchange in (_exchange_tcp,) if tcp else (_exchange_udp, _exchange_tcp):
            try:
                raw, qid = _build_query(qname, qtype, recursive=recursive)
                return _parse(exchange(server, raw, until), qid, qname, qtype,
                              recursive=recursive)
            except (OSError, ValueError, IndexError, struct.error) as exc:
                last = exc
                if str(exc) != "truncated":
                    break
    raise LookupError_(f"no answer for {rtype} {qname}: {last}")


def delegation_ns(zone: str, *, resolvers=PUBLIC_RESOLVERS, tcp: bool = False,
                  until: float | None = None) -> list[str]:
    """The NS names ``zone`` is delegated to, read from the name servers of
    the closest zone above it (a referral). Asking a recursive resolver for
    the zone's NS would go to the child servers, which may not answer yet.
    Records often lie several labels up: ``maya.home`` in ``example.com``.
    """
    until = time.monotonic() + LOOK_SECONDS if until is None else until
    how = {"tcp": tcp, "until": until}
    labels = zone.rstrip(".").lower().split(".")
    if len(labels) < 3:
        raise LookupError_("a delegated zone needs at least three labels")
    above, servers = "", []
    for at in range(1, len(labels)):
        above = ".".join(labels[at:])
        servers = query(above, "NS", servers=resolvers, **how)
        if servers:
            break
    addresses: list[str] = []
    for name in sorted(servers)[:MAX_PARENT_SERVERS]:
        try:
            found = query(name, "A", servers=resolvers, **how)
        except LookupError_:
            continue
        addresses += [a for a in found if ipaddress.ip_address(a).is_global]
    if not addresses:
        raise LookupError_(f"the name servers of {above} did not resolve")
    return query(zone, "NS", servers=addresses[:MAX_PARENT_SERVERS], recursive=False, **how)


def look(kind: str, name: str, *, certain: bool, until: float) -> list[str]:
    """One record a zone claim is held against: ``delegation`` or ``txt``.
    *certain*: the whole way over TCP, and the same through two resolvers."""
    def ask(resolvers) -> list[str]:
        if kind == "delegation":
            return delegation_ns(name, resolvers=resolvers, tcp=certain, until=until)
        return query(name, "TXT", servers=resolvers, tcp=certain, until=until)

    if not certain:
        return ask(PUBLIC_RESOLVERS)
    answers: list[list[str]] = []
    for resolver in PUBLIC_RESOLVERS:
        try:
            answers.append(ask((resolver,)))
        except LookupError_:
            continue
        if len(answers) == 2:
            break
    if len(answers) < 2 or set(answers[0]) != set(answers[1]):
        raise LookupError_(f"no two resolvers agree on {name}")
    return answers[0]
