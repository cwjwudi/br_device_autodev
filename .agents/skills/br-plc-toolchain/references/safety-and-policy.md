# Safety, Policy & Recovery Boundaries

## 1. `br-auto-dev.json` Policy Enforcement

Every CLI command and `PviClient` call enforces the project's `br-auto-dev.json` configuration:
- `role = "production"`: permanently denies all writes, RUC downloads, and runtime restarts (`exit_code = 3`).
- `role = "dedicated_test_plc"`: respects `write_policy` (`whitelist` or `blacklist`), `write_whitelist`, `write_blacklist`, and explicit `execute=true`.
- `role = "arsim"`: local simulation target; still requires explicit `--target` and `--execute` for state changes, and still blocks Safety objects and configured blacklists.
- Every critical (`project_write` / `target_change`) invocation records before/after audit events in `var/audit/` and acquires exclusive resource locks in `var/locks/`.

## 2. Safety Hardware & Logger Restrictions

- Safety logger modules are permanently blocked from `logger read` (both `single` and `aggregate` modes).
- Safety libraries are rejected by `lib plan` / `lib add`.
- Never write Safety variables or unauthorized physical I/O; always follow project `AGENTS.md`.

## 3. ARsim Occupancy & Ownership

- `arsim occupancy` reports a point-in-time TCP/UDP sample; `free` is **not** a reservation.
- An occupied loopback IP must **never** be taken over or killed if owned by another project or external process.
- `--replace-existing` on `arsim provision` only stops a registered `codex-arsim` instance verified to belong to the **same project and target**.

## 4. Download Safety & Idempotent Recovery

1. Always run `plc-cli download check -p <dir> -t <target> --json` and verify target CPU/AR/config identity before downloading.
2. Never bypass a failed safety check (`--bypass-download-safety` is strictly ARsim-only and permanently blocked on physical or production targets).
3. Pass a stable caller-generated `--request-id` to `download run`. If a CLI call times out or disconnects:
   - Do **not** blindly start a new download.
   - Run `plc-cli download result --request-id <id> --json` to inspect process protection, transfer log evidence, and target state.
   - Wait for confirmed process exit (`processes_ended == true`) and verify target health before any bounded retry with a new `request_id`.
