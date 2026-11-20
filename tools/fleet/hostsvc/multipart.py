"""A multipart/form-data body parsed as it streams (the host service's create
and upload routes; design graph://11b8d0f1-4b0 §10.1).

Its own parser because the dashboard's form path either needs a new
dependency (``request.form``, python-multipart) or holds the body in memory
(``server._parse_form_data``'s fallback); the caller is the member's
dashboard, a trusted fleet peer forwarding its own route's body. A part's
bytes are handed to :meth:`MultipartStream.take` as they arrive, never held
by the parser; a subclass decides what each part may be.
"""

from __future__ import annotations

import re


def _header_param(headers: str, name: str) -> str | None:
    found = re.search(rf'{name}="([^"]*)"', headers)
    return found.group(1) if found else None


class MultipartStream:
    """The parsing; subclasses implement :meth:`start_part` (validate a part
    from its headers), :meth:`take` (a piece of its body), :meth:`end_part`
    and :meth:`at_end` (validate the whole). While :meth:`paused` is true
    after a part's headers, its body is not taken: the caller decides first,
    then feeds ``b""`` to go on."""

    def __init__(self, content_type: str, what: str = "the body"):
        found = re.search(r'boundary="?([^";]+)"?', content_type or "")
        if "multipart/form-data" not in (content_type or "") or not found:
            raise ValueError(f"{what} is a multipart body")
        self.delim = b"\r\n--" + found.group(1).encode("latin-1")
        self.buf = bytearray(b"\r\n")      # the first delimiter reads like the rest
        self.state = "delim"
        #: The current part's name and filename (from Content-Disposition).
        self.name: str | None = None
        self.filename: str | None = None
        self.finished = False

    # ---- what a subclass decides -------------------------------------------
    def start_part(self, name: str | None, filename: str | None, headers: str) -> None:
        """A part begins: raise ValueError to refuse it."""

    def paused(self) -> bool:
        return False

    def take(self, data: bytes) -> None:
        raise NotImplementedError

    def end_part(self) -> None:
        """The current part ended."""

    def at_end(self) -> None:
        """The closing delimiter: raise ValueError if the body is incomplete."""

    # ---- the parsing ---------------------------------------------------------
    def feed(self, data: bytes) -> None:
        self.buf += data
        while not self.finished:
            if self.state == "delim":
                need = len(self.delim) + 2
                if len(self.buf) < need:
                    return
                if not self.buf.startswith(self.delim):
                    raise ValueError("the body is not the multipart it names")
                tail = bytes(self.buf[len(self.delim):need])
                if tail == b"--":
                    self.at_end()
                    self.finished = True
                    return
                if tail != b"\r\n":
                    raise ValueError("a malformed part delimiter")
                del self.buf[:need]
                self.state = "headers"
            elif self.state == "headers":
                end = self.buf.find(b"\r\n\r\n")
                if end < 0:
                    return
                headers = bytes(self.buf[:end]).decode("latin-1")
                del self.buf[:end + 4]
                self.name = _header_param(headers, "name")
                self.filename = _header_param(headers, "filename")
                self.start_part(self.name, self.filename, headers)
                self.state = "body"
            elif self.state == "body":
                if self.paused():
                    return                       # the caller decides first
                end = self.buf.find(self.delim)
                if end < 0:
                    n = len(self.buf) - (len(self.delim) - 1)
                    if n > 0:
                        self.take(bytes(self.buf[:n]))
                        del self.buf[:n]
                    return
                self.take(bytes(self.buf[:end]))
                del self.buf[:end]
                self.state = "delim"
                self.end_part()
