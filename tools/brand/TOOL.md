# Brand book

Autonomy has one icon: a white A with a flat top on a dark navy tile. This folder makes every form of it. Use a form from the table. Never draw, recolor or decorate the A.

```bash
python3 -m tools.brand.build           # write every form and page again
python3 -m tools.brand.build --check   # name what differs from the drawing
```

The drawing is `LETTER` in `build.py`. `tests/test_brand.py` fails when a page has an A of its own.

## Which form belongs where

| Place | Form |
|---|---|
| Page of the dashboard | `{% include "partials/autonomy-mark.html" %}` |
| Script that draws a page | `window.AUTONOMY_MARK` from `static/js/lib/autonomy-mark.js` |
| Tile in a page, on any surface | `{% include "partials/autonomy-icon.html" %}` |
| Page that can load no file | `<!--brand:letter--><!--/brand-->` or `<!--brand:icon--><!--/brand-->`, named in `STAMPED`; `build.py` fills it |
| Browser tab | `static/brand/favicon.svg`, and `favicon-96.png` for browsers without SVG |
| iPhone and iPad home screen | `static/brand/apple-touch-icon.png` |
| Android, web app | `static/brand/app-192.png`, `app-512.png` |
| Status bar symbol of a notification | `static/brand/notification-badge.png` |
| Windows, Mac | `static/brand/windows.ico`, `mac.icns` |
| Slides, documents, profile pictures | `static/brand/icon.svg` or `app-512.png` |
| One color | `static/brand/letter-white.svg`, `letter-navy.svg` |

`static/icon.svg`, `icon-192.png` and `icon-512.png` hold the same icon. Installed phones and the stored records of organizations name these addresses.

## On light and on dark

- **On light:** the white A on the navy tile.
- **On dark:** the white A alone. The navy tile disappears on our dark surfaces.
- **In a browser tab:** the A alone, navy on light and white on dark. Safari is reported to put a light plate behind dark icons on a dark bar, and it always takes the light form ([WebKit bug 309949](https://bugs.webkit.org/show_bug.cgi?id=309949)). Around a tile the plate would show as a border.

The mark in a page is white or the color of the text. A light surface sets `--mark-tile: #111827; --mark-letter: #fff` and gets the tile.

Put the mark into the page itself, not into an `<img>`. A picture that can't be loaded is replaced by the browser's gray frame, and round corners cut that frame into four loose lines.

## Space and size

- **Free space:** a quarter of the icon's width on every side.
- **Smallest size:** 16 pixels. Up to 32 pixels use the forms with the larger letter; the partials have it.
- **Corners:** 22.4 % of the width. iPhone and Android round the corners themselves and get a square picture.

## Wrong uses

- Another A: pointed, thin, typed in a font.
- Another color, a gradient, a gloss, a shadow or an outline.
- The icon turned, stretched or cut.
- The navy tile on a dark surface.
- The A of the icon as the first letter of the name.

## Name

"Autonomy", with a capital A, in Hanken Grotesk 600. It stands to the right of the icon, at 0.7 of the icon's height. In a headline the name is set in Newsreader like the words around it. "auto.network" is the address of the network and is written in lower case.

## Colors

| Use | Light | Dark |
|---|---|---|
| Icon tile | `#111827` | no tile |
| Page | `#F6F1E8` | `#17152B` in the setup, `#0E0F11` on the front page |
| Text | `#1B1830` | `#F4EFE6` |
| Second text | `#4A4560` | `#CFC9DC` |
| Button | `#4D44DB` | `#5B52F0` |
| Accent | `#6C63FF` | `#8C85FF` |

Violet is for buttons and accents. The icon is never violet. The values are used in `static/css/onboarding.css` and `plugins/summary/page/summary-view.html`.

## Typefaces

- **Newsreader** for headlines, weight 400 to 500.
- **Hanken Grotesk** for all other text.

Both files are in `plugins/summary/page/fonts/`, under the SIL Open Font License.
