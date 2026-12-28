"""Admit RelayKit TLS streams to the node's local Caddy gateway.

RelayKit owns lease validation, framing, credit, fairness, and cleanup.  This
module owns the deliberately small Dashboard decision left at the seam: the
reservation must still name this host and remain active or paused, then the
stream is dialled to the fixed Compose Caddy endpoint.  HTTP remains opaque.
"""

from __future__ import annotations

import asyncio
import ipaddress
import time

from tools.dashboard import service_gateway, service_publication
from tools.network.relaykit.stream_wire import proxy_header


LOCAL_CADDY_HOST = "service-gateway"
LOCAL_CADDY_PORT = 9443
LOCAL_CADDY_DIAL_TIMEOUT_SECONDS = 2.0
#: How long the gateway's answer holds: it can load another config at any time.
ASK_AGAIN_SECONDS = 5.0


def _from_outside(source) -> bool:
    """Not this computer itself, whatever a relay says: applications trust it."""
    address = ipaddress.ip_address(source[0])
    return not (address.is_loopback or address.is_unspecified or address.is_multicast)


class LocalCaddyStreamHandler:
    """Resolve one leased origin and return its local Caddy TCP stream."""

    takes_source = True

    def __init__(self, org: str):
        self._org = org
        self._names_visitors = False
        self._ask_after = 0.0

    async def _gateway_names_visitors(self) -> bool:
        """Does the gateway's config read the PROXY line? Without one the
        line would break the visitor's connection, so it is asked."""
        if time.monotonic() >= self._ask_after:
            self._ask_after = time.monotonic() + ASK_AGAIN_SECONDS
            self._names_visitors = await asyncio.to_thread(service_gateway.takes_proxy_line)
        return self._names_visitors

    async def __call__(self, host: str, reservation: str, source=None):
        try:
            member = service_publication._reservation_for_target(
                self._org, reservation, serving=False
            )
        except service_publication.ServicePublicationError:
            return None

        payload = member.payload
        try:
            expected_host = service_publication.reservation_hostname_from_payload(payload)
        except KeyError:
            return None
        if payload.get("state") not in {"active", "paused"} or host != expected_host:
            return None

        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(LOCAL_CADDY_HOST, LOCAL_CADDY_PORT),
                timeout=LOCAL_CADDY_DIAL_TIMEOUT_SECONDS,
            )
        except (OSError, asyncio.TimeoutError):
            return None
        if source is not None and _from_outside(source) \
                and await self._gateway_names_visitors():
            writer.write(proxy_header(source))
        return reader, writer
