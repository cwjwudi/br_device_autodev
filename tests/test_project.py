"""Unit tests for Stage 3 project discovery and br-auto-dev.json parsing."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from br_plc_toolchain.errors import PlcError
from br_plc_toolchain.project import (
    find_cpu_dir,
    load_project,
    normalize_as_version,
    read_simulation_ip,
    resolve_config,
    resolve_target,
    ruc_package_path,
)


def _make_fake_project(
    base: Path,
    *,
    apj_name: str = "demo.apj",
    header: str = '<?AutomationStudio Version="6.7.0.187" WorkingVersion="6.5"?>',
    configs: list[str] = ("Config1",),
    cpu_map: dict[str, str] | None = None,
    last_user: str | None = None,
    hw_sim_ip: dict[str, str] | None = None,
    br_auto_dev: dict | None = None,
) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    (base / apj_name).write_text(f"{header}\n<Project/>\n", encoding="utf-8")
    phys = base / "Physical"
    phys.mkdir(exist_ok=True)
    objs = "\n".join(f'    <Object Type="Configuration">{c}</Object>' for c in configs)
    (phys / "Physical.pkg").write_text(
        f'<?xml version="1.0" encoding="utf-8"?><Physical><Objects>\n{objs}\n</Objects></Physical>\n',
        encoding="utf-8",
    )
    for c in configs:
        cdir = phys / c
        cdir.mkdir(exist_ok=True)
        cpu = (cpu_map or {}).get(c, "PC")
        (cdir / cpu).mkdir(exist_ok=True)
        (cdir / cpu / "Cpu.pkg").write_text("<Cpu/>\n", encoding="utf-8")
        if hw_sim_ip and c in hw_sim_ip:
            (cdir / "Hardware.hw").write_text(
                f'<Hardware><Module Name="{cpu}"><Parameter ID="SimulationIPAddress" Value="{hw_sim_ip[c]}"/></Module></Hardware>\n',
                encoding="utf-8",
            )
    if last_user:
        (base / "LastUser.set").write_text(
            f'<UserSettings><ConfigurationManager ActiveConfigurationName="{last_user}"/></UserSettings>\n',
            encoding="utf-8",
        )
    if br_auto_dev is not None:
        (base / "br-auto-dev.json").write_text(json.dumps(br_auto_dev), encoding="utf-8")
    return base


class TestProject(unittest.TestCase):
    def test_discover_upward_and_as6(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = _make_fake_project(Path(td) / "proj")
            nested = root / "Logical" / "Sub"
            nested.mkdir(parents=True)
            proj = load_project(cwd=nested)
            self.assertEqual(proj.family, "AS6")
            self.assertEqual(proj.as_version, "6.5")
            self.assertEqual(proj.pvi_family, 6)
            self.assertEqual(proj.configs, ("Config1",))
            cfg = resolve_config(proj)
            self.assertEqual(cfg, "Config1")
            self.assertEqual(find_cpu_dir(proj.root, cfg), "PC")
            self.assertEqual(
                ruc_package_path(proj.root, cfg, "PC"),
                proj.root / "Binaries" / "Config1" / "PC" / "RUCPackage" / "RUCPackage.zip",
            )

    def test_config_resolution_priority(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = _make_fake_project(
                Path(td) / "proj",
                header='<?AutomationStudio Version="4.12.6.106"?>',
                configs=["C1", "C2"],
                last_user="C1",
                br_auto_dev={"config": "C2"},
            )
            proj = load_project(root)
            self.assertEqual(proj.family, "AS4")
            self.assertEqual(proj.as_version, "4.12")
            self.assertEqual(resolve_config(proj, cli_config="C1"), "C1")
            self.assertEqual(resolve_config(proj), "C2")

    def test_config_required_when_ambiguous(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = _make_fake_project(Path(td) / "proj", configs=["C1", "C2"])
            proj = load_project(root)
            with self.assertRaises(PlcError) as ctx:
                resolve_config(proj)
            self.assertEqual(ctx.exception.code, "CONFIG_REQUIRED")
            self.assertIn("C1", ctx.exception.hint or "")

    def test_multiple_apj_raises_usage(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = _make_fake_project(Path(td) / "proj")
            (root / "second.apj").write_text('<?AutomationStudio Version="6.5"?>', encoding="utf-8")
            with self.assertRaises(PlcError) as ctx:
                load_project(root)
            self.assertEqual(ctx.exception.code, "USAGE")

    def test_legacy_br_auto_dev_compat(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = _make_fake_project(
                Path(td) / "proj",
                br_auto_dev={
                    "target": "bench",
                    "pvi": {"write_policy": "blacklist", "write_blacklist": ["TopBlk*"]},
                    "targets": {
                        "bench": {
                            "ip": "192.168.0.10",
                            "role": "dedicated_test_plc",
                            "allow_auto_download": True,
                            "pvi": {"write_whitelist": ["Allowed*"]},
                        }
                    },
                },
            )
            proj = load_project(root)
            t = resolve_target(proj)
            self.assertEqual(t.role, "test")
            self.assertTrue(t.allow_write)
            self.assertTrue(t.allow_download)
            self.assertIn("TopBlk*", t.write_blacklist)
            self.assertIn("Allowed*", t.write_whitelist)

    def test_ip_override_and_as4_sim_ip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = _make_fake_project(
                Path(td) / "proj",
                header='<?AutomationStudio Version="4.12.6.106"?>',
                configs=["cp1586"],
                hw_sim_ip={"cp1586": "127.0.0.3"},
            )
            proj = load_project(root)
            self.assertEqual(read_simulation_ip(proj.root, "cp1586"), "127.0.0.3")
            t_default = resolve_target(proj, config="cp1586")
            self.assertEqual(t_default.ip, "127.0.0.3")
            self.assertEqual(t_default.role, "arsim")

            t_ext = resolve_target(proj, cli_ip="192.0.2.10")
            self.assertEqual(t_ext.role, "unknown")
            t_lo = resolve_target(proj, cli_ip="127.0.0.5")
            self.assertEqual(t_lo.role, "arsim")

    def test_pc_any_arsim_ip_comes_from_if3(self) -> None:
        def hw_ip(module_body: str) -> str:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                cfg_dir = root / "Physical" / "Config1"
                cfg_dir.mkdir(parents=True)
                (cfg_dir / "Hardware.hw").write_text(
                    '<Hardware xmlns="http://br-automation.co.at/AS/Hardware">'
                    f'<Module Name="PC" Type="PC_any" Version="1.1.1.0">{module_body}</Module></Hardware>',
                    encoding="utf-8",
                )
                return read_simulation_ip(root, "Config1")

        sim_param = '<Parameter ID="SimulationIPAddress" Value="127.0.0.4" />'
        if3 = '<Connector Name="IF3"><Parameter ID="InternetAddress" Value="127.0.0.4" /></Connector>'
        self.assertEqual(hw_ip(if3 + sim_param), "127.0.0.4")
        self.assertEqual(hw_ip(if3), "127.0.0.4")
        # SimulationIPAddress alone does not move a PC_any ARsim off the IF3 default
        self.assertEqual(hw_ip(sim_param), "127.0.0.1")
        self.assertEqual(hw_ip('<Connector Name="IF3" />' + sim_param), "127.0.0.1")
        # PC_any on AR Windows uses SimulationIPAddress
        self.assertEqual(hw_ip('<Parameter ID="AutomationRuntime" Value="AR010" />' + if3.replace("127.0.0.4", "127.0.0.9") + sim_param), "127.0.0.4")

    def test_as410_version_detection_and_normalization(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = _make_fake_project(
                Path(td) / "proj410",
                header='<?AutomationStudio Version="4.10.2.37" WorkingVersion="4.10"?>',
            )
            proj = load_project(root)
            self.assertEqual(proj.family, "AS4")
            self.assertEqual(proj.pvi_family, 4)
            self.assertEqual(proj.as_version, "4.10")

        self.assertEqual(normalize_as_version("4.10.2.37"), "4.10")
        self.assertEqual(normalize_as_version("AS410"), "4.10")
        self.assertEqual(normalize_as_version("412"), "4.12")
        self.assertEqual(normalize_as_version("6.5"), "6.5")
        with self.assertRaises(PlcError) as ctx:
            normalize_as_version("invalid")
        self.assertEqual(ctx.exception.code, "USAGE")


if __name__ == "__main__":
    unittest.main()
