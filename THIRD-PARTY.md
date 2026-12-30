# Parts made by others

Autonomy's own code is under the MIT licence ([`LICENSE`](LICENSE)). These parts
keep their own licences. Whoever passes Autonomy on keeps their notices.

## In this repository

| Part | Where | Licence |
|---|---|---|
| marked, xterm.js and its addons, Alpine.js, html2canvas, Tailwind CSS (browser build), hpke, jsQR, qrcode-generator, jsPDF | `tools/dashboard/static/vendor/` | MIT |
| highlight.js | `tools/dashboard/static/vendor/highlightjs/` | BSD-3-Clause |
| DOMPurify | `tools/dashboard/static/vendor/` | Apache-2.0 or MPL-2.0 |
| noVNC, with pako | `tools/dashboard/static/vendor/novnc-1.5.0/` | MPL-2.0; pako MIT |
| OpenPGP.js | `tools/dashboard/static/vendor/` | LGPL-3.0; its source: <https://github.com/openpgpjs/openpgpjs/tree/v6.3.1> |
| Newsreader, Hanken Grotesk, Bricolage Grotesque (typefaces) | `tools/dashboard/plugins/summary/page/fonts/` | SIL Open Font License 1.1 |
| Kernel configuration of Firecracker's tests, and one made from it | `tools/fleet/firecracker/kernel/*.config` | Firecracker: Apache-2.0 |
| Pictures of the task cards, all but `trip.jpg` | `tools/dashboard/plugins/summary/page/pictures/` | Made with FLUX, a model by Black Forest Labs. Not under the MIT License: they may be passed on with Autonomy, but not used to train AI models, and the data about their origin stays in the files |
| Photo of Lisbon on a task card | `tools/dashboard/plugins/summary/page/pictures/trip.jpg` | A photo by Jan Helebrant, cropped, its colors changed to evening light. CC0 1.0, public domain: https://commons.wikimedia.org/wiki/File:2019-05-16_12-57-16_PT_Lisbon_JHe_K70_(54146753871).jpg |
| Marks of Claude, OpenAI and Grok | `tools/dashboard/static/img/providers/` | Their owners' marks, shown to name the assistant in use |
| Marks of organizations | `tools/dashboard/static/orgs/` | Their owners' marks, shown to name the organization |

Each licence text lies next to its part. Versions, origins and checksums of the
browser parts: `tools/dashboard/static/vendor/VENDOR.md`.

## In the published images

The dashboard image is Debian with CPython, the Python packages in
`deploy/requirements.txt` and what they need, and these programs: Docker's
command line and Compose, GitHub's `gh`, Dolt, uv (all Apache-2.0, `gh` MIT;
uv Apache-2.0 or MIT), beads and Tailwind CSS (MIT), desync (BSD-3-Clause). The
gateway image is Caddy (Apache-2.0) on Alpine Linux. Debian and Alpine keep
each package's licence in `/usr/share/doc` and `/usr/share/licenses`; Python
packages in their `.dist-info`.

## Downloaded by your machine, not passed on by us

The images your assistants run in are built on your machine and fetch, each
from its maker: Claude Code (Anthropic's terms), Google Chrome (Google's
terms), Codex and Grok (Apache-2.0), Ubuntu, Node.js and their packages. The
optional services for speech and pictures fetch their programs and models the
same way (`deploy/VOICE.md`, `deploy/COMFYUI.md`).
