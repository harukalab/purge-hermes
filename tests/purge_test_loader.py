"""Load the flat plugin directory as an importable package for tests."""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

MODULES = ["store", "refusal", "probe", "rules", "inject", "skill_import", "selfcheck", "commands", "runtime"]


def load_plugin_modules(root: Path):
    root = Path(root)
    pkg_name = "purge_hermes_test"
    # Drop any previous instance so tests stay isolated.
    for name in list(sys.modules):
        if name == pkg_name or name.startswith(pkg_name + "."):
            del sys.modules[name]
    pkg = types.ModuleType(pkg_name)
    pkg.__path__ = [str(root)]
    sys.modules[pkg_name] = pkg
    mods = {}
    for name in MODULES:
        spec = importlib.util.spec_from_file_location(f"{pkg_name}.{name}", root / f"{name}.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[f"{pkg_name}.{name}"] = mod
        setattr(pkg, name, mod)
        spec.loader.exec_module(mod)
        mods[name] = mod
    return mods
