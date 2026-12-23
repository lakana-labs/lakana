"""Importing the platform schemas emits no warnings."""

import subprocess
import sys


def test_importing_schemas_emits_no_warnings() -> None:
    """A field named ``schema`` on `TableCreate` or `ExternalTableOut` used to warn on every start.

    It shadows `BaseModel.schema`. The import runs in a child process: replacing the module in
    this one leaves later tests with other classes than the app has, which broke
    `test_model_drift.py` (#1124).
    """
    result = subprocess.run(
        [sys.executable, "-W", "error", "-c", "import lakana_server.api.platform.schemas"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
