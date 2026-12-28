"""One icon: everything that shows Autonomy's letter comes from tools/brand."""
from __future__ import annotations

import io
import re
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from tools.brand import build

REPO = build.REPO
HOW = "Draw no A: use a form from tools/brand/TOOL.md, or run `python3 -m tools.brand.build`."


def _pages() -> list[Path]:
    kinds = ("*.html", "*.js", "*.mjs", "*.cjs", "*.py", "*.css", "*.svg", "*.j2", "*.json", "*.sh")
    listed = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "--", *kinds],
                            cwd=REPO, capture_output=True, text=True, check=True).stdout.split("\n")
    out = [REPO / p for p in listed if p and not p.startswith("tools/brand/")
           and "/vendor/" not in p and "/tests/" not in p and not p.endswith(".min.js")]
    return [p for p in out if p.is_file()]


def _without_the_official_ones(path: Path, text: str) -> str:
    """The text of a page less what build.py wrote into it."""
    return build._SLOT.sub("", text) if path in build.STAMPED else text


_NAMED = re.compile(r"</svg>(?:\s|&nbsp;|<[^>]{0,80}>|['\"+]|\\n){0,8}autonomy\b", re.I)
_LEGS = re.compile(r"M ?(-?[\d.]+)[ ,](-?[\d.]+) ?L ?(-?[\d.]+)[ ,](-?[\d.]+) ?L? ?(-?[\d.]+)[ ,](-?[\d.]+)(?![\d., ]*[LlZz])")
_BAR = re.compile(r"M ?(-?[\d.]+)[ ,](-?[\d.]+) ?H ?(-?[\d.]+)")


def drawn_letters(text: str) -> list[str]:
    """Places in a page where somebody drew the A again."""
    found = []
    if re.search(r"229\.05|139\.44", text):
        found.append("the official outline, copied")
    for svg in re.finditer(r"<svg\b.{0,900}?</svg>", text, re.S):
        body = svg[0]
        for leg in _LEGS.finditer(body):
            x1, y1, x2, y2, x3, y3 = map(float, leg.groups())
            # Up to a point in the middle, down again to the same height, much
            # higher than an arrow head is, and a bar between the legs.
            tall = abs(y1 - y3) < .02 * abs(y1 - y2) and y1 - y2 > .9 * (x3 - x1) > 0
            if tall and x1 < x2 < x3 and any(
                    x1 < float(b[1]) < float(b[3]) < x3 and y2 < float(b[2]) < y1 for b in _BAR.finditer(body)):
                found.append("an A of strokes: " + leg[0])
    found += ["a picture drawn in the page beside the name: " + m[0][:60] for m in _NAMED.finditer(text)]
    return found


def test_every_file_is_what_the_drawing_gives():
    wrong = [str(p.relative_to(REPO)) for p, data in build.files().items() if not build.same(p, data)]
    assert not wrong, f"{HOW} Differs: {wrong}"


@pytest.mark.parametrize("path", build.STAMPED, ids=lambda p: p.name)
def test_a_page_that_loads_no_file_carries_the_official_mark(path):
    text = path.read_text("utf-8")
    assert "<!--brand:tab-->" in text, "its tab has no icon"
    assert build.stamped(text) == text, HOW


def test_no_page_has_a_letter_of_its_own():
    ours = set(build.files())
    bad = []
    for path in _pages():
        if path in ours:
            continue
        text = path.read_text("utf-8", errors="replace")
        if "svg" in text or "229.05" in text:
            bad += [f"{path.relative_to(REPO)}: {what}" for what in
                    drawn_letters(_without_the_official_ones(path, text))]
    assert not bad, HOW + "\n  " + "\n  ".join(bad)


@pytest.mark.parametrize("copy", [
    '<svg viewBox="0 0 32 32"><path d="M6.5 28 L16 4.5 L25.5 28"/><path d="M10.6 20 H21.4"/></svg>',
    "<svg><polygon points='229.05,107.52 282.95,107.52'/></svg>",
    '<svg viewBox="0 0 24 24"><circle r="4"/></svg> <b>Autonomy</b>',
])
def test_a_copy_is_found(copy):
    assert drawn_letters(copy)


def test_an_arrow_and_a_house_are_no_letters():
    assert not drawn_letters('<svg><path d="M5 15 L12 8 L19 15"/></svg><svg><path d="M3 11 L12 3 L21 11 M5 10 H19"/></svg>')


def test_every_page_points_its_tab_at_the_folder():
    bad = []
    for path in (REPO / "tools/dashboard/templates").rglob("*.html"):
        for link in re.findall(r'<link rel="(?:icon|apple-touch-icon)"[^>]*href="([^"]+)"', path.read_text("utf-8")):
            if not link.startswith(("/static/brand/", "data:")):
                bad.append(f"{path.name}: {link}")
    assert not bad, HOW + f" {bad}"


def test_the_tab_icon_has_no_box():
    # A box behind the letter is what showed as a border in the tab.
    assert "<rect" not in build.FAVICON
    for name in ("favicon-32.png", "favicon-96.png", "notification-badge.png"):
        alpha = Image.open(build.FOLDER / name).convert("RGBA").getchannel("A")
        w, h = alpha.size
        rim = [alpha.getpixel(p) for i in range(w) for p in ((i, 0), (i, h - 1), (0, i), (w - 1, i))]
        assert max(rim) == 0, name


def test_the_phone_icon_is_opaque_to_its_edges():
    # iOS paints black under transparent corners and rounds them itself.
    for name in ("apple-touch-icon.png", "app-192.png", "app-512.png"):
        image = Image.open(build.FOLDER / name).convert("RGBA")
        assert image.getchannel("A").getextrema() == (255, 255), name


def test_the_windows_and_mac_files_open():
    for name, largest in (("windows.ico", 256), ("mac.icns", 1024)):
        image = Image.open(io.BytesIO((build.FOLDER / name).read_bytes()))
        assert max(image.size) == largest, name
