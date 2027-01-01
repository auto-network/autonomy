"""Placing one's photo in the profile sheet: a square that the photo always fills."""
import pytest

from tools.dashboard.tests.sessions.test_browser import ab_eval, ab_eval_until, ab_raw, h  # noqa: F401  (the server and the browser)
from tools.dashboard.tests.sessions.test_home import load


@pytest.mark.parametrize("photo", [(1200, 900), (900, 1600)], ids=["wide", "tall"])
@pytest.mark.parametrize("screen", [(390, 844), (1440, 900)], ids=["phone", "desktop"])
def test_the_photo_fills_the_square_at_every_zoom(h, screen, photo):  # noqa: F811
    ab_raw("set", "viewport", *map(str, screen))
    load("/sessions")
    ab_eval("""
        var root = Array.from(document.querySelectorAll('[x-data]')).find(function (e) { return e._x_dataStack && 'photoStage' in e._x_dataStack[0]; });
        window.__sheet = Alpine.$data(root);
        window.__sheet.openProfile();
        var c = document.createElement('canvas'); c.width = %d; c.height = %d; c.getContext('2d').fillRect(0, 0, c.width, c.height);
        var d = window.__sheet;
        d.pendingPhoto = c.toDataURL('image/png'); d.pendW = c.width; d.pendH = c.height;
        d.zoom = 1; d._zoomScale = d._scale; d.offsetX = (256 - d.pendW * d._scale) / 2; d.offsetY = (256 - d.pendH * d._scale) / 2;
        d.photoStage = 'cropping';
        return true;
    """ % photo)
    measure = """
        var box = document.querySelector('.crop-vp'), img = box && box.querySelector('.crop-img');
        if (!img || !img.offsetWidth) return null;
        var b = box.getBoundingClientRect(), i = img.getBoundingClientRect(), l = b.left + box.clientLeft, t = b.top + box.clientTop;
        return {wide: box.clientWidth, high: box.clientHeight,
                filled: i.left <= l + 1 && i.top <= t + 1 && i.right >= l + box.clientWidth - 1 && i.bottom >= t + box.clientHeight - 1};
    """
    try:
        for zoom in (1, 1.3, 3, 1):
            ab_eval("var d = window.__sheet; d.zoom = %s; d.onZoom(); return true;" % zoom)
            seen = ab_eval_until(measure, lambda r: r is not None and r["filled"])
            assert seen == {"wide": 256, "high": 256, "filled": True}, (zoom, seen)
    finally:
        ab_eval("window.__sheet.photoStage = 'none'; window.__sheet.closeProfile(); return true;")
        ab_raw("set", "viewport", "1440", "900")
