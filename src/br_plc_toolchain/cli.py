"""CLI command table, argument parsing, output rendering, and dispatch."""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
from typing import Any, Callable

from br_plc_toolchain import __version__
from br_plc_toolchain.errors import PlcError
from br_plc_toolchain.ext import load_extensions


class _CliParser(argparse.ArgumentParser):
    """ArgumentParser that raises PlcError('USAGE') instead of sys.exit(2)."""

    def error(self, message: str) -> None:  # type: ignore[override]
        raise PlcError("USAGE", message)


def split_var_assignment(item: str) -> tuple[str, str]:
    """Split `VAR=VALUE` on the first `=`."""
    if "=" not in item:
        raise PlcError("USAGE", f"Expected VAR=VALUE, got: {item!r}")
    name, raw_value = item.split("=", 1)
    name = name.strip()
    if not name:
        raise PlcError("USAGE", f"Empty variable name in assignment: {item!r}")
    return name, raw_value


def _make_common_parent() -> argparse.ArgumentParser:
    p = _CliParser(add_help=False)
    p.add_argument("-p", "--project", default=argparse.SUPPRESS, help="Project directory or .apj file")
    p.add_argument("--config", default=argparse.SUPPRESS, help="AS configuration name")
    p.add_argument("-t", "--target", default=argparse.SUPPRESS, help="Target name from br-auto-dev.json")
    p.add_argument("--ip", default=argparse.SUPPRESS, help="Ad-hoc target IP address (overrides -t)")
    p.add_argument("--pvi", choices=["4", "6"], default=argparse.SUPPRESS, help="PVI family (4 or 6)")
    p.add_argument("--json", dest="as_json", action="store_true", default=argparse.SUPPRESS, help="Output JSON")
    p.add_argument("--timeout", type=float, default=argparse.SUPPRESS, help="Command timeout in seconds")
    return p


def _stub_handler(command_name: str) -> Callable[[argparse.Namespace], dict[str, Any]]:
    def _run(_args: argparse.Namespace) -> dict[str, Any]:
        raise PlcError("NOT_IMPLEMENTED", f"Command '{command_name}' is not implemented yet")

    return _run


def _try_load_project(args: argparse.Namespace) -> Any:
    from br_plc_toolchain.project import load_project

    try:
        return load_project(args.project)
    except PlcError as exc:
        if exc.code == "PROJECT_NOT_FOUND" and args.project is None:
            return None
        raise


def _resolve_target_for_args(args: argparse.Namespace, *, require_project: bool = False) -> tuple[Any, str | None, Any]:
    from br_plc_toolchain.project import load_project, resolve_config, resolve_target

    proj = load_project(args.project) if require_project else _try_load_project(args)
    cfg = resolve_config(proj, args.config) if (proj is not None and (require_project or args.config)) else args.config
    target = resolve_target(proj, config=cfg, cli_target=args.target, cli_ip=args.ip)
    return proj, cfg, target


def _handle_build(args: argparse.Namespace) -> dict[str, Any]:
    from br_plc_toolchain.build import run_build

    proj, cfg, _ = _resolve_target_for_args(args, require_project=True)
    assert cfg is not None
    return run_build(
        proj,
        cfg,
        rebuild=bool(args.rebuild),
        ruc=bool(args.ruc),
        sim=bool(args.sim),
        as_version=args.as_version,
        timeout=float(args.timeout or 900.0),
        wait_lock=args.wait_lock,
    )


def _resolve_pvi_family_for_args(args: argparse.Namespace, proj: Any) -> int:
    from br_plc_toolchain.toolchain import resolve_pvi_family

    return resolve_pvi_family(args.pvi, proj.pvi_family if proj is not None else None)


def _online_request(pvi_family: int, op: str, target: Any, args_dict: dict[str, Any], timeout: float) -> Any:
    from br_plc_toolchain.toolchain import load_daemon_config

    t_dict = {"ip": target.ip, "port": target.port} if target is not None else None
    if load_daemon_config().no_daemon:
        from br_plc_toolchain.pvi.host import PviHost

        host = PviHost(pvi_family)
        host.start()
        try:
            return host.dispatch(op, t_dict, args_dict, timeout=timeout)
        finally:
            host.close()
    from br_plc_toolchain import daemon

    return daemon.request(pvi_family, op, t_dict, args_dict, timeout=timeout)


def _online_watch(
    pvi_family: int,
    target: Any,
    args_dict: dict[str, Any],
    emit: Callable[[list[dict[str, Any]]], None],
) -> dict[str, Any]:
    from br_plc_toolchain.toolchain import load_daemon_config

    t_dict = {"ip": target.ip, "port": target.port}
    if load_daemon_config().no_daemon:
        from br_plc_toolchain.pvi.host import PviHost

        host = PviHost(pvi_family)
        host.start()
        cancel = threading.Event()
        try:
            return host.watch(t_dict, args_dict, emit, cancel_event=cancel)
        except KeyboardInterrupt:
            cancel.set()
            raise
        finally:
            host.close()
    from br_plc_toolchain import daemon

    return daemon.stream_watch(pvi_family, t_dict, args_dict, emit)


def _handle_daemon_status(_args: argparse.Namespace) -> dict[str, Any]:
    from br_plc_toolchain import daemon

    return daemon.daemon_status()


def _handle_daemon_stop(args: argparse.Namespace) -> dict[str, Any]:
    from br_plc_toolchain import daemon

    fam = int(args.pvi) if args.pvi is not None else None
    return daemon.daemon_stop(fam)


def _handle_plc_info(args: argparse.Namespace) -> dict[str, Any]:
    proj, _, target = _resolve_target_for_args(args)
    fam = _resolve_pvi_family_for_args(args, proj)
    res = _online_request(fam, "info", target, {}, float(args.timeout or 30.0))
    res["role"] = target.role
    return res


def _handle_var_list(args: argparse.Namespace) -> dict[str, Any]:
    proj, _, target = _resolve_target_for_args(args)
    fam = _resolve_pvi_family_for_args(args, proj)
    return _online_request(
        fam, "list", target, {"task": args.task, "filter": args.pattern}, float(args.timeout or 30.0)
    )


def _handle_var_read(args: argparse.Namespace) -> dict[str, Any] | None:
    proj, _, target = _resolve_target_for_args(args)
    fam = _resolve_pvi_family_for_args(args, proj)
    if args.watch:
        if args.interval < 1:
            raise PlcError("USAGE", "--interval must be >= 1 ms")
        as_json = bool(args.as_json)

        def _emit(events: list[dict[str, Any]]) -> None:
            lines: list[str] = []
            for ev in events:
                is_err = ev.get("event") == "error"
                if as_json:
                    if is_err:
                        row = {"t": ev.get("t", 0.0), "var": ev.get("var", ""), "error": {"code": ev.get("code"), "message": ev.get("message")}}
                    else:
                        row = {"t": ev["t"], "var": ev["var"], "value": ev["value"]}
                    lines.append(json.dumps(row, ensure_ascii=False))
                elif is_err:
                    print(f"error[{ev.get('code')}]: {ev.get('message')}", file=sys.stderr, flush=True)
                else:
                    lines.append(f"  {ev['t']:6.3f}  {ev['var']} = {ev['value']}")
            if lines:
                print("\n".join(lines), flush=True)

        stats = _online_watch(
            fam,
            target,
            {"vars": args.vars, "interval": args.interval, "duration": args.duration, "count": args.count},
            _emit,
        )
        if as_json:
            print(json.dumps(make_envelope(ok=True, command="var read", data=stats), ensure_ascii=False), flush=True)
        return None

    res = _online_request(fam, "read", target, {"vars": args.vars}, float(args.timeout or 30.0))
    if res.get("errors"):
        res["_exit_code"] = 1
    return res


def _handle_var_write(args: argparse.Namespace) -> dict[str, Any]:
    from br_plc_toolchain.policy import check_write

    proj, _, target = _resolve_target_for_args(args)
    pairs = [split_var_assignment(item) for item in args.assignments]
    for name, _ in pairs:
        check_write(target, name)
    fam = _resolve_pvi_family_for_args(args, proj)
    items = [{"var": n, "value": v} for n, v in pairs]
    return _online_request(fam, "write", target, {"items": items, "execute": bool(args.execute)}, float(args.timeout or 30.0))


def _handle_plc_restart(args: argparse.Namespace) -> dict[str, Any]:
    from br_plc_toolchain.policy import check_restart

    proj, _, target = _resolve_target_for_args(args)
    check_restart(target)
    if not args.execute:
        return {"executed": False, "target": target.ip, "mode": args.mode, "action": f"restart {args.mode}"}
    fam = _resolve_pvi_family_for_args(args, proj)
    return _online_request(fam, "restart", target, {"mode": args.mode}, float(args.timeout or 120.0))


def _handle_transfer(args: argparse.Namespace) -> dict[str, Any]:
    from pathlib import Path

    from br_plc_toolchain.project import find_cpu_dir, ruc_package_path
    from br_plc_toolchain.transfer import run_transfer

    proj, cfg, target = _resolve_target_for_args(args, require_project=not bool(args.package))
    fam = _resolve_pvi_family_for_args(args, proj)
    if args.package:
        ruc = Path(args.package).expanduser().resolve()
    else:
        assert proj is not None and cfg is not None
        cpu = find_cpu_dir(proj.root, cfg)
        ruc = ruc_package_path(proj.root, cfg, cpu)
    return run_transfer(target, fam, ruc, execute=bool(args.execute), timeout=float(args.timeout or 300.0))


def _handle_logger_read(args: argparse.Namespace) -> dict[str, Any]:
    from br_plc_toolchain.logger import read_logger

    proj, _, target = _resolve_target_for_args(args)
    fam = _resolve_pvi_family_for_args(args, proj)
    return read_logger(
        target,
        fam,
        modules=args.modules,
        level=args.level,
        count=int(args.count),
        timeout=float(args.timeout or 120.0),
        redact_paths=bool(args.redact_paths),
    )


def _handle_sim_start(args: argparse.Namespace) -> dict[str, Any]:
    from br_plc_toolchain.sim import sim_start

    proj, cfg, target = _resolve_target_for_args(args, require_project=True)
    assert cfg is not None
    return sim_start(proj, cfg, target, foreground=bool(args.foreground), timeout=float(args.timeout or 180.0))


def _handle_sim_stop(args: argparse.Namespace) -> dict[str, Any]:
    from br_plc_toolchain.policy import check_sim
    from br_plc_toolchain.sim import sim_stop

    proj, cfg, target = _resolve_target_for_args(args)
    check_sim(target, proj, cfg, check_ruc_freshness=False)
    return sim_stop(target.ip, port=target.port)


def _handle_sim_status(_args: argparse.Namespace) -> dict[str, Any]:
    from br_plc_toolchain.sim import sim_status

    return sim_status()


def _handle_version(_args: argparse.Namespace) -> dict[str, Any]:
    from br_plc_toolchain.toolchain import discover_all

    return {
        "version": __version__,
        "python": sys.executable,
        "toolchains": discover_all(),
    }


def build_parser() -> argparse.ArgumentParser:
    common = _make_common_parent()
    parser = _CliParser(
        prog="plc-cli",
        description="B&R Automation Studio & PVI CLI toolchain",
        parents=[common],
    )
    parser.add_argument("--version", action="store_true", default=False, help="Show version and toolchains")

    sub = parser.add_subparsers(dest="_group", metavar="COMMAND")

    # build
    p_build = sub.add_parser("build", parents=[common], help="Build AS project")
    p_build.add_argument("--rebuild", action="store_true", default=False, help="Force full rebuild of the configuration")
    p_build.add_argument("--ruc", action="store_true", default=False, help="Generate RUC transfer package")
    p_build.add_argument("--sim", action="store_true", default=False, help="Build simulation configuration (ARsim)")
    p_build.add_argument("--as-version", default=None, help="Override Automation Studio version (e.g. 4.10, 4.12)")
    p_build.add_argument(
        "--wait-lock",
        type=float,
        default=None,
        metavar="SECONDS",
        help="Seconds to wait for the global build lock (default: min(timeout, 60))",
    )
    p_build.set_defaults(_cmd="build", _timeout=900.0, _handler=_handle_build)

    # sim
    p_sim = sub.add_parser("sim", parents=[common], help="Manage ARsim lifecycle")
    sim_sub = p_sim.add_subparsers(dest="_sub", metavar="SUBCOMMAND")
    p_sim_start = sim_sub.add_parser("start", parents=[common], help="Install and start ARsim")
    p_sim_start.add_argument("--foreground", action="store_true", default=False)
    p_sim_start.set_defaults(_cmd="sim start", _timeout=180.0, _handler=_handle_sim_start)

    p_sim_stop = sim_sub.add_parser("stop", parents=[common], help="Stop managed ARsim")
    p_sim_stop.set_defaults(_cmd="sim stop", _timeout=30.0, _handler=_handle_sim_stop)

    p_sim_status = sim_sub.add_parser("status", parents=[common], help="Show managed ARsim status")
    p_sim_status.set_defaults(_cmd="sim status", _timeout=10.0, _handler=_handle_sim_status)

    # transfer
    p_xfer = sub.add_parser("transfer", parents=[common], help="Inspect or download RUC package")
    p_xfer.add_argument(
        "--execute",
        action="store_true",
        default=False,
        help="Actually download the RUC package (omit for dry-run; returns executed=false)",
    )
    p_xfer.add_argument("--package", default=None, help="Override RUC package zip path")
    p_xfer.set_defaults(_cmd="transfer", _timeout=300.0, _handler=_handle_transfer)

    # plc
    p_plc = sub.add_parser("plc", parents=[common], help="Query or restart PLC")
    plc_sub = p_plc.add_subparsers(dest="_sub", metavar="SUBCOMMAND")
    p_plc_info = plc_sub.add_parser("info", parents=[common], help="Read PLC status and info")
    p_plc_info.set_defaults(_cmd="plc info", _timeout=30.0, _handler=_handle_plc_info)

    p_plc_restart = plc_sub.add_parser("restart", parents=[common], help="Warm or cold restart PLC")
    p_plc_restart.add_argument("mode", choices=["warm", "cold"])
    p_plc_restart.add_argument(
        "--execute",
        action="store_true",
        default=False,
        help="Actually restart the PLC (omit for dry-run; returns executed=false)",
    )
    p_plc_restart.set_defaults(_cmd="plc restart", _timeout=120.0, _handler=_handle_plc_restart)

    # var
    p_var = sub.add_parser("var", parents=[common], help="List, read, watch, or write PLC variables")
    var_sub = p_var.add_subparsers(dest="_sub", metavar="SUBCOMMAND")
    p_var_list = var_sub.add_parser("list", parents=[common], help="List global or task variables")
    p_var_list.add_argument("task", nargs="?", default=None)
    p_var_list.add_argument("--filter", dest="pattern", default=None)
    p_var_list.set_defaults(_cmd="var list", _timeout=30.0, _handler=_handle_var_list)

    p_var_read = var_sub.add_parser("read", parents=[common], help="Read or watch PLC variables")
    p_var_read.add_argument("vars", nargs="+", metavar="VAR")
    p_var_read.add_argument(
        "--watch",
        action="store_true",
        default=False,
        help="Stream changes via PLC event variables (AT=re, RF + EV=ed; use instead of polling loops)",
    )
    p_var_read.add_argument(
        "--interval",
        type=int,
        default=100,
        help="PLC-side change check period in milliseconds (default: 100, min: 1; about 11 ms is the practical floor)",
    )
    p_var_read.add_argument(
        "--duration",
        type=float,
        default=None,
        help="Stop watch after this many seconds",
    )
    p_var_read.add_argument(
        "--count",
        type=int,
        default=None,
        help="Stop watch after emitting this many samples",
    )
    p_var_read.set_defaults(_cmd="var read", _timeout=30.0, _handler=_handle_var_read)

    p_var_write = var_sub.add_parser("write", parents=[common], help="Write PLC variables")
    p_var_write.add_argument("assignments", nargs="+", metavar="VAR=VALUE")
    p_var_write.add_argument(
        "--execute",
        action="store_true",
        default=False,
        help="Actually write variables (omit for dry-run; returns ok=true, executed=false)",
    )
    p_var_write.set_defaults(_cmd="var write", _timeout=30.0, _handler=_handle_var_write)

    # logger
    p_log = sub.add_parser("logger", parents=[common], help="Read PLC logger modules")
    log_sub = p_log.add_subparsers(dest="_sub", metavar="SUBCOMMAND")
    p_log_read = log_sub.add_parser("read", parents=[common], help="Read and filter logger entries")
    p_log_read.add_argument(
        "--module",
        dest="modules",
        action="append",
        default=None,
        help="Logger module to read (repeatable; default: $arlogsys, $arlogusr)",
    )
    p_log_read.add_argument(
        "--level",
        choices=["info", "warning", "error"],
        default=None,
        help="Filter entries by normalized severity level",
    )
    p_log_read.add_argument(
        "--count",
        type=int,
        default=50,
        help="Maximum entries to return, newest first (default: 50)",
    )
    p_log_read.add_argument(
        "--redact-paths",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Redact local user/absolute paths in file and log fields (default: on)",
    )
    p_log_read.set_defaults(_cmd="logger read", _timeout=120.0, _handler=_handle_logger_read)

    # daemon
    p_daemon = sub.add_parser("daemon", parents=[common], help="Manage background PVI daemon")
    d_sub = p_daemon.add_subparsers(dest="_sub", metavar="SUBCOMMAND")
    p_d_status = d_sub.add_parser("status", parents=[common], help="Show running daemons")
    p_d_status.set_defaults(_cmd="daemon status", _timeout=10.0, _handler=_handle_daemon_status)

    p_d_stop = d_sub.add_parser("stop", parents=[common], help="Stop running daemon(s)")
    p_d_stop.set_defaults(_cmd="daemon stop", _timeout=15.0, _handler=_handle_daemon_stop)

    load_extensions(sub, [common])
    return parser


def _normalize_globals(ns: argparse.Namespace) -> argparse.Namespace:
    defaults: dict[str, Any] = {
        "project": None,
        "config": None,
        "target": None,
        "ip": None,
        "pvi": None,
        "as_json": False,
        "timeout": getattr(ns, "_timeout", None),
    }
    for k, v in defaults.items():
        if not hasattr(ns, k):
            setattr(ns, k, v)
    return ns


def make_envelope(
    *,
    ok: bool,
    command: str,
    data: Any = None,
    error: dict[str, Any] | None = None,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    env: dict[str, Any] = {"ok": ok, "command": command}
    if ok:
        env["data"] = data if data is not None else {}
    else:
        env["error"] = error or {"code": "PVI_ERROR", "message": "Unknown error"}
        if data is not None:
            env["data"] = data
    if warnings:
        env["warnings"] = warnings
    return env


def _render_generic(obj: Any, indent: int = 0) -> list[str]:
    pad = "  " * indent
    if isinstance(obj, dict):
        lines: list[str] = []
        for k, v in obj.items():
            if isinstance(v, (dict, list)) and v:
                lines.append(f"{pad}{k}:")
                lines.extend(_render_generic(v, indent + 1))
            else:
                lines.append(f"{pad}{k}: {v}")
        return lines
    if isinstance(obj, list):
        lines = []
        for item in obj:
            if isinstance(item, dict):
                lines.append(f"{pad}-")
                lines.extend(_render_generic(item, indent + 1))
            else:
                lines.append(f"{pad}{item}")
        return lines
    return [f"{pad}{obj}"]


def render_text(command: str, data: Any, warnings: list[str] | None = None) -> str:
    lines: list[str] = []
    if command == "var read" and isinstance(data, dict) and "values" in data:
        types = data.get("types") or {}
        for name, val in data["values"].items():
            vt = types.get(name, "")
            suffix = f"  ({vt})" if vt else ""
            lines.append(f"{name} = {val}{suffix}")
        for name, err in (data.get("errors") or {}).items():
            lines.append(f"{name} = ERROR [{err.get('code', '')}]: {err.get('message', '')}")
    elif command == "logger read" and isinstance(data, dict) and "entries" in data:
        for e in data["entries"]:
            lines.append(
                f"{e.get('time', '')}  {e.get('severity', '')}  {e.get('module', '')}  "
                f"{e.get('id', '')}  {e.get('text', '')}"
            )
    elif command == "build" and isinstance(data, dict) and "config" in data:
        lines.append(
            f"Build {data.get('config')} ({data.get('cpu', '')}): "
            f"{data.get('errors', 0)} error(s), {data.get('warnings', 0)} warning(s), "
            f"{data.get('security_risks', 0)} security risk(s) in {data.get('duration_s', 0)}s"
        )
        if data.get("ruc"):
            lines.append(f"RUC: {data['ruc']}")
        if data.get("log"):
            lines.append(f"Log: {data['log']}")
        for diag in data.get("diagnostics") or []:
            lines.append(f"  {diag}")
    else:
        lines.extend(_render_generic(data))

    for w in warnings or []:
        lines.append(f"warning: {w}")
    return "\n".join(lines)


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    argv = list(sys.argv[1:] if argv is None else argv)
    wants_json = "--json" in argv
    command = ""
    parser = build_parser()

    try:
        ns = parser.parse_args(argv)
        ns = _normalize_globals(ns)
        wants_json = bool(ns.as_json)

        if ns.version:
            command = "version"
            data = _handle_version(ns)
            if wants_json:
                print(json.dumps(make_envelope(ok=True, command=command, data=data), ensure_ascii=False))
            else:
                print(render_text(command, data))
            return 0

        handler = getattr(ns, "_handler", None)
        command = getattr(ns, "_cmd", "")
        if handler is None:
            raise PlcError("USAGE", "Missing command or subcommand. Run `plc-cli --help` for usage.")

        result = handler(ns)
        if result is None:
            # Streaming handler (e.g. --watch) already printed its own output and envelope.
            return 0

        warnings: list[str] = []
        if isinstance(result, dict) and "_warnings" in result:
            warnings = list(result.pop("_warnings") or [])
        if isinstance(result, dict) and "_exit_code" in result:
            rc = int(result.pop("_exit_code"))
            ok_flag = rc == 0
        else:
            rc = 0
            ok_flag = True

        if wants_json:
            env = make_envelope(
                ok=ok_flag,
                command=command,
                data=result,
                error=None if ok_flag else {"code": "READ_FAILED", "message": "One or more operations failed"},
                warnings=warnings or None,
            )
            print(json.dumps(env, ensure_ascii=False))
        else:
            out = render_text(command, result, warnings or None)
            if out:
                print(out)
        return rc

    except PlcError as exc:
        if wants_json:
            env = make_envelope(ok=False, command=command, error=exc.to_dict(), data=exc.data)
            print(json.dumps(env, ensure_ascii=False))
        else:
            print(f"error[{exc.code}]: {exc.message}", file=sys.stderr)
            if exc.hint:
                print(f"hint: {exc.hint}", file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        return 130
