"""The root conftest takes away what loading the server leaves on stdout."""
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def test_a_module_after_one_that_loaded_the_server_has_a_clean_stdout(tmp_path):
    """Two modules in one process, as in a full run."""
    (tmp_path / "conftest.py").write_text(
        "import importlib.util, sys\n"
        f"spec = importlib.util.spec_from_file_location('root_conftest', {str(REPO / 'conftest.py')!r})\n"
        "root = importlib.util.module_from_spec(spec); spec.loader.exec_module(root)\n"
        "_no_log_lines_on_stdout_after_a_module = root._no_log_lines_on_stdout_after_a_module\n")
    (tmp_path / "test_a.py").write_text(
        "import logging\nfrom tools.dashboard import log_channels\n"
        "def test_it():\n    logging.getLogger().addHandler(log_channels._StdoutHandler())\n")
    (tmp_path / "test_b.py").write_text(
        "import logging\ndef test_it(capsys):\n    logging.getLogger('x').warning('a line')\n    assert capsys.readouterr().out == ''\n")
    out = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:xdist", "-o", "addopts=", "--rootdir", str(tmp_path),
                          str(tmp_path / "test_a.py"), str(tmp_path / "test_b.py")],
                         cwd=tmp_path, capture_output=True, text=True, timeout=60, env={**__import__("os").environ, "PYTHONPATH": str(REPO), "PYTEST_ADDOPTS": ""})
    assert out.returncode == 0 and "2 passed" in out.stdout, out.stdout[-1500:] + out.stderr[-500:]
