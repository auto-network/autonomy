# Auto's voice (speech)

The optional `speech` service speaks on the node's own GPU. It follows
`whisper` and `comfyui`: its own image (`deploy/Dockerfile.speech`), off unless
the `speech` Compose profile is enabled, its model read-only from the data
volume, nothing published to the host. Nothing calls it yet.

- **One door:** `POST http://speech:8880/v1/audio/speech` with
  `{"input": "Hello.", "voice": "walt"}` streams 24 kHz mono 16-bit sound.
  `POST /wake` loads the model beforehand. `GET /health` says how it stands and
  loads nothing. The door stays the same when the model behind it changes
  (`deploy/speech/engines.py`).
- **It keeps nothing:** neither the text nor the sound, and neither is logged.
- **Voices** are the five in `deploy/speech/voices`. Each was made by
  Qwen3-TTS from a description in words. A request can't bring another one, so
  there is no way to copy a person's voice with it.
- **It has no sign-in of its own,** as `whisper` has none. Never publish the port.

## What it needs

An NVIDIA GPU that Docker can use, 6 GB of its memory free, 10 GB of RAM for the
container, and about 12 GB of disk for the image and the model. An RTX 50 card
needs a driver with CUDA 12.8 or newer.

## The model (once, on the host)

As the owner of the data volume (uid 1000). `DATA` is its path on the host.

```sh
REV=fd4b254389122332181a7c3db7f27e918eec64e3
M="$DATA/models/speech/Qwen3-TTS-12Hz-1.7B-Base"
mkdir -p "$M/speech_tokenizer"
docker exec autonomy-dashboard-1 cat /app/deploy/speech/SHA256SUMS > /tmp/speech.SHA256SUMS
while read -r _ f; do
  curl -fL -o "$M/$f" "https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-Base/resolve/$REV/$f"
done < /tmp/speech.SHA256SUMS
(cd "$M" && sha256sum -c /tmp/speech.SHA256SUMS)
```

Do not start the service if a line fails. The model is Apache 2.0.

## Start and stop

```sh
node_compose() { docker exec -u autonomy -w /app autonomy-dashboard-1 docker compose "$@"; }
node_compose --profile speech up -d --build speech
node_compose --profile speech stop speech      # the card is free at once
```

## Dictation comes first

Before it stays on a node where somebody dictates, show that dictation doesn't
suffer. `deploy/speech/beside_dictation.py` plays one recording to `whisper`
as a browser would, alone and while the voice speaks without a pause, and
compares the words and the delays. The recording is of the service's own voices,
nobody's. Run it in the dashboard container when nobody dictates:

```sh
docker exec -u autonomy -w /app autonomy-dashboard-1 python3 deploy/speech/beside_dictation.py
```

It ends with `DICTATION DOES NOT SUFFER` or says what got worse. In the second
case leave the service off.

## What it costs

Measured on an RTX 5080 on 25 December 2026, model 1.7B, beside `whisper`:

| | |
|---|---|
| First sound, model loaded | 0.18 s (median of 20) |
| Speed | 2.5 to 2.9 seconds of sound for each second |
| Memory on the card | 5.5 GB |
| After `SPEECH_IDLE_SECONDS` (600) without a sentence | the card is free; the next first sentence waits for the loading, estimated at 6 to 10 s |

So whoever calls it sends `/wake` when a conversation begins, not when the first
sentence is there.

## Another model

A new version of the same model: new weights and `SHA256SUMS`. A model of
another kind: a class in `engines.py`, and an image of its own, since the
libraries of two models rarely go together. The voices go with it: each is a
recording and its text, and a model that copies voices takes them as they are.
