"""The renderer contract: what goes into a summary renderer, what comes out.

This is the seam the operator asked for: an LLM with the kit primer is the
first implementation, and a purpose-built model must be able to replace it
without anything else changing. A renderer is anything with

    id: str
    render(request: RenderRequest) -> RenderResult

or, out of process, an HTTP endpoint that accepts ``RenderRequest.to_json()``
and answers with a ``RenderResult`` JSON object (``HttpRenderer``).

Versioning: ``CONTRACT`` names the shape of both objects. A field may be added
with a default under the same version; renaming or removing one, or changing
what ``output`` means, is a new version. Every dataset row records the
contract, kit and primer versions it was produced under, so a corpus row can
always be replayed against a new renderer.

``mode`` decides what ``output`` must hold:

* ``keyframe`` — the complete page: one ``<k-page>`` element.
* ``delta`` — operations only: one ``<k-ops>`` element of ``<k-op>`` children
  addressing the previous page's element ids (see the kit primer).

With ``representation="spec"`` (approach B) the output is JSON instead: a full
page spec for a keyframe, ``{"ops": [...]}`` for a delta (see catalog.py and
kit/mapper_primer.md). Both fields were added with defaults, so version 1
requests and rows remain valid.

The pipeline, not the renderer, sanitizes, lints, applies operations and
decides whether a delta drifted.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

CONTRACT = "summary-render/1"
MODES = ("keyframe", "delta")


@dataclass
class RenderRequest:
    mode: str                         # keyframe | delta
    new_markdown: str
    kit_version: str
    primer_version: str
    primer: str                       # the common primer text (the system prompt for LLMs)
    prev_markdown: str = ""           # delta only
    diff: str = ""                    # delta only: unified diff prev → new
    prev_html: str = ""               # delta only: the current page (sanitized)
    session: str = ""                 # opaque label, for logs only
    contract: str = CONTRACT
    representation: str = "markup"    # markup (approach A) | spec (approach B: catalog JSON)
    prev_spec: str = ""               # spec delta only: the current page spec, JSON

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0


@dataclass
class RenderResult:
    output: str                       # raw renderer output (page or ops, per mode)
    renderer: str                     # renderer id, e.g. "llm:anthropic/claude-haiku-5.5"
    model: str = ""
    provider: str = ""
    latency_ms: int = 0
    usage: Usage = field(default_factory=Usage)
    cost_usd: float | None = None
    contract: str = CONTRACT
    call_id: str = ""                 # the provider's response id, when it gives one

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "RenderResult":
        usage = data.get("usage") or {}
        return cls(
            output=str(data.get("output") or ""),
            renderer=str(data.get("renderer") or "http"),
            model=str(data.get("model") or ""),
            provider=str(data.get("provider") or ""),
            latency_ms=int(data.get("latency_ms") or 0),
            usage=Usage(int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0),
                        int(usage.get("cached_tokens") or 0)),
            cost_usd=(float(data["cost_usd"]) if data.get("cost_usd") is not None else None),
            contract=str(data.get("contract") or CONTRACT),
        )


class Renderer(Protocol):
    id: str

    def render(self, request: RenderRequest) -> RenderResult: ...


class RenderError(RuntimeError):
    """A renderer failed to produce output (transport, quota, refusal)."""


class SpendLimitReached(RenderError):
    """The provider refuses every call for now because of money: asking again,
    or asking for another model, gets the same answer."""
