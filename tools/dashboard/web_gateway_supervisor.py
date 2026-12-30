"""Desired-state lifecycle for public Service publication on this node.

The durable publication and certificate stores remain authoritative. This
module converges their two local runtime projections: hostname leases on the
serving connector and routes on the Compose-local Caddy. It starts the dormant
Caddy service, loads one complete config atomically, reports routes only after
that load succeeds, and stops the service when nothing remains authorized.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Awaitable, Callable, Protocol

from tools.dashboard import service_certificate, service_gateway, service_publication
from tools.graph.schemas.namespace_reservation import NAMESPACE_RESERVATION_SET_ID
from tools.graph.schemas.service_target import SERVICE_TARGET_SET_ID
from tools.graph.schemas.service_auth import SERVICE_AUTH_SET_ID, SERVICE_AUTH_SECRET_SET_ID


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AuthHelper:
    helper_id: str
    runtime_dir: str
    revision: str
    #: The compose service that runs this helper. None means the
    #: organization OIDC helper's standard oauth2-proxy service
    #: (tools.network.service_auth.render_helper_service); the dashboard's
    #: passkey helper renders its own (tools.network.passkey_gate).
    service: dict | None = field(default=None, compare=False)

    @property
    def service_name(self) -> str:
        return self.helper_id.replace(":", "-")


def _runtime_dir_of(service: dict) -> str:
    """A helper's runtime directory from its recorded compose service: the
    passkey helper binds the directory itself, the OIDC helper binds files
    in it."""
    source = Path(service["volumes"][0]["source"])
    if service["volumes"][0].get("target") == "/run/gate":
        return str(source)
    return str(source.parent)


def helper_listener_ports(helper_ids) -> dict[str, int]:
    """One allocation table shared by organization and personal helpers."""
    return {key: 4180 + index for index, key in enumerate(sorted(set(helper_ids)))}


@dataclass(frozen=True, order=True)
class DesiredRoute:
    """One authorized route identity and the exact authority it represents."""

    route_id: str
    fingerprint: str


@dataclass(frozen=True)
class GatewayDesiredState:
    """A complete config candidate derived from current durable/live state."""

    caddyfile: str
    routes: tuple[DesiredRoute, ...]
    ready: bool = True
    reason: str | None = None
    helpers: tuple[AuthHelper, ...] = ()
    #: Why the reason holds, when something more specific is known: for
    #: connector-unavailable, the serving supervisor's last reconcile
    #: outcome for the publisher's scope.
    detail: str | None = None

    def __post_init__(self) -> None:
        route_ids = [route.route_id for route in self.routes]
        if len(route_ids) != len(set(route_ids)):
            raise ValueError("duplicate desired route id")
        if self.routes and not self.caddyfile.strip():
            raise ValueError("non-empty desired routes require a Caddy config")


class GatewayRuntime(Protocol):
    async def reconcile_helpers(self, helpers: tuple[AuthHelper, ...], marker: str) -> None: ...

    async def ensure_started(self) -> None: ...

    async def is_healthy(self) -> bool: ...

    async def instance_marker(self) -> str | None: ...

    async def stop(self) -> None: ...


Loader = Callable[[str], Awaitable[None]]

INITIAL_BACKOFF_SECONDS = 0.5
MAX_BACKOFF_SECONDS = 30.0
# The watchdog heartbeat. The supervisor ALSO reconciles on every relevant
# EventBus event, so this only bounds how long a missed event can go
# unnoticed. It was 1.0 s, which made the planner's org discovery + Settings
# reads the dashboard's busiest loop-side work (auto-nkxko).
RECONCILE_INTERVAL_SECONDS = 30.0
CERT_SOURCE_PATH = "/run/autonomy-keycache/service-gateway/tls.crt"
KEY_SOURCE_PATH = "/run/autonomy-keycache/service-gateway/tls.key"



def _local_reservation_ids(org: str) -> set:
    """Reservations whose target names THIS machine.

    ServiceTargetV1 freezes a machine, and the row replicates so every member
    can SEE the binding -- not so every member can act on it. Serving a host
    named by another machine's row is not a race to be resolved, it is a claim
    that was never this machine's to make: the relay routes a hostname to
    exactly one tunnel and refuses everyone else with lease-held, forever,
    because the condition never clears.

    Before auto-clune.7 one machine per fleet ran a connector, so acting on
    every row was harmless -- only one machine could act at all. Enabling
    all-machine serving made the missing check a permanent storm: 716 refusals
    against 16 successes for one org in an hour on registry-ash-1.

    An unreadable local identity yields an EMPTY set, not every row. A machine
    that cannot say who it is must not claim to be the owner of anything.
    """
    local = service_publication._read_local_machine_id()
    if not local:
        logger.warning(
            "web gateway: local machine identity unavailable; serving no "
            "published hosts for org %s rather than claiming another "
            "machine's", org,
        )
        return set()
    return {
        row.get("reservation_id")
        for row in service_publication.list_service_targets(org)
        if isinstance(row, dict) and row.get("machine_id") == local
    }


def _dashboard_route_permitted(target_row: dict, access: str) -> bool:
    """Belt and braces over the schema and bind refusals: the node's own
    dashboard is never served without its personal passkey gate."""
    return target_row.get("kind") != "dashboard" or access == "personal"


#: Scopes that publish Services: every collaborative organization and the
#: operator's personal scope. Personal is the DEFAULT publisher of the
#: dashboard's own relay route (operator 2026-09-26; auto-4urxx): a fresh node
#: has an identity and no organization, and its Services are served under the
#: personal persona label exactly like an organization's.
PUBLISHING_ORG_TYPES = frozenset({"shared", "personal"})


def _discover_orgs() -> list[str]:
    from tools.graph import org_ops

    return sorted(
        ref.slug for ref in org_ops.list_orgs() if ref.type in PUBLISHING_ORG_TYPES
    )


async def _connector_ready(org: str) -> bool:
    from tools.dashboard.link_serving_supervisor import control

    try:
        result = await asyncio.to_thread(
            lambda: control(org, "connector-status", {}, timeout=2.0)
        )
    except Exception:
        return False
    return result.get("ok") is True and result.get("serving") is True


#: Publications whose stored address can't be used, each said once.
_unusable: set[str] = set()


def _desired_hostname_leases() -> dict[str, dict[str, str]]:
    """Return the complete Settings-authorized hostname set per organization.

    A reservation becomes a publication only once it has a target.  Paused
    publications retain their hostname lease so the local gateway can return
    its deliberate 503; released and removed publications are absent.
    """
    desired: dict[str, dict[str, str]] = {}
    for org in _discover_orgs():
        target_ids = _local_reservation_ids(org)
        leases: dict[str, str] = {}
        for row in service_publication.list_reservations(org):
            if (
                isinstance(row, dict)
                and row.get("state") in {"active", "paused"}
                and row.get("reservation_id") in target_ids
            ):
                reservation_id = row["reservation_id"]
                try:
                    leases[reservation_id] = service_gateway.reservation_hostname(
                        org, reservation_id
                    )
                except service_publication.ServicePublicationError:
                    continue            # released since the list was read
                except ValueError as exc:
                    # Its own address only: every other one keeps its lease.
                    if reservation_id not in _unusable:
                        _unusable.add(reservation_id)
                        logger.warning("Publication %s of %s has no usable address: %s",
                                       reservation_id, org, exc)
        desired[org] = leases
    return desired


class HostnameLeaseReconciler:
    """Converge connector leases from Settings without owning renewal.

    Applied state is only an optimization that prevents a per-publication call
    every watchdog tick.  Settings remain authoritative.  A new connector
    instance invalidates the optimization and receives the complete desired
    set; the connector/registry own renewal after that enrollment.
    """

    def __init__(self, *, control_fn=None, desired_fn=None) -> None:
        self._control = control_fn
        self._desired = desired_fn or _desired_hostname_leases
        self._applied: dict[str, tuple[str, dict[str, str]]] = {}

    def _call(self, org: str, op: str, args: dict) -> dict:
        if self._control is None:
            from tools.dashboard.link_serving_supervisor import control

            return control(org, op, args, timeout=2.0)
        return self._control(org, op, args)

    async def reconcile(self) -> None:
        # _desired() folds every shared org's Settings (org-store ro opens +
        # per-org reservation/target reads, each a GraphDB open+close). It ran
        # on the loop every reconcile tick — the top served-time stall leaf
        # after the planner discovery moved off in auto-nkxko (auto-gwdqq).
        desired = await asyncio.to_thread(self._desired)
        for org, leases in desired.items():
            try:
                status = await asyncio.to_thread(
                    self._call, org, "connector-status", {}
                )
            except Exception:
                continue
            marker = status.get("connector_instance")
            if (
                status.get("ok") is not True
                or status.get("serving") is not True
                or not isinstance(marker, str)
                or not marker
            ):
                continue

            previous_marker, previous = self._applied.get(org, ("", {}))
            if previous_marker != marker:
                previous = {}

            next_applied = dict(previous)
            for reservation_id in sorted(set(previous) - set(leases)):
                try:
                    reply = await asyncio.to_thread(
                        self._call,
                        org,
                        "release-host",
                        {"reservation": reservation_id},
                    )
                except Exception:
                    continue
                if reply.get("ok") is True:
                    next_applied.pop(reservation_id, None)

            # auto-nh1po: declare THIS machine as the host's serving machine.
            # The desired set already names only publications whose target
            # is bound to this machine (_local_reservation_ids); the relay
            # pins the host to the connector's authenticated machine and
            # refuses every sibling machine's register until a release.
            slot = status.get("serving_slot")
            machine = slot.get("machine") if isinstance(slot, dict) else None
            if not (isinstance(machine, str) and _MACHINE_HEX_RE.match(machine)):
                machine = None
            for reservation_id, host in sorted(leases.items()):
                if previous.get(reservation_id) == host:
                    continue
                args = {"reservation": reservation_id, "host": host}
                if machine is not None:
                    args["machine"] = machine
                try:
                    reply = await asyncio.to_thread(
                        self._call, org, "serve-host", args,
                    )
                    if (
                        reply.get("ok") is not True
                        and reply.get("error") == "host-owned-elsewhere"
                        and machine is not None
                    ):
                        # The host is pinned to another machine of this
                        # persona and the publication now names THIS one
                        # (the service moved, and the old machine did not
                        # release — it may be dead). Release, then declare.
                        # The relay refuses the release while the other
                        # machine's lease is live, so a running service is
                        # never displaced.
                        released = await asyncio.to_thread(
                            self._call, org, "release-host",
                            {"reservation": reservation_id},
                        )
                        if released.get("ok") is True:
                            reply = await asyncio.to_thread(
                                self._call, org, "serve-host", args,
                            )
                except Exception:
                    continue
                if reply.get("ok") is True:
                    next_applied[reservation_id] = host

            # Retain each successful idempotent operation independently so a
            # failure for one publication does not cause calls for every
            # healthy sibling to repeat on the next watchdog tick.
            self._applied[org] = (marker, next_applied)


_MACHINE_HEX_RE = re.compile(r"^[0-9a-f]{64}\Z")


def _route_fingerprint(value: dict) -> str:
    wire = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(wire).hexdigest()


_said_unavailable: dict[tuple[str, str], str] = {}


def _say_unavailable(org: str, reservation_id: str) -> None:
    """The reason in the log, as a warning once and again when it changes; the
    planner comes by every half minute."""
    error = sys.exc_info()[1]
    # The kind of fault only: an OSError's text may name files.
    reason = (f"its files couldn't be written ({error.strerror or type(error).__name__})"
              if isinstance(error, OSError) else type(error).__name__)
    new = _said_unavailable.get((org, reservation_id)) != reason
    _said_unavailable[(org, reservation_id)] = reason
    logger.log(logging.WARNING if new else logging.DEBUG,
               "Service route %s/%s unavailable", org, reservation_id, exc_info=True)


async def build_desired_state() -> GatewayDesiredState:
    """Derive one complete config, failing closed if authority is unreadable."""
    try:
        return await _build_desired_state()
    except Exception:
        logger.warning(
            "Service gateway authority could not be resolved; stopping routes",
            exc_info=True,
        )
        return GatewayDesiredState(
            caddyfile="", routes=(), ready=False, reason="authority-unavailable"
        )


def _org_publication_snapshot(org: str):
    """Everything the desired state needs from one org's Settings, read in
    one call so the reconcile can run it off the event loop (auto-hf3ow:
    these reads ran on the loop, per reservation, and stalled the dashboard
    under Settings load). Returns ``None`` when the org publishes nothing
    here, else ``(candidates, target_rows, facts)`` where ``facts`` maps a
    reservation id to its active certificate pair and stored hostname
    (``None`` when unreadable)."""
    reservations = service_publication.list_reservations(org)
    target_ids = _local_reservation_ids(org)
    candidates = sorted(
        (
            row
            for row in reservations
            if isinstance(row, dict)
            and row.get("state") in {"active", "paused"}
            and row.get("reservation_id") in target_ids
        ),
        key=lambda row: row["reservation_id"],
    )
    if not candidates:
        return None
    target_rows = {
        row["reservation_id"]: row
        for row in service_publication.list_service_targets(org)
    }
    facts = {}
    for reservation in candidates:
        reservation_id = reservation["reservation_id"]
        identity = service_publication.certificate_identity_for_payload(reservation)
        pair = service_certificate.active_gateway_pair(org, identity)
        try:
            hostname = service_gateway.reservation_hostname(org, reservation_id)
        except Exception:
            hostname = None
        facts[reservation_id] = (pair, hostname)
    return candidates, target_rows, facts


async def _build_desired_state() -> GatewayDesiredState:
    from tools.dashboard import service_auth

    active_routes: list[service_gateway.ServiceGatewayRoute] = []
    paused_hosts: list[str] = []
    unavailable_hosts: list[str] = []
    certificates: dict[str, tuple[str, str]] = {}
    desired_routes: list[DesiredRoute] = []
    helpers: dict[str, AuthHelper] = {}
    found_publication = False
    found_unready_connector = False
    found_missing_certificate = False
    connector_detail: str | None = None

    # Discovery opens every org store (read-only, memoized in org_ops) — the
    # cold call belongs off the loop.
    orgs = await asyncio.to_thread(_discover_orgs)
    from tools.dashboard import passkey_gate

    ports = helper_listener_ports([
        *(f"org-oidc:{org}" for org in orgs if service_auth.configuration(org)["configured"]),
        passkey_gate.HELPER_ID,
    ])
    snapshots = []
    for org in orgs:
        snapshot = await asyncio.to_thread(_org_publication_snapshot, org)
        if snapshot is not None:
            snapshots.append((org, snapshot))
    if service_certificate.take_missing_here():
        from tools.dashboard import service_certificate_manager

        service_certificate_manager.request_reconcile()
    # The personal passkey gate is ONE helper for the node (auto-z98nc, D12):
    # the dashboard's own route is its relying party's home and every
    # Personal service, in any organization, stands behind the same passkey.
    # Both are known before any route is planned, so a service planned before
    # the dashboard route still gates under the shared relying party.
    passkey_hosts: list[str] = []
    passkey_dashboard: tuple[str, str, str] | None = None   # (org, reservation_id, hostname)
    for org, (candidates, target_rows, facts) in snapshots:
        for reservation in candidates:
            if reservation.get("state") != "active":
                continue
            reservation_id = reservation["reservation_id"]
            row = target_rows.get(reservation_id, {})
            hostname = facts.get(reservation_id, (None, None))[1]
            if row.get("access_mode", "public") != "personal" or not hostname:
                continue
            passkey_hosts.append(hostname)
            if row.get("kind") == "dashboard" and passkey_dashboard is None:
                passkey_dashboard = (org, reservation_id, hostname)
    passkey_upstream: str | None = None

    async def _passkey_helper(port: int) -> AuthHelper:
        """The helper, materialized once with the dashboard's upstream (the
        callbacks' target) and every gated host. The dashboard need not be
        published (operator, 2026-10-29): without its route the relying party
        is derived from a Personal service's own hostname (the same operator
        suffix), and the callbacks reach the dashboard on the compose network."""
        nonlocal passkey_upstream
        if passkey_dashboard is not None:
            home_host = passkey_dashboard[2]
            if passkey_upstream is None:
                dash_org, dash_id, _host = passkey_dashboard
                dash_route = await service_gateway.resolve_gateway_route(dash_org, dash_id)
                passkey_upstream = f"{dash_route.upstream_ip}:{dash_route.port}"
        else:
            home_host = sorted(set(passkey_hosts))[0]
            if passkey_upstream is None:
                port_ = service_publication.DASHBOARD_TARGET_DEFAULT_PORT
                _machine, _network, inspection = await service_publication._validated_dashboard_target(port_)
                passkey_upstream = f"{inspection.network_ip}:{port_}"
        return await asyncio.to_thread(
            passkey_gate.materialize_helper, home_host, port, passkey_upstream,
            tuple(sorted(set(passkey_hosts))),
        )

    for org, snapshot in snapshots:
        candidates, target_rows, facts = snapshot
        found_publication = True
        if not await _connector_ready(org):
            found_unready_connector = True
            if connector_detail is None:
                connector_detail = _connector_outcome(org)
            continue
        access_modes = {
            reservation_id: row.get("access_mode", "public")
            for reservation_id, row in target_rows.items()
        }

        for reservation in candidates:
            reservation_id = reservation["reservation_id"]
            pair, stored_hostname = facts[reservation_id]
            if pair is None:
                found_missing_certificate = True
                continue
            if reservation["state"] == "paused":
                if stored_hostname is None:
                    continue
                hostname = stored_hostname
                paused_hosts.append(hostname)
                _said_unavailable.pop((org, reservation_id), None)
                certificates[hostname] = pair
                desired_routes.append(
                    DesiredRoute(
                        reservation_id,
                        _route_fingerprint(
                            {"mode": "paused", "hostname": hostname}
                        ),
                    )
                )
                continue

            try:
                route = await service_gateway.resolve_gateway_route(
                    org, reservation_id
                )
                access = access_modes.get(reservation_id, "public")
                if not _dashboard_route_permitted(target_rows.get(reservation_id, {}), access):
                    raise ValueError("A dashboard route requires the personal gate")
                if access == "oidc":
                    helper_id = f"org-oidc:{org}"
                    if helper_id not in helpers:
                        helpers[helper_id] = await asyncio.to_thread(
                            service_auth.materialize_helper, org, route.hostname, ports[helper_id]
                        )
                    route = replace(route, gate=service_gateway.GatedRoute(
                        helper_id, f"127.0.0.1:{ports[helper_id]}", ("/oauth2/callback",),
                    ))
                elif access == "personal":
                    # The node's own passkey gate (operator decisions
                    # 2026-09-27, D12): one helper, whose relying party is the
                    # operator's own suffix, in front of the dashboard route
                    # and every Personal service; the enrollment path is
                    # unlogged because it carries the token. A Personal
                    # service gates without the dashboard route: a first
                    # passkey registers there and waits for the operator's
                    # Central approval (passkey_gate_central). A helper that
                    # cannot be built leaves the route unavailable, never
                    # ungated.
                    if target_rows.get(reservation_id, {}).get("kind") == "dashboard":
                        passkey_upstream = f"{route.upstream_ip}:{route.port}"
                    helper_id = passkey_gate.HELPER_ID
                    if helper_id not in helpers:
                        helpers[helper_id] = await _passkey_helper(ports[helper_id])
                    route = replace(route, gate=service_gateway.GatedRoute(
                        helper_id, f"127.0.0.1:{ports[helper_id]}", ("/oauth2/enroll",),
                    ))
            except Exception:
                # A route that cannot be resolved or gated renders the
                # unavailable page; the reason is logged, never swallowed
                # (a silent refusal here hid a planner fault, 2026-09-27).
                _say_unavailable(org, reservation_id)
                if stored_hostname is None:
                    continue
                hostname = stored_hostname
                unavailable_hosts.append(hostname)
                # The unavailable page still terminates TLS for this exact
                # hostname, so it needs the persona certificate just like an
                # active or paused route. Omitting it made a mixed healthy +
                # unavailable plan fail the renderer's exact-coverage check
                # and tore down every Service route.
                certificates[hostname] = pair
                desired_routes.append(
                    DesiredRoute(
                        reservation_id,
                        _route_fingerprint(
                            {"mode": "unavailable", "hostname": hostname}
                        ),
                    )
                )
                continue

            _said_unavailable.pop((org, reservation_id), None)
            active_routes.append(route)
            certificates[route.hostname] = pair
            desired_routes.append(
                DesiredRoute(
                    reservation_id,
                    _route_fingerprint(
                        {
                            "mode": "active",
                            "hostname": route.hostname,
                            "session_id": route.session_id,
                            "container_id": route.container_id,
                            "network": route.network,
                            "port": route.port,
                            "certificate": pair,
                            "authentication": (
                                (route.gate.helper_id, helpers[route.gate.helper_id].revision)
                                if route.gate else None
                            ),
                        }
                    ),
                )
            )

    desired_routes.sort()
    active_routes.sort(key=lambda route: route.reservation_id)
    unavailable_hosts.sort()
    if desired_routes:
        return GatewayDesiredState(
            caddyfile=service_gateway.render_caddyfile(
                active_routes,
                paused_hosts=paused_hosts,
                unavailable_hosts=unavailable_hosts,
                certificates=certificates,
                visitors_from=service_gateway.own_addresses(),
            ),
            routes=tuple(desired_routes),
            helpers=tuple(helpers[key] for key in sorted(helpers)),
        )
    reason = (
        "connector-unavailable"
        if found_publication and found_unready_connector
        else (
            "certificate-unavailable"
            if found_publication and found_missing_certificate
            else "no-publications"
        )
    )
    return GatewayDesiredState(
        caddyfile="", routes=(), ready=False, reason=reason,
        detail=connector_detail if reason == "connector-unavailable" else None,
    )


def _connector_outcome(org: str) -> str | None:
    """The serving supervisor's last reconcile outcome for *org*, as one
    line: what a gateway reporting connector-unavailable must also say
    (Windows run 5: the personal connector never started and the gateway
    said only that it was unavailable)."""
    try:
        from tools.dashboard.link_serving_supervisor import get_supervisor

        outcome = get_supervisor().last_outcome(org)
    except Exception:
        return None
    if not outcome:
        return f"{org}: the serving supervisor has not reconciled this scope"
    return f"{org}: running={outcome['running']} reason={outcome['reason']}"


class GatewayRuntimeError(RuntimeError):
    """The exact Compose service could not reach the requested state."""


async def _default_runner(
    argv: list[str], timeout: float
) -> subprocess.CompletedProcess[str]:
    return await asyncio.to_thread(
        subprocess.run,
        argv,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


class ComposeGatewayRuntime:
    """Bounded control of only the profile-gated Service gateway container."""

    def __init__(
        self,
        *,
        compose_dir: str = "/app",
        project: str = "autonomy",
        runner=None,
        sleep=None,
        now=None,
        helper_override: str = "/run/autonomy-keycache/service-auth/compose.json",
    ) -> None:
        self._base = [
            "docker",
            "compose",
            "--project-name",
            project,
            "--project-directory",
            # Compose runs inside the Dashboard container.  Host-root paths
            # are valid only for bind sources resolved by the Docker daemon;
            # using one here hides /app/.env and breaks interpolation.
            compose_dir,
            "-f",
            os.path.join(compose_dir, "docker-compose.yml"),
            "--profile",
            "service-gateway",
        ]
        self._runner = runner or _default_runner
        self._sleep = sleep or asyncio.sleep
        self._now = now or time.monotonic
        self._last_marker: str | None = None
        self._helper_override = Path(helper_override)
        # The dashboard hot-reloads while Docker containers keep running.
        # The generated override is already the record of the managed helpers.
        # Read as "absent" when the keycache is not ours to read (a dev box or
        # test runner where /run/autonomy-keycache is root-only): this runs at
        # import, and an unreadable record must not stop the dashboard loading.
        self.helpers_known = True
        recorded = {}
        try:
            recorded = json.loads(self._helper_override.read_text())
            prior = recorded["services"]
        except FileNotFoundError:
            prior = {}
        except OSError as exc:
            logger.warning("helper override %s unreadable (%s); managed helpers start unknown",
                           self._helper_override, exc)
            prior = {}
            self.helpers_known = False
        self._helpers = tuple(
            AuthHelper(name.replace("org-oidc-", "org-oidc:", 1),
                       _runtime_dir_of(service),
                       service["labels"]["autonomy.auth-config"],
                       service=service)
            for name, service in prior.items()
        )
        # Which gateway they were started beside. The record lies in memory:
        # it survives a new worker, whose helpers stay as they are, and is gone
        # after a start of the computer, whose helpers are made anew.
        self._helper_marker: str | None = recorded.get("x-gateway")
        # A record isn't a running container: `up` once in each process, which
        # leaves a running one alone and starts one that stands still.
        self._helpers_started = False

    async def reconcile_helpers(self, helpers: tuple[AuthHelper, ...], marker: str) -> None:
        if self._helpers_started and helpers == self._helpers and marker == self._helper_marker:
            return
        if not helpers and not self._helpers:
            # The marker isn't kept: a container left from before this process
            # may stand on folders that are gone, so the first helper that
            # does come is made anew.
            return
        from tools.network.service_auth import render_helper_service

        self._helper_override.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Include retiring definitions just long enough for Compose to remove
        # those exact services. Never use --remove-orphans on the shared project.
        combined = {h.helper_id: h for h in (*self._helpers, *helpers)}
        services = {
            h.service_name: h.service or render_helper_service(Path(h.runtime_dir), h.revision)
            for h in combined.values()
        }
        self._helper_override.write_text(json.dumps({"services": services}))
        os.chmod(self._helper_override, 0o600)
        base = [*self._base, "-f", str(self._helper_override)]
        retained = {h.helper_id for h in helpers}
        removed = [h.service_name for h in self._helpers if h.helper_id not in retained]
        if removed:
            result = await self._run([*base, "rm", "-f", "-s", *removed], timeout=60.0)
            self._require(result, "stop Service auth helpers")
        if helpers:
            argv = [*base, "up", "-d", "--no-deps", "--no-build"]
            if marker != self._helper_marker:
                argv.append("--force-recreate")
            result = await self._run([*argv, *(h.service_name for h in helpers)], timeout=120.0)
            self._require(result, "start Service auth helpers")
        self._helpers = helpers
        self._helper_marker = marker
        self._helpers_started = True
        self._helper_override.write_text(json.dumps({"x-gateway": marker, "services": {
            helper.service_name: services[helper.service_name] for helper in helpers
        }}))

    async def _run(self, argv: list[str], timeout: float = 30.0):
        return await self._runner(argv, timeout)

    @staticmethod
    def _require(result: subprocess.CompletedProcess[str], action: str) -> None:
        if result.returncode != 0:
            raise GatewayRuntimeError(
                f"{action} failed ({result.returncode}): {result.stderr[-1000:]}"
            )

    async def ensure_started(self) -> None:
        result = await self._run(
            [
                *self._base,
                "up",
                "-d",
                "--no-deps",
                "--no-build",
                "service-gateway",
            ],
            timeout=120.0,
        )
        self._require(result, "start Service gateway")
        deadline = self._now() + 10.0
        while self._now() < deadline:
            if await self.is_healthy():
                return
            await self._sleep(0.1)
        raise GatewayRuntimeError("Service gateway did not become healthy within 10s")

    async def is_healthy(self) -> bool:
        try:
            located = await self._run(
                [*self._base, "ps", "-q", "service-gateway"], timeout=5.0
            )
        except OSError:
            return False
        if located.returncode != 0:
            return False
        container_id = located.stdout.strip()
        if not container_id:
            return False
        inspected = await self._run(
            ["docker", "inspect", container_id], timeout=5.0
        )
        if inspected.returncode != 0:
            return False
        try:
            documents = json.loads(inspected.stdout)
            state = documents[0]["State"]
        except (ValueError, IndexError, KeyError, TypeError):
            return False
        healthy = (
            state.get("Running") is True
            and state.get("Health", {}).get("Status") == "healthy"
        )
        self._last_marker = (
            f"{container_id}:{state.get('StartedAt', '')}:"
            f"{documents[0].get('RestartCount', 0)}"
            if healthy
            else None
        )
        return healthy

    async def instance_marker(self) -> str | None:
        return self._last_marker

    async def stop(self) -> None:
        await self.reconcile_helpers((), "")
        result = await self._run(
            [*self._base, "rm", "-f", "-s", "service-gateway"], timeout=60.0
        )
        self._require(result, "stop Service gateway")


class GatewayReconcileWorker:
    """Startup/event/watchdog driver around the pure reconciler."""

    def __init__(
        self,
        *,
        supervisor,
        planner=build_desired_state,
        lease_reconciler=None,
    ) -> None:
        self._supervisor = supervisor
        self._planner = planner
        self._lease_reconciler = lease_reconciler or HostnameLeaseReconciler()
        self._task: asyncio.Task | None = None

    @staticmethod
    def event_relevant(topic: str, data: object) -> bool:
        if topic in {"session:registry", "network:serving"}:
            return True
        return (
            topic == "setting.changed"
            and isinstance(data, dict)
            and data.get("set_id")
            in {NAMESPACE_RESERVATION_SET_ID, SERVICE_TARGET_SET_ID, SERVICE_AUTH_SET_ID, SERVICE_AUTH_SECRET_SET_ID}
        )

    async def reconcile_once(self, force: bool = False) -> dict:
        # Hostname registration must precede certificate readiness: the
        # registry's persona-label binding is what DNS-01 uses to derive the
        # challenge name on first issuance.
        try:
            await self._lease_reconciler.reconcile()
        except Exception:
            # Lease convergence and local gateway fail-closed behavior are
            # independent.  An unreadable Settings fold must still reach the
            # planner, which removes any previously loaded Caddy routes.
            logger.warning("Hostname lease reconciliation failed", exc_info=True)
        return await self._supervisor.reconcile(await self._planner(), force=force)

    async def _run(self, event_bus) -> None:
        queue = event_bus.subscribe(client_id="web-gateway-supervisor")
        try:
            await self._reconcile_safely()
            loop = asyncio.get_running_loop()
            watchdog_at = loop.time() + RECONCILE_INTERVAL_SECONDS
            while True:
                try:
                    topic, data, _sequence = await asyncio.wait_for(
                        queue.get(),
                        timeout=max(0.0, watchdog_at - loop.time()),
                    )
                except asyncio.TimeoutError:
                    await self._reconcile_safely()
                    watchdog_at = loop.time() + RECONCILE_INTERVAL_SECONDS
                    continue
                if self.event_relevant(topic, data):
                    # A burst of events needs one pass, not one per event:
                    # every pass reads the whole desired state anyway, and
                    # events that arrive during it queue for the next.
                    while True:
                        try:
                            queue.get_nowait()
                        except asyncio.QueueEmpty:
                            break
                    await self._reconcile_safely()
                    watchdog_at = loop.time() + RECONCILE_INTERVAL_SECONDS
        finally:
            event_bus.unsubscribe(queue)

    async def _reconcile_safely(self) -> None:
        try:
            await self.reconcile_once()
        except Exception:
            logger.warning("Service gateway reconciliation failed", exc_info=True)

    async def start(self, event_bus) -> None:
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(
            self._run(event_bus), name="web-gateway-supervisor"
        )

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except (asyncio.CancelledError, Exception):
            pass
        self._task = None


class WebGatewaySupervisor:
    """Serialize complete desired-state transitions for one local Caddy."""

    def __init__(
        self,
        *,
        runtime: GatewayRuntime,
        loader: Loader,
        now: Callable[[], float] | None = None,
    ) -> None:
        self._runtime = runtime
        self._loader = loader
        self._lock = asyncio.Lock()
        self._state = "stopped"
        self._reason = "no-publications"
        self._detail: str | None = None
        self._last_error: str | None = None
        self._loaded_config: str | None = None
        self._loaded_routes: tuple[DesiredRoute, ...] = ()
        self._loaded_instance_marker: str | None = None
        self._config_revision = 0
        self._now = now or time.monotonic
        self._failed_signature: tuple | None = None
        self._failure_count = 0
        self._retry_at = 0.0
        self._runtime_observed_stopped = False
        self._loaded_helpers: tuple[AuthHelper, ...] = ()

    def status(self) -> dict:
        result = {
            "state": self._state,
            "reason": self._reason,
            "advertised_routes": sorted(
                route.route_id for route in self._loaded_routes
            ),
            "config_revision": self._config_revision,
            "auth_helpers": [helper.helper_id for helper in self._loaded_helpers],
        }
        if not getattr(self._runtime, "helpers_known", True):
            # The runtime could not read its own record of running helpers;
            # say so rather than reporting none.
            result["managed_helpers"] = "unknown"
        if self._detail is not None:
            result["detail"] = self._detail
        if self._last_error is not None:
            result["error"] = self._last_error
        return result

    async def reconcile(self, desired: GatewayDesiredState, force: bool = False) -> dict:
        async with self._lock:
            self._detail = desired.detail if not desired.ready else None
            if not desired.routes or not desired.ready:
                return await self._stop(
                    desired.reason
                    or ("no-publications" if not desired.routes else "not-ready")
                )

            signature = (desired.caddyfile, desired.routes, desired.ready, desired.helpers)
            if signature != self._failed_signature:
                self._failure_count = 0
                self._retry_at = 0.0
            elif self._now() < self._retry_at:
                self._state = "backoff"
                self._reason = "backoff"
                return self.status()

            self._runtime_observed_stopped = False
            try:
                healthy = await self._runtime.is_healthy()
            except Exception as exc:
                return await self._fail(desired, exc)
            marker = await self._runtime.instance_marker() if healthy else None
            if healthy and marker != self._loaded_instance_marker:
                # Caddy can restart in the same container under
                # `restart: unless-stopped`. Its bootstrap is healthy but has
                # none of the dynamic routes loaded into the prior process.
                self._loaded_config = None
                self._loaded_routes = ()
                self._loaded_instance_marker = None
            unchanged = (
                not force
                and healthy
                and marker is not None
                and self._loaded_instance_marker == marker
                and self._loaded_config == desired.caddyfile
                and self._loaded_routes == desired.routes
                and self._loaded_helpers == desired.helpers
            )
            if unchanged:
                self._state = "healthy"
                self._reason = "ready"
                self._last_error = None
                return self.status()

            if not healthy:
                # A dead process cannot be serving the previously loaded
                # routes. Clear the advertisement before attempting recovery.
                self._loaded_config = None
                self._loaded_routes = ()
                self._loaded_instance_marker = None
                self._state = "starting"
                self._reason = "starting"
                try:
                    await self._runtime.ensure_started()
                    healthy = await self._runtime.is_healthy()
                    marker = (
                        await self._runtime.instance_marker() if healthy else None
                    )
                except Exception as exc:
                    return await self._fail(desired, exc)
                if not healthy:
                    return await self._fail(
                        desired, RuntimeError("gateway did not become healthy")
                    )

            self._state = "loading"
            self._reason = "loading"
            try:
                await self._runtime.reconcile_helpers(desired.helpers, marker)
                await self._loader(desired.caddyfile)
            except Exception as exc:
                return await self._fail(desired, exc)

            # Advertisement is an output of a verified load, never an input to
            # it and never visible during starting/loading.
            self._loaded_config = desired.caddyfile
            self._loaded_routes = desired.routes
            self._loaded_helpers = desired.helpers
            self._loaded_instance_marker = marker
            self._config_revision += 1
            self._state = "healthy"
            self._reason = "ready"
            self._last_error = None
            self._failed_signature = None
            self._failure_count = 0
            self._retry_at = 0.0
            return self.status()

    async def _stop(self, reason: str) -> dict:
        running = bool(self._loaded_routes)
        if not running and not self._runtime_observed_stopped:
            running = await self._runtime.is_healthy()
        if running:
            self._state = "draining"
            self._reason = reason
            await self._runtime.stop()
        self._runtime_observed_stopped = True
        self._loaded_config = None
        self._loaded_routes = ()
        self._loaded_instance_marker = None
        self._state = "stopped"
        self._loaded_helpers = ()
        self._reason = reason
        self._last_error = None
        self._failed_signature = None
        self._failure_count = 0
        self._retry_at = 0.0
        return self.status()

    async def _fail(self, desired: GatewayDesiredState, exc: Exception) -> dict:
        self._state = "failed"
        self._reason = "load-failed"
        self._last_error = str(exc)
        signature = (desired.caddyfile, desired.routes, desired.ready, desired.helpers)
        if signature != self._failed_signature:
            self._failure_count = 0
        self._failed_signature = signature
        self._failure_count += 1
        delay = min(
            INITIAL_BACKOFF_SECONDS * (2 ** (self._failure_count - 1)),
            MAX_BACKOFF_SECONDS,
        )
        self._retry_at = self._now() + delay

        desired_by_id = {
            route.route_id: route.fingerprint for route in desired.routes
        }
        old_still_authorized = all(
            desired_by_id.get(route.route_id) == route.fingerprint
            for route in self._loaded_routes
        )
        if not old_still_authorized:
            await self._runtime.stop()
            self._runtime_observed_stopped = True
            self._loaded_config = None
            self._loaded_routes = ()
            self._loaded_helpers = ()
            self._loaded_instance_marker = None
        return self.status()


async def _load_complete_config(caddyfile: str) -> None:
    await asyncio.to_thread(service_gateway.load_caddyfile, caddyfile)


_runtime = ComposeGatewayRuntime()
_supervisor = WebGatewaySupervisor(
    runtime=_runtime,
    loader=_load_complete_config,
)
_worker = GatewayReconcileWorker(supervisor=_supervisor)


def status() -> dict:
    """Return process-local observed state; durable rows remain authoritative."""
    result = _supervisor.status()
    # Loaded as 'unavailable', with the reason: the address answers, with a 503.
    result["unavailable"] = {
        reservation_id: reason for (_org, reservation_id), reason in _said_unavailable.items()
        if reservation_id in result["advertised_routes"]
    }
    return result


async def request_reload() -> dict:
    """Force the gateway to re-load its config even when it is unchanged.

    A plain reconcile short-circuits when the rendered caddyfile matches what is
    loaded, so it cannot rebuild stale gateway/connection state. This forces the
    reload — the one lever that cleared the 2026-09-21 serve-gateway 502 (graph
    note ce276e04-7e2). Wired into the Published Links "Refresh" action so that
    button actually rebuilds the gateway binding, not just re-checks the target.
    """
    return await _worker.reconcile_once(force=True)


async def start_worker(event_bus) -> None:
    await _worker.start(event_bus)


async def stop_worker() -> None:
    # Deliberately leave a healthy Caddy running across a Dashboard hot reload.
    # The next process reconstructs and atomically reloads durable desired state.
    await _worker.stop()
