# Auto's voice (speech)

The optional `speech` service speaks on the node's own GPU. It follows
`whisper` and `comfyui`: its own image (`deploy/Dockerfile.speech`), off unless
the `speech` Compose profile is enabled, its model read-only from the data
volume, nothing published to the host. Auto's page says its answers with it
(`tools/dashboard/auto_voice.py`), once the person switches the loudspeaker on.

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

Both use the same card. On an RTX 5080, beside a voice that spoke without a
pause, dictated words came 0.5 s later and 2 of 81 were missing. So Auto is
silent while somebody dictates: `tools/dashboard/voice_hush.py` listens where a
microphone's sound passes on its way to `whisper`, and sends `POST /hush` as
long as somebody is speaking. The service then ends the sentence under way,
refuses new ones with 409, and loads nothing, until 2.5 s after the last one.

This is on only where the node's `.env` has

```sh
SPEECH_URL=http://speech:8880
```

(then recreate `voice-gateway` and `dashboard`: DEPLOY.md). Set it wherever
the service runs beside `whisper`.

Before the service stays on a node, show that it holds there.
`deploy/speech/beside_dictation.py` plays one recording to `whisper` as a
browser would: alone, beginning in the middle of a sentence of the voice, and
alone again. The recording is of the service's own voices, nobody's. When nobody
dictates:

```sh
docker exec -u autonomy -w /app autonomy-dashboard-1 python3 deploy/speech/beside_dictation.py
```

It ends with `DICTATION DOES NOT SUFFER` or says what got worse. In the second
case leave the service off.

## What it costs

Measured on an RTX 5080 on 25 December 2026, model 1.7B, beside `whisper`:

| | |
|---|---|
| First sound, model loaded | 0.18 s (five voices) |
| Speed | 2.5 to 2.9 seconds of sound for each second |
| Memory on the card | 6 GB |
| After `SPEECH_IDLE_SECONDS` (600) without a sentence | the card is free; the next first sentence waits 8.8 s for the loading |

So whoever calls it sends `/wake` when somebody opens a conversation, before they
speak: while they speak it isn't loaded.

A line `SoX could not be found!` in its log is harmless: a library of the model
looks for that program and the service doesn't use what needs it.

## Another model

A new version of the same model: new weights and `SHA256SUMS`. A model of
another kind: a class in `engines.py`, and an image of its own, since the
libraries of two models rarely go together. The voices go with it: each is a
recording and its text, and a model that copies voices takes them as they are.
