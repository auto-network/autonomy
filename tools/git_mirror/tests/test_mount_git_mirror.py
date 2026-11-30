"""Which repository a shared folder mirrors is the folder's fact
(autonomy.org.shared-folder#2 ``git_mirror``; operator, 2026-11-30). A mount
row says only where a folder appears: autonomy.workspace.mount#5 has no
``git_mirror``, and a rev-4 row reads as rev 5 without it."""

from __future__ import annotations

import pytest

from tools.graph.schemas import SchemaValidationError, get_schema
from tools.graph.schemas.mount import (MOUNT_SCHEMA_REVISION_4, MOUNT_SCHEMA_REVISION_5, SET_ID,
                                       WorkspaceMountV5)
from tools.graph.schemas.registry import upconvert_payload
from tools.graph.schemas.shared_folder import (SHARED_FOLDER_REVISION, SHARED_FOLDER_SET_ID,
                                               git_mirror_repo)

SHARED = {"container_path": "/shared/widgets", "kind": "dir", "mode": "ro",
          "visibility": "organization", "shared_folder": "widgets-git"}
FOLDER = {"name": "Widgets repository cache"}


def test_a_folder_says_which_repository_it_mirrors():
    assert SHARED_FOLDER_REVISION == 2
    schema = get_schema(SHARED_FOLDER_SET_ID, 2)
    schema.validate({**FOLDER, "git_mirror": {"repo": "widgets"}})
    schema.validate(FOLDER)                                     # most folders mirror nothing
    assert git_mirror_repo({**FOLDER, "git_mirror": {"repo": "widgets"}}) == "widgets"
    assert git_mirror_repo(FOLDER) is None
    assert upconvert_payload(SHARED_FOLDER_SET_ID, 1, 2, dict(FOLDER)) == FOLDER


@pytest.mark.parametrize("mirror", [
    {"repo": "acme/widgets"},                                # a path, not a name
    {"repo": "widgets.git"},
    {"repo": "widgets", "branch": "main"},                   # unknown field
    {}, {"repo": ""}, "widgets",
])
def test_git_mirror_is_a_repository_name(mirror):
    with pytest.raises(SchemaValidationError):
        get_schema(SHARED_FOLDER_SET_ID, 2).validate({**FOLDER, "git_mirror": mirror})


def test_a_mount_row_no_longer_carries_a_mirror():
    adapter = get_schema(SET_ID, MOUNT_SCHEMA_REVISION_5)
    assert adapter is not None and adapter.model is WorkspaceMountV5
    adapter.validate(SHARED)
    rev4 = {**SHARED, "git_mirror": {"repo": "widgets"}}
    assert upconvert_payload(SET_ID, MOUNT_SCHEMA_REVISION_4, MOUNT_SCHEMA_REVISION_5,
                             dict(rev4)) == SHARED
