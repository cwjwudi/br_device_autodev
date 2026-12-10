"""Runtime variable access decisions with immutable safety rules."""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass
from typing import Any

from br_plc_toolchain.backends.pvi.values import values_equal


VALID_WRITE_POLICIES = ("whitelist", "blacklist", "allow_all")
IMMUTABLE_SAFETY_PATTERNS = (
    "*safety*",
    "*safeio*",
    "*physicalio*",
    "*iomap*",
    "iomodule:*",
)


def matches_immutable_safety_pattern(variable: str) -> bool:
    """Return True if variable matches an immutable Safety / physical I/O guardrail."""
    lowered = str(variable or "").strip().lower()
    if not lowered:
        return False
    return any(fnmatch.fnmatchcase(lowered, pattern) for pattern in IMMUTABLE_SAFETY_PATTERNS)


def resolve_effective_pvi(
    config: dict[str, Any],
    *,
    target_name: str | None = None,
) -> dict[str, Any]:
    """Resolve effective PVI settings by merging top-level `pvi` with `targets.<name>.pvi`."""
    top_pvi = config.get("pvi")
    effective: dict[str, Any] = dict(top_pvi) if isinstance(top_pvi, dict) else {}

    resolved_name = str(target_name or "").strip()
    if not resolved_name:
        target_field = config.get("target")
        if isinstance(target_field, dict):
            resolved_name = str(target_field.get("name") or "").strip()
        elif isinstance(target_field, str):
            resolved_name = target_field.strip()

    targets = config.get("targets")
    if resolved_name and isinstance(targets, dict):
        target_cfg = targets.get(resolved_name)
        if isinstance(target_cfg, dict) and isinstance(target_cfg.get("pvi"), dict):
            effective.update(target_cfg["pvi"])

    target_field = config.get("target")
    if isinstance(target_field, dict) and isinstance(target_field.get("pvi"), dict):
        effective.update(target_field["pvi"])

    return effective


def pvi_write_error(
    config: dict[str, Any],
    role: str,
    variable: str,
    *,
    execute: bool,
    writable: bool,
    target_name: str | None = None,
) -> str | None:
    pvi = resolve_effective_pvi(config, target_name=target_name)
    if pvi.get("enabled") is False:
        return "PVI is disabled"
    normalized_role = str(role or "unregistered").strip().lower()
    if normalized_role == "production":
        return "Production writes are permanently denied"
    if matches_immutable_safety_pattern(variable):
        return (
            f"POLICY_DENIED: Variable '{variable}' matches an immutable Safety/physical I/O guardrail "
            "and cannot be written under any role or write_policy"
        )
    if not execute:
        return "Variable writes require execute=true"
    if not writable:
        return "PVI reports the variable is not writable"
    if normalized_role not in ("arsim", "dedicated_test_plc"):
        return f"Target role '{normalized_role}' does not permit PVI writes"

    explicit_mode = pvi.get("write_policy")
    if explicit_mode is None:
        has_whitelist = isinstance(pvi.get("write_whitelist"), list) and len(pvi["write_whitelist"]) > 0
        has_blacklist = isinstance(pvi.get("write_blacklist"), list) and len(pvi["write_blacklist"]) > 0
        if normalized_role == "arsim" and not has_whitelist and not has_blacklist:
            mode = "allow_all"
        elif has_blacklist and not has_whitelist:
            mode = "blacklist"
        else:
            mode = "whitelist"
    else:
        mode = explicit_mode

    if mode == "allow_all":
        if normalized_role != "arsim":
            return "PVI write_policy 'allow_all' is only permitted for ARsim targets"
        return None
    if mode not in ("whitelist", "blacklist"):
        return "Invalid PVI write policy"

    entries = pvi.get("write_whitelist" if mode == "whitelist" else "write_blacklist", [])
    if not isinstance(entries, list):
        return "PVI write policy entries must be a list"
    names = []
    for entry in entries:
        if isinstance(entry, str):
            names.append(entry)
        elif isinstance(entry, dict) and isinstance(entry.get("name"), str):
            names.append(f"{entry['task']}:{entry['name']}" if entry.get("task") else entry["name"])
        elif isinstance(entry, dict) and isinstance(entry.get("variable"), str):
            names.append(entry["variable"])
        else:
            return "Invalid PVI write policy entry"

    if mode == "whitelist" and not names:
        if normalized_role == "arsim":
            return (
                "ARsim write_whitelist is empty; set pvi.write_policy to 'allow_all' or 'blacklist', "
                "or add allowed variables to write_whitelist"
            )
        return "Variable is not in the PVI write whitelist"

    var = variable.lower()
    matched = any(
        fnmatch.fnmatchcase(var, name.lower())
        or var.startswith(name.lower() + ".")
        or var.startswith(name.lower() + "[")
        for name in names
    )
    if mode == "whitelist" and not matched:
        return "Variable is not in the PVI write whitelist"
    if mode == "blacklist" and matched:
        return "Variable matches the PVI write blacklist"
    return None


class AccessDenied(PermissionError):
    pass


@dataclass(frozen=True, slots=True)
class AccessDecision:
    allowed: bool
    operation: str
    risk: str
    reasons: tuple[str, ...]
    requires_session: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "operation": self.operation,
            "risk": self.risk,
            "reasons": list(self.reasons),
            "requires_session": self.requires_session,
        }


class RuntimePolicy:
    def authorize_read(self, *, config: dict[str, Any], variable: str) -> AccessDecision:
        pvi = resolve_effective_pvi(config)
        if pvi.get("enabled") is False:
            return AccessDecision(False, "read", "denied", ("PVI is disabled",))
        return AccessDecision(True, "read", "readonly", ("PVI reads are enabled",))

    def authorize_write(
        self,
        *,
        config: dict[str, Any],
        variable: str,
        current_value: Any,
        requested_value: Any,
        writable: bool,
        execute: bool,
        session_valid: bool,
    ) -> AccessDecision:
        target_field = config.get("target")
        role = str((target_field if isinstance(target_field, dict) else {}).get("role") or "unregistered").lower()
        target_name = str((target_field if isinstance(target_field, dict) else {}).get("name") or "") or None
        error = pvi_write_error(
            config,
            role,
            variable,
            execute=execute,
            writable=writable,
            target_name=target_name,
        )
        if error:
            return AccessDecision(False, "write", "denied", (error,))
        same_value = values_equal(current_value, requested_value)
        return AccessDecision(
            True,
            "same_value_write" if same_value else "changed_value_write",
            "low" if same_value else "target_change",
            ("PVI write policy permits the variable",),
        )

    @staticmethod
    def require(decision: AccessDecision) -> None:
        if not decision.allowed:
            raise AccessDenied("; ".join(decision.reasons))
