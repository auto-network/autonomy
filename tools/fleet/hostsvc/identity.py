"""The host service's own identity (bead auto-yhsbs, A4, child 1; decision
note draft "a host service's identity in an organization's ledger" §10
"Keys"; scenarios Q3, Q4; register T1, T2).

The operator's model: "You're going to start the service. We get an identity
from it. That identity gets invited by an admin to serve an org." So the host
holds no personal root and no member's credential (T1): at first start it
writes a 32-byte seed of its own to a root-only file on its own disk, and a
durable machine id beside it. For an organization with genesis id G it
derives, by the standard derivations every member's keys use:

* its ledger key, ``derive_persona(seed, G)``: the key an administrator
  invites and the host's ``member.claim`` is signed with;
* its serving key, ``derive_serving_machine_key(seed, G, machine_id)``: the
  key it presents to the relay when it serves that organization.

And, for no organization, its fleet-sync machine key
``derive_machine_key(seed, machine_id)``: the writer identity its fleet
stores are activated under (fleet_runtime), which must be the same at every
start.

Both carry G, so two organizations, or the relay, cannot link one host's keys
(T2, R-UNLINK). Nothing derived is stored: it is derived again when needed.
An existing seed is never replaced: a new seed would be a different host.

``python3 -m tools.fleet.hostsvc identity --org <genesis id>`` prints the
identity an administrator invites for that organization.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass

from tools.network.idkit.keys import KeyPair
from tools.network.idkit.persona import (
    PERSONA_SEED_LEN, derive_machine_key, derive_persona, derive_serving_machine_key,
    mint_machine_id,
)

#: Inside the host service's state directory, which run-container mounts
#: from the host's disk, so the identity outlives the container.
IDENTITY_DIR = "/var/lib/autonomy-hostsvc/identity"
SEED_FILE = "seed"
MACHINE_ID_FILE = "machine-id"

_HEX64 = re.compile(r"^[0-9a-f]{64}$")


class IdentityError(Exception):
    """The host's identity could not be read or made: ``code`` is typed."""

    def __init__(self, code: str, detail: str):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail = code, detail


def _create_once(path: str, data: bytes, mode: int) -> bool:
    """Write *data* to *path* only if it does not exist: True when this call
    created it. The file appears whole or not at all (written to a temporary
    name, then linked, which fails if *path* exists), so another process
    never reads it half-written, and one creating it first is not an error:
    its file is the one kept."""
    if os.path.exists(path):
        return False
    tmp = f"{path}.{os.getpid()}.{os.urandom(4).hex()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        os.link(tmp, path)
    except FileExistsError:
        return False
    finally:
        os.unlink(tmp)
    dfd = os.open(os.path.dirname(path), os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)
    return True


@dataclass(frozen=True)
class OrgIdentity:
    """The host's keys in one organization (public halves)."""

    org: str
    persona_pub: str
    serving_pub: str
    machine_id: str

    def as_dict(self) -> dict:
        return {"org": self.org, "persona_pub": self.persona_pub,
                "serving_pub": self.serving_pub, "machine_id": self.machine_id}


class HostIdentity:
    """The host's seed and machine id, and what derives from them."""

    def __init__(self, seed: bytes, machine_id: str):
        if len(seed) != PERSONA_SEED_LEN:
            raise IdentityError("identity-unreadable",
                                f"the seed is {len(seed)} bytes, not {PERSONA_SEED_LEN}")
        if not _HEX64.fullmatch(machine_id):
            raise IdentityError("identity-unreadable", "the machine id is not 64 lowercase hex")
        self._seed = seed
        self.machine_id = machine_id

    def persona(self, genesis_id: str) -> KeyPair:
        """The host's ledger key in organization *genesis_id*."""
        return derive_persona(self._seed, _genesis(genesis_id))

    def serving(self, genesis_id: str) -> KeyPair:
        """The host's serving key in organization *genesis_id*."""
        return derive_serving_machine_key(self._seed, _genesis(genesis_id), self.machine_id)

    def machine_key(self) -> KeyPair:
        """The host's fleet-sync machine key, the standard per-machine
        derivation from its seed and machine id: the same at every start, so
        a fleet store activated under it stays writable after a restart."""
        return derive_machine_key(self._seed, self.machine_id)

    def for_org(self, genesis_id: str) -> OrgIdentity:
        return OrgIdentity(org=_genesis(genesis_id),
                           persona_pub=self.persona(genesis_id).public_hex,
                           serving_pub=self.serving(genesis_id).public_hex,
                           machine_id=self.machine_id)


def _genesis(genesis_id: str) -> str:
    if not isinstance(genesis_id, str) or not _HEX64.fullmatch(genesis_id):
        raise IdentityError("bad-org", "an organization is named by its 64-hex genesis id")
    return genesis_id


def ensure(directory: str | None = None) -> HostIdentity:
    """The host's identity, made on first use: a fresh seed (0600) and machine
    id in *directory* (0700), each written once and never replaced. A file
    that is there and does not read is refused, never remade."""
    directory = directory or IDENTITY_DIR
    os.makedirs(directory, mode=0o700, exist_ok=True)
    seed_path = os.path.join(directory, SEED_FILE)
    id_path = os.path.join(directory, MACHINE_ID_FILE)
    _create_once(seed_path, os.urandom(PERSONA_SEED_LEN), 0o600)
    _create_once(id_path, (mint_machine_id() + "\n").encode("ascii"), 0o600)
    try:
        with open(seed_path, "rb") as f:
            seed = f.read()
        with open(id_path, encoding="ascii") as f:
            machine_id = f.read().strip()
    except (OSError, UnicodeDecodeError) as exc:
        raise IdentityError("identity-unreadable", f"{directory}: {exc}") from None
    return HostIdentity(seed, machine_id)
