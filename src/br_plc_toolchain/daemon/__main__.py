"""Module entry point for spawning the lazy local daemon (`python -m br_plc_toolchain.daemon`)."""

from __future__ import annotations

from .server import main

if __name__ == "__main__":
    raise SystemExit(main())
