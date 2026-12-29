# Independent dictation service

The `voice-gateway` service owns browser voice sockets and transcript buffers.
It runs the shared voice protocol without a reload watcher. `whisper` owns one
shared model and separate audio/transcription state per client. Restarting the
dashboard worker leaves both processes alone.

## Enable

Set `VOICE_SIDECAR_ENABLED=true` and add `voice` to `COMPOSE_PROFILES` in the
code volume's `.env`, preserving existing profiles, then run the volume's
`deploy/recreate.sh` (DEPLOY.md, "Recreating the node's containers").
Both `voice-gateway` and `whisper`
must be present. With voice disabled, set `VOICE_SIDECAR_ENABLED=false` and omit
the voice profile; the dashboard keeps its legacy voice endpoint.

Live dictation with the standard model, `distil-large-v3`, needs an NVIDIA graphics
card. Without one, words appear only after several seconds.

The gateway publishes **only** host loopback `127.0.0.1:${VOICE_BACKEND_PORT:-8082}`
to container port 8082. Check for existing listeners before selecting the host
port; do not stop another session's service to free the default. It terminates TLS
with the node's existing `/app/data/tls.crt` and `tls.key`. An operator on the
host publishes the separate Tailnet TCP listener:

```sh
tailscale serve status --json
tailscale serve --bg --tcp=8443 tcp://127.0.0.1:8082
tailscale serve status --json
```

The commands above use the default backend port; substitute the configured
`VOICE_BACKEND_PORT` in the TCP destination when it differs.
Compare the before/after status: public 8443 must be a raw TCP forward to that port,
and the existing public 443 forward must be unchanged. Do not select HTTPS
proxy or TLS-terminated TCP mode: the gateway performs TLS termination.

Default browser Origin is HTTPS public 443; voice Host is public 8443 on the
same hostname. `VOICE_DASHBOARD_PUBLIC_PORT` accepts a single port or a
comma-separated allowlist, for example `443,8080`. Configure every intended
browser-facing dashboard port, not merely its proxy listener. Internal dashboard
8080 belongs in this comparison only when the browser actually accesses that port.
Check the browser's actual Origin before cutover. Reload the PWA document after
enabling the service so it discovers the new endpoint.

### Current host deployment (2026-09-07)

The host reported deployment with `VOICE_BACKEND_PORT=8444`, public voice 8443,
`COMPOSE_PROFILES=service-gateway,voice`, and
`VOICE_DASHBOARD_PUBLIC_PORT=443,8080`. Both HTTPS 443 and direct HTTPS 8080 are
operator-facing dashboard ports on `desktop.tail1234.ts.net`.
Tailnet 8443 forwards raw TCP to `127.0.0.1:8444`; existing 443 → 8080 is unchanged.
Host port 8082 remains occupied by another session's test dashboard.

The initial 443-only Origin configuration refused the operator's 8080 browser
with HTTP 403. Fix `e0e3dfc14d` added the explicit port allowlist and refusal
diagnostics. After configuration and gateway restart, the host observed an
accepted socket and a new Whisper client. This is connection evidence, not
completion of the live continuity exercises below.

The gateway verifies the existing signed, revocable human cookie and rejects
missing or foreign Origins. Buffer ownership uses the signed login identifier
and target session; separate logins cannot evict or restore each other's drafts.
This is login isolation, not a new organization-membership authorization system.

The gateway has no Docker or host tmux socket. It reads session lifecycle state
from the node data volume. That volume is currently writable because the reused
SQLite DAOs initialize schemas/connections and use WAL; code is mounted read-only.
Normal Send remains the browser's durable outbox. The compatibility WebSocket
commit command uses a token restricted to POST `/api/internal/voice-commit`.
Dashboard supervisor startup rotates that token; worker reload does not.

## Capacity and lifetime

`WHISPER_MAX_CLIENTS` defaults to 4. `WHISPER_MAX_CONNECTION_TIME` defaults to
86400 seconds; this replaces the implicit upstream lifetime cap. Both are passed
explicitly to WhisperLive. All clients share the configured model weights, but
have distinct upstream connections, audio windows, and transcript accumulators.
Concurrent connections do not imply simultaneous GPU execution or guaranteed
latency. Measure at one, two, and four active speakers before increasing the cap.
An upstream or gateway restart still requires voice recovery. Existing browser
draft preservation protects text already visible; audio not yet transcribed is
not queued for replay.

## GPU on WSL2 nodes: list `/dev/dxg` in the node's override

On a WSL2 node the `whisper` service can silently lose the GPU while it runs
and fall back to the CPU. Dictation keeps working, but each phrase takes
seconds instead of about a tenth of a second (`distil-large-v3` on a 4-second
clip: about 0.35 s on CUDA, about 5 s on CPU).

**Check it** whenever dictation lags, and after every reboot:

```sh
docker exec autonomy-whisper-1 python3 -c "import ctranslate2; print(ctranslate2.get_cuda_device_count())"   # 1 = GPU
docker exec autonomy-whisper-1 nvidia-smi --query-gpu=name --format=csv,noheader
```

`Using Device=cpu with precision int8` in the service log also means CPU.
`Using Device=cuda` does not prove GPU use: WhisperLive logs the device it
asked for, not the one it got.

**Cause.** WSL2 exposes the GPU to containers as the device `/dev/dxg`. The
NVIDIA container hook adds that device when the container starts, but outside
the device list Docker records for the container. With Docker's systemd cgroup
driver (the default on systemd distributions, cgroup v2), every
`systemctl daemon-reload` makes systemd rebuild each container's device
permissions from the recorded list, and `/dev/dxg` drops out. Inside the
container the device node is still present, but opening it fails with
"Operation not permitted"; `nvidia-smi` reports "GPU access blocked by the
operating system", and CTranslate2 finds 0 CUDA devices. Ubuntu's automatic
upgrades reload systemd whenever they install a package such as `dbus` or
`rsyslog`, so this happens on an unattended node with no operator action. A
plain `docker restart` keeps the broken permissions.

**Fix.** List the device explicitly in the node's own
`docker-compose.override.yml` (gitignored, next to `docker-compose.yml` in the
code volume), so that it is in Docker's recorded list and survives a reload:

```yaml
services:
  whisper:
    devices:
      - /dev/dxg:/dev/dxg
```

Do not put this in `docker-compose.yml`: `/dev/dxg` exists only on WSL2, and on
any other host the service would fail to start. Apply it by recreating only the
speech service from the code volume (the same commands repair a node that has
already fallen back to the CPU):

```sh
cd /workspace/repo   # the code volume, as a host terminal sees it
export AUTONOMY_HOST_ROOT=$(docker volume inspect autonomy-code --format '{{.Mountpoint}}')
docker compose -p autonomy up -d --no-deps --force-recreate whisper
docker inspect autonomy-whisper-1 --format '{{json .HostConfig.Devices}}'   # must list /dev/dxg
```

Then repeat the two checks above. To confirm the fix holds, run
`systemctl daemon-reload` on the host and check again; without the override, a
GPU container is refused `/dev/dxg` straight after that reload. The same applies
to any other GPU service started on a WSL2 node, such as `comfyui`.

## Required live verification

Exercise authenticated voice connections from **both** configured dashboard
Origins (HTTPS 443 and HTTPS 8080 on the deployed hostname). Verify transcription,
not just `/health`: an unauthenticated handshake is expected to fail. Check that
unlisted ports, foreign hostnames, and missing/invalid login cookies are rejected.
Gateway logs distinguish Origin mismatch from missing/invalid login cookie;
inspect that reason when a browser reports a bare 403.

Keep a nonempty draft and an active microphone. Restart only the dashboard
worker 20 times, including a 90-second outage. Confirm the gateway and Whisper
PIDs and browser socket remain unchanged, speech continues to accumulate, and
the prior draft survives byte-for-byte. Send during the outage and confirm the
queued snapshot is delivered after recovery. Requests whose POST already began
remain unconfirmed after an ambiguous failure rather than being auto-replayed.
Repeat with two authenticated logins and different spoken text to check isolation.
The final acceptance exercise must use the standalone iPhone PWA and Bluetooth.
