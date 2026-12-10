"""Phase 4 unit tests for physical PLC tiered download timeouts and strict safety guardrails."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "tools" / "mcp_server"))

import download  # noqa: E402
from handlers import download as download_handler  # noqa: E402


def _make_project(tmp_path: Path, *, targets: dict, download_cfg: dict | None = None) -> Path:
    apj = tmp_path / "Demo.apj"
    apj.write_text("<Project />", encoding="utf-8")
    payload: dict = {
        "project_path": "Demo.apj",
        "config": "PhysicalConfig",
        "toolchain": "as6_default",
        "target": next(iter(targets.keys())),
        "targets": targets,
    }
    if download_cfg is not None:
        payload["download"] = download_cfg
    (tmp_path / "br-auto-dev.json").write_text(json.dumps(payload), encoding="utf-8")
    return apj


def test_physical_plc_download_timeout_budget() -> None:
    # Default physical timeout is 180s; ARsim remains 60s
    assert download.download_timeout({}, None, target_role="arsim") == 60
    assert download.download_timeout({}, None, target_role="dedicated_test_plc") == 180
    assert download.download_timeout({}, 240, target_role="dedicated_test_plc") == 180
    assert download.download_timeout({}, 90, target_role="dedicated_test_plc") == 90

    # Project can tune physical_timeout_seconds in 30..300
    proj_300 = {"download": {"physical_timeout_seconds": 300}}
    assert download.download_timeout(proj_300, None, target_role="dedicated_test_plc") == 300
    assert download.download_timeout(proj_300, 250, target_role="dedicated_test_plc") == 250

    for bad in (29, 301, True, "180"):
        with pytest.raises(ValueError, match="physical_timeout_seconds"):
            download.download_timeout({"download": {"physical_timeout_seconds": bad}}, None, target_role="dedicated_test_plc")


def test_bypass_download_safety_permanently_denied_for_physical_plc(tmp_path: Path) -> None:
    apj = _make_project(
        tmp_path,
        targets={
            "test_plc": {
                "ip": "192.0.2.10",
                "role": "dedicated_test_plc",
                "allow_auto_download": True,
            }
        },
    )
    with patch("toolchain.run_plc_toolchain") as run_mock:
        res_check = download_handler.plc_check_download(
            {"project_path": str(apj), "target": "test_plc", "bypass_download_safety": True}
        )
        res_dl = download_handler.plc_download_ruc(
            {"project_path": str(apj), "target": "test_plc", "bypass_download_safety": True, "execute": True}
        )
    run_mock.assert_not_called()
    assert not res_check["ok"] and res_check["error_code"] == "POLICY_DENIED"
    assert not res_dl["ok"] and res_dl["error_code"] == "POLICY_DENIED"


def test_production_role_permanently_denied_for_check_and_download(tmp_path: Path) -> None:
    apj = _make_project(
        tmp_path,
        targets={
            "prod_plc": {
                "ip": "192.0.2.99",
                "role": "production",
                "allow_auto_download": True,
            }
        },
    )
    with patch("toolchain.run_plc_toolchain") as run_mock:
        res_check = download_handler.plc_check_download(
            {"project_path": str(apj), "target": "prod_plc"}
        )
        res_dl = download_handler.plc_download_ruc(
            {"project_path": str(apj), "target": "prod_plc", "execute": True}
        )
    run_mock.assert_not_called()
    assert not res_check["ok"] and res_check["error_code"] == "POLICY_DENIED"
    assert not res_dl["ok"] and res_dl["error_code"] == "POLICY_DENIED"


def test_strict_download_check_defaults_true_for_physical_plc_and_propagates(tmp_path: Path) -> None:
    apj = _make_project(
        tmp_path,
        targets={
            "test_plc": {
                "ip": "192.0.2.10",
                "role": "dedicated_test_plc",
                "allow_auto_download": True,
            }
        },
        download_cfg={"physical_timeout_seconds": 240},
    )
    with patch("toolchain.run_plc_toolchain", return_value={"ok": True}) as run_mock:
        download_handler.plc_check_download({"project_path": str(apj), "target": "test_plc"})
        assert run_mock.call_args.kwargs["strict_download_check"] is True

        download_handler.plc_download_ruc(
            {"project_path": str(apj), "target": "test_plc", "execute": True}
        )
        assert run_mock.call_args.kwargs["strict_download_check"] is True
        assert run_mock.call_args.kwargs["timeout_seconds"] == 240


def test_powershell_enforces_strict_download_check_for_physical_plc() -> None:
    script = (REPO_ROOT / "tools" / "plc_toolchain.ps1").read_text(encoding="utf-8-sig")
    assert '[string]$StrictDownloadCheck = ""' in script
    assert '$targetRole -eq "dedicated_test_plc"' in script
    assert '$relaxCompatibility = [bool]($isArsimTarget -or ($targetRole -eq "dedicated_test_plc" -and -not $strictCheck))' in script
    assert 'if ($relaxCompatibility)' in script
    assert 'strict_download_check = $strictCheck' in script
