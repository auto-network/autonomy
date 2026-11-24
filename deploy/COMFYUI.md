# Private image generation (ComfyUI)

The optional `comfyui` service runs ComfyUI on the node's GPU, with
MOSS-Image as its first model. It follows the `whisper` service's shape: its
own image (`deploy/Dockerfile.comfyui`), off unless the `comfyui` Compose
profile is enabled, weights read-only from the data volume, nothing published
to the host. Every pinned input is listed in `deploy/comfyui/LEDGER.md`.

ComfyUI has no authentication. The service is reachable only from the
Compose project network, on port 8188. Never publish that port, and never put
it behind a proxy that does not authenticate.

## Storage

Two tiers. The service only ever sees the second.

| Tier | Where (Home) | Contents | Mounted into the service |
|---|---|---|---|
| Durable copy | NAS: `/mnt/datapool/autonomy/bulk-data/models/huggingface/<org>/<repo>/<revision>/<file>` | pinned files plus a `SHA256SUMS` per revision; read-only once verified | never |
| Working copy | data volume: `models/comfyui/{diffusion_models,text_encoders,vae,loras}/` | plain copies of the pinned files (no symlinks) | `/models`, read-only |
| Outputs | data volume: `comfyui/output/` | generated images | `/output`, read-write |

The NAS is a hard NFS mount; it must not be on the path of a model load.
Input, temp and user-settings directories are a tmpfs, and ComfyUI's asset
database is in memory, so nothing but outputs outlives the container.
Model weights are not in the backup manifest (`tools/data_paths.STORE_MANIFEST`);
the NAS copy is how they are recovered.

## One-time model placement (operator, on the host)

Run as the user that owns the data volume (uid 1000). `DATA` is the data
volume's host path (on Home, `/opt/autonomy/data`); `NAS` is the durable root.
Download only the files named in the ledger, at the pinned revisions.

```sh
DATA=/opt/autonomy/data
NAS=/mnt/datapool/autonomy/bulk-data/models/huggingface
MOSS_REV=530a4c94f92c35ef6818b1b035a983fe9dcf5f54
LORA_REV=5f24e258ebb2a7d8aa77ee4940504dd57b54d5b9

mkdir -p "$NAS/Comfy-Org/MOSS-Image/$MOSS_REV" \
         "$NAS/example-org/style-lora/$LORA_REV"
cd "$NAS/Comfy-Org/MOSS-Image/$MOSS_REV"
for f in diffusion_models/moss_image_sft_int8_convrot.safetensors \
         text_encoders/qwen3.5_9b_int8_convrot.safetensors \
         vae/flux2-vae_small.safetensors; do
  mkdir -p "$(dirname "$f")"
  curl -fL -o "$f" "https://huggingface.co/Comfy-Org/MOSS-Image/resolve/$MOSS_REV/$f"
done
cd "$NAS/example-org/style-lora/$LORA_REV"
curl -fL -o Style-LoRA-ComfyUI.safetensors \
  "https://huggingface.co/example-org/style-lora/resolve/$LORA_REV/Style-LoRA-ComfyUI.safetensors"
```

Copy into the working tree, then verify against the committed hashes. Do not
start the service if any line fails.

```sh
mkdir -p "$DATA/models/comfyui"/{diffusion_models,text_encoders,vae,loras} "$DATA/comfyui/output"
cp "$NAS/Comfy-Org/MOSS-Image/$MOSS_REV/diffusion_models/"* "$DATA/models/comfyui/diffusion_models/"
cp "$NAS/Comfy-Org/MOSS-Image/$MOSS_REV/text_encoders/"*    "$DATA/models/comfyui/text_encoders/"
cp "$NAS/Comfy-Org/MOSS-Image/$MOSS_REV/vae/"*              "$DATA/models/comfyui/vae/"
cp "$NAS/example-org/style-lora/$LORA_REV/"*.safetensors "$DATA/models/comfyui/loras/"
docker exec autonomy-dashboard-1 cat /app/deploy/comfyui/SHA256SUMS >/tmp/comfyui.SHA256SUMS
(cd "$DATA/models/comfyui" && sha256sum -c /tmp/comfyui.SHA256SUMS)
```

Once verified, write the same hashes beside the NAS copy and make it
read-only (`chmod -R a-w`).

## Run a job

The card holds one heavy job at a time. `whisper` keeps about 5 GB resident,
so stop it first and start it again when done.

Compose runs in the node's code volume, from inside the dashboard container
(DEPLOY.md, "Recreating the node's containers"):

```sh
node_compose() { docker exec -u autonomy -w /app autonomy-dashboard-1 docker compose "$@"; }
node_compose stop whisper
node_compose --profile comfyui up -d --build comfyui
node_compose ps comfyui          # wait for (healthy)
```

Submit work from inside the Compose network (the dashboard container, or a
one-off container on the same network) with ComfyUI's own API:
`POST /prompt` (API-format workflow JSON), `GET /history/<prompt_id>`,
`GET /view?filename=…`, `POST /interrupt`, `GET /system_stats`.

Free the card and stop:

```sh
# from inside the network: unload models and free memory
#   POST http://comfyui:8188/free  {"unload_models": true, "free_memory": true}
node_compose stop comfyui
node_compose start whisper
```

Then confirm dictation transcribes again.

## When the health check fails

The health check allocates a tensor on the GPU and calls `/system_stats`.
Under WSL2 a container can lose CUDA after host sleep or a driver update while
the process keeps running. Compose does not restart an unhealthy container;
recreate it:

```sh
node_compose --profile comfyui up -d --force-recreate comfyui
```

If that fails too, the host needs `wsl --shutdown` from Windows.

## VRAM mode

`COMFYUI_VRAM_ARGS` defaults to `--disable-dynamic-vram --lowvram`:
estimate-based loading, which leaves the young comfy-aimdo allocator
uninitialised. Set it to an empty string to use ComfyUI's DynamicVRAM default
instead, and record that change and its reason in the ledger.

## Supply-chain evidence

- `deploy/comfyui/requirements.lock`: ComfyUI's `requirements.txt` at the
  pinned commit, resolved against the base image with a 14-day cooldown,
  torch excluded, one hashed wheel per package.
- `deploy/comfyui/security-overlay.lock`: fixed base-image packages, installed
  after the main lock.
- `deploy/comfyui/build-proof/`: the exact recipe the proof image was built
  from on Home, and how its build context was assembled.
- `deploy/comfyui/evidence/`: the grype table, syft package list and pip freeze
  for that image.
- `deploy/comfyui/workflows/`: the reviewed API workflows (LoRA run and a
  no-LoRA control on the same seed). Built-in nodes only.

After any rebuild, compare the image's `/opt/pip-freeze.txt` with
`deploy/comfyui/evidence/image-pip-freeze.txt`; they must be identical. Any pin
change is a ledger change in the same commit, followed by a fresh scan.

## Proof on Home (2026-11-02)

Run by host-1101-205519 with the proof image built from these exact pins
(`deploy/comfyui/build-proof/`) and the committed workflows. The container had
no network, a read-only root, all capabilities dropped, `no-new-privileges`,
uid 1000, read-only models, and tmpfs scratch. None of this affected CUDA.

| Measure | Result |
|---|---|
| GPU | RTX 5080 (compute capability 12.0), driver 610.57, torch 2.14.1+cu130, ComfyUI v0.42.1 |
| Weights | int8 ConvRot DiT and text encoder load and run, through comfy-kitchen 0.2.39 kernels, with DynamicVRAM off |
| First job (includes model load) | 53.7 s; 25 steps at 1024×1024 |
| Warm job | 9.9 s |
| GPU memory | peak 10,507 MiB against an idle floor of 2,520 MiB (the Windows desktop's share), Whisper stopped; back to the floor after `/free` |
| Host memory | about 7.4 GB above baseline at peak; swap grew about 0.1 GB |
| LoRA | no "lora key not loaded" lines; same-seed output differs from the no-LoRA control on 57.3% of pixels by more than 16/255 |
| Whisper afterwards | restarted, transcribed a reference clip on the GPU (11 s of audio in 0.67 s) |

Running alongside a loaded Whisper (about 2.3 GB) should fit on paper, but
has not been tested; the runbook stops Whisper first.
