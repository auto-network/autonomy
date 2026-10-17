"""``autonomy.machine.primer#1`` — machine-scoped primer overlay.

Markdown folded into the rendered primer of every session of one org that
starts on THIS machine, under a generated ``## Machine Conventions`` heading
after the org layer. It is how a machine says something only it knows --
how merges land from here, which mount is local, what this box lacks --
without telling every other machine in the fleet the same thing.

Machine-homed: the row lives in this machine's own store and never
replicates, so the renderer reads it there explicitly (``org="machine"``).
Publication cannot carry it into an org's primer instead: the org layers
are read from the org's own database with ``peers=[]``, and
``settings_ops._assert_home`` refuses this set anywhere but the machine
store. The primer is rendered on the machine the session runs on, so a
session launched from another machine still gets this machine's blocks.

Keyed by the org the rendered workspace belongs to: the bare key
``<org>`` plus any number of named blocks ``<org>:<block-name>``, with the
same ``enabled`` / ``order`` contract as ``autonomy.org.primer#1``.

The machine store holds every organization's blocks in one database, so
the key is the only boundary between them, and the schema declares it:
``@org_writeback_namespace(suffix="block_name")``. A session of an
organization writes ``<block-name>`` and the Settings write path files it
as ``<its org>:<block-name>``; it cannot name another organization's
prefix, nor any bare ``<org>`` key. The bare key -- the layer's lead
block, which is also the layer's whole content when there are no named
blocks -- is written from the operator's seat (dashboard or host
terminal), which addresses every key of the machine store directly. The
renderer needs nothing from the bare row: a layer made only of named
blocks renders in full.
"""

from __future__ import annotations

from typing import Any

from .org_primer import _validate_primer_payload
from .registry import (
    SettingSchema,
    home,
    keyed_per_entity,
    org_writeback_namespace,
    publication_band,
)


SET_ID = "autonomy.machine.primer"
SCHEMA_REVISION = 1


SYNOPSIS = {
    "summary": (
        "Machine-scoped markdown overlay folded into the primer of every "
        "session of an org that starts on this machine; never replicates."
    ),
    "nouns": [
        "machine primer", "machine overlay", "machine conventions",
        "primer overlay", "per-machine instructions",
    ],
    "related_set_ids": [
        "autonomy.org.primer#1",
        "autonomy.workspace.primer#1",
    ],
}


@publication_band(min="raw", max="raw")
@home("machine")
@keyed_per_entity(key_strategy="org_slug[:block_name]")
@org_writeback_namespace(suffix="block_name")
class MachinePrimerV1(SettingSchema):
    """Shape of an ``autonomy.machine.primer#1`` payload."""

    set_id = SET_ID
    schema_revision = SCHEMA_REVISION

    _field_metadata: dict[str, dict] = {
        "markdown": {
            "type": "string",
            "required": True,
            "description": (
                "Markdown body inlined under the generated "
                "``## Machine Conventions`` heading. Supply section "
                "headings at ``###`` or deeper so they nest under it."
            ),
        },
        "enabled": {
            "type": "boolean",
            "description": (
                "When false the block is skipped without deleting the "
                "row, so content can be parked without losing it."
            ),
            "default": True,
        },
        "order": {
            "type": "integer",
            "description": (
                "Sort position among the blocks sharing this layer. "
                "Lower renders earlier; ties break on key, so the "
                "unsuffixed row always leads. Default 100."
            ),
            "default": 100,
        },
    }

    @classmethod
    def validate(cls, payload: Any) -> None:
        _validate_primer_payload(cls, payload)
