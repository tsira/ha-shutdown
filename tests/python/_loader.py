"""Load pure-stdlib submodules without requiring homeassistant installed locally."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import types

ROOT = Path(__file__).resolve().parents[2]
COMP_DIR = ROOT / "custom_components" / "ha_shutdown"


def ensure_pure_submodules_importable() -> None:
    """When homeassistant is absent, register package shells so pure submodules import cleanly."""
    if importlib.util.find_spec("homeassistant") is not None:
        return
    if "custom_components" not in sys.modules:
        pkg = types.ModuleType("custom_components")
        pkg.__path__ = [str(ROOT / "custom_components")]
        sys.modules["custom_components"] = pkg
    if "custom_components.ha_shutdown" not in sys.modules:
        sub = types.ModuleType("custom_components.ha_shutdown")
        sub.__path__ = [str(COMP_DIR)]
        sys.modules["custom_components.ha_shutdown"] = sub
