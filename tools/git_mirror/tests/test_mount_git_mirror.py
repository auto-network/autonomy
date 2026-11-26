"""autonomy.workspace.mount#4 (auto-7hn16; graph://5c028ad6-074 §6.5): an
optional git_mirror {repo} on a shared_folder row, migrated from #3."""

from __future__ import annotations

import pytest

from tools.graph.schemas import SchemaValidationError, get_schema
from tools.graph.schemas.registry import upconvert_payload
from tools.graph.schemas.mount import (MOUNT_SCHEMA_REVISION_3, MOUNT_SCHEMA_REVISION_4, SET_ID,
                                       WorkspaceMountV4)

SHARED = {"container_path": "/shared/enterprise", "kind": "dir", "mode": "ro",
          "visibility": "organization", "shared_folder": "enterprise-git"}


def test_revision_4_is_registered_with_its_own_model():
    adapter = get_schema(SET_ID, MOUNT_SCHEMA_REVISION_4)
    assert adapter is not None and adapter.model is WorkspaceMountV4
    adapter.validate({**SHARED, "git_mirror": {"repo": "enterprise"}})


def test_a_revision_3_row_reads_as_revision_4_unchanged():
    assert upconvert_payload(SET_ID, MOUNT_SCHEMA_REVISION_3, MOUNT_SCHEMA_REVISION_4,
                             dict(SHARED)) == SHARED
    assert WorkspaceMountV4.model_validate(SHARED).git_mirror is None


@pytest.mark.parametrize("payload", [
    {"container_path": "/opt/x", "kind": "dir", "subpath": "x",
     "git_mirror": {"repo": "enterprise"}},                      # not a shared folder
    {**SHARED, "git_mirror": {"repo": "anchore/widgets"}},     # a path, not a name
    {**SHARED, "git_mirror": {"repo": "enterprise.git"}},
    {**SHARED, "git_mirror": {"repo": "enterprise", "branch": "main"}},  # unknown field
    {**SHARED, "git_mirror": {}},
])
def test_git_mirror_is_a_repository_name_on_a_shared_folder_row(payload):
    with pytest.raises(SchemaValidationError):
        get_schema(SET_ID, MOUNT_SCHEMA_REVISION_4).validate(payload)
