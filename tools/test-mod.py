#!/usr/bin/env python3
"""Automated headless Factorio runtime smoke-test runner for workspace mods.

Runs Factorio headlessly (using the standalone install and isolated temp runs)
against either a freshly generated map or an existing save, executing
`mods/<mod>/tests/smoke.lua` via a temporary companion `workspace-smoke-harness`
mod.

Usage:
  ./tools/test-mod.py fewer-clicks
  ./tools/test-mod.py fewer-clicks --with-dlc
  ./tools/test-mod.py fewer-clicks --profile nillus --save nillus_3
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from factorio_env import (
    gc_temp_runs,
    load_paths,
    parse_semver,
    read_mod_info,
    resolve_install_dir,
    validate_profile_name,
    write_run_config,
)
from factorio_virtual import low_priority_prefix, lower_process_priority

DLC_MODS = ("elevated-rails", "quality", "space-age")
BUILTIN_MODS = {"core", "base", *DLC_MODS}
HARNESS_MOD = "workspace-smoke-harness"


def _find_mod_in_dir(mod_dir: Path, mod_name: str) -> Path | None:
    if not mod_dir.is_dir():
        return None
    direct = mod_dir / mod_name
    if direct.is_dir() and (direct / "info.json").is_file():
        return direct
    matches: list[tuple[tuple[int, ...], Path]] = []
    for z in mod_dir.glob(f"{mod_name}_*.zip"):
        if z.is_file():
            info = read_mod_info(z)
            if info and info.get("name") == mod_name:
                matches.append((parse_semver(str(info.get("version", "0.0.0"))), z))
            else:
                ver_part = z.stem[len(mod_name) + 1 :]
                matches.append((parse_semver(ver_part), z))
    if matches:
        matches.sort(key=lambda item: item[0])
        return matches[-1][1]
    return None


def resolve_mod_source(
    mod_name: str, paths: dict[str, str], profile_name: str | None
) -> Path:
    ws_mod = Path(paths["MODS_WORKSPACE_DIR"]) / mod_name
    if ws_mod.is_dir() and (ws_mod / "info.json").is_file():
        return ws_mod.resolve()

    search_dirs: list[Path] = [Path(paths["FACTORIO_MOD_CACHE_DIR"])]
    if profile_name:
        search_dirs.append(Path(paths["FACTORIO_PROFILES_DIR"]) / profile_name / "mods")
    default_profile = paths.get("FACTORIO_DEFAULT_PROFILE", "default")
    if default_profile != profile_name:
        search_dirs.append(Path(paths["FACTORIO_PROFILES_DIR"]) / default_profile / "mods")
    search_dirs.append(Path(paths["STEAM_FACTORIO_MODS_DIR"]))

    for d in search_dirs:
        found = _find_mod_in_dir(d, mod_name)
        if found:
            return found.resolve()

    print(
        f"Error: Could not resolve dependency mod '{mod_name}' from workspace mods/, "
        "runtime/mod-cache/, profile mods/, or Steam mods/.",
        file=sys.stderr,
    )
    sys.exit(1)


def resolve_save_source(
    spec: str, paths: dict[str, str], profile_name: str | None
) -> Path:
    if spec.startswith("steam:"):
        name = spec[len("steam:") :]
        if not name.endswith(".zip"):
            name += ".zip"
        candidate = Path(paths["STEAM_FACTORIO_SAVES_DIR"]) / name
        if candidate.is_file():
            return candidate
    elif spec.startswith("profile:"):
        rest = spec[len("profile:") :]
        if ":" not in rest:
            print(f"Error: Expected profile:<name>:<save>, got '{spec}'", file=sys.stderr)
            sys.exit(1)
        prof, name = rest.split(":", 1)
        validate_profile_name(prof)
        if not name.endswith(".zip"):
            name += ".zip"
        candidate = Path(paths["FACTORIO_PROFILES_DIR"]) / prof / "saves" / name
        if candidate.is_file():
            return candidate
    else:
        p = Path(spec).expanduser()
        if p.is_file():
            return p.resolve()
        name = spec if spec.endswith(".zip") else f"{spec}.zip"
        target_profile = profile_name or paths.get("FACTORIO_DEFAULT_PROFILE", "default")
        validate_profile_name(target_profile)
        candidate = Path(paths["FACTORIO_PROFILES_DIR"]) / target_profile / "saves" / name
        if candidate.is_file():
            return candidate

    print(f"Error: Save not found for '{spec}'.", file=sys.stderr)
    sys.exit(1)


def create_harness_mod(mods_dir: Path, target_mod: str) -> None:
    harness_dir = mods_dir / HARNESS_MOD
    harness_dir.mkdir(parents=True, exist_ok=True)
    info = {
        "name": HARNESS_MOD,
        "version": "0.1.0",
        "title": "Workspace Smoke Harness",
        "author": "local",
        "factorio_version": "2.1",
        "dependencies": ["base", f"? {target_mod}"],
    }
    (harness_dir / "info.json").write_text(
        json.dumps(info, indent=2) + "\n", encoding="utf-8"
    )
    control_lua = f"""local ran = false
script.on_event(defines.events.on_tick, function()
  if ran then return end
  ran = true
  script.on_event(defines.events.on_tick, nil)
  local iface = "{target_mod}-smoke"
  if not remote.interfaces[iface] then
    error("Smoke interface '" .. iface .. "' was not registered by mod '{target_mod}'")
  end
  local summary = remote.call(iface, "run")
  helpers.write_file("smoke-result.txt", "PASS: " .. tostring(summary or "ok") .. "\\n", false)
end)
"""
    (harness_dir / "control.lua").write_text(control_lua, encoding="utf-8")


def setup_run_mods(
    run_dir: Path,
    install_dir: Path,
    paths: dict[str, str],
    mod_name: str,
    ws_mod_dir: Path,
    profile_name: str | None,
    with_dlc: bool,
) -> None:
    mods_dir = run_dir / "mods"
    linked_names: set[str] = set()

    def link_mod(name: str, src: Path) -> None:
        dest = mods_dir / (name if src.is_dir() else src.name)
        if dest.is_symlink() or dest.exists():
            dest.unlink()
        dest.symlink_to(src)
        linked_names.add(name)

    link_mod(mod_name, ws_mod_dir.resolve())

    if profile_name:
        validate_profile_name(profile_name)
        prof_ml = Path(paths["FACTORIO_PROFILES_DIR"]) / profile_name / "mods" / "mod-list.json"
        if not prof_ml.is_file():
            print(f"Error: Profile mod-list.json not found: {prof_ml}", file=sys.stderr)
            sys.exit(1)
        ml_data = json.loads(prof_ml.read_text(encoding="utf-8"))
        entries = list(ml_data.get("mods", []))
        seen_entries: set[str] = set()
        for entry in entries:
            m_name = entry.get("name", "")
            seen_entries.add(m_name)
            if m_name == mod_name:
                entry["enabled"] = True
                continue
            if entry.get("enabled") and m_name and m_name not in BUILTIN_MODS and m_name != HARNESS_MOD:
                if m_name not in linked_names:
                    link_mod(m_name, resolve_mod_source(m_name, paths, profile_name))
        if mod_name not in seen_entries:
            entries.append({"name": mod_name, "enabled": True})
        if HARNESS_MOD not in seen_entries:
            entries.append({"name": HARNESS_MOD, "enabled": True})
        else:
            for entry in entries:
                if entry.get("name") == HARNESS_MOD:
                    entry["enabled"] = True
        (mods_dir / "mod-list.json").write_text(
            json.dumps({"mods": entries}, indent=2) + "\n", encoding="utf-8"
        )
    else:
        data_dir = install_dir / "data"
        entries = [{"name": "base", "enabled": True}]
        for dlc in DLC_MODS:
            if (data_dir / dlc).is_dir() or not with_dlc:
                entries.append(
                    {"name": dlc, "enabled": bool(with_dlc and (data_dir / dlc).is_dir())}
                )
        entries.append({"name": mod_name, "enabled": True})
        entries.append({"name": HARNESS_MOD, "enabled": True})
        (mods_dir / "mod-list.json").write_text(
            json.dumps({"mods": entries}, indent=2) + "\n", encoding="utf-8"
        )

    create_harness_mod(mods_dir, mod_name)


def print_failure_log(run_dir: Path, proc_out: str) -> None:
    log_path = run_dir / "factorio-current.log"
    print(f"Temp run preserved for inspection: {run_dir}", file=sys.stderr)
    if log_path.is_file():
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        err_lines = [ln for ln in lines if "Error" in ln or "stack traceback" in ln]
        if err_lines:
            print("--- Error highlights from factorio-current.log ---", file=sys.stderr)
            for ln in lines[-40:]:
                print(ln, file=sys.stderr)
            return
    if proc_out.strip():
        print("--- Factorio output ---", file=sys.stderr)
        print("\n".join(proc_out.splitlines()[-40:]), file=sys.stderr)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run headless Factorio runtime smoke tests for a workspace mod"
    )
    parser.add_argument("mod", help="Mod name under mods/")
    parser.add_argument("--profile", help="Persistent profile for mod-list.json and save lookup")
    parser.add_argument("--save", help="Save to benchmark (name, steam:X, profile:P:X, or path)")
    parser.add_argument("--with-dlc", action="store_true", help="Enable DLCs when creating a fresh test map")
    parser.add_argument("--ticks", type=int, default=5, help="Benchmark ticks to run (default: 5)")
    parser.add_argument("--keep", action="store_true", help="Keep temporary run directory on pass")
    args = parser.parse_args()

    lower_process_priority()
    paths = load_paths()
    ws_mod_dir = Path(paths["MODS_WORKSPACE_DIR"]) / args.mod
    smoke_file = ws_mod_dir / "tests" / "smoke.lua"
    if not (ws_mod_dir / "info.json").is_file():
        print(f"Error: Mod '{args.mod}' not found under {paths['MODS_WORKSPACE_DIR']}", file=sys.stderr)
        sys.exit(1)
    if not smoke_file.is_file():
        print(
            f"Error: Smoke suite not found at {smoke_file}\n"
            f"Create tests/smoke.lua registering remote interface '{args.mod}-smoke' with run().",
            file=sys.stderr,
        )
        sys.exit(1)

    gc_temp_runs(paths)
    install_dir = resolve_install_dir(paths)
    factorio_bin = (install_dir / "bin" / "x64" / "factorio").resolve()
    if not factorio_bin.is_file():
        print(f"Error: Factorio binary not found: {factorio_bin}", file=sys.stderr)
        sys.exit(1)

    runs_dir = Path(paths["FACTORIO_RUNS_DIR"])
    runs_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir = runs_dir / f"{stamp}-{os.getpid()}-{secrets.token_hex(2)}"
    for sub in ("config", "mods", "saves", "script-output"):
        (run_dir / sub).mkdir(parents=True, exist_ok=True)

    config_ini = write_run_config(run_dir, cache_prototype_data=False)
    meta = {
        "created_at": time.time(),
        "pid": os.getpid(),
        "status": "running",
        "version": install_dir.name,
        "mods": [args.mod, HARNESS_MOD],
        "smoke_test": True,
    }
    meta_path = run_dir / ".run-meta.json"
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    setup_run_mods(
        run_dir, install_dir, paths, args.mod, ws_mod_dir, args.profile, args.with_dlc
    )

    mods_dir = run_dir / "mods"
    t0 = time.monotonic()
    passed = False
    try:
        if args.save:
            src_save = resolve_save_source(args.save, paths, args.profile)
            save_path = run_dir / "saves" / src_save.name
            shutil.copy2(src_save, save_path)
        else:
            save_path = run_dir / "saves" / "smoke-create.zip"
            prio_prefix = low_priority_prefix()
            create_cmd = [
                *prio_prefix,
                str(factorio_bin),
                "-c",
                str(config_ini),
                "--mod-directory",
                str(mods_dir),
                "--create",
                str(save_path),
            ]
            res_create = subprocess.run(create_cmd, capture_output=True, text=True)
            if res_create.returncode != 0 or not save_path.is_file():
                print(
                    f"Error: Failed to create smoke map (exit {res_create.returncode}).",
                    file=sys.stderr,
                )
                print_failure_log(run_dir, res_create.stdout + "\n" + res_create.stderr)
                sys.exit(1)

        bench_cmd = [
            *low_priority_prefix(),
            str(factorio_bin),
            "-c",
            str(config_ini),
            "--mod-directory",
            str(mods_dir),
            "--benchmark",
            str(save_path),
            "--benchmark-ticks",
            str(args.ticks),
            "--benchmark-runs",
            "1",
            "--disable-migration-window",
            "--nogamepad",
            "--disable-audio",
        ]
        res_bench = subprocess.run(bench_cmd, capture_output=True, text=True)
        result_file = run_dir / "script-output" / "smoke-result.txt"
        result_text = (
            result_file.read_text(encoding="utf-8", errors="replace").strip()
            if result_file.is_file()
            else ""
        )

        if res_bench.returncode != 0 or not result_text.startswith("PASS:"):
            print(
                f"FAIL: Smoke test failed for '{args.mod}' (exit {res_bench.returncode}).",
                file=sys.stderr,
            )
            if result_text:
                print(f"smoke-result.txt: {result_text}", file=sys.stderr)
            print_failure_log(run_dir, res_bench.stdout + "\n" + res_bench.stderr)
            sys.exit(1)

        elapsed = time.monotonic() - t0
        passed = True
        print(f"{result_text} ({elapsed:.2f}s)")
    finally:
        if passed and not args.keep:
            shutil.rmtree(run_dir, ignore_errors=True)
        elif meta_path.is_file():
            try:
                m = json.loads(meta_path.read_text(encoding="utf-8"))
                m["status"] = "finished"
                m["exit_code"] = 0 if passed else 1
                m["finished_at"] = time.time()
                meta_path.write_text(json.dumps(m, indent=2) + "\n", encoding="utf-8")
            except Exception:
                pass


if __name__ == "__main__":
    main()
