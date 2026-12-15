"""Auto-loader for CLI extensions under `br_plc_toolchain.ext`."""

from __future__ import annotations

import importlib
import pkgutil
from typing import Any


def load_extensions(subparsers: Any, common_parents: list[Any]) -> None:
    """Import every module in this package and call `register(subparsers, common_parents)`."""
    for info in pkgutil.iter_modules(__path__):
        if info.name.startswith("_"):
            continue
        mod = importlib.import_module(f"{__name__}.{info.name}")
        register = getattr(mod, "register", None)
        if callable(register):
            register(subparsers, common_parents)
