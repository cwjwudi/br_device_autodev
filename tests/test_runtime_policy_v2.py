"""Phase 4 unit tests for decoupled role ceiling, per-target pvi override, and immutable Safety guardrails."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from br_plc_toolchain.config.loader import create_ephemeral_target_config, load_project_config
from br_plc_toolchain.policy.runtime import (
    RuntimePolicy,
    matches_immutable_safety_pattern,
    pvi_write_error,
    resolve_effective_pvi,
)


def _authorize(
    *,
    ip: str,
    role: str | None,
    variable: str,
    project_config: dict | None = None,
    name: str | None = None,
    execute: bool = True,
    writable: bool = True,
):
    cfg = create_ephemeral_target_config(
        ip=ip,
        name=name,
        declared_role=role,
        project_config=project_config,
    )
    return RuntimePolicy().authorize_write(
        config=cfg,
        variable=variable,
        current_value=0,
        requested_value=1,
        writable=writable,
        execute=execute,
        session_valid=False,
    )


def test_arsim_default_unconfigured_pvi_allows_normal_variables() -> None:
    dec = _authorize(ip="127.0.0.1", role="arsim", variable="Main:bStart", project_config={})
    assert dec.allowed


def test_arsim_explicit_whitelist_is_strictly_enforced() -> None:
    proj = {"pvi": {"write_policy": "whitelist", "write_whitelist": ["Main:bStart"]}}
    assert _authorize(ip="127.0.0.1", role="arsim", variable="Main:bStart", project_config=proj).allowed
    denied = _authorize(ip="127.0.0.1", role="arsim", variable="Main:Other", project_config=proj)
    assert not denied.allowed
    assert "whitelist" in denied.reasons[0].lower()


def test_arsim_explicit_empty_whitelist_is_denied_with_guidance() -> None:
    proj = {"pvi": {"write_policy": "whitelist", "write_whitelist": []}}
    denied = _authorize(ip="127.0.0.1", role="arsim", variable="Main:bStart", project_config=proj)
    assert not denied.allowed
    assert "allow_all" in denied.reasons[0]


def test_arsim_allow_all_and_blacklist() -> None:
    allow_proj = {"pvi": {"write_policy": "allow_all"}}
    assert _authorize(ip="127.0.0.1", role="arsim", variable="Main:AnyVar", project_config=allow_proj).allowed

    bl_proj = {"pvi": {"write_policy": "blacklist", "write_blacklist": ["Main:Secret*"]}}
    assert _authorize(ip="127.0.0.1", role="arsim", variable="Main:Normal", project_config=bl_proj).allowed
    assert not _authorize(ip="127.0.0.1", role="arsim", variable="Main:SecretKey", project_config=bl_proj).allowed


@pytest.mark.parametrize("role,ip", [
    ("dedicated_test_plc", "192.0.2.10"),
    ("production", "192.0.2.20"),
    ("unregistered", "192.0.2.30"),
])
def test_allow_all_is_rejected_for_non_arsim_roles(role: str, ip: str) -> None:
    proj = {"pvi": {"write_policy": "allow_all"}}
    dec = _authorize(ip=ip, role=role, variable="Main:bStart", project_config=proj)
    assert not dec.allowed


@pytest.mark.parametrize("role,ip,policy_cfg", [
    ("arsim", "127.0.0.1", {"write_policy": "allow_all"}),
    ("arsim", "127.0.0.1", {"write_policy": "whitelist", "write_whitelist": ["*"]}),
    ("arsim", "127.0.0.1", {"write_policy": "blacklist", "write_blacklist": []}),
    ("dedicated_test_plc", "192.0.2.10", {"write_policy": "whitelist", "write_whitelist": ["*"]}),
    ("dedicated_test_plc", "192.0.2.10", {"write_policy": "blacklist", "write_blacklist": []}),
    ("production", "192.0.2.20", {"write_policy": "whitelist", "write_whitelist": ["*"]}),
])
@pytest.mark.parametrize("variable", [
    "Safety:Enable",
    "Main:gSafeIoOut",
    "Main:physicalIoOut",
    "Main:gIoMapCtrl",
    "IOModule:Ch01",
])
def test_immutable_safety_guardrail_blocks_all_roles_and_policies(
    role: str, ip: str, policy_cfg: dict, variable: str
) -> None:
    assert matches_immutable_safety_pattern(variable)
    dec = _authorize(ip=ip, role=role, variable=variable, project_config={"pvi": policy_cfg})
    assert not dec.allowed


def test_per_target_pvi_overrides_top_level_pvi() -> None:
    proj = {
        "pvi": {
            "enabled": True,
            "write_policy": "whitelist",
            "write_whitelist": ["TestHarness:Input"],
        },
        "targets": {
            "arsim": {
                "ip": "127.0.0.1",
                "role": "arsim",
                "pvi": {"write_policy": "allow_all"},
            },
            "test_plc": {
                "ip": "192.0.2.10",
                "role": "dedicated_test_plc",
                "pvi": {
                    "write_policy": "whitelist",
                    "write_whitelist": ["Main:AllowedOnlyOnPlc"],
                },
            },
        },
    }
    assert resolve_effective_pvi(proj, target_name="arsim")["write_policy"] == "allow_all"
    assert resolve_effective_pvi(proj, target_name="test_plc")["write_whitelist"] == ["Main:AllowedOnlyOnPlc"]

    # ARsim uses target-level allow_all override
    assert _authorize(
        ip="127.0.0.1", name="arsim", role="arsim", variable="Main:Anything", project_config=proj
    ).allowed
    # Physical test PLC uses its own target-level whitelist
    assert _authorize(
        ip="192.0.2.10", name="test_plc", role="dedicated_test_plc",
        variable="Main:AllowedOnlyOnPlc", project_config=proj,
    ).allowed
    assert not _authorize(
        ip="192.0.2.10", name="test_plc", role="dedicated_test_plc",
        variable="TestHarness:Input", project_config=proj,
    ).allowed


def test_loader_validates_per_target_pvi_and_rejects_allow_all_on_physical_plc(tmp_path: Path) -> None:
    apj = tmp_path / "Demo.apj"
    apj.write_text("<Project />", encoding="utf-8")

    valid_cfg = {
        "project_path": "Demo.apj",
        "config": "Sim",
        "toolchain": "as6_default",
        "target": "arsim",
        "targets": {
            "arsim": {"ip": "127.0.0.1", "role": "arsim", "pvi": {"write_policy": "allow_all"}},
            "test_plc": {
                "ip": "192.0.2.10",
                "role": "dedicated_test_plc",
                "strict_download_check": True,
                "pvi": {"write_policy": "whitelist", "write_whitelist": ["Main:Flag"]},
            },
        },
    }
    cfg_path = tmp_path / "br-auto-dev.json"
    cfg_path.write_text(json.dumps(valid_cfg), encoding="utf-8")
    loaded, loaded_path = load_project_config(str(tmp_path))
    assert loaded_path == cfg_path.resolve()
    assert loaded["targets"]["arsim"]["pvi"]["write_policy"] == "allow_all"

    # Non-arsim target inheriting or declaring allow_all must be rejected at load time
    bad_cfg = {
        **valid_cfg,
        "targets": {
            "arsim": {"ip": "127.0.0.1", "role": "arsim"},
            "test_plc": {
                "ip": "192.0.2.10",
                "role": "dedicated_test_plc",
                "pvi": {"write_policy": "allow_all"},
            },
        },
    }
    cfg_path.write_text(json.dumps(bad_cfg), encoding="utf-8")
    with pytest.raises(ValueError, match="allow_all"):
        load_project_config(str(tmp_path))

    # Direct pvi_write_error check with production role
    assert pvi_write_error(valid_cfg, "production", "Main:Flag", execute=True, writable=True) is not None
