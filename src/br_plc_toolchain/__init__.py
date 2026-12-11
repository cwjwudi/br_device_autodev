"""B&R PLC automation toolchain."""

from .backends.pvi import PviSessionManager, PviTarget, SubprocessPviWorker, VariableRef, parse_variable_ref
from .client import PviClient
from .project import inspect_project
from .services import PviTraceError, RingBufferCollector, RingBufferSpec, RuntimePviService, TraceManager
from .testing import ScenarioContext, ScenarioRunner

__version__ = "0.21.0a1"

__all__ = [
    "__version__",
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
    "parse_variable_ref",
    "inspect_project",
]
