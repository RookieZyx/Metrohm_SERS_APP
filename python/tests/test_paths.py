"""APP_HOME: ``$SERS_APP_HOME`` on Android, else ``Documents/SERS_App`` (as on the PC)."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

PRINT = ("from sers import paths, presets; "
         "print(paths.APP_HOME); print(paths.DATA_DIR); print(paths.LOG_DIR); "
         "print(presets.PRESETS_PATH)")


def run(env_home: str | None) -> list[str]:
    env = {k: v for k, v in os.environ.items() if k != "SERS_APP_HOME"}
    if env_home is not None:
        env["SERS_APP_HOME"] = env_home
    out = subprocess.run([sys.executable, "-c", PRINT], env=env, check=True,
                         capture_output=True, text=True,
                         cwd=Path(__file__).resolve().parents[1])
    return out.stdout.splitlines()


def test_env_var_sets_app_home(tmp_path: Path) -> None:
    home = tmp_path / "files" / "SERS_App"
    assert run(str(home)) == [str(home), str(home / "data"), str(home / "logs"),
                              str(home / "presets.json")]


def test_default_is_documents() -> None:
    assert run(None)[0] == str(Path.home() / "Documents" / "SERS_App")
