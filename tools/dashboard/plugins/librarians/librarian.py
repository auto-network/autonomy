"""What a librarian is: a small job that reads what is new, again and again.

A librarian supplies the parts below and nothing else. Everything between them
is run.py's: when it starts, where it stopped reading, the call to a model, the
results without duplicates, the limits, the cost and the daily figures.
SKILL.md shows how to write one.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Protocol

LOCAL, PLAN = "local", "plan"


@dataclass(frozen=True)
class Piece:
    """Some new text and where it stands. ``place`` holds plain values that
    find it again; ``spoken`` whether a person or an assistant wrote it."""
    text: str
    place: dict[str, Any]
    org: str = ""
    spoken: bool = True


@dataclass(frozen=True)
class Block:
    """Pieces of one source that a model reads in one call."""
    pieces: tuple[Piece, ...]

    @property
    def text(self) -> str:
        return "\n\n".join(p.text for p in self.pieces)


@dataclass(frozen=True)
class Found:
    """One result. ``identity`` tells it from every other; only a keyed
    fingerprint of it is stored, so it may be a secret. ``keep`` is stored as
    it is and must not hold one."""
    identity: str
    keep: dict[str, Any]
    piece: Piece
    at: dict[str, Any] = field(default_factory=dict)        # where in the piece, stored with its place


@dataclass(frozen=True)
class Question:
    """What a model is asked about each block, and how its reply is read.
    ``read`` raises ValueError for a reply that can't be read."""
    primer: str
    schema: dict[str, Any]
    read: Callable[[dict, Block], Iterable[Found]]
    wants: Callable[[Piece], bool] = lambda piece: True
    by: str = LOCAL
    model: str = ""                     # for the plan; a local engine has its own
    block: int = 6000                   # characters


class Source(Protocol):
    """New text since the last time. ``read`` yields batches; the position
    after a batch is stored by its ``done``, once its results are."""

    def read(self, librarian: str) -> Iterable["Batch"]: ...


@dataclass(frozen=True)
class Batch:
    pieces: tuple[Piece, ...]
    done: Callable[[], None]
    of: str = ""                        # the log it is from: when one batch waits, those behind it in the same log do
    at: int = 0                         # its position there


@dataclass(frozen=True)
class Librarian:
    name: str                           # [a-z-]+; its use is "librarian.<name>"
    label: str                          # what people read, on the Tokens page and in Central
    every_s: float
    source: Source
    rules: Callable[[Piece], Iterable[Found]] = lambda piece: ()
    question: Question | None = None
    #: Every row still "new", at the end of each run. It may come again for the same
    #: row until the librarian has given it another state.
    found: Callable[[list[dict]], None] | None = None

    @property
    def use(self) -> str:
        return f"librarian.{self.name}"


def blocks(pieces: Iterable[Piece], size: int) -> list[Block]:
    """Pieces of the same organization and place["of"] in calls of about *size* characters.
    A longer one is cut, with some text on both sides of the cut."""
    out: list[Block] = []
    held: list[Piece] = []

    def close() -> None:
        if held:
            out.append(Block(tuple(held)))
            held.clear()
    for piece in pieces:
        if held and (piece.org, piece.place.get("of")) != (held[0].org, held[0].place.get("of")):
            close()
        if len(piece.text) > size:
            close()
            step = size - OVERLAP
            for at in range(0, max(1, len(piece.text) - OVERLAP), step):
                out.append(Block((Piece(piece.text[at:at + size], {**piece.place, "at_char": at}, piece.org, piece.spoken),)))
            continue
        if held and sum(len(p.text) for p in held) + len(piece.text) > size:
            close()
        held.append(piece)
    close()
    return out


OVERLAP = 300
