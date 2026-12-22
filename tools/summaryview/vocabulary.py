"""The summary kit's closed vocabulary: parse, sanitize, lint, patch, serialize.

Generated summary pages may use ONLY the elements declared here. That is what
keeps the pages on one design language (the model composes kit elements; it
never writes classes, styles or scripts), what keeps a small specialized model
feasible later, and what makes every output checkable.

Everything a renderer returns goes through :func:`sanitize` before it is stored
or shown. Sanitizing is an allow-list rebuild of the tree, not a filter over the
original text: an element or attribute that is not declared is dropped, and the
drop is reported as a lint violation. Dangerous containers (script, style,
iframe, svg, ...) are dropped together with their content; any other undeclared
element is unwrapped so its text survives.

The vocabulary names follow the App Frame block kinds (graph://2ba76c6c-0df) so
the two can converge.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from html import escape
from html.parser import HTMLParser
from typing import Iterable

# --------------------------------------------------------------------------
# The vocabulary

TONES = ("info", "good", "warn", "crit", "neutral")
STATES = ("working", "waiting", "blocked", "done", "idle")
ITEM_STATES = ("done", "active", "next", "blocked", "info")
REF_KINDS = ("session", "bead", "note", "design", "commit", "file", "url")

TEXT = "text"      # free text attribute, bounded
FLAG = "flag"      # boolean attribute; value ignored
PERCENT = "percent"  # integer 0..100

#: tag -> (attributes, id required, allowed parents or None for any)
ELEMENTS: dict[str, tuple[dict[str, object], bool, tuple[str, ...] | None]] = {
    "k-page": ({}, False, ()),
    "k-header": ({}, True, ("k-page",)),
    "k-title": ({}, False, None),
    "k-sub": ({}, False, None),
    "k-status": ({"state": STATES}, False, None),
    "k-section": ({"title": TEXT, "collapsed": FLAG}, True, ("k-page", "k-tab", "k-grid", "k-view")),
    "k-grid": ({}, True, None),
    "k-card": ({"tone": TONES}, True, None),
    "k-alert": ({"tone": TONES}, True, None),
    "k-question": ({"blocking": FLAG}, True, None),
    "k-ask": ({}, False, ("k-question",)),
    "k-why": ({}, False, ("k-question",)),
    "k-option": ({"value": TEXT}, False, ("k-question",)),
    "k-list": ({}, True, None),
    "k-item": ({"state": ITEM_STATES}, True, ("k-list",)),
    "k-detail": ({}, False, ("k-item", "k-card", "k-event")),
    "k-progress": ({"value": PERCENT, "label": TEXT}, True, None),
    "k-timeline": ({}, True, None),
    "k-event": ({"at": TEXT}, False, ("k-timeline",)),
    "k-facts": ({}, True, None),
    "k-fact": ({"label": TEXT}, False, ("k-facts",)),
    "k-table": ({}, True, None),
    "k-tabs": ({}, True, None),
    "k-tab": ({"label": TEXT}, False, ("k-tabs",)),
    "k-ref": ({"kind": REF_KINDS, "ref": TEXT}, False, None),
    "k-chip": ({"tone": TONES}, False, None),
    "k-code": ({}, False, None),
    # Top toggle between views (SV-01…03), swipeable card stack (SV-11),
    # progress ladder.
    "k-toggle": ({}, True, ("k-page",)),
    "k-view": ({"label": TEXT}, False, ("k-toggle",)),
    "k-stack": ({"title": TEXT}, True, None),
    "k-ladder": ({}, True, None),
    "k-step": ({"state": ("done", "active", "next")}, False, ("k-ladder",)),
    # Plain inline/structural HTML the kit styles. No attributes at all.
    "p": ({}, False, None),
    "b": ({}, False, None),
    "strong": ({}, False, None),
    "i": ({}, False, None),
    "em": ({}, False, None),
    "code": ({}, False, None),
    "small": ({}, False, None),
    "span": ({}, False, None),
    "br": ({}, False, None),
    "ul": ({}, False, None),
    "ol": ({}, False, None),
    "li": ({}, False, ("ul", "ol")),
    "table": ({}, False, ("k-table",)),
    "thead": ({}, False, ("table",)),
    "tbody": ({}, False, ("table",)),
    "tr": ({}, False, ("table", "thead", "tbody")),
    "th": ({}, False, ("tr",)),
    "td": ({}, False, ("tr",)),
}

VOID = frozenset({"br"})
#: HTML void elements: never hold children when parsing, whatever the input says.
PARSE_VOID = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
                        "meta", "param", "source", "track", "wbr"})

#: Dropped together with everything inside them.
DROP_WITH_CONTENT = frozenset({
    "script", "style", "iframe", "frame", "frameset", "object", "embed",
    "applet", "template", "svg", "math", "noscript", "noembed", "title",
    "head", "link", "meta", "base", "form", "input", "textarea", "select",
    "button", "audio", "video", "source", "track", "canvas", "img", "picture",
    "portal", "xmp", "plaintext", "k-op", "k-ops",
})

ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
MAX_TEXT_ATTR = 200
MAX_DEPTH = 24
MAX_ELEMENTS = 1500


def vocabulary_fingerprint() -> str:
    """Stable hash of the declared vocabulary (part of the kit version)."""
    h = hashlib.sha256()
    for tag in sorted(ELEMENTS):
        attrs, needs_id, parents = ELEMENTS[tag]
        h.update(repr((tag, sorted((k, repr(v)) for k, v in attrs.items()),
                       needs_id, parents)).encode())
    return h.hexdigest()


# --------------------------------------------------------------------------
# A minimal tree

@dataclass
class Node:
    tag: str | None                      # None = text node
    attrs: dict[str, str] = field(default_factory=dict)
    children: list["Node"] = field(default_factory=list)
    text: str = ""
    parent: "Node | None" = field(default=None, repr=False)

    def append(self, child: "Node") -> None:
        child.parent = self
        self.children.append(child)

    def iter(self) -> Iterable["Node"]:
        yield self
        for c in self.children:
            yield from c.iter()


class _TreeBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("#root")
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = Node(tag.lower(), {k.lower(): (v if v is not None else "") for k, v in attrs})
        self.stack[-1].append(node)
        if node.tag not in PARSE_VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        node = Node(tag.lower(), {k.lower(): (v if v is not None else "") for k, v in attrs})
        self.stack[-1].append(node)

    def handle_endtag(self, tag):
        tag = tag.lower()
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return
        # stray end tag: ignored

    def handle_data(self, data):
        if data:
            self.stack[-1].append(Node(None, text=data))


def parse(html: str) -> Node:
    """Parse an HTML fragment into a tree (never raises on bad markup)."""
    b = _TreeBuilder()
    b.feed(html or "")
    b.close()
    return b.root


def serialize(node: Node) -> str:
    out: list[str] = []
    _ser(node, out)
    return "".join(out)


def _ser(node: Node, out: list[str]) -> None:
    if node.tag is None:
        out.append(escape(node.text, quote=False))
        return
    if node.tag == "#root":
        for c in node.children:
            _ser(c, out)
        return
    attrs = "".join(
        f' {k}' if v == "" and ELEMENTS.get(node.tag, ({},))[0].get(k) == FLAG
        else f' {k}="{escape(v, quote=True)}"'
        for k, v in node.attrs.items())
    out.append(f"<{node.tag}{attrs}>")
    if node.tag in VOID:
        return
    for c in node.children:
        _ser(c, out)
    out.append(f"</{node.tag}>")


# --------------------------------------------------------------------------
# Sanitize + lint

@dataclass
class Lint:
    violations: list[str] = field(default_factory=list)
    dropped: int = 0

    def add(self, msg: str) -> None:
        if len(self.violations) < 50:
            self.violations.append(msg)
        self.dropped += 1

    @property
    def ok(self) -> bool:
        return not self.violations

    def as_dict(self) -> dict:
        return {"ok": self.ok, "violations": list(self.violations), "count": self.dropped}


def _clean_attrs(node: Node, lint: Lint) -> dict[str, str]:
    spec, needs_id, _ = ELEMENTS[node.tag]
    out: dict[str, str] = {}
    for k, v in node.attrs.items():
        if k == "id" and (needs_id or node.tag.startswith("k-")):
            if ID_RE.match(v):
                out["id"] = v
            else:
                lint.add(f"<{node.tag}> bad id {v[:40]!r}")
            continue
        kind = spec.get(k)
        if kind is None:
            lint.add(f"<{node.tag}> attribute {k!r} not in vocabulary")
            continue
        if kind == FLAG:
            out[k] = ""
        elif kind == TEXT:
            out[k] = v[:MAX_TEXT_ATTR]
            if len(v) > MAX_TEXT_ATTR:
                lint.add(f"<{node.tag} {k}> longer than {MAX_TEXT_ATTR}")
        elif kind == PERCENT:
            try:
                n = int(float(v))
            except ValueError:
                lint.add(f"<{node.tag} {k}> not a number")
                continue
            out[k] = str(max(0, min(100, n)))
        elif isinstance(kind, tuple):
            if v in kind:
                out[k] = v
            else:
                lint.add(f"<{node.tag} {k}={v[:20]!r}> not one of {'|'.join(kind)}")
    if needs_id and "id" not in out:
        lint.add(f"<{node.tag}> missing id")
    return out


def _clean_children(src: Node, dst: Node, lint: Lint, depth: int, counter: list[int]) -> None:
    for child in src.children:
        if child.tag is None:
            dst.append(Node(None, text=child.text))
            continue
        tag = child.tag
        if tag in DROP_WITH_CONTENT:
            lint.add(f"<{tag}> is not allowed (dropped with content)")
            continue
        if tag not in ELEMENTS:
            lint.add(f"<{tag}> not in vocabulary (unwrapped)")
            _clean_children(child, dst, lint, depth, counter)
            continue
        if depth >= MAX_DEPTH or counter[0] >= MAX_ELEMENTS:
            lint.add("page too deep or too large (truncated)")
            return
        counter[0] += 1
        parents = ELEMENTS[tag][2]
        parent_tag = dst.tag if dst.tag != "#root" else None
        if parents is not None:
            if parents == () and parent_tag is not None:
                lint.add(f"<{tag}> must be the root")
            elif parents and parent_tag not in parents:
                lint.add(f"<{tag}> inside <{parent_tag or 'root'}>; expected {'|'.join(parents)}")
        node = Node(tag, _clean_attrs(child, lint))
        dst.append(node)
        _clean_children(child, node, lint, depth + 1, counter)


def sanitize_tree(tree: Node, lint: Lint | None = None) -> tuple[Node, Lint]:
    lint = lint or Lint()
    out = Node("#root")
    _clean_children(tree, out, lint, 0, [0])
    # Duplicate ids break deltas: keep the first, strip the rest.
    seen: set[str] = set()
    for n in out.iter():
        i = n.attrs.get("id") if n.tag else None
        if i:
            if i in seen:
                lint.add(f"duplicate id {i!r}")
                del n.attrs["id"]
            seen.add(i)
    return out, lint


def sanitize(html: str) -> tuple[str, Lint]:
    """Allow-list rebuild of *html*. Returns (safe html, lint)."""
    tree, lint = sanitize_tree(parse(html))
    pages = [c for c in tree.children if c.tag == "k-page"]
    stray = [c for c in tree.children if c.tag not in (None, "k-page")
             or (c.tag is None and c.text.strip())]
    if len(pages) != 1:
        lint.add(f"expected exactly one <k-page>, found {len(pages)}")
    elif stray:
        lint.add("content outside <k-page>")
    return serialize(tree), lint


# --------------------------------------------------------------------------
# Delta operations

OPS = ("replace", "remove", "insert-after", "insert-before", "append", "prepend")


@dataclass
class OpResult:
    applied: int = 0
    failed: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"applied": self.applied, "failed": list(self.failed)}


def _index(root: Node) -> dict[str, Node]:
    return {n.attrs["id"]: n for n in root.iter() if n.tag and n.attrs.get("id")}


def parse_ops(text: str) -> list[tuple[str, str, list[Node]]]:
    """Extract ``<k-op do=… target=…>…</k-op>`` operations from a model reply."""
    raw = parse(text)
    ops: list[tuple[str, str, list[Node]]] = []
    for n in raw.iter():
        if n.tag == "k-op":
            ops.append((n.attrs.get("do", ""), n.attrs.get("target", ""), list(n.children)))
    return ops


def apply_ops(base_html: str, ops: list[tuple[str, str, list[Node]]]) -> tuple[str, OpResult]:
    """Apply delta operations to *base_html*, addressing elements by id.

    The content of each op is inserted as parsed; the result is sanitized by
    the caller like any other page. An op whose target does not exist fails
    and is reported, which the pipeline treats as drift.
    """
    root = parse(base_html)
    res = OpResult()
    for do, target, content in ops:
        idx = _index(root)
        node = idx.get(target)
        if do not in OPS:
            res.failed.append(f"unknown op {do!r}")
            continue
        if node is None or node.parent is None:
            res.failed.append(f"{do}: no element with id {target!r}")
            continue
        fresh = [_clone(c) for c in content if c.tag is not None or c.text.strip()]
        parent = node.parent
        pos = parent.children.index(node)
        if do == "remove":
            parent.children.pop(pos)
        elif do == "replace":
            parent.children[pos:pos + 1] = fresh
            for c in fresh:
                c.parent = parent
        elif do in ("insert-after", "insert-before"):
            at = pos + 1 if do == "insert-after" else pos
            parent.children[at:at] = fresh
            for c in fresh:
                c.parent = parent
        elif do == "append":
            for c in fresh:
                node.append(c)
        elif do == "prepend":
            node.children[0:0] = fresh
            for c in fresh:
                c.parent = node
        res.applied += 1
    return serialize(root), res


def _clone(n: Node) -> Node:
    c = Node(n.tag, dict(n.attrs), text=n.text)
    for ch in n.children:
        c.append(_clone(ch))
    return c


def element_ids(html: str) -> list[str]:
    return [n.attrs["id"] for n in parse(html).iter() if n.tag and n.attrs.get("id")]
