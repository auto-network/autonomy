"""A plain markdown note as blocks and sentences that can be pointed at.

The document view (graph://850376e9-3f5) shows a note as text only and lets a
reader tap a sentence. Each sentence here carries its exact range in the
markdown source, so new wording for it goes back where it came from. This is
not a markdown renderer: what it does not recognise as prose (code, tables,
HTML, pictures, rules) is one block that is chosen whole.

``split(body)`` returns blocks in order::

    {id, kind: heading|paragraph|item|quote|code|table|other|rule,
     level, marker, sentences: [{id, start, end, lead, spans: [{t, b, i, c, h}]}]}

``h`` is where a link leads: https, a path here, or /graph/ID for graph://ID.
A table also has ``rows`` (each a list of cells, each spans; the first row is
its head), code its ``text`` without the fence, a line of pictures its
``images`` [{alt, src}], a line with a design's link its ``design`` {title, path}: what is needed to show them.

``start`` and ``end`` are UTF-16 code units, as a browser counts. Ids hold
for one version of the note. Everything outside the sentences is blank space
or markup.
"""
from __future__ import annotations

import re

_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")
_HEADING = re.compile(r" {0,3}(#{1,6})[ \t]+(?=\S)")
_ITEM = re.compile(r"([ \t]*)([-*+]|\d{1,9}[.)])[ \t]+(?=\S)")
_RULE = re.compile(r" {0,3}([-*_])[ \t]*(?:\1[ \t]*){2,}$")
_QUOTE = re.compile(r" {0,3}>[ \t]?")
_QUOTE_LEAD = re.compile(r"(?: {0,3}>[ \t]*\r?\n)* {0,3}>[ \t]*")
_TABLE_LINE = re.compile(r"[ \t]*\|?[ \t]*:?-+:?[ \t]*(\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$")
_OTHER = re.compile(r" {0,3}(<[A-Za-z/!]|!\[[^\]]*\]\([^)]*\)[ \t]*$)")
#: A line of nothing but the note's pictures: one is a picture, more are a gallery. A line that is only the
#: link to a design or a deck shows that design. Each is a block of its own line.
_A_PICTURE = r"!\[[^\]]*\]\(graph://[0-9a-f]{8}[0-9a-f-]*\)"
_PICTURES_LINE = re.compile(rf" {{0,3}}(?:{_A_PICTURE}[ \t]*)+$")
_DESIGN_LINE = re.compile(r" {0,3}\[([^\[\]]+)\]\((/(?:design|present)/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
                          r"(?:/\d+)?(?:\?machine=[\w-]+)?)\)[ \t]*$", re.I)
_CODE = re.compile(r"(`+)(?!`)(.+?)(?<!`)\1(?!`)", re.S)
_LINK = re.compile(r"!?\[((?:[^\[\]]|\[[^\]]*\])*)\]\([^()\s]*(?:\([^()]*\)[^()\s]*)*(?:\s+\"[^\"]*\")?\)")
_PICTURE = re.compile(r"!\[([^\]]*)\]\(graph://([0-9a-f]{8}[0-9a-f-]*)\)")
_BARE = r"graph://[0-9a-f]{8}[0-9a-f-]*|https?://[^\s<>()\[\]\"']*[^\s<>()\[\]\"'.,;:!?*_]"
_STOP = re.compile(r"[.!?…]+[*_\"'”’)\]]*(?=\s)")
_NEXT = re.compile(r"\s+[*_\"'“‘(\[]*[A-Z0-9`]|\s+[^\x00-\x7f]")
_SHORT = re.compile(r"(?:^|[\s(])(?:e\.g|i\.e|etc|vs|cf|approx|Mr|Mrs|Ms|Dr|Prof|St|No|Fig|Inc|Ltd|Jr|Sr|[A-Z])\.$")


def split(body: str) -> list[dict]:
    to_unit = _unit_table(body)
    out = []
    for n, (kind, level, marker, start, end) in enumerate(_blocks(body)):
        whole = kind in ("code", "table", "other", "rule")
        ranges = [(start, end)] if whole else _sentences(body, start, end)
        sentences = []
        for i, (a, b) in enumerate(ranges):
            spans = [{"t": body[a:b]}] if whole else _spans(_flat(body[a:b], kind))
            sentences.append({"id": f"{n}.{i}", "start": to_unit(a), "end": to_unit(b), "spans": spans,
                              "lead": i == 0 and len(ranges) > 1 and all(s.get("b") for s in spans)})
        if kind == "item" and sentences and re.match(r"\[[ xX]\] ", sentences[0]["spans"][0]["t"]):
            first = sentences[0]["spans"][0]
            first["t"] = ("\u2610" if first["t"][1] == " " else "\u2611") + first["t"][3:]
        out.append({"id": str(n), "kind": kind, "level": level, "marker": marker, "sentences": sentences,
                    **(_to_show(kind, body[start:end]) if whole else {})})
    return out


def whole(blocks: list[dict], body: str, spot: tuple[int, int], after: str) -> tuple[tuple[int, int], str, str] | None:
    """New wording *after* for the place *spot* of *body*, as the whole
    sentences it changes: ``(their place, how they read, how they would
    read)``. None when it isn't prose or reaches over more than one block."""
    from tools.graph.note_suggestions import cut
    for block in blocks:
        touched = [s for s in block["sentences"] if s["start"] < spot[1] and spot[0] < s["end"]]
        if not touched:
            continue
        a, b = min(touched[0]["start"], spot[0]), max(touched[-1]["end"], spot[1])
        if block["kind"] in ("code", "table", "other", "rule") or a < touched[0]["start"] or b > touched[-1]["end"]:
            return None
        return (a, b), cut(body, a, b), (cut(body, a, spot[0]) or "") + after + (cut(body, spot[1], b) or "")
    return None


def check(body: str) -> tuple[list[str], list[str], list[str]]:
    """What a writer should hear about the pictures and designs of *body*:
    ``(attachment ids shown, design ids shown, what won't show as meant)``."""
    pictures, designs, faults = [], [], []
    for kind, _level, _marker, start, end in _blocks(body):
        source = body[start:end]
        if kind == "code":
            continue
        shown = _to_show(kind, source)
        pictures += [p["src"].rpartition("/")[2] for p in shown.get("images", [])]
        if "design" in shown:
            designs.append(re.search(r"(?:design|present)/([0-9a-f-]{36})", shown["design"]["path"], re.I)[1])
        if "images" in shown:
            continue
        for found in _ANY_PICTURE.findall(_CODE.sub("", source)):
            slot = re.search(r"\((\{\d+\})\)", found)
            faults.append(f"{slot[1]} has no file: attach it with --attach." if slot else
                          f"{found[:60]} won't show as a picture: a picture is attached (graph://ID) and stands on a line with nothing but pictures.")
    return pictures, designs, list(dict.fromkeys(faults))


def _to_show(kind: str, source: str) -> dict:
    if kind == "table":
        lines = [line for line in source.splitlines() if line.strip()]
        return {"rows": [[_spans(cell) for cell in _cells(line)] for n, line in enumerate(lines) if n != 1]}
    if kind == "code":
        lines = source.splitlines()
        if _FENCE.match(lines[0]):
            lines = lines[1:-1] if len(lines) > 1 and _FENCE.match(lines[-1]) else lines[1:]
        return {"text": "\n".join(lines)}
    if kind != "other":
        return {}
    design = _DESIGN_LINE.match(source)
    if design:
        return {"design": {"title": design[1].strip(), "path": design[2]}}
    if not _PICTURES_LINE.match(source):
        return {}
    return {"images": [{"alt": alt, "src": f"/api/attachment/{ref}"} for alt, ref in _PICTURE.findall(source)]}


def _cells(line: str) -> list[str]:
    line = line.strip()
    line = line[1:] if line.startswith("|") else line
    line = line[:-1] if line.endswith("|") and not line.endswith("\\|") else line
    return [cell.strip().replace("\\|", "|") for cell in re.split(r"(?<!\\)\|", line)]


def _leads(url: str) -> str:
    """Where a link of the note may lead from the page; '' for anything else."""
    m = re.fullmatch(r"graph://([0-9a-f]{8}[0-9a-f-]*)", url)
    if m:
        return f"/graph/{m[1]}"
    return url if re.match(r"https?://[^\s]|/(?![/\\])", url) else ""


def shown(markdown: str) -> list[dict]:
    """The words of a piece of prose, as a sentence's ``spans``. Where a new
    paragraph begins there is a span ``{"t": "", "br": True}``."""
    out: list[dict] = []
    for part in re.split(r"\n[ \t]*\n\s*", markdown.strip()):
        out += [{"t": "", "br": True}] * bool(out) + _spans(_flat(part, "quote"))
    return out


_ANY_PICTURE = re.compile(r"!\[[^\]]*\]\([^)\n]*\)|<img\b[^>\n]*>", re.I)
_DESCRIBED = re.compile(r"!\[([^\]]*)\]\([^)\n]*\)")
_ADDRESS = re.compile(rf"(?<!\]\()(?:{_BARE})")


def first_words(body: str) -> str:
    """The first line of prose that has words, as one reads it: without marks,
    pictures and the addresses of links; without such a line what the first
    described picture shows. '' when there is neither."""
    body = body[:8000]
    for kind, _level, _marker, start, end in _blocks(body):
        if kind in ("code", "table", "rule"):
            continue
        for line in body[start:end].splitlines():
            line = _ADDRESS.sub("", _ANY_PICTURE.sub("", line))
            if kind == "other" and re.match(r"\s*<", line):
                continue
            words = "".join(s["t"] for s in _spans(re.sub(r"^\s*(?:\[[ xX]\]\s+|>\s*)", "", line)))
            words = re.sub(r"\s+([,.;:!?)])", r"\1", " ".join(words.replace("**", "").split()))
            if re.search(r"\w", words):
                return words
    return next((" ".join(alt.split()) for alt in _DESCRIBED.findall(body) if re.search(r"\w", alt)), "")


def _unit_table(body: str):
    """String index to UTF-16 position."""
    wide = [i for i, c in enumerate(body) if ord(c) > 0xFFFF]
    from bisect import bisect_left
    return lambda i: i + bisect_left(wide, i)


def _blocks(body: str) -> list[tuple]:
    """``(kind, level, marker, start, end)`` with the marker and the
    surrounding blank space left out of the range."""
    lines, at = [], 0
    for raw in body.splitlines(keepends=True):
        text = raw.rstrip("\r\n")
        lines.append((at, text))
        at += len(raw)
    out, i = [], 0

    def close(start: int, last: int) -> int:
        """The end of line *last* without its trailing space."""
        return lines[last][0] + len(lines[last][1].rstrip())

    def shows(text: str) -> bool:
        return bool(_PICTURES_LINE.match(text) or _DESIGN_LINE.match(text))

    def opens(k: int) -> bool:
        text = lines[k][1]
        return bool(shows(text) or _FENCE.match(text) or _HEADING.match(text) or _ITEM.match(text) or _RULE.match(text)
                    or _QUOTE.match(text) or _OTHER.match(text))

    while i < len(lines):
        offset, text = lines[i]
        if not text.strip():
            i += 1
            continue
        first = i
        fence = _FENCE.match(text)
        if fence:
            i += 1
            while i < len(lines) and not re.match(rf" {{0,3}}{re.escape(fence.group(1)[0])}{{{len(fence.group(1))},}}[ \t]*$",
                                                  lines[i][1]):
                i += 1
            i = min(i + 1, len(lines))
            out.append(("code", 0, "", offset, close(offset, i - 1)))
            continue
        if _RULE.match(text):
            out.append(("rule", 0, "", offset, close(offset, i)))
            i += 1
            continue
        heading = _HEADING.match(text)
        if heading:
            end = offset + len(re.sub(r"[ \t]+#+[ \t]*$", "", text).rstrip())
            out.append(("heading", len(heading.group(1)), "", offset + heading.end(), max(end, offset + heading.end())))
            i += 1
            continue
        if "|" in text and i + 1 < len(lines) and "|" in lines[i + 1][1] and _TABLE_LINE.match(lines[i + 1][1]):
            while i < len(lines) and "|" in lines[i][1]:
                i += 1
            out.append(("table", 0, "", offset, close(offset, i - 1)))
            continue
        if shows(text):
            out.append(("other", 0, "", offset, close(offset, i)))
            i += 1
            continue
        if _OTHER.match(text) or (text.startswith("    ") and not _ITEM.match(text)):
            code = text.startswith("    ")
            while i < len(lines) and lines[i][1].strip() and not shows(lines[i][1]) and (not code or lines[i][1].startswith("    ")):
                i += 1
            out.append(("code" if code else "other", 0, "", offset, close(offset, i - 1)))
            continue
        item, quote = _ITEM.match(text), _QUOTE.match(text)
        kind, level, marker, start = "paragraph", 0, "", offset + len(text) - len(text.lstrip())
        if quote:
            kind = "quote"
            start = _QUOTE_LEAD.match(body, offset).end()
        elif item:
            kind, marker = "item", item.group(2)
            level, start = len(item.group(1).expandtabs(4)) // 2, offset + item.end()
        i += 1
        # The lines that belong to it: a quote's own, or plain ones that open nothing new.
        while i < len(lines) and lines[i][1].strip() and (bool(_QUOTE.match(lines[i][1])) if quote else not opens(i)):
            i += 1
        out.append((kind, level, marker, start, close(offset, i - 1)))
    return [b for b in out if b[4] > b[3]]


def _sentences(body: str, start: int, end: int) -> list[tuple[int, int]]:
    text, out, at = body[start:end], [], 0
    closed = [(m.start(), m.end()) for m in (*_CODE.finditer(text), *_LINK.finditer(text))]
    for stop in _STOP.finditer(text):
        i = stop.end()
        if any(a < i < b for a, b in closed) or not _NEXT.match(text, i) or not _balanced(text[at:i]):
            continue
        if text[stop.start()] == "." and _SHORT.search(text[at:stop.start() + 1]):
            continue
        out.append((start + at, start + i))
        at = i + len(text[i:]) - len(text[i:].lstrip())
    if text[at:].strip():
        out.append((start + at, start + len(text.rstrip())))
    return out


def _balanced(text: str) -> bool:
    """No emphasis or code left open, so a piece of it stands on its own."""
    bare = _CODE.sub("", text)
    if "`" in bare:
        return False
    stars = re.sub(r"\\.", "", bare)
    return stars.count("**") % 2 == 0 and stars.replace("**", "").count("*") % 2 == 0 and stars.count("__") % 2 == 0


def _flat(text: str, kind: str) -> str:
    if kind == "quote":
        text = re.sub(r"\n {0,3}>[ \t]?", "\n", text)
    return re.sub(r"[ \t]*\n[ \t]*", " ", text)


def _spans(text: str, bold: bool = False, italic: bool = False, leads: str = "") -> list[dict]:
    """The words to show, with bold, italic, code and where a link leads. A link shows its words."""
    out: list[dict] = []

    def put(t: str, b: bool, i: bool, c: bool = False, h: str = leads) -> None:
        if not t:
            return
        flags = {k: True for k, on in (("b", b), ("i", i), ("c", c)) if on} | ({"h": h} if h else {})
        if out and {k: v for k, v in out[-1].items() if k != "t"} == flags:
            out[-1]["t"] += t
        else:
            out.append({"t": t, **flags})

    at = 0
    pattern = re.compile(
        rf"(?P<esc>\\[\\`*_{{}}\[\]()#+\-.!|>~])|(?P<code>{_CODE.pattern.replace(chr(92) + '1', '(?P=tick)').replace('(`+)', '(?P<tick>`+)', 1)})"
        rf"|(?P<link>{_LINK.pattern})|(?P<bare>{_BARE})|(?P<bold>\*\*(?=\S)(?P<bt>.+?)(?<=\S)\*\*|__(?=\S)(?P<bu>.+?)(?<=\S)__)"
        rf"|(?P<ital>(?<!\w)\*(?=\S)(?P<it>[^*]+?)(?<=\S)\*(?!\w)|(?<!\w)_(?=\S)(?P<iu>[^_]+?)(?<=\S)_(?!\w))", re.S)
    for m in pattern.finditer(text):
        put(text[at:m.start()], bold, italic)
        at = m.end()
        if m.group("esc"):
            put(m.group("esc")[1:], bold, italic)
        elif m.group("code"):
            put(_CODE.fullmatch(m.group("code")).group(2).strip(), bold, italic, True)
        elif m.group("link"):
            words = _LINK.fullmatch(m.group("link")).group(1)
            url = m.group("link")[m.group("link").index(words) + len(words) + 2:-1].split(' "')[0].strip()
            for s in _spans(words, bold, italic, "" if m.group("link").startswith("!") else _leads(url)):
                put(s["t"], bool(s.get("b")), bool(s.get("i")), bool(s.get("c")), s.get("h", ""))
        elif m.group("bare"):
            here = m.group("bare").startswith("graph:")       # a number says nothing to a reader
            put("another note" if here else m.group("bare"), bold, italic, False, leads or _leads(m.group("bare")))
        elif m.group("bold"):
            for s in _spans(m.group("bt") or m.group("bu"), True, italic, leads):
                put(s["t"], True, bool(s.get("i")), bool(s.get("c")), s.get("h", ""))
        else:
            for s in _spans(m.group("it") or m.group("iu"), bold, True, leads):
                put(s["t"], bool(s.get("b")), True, bool(s.get("c")), s.get("h", ""))
    put(text[at:], bold, italic)
    return out
