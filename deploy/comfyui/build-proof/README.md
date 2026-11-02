# MOSS-Image proof image (ComfyUI v0.43.0)

This is the exact recipe for `autonomy-moss-comfyui:proof2` (image id `sha256:a75884282f8a58aef4e79608e568e49cd2fcafd5d8dc6f67315011abcd0e7942`),
built on Home on 2026-11-02 by host-1101-205519. It is a proof build, not yet a Compose service.

## Build context

The Dockerfile expects one flat directory containing:

- `ComfyUI-v0.43.0.tar.gz`: `https://codeload.github.com/Comfy-Org/ComfyUI/tar.gz/426f5eea52a7ece1dd599fff4cb6cd1f352ddd24`.
  The Dockerfile checks its sha256 (`96c0680f…`) before extracting.
- `requirements.lock` and `security-overlay.lock`, from `deploy/comfyui/`.
- `wheels-comfy/`: the packages that ComfyUI v0.43.0 pins exactly. They were served locally only so that the resolver's 14-day cooldown
  (`--uploaded-prior-to 2026-10-19T00:00:00Z`) could apply to everything else. Recreate the directory with
  `pip download --only-binary :all: -d wheels-comfy comfyui-frontend-package==1.57.4 comfyui-workflow-templates==0.11.97 comfyui-embedded-docs==0.5.15 comfy-aimdo==0.6.0 comfy-kitchen==0.2.40`.
  Every wheel installed from it must still match a hash in `requirements.lock`.

## How the locks were produced

- `requirements.lock`: ComfyUI's `requirements.txt` at 426f5eea, without torch, torchvision and torchaudio (the base image's copies are kept),
  and without PyOpenGL and comfy-angle (used only by the GLSL shader node). It was resolved inside the pinned base with every base-image package
  frozen as a constraint, binary wheels only, through `pip install --dry-run --report`. Each hash is PyPI's sha256 or the sha256 of the local wheel.
- `security-overlay.lock`: fixed releases of base-image packages that grype v0.120.1 (vulnerability database 2026-11-01) flagged Critical or High.
  - pillow 13.0.0: 5 Critical and about 20 High in 12.3.0.
  - certifi 2026.10.18: Critical, compromised emSign intermediate.
  - filelock 4.2.1: High.
  - dnspython 2.9.0: High.
  These are exempt from the cooldown because each is a security fix. uv 0.12.21 (Critical, the same emSign CA store) is uninstalled, because ComfyUI does not use it.

## Evidence (in `../evidence/`)

- After remediation, grype reports 0 Critical and 1 High. That High is CVE-2026-107696, an infinite loop in `ff_rtsp_connect`, in the FFmpeg 9.0.2
  libraries bundled inside the `av` 19.0.1 wheel (`av.libs/libavcodec-…`). No fixed release exists. ComfyUI core imports `av` at module scope
  (`comfy_api/latest/_ui.py`), so it stays. RTSP is unreachable with `--network none` and no media input.
- Smoke test: `--cpu --quick-test-for-ci` with `--network none`, a read-only root filesystem, and the production directory flags. It exits 0.
  The only `IMPORT FAILED` is `nodes_glsl.py`, which was omitted on purpose.
