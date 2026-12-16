"""Tests for plc-cli.cmd Python discovery, validation, and .data/python.txt override."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
LAUNCHER_SRC = REPO_ROOT / "plc-cli.cmd"
SYSTEM32 = str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32")


def _make_stub_package(root: Path) -> None:
    """Create a tiny br_plc_toolchain package that prints sys.executable as JSON."""
    pkg = root / "src" / "br_plc_toolchain"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "__main__.py").write_text(
        "import json, sys\nprint(json.dumps({'python': sys.executable, 'args': sys.argv[1:]}))\n",
        encoding="utf-8",
    )


def _run_cmd(launcher: Path, args: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["cmd.exe", "/d", "/c", str(launcher), *args],
        cwd=str(launcher.parent),
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )


class TestLauncher(unittest.TestCase):
    def test_ignores_br_plc_python_and_prefers_global_over_venv(self) -> None:
        env = dict(os.environ)
        env["BR_PLC_PYTHON"] = r"C:\nonexistent\invalid_python.exe"
        proc = _run_cmd(LAUNCHER_SRC, ["--version", "--json"], env)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["ok"])
        selected = Path(payload["data"]["python"]).resolve()
        venv_py = (REPO_ROOT / ".venv" / "Scripts" / "python.exe").resolve()
        # Global Python must be preferred over repo .venv when available
        self.assertNotEqual(str(selected).lower(), str(venv_py).lower())

    def test_data_python_txt_overrides_global_with_exe_and_venv_dir(self) -> None:
        venv_dir = REPO_ROOT / ".venv"
        venv_py = venv_dir / "Scripts" / "python.exe"
        if not venv_py.exists():
            self.skipTest(".venv/Scripts/python.exe not present")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            launcher = root / "plc-cli.cmd"
            shutil.copy2(LAUNCHER_SRC, launcher)
            _make_stub_package(root)

            cfg = root / ".data" / "python.txt"
            cfg.parent.mkdir(parents=True, exist_ok=True)

            # 1) Point to venv directory with comments and surrounding spaces
            cfg.write_text(f"# Custom venv\n  # indented comment\n  \"{venv_dir}\"   \n", encoding="utf-8")
            proc = _run_cmd(launcher, ["hello"], dict(os.environ))
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            out = json.loads(proc.stdout)
            self.assertEqual(Path(out["python"]).resolve(), venv_py.resolve())
            self.assertEqual(out["args"], ["hello"])

            # 2) Point directly to python.exe
            cfg.write_text(f"{venv_py}\n", encoding="utf-8")
            proc = _run_cmd(launcher, ["world"], dict(os.environ))
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            out = json.loads(proc.stdout)
            self.assertEqual(Path(out["python"]).resolve(), venv_py.resolve())
            self.assertEqual(out["args"], ["world"])

    def test_data_python_txt_invalid_returns_exit_2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            launcher = root / "plc-cli.cmd"
            shutil.copy2(LAUNCHER_SRC, launcher)
            _make_stub_package(root)

            cfg = root / ".data" / "python.txt"
            cfg.parent.mkdir(parents=True, exist_ok=True)
            cfg.write_text(r"C:\does\not\exist\python.exe" + "\n", encoding="utf-8")

            proc = _run_cmd(launcher, ["--version"], dict(os.environ))
            self.assertEqual(proc.returncode, 2)
            self.assertIn("PYTHON_CONFIG_INVALID", proc.stderr)

    def test_skips_windowsapps_stub_and_falls_back_to_venv(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            launcher = root / "plc-cli.cmd"
            shutil.copy2(LAUNCHER_SRC, launcher)
            _make_stub_package(root)

            # Fake WindowsApps stub on PATH (even if it were executable, it must be skipped)
            fake_store = root / "WindowsApps"
            fake_store.mkdir()
            shutil.copy2(sys.executable, fake_store / "python.exe")

            # Provide a valid .venv\Scripts\python.exe (use a real venv or copy/junction)
            venv_py = REPO_ROOT / ".venv" / "Scripts" / "python.exe"
            if not venv_py.exists():
                self.skipTest(".venv/Scripts/python.exe not present")
            # Create a lightweight venv pointing to current interpreter via relative .data/python.txt?
            # Here we test fallback to root\.venv by creating a real minimal venv or junction.
            subprocess.run(
                ["cmd.exe", "/c", "mklink", "/J", str(root / ".venv"), str(REPO_ROOT / ".venv")],
                check=True,
                capture_output=True,
            )

            env = {
                "SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"),
                "ComSpec": os.environ.get("ComSpec", rf"{SYSTEM32}\cmd.exe"),
                "PATH": f"{fake_store};{SYSTEM32}",
            }
            proc = _run_cmd(launcher, ["fallback"], env)
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            out = json.loads(proc.stdout)
            self.assertNotIn("windowsapps", out["python"].lower())
            self.assertEqual(out["args"], ["fallback"])

    def test_no_python_found_shows_install_and_config_hint(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            launcher = root / "plc-cli.cmd"
            shutil.copy2(LAUNCHER_SRC, launcher)
            _make_stub_package(root)

            env = {
                "SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"),
                "ComSpec": os.environ.get("ComSpec", rf"{SYSTEM32}\cmd.exe"),
                "PATH": SYSTEM32,
            }
            proc = _run_cmd(launcher, ["--version"], env)
            self.assertEqual(proc.returncode, 2)
            self.assertIn("PYTHON_NOT_FOUND", proc.stderr)
            self.assertIn("https://www.python.org/downloads/", proc.stderr)
            self.assertIn(".data\\python.txt", proc.stderr)


if __name__ == "__main__":
    unittest.main()
