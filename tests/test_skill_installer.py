from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from br_plc_toolchain.cli import EXIT_OK, EXIT_VALIDATION, install_skill, run_cli  # noqa: E402


class SkillInstallerTests(unittest.TestCase):
    def test_skill_md_is_concise_and_cli_first(self) -> None:
        skill_dir = REPO_ROOT / ".agents" / "skills" / "br-plc-toolchain"
        skill_md = skill_dir / "SKILL.md"
        self.assertTrue(skill_md.is_file())
        text = skill_md.read_text(encoding="utf-8")
        lines = text.splitlines()

        # Frontmatter & concise size budget
        self.assertTrue(text.startswith("---\nname: br-plc-toolchain\n"))
        self.assertLessEqual(len(lines), 95, f"SKILL.md should stay concise (got {len(lines)} lines)")

        # CLI-first & PviClient SDK & safety rules preserved
        self.assertIn("plc-cli", text)
        self.assertIn("PviClient", text)
        self.assertIn("tools.mcp_server.toolchain", text)
        self.assertIn("br-auto-dev.json", text)
        self.assertIn("production", text)

        # All referenced docs exist
        for ref_name in ("cli-commands.md", "pvi-sdk-recipes.md", "safety-and-policy.md"):
            self.assertTrue((skill_dir / "references" / ref_name).is_file(), ref_name)

    def test_install_skill_populates_all_agent_directories_and_wrapper(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "p101_inmay_at"
            project_dir.mkdir()

            code, payload, _ = run_cli([
                "install-skill",
                "--project-dir", str(project_dir),
                "--json",
            ])
            self.assertEqual(code, EXIT_OK, payload)
            self.assertTrue(payload["ok"])
            self.assertEqual(len(payload["installed"]), 4)

            for rel in (
                ".agents/skills/br-plc-toolchain",
                ".gemini/skills/br-plc-toolchain",
                ".codex/skills/br-plc-toolchain",
                ".cursor/skills/br-plc-toolchain",
            ):
                dest = project_dir / rel
                self.assertTrue((dest / "SKILL.md").is_file(), dest)
                self.assertTrue((dest / "references" / "cli-commands.md").is_file(), dest)
                self.assertTrue((dest / "references" / "local-toolchain.md").is_file(), dest)
                wrapper = dest / "scripts" / "plc-cli.cmd"
                self.assertTrue(wrapper.is_file(), wrapper)
                self.assertIn(str(REPO_ROOT.resolve()), wrapper.read_text(encoding="utf-8"))

            # Re-installing without --force skips existing and returns exit code 2
            code2, payload2, _ = run_cli([
                "install-skill",
                "--project-dir", str(project_dir),
                "--json",
            ])
            self.assertEqual(code2, EXIT_VALIDATION, payload2)
            self.assertFalse(payload2["ok"])
            self.assertEqual(len(payload2["skipped"]), 4)

            # Selective --force succeeds
            res = install_skill(project_dir, targets=["agents", "cursor"], force=True)
            self.assertTrue(res["ok"])
            self.assertEqual([item["agent"] for item in res["installed"]], ["agents", "cursor"])

    def test_install_skill_dry_run_does_not_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "data_collector_runtime_as"
            project_dir.mkdir()
            res = install_skill(project_dir, dry_run=True)
            self.assertTrue(res["ok"])
            self.assertFalse((project_dir / ".agents").exists())


if __name__ == "__main__":
    unittest.main()
