"""The models behind the one door. An engine loads itself and turns a text into
pieces of 24 kHz mono 16-bit sound; nothing else of a model is known outside.

A new kind of model is a class here and an entry in ENGINES. Each has libraries
of its own that don't go together with another's, so it also is an image of its
own.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Iterator

RATE = 24000
VOICES = Path(__file__).resolve().parent / "voices"


class Qwen3:
    """Qwen3-TTS 1.7B Base. Each voice is copied from its one recording, which
    was itself made from a description in words."""

    PIECE = 4       # steps of the model in one piece: the first sound after about 0.18 s on an RTX 5080

    def __init__(self) -> None:
        import torch
        from faster_qwen3_tts import FasterQwen3TTS
        where = os.environ.get("SPEECH_MODEL_PATH", "/models/Qwen3-TTS-12Hz-1.7B-Base")
        self.model = FasterQwen3TTS.from_pretrained(where, device="cuda", dtype=torch.bfloat16, local_files_only=True)
        self.voices = {v["id"]: v for v in json.loads((VOICES / "voices.json").read_text())}
        # The first sentence after loading takes two seconds: it is said to nobody.
        # So is one in every voice, which reads the recordings once.
        for voice in self.voices:
            for _ in self.say("Hello.", voice):
                pass

    def say(self, text: str, voice: str) -> Iterator[bytes]:
        import numpy as np
        v = self.voices[voice]
        for piece, rate, _ in self.model.generate_voice_clone_streaming(
                text=text, language="English", ref_audio=str(VOICES / v["file"]), ref_text=v["text"], chunk_size=self.PIECE):
            if rate != RATE:
                raise RuntimeError(f"the model speaks at {rate} Hz")
            yield (np.clip(np.asarray(piece, dtype="float32").reshape(-1), -1, 1) * 32767).astype("<i2").tobytes()


ENGINES = {"qwen3": Qwen3}


def run(name: str, pipe, stop) -> None:
    """The life of the process that holds the model: ready, then sentences. What
    it sends carries the sentence's number; one up to ``stop`` isn't wanted any more."""
    try:
        if ":" in name:                                     # "module:Class", for tests
            import importlib
            module, cls = name.split(":")
            engine = getattr(importlib.import_module(module), cls)()
        else:
            engine = ENGINES[name]()
    except Exception as exc:  # noqa: BLE001 - told to the door, which says it can't speak
        pipe.send((0, "broken", f"{type(exc).__name__}: {exc}"[:500]))
        return
    pipe.send((0, "ready", None))
    while True:
        try:
            number, text, voice = pipe.recv()
        except EOFError:
            return
        try:
            for piece in engine.say(text, voice):
                if stop.value >= number:
                    break
                pipe.send((number, "sound", piece))
            pipe.send((number, "end", None))
        except Exception as exc:  # noqa: BLE001 - one sentence, not the process; its text isn't told
            pipe.send((number, "failed", type(exc).__name__))
