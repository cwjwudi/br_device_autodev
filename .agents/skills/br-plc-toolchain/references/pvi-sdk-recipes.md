# PviClient Python SDK Recipes

Use the public `PviClient` SDK when a workflow requires multi-step closed-loop orchestration (*write command -> wait condition -> staged high-density tracing -> transition assertions*), >128 variable reads, or automated regression scripts.

Run scripts with the toolchain's `.venv/Scripts/python.exe` (with `PYTHONPATH=<TOOLCHAIN_ROOT>\src` if not editable-installed; see `references/local-toolchain.md` in downstream projects).

## Standard Closed-Loop Template

```python
from br_plc_toolchain import PviClient

with PviClient.from_project(r"C:\path\to\project", target="arsim") as plc:
    plc.discover()
    trace = plc.start_trace(["Main:eState", "gAlive"], duration_seconds=10, interval_ms=20)
    plc.write("Main:bStart", True, execute=True)
    plc.wait_until("Main:eState", lambda v: v == 3, timeout_s=5.0, interval_s=0.05)
    summary = plc.stop_trace(trace["trace_id"])
    data = plc.read_trace(trace["trace_id"], max_samples=1000)
    print(summary["trace_file"], summary["actual_interval_ms"], summary["dropped_samples"])
```

## Large Snapshots & Batch Writes

- **>128 variables**: `plc.read_chunked(variables)` or `plc.read_many(variables, chunked=True)`.
- **Structure expansion & snapshot**: `plc.expand_variable("Main:stCtrl", max_depth=3)` or `plc.read_structure("Main:stCtrl")`.
- **Policy-checked batch writes**: `plc.write_many({"Main:bStart": True, "Main:nSpeed": 1200}, execute=True)` — runs preflight `RuntimePolicy` checks on every item before writing and performs unified readback verification.
- **Controlled restart**: `plc.restart(mode="warm", execute=True)` (blocked on `production`).

## Post-Mortem Trace Analysis (`var/traces/*.jsonl`)

For large traces, inspect `summary["trace_file"]` directly with a read-only Python script:
- Line 1 is a JSON header (`kind == "header"`, containing `variables`, `types`, `requested_interval_ms`, `started_at`).
- Subsequent lines are sample records (`t_ms`, `values` aligned to `variables`) suitable for computing state transition timelines, dropped-sample intervals, and timing jitter.

## Isolation Reminder

- A standalone `PviClient` script owns its own persistent PVI worker and closes it automatically when exiting `with PviClient...:` — it does **not** share in-memory handles with the CLI daemon or MCP server.
- **Never** import private internals from `tools.mcp_server.toolchain`.
