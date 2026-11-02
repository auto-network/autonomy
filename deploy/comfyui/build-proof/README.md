# MOSS-Image proof image (ComfyUI v0.42.1)

This is the exact recipe for `autonomy-moss-comfyui:v0421-proof` (image id `sha256:d2f55b81fc10eebabf5fdb86f58f7720ac43900ddc21ef9e6a2b7713abe19a90`),
built and proven on Home on 2026-11-02 by host-1101-205519. It replaces the earlier v0.43.0 recipe. The operator's rule against
brand-new releases ruled v0.43.0 out: it was 6 days old, and nothing proven required it.

## Build context

One flat directory containing:

- `ComfyUI-v0.42.1.tar.gz`: `https://codeload.github.com/Comfy-Org/ComfyUI/tar.gz/63be2f9b82ad0dac88a7ceaa28a9cf3154125a18`.
  The Dockerfile checks its sha256 (`0c0100cb1cb1b3dd07122bf882bd89bee08aa5d3ed3de1e8bfda243e98ad23dd`) before extracting.
- `requirements.lock` and `security-overlay.lock`, from `deploy/comfyui/`. Every wheel comes from PyPI. No local wheel directory is needed.

## How the locks were produced

- `requirements.lock` (58 packages): ComfyUI's `requirements.txt` at 63be2f9b, without torch, torchvision and torchaudio (the base image's copies are kept),
  and without PyOpenGL and comfy-angle (used only by the GLSL shader node). It was resolved inside the pinned base with every base-image package frozen
  as a constraint, binary wheels only, and `--uploaded-prior-to 2026-10-19T00:00:00Z` applied to **every** package, ComfyUI's exact pins included.
  All 58 hashes were checked against PyPI's published sha256 for the exact file. The youngest package is comfy-kitchen 0.2.39, uploaded 2026-10-18 (14 days).
- `security-overlay.lock` (unchanged): pillow 13.0.0, certifi 2026.10.18, filelock 4.2.1 and dnspython 2.9.0. Each is a fixed release of a base-image
  package that grype flagged Critical or High, and each is also older than the cutoff. uv is uninstalled.
- The base image's uid 1000 is asserted to be `ubuntu`, renamed to `autonomy`, and checked again after the rename. The build fails if the base ever changes it.

## Evidence (in `../evidence/`)

- grype v0.120.1 (database 2026-11-01): 0 Critical and 1 High. The High is CVE-2026-107696 in the FFmpeg 9.0.2 bundled inside the `av` 19.0.1 wheel,
  with no fix available. It is unreachable with `--network none` and no media input.
- Smoke test: `--cpu --quick-test-for-ci` under `--network none --read-only --cap-drop ALL --security-opt no-new-privileges`. It exits 0, and the only `IMPORT FAILED` is `nodes_glsl.py`.
- GPU proof on the RTX 5080, under the same containment, with the workflows in `../workflows/`, 1024×1024, seed 20261102:
  - The int8 convrot weights load (comfy-kitchen 0.2.39, DynamicVRAM off).
  - 0 "lora key not loaded" lines.
  - LoRA run 53.7 s (cold) and control run 9.9 s.
  - Peak GPU memory use 10,507 MiB in total, including about 2.5 GB used by the Windows host.
  - The LoRA output differs from the same-seed control by a mean of 34.7/25.4/15.9 per channel.
