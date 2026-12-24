"""autonomy.backup.state: what a computer says of its backup, and nothing more."""
import pytest

from tools.graph import schemas
from tools.graph.schemas.backup_state import SCHEMA_REVISION, SET_ID
from tools.graph.schemas.registry import SchemaValidationError

GOOD = {"state": "failed", "since": 1.0, "good_at": 0, "interval_s": 86400, "reported_at": 2.0, "why": "no-place"}


def test_it_lives_in_the_persons_own_store_and_only_the_dashboard_writes_it():
    assert schemas.declared_home(SET_ID) == "personal"
    assert schemas.registry.declared_writer(SET_ID) == "dashboard"
    schemas.validate_payload(SET_ID, SCHEMA_REVISION, GOOD)
    schemas.validate_payload(SET_ID, SCHEMA_REVISION, {**GOOD, "state": "offsite-incomplete", "why": "", "unread": 9})


@pytest.mark.parametrize("wrong", [{"state": "fine"}, {"why": "/media/disk is full"}, {"interval_s": 0},
                                   {"path": "/media/disk"}, {"unread": -1}, {"unread": True}, {"unread": ["a.txt"]}])
def test_no_other_state_no_text_of_an_error_no_path(wrong):
    with pytest.raises(SchemaValidationError):
        schemas.validate_payload(SET_ID, SCHEMA_REVISION, {**GOOD, **wrong})
