from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


BACKEND_ROOT = Path(__file__).resolve().parents[1]


def test_importing_factory_module_does_not_create_runtime(tmp_path: Path) -> None:
    runtime_dir = tmp_path / "runtime"
    environment = os.environ.copy()
    environment["TRADELOOM_DATA_DIR"] = str(runtime_dir)

    result = subprocess.run(
        [sys.executable, "-c", "import app.main"],
        cwd=BACKEND_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert not runtime_dir.exists()
