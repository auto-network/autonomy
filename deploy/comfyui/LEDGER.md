# ComfyUI / MOSS-Image dependency and artifact ledger

Every input to the `comfyui` service, pinned. Nothing floats: no `latest`, no
`master`, no nightly, no unhashed package. Facts were read from primary
sources (Docker Hub, GitHub API, PyPI JSON, Hugging Face API) on 2026-11-02;
"age" is relative to that date. Changing any row means changing the
corresponding pin in `deploy/Dockerfile.comfyui`, `deploy/comfyui/requirements.lock`
or `deploy/comfyui/SHA256SUMS` in the same commit.

## Runtime and code

| Component | Canonical source | Pin | Released (age) | License | Role | Maturity |
|---|---|---|---|---|---|---|
| Base image | `pytorch/pytorch` (Docker Hub, PyTorch Foundation) | `2.14.1-cuda13.0-cudnn9-runtime@sha256:3c0b174a1339193a5bcc4b37d737c9f5ca3c4782a2293d3888e4271367eddf44` | 2026-09-30 (33 d) | BSD-3-Clause (torch); NVIDIA CUDA EULA (runtime libs) | Python, torch 2.14.1, CUDA 13.0 + cuDNN 9 runtime | Established. Patch release of a stable line; 2.15.0 (5 d) deliberately not used. Needs host driver ≥ 580. |
| ComfyUI | github.com/Comfy-Org/ComfyUI | tag `v0.42.1` = commit `63be2f9b82ad0dac88a7ceaa28a9cf3154125a18`; codeload tarball sha256 `0c0100cb1cb1b3dd07122bf882bd89bee08aa5d3ed3de1e8bfda243e98ad23dd` | 2026-10-19 (14 d) | GPL-3.0 | Server, node graph executor, native MOSS model code | Established project with weekly releases. **Deliberately not the newest:** v0.43.0 (6 d) was proven first, but nothing it adds is needed here (rope scaling, color-depth control, edit LoRAs, a lower MOSS memory peak, comfy-aimdo 0.6.0), and its exact pins fell inside the cooldown. Operator rule, 2026-11-02: nothing brand new or just released. |
| ComfyUI MOSS implementation | same repo: `comfy/ldm/moss_image/`, `comfy/text_encoders/moss_image.py`, `comfy_extras/nodes_moss_image.py` | PR 17095, merge `e087d8f6cb7c6cdb11b59dc7c9bf17c79f8d877d` | 2026-10-16 (17 d) | GPL-3.0 | MOSS DiT, Qwen3.5 text encoder, nodes, int8 ConvRot loading (`comfy/ops.py`) | **Recent.** In-tree; tokenizer bundled (`comfy/text_encoders/qwen35_tokenizer`). |
| comfy-aimdo | PyPI / github.com/Comfy-Org/comfy-aimdo | `0.5.6` (hash in lock) | 2026-10-07 (26 d); project created 2025-12-26 | GPL-3.0 (author reserves relicensing) | Native CUDA demand-offloading allocator ("DynamicVRAM") | **Young, native.** Imported unconditionally by `main.py`; allocator hooks initialise only with DynamicVRAM, which this service disables by default. |
| comfy-kitchen | PyPI / github.com/Comfy-Org/comfy-kitchen | `0.2.39` (hash in lock) | 2026-10-18 (15 d); project created 2025-12-18 | Apache-2.0 | Native kernels for quantized/fp8 layouts | **Young, native.** Used by `comfy/quant_ops.py`. |
| comfyui-frontend-package | PyPI | `1.55.18` (pinned by ComfyUI) | 2026-10-17 | see lock | Browser UI served by ComfyUI | JS that runs in a browser if anyone opens the UI; the service is API-only and Compose-private. |
| comfyui-workflow-templates, comfyui-embedded-docs | PyPI | `0.11.89`, `0.5.14` (pinned by ComfyUI) | 2026-10-17, 2026-10-12 | MIT, GPL-3.0 | UI templates/docs | Data packages. The templates package pins its own sub-packages exactly (core 0.3.380, json 0.1.115, media-assets-02 0.1.17, …), all uploaded by 2026-10-17. |
| Remaining Python packages (all, including the rows above) | PyPI | exact versions and sha256 in `requirements.lock` | uploaded on or before 2026-10-19 (14-day cooldown), no exceptions | per package | transformers, safetensors, aiohttp, SQLAlchemy, av, … | Established. Wheels only (`--only-binary :all:`), so no build or install scripts run. All 62 hashes (both locks) checked against PyPI release files on 2026-11-02: 0 mismatches. |
| Security overlay | PyPI | `security-overlay.lock`: pillow 13.0.0, certifi 2026.10.18, filelock 4.2.1, dnspython 2.9.0 | 2026-10-16, 10-18, 10-17, 10-09 | per package | Fixed releases of base-image packages a scan flagged Critical or High | Inside the cooldown cutoff as well. Pillow 13 is a major version; ComfyUI requires only `Pillow>=10.1.0`, and the start smoke test and GPU proof exercise it. |
| Removed from the base image | — | `uv` 0.12.21 uninstalled (and `/usr/local/bin/uv`, `uvx`) | — | — | Unused by ComfyUI | Carried a Critical finding (compromised CA in its bundled store). |
| Omitted | — | `PyOpenGL`, `comfy-angle` | — | — | Used only by the GLSL shader node | `nodes_glsl.py` fails to import, by design; every other built-in node loads. |

### Cooldown

Every package in both locks, ComfyUI's exact pins and their exact transitive
pins included, was uploaded on or before the 2026-10-19 cutoff (14 days). The
lock was resolved from PyPI alone with that cutoff; no wheel was served from
anywhere else. There are no exceptions.

(An earlier lock for ComfyUI v0.43.0 had eight packages inside the cooldown,
three of them transitive template pins that bypassed the cutoff through a
locally served wheel directory. That lock was withdrawn with the re-pin.)

## Model artifacts (data only)

Only `.safetensors`. Pickle formats (`.ckpt`, `.pt`, `.bin`) are rejected.
Hashes are the Hugging Face LFS sha256 at the pinned revision; the same
values are in `SHA256SUMS`, relative to the service's models directory.

| File (path under `models/comfyui/`) | Source repo @ revision | Size (bytes) | sha256 | Repo created / modified | License |
|---|---|---|---|---|---|
| `diffusion_models/moss_image_sft_int8_convrot.safetensors` | `Comfy-Org/MOSS-Image` @ `530a4c94f92c35ef6818b1b035a983fe9dcf5f54` | 5,413,698,958 | `b4d1475bc7eeffd7b809e82ea13a1fba1fb85c4e18365af3813722faa5c0fe4f` | 2026-10-16 / 2026-10-26 | Apache-2.0 |
| `text_encoders/qwen3.5_9b_int8_convrot.safetensors` | same | 9,748,121,532 | `32e3787472f708fa5f83624acbf5ef23f7fc89c439e05065ea57cfe5a97f025a` | same | Apache-2.0 |
| `vae/flux2-vae_small.safetensors` | same | 249,521,340 | `d8d52ba036475f5fb07c8b435e176d3d97ebfa82f0d1a1c317f9cc1e25bd013b` | same | Apache-2.0 |
| `loras/Style-LoRA-ComfyUI.safetensors` | `example-org/style-lora` @ `5f24e258ebb2a7d8aa77ee4940504dd57b54d5b9` | 74,379,592 | `4480e3154fd663d5ee6daa86ac59d0fd211ce495b9dfeedfb914c38f777f3a0b` | 2026-10-18 / 2026-10-25 | Apache-2.0 (declared) |

The int8 weights are `int8_tensorwise` with ConvRot rotation (group size 256),
loaded by ComfyUI's `TensorWiseINT8Layout`. Upstream is `OpenMOSS-Team/MOSS-Image-SFT`
@ `f972bd4b4b9e3852133cc5da954d87bc32cd8fb9` (Apache-2.0). That repository's
`pipeline_moss_image.py` is remote code for Diffusers and is **not used and
not fetched**.

The LoRA repository at `5f24e258` also contains code and a second model that
are **not used and not fetched**: `merged-model/` (a full Diffusers merged
model with two copies of `pipeline_moss_image.py`), `scripts/convert_moss_lora_for_comfyui.py`,
`scripts/merge_moss_lora.py`, and `original-checkpoint-2000/`. Only the one
`.safetensors` file in the table is downloaded, by exact filename.

Fallback if int8 does not run on the card (not downloaded unless needed):

| File | Size (bytes) | sha256 |
|---|---|---|
| `diffusion_models/moss_image_sft_bf16.safetensors` | 10,164,655,808 | `f96738d8116d78b7316b57c663d8c98591ddafab7488f48e3099b7655e34ab6f` |
| `text_encoders/qwen3.5_9b_bf16.safetensors` | 19,306,312,328 | `7e6e9f08d598f829cb940e60ac0c698e1f1c27a47daffd7e598cd78c78b4cc53` |

The LoRA repository also carries `pytorch_lora_weights.safetensors`
(Diffusers format). Only the ComfyUI-format file above is used.

## Executable code and network exposure

- **Runs:** ComfyUI core, the locked Python packages, and the native shared
  objects shipped in the comfy-aimdo and comfy-kitchen wheels.
- **Does not run:** custom nodes (`--disable-all-custom-nodes`), ComfyUI-Manager
  (never `--enable-manager`), paid partner nodes and frontend internet access
  (`--offline`), Hugging Face remote code (MOSS is native).
- **Workflows are code.** Only built-in nodes. The test workflow is committed
  as `deploy/comfyui/workflows/` and reviewed like any other change.
- **Weights load as data.** ComfyUI loads `.safetensors` with the safetensors
  library; its `torch.load` path uses `weights_only=True`.
- **Network ingress.** Listens on the Compose network only; no host port, no Tailnet
  publication. ComfyUI has no authentication of its own.
- **Network egress is open and unused.** The service shares the pinned default
  Compose network, so it can reach the internet and the other services on it
  (dashboard, Dolt, tmux sidecar). It needs none of them: the GPU proof ran
  with `--network none`, and `--offline` keeps the frontend from calling out.
  An `internal: true` network is not used because this repository adds no
  Docker bridge beyond the pinned default (`AUTONOMY_SUBNET`; voice decision
  graph://656129e7-a6f), and the last internal-network attempt was reverted
  (0f0d9e739). The exposure is a compromised ComfyUI process, for example via a
  malicious workflow, reaching those services; workflows are reviewed as code
  for that reason.

## Scans

syft v1.54.1 and grype v0.120.1, both run as containers pinned by digest,
vulnerability database built 2026-11-01, against the proof image built from
these exact pins (`autonomy-moss-comfyui:v0421-proof`, image id
`sha256:d2f55b81fc10eebabf5fdb86f58f7720ac43900ddc21ef9e6a2b7713abe19a90`).
The "before overlay" column is from the same base image scanned before the
overlay was added; the base is unchanged by the re-pin.
Raw output: `deploy/comfyui/evidence/` (grype table, syft package list, the
image's pip freeze). The build recipe as run: `deploy/comfyui/build-proof/`.

| Severity | Before overlay | After overlay |
|---|---|---|
| Critical | 7 | **0** |
| High | 26 | **1**, no fix available |

The remaining High is CVE-2026-107696, an infinite loop in FFmpeg's
`ff_rtsp_connect`, in the FFmpeg 9.0.2 libraries bundled inside the `av`
19.0.1 wheel. ComfyUI core imports `av` at module scope
(`comfy_api/latest/_ui.py`), so it cannot be removed. RTSP is unreachable: the
service is Compose-private, `--offline`, and takes no media input. Most
remaining Medium and Low findings are Ubuntu packages in the base image.

This repository had no SBOM or scan tooling before this service.

## Residual risk

This stack is not mature, and this ledger does not claim it is:

- the MOSS model, its ComfyUI repackaging, the LoRA and ComfyUI's MOSS code
  are all between one and three weeks old;
- comfy-aimdo and comfy-kitchen are young, single-vendor native libraries;
- ComfyUI ships weekly, so the pin will age quickly; bump deliberately, with a
  new ledger row, never by tag;
- the LoRA comes from an individual uploader; its content is data, but its
  provenance is weaker than the upstream model's;
- one High finding with no fix (FFmpeg RTSP, bundled in `av`), unreachable as
  deployed;
- the lock is x86_64 / CPython 3.12 only (one wheel hash per package).
