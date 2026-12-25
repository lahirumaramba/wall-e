"""Pytest configuration ensuring genui/src is importable across invocation styles."""

from __future__ import annotations

import sys
from pathlib import Path

_SRC_DIR = str((Path(__file__).resolve().parent.parent / "src").resolve())
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)
