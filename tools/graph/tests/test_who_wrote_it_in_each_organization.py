"""Who wrote a row, as the person is known in an organization."""
from tools.graph import org_ops
from tools.graph.tests.test_persona_record_scope import _found, orgs_env  # noqa: F401


def test_nobody_is_not_remembered(orgs_env):  # noqa: F811
    """On a new computer it is asked by every request, long before anything is founded."""
    assert org_ops.local_persona_pub() is None
    founded = _found(orgs_env, "boatlore")
    assert org_ops.local_persona_pub() == founded.founder_persona_pub
