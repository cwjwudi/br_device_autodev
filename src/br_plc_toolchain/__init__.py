"""B&R PLC automation toolchain."""

from .backends.pvi import PviSessionManager, PviTarget, SubprocessPviWorker, VariableRef, parse_variable_ref
from .client import PviClient
from .project import inspect_project
from .services import (
    CoTraceClient,
    CoTraceSpec,
    PviTraceError,
    RingBufferCollector,
    RingBufferSpec,
    RuntimePviService,
    TraceManager,
    parse_cotrace_csv,
)
from .testing import ScenarioContext, ScenarioRunner

__version__ = "0.21.0a2"

__all__ = [
    "__version__",
    "CoTraceClient",
    "CoTraceSpec",
    "PviClient",
    "RingBufferCollector",
    "RingBufferSpec",
    "RuntimePviService",
    "ScenarioContext",
    "ScenarioRunner",
    "TraceManager",
    "PviTraceError",
    "PviSessionManager",
    "PviTarget",
    "SubprocessPviWorker",
    "VariableRef",
    "parse_cotrace_csv",
    "parse_variable_ref",
    "inspect_project",
]
