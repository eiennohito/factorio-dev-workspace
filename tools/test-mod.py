#!/usr/bin/env python3
"""Unified headless Factorio runtime test runner for workspace mods.

Every testable mod under `mods/<mod>/tests/` follows one standardized layout:
  - tests/manifest.lua         Ordered Lua array of suite names
  - tests/harness.lua          Shared context factory (create_context)
  - tests/suites/<domain>.lua  Domain test suites
  - tests/profiles/*.json      Declarative test run profiles

The shared runner library, empty scenario, and headless driver live in the
non-portal dev mod `dev-mods/workspace-test-harness/`. During a run, this script
symlinks `workspace-test-harness`, the target mod, and resolved dependencies
into an isolated temp run under `runtime/runs/`, and runs Factorio 2.1's native
`--test-scenario workspace-test-harness/empty` or `--test-save <save>` with
`--test-arg "<mod>[:<filter>]"` (exiting cleanly via `script.finish_test`).

A tiny `workspace-test-config` overlay is only created when a profile overrides
startup `settings`. When `config_change` is enabled on a fresh map, `--create`
runs first and `workspace-config-bump` is enabled before `--test-save` so real
`script.on_configuration_changed` fires.

Usage:
  ./tools/test-mod.py compact-fluid-handling --list-profiles
  ./tools/test-mod.py compact-fluid-handling --all-profiles
  ./tools/test-mod.py compact-fluid-handling --profile tier-isolation
  ./tools/test-mod.py fewer-clicks --all-profiles
  ./tools/test-mod.py fewer-clicks --profile nillus --save nillus_3
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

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

DLC_MODS = ("elevated-rails", "quality", "recycler", "space-age")
BUILTIN_MODS = {"core", "base", *DLC_MODS}
HARNESS_MOD = "workspace-test-harness"
CONFIG_MOD = "workspace-test-config"
CONFIG_BUMP_MOD = "workspace-config-bump"
INFRA_MODS = { HARNESS_MOD, CONFIG_MOD, CONFIG_BUMP_MOD }

_DEP_NAME_RE = re.compile(r"^(.+?)(?:\s*(?:>=|<=|==|>|<|=)\s*\S.*)?$")
_SETTING_TYPES = ("bool-setting", "int-setting", "double-setting", "string-setting")


@dataclass
class TestProfile:
    name: str
    description: str = ""
    dlcs: bool | list[str] = False
    mods: list[str] = field(default_factory=list)
    settings: dict[str, Any] = field(default_factory=dict)
    config_change: bool = True
    filter: str | None = None
    ticks: int = 10
    save: str | None = None
    enabled: bool = True
    runtime_profile: str | None = None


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

    dev_mod_dir = paths.get("DEV_MODS_WORKSPACE_DIR")
    if dev_mod_dir:
        dev_mod = Path(dev_mod_dir) / mod_name
        if dev_mod.is_dir() and (dev_mod / "info.json").is_file():
            return dev_mod.resolve()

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


def _read_required_deps(mod_source: Path) -> list[str]:
    info = read_mod_info(mod_source)
    if not info:
        return []
    deps: list[str] = []
    for raw in info.get("dependencies", []) or []:
        if not isinstance(raw, str):
            continue
        s = raw.strip()
        if not s or s.startswith(("?", "(?)", "!", "+")):
            continue
        if s.startswith("~"):
            s = s[1:].strip()
        m = _DEP_NAME_RE.match(s)
        if not m:
            continue
        dep_name = m.group(1).strip()
        if dep_name and dep_name not in BUILTIN_MODS:
            deps.append(dep_name)
    return deps


def _resolve_enabled_dlcs(dlcs: bool | list[str], install_dir: Path) -> set[str]:
    data_dir = install_dir / "data"
    installed = {d for d in DLC_MODS if (data_dir / d).is_dir()}
    if dlcs is True:
        return set(installed)
    if dlcs is False or not dlcs:
        return set()
    wanted = {str(d) for d in dlcs if str(d) in DLC_MODS}
    if "space-age" in wanted:
        wanted.update(("elevated-rails", "quality", "recycler"))
    if "quality" in wanted:
        wanted.add("recycler")
    return wanted & installed


def _parse_setting_value(raw: str) -> Any:
    low = raw.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    try:
        return int(raw)
    except ValueError:
        pass
    try:
        return float(raw)
    except ValueError:
        pass
    return raw


def _lua_literal(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float)):
        return repr(val)
    if val is None:
        return "nil"
    escaped = str(val).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{escaped}"'


def _load_declarative_profile(path: Path) -> TestProfile:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        print(f"Error: Test profile must be a JSON object: {path}", file=sys.stderr)
        sys.exit(1)
    dlcs_val = data.get("dlcs", False)
    if not isinstance(dlcs_val, (bool, list)):
        print(f"Error: 'dlcs' must be a bool or list in {path}", file=sys.stderr)
        sys.exit(1)
    mods_val = data.get("mods", [])
    if not isinstance(mods_val, list):
        print(f"Error: 'mods' must be a list in {path}", file=sys.stderr)
        sys.exit(1)
    settings_val = data.get("settings", {})
    if not isinstance(settings_val, dict):
        print(f"Error: 'settings' must be an object in {path}", file=sys.stderr)
        sys.exit(1)
    return TestProfile(
        name=path.stem,
        description=str(data.get("description", "")),
        dlcs=dlcs_val,
        mods=[str(m) for m in mods_val],
        settings=dict(settings_val),
        config_change=bool(data.get("config_change", True)),
        filter=data.get("filter") if data.get("filter") is not None else None,
        ticks=int(data.get("ticks", 10)),
        save=data.get("save") if data.get("save") is not None else None,
        enabled=bool(data.get("enabled", True)),
    )


def _list_profiles(ws_mod_dir: Path) -> list[TestProfile]:
    prof_dir = ws_mod_dir / "tests" / "profiles"
    if not prof_dir.is_dir():
        return []
    return [_load_declarative_profile(p) for p in sorted(prof_dir.glob("*.json"))]


def create_config_overlay_mod(
    mods_dir: Path,
    target_mod: str,
    settings: dict[str, Any],
) -> None:
    cfg_dir = mods_dir / CONFIG_MOD
    cfg_dir.mkdir(parents=True, exist_ok=True)
    info = {
        "name": CONFIG_MOD,
        "version": "0.1.0",
        "title": "Workspace Test Config",
        "author": "local",
        "factorio_version": "2.1",
        "dependencies": ["base", HARNESS_MOD, f"? {target_mod}"],
    }
    (cfg_dir / "info.json").write_text(
        json.dumps(info, indent=2) + "\n", encoding="utf-8"
    )

    lines: list[str] = []
    type_list = ", ".join(f'"{t}"' for t in _SETTING_TYPES)
    lines.append(f"local setting_types = {{ {type_list} }}")
    lines.append("local function set_default(name, val)")
    lines.append("  for _, stype in ipairs(setting_types) do")
    lines.append("    local bucket = data.raw[stype]")
    lines.append("    if bucket and bucket[name] then")
    lines.append("      bucket[name].default_value = val")
    lines.append("      return")
    lines.append("    end")
    lines.append("  end")
    lines.append("end")
    for key, val in sorted(settings.items()):
        lines.append(f"set_default({_lua_literal(key)}, {_lua_literal(val)})")
    (cfg_dir / "settings-updates.lua").write_text(
        "\n".join(lines) + "\n", encoding="utf-8"
    )


def create_config_bump_mod(mods_dir: Path) -> None:
    bump_dir = mods_dir / CONFIG_BUMP_MOD
    bump_dir.mkdir(parents=True, exist_ok=True)
    info = {
        "name": CONFIG_BUMP_MOD,
        "version": "0.1.0",
        "title": "Workspace Config Bump",
        "author": "local",
        "factorio_version": "2.1",
        "dependencies": ["base"],
    }
    (bump_dir / "info.json").write_text(
        json.dumps(info, indent=2) + "\n", encoding="utf-8"
    )


def setup_run_mods(
    run_dir: Path,
    install_dir: Path,
    paths: dict[str, str],
    mod_name: str,
    ws_mod_dir: Path,
    profile: TestProfile,
) -> list[dict[str, Any]]:
    mods_dir = run_dir / "mods"
    linked_names: set[str] = set()

    def link_mod(name: str, src: Path) -> None:
        dest = mods_dir / (name if src.is_dir() else src.name)
        if dest.is_symlink() or dest.exists():
            dest.unlink()
        dest.symlink_to(src)
        linked_names.add(name)

    link_mod(mod_name, ws_mod_dir.resolve())
    link_mod(HARNESS_MOD, resolve_mod_source(HARNESS_MOD, paths, None))

    if profile.runtime_profile:
        rt_prof = profile.runtime_profile
        validate_profile_name(rt_prof)
        prof_ml = Path(paths["FACTORIO_PROFILES_DIR"]) / rt_prof / "mods" / "mod-list.json"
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
            if (
                entry.get("enabled")
                and m_name
                and m_name not in BUILTIN_MODS
                and m_name not in INFRA_MODS
            ):
                if m_name not in linked_names:
                    link_mod(m_name, resolve_mod_source(m_name, paths, rt_prof))
        for extra_mod in profile.mods:
            if extra_mod not in BUILTIN_MODS and extra_mod not in linked_names:
                _link_with_deps(extra_mod, paths, rt_prof, linked_names, link_mod)
                if extra_mod not in seen_entries:
                    entries.append({"name": extra_mod, "enabled": True})
                    seen_entries.add(extra_mod)
        for m_name in sorted(linked_names):
            if m_name not in seen_entries:
                entries.append({"name": m_name, "enabled": True})
                seen_entries.add(m_name)
        if HARNESS_MOD not in seen_entries:
            entries.append({"name": HARNESS_MOD, "enabled": True})
            seen_entries.add(HARNESS_MOD)
        else:
            for entry in entries:
                if entry.get("name") == HARNESS_MOD:
                    entry["enabled"] = True
        if profile.settings:
            if CONFIG_MOD not in seen_entries:
                entries.append({"name": CONFIG_MOD, "enabled": True})
                seen_entries.add(CONFIG_MOD)
            else:
                for entry in entries:
                    if entry.get("name") == CONFIG_MOD:
                        entry["enabled"] = True
    else:
        enabled_dlcs = _resolve_enabled_dlcs(profile.dlcs, install_dir)
        entries = [{"name": "base", "enabled": True}]
        for dlc in DLC_MODS:
            entries.append({"name": dlc, "enabled": dlc in enabled_dlcs})

        for m_name in profile.mods:
            if m_name in BUILTIN_MODS:
                continue
            _link_with_deps(m_name, paths, None, linked_names, link_mod)

        for m_name in sorted(linked_names):
            entries.append({"name": m_name, "enabled": True})
        if profile.settings:
            entries.append({"name": CONFIG_MOD, "enabled": True})

    (mods_dir / "mod-list.json").write_text(
        json.dumps({"mods": entries}, indent=2) + "\n", encoding="utf-8"
    )
    if profile.settings:
        create_config_overlay_mod(mods_dir, mod_name, profile.settings)
    return entries


def _link_with_deps(
    root_mod: str,
    paths: dict[str, str],
    rt_profile: str | None,
    linked_names: set[str],
    link_mod: Any,
) -> None:
    stack = [root_mod]
    visited: set[str] = set()
    while stack:
        cur = stack.pop()
        if cur in visited or cur in BUILTIN_MODS:
            continue
        visited.add(cur)
        src = resolve_mod_source(cur, paths, rt_profile)
        if cur not in linked_names:
            link_mod(cur, src)
        for dep in _read_required_deps(src):
            if dep not in visited and dep not in BUILTIN_MODS:
                stack.append(dep)


def _scan_log_errors(log_path: Path) -> list[str]:
    if not log_path.is_file():
        return []
    out: list[str] = []
    for ln in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if "Error " in ln or "stack traceback" in ln or "Unknown entity name" in ln:
            out.append(ln)
    return out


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


def run_profile(
    mod_name: str,
    ws_mod_dir: Path,
    profile: TestProfile,
    paths: dict[str, str],
    install_dir: Path,
    keep: bool,
    verbose: bool,
) -> tuple[bool, str]:
    gc_temp_runs(paths)
    factorio_bin = (install_dir / "bin" / "x64" / "factorio").resolve()
    if not factorio_bin.is_file():
        print(f"Error: Factorio binary not found: {factorio_bin}", file=sys.stderr)
        sys.exit(1)

    runs_dir = Path(paths["FACTORIO_RUNS_DIR"])
    runs_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    safe_prof = re.sub(r"[^a-zA-Z0-9_-]+", "-", profile.name)
    run_dir = runs_dir / f"{stamp}-{os.getpid()}-{secrets.token_hex(2)}-{safe_prof}"
    for sub in ("config", "mods", "saves", "script-output"):
        (run_dir / sub).mkdir(parents=True, exist_ok=True)

    config_ini = write_run_config(run_dir, cache_prototype_data=False)
    meta = {
        "created_at": time.time(),
        "pid": os.getpid(),
        "status": "running",
        "version": install_dir.name,
        "mods": [mod_name, HARNESS_MOD],
        "profile": profile.name,
        "test_run": True,
    }
    meta_path = run_dir / ".run-meta.json"
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    entries = setup_run_mods(run_dir, install_dir, paths, mod_name, ws_mod_dir, profile)
    mods_dir = run_dir / "mods"

    test_arg = f"{mod_name}:{profile.filter}" if profile.filter else mod_name
    t0 = time.monotonic()
    passed = False
    summary_msg = ""
    try:
        if profile.save:
            src_save = resolve_save_source(profile.save, paths, profile.runtime_profile)
            save_path = run_dir / "saves" / src_save.name
            shutil.copy2(src_save, save_path)
            test_cmd = [
                *low_priority_prefix(),
                str(factorio_bin),
                "-c",
                str(config_ini),
                "--mod-directory",
                str(mods_dir),
                "--test-save",
                str(save_path),
                "--test-arg",
                test_arg,
                "--test-ticks",
                str(profile.ticks),
                "--disable-migration-window",
                "--nogamepad",
                "--disable-audio",
            ]
        elif profile.config_change:
            save_path = run_dir / "saves" / "test-create.zip"
            create_cmd = [
                *low_priority_prefix(),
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
                    f"[{profile.name}] FAIL: --create exited {res_create.returncode}",
                    file=sys.stderr,
                )
                print_failure_log(run_dir, res_create.stdout + "\n" + res_create.stderr)
                return False, f"create failed (exit {res_create.returncode})"

            create_config_bump_mod(mods_dir)
            entries.append({"name": CONFIG_BUMP_MOD, "enabled": True})
            (mods_dir / "mod-list.json").write_text(
                json.dumps({"mods": entries}, indent=2) + "\n", encoding="utf-8"
            )
            test_cmd = [
                *low_priority_prefix(),
                str(factorio_bin),
                "-c",
                str(config_ini),
                "--mod-directory",
                str(mods_dir),
                "--test-save",
                str(save_path),
                "--test-arg",
                test_arg,
                "--test-ticks",
                str(profile.ticks),
                "--disable-migration-window",
                "--nogamepad",
                "--disable-audio",
            ]
        else:
            test_cmd = [
                *low_priority_prefix(),
                str(factorio_bin),
                "-c",
                str(config_ini),
                "--mod-directory",
                str(mods_dir),
                "--test-scenario",
                f"{HARNESS_MOD}/empty",
                "--test-arg",
                test_arg,
                "--test-ticks",
                str(profile.ticks),
                "--nogamepad",
                "--disable-audio",
            ]

        res_test = subprocess.run(test_cmd, capture_output=True, text=True)
        result_file = run_dir / "script-output" / "test-result.txt"
        result_text = (
            result_file.read_text(encoding="utf-8", errors="replace").strip()
            if result_file.is_file()
            else ""
        )
        log_errors = _scan_log_errors(run_dir / "factorio-current.log")
        lines = result_text.splitlines() if result_text else []
        header = lines[0] if lines else ""
        case_lines = lines[1:] if len(lines) > 1 else []
        elapsed = time.monotonic() - t0

        m = re.search(r"passed=(\d+)\s+failed=(\d+)\s+total=(\d+)", header)
        counts = f"{m.group(1)}/{m.group(3)}" if m else "0/0"

        if res_test.returncode != 0 or not header.startswith("ALL_OK=true") or log_errors:
            print(
                f"[{profile.name}] FAIL ({counts}, {elapsed:.2f}s, exit={res_test.returncode}, log_errors={len(log_errors)})",
                file=sys.stderr,
            )
            for ln in case_lines:
                if ln.startswith("[FAIL]") or verbose:
                    print(f"  {ln}", file=sys.stderr)
            if log_errors:
                print("--- Log errors ---", file=sys.stderr)
                for ln in log_errors[:20]:
                    print(f"  {ln}", file=sys.stderr)
            print_failure_log(run_dir, res_test.stdout + "\n" + res_test.stderr)
            summary_msg = f"FAIL ({counts}, {elapsed:.2f}s)"
            return False, summary_msg

        passed = True
        cc_tag = " +cfg-chg" if (profile.config_change and not profile.save) else ""
        summary_msg = f"PASS ({counts}{cc_tag}, {elapsed:.2f}s)"
        print(f"[{profile.name}] {summary_msg}")
        if verbose:
            for ln in case_lines:
                print(f"  {ln}")
        return True, summary_msg
    finally:
        if passed and not keep:
            shutil.rmtree(run_dir, ignore_errors=True)
        elif meta_path.is_file():
            try:
                m_obj = json.loads(meta_path.read_text(encoding="utf-8"))
                m_obj["status"] = "finished"
                m_obj["exit_code"] = 0 if passed else 1
                m_obj["finished_at"] = time.time()
                meta_path.write_text(json.dumps(m_obj, indent=2) + "\n", encoding="utf-8")
            except Exception:
                pass


def _apply_cli_overrides(profile: TestProfile, args: argparse.Namespace) -> TestProfile:
    if args.filter is not None:
        profile.filter = args.filter
    if args.with_mod:
        for m in args.with_mod:
            if m not in profile.mods:
                profile.mods.append(m)
    if args.with_dlc:
        profile.dlcs = True
    if args.setting:
        for item in args.setting:
            if "=" not in item:
                print(f"Error: Expected KEY=VALUE for --setting, got '{item}'", file=sys.stderr)
                sys.exit(1)
            k, v = item.split("=", 1)
            profile.settings[k.strip()] = _parse_setting_value(v.strip())
    if args.config_change is True:
        profile.config_change = True
    elif args.config_change is False:
        profile.config_change = False
    if args.save is not None:
        profile.save = args.save
    if args.ticks is not None:
        profile.ticks = args.ticks
    return profile


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Unified headless Factorio runtime test runner for workspace mods"
    )
    parser.add_argument("mod", help="Mod name under mods/")
    parser.add_argument("--list-profiles", action="store_true", help="List declarative test profiles")
    parser.add_argument(
        "-a",
        "--all-profiles",
        action="store_true",
        help="Run all enabled profiles under tests/profiles/",
    )
    parser.add_argument(
        "--profile",
        help="Declarative test profile name (tests/profiles/<name>.json) or fallback runtime profile",
    )
    parser.add_argument(
        "--runtime-profile",
        help="Explicitly use runtime/profiles/<name>/mods/mod-list.json",
    )
    parser.add_argument("--filter", help="Substring filter passed to runner.run(filter)")
    parser.add_argument("--with-mod", action="append", help="Extra mod to enable (repeatable)")
    parser.add_argument("--with-dlc", action="store_true", help="Enable all installed DLCs")
    parser.add_argument("--setting", action="append", help="Override startup setting KEY=VALUE (repeatable)")
    cc_group = parser.add_mutually_exclusive_group()
    cc_group.add_argument("--config-change", dest="config_change", action="store_true", default=None)
    cc_group.add_argument("--no-config-change", dest="config_change", action="store_false", default=None)
    parser.add_argument("--save", help="Save to test with --test-save (name, steam:X, profile:P:X, or path)")
    parser.add_argument("--ticks", type=int, default=None, help="Safety tick cap for --test-ticks (default: profile or 10)")
    parser.add_argument("--keep", action="store_true", help="Keep temporary run directory on pass")
    parser.add_argument("-v", "--verbose", action="store_true", help="Print every test case line")
    args = parser.parse_args()

    lower_process_priority()
    paths = load_paths()
    ws_mod_dir = Path(paths["MODS_WORKSPACE_DIR"]) / args.mod
    if not (ws_mod_dir / "info.json").is_file():
        print(f"Error: Mod '{args.mod}' not found under {paths['MODS_WORKSPACE_DIR']}", file=sys.stderr)
        sys.exit(1)

    manifest_file = ws_mod_dir / "tests" / "manifest.lua"
    harness_file = ws_mod_dir / "tests" / "harness.lua"
    if not (manifest_file.is_file() and harness_file.is_file()):
        print(
            f"Error: Standardized test harness files not found in {ws_mod_dir / 'tests'}.\n"
            f"Expected tests/manifest.lua and tests/harness.lua registering via workspace-test-harness.",
            file=sys.stderr,
        )
        sys.exit(1)

    if args.list_profiles:
        profs = _list_profiles(ws_mod_dir)
        if not profs:
            print(f"No declarative profiles found in {ws_mod_dir / 'tests' / 'profiles'}")
            return
        for p in profs:
            flag = "" if p.enabled else " [disabled]"
            print(f"  {p.name}{flag}: {p.description or '(no description)'}")
        return

    install_dir = resolve_install_dir(paths)

    if args.all_profiles:
        profs = [p for p in _list_profiles(ws_mod_dir) if p.enabled]
        if not profs:
            print(
                f"Error: No enabled profiles found in {ws_mod_dir / 'tests' / 'profiles'}",
                file=sys.stderr,
            )
            sys.exit(1)
        results: list[tuple[str, bool, str]] = []
        for p in profs:
            p = _apply_cli_overrides(p, args)
            ok, msg = run_profile(args.mod, ws_mod_dir, p, paths, install_dir, args.keep, args.verbose)
            results.append((p.name, ok, msg))
        passed_cnt = sum(1 for _, ok, _ in results if ok)
        print(f"\nSummary: {passed_cnt}/{len(results)} profiles passed")
        for pname, ok, msg in results:
            status = "OK" if ok else "FAILED"
            print(f"  {status:6s} {pname}: {msg}")
        sys.exit(0 if passed_cnt == len(results) else 1)

    if args.runtime_profile:
        profile = TestProfile(name=f"runtime:{args.runtime_profile}", runtime_profile=args.runtime_profile)
    elif args.profile:
        decl_path = ws_mod_dir / "tests" / "profiles" / f"{args.profile}.json"
        if decl_path.is_file():
            profile = _load_declarative_profile(decl_path)
        else:
            rt_ml = Path(paths["FACTORIO_PROFILES_DIR"]) / args.profile / "mods" / "mod-list.json"
            if rt_ml.is_file():
                profile = TestProfile(name=f"runtime:{args.profile}", runtime_profile=args.profile)
            else:
                print(
                    f"Error: Profile '{args.profile}' not found in {decl_path.parent} "
                    f"or {Path(paths['FACTORIO_PROFILES_DIR'])}.",
                    file=sys.stderr,
                )
                sys.exit(1)
    else:
        base_path = ws_mod_dir / "tests" / "profiles" / "base.json"
        if base_path.is_file():
            profile = _load_declarative_profile(base_path)
        else:
            profile = TestProfile(name="base", dlcs=False, mods=[], config_change=True)

    profile = _apply_cli_overrides(profile, args)
    ok, _ = run_profile(args.mod, ws_mod_dir, profile, paths, install_dir, args.keep, args.verbose)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
