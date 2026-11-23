"""A head arrival naming a folder the service does not know refreshes the kept
set on the next pass (P0 run 12: five readers waited ~3 min for the 600 s
sweep because the head arrival of an unregistered folder was ignored)."""
from tools.network.shared_folders.arrival import Arrival
from tools.network.shared_folders.service import FolderService


def _bare_service():
    service = FolderService.__new__(FolderService)
    service._folders = {}
    service._queue = set()
    service._kept_dirty = False
    service._wake = None
    return service


def test_head_arrival_for_unknown_folder_marks_the_kept_set_dirty():
    service = _bare_service()
    service._enqueue(Arrival(frozenset({"demo"}), frozenset(), False, "sync"))
    assert service._kept_dirty is True


def test_head_arrival_for_a_known_folder_does_not_force_a_refresh():
    service = _bare_service()

    class _F:
        retry_at = 5.0
    service._folders[("org", "demo")] = _F()
    service._enqueue(Arrival(frozenset({"demo"}), frozenset(), False, "sync"))
    assert service._kept_dirty is False
    assert ("org", "demo") in service._queue and service._folders[("org", "demo")].retry_at == 0.0
