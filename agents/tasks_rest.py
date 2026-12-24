"""Tasks the dispatcher starts by itself rest in this version.

Nobody can release one, and one that was released before isn't started. The
small jobs, the actions on a note, a design or a task, and sessions go on.
"""

SENTENCE = "Tasks can't run by themselves in this version. Start a session for it."


def resting() -> bool:
    return True
