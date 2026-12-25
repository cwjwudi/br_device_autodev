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
    """Create a tiny br_plc_toolchain package: the real __main__.py with a cli that dumps its input as JSON."""
    pkg = root / "src" / "br_plc_toolchain"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    shutil.copy2(REPO_ROOT / "src" / "br_plc_toolchain" / "__main__.py", pkg / "__main__.py")
    (pkg / "cli.py").write_text(
        "import json, os, sys\n"
        "def main(argv):\n"
        "    print(json.dumps({'python': sys.executable, 'args': argv, 'leaked': 'BR_PLC_ARGV' in os.environ}))\n"
        "    return int(argv[1]) if argv[:1] == ['exit'] else 0\n",
        encoding="utf-8",
    )


def _run_raw(launcher: Path, raw_args: str, env: dict[str, str]) -> dict[str, object]:
    """Run the launcher with an unmodified argument string (no list2cmdline quoting)."""
    proc = subprocess.run(
        f'cmd.exe /d /s /c ""{launcher}" {raw_args}"', env=env, capture_output=True, text=True, timeout=30
    )
    assert proc.returncode == 0 and not proc.stderr, proc.stderr
    return json.loads(proc.stdout)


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

    def test_arguments_match_direct_command_line(self) -> None:
        cases = [
            "",
            "var read A",
            '"a b" c',
            '"x=1 & 2" y',
            'v="a b"',
            '"a|b<c>d"',
            '"a^b" a^^b',
            '""',
            '"" x',
            '"C:\\dir with sp\\\\" z',
            'v=\\"q\\"',
            '"a""b" c',
            '"a"""b c',
            "x=100%",
            '"中文 值" é',
            "a  b ",
            '"a!b" c!',
            '"(x)" y)',
            "a,b;c=d",
            " ".join(f"Task:gPerf.Values[{i}]" for i in range(100)),
        ]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            launcher = root / "plc-cli.cmd"
            shutil.copy2(LAUNCHER_SRC, launcher)
            _make_stub_package(root)
            # Reference: the same raw string passed on python's own command line via %*.
            direct = root / "direct.cmd"
            direct.write_text(
                f'@echo off\nsetlocal\nset "PYTHONPATH={root}\\src"\n"{sys.executable}" -m br_plc_toolchain %*\n',
                encoding="utf-8",
            )
            env = dict(os.environ)
            env["BR_PLC_ARGV"] = "stale value"  # must be overwritten or ignored
            for raw in cases:
                with self.subTest(raw=raw[:60]):
                    got = _run_raw(launcher, raw, env)
                    clean = {k: v for k, v in env.items() if k != "BR_PLC_ARGV"}
                    self.assertEqual(got["args"], _run_raw(direct, raw, clean)["args"])
                    self.assertFalse(got["leaked"])

    def test_launcher_uses_crlf(self) -> None:
        # With LF endings cmd.exe can fail to find labels, depending on their byte offset.
        data = LAUNCHER_SRC.read_bytes()
        self.assertEqual(data.count(b"\n"), data.count(b"\r\n"))

    def test_exit_code_is_forwarded(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            launcher = root / "plc-cli.cmd"
            shutil.copy2(LAUNCHER_SRC, launcher)
            _make_stub_package(root)
            for code in (0, 1, 5):
                self.assertEqual(_run_cmd(launcher, ["exit", str(code)], dict(os.environ)).returncode, code)

    def test_unsuitable_first_python_falls_through_to_next_on_path(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            launcher = root / "plc-cli.cmd"
            shutil.copy2(LAUNCHER_SRC, launcher)
            _make_stub_package(root)
            bad = root / "bad"
            bad.mkdir()
            # A real executable that fails the version check.
            shutil.copy2(Path(SYSTEM32) / "where.exe", bad / "python.exe")
            env = dict(os.environ)
            env["PATH"] = f"{bad};{Path(sys.base_prefix)};{SYSTEM32}"
            proc = _run_cmd(launcher, ["ok"], env)
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            out = json.loads(proc.stdout)
            self.assertEqual(Path(out["python"]).resolve(), (Path(sys.base_prefix) / "python.exe").resolve())

    def test_startup_does_not_import_heavy_extension_modules(self) -> None:
        code = (
            "import sys; from br_plc_toolchain.cli import build_parser; build_parser(); "
            "print([m for m in ('ftplib', 'ssl', 'statistics') if m in sys.modules])"
        )
        env = dict(os.environ, PYTHONPATH=str(REPO_ROOT / "src"))
        proc = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.stdout.strip(), "[]", msg=proc.stderr)


if __name__ == "__main__":
    unittest.main()
