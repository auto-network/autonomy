"""Autonomy's icon: its one drawing, and every file and page that carries it.

    python3 -m tools.brand.build           # write everything again
    python3 -m tools.brand.build --check   # say what differs; writes nothing

The drawing is LETTER below. Nothing else in the repository draws it. TOOL.md
beside this file is the brand book: which form belongs where, colors,
typefaces, wrong uses.
"""
from __future__ import annotations

import io
import re
import sys
from pathlib import Path
from urllib.parse import quote

from PIL import Image, ImageDraw

REPO = Path(__file__).resolve().parents[2]
STATIC = REPO / "tools/dashboard/static"
FOLDER = STATIC / "brand"

NAVY = "#111827"
WHITE = "#ffffff"
SIZE = 512                       # the tile the drawing is made on
RADIUS = 0.224                   # corner of a tile we round ourselves

# One outline with real openings. Shapes laid over each other in the tile's
# color would leave a thin line where two of them end on the same edge.
OUTER = [(229.05, 107.52), (282.95, 107.52), (386.81, 404.48), (342.34, 404.48),
         (310.17, 305.74), (201.83, 305.74), (169.66, 404.48), (125.19, 404.48)]
COUNTER = [(256.0, 139.44), (298.66, 270.4), (213.34, 270.4)]

# What of the tile is shown: all of it, more letter for small sizes, letter alone.
FULL = (0, 0, 512)
SMALL = (58, 58, 396)
ALONE = (96, 96, 320)


def _outline(points) -> str:
    return "M" + "L".join(f"{x:g} {y:g}" for x, y in points) + "Z"


LETTER = _outline(OUTER) + _outline(COUNTER)


def _box(view) -> str:
    return f"{view[0]} {view[1]} {view[2]} {view[2]}"


def _path(fill: str) -> str:
    return f'<path fill="{fill}" fill-rule="evenodd" d="{LETTER}"/>'


def _svg(view, body: str) -> str:
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{_box(view)}">{body}</svg>\n'


def _tile(view, rounded: bool) -> str:
    x, y, side = view
    corner = f' rx="{side * RADIUS:g}"' if rounded else ""
    return f'<rect x="{x}" y="{y}" width="{side}" height="{side}"{corner} fill="{NAVY}"/>'


#: For the page itself. The letter in the color of the text around it, without a
#: tile; a light surface sets --mark-tile and --mark-letter and gets the tile.
INLINE = (f'<svg viewBox="{_box(SMALL)}" aria-hidden="true">'
          + _tile(SMALL, True).replace(NAVY, "var(--mark-tile,none)")
          + _path("var(--mark-letter,currentColor)") + "</svg>")
#: For the page itself: the letter on its tile, whatever the surface.
INLINE_TILE = f'<svg viewBox="{_box(SMALL)}" aria-hidden="true">{_tile(SMALL, True)}{_path("#fff")}</svg>'

#: The browser tab: the letter alone, never on a tile. Safari puts a light plate
#: behind a dark icon when its bar is dark, and always takes the light form
#: (webkit.org/b/309949): around a dark tile that plate shows as a border.
FAVICON = _svg(ALONE, "<style>@media(prefers-color-scheme:dark){path{fill:#fff}}</style>" + _path(NAVY))


def picture(px: int, view=FULL, *, tile: str = "square", inset: float = 0.0,
            alone: str = WHITE) -> Image.Image:
    """The icon as pixels. tile: square, round or none (then the letter has the
    color *alone*); inset: free edge."""
    k = 8 if px < 400 else 4
    big = px * k
    edge = big * inset
    scale = (big - 2 * edge) / view[2]
    at = lambda points: [(edge + (x - view[0]) * scale, edge + (y - view[1]) * scale) for x, y in points]
    letter = Image.new("L", (big, big), 0)
    pen = ImageDraw.Draw(letter)
    pen.polygon(at(OUTER), fill=255)
    pen.polygon(at(COUNTER), fill=0)
    ground = Image.new("L", (big, big), 0)
    if tile != "none":
        span = [edge, edge, big - edge - 1, big - edge - 1]
        ImageDraw.Draw(ground).rounded_rectangle(
            span, radius=(big - 2 * edge) * RADIUS if tile == "round" else 0, fill=255)
    letter, ground = (m.resize((px, px), Image.Resampling.BOX) for m in (letter, ground))
    navy, white = Image.new("RGB", (px, px), NAVY), Image.new("RGB", (px, px), WHITE)
    if tile == "none":
        only = Image.new("RGB", (px, px), alone)
        only.putalpha(letter)
        return only
    out = Image.composite(white, navy, letter)
    if tile == "round" or inset:
        out.putalpha(ground)
    return out


def _png(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, "PNG", optimize=True)
    return out.getvalue()


def _many(kind: str, images: list[Image.Image]) -> bytes:
    out = io.BytesIO()
    extra = {"sizes": [i.size for i in images]} if kind == "ICO" else {}
    images[-1].save(out, kind, append_images=images[:-1], **extra)
    return out.getvalue()


def files() -> dict[Path, bytes]:
    """Every generated file and its contents."""
    app192, app512 = _png(picture(192)), _png(picture(512))
    icon = _svg(FULL, _tile(FULL, False) + _path("#fff")).encode()
    script = ("// Written by tools/brand/build.py. Autonomy's letter, for scripts that draw a page.\n"
              f"window.AUTONOMY_MARK = '{INLINE}';\n").encode()
    windows = [picture(s, SMALL if s < 64 else FULL, tile="round") for s in (16, 32, 48, 256)]
    mac = [picture(s, tile="round", inset=0.098) for s in (128, 256, 512, 1024)]
    return {
        FOLDER / "icon.svg": icon,
        FOLDER / "letter-white.svg": _svg(ALONE, _path("#fff")).encode(),
        FOLDER / "letter-navy.svg": _svg(ALONE, _path(NAVY)).encode(),
        FOLDER / "favicon.svg": FAVICON.encode(),
        FOLDER / "favicon-32.png": _png(picture(32, ALONE, tile="none", alone=NAVY)),
        FOLDER / "favicon-96.png": _png(picture(96, ALONE, tile="none", alone=NAVY)),
        FOLDER / "apple-touch-icon.png": _png(picture(180)),
        FOLDER / "app-192.png": app192,
        FOLDER / "app-512.png": app512,
        FOLDER / "notification-badge.png": _png(picture(96, ALONE, tile="none")),
        FOLDER / "windows.ico": _many("ICO", windows),
        FOLDER / "mac.icns": _many("ICNS", mac),
        # Addresses that installed phones and organizations' stored records name.
        STATIC / "icon.svg": icon,
        STATIC / "icon-192.png": app192,
        STATIC / "icon-512.png": app512,
        STATIC / "js/lib/autonomy-mark.js": script,
        REPO / "tools/dashboard/templates/partials/autonomy-mark.html": INLINE.encode(),
        REPO / "tools/dashboard/templates/partials/autonomy-icon.html": INLINE_TILE.encode(),
    }


_TAB = '<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,' + quote(FAVICON.strip(), safe=" =:/,;()") + '">'
_REGISTRY = REPO / "tools/network/registry/bootloader"

#: Pages that can load no file: the mark is written into them, between
#: <!--brand:NAME--> and <!--/brand-->.
STAMPS = {"tab": _TAB, "letter": INLINE, "icon": INLINE_TILE}
STAMPED = [REPO / "tools/dashboard/templates/first-setup.html",
           _REGISTRY / "join.html", _REGISTRY / "landing.html", _REGISTRY / "bootloader.html"]
_SLOT = re.compile(r"(<!--brand:(\w+)-->).*?(<!--/brand-->)", re.S)


def stamped(text: str) -> str:
    return _SLOT.sub(lambda m: m[1] + STAMPS[m[2]] + m[3], text)


def same(path: Path, wanted: bytes) -> bool:
    """Pictures are compared by their pixels: another version of the image
    library may pack the same picture into other bytes."""
    if not path.is_file():
        return False
    held = path.read_bytes()
    if held == wanted or path.suffix not in {".png", ".ico", ".icns"}:
        return held == wanted
    a, b = Image.open(io.BytesIO(held)), Image.open(io.BytesIO(wanted))
    return a.size == b.size and a.convert("RGBA").tobytes() == b.convert("RGBA").tobytes()


def main(argv: list[str]) -> int:
    wrong = [p for p, data in files().items() if not same(p, data)]
    old = [p for p in STAMPED if stamped(p.read_text("utf-8")) != p.read_text("utf-8")]
    if "--check" not in argv:
        for path in wrong:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(files()[path])
        for path in old:
            path.write_text(stamped(path.read_text("utf-8")), "utf-8")
    for path in wrong + old:
        print(path.relative_to(REPO))
    return 1 if (wrong or old) and "--check" in argv else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
