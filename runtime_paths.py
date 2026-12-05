"""Resolve mutable paths independently of the deployed source tree."""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def state_path(*parts: str, default_root: Path = ROOT) -> str:
    root = os.environ.get("RAKCRMP_DATA_DIR")
    return str((Path(root) if root else default_root).joinpath(*parts))


def runtime_path(*parts: str) -> str:
    return str(Path(os.environ.get("RAKCRMP_RUNTIME_DIR") or ROOT).joinpath(*parts))
