#!/usr/bin/env python3
"""Standalone-first Factorio launcher with persistent profiles & auto-GC'd temp runs.

Usage:
  ./tools/run-factorio.py                              # Launch active standalone with default profile
  ./tools/run-factorio.py --profile dev-sa             # Use persistent profile (keeps caches/saves)
  ./tools/run-factorio.py --temp-run --with-mod my-mod --base-only --check-data
  ./tools/run-factorio.py --log [N] [--last-run]       # Tail factorio-current.log
  ./tools/run-factorio.py --gc-runs [--all] [--dry-run]
  ./tools/run-factorio.py --list-profiles | --list-runs
  ./tools/run-factorio.py --steam                      # Launch Steam reference install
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
from typing import Any

from factorio_env import (
    dir_size_bytes,
    ensure_profile,
    format_bytes,
    gc_temp_runs,
    is_pid_alive,
    load_paths,
    parse_semver,
    read_mod_info,
    resolve_install_dir,
    validate_profile_name,
    write_run_config,
)

DLC_MODS = ("elevated-rails", "quality", "space-age")
BUILTIN_MODS = {"core", "base", *DLC_MODS}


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
    spec: str, paths: dict[str, str], active_profile: str
) -> tuple[str, Path]:
    """Resolve a mod spec to (mod_name, source_path)."""
    p = Path(spec).expanduser()
    if p.exists():
        info = read_mod_info(p)
        if info and info.get("name"):
            return str(info["name"]), p.resolve()
        if p.is_file() and p.suffix.lower() == ".zip":
            return p.stem.rsplit("_", 1)[0], p.resolve()
        return p.name, p.resolve()

    ws_mod = Path(paths["MODS_WORKSPACE_DIR"]) / spec
    if ws_mod.is_dir() and (ws_mod / "info.json").is_file():
        info = read_mod_info(ws_mod)
        return str((info or {}).get("name") or spec), ws_mod.resolve()

    dev_mod_dir = paths.get("DEV_MODS_WORKSPACE_DIR")
    if dev_mod_dir:
        dev_mod = Path(dev_mod_dir) / spec
        if dev_mod.is_dir() and (dev_mod / "info.json").is_file():
            info = read_mod_info(dev_mod)
            return str((info or {}).get("name") or spec), dev_mod.resolve()

    cache_dir = Path(paths["FACTORIO_MOD_CACHE_DIR"])
    if (cache_dir / spec).is_file():
        info = read_mod_info(cache_dir / spec)
        name = str((info or {}).get("name") or spec.rsplit("_", 1)[0])
        return name, (cache_dir / spec).resolve()
    found = _find_mod_in_dir(cache_dir, spec)
    if found:
        return spec, found.resolve()

    profile_mods = Path(paths["FACTORIO_PROFILES_DIR"]) / active_profile / "mods"
    found = _find_mod_in_dir(profile_mods, spec)
    if found:
        return spec, found.resolve()

    default_profile = paths.get("FACTORIO_DEFAULT_PROFILE", "default")
    if default_profile != active_profile:
        default_mods = Path(paths["FACTORIO_PROFILES_DIR"]) / default_profile / "mods"
        found = _find_mod_in_dir(default_mods, spec)
        if found:
            return spec, found.resolve()

    steam_mods = Path(paths["STEAM_FACTORIO_MODS_DIR"])
    found = _find_mod_in_dir(steam_mods, spec)
    if found:
        return spec, found.resolve()

    print(
        f"Error: Could not resolve mod '{spec}' from path, workspace mods/, "
        "runtime/mod-cache/, profile mods/, or Steam mods/.",
        file=sys.stderr,
    )
    sys.exit(1)


def resolve_save_source(spec: str, paths: dict[str, str], active_profile: str) -> Path:
    """Resolve a save spec (steam:X, profile:P:X, save name, or path)."""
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
        candidate = Path(paths["FACTORIO_PROFILES_DIR"]) / active_profile / "saves" / name
        if candidate.is_file():
            return candidate

    print(f"Error: Save not found for '{spec}'.", file=sys.stderr)
    sys.exit(1)


def create_temp_run(
    args, paths: dict[str, str], install_dir: Path, active_profile: str
) -> Path:
    """Create an isolated ephemeral run directory under FACTORIO_RUNS_DIR."""
    if not args.no_gc:
        gc_temp_runs(paths)

    runs_dir = Path(paths["FACTORIO_RUNS_DIR"])
    runs_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir = runs_dir / f"{stamp}-{os.getpid()}-{secrets.token_hex(2)}"
    for sub in ("config", "mods", "saves", "script-output"):
        (run_dir / sub).mkdir(parents=True, exist_ok=True)

    write_run_config(run_dir, cache_prototype_data=False)

    mods_dir = run_dir / "mods"
    linked_mods: list[str] = []

    if args.mod_list:
        ml_path = Path(args.mod_list).expanduser().resolve()
        if not ml_path.is_file():
            print(f"Error: mod-list.json not found: {ml_path}", file=sys.stderr)
            sys.exit(1)
        ml_data = json.loads(ml_path.read_text(encoding="utf-8"))
        shutil.copy2(ml_path, mods_dir / "mod-list.json")
        for entry in ml_data.get("mods", []):
            m_name = entry.get("name", "")
            if entry.get("enabled") and m_name and m_name not in BUILTIN_MODS:
                resolved_name, src_path = resolve_mod_source(m_name, paths, active_profile)
                dest = mods_dir / (
                    resolved_name if src_path.is_dir() else src_path.name
                )
                if not dest.exists():
                    dest.symlink_to(src_path)
                linked_mods.append(resolved_name)

    for spec in args.with_mod or []:
        mod_name, src_path = resolve_mod_source(spec, paths, active_profile)
        dest_name = mod_name if src_path.is_dir() else src_path.name
        dest = mods_dir / dest_name
        if dest.is_symlink() or dest.exists():
            dest.unlink()
        dest.symlink_to(src_path)
        if mod_name not in linked_mods:
            linked_mods.append(mod_name)

    if not args.mod_list:
        data_dir = install_dir / "data"
        mod_entries = [{"name": "base", "enabled": True}]
        for dlc in DLC_MODS:
            installed_dlc = (data_dir / dlc).is_dir()
            enabled = False if args.base_only else installed_dlc
            if installed_dlc or args.base_only:
                mod_entries.append({"name": dlc, "enabled": enabled})
        for mod_name in linked_mods:
            if mod_name not in BUILTIN_MODS:
                mod_entries.append({"name": mod_name, "enabled": True})
        (mods_dir / "mod-list.json").write_text(
            json.dumps({"mods": mod_entries}, indent=2) + "\n", encoding="utf-8"
        )

    for save_spec in args.copy_save or []:
        src_save = resolve_save_source(save_spec, paths, active_profile)
        shutil.copy2(src_save, run_dir / "saves" / src_save.name)

    if args.seed_cache_from:
        validate_profile_name(args.seed_cache_from)
        src_crop = (
            Path(paths["FACTORIO_PROFILES_DIR"]) / args.seed_cache_from / "crop-cache.dat"
        )
        if src_crop.is_file():
            dst_crop = run_dir / "crop-cache.dat"
            try:
                os.link(src_crop, dst_crop)
            except OSError:
                shutil.copy2(src_crop, dst_crop)

    meta = {
        "created_at": time.time(),
        "pid": os.getpid(),
        "status": "running",
        "version": install_dir.name,
        "mods": linked_mods,
        "base_only": bool(args.base_only),
    }
    (run_dir / ".run-meta.json").write_text(
        json.dumps(meta, indent=2) + "\n", encoding="utf-8"
    )
    return run_dir


def _tail_file(path: Path, lines: int) -> None:
    if not path.is_file():
        print(f"Log file not found: {path}", file=sys.stderr)
        sys.exit(1)
    content = path.read_text(encoding="utf-8", errors="replace").splitlines()
    for line in content[-lines:]:
        print(line)


def cmd_list_profiles(paths: dict[str, str]) -> None:
    profiles_dir = Path(paths["FACTORIO_PROFILES_DIR"])
    default_prof = paths.get("FACTORIO_DEFAULT_PROFILE", "default")
    if not profiles_dir.is_dir():
        print(f"No persistent profiles yet ({profiles_dir} does not exist).")
        return
    entries = sorted(p for p in profiles_dir.iterdir() if p.is_dir())
    if not entries:
        print(f"No persistent profiles in {profiles_dir}.")
        return
    print(f"Persistent profiles ({profiles_dir}):")
    for p in entries:
        marker = "*" if p.name == default_prof else " "
        mods_dir = p / "mods"
        mod_count = (
            sum(
                1
                for m in mods_dir.iterdir()
                if (m.is_dir() and (m / "info.json").is_file())
                or (m.is_file() and m.suffix == ".zip")
            )
            if mods_dir.is_dir()
            else 0
        )
        saves_dir = p / "saves"
        save_count = len(list(saves_dir.glob("*.zip"))) if saves_dir.is_dir() else 0
        caches = [
            name
            for name in ("crop-cache.dat", "data-cache.dat")
            if (p / name).is_file()
        ]
        cache_txt = f", caches: {', '.join(caches)}" if caches else ""
        print(f"  {marker} {p.name:16s} mods={mod_count}, saves={save_count}{cache_txt}")


def cmd_list_runs(paths: dict[str, str]) -> None:
    runs_dir = Path(paths["FACTORIO_RUNS_DIR"])
    if not runs_dir.is_dir():
        print(f"No temp runs ({runs_dir} does not exist).")
        return
    runs = sorted(
        p for p in runs_dir.iterdir() if p.is_dir() and (p / ".run-meta.json").is_file()
    )
    if not runs:
        print(f"No temp runs in {runs_dir}.")
        return
    now = time.time()
    print(f"Temp runs ({runs_dir}):")
    for r in runs:
        try:
            meta = json.loads((r / ".run-meta.json").read_text(encoding="utf-8"))
        except Exception:
            meta = {}
        status = meta.get("status", "unknown")
        if status == "running" and not is_pid_alive(int(meta.get("pid") or 0)):
            status = "stale"
        created = float(meta.get("created_at") or r.stat().st_mtime)
        age_min = max(0.0, (now - created) / 60.0)
        age_txt = f"{age_min:.0f}m" if age_min < 120 else f"{age_min / 60.0:.1f}h"
        exit_code = meta.get("exit_code")
        rc_txt = f"rc={exit_code}" if exit_code is not None else "-"
        size_txt = format_bytes(dir_size_bytes(r))
        print(f"  {r.name}  [{status:8s}] {rc_txt:6s} age={age_txt:>6s} size={size_txt:>9s}")


def cmd_gc_runs(args, paths: dict[str, str]) -> None:
    runs_dir = Path(paths["FACTORIO_RUNS_DIR"])
    if not runs_dir.is_dir():
        print("No temp runs directory to clean.")
        return

    candidates = gc_temp_runs(
        paths,
        max_age_hours=args.max_age_hours,
        max_count=args.max_count,
        remove_all=args.all,
        dry_run=True,
    )
    total_bytes = sum(dir_size_bytes(p) for p in candidates)
    if args.dry_run:
        print(
            f"[dry-run] Would remove {len(candidates)} temp run(s) "
            f"({format_bytes(total_bytes)}):"
        )
        for p in candidates:
            print(f"  {p}")
        return

    removed = gc_temp_runs(
        paths,
        max_age_hours=args.max_age_hours,
        max_count=args.max_count,
        remove_all=args.all,
        dry_run=False,
    )
    print(f"Removed {len(removed)} temp run(s), freed {format_bytes(total_bytes)}.")


def _newest_temp_run(paths: dict[str, str]) -> Path | None:
    runs_dir = Path(paths["FACTORIO_RUNS_DIR"])
    if not runs_dir.is_dir():
        return None
    runs = sorted(
        (p for p in runs_dir.iterdir() if p.is_dir() and (p / ".run-meta.json").is_file()),
        key=lambda p: p.stat().st_mtime,
    )
    return runs[-1] if runs else None


def main() -> None:
    argv = sys.argv[1:]
    if "--" in argv:
        idx = argv.index("--")
        our_argv = argv[:idx]
        dash_args = argv[idx + 1 :]
    else:
        our_argv = argv
        dash_args = []

    parser = argparse.ArgumentParser(
        description="Standalone-first Factorio launcher with profiles & ephemeral temp runs"
    )
    parser.add_argument("--version", dest="version", help="Standalone version ID or number")
    parser.add_argument("--steam", action="store_true", help="Use Steam install instead of standalone")
    parser.add_argument("--profile", help="Persistent profile name (default: default)")
    parser.add_argument("--temp-run", "--ephemeral", action="store_true", help="Run in an isolated auto-GC'd temp directory")
    parser.add_argument("--with-mod", action="append", help="Mod name/path to include in --temp-run (repeatable)")
    parser.add_argument("--mod-list", help="mod-list.json to use in --temp-run")
    parser.add_argument("--base-only", action="store_true", help="Disable DLC mods in --temp-run")
    parser.add_argument("--copy-save", action="append", help="Copy save into --temp-run (steam:X, profile:P:X, or path)")
    parser.add_argument("--seed-cache-from", help="Seed crop-cache.dat into --temp-run from a profile")
    parser.add_argument("--rm", action="store_true", help="Remove --temp-run directory immediately after exit")
    parser.add_argument("--no-gc", action="store_true", help="Skip automatic temp-run GC before --temp-run")
    parser.add_argument("--check-data", action="store_true", help="Run --dump-data --check-unused-prototype-data")
    parser.add_argument("--log", nargs="?", const=80, type=int, metavar="N", help="Tail last N lines of factorio-current.log (default: 80)")
    parser.add_argument("--last-run", action="store_true", help="With --log, inspect the newest temp run log")
    parser.add_argument("--clear-cache", action="store_true", help="Remove crop-cache.dat and data-cache.dat from profile")
    parser.add_argument("--gc-runs", action="store_true", help="Garbage-collect temp runs in runtime/runs/")
    parser.add_argument("--max-age-hours", type=float, default=None, help="GC age threshold in hours")
    parser.add_argument("--max-count", type=int, default=None, help="GC max retained finished runs")
    parser.add_argument("--all", action="store_true", help="With --gc-runs, remove all non-running temp runs")
    parser.add_argument("--dry-run", action="store_true", help="With --gc-runs, show what would be removed")
    parser.add_argument("--list-profiles", action="store_true", help="List persistent profiles")
    parser.add_argument("--list-runs", action="store_true", help="List temp runs")

    args, unknown_args = parser.parse_known_args(our_argv)
    extra_args = unknown_args + dash_args
    paths = load_paths()

    if args.list_profiles:
        cmd_list_profiles(paths)
        return
    if args.list_runs:
        cmd_list_runs(paths)
        return
    if args.gc_runs:
        cmd_gc_runs(args, paths)
        return

    default_profile = paths.get("FACTORIO_DEFAULT_PROFILE", "default")
    active_profile = args.profile or default_profile

    if args.log is not None:
        if args.last_run:
            last_run = _newest_temp_run(paths)
            if not last_run:
                print("Error: No temp runs found.", file=sys.stderr)
                sys.exit(1)
            log_path = last_run / "factorio-current.log"
        elif args.steam:
            log_path = Path(paths["STEAM_FACTORIO_LOG_FILE"])
        else:
            profile_dir = ensure_profile(paths, active_profile)
            log_path = profile_dir / "factorio-current.log"
        _tail_file(log_path, args.log)
        return

    if args.clear_cache:
        if args.steam:
            print("Error: Refusing to clear Steam cache (read-only reference).", file=sys.stderr)
            sys.exit(1)
        profile_dir = ensure_profile(paths, active_profile)
        removed_caches = []
        for fname in ("crop-cache.dat", "data-cache.dat"):
            target = profile_dir / fname
            if target.is_file():
                target.unlink()
                removed_caches.append(fname)
        print(
            f"Cleared cache in profile '{active_profile}': "
            + (", ".join(removed_caches) if removed_caches else "(none present)")
        )
        if not args.check_data and not args.temp_run and not extra_args:
            return

    if not args.temp_run and (args.with_mod or args.mod_list or args.base_only or args.copy_save):
        print(
            "Error: --with-mod / --mod-list / --base-only / --copy-save require --temp-run.",
            file=sys.stderr,
        )
        sys.exit(1)

    install_dir = resolve_install_dir(
        paths, version_spec=args.version, use_steam=args.steam
    )
    factorio_bin = (install_dir / "bin" / "x64" / "factorio").resolve()
    if not factorio_bin.is_file():
        print(f"Error: Factorio binary not found: {factorio_bin}", file=sys.stderr)
        sys.exit(1)

    run_dir: Path | None = None
    cmd: list[str] = [str(factorio_bin)]

    if args.steam:
        if args.temp_run:
            run_dir = create_temp_run(args, paths, install_dir, active_profile)
            cmd.extend(["-c", str(run_dir / "config" / "config.ini")])
            cmd.extend(["--mod-directory", str(run_dir / "mods")])
    else:
        if args.temp_run:
            run_dir = create_temp_run(args, paths, install_dir, active_profile)
            user_data_dir = run_dir
            cmd.extend(["-c", str(user_data_dir / "config" / "config.ini")])
            cmd.extend(["--mod-directory", str(user_data_dir / "mods")])
        else:
            user_data_dir = ensure_profile(paths, active_profile)
            cmd.extend(["-c", str(user_data_dir / "config" / "config.ini")])

    if args.check_data:
        print("Running Factorio prototype load check...")
        cmd.extend(["--dump-data", "--check-unused-prototype-data"])

    cmd.extend(extra_args)

    if run_dir is not None:
        print(f"Temp run dir: {run_dir}")
        print(f"Log: {run_dir / 'factorio-current.log'}")

    exit_code = 1
    proc: subprocess.Popen | None = None
    try:
        proc = subprocess.Popen(cmd)
        if run_dir is not None:
            meta_path = run_dir / ".run-meta.json"
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                meta["pid"] = proc.pid
                meta["command"] = cmd
                meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
            except Exception:
                pass
        exit_code = proc.wait()
    except KeyboardInterrupt:
        if proc and proc.poll() is None:
            proc.terminate()
            exit_code = proc.wait()
        else:
            exit_code = 130
    finally:
        if run_dir is not None:
            if args.rm:
                shutil.rmtree(run_dir, ignore_errors=True)
            else:
                meta_path = run_dir / ".run-meta.json"
                if meta_path.is_file():
                    try:
                        meta = json.loads(meta_path.read_text(encoding="utf-8"))
                        meta["status"] = "finished"
                        meta["exit_code"] = exit_code
                        meta["finished_at"] = time.time()
                        meta_path.write_text(
                            json.dumps(meta, indent=2) + "\n", encoding="utf-8"
                        )
                    except Exception:
                        pass

    sys.exit(exit_code)


if __name__ == "__main__":
    main()
