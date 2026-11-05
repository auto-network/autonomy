"""Read a casync blob index (``.caibx``) as desync writes it.

Only reading is needed: which chunks a file is made of, in order, and
their uncompressed sizes. That is enough to say what a delta must carry
before any desync call, and to pick seeds for an extract.

Layout (casync ``caformat.h``): a 48-byte index header (size, type,
feature flags, min/avg/max chunk size), a 16-byte table header, then
40-byte items (end offset ``u64``, chunk id 32 bytes), closed by a tail
item whose first two words are zero.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import List, Tuple

CA_FORMAT_INDEX = 0x96824D9C7B129FF9
CA_FORMAT_TABLE = 0xE75B9E112F17417D
CA_FORMAT_TABLE_TAIL_MARKER = 0x4B4F050E5549ECD1
CA_FORMAT_SHA512_256 = 0x2000000000000000

_HEADER = struct.Struct("<QQQQQQ")
_TABLE = struct.Struct("<QQ")
_ITEM = struct.Struct("<Q32s")
_TAIL = struct.Struct("<QQQQQ")


class IndexFormatError(ValueError):
    """The bytes are not a casync blob index this package accepts."""


@dataclass(frozen=True)
class BlobIndex:
    min_size: int
    avg_size: int
    max_size: int
    chunks: Tuple[Tuple[str, int], ...]  # (chunk id hex, uncompressed size), in order

    @property
    def size(self) -> int:
        return sum(size for _, size in self.chunks)

    def ids(self) -> List[str]:
        return [chunk_id for chunk_id, _ in self.chunks]


def parse(data: bytes) -> BlobIndex:
    if len(data) < _HEADER.size + _TABLE.size + _TAIL.size:
        raise IndexFormatError("index is too short")
    size, kind, flags, min_size, avg_size, max_size = _HEADER.unpack_from(data, 0)
    if size != _HEADER.size or kind != CA_FORMAT_INDEX:
        raise IndexFormatError("not a casync blob index")
    if flags & CA_FORMAT_SHA512_256:
        raise IndexFormatError("index uses SHA-512/256; this package uses sha256 only")
    _, table_kind = _TABLE.unpack_from(data, _HEADER.size)
    if table_kind != CA_FORMAT_TABLE:
        raise IndexFormatError("missing chunk table")
    body = data[_HEADER.size + _TABLE.size : len(data) - _TAIL.size]
    if len(body) % _ITEM.size:
        raise IndexFormatError("chunk table is not a whole number of items")
    zero1, zero2, _, _, marker = _TAIL.unpack_from(data, len(data) - _TAIL.size)
    if zero1 or zero2 or marker != CA_FORMAT_TABLE_TAIL_MARKER:
        raise IndexFormatError("missing table tail")
    chunks = []
    start = 0
    for end, chunk_id in _ITEM.iter_unpack(body):
        if end <= start:
            raise IndexFormatError("chunk offsets are not increasing")
        chunks.append((chunk_id.hex(), end - start))
        start = end
    return BlobIndex(min_size, avg_size, max_size, tuple(chunks))
