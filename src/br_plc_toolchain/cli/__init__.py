"""Public thin CLI for br-plc-toolchain."""

from .app import main, run_cli
from .exit_codes import (
    EXIT_CONFLICT,
    EXIT_DAEMON,
    EXIT_ERROR,
    EXIT_OK,
    EXIT_POLICY,
    EXIT_TIMEOUT,
    EXIT_VALIDATION,
    exit_code_for_payload,
)
from .skill_installer import AGENT_SKILL_TARGETS, install_skill

__all__ = [
    "AGENT_SKILL_TARGETS",
    "EXIT_CONFLICT",
    "EXIT_DAEMON",
    "EXIT_ERROR",
    "EXIT_OK",
    "EXIT_POLICY",
    "EXIT_TIMEOUT",
    "EXIT_VALIDATION",
    "exit_code_for_payload",
    "install_skill",
    "main",
    "run_cli",
]
