"""Stand-ins for a voice model, for test_speech_service.py: a sentence is as
many pieces as it has words."""
import os
import time


class Fake:
    def __init__(self):
        self.log = os.environ.get("FAKE_VOICE_LOG")
        self.note(f"loaded {os.getpid()}")

    def note(self, line):
        if self.log:
            with open(self.log, "a") as f:
                f.write(line + "\n")

    def say(self, text, voice):
        if text == "crash":
            os._exit(1)
        if text == "stuck":
            time.sleep(60)
        if text == "fail":
            raise RuntimeError("a secret text")
        for i, _word in enumerate(text.split()):
            time.sleep(0.02)
            self.note(f"piece {i}")
            yield bytes([i % 250]) * 480


class Broken:
    def __init__(self):
        raise RuntimeError("no card")


class Quick(Fake):
    """Pieces come faster than anybody takes them."""

    def say(self, text, voice):
        for i, _word in enumerate(text.split()):
            yield bytes([i % 250]) * 480
