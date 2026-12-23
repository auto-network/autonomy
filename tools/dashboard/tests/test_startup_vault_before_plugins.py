"""The vault is restored before any plugin's background task starts (auto-y5vsm).

After a hand-over the new process has no key until the restore. A plugin's
task that started before it met no signer at every hand-over, and what it
wrote to an organization went out unsigned."""
import ast
import inspect
import textwrap

from tools.dashboard import server


def _line_of(tree, name):
    """Where *name* is called or handed to a thread; an import doesn't count."""
    return [x.lineno for x in ast.walk(tree) if isinstance(x, ast.Call)
            for y in (x.func, *x.args) if ast.unparse(y) == name]


def test_the_order_of_the_start():
    tree = ast.parse(textwrap.dedent(inspect.getsource(server._on_startup)))
    restore = _line_of(tree, "restore_vault_across_hot_reload")
    plugins = _line_of(tree, "_plugin_background_supervisor.start")
    assert len(restore) == len(plugins) == 1 and restore[0] < plugins[0]
