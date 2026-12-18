#!/usr/bin/env python3
"""Read-only Steam Factorio debugging interop (inspect & import saves/mods/settings).

Never modifies anything inside STEAM_FACTORIO_INSTALL_DIR or STEAM_FACTORIO_USER_DATA_DIR.

Usage:
  ./tools/steam-interop.py status
  ./tools/steam-interop.py saves
  ./tools/steam-interop.py import-save <save-name> [--profile <name>] [--dest <dir>] [--as <new-name>] [--force]
  ./tools/steam-interop.py mods
  ./tools/steam-interop.py import-mods [<mod-name>...] [--all] [--enabled-only] [--profile <name>] [--with-mod-list] [--with-settings]
  ./tools/steam-interop.py import-mod-settings [--profile <name>] [--dest <dir>] [--force]
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from factorio_env import (
    ensure_profile,
    format_bytes,
    load_paths,
    parse_semver,
    read_mod_info,
)


def _read_steam_mod_list(steam_mods_dir: Path) -> dict[str, bool]:
    ml = steam_mods_dir / "mod-list.json"
    if not ml.is_file():
        return {}
    try:
        data = json.loads(ml.read_text(encoding="utf-8"))
        return {
            entry["name"]: bool(entry.get("enabled", False))
            for entry in data.get("mods", [])
            if "name" in entry
        }
    except Exception:
        return {}


def _read_steam_version(steam_bin: Path) -> str:
    if not steam_bin.is_file():
        return ""
    try:
        res = subprocess.run(
            [str(steam_bin), "--version"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip().splitlines()[0]
    except Exception:
        pass
    return ""


def cmd_status(_args, paths: dict[str, str]) -> None:
    install_dir = Path(paths["STEAM_FACTORIO_INSTALL_DIR"])
    steam_bin = Path(paths["STEAM_FACTORIO_BIN"])
    user_dir = Path(paths["STEAM_FACTORIO_USER_DATA_DIR"])
    saves_dir = Path(paths["STEAM_FACTORIO_SAVES_DIR"])
    mods_dir = Path(paths["STEAM_FACTORIO_MODS_DIR"])

    print("Steam Factorio Install:")
    if install_dir.is_dir():
        ver = _read_steam_version(steam_bin) or "(binary not runnable or missing)"
        print(f"  dir:     {install_dir}")
        print(f"  version: {ver}")
    else:
        print(f"  dir:     not accessible ({install_dir})")

    print("Steam User Data (read-only):")
    if user_dir.is_dir():
        saves = list(saves_dir.glob("*.zip")) if saves_dir.is_dir() else []
        mods = (
            [
                p
                for p in mods_dir.iterdir()
                if (p.is_file() and p.suffix == ".zip")
                or (p.is_dir() and (p / "info.json").is_file())
            ]
            if mods_dir.is_dir()
            else []
        )
        print(f"  dir:     {user_dir}")
        print(f"  saves:   {len(saves)} ({saves_dir})")
        print(f"  mods:    {len(mods)} ({mods_dir})")
    else:
        print(f"  dir:     not accessible ({user_dir})")


def cmd_saves(_args, paths: dict[str, str]) -> None:
    saves_dir = Path(paths["STEAM_FACTORIO_SAVES_DIR"])
    if not saves_dir.is_dir():
        print(f"Error: Steam saves directory not accessible: {saves_dir}", file=sys.stderr)
        sys.exit(1)

    saves = sorted(
        (p for p in saves_dir.glob("*.zip") if p.is_file()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not saves:
        print(f"No .zip saves found in {saves_dir}")
        return

    print(f"Steam saves ({saves_dir}):")
    for s in saves:
        st = s.stat()
        dt = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")
        print(f"  {dt}  {format_bytes(st.st_size):>10s}  {s.name}")


def cmd_import_save(args, paths: dict[str, str]) -> None:
    saves_dir = Path(paths["STEAM_FACTORIO_SAVES_DIR"])
    if not saves_dir.is_dir():
        print(f"Error: Steam saves directory not accessible: {saves_dir}", file=sys.stderr)
        sys.exit(1)

    src_name = args.save if args.save.endswith(".zip") else f"{args.save}.zip"
    src_path = saves_dir / src_name
    if not src_path.is_file():
        print(f"Error: Steam save not found: {src_path}", file=sys.stderr)
        sys.exit(1)

    if args.dest:
        dest_dir = Path(args.dest).expanduser().resolve()
        dest_dir.mkdir(parents=True, exist_ok=True)
    else:
        profile_name = args.profile or paths.get("FACTORIO_DEFAULT_PROFILE", "default")
        dest_dir = ensure_profile(paths, profile_name) / "saves"

    out_name = args.as_name or src_path.name
    if not out_name.endswith(".zip"):
        out_name += ".zip"
    dest_path = dest_dir / out_name

    if dest_path.exists() and not args.force:
        print(
            f"Error: Destination save already exists: {dest_path} (pass --force to overwrite)",
            file=sys.stderr,
        )
        sys.exit(1)

    shutil.copy2(src_path, dest_path)
    print(f"Imported save {src_path.name} -> {dest_path}")


def cmd_mods(_args, paths: dict[str, str]) -> None:
    mods_dir = Path(paths["STEAM_FACTORIO_MODS_DIR"])
    if not mods_dir.is_dir():
        print(f"Error: Steam mods directory not accessible: {mods_dir}", file=sys.stderr)
        sys.exit(1)

    enabled_map = _read_steam_mod_list(mods_dir)
    entries = sorted(mods_dir.iterdir(), key=lambda p: p.name.lower())
    items: list[tuple[str, str, str, str]] = []
    for entry in entries:
        if entry.is_file() and entry.suffix.lower() == ".zip":
            info = read_mod_info(entry)
            name = (info or {}).get("name") or entry.stem.rsplit("_", 1)[0]
            ver = (info or {}).get("version", "?")
            kind = "zip"
        elif entry.is_dir() and (entry / "info.json").is_file():
            info = read_mod_info(entry)
            name = (info or {}).get("name") or entry.name
            ver = (info or {}).get("version", "?")
            kind = "dir"
        else:
            continue

        status = (
            "enabled"
            if enabled_map.get(name) is True
            else ("disabled" if name in enabled_map else "unlisted")
        )
        items.append((name, ver, kind, status))

    if not items:
        print(f"No mods found in {mods_dir}")
        return

    print(f"Steam mods ({mods_dir}):")
    for name, ver, kind, status in items:
        print(f"  [{status:8s}] {name} {ver} ({kind})")


def cmd_import_mods(args, paths: dict[str, str]) -> None:
    steam_mods_dir = Path(paths["STEAM_FACTORIO_MODS_DIR"])
    if not steam_mods_dir.is_dir():
        print(
            f"Error: Steam mods directory not accessible: {steam_mods_dir}",
            file=sys.stderr,
        )
        sys.exit(1)

    enabled_map = _read_steam_mod_list(steam_mods_dir)
    zips = sorted(p for p in steam_mods_dir.glob("*.zip") if p.is_file())

    by_mod_name: dict[str, list[tuple[tuple[int, ...], Path]]] = {}
    by_filename: dict[str, Path] = {}
    for z in zips:
        by_filename[z.name] = z
        info = read_mod_info(z)
        m_name = (info or {}).get("name") or z.stem.rsplit("_", 1)[0]
        m_ver = (info or {}).get("version", "0.0.0")
        by_mod_name.setdefault(m_name, []).append((parse_semver(str(m_ver)), z))

    selected: list[Path] = []
    if args.all:
        selected = zips
    elif args.enabled_only:
        for name, is_enabled in sorted(enabled_map.items()):
            if not is_enabled:
                continue
            candidates = by_mod_name.get(name, [])
            if candidates:
                candidates.sort(key=lambda item: item[0])
                selected.append(candidates[-1][1])
    elif args.mods:
        for spec in args.mods:
            if spec in by_filename:
                selected.append(by_filename[spec])
            elif spec in by_mod_name:
                candidates = sorted(by_mod_name[spec], key=lambda item: item[0])
                selected.append(candidates[-1][1])
            else:
                print(f"Warning: '{spec}' not found as a .zip in {steam_mods_dir}", file=sys.stderr)
    else:
        print(
            "Error: Specify mod name(s), --all, or --enabled-only.",
            file=sys.stderr,
        )
        sys.exit(1)

    cache_dir = Path(paths["FACTORIO_MOD_CACHE_DIR"])
    cache_dir.mkdir(parents=True, exist_ok=True)

    profile_mods_dir: Path | None = None
    if args.profile:
        profile_mods_dir = ensure_profile(paths, args.profile) / "mods"

    if (args.with_mod_list or args.with_settings) and profile_mods_dir is None:
        profile_mods_dir = (
            ensure_profile(paths, paths.get("FACTORIO_DEFAULT_PROFILE", "default"))
            / "mods"
        )

    copied_count = 0
    for src in selected:
        cache_dest = cache_dir / src.name
        if not cache_dest.exists() or args.force:
            shutil.copy2(src, cache_dest)
            print(f"  [cached] {cache_dest.name}")
        else:
            print(f"  [exists] {cache_dest.name}")
        copied_count += 1

        if profile_mods_dir is not None:
            link_dest = profile_mods_dir / src.name
            if args.copy:
                if link_dest.is_symlink():
                    link_dest.unlink()
                shutil.copy2(cache_dest, link_dest)
            else:
                if link_dest.is_symlink() or link_dest.exists():
                    link_dest.unlink()
                link_dest.symlink_to(cache_dest.resolve())

    if args.with_mod_list and profile_mods_dir is not None:
        src_ml = steam_mods_dir / "mod-list.json"
        if src_ml.is_file():
            shutil.copy2(src_ml, profile_mods_dir / "mod-list.json")
            print(f"  [copied] mod-list.json -> {profile_mods_dir}")
        else:
            print("  Warning: mod-list.json not found in Steam mods dir", file=sys.stderr)

    if args.with_settings and profile_mods_dir is not None:
        src_ms = steam_mods_dir / "mod-settings.dat"
        if src_ms.is_file():
            shutil.copy2(src_ms, profile_mods_dir / "mod-settings.dat")
            print(f"  [copied] mod-settings.dat -> {profile_mods_dir}")
        else:
            print("  Warning: mod-settings.dat not found in Steam mods dir", file=sys.stderr)

    print(f"Processed {copied_count} Steam mod archive(s).")


def cmd_import_mod_settings(args, paths: dict[str, str]) -> None:
    steam_mods_dir = Path(paths["STEAM_FACTORIO_MODS_DIR"])
    src = steam_mods_dir / "mod-settings.dat"
    if not src.is_file():
        print(f"Error: Steam mod-settings.dat not found at {src}", file=sys.stderr)
        sys.exit(1)

    if args.dest:
        dest_dir = Path(args.dest).expanduser().resolve()
        dest_dir.mkdir(parents=True, exist_ok=True)
    else:
        profile_name = args.profile or paths.get("FACTORIO_DEFAULT_PROFILE", "default")
        dest_dir = ensure_profile(paths, profile_name) / "mods"

    dest = dest_dir / "mod-settings.dat"
    if dest.exists() and not args.force:
        print(
            f"Error: {dest} already exists (pass --force to overwrite)",
            file=sys.stderr,
        )
        sys.exit(1)

    shutil.copy2(src, dest)
    print(f"Imported mod-settings.dat -> {dest}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Read-only Steam Factorio debugging interop"
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Show Steam install and user-data accessibility")
    sub.add_parser("saves", help="List Steam saves (newest first)")

    p_isave = sub.add_parser("import-save", help="Copy a save from Steam into a standalone profile or directory")
    p_isave.add_argument("save", help="Save name (with or without .zip)")
    p_isave.add_argument("--profile", help="Target standalone profile (default: default)")
    p_isave.add_argument("--dest", help="Target directory instead of profile saves/")
    p_isave.add_argument("--as", dest="as_name", help="Rename save on import")
    p_isave.add_argument("--force", action="store_true", help="Overwrite existing save")

    sub.add_parser("mods", help="List mods in Steam mods directory")

    p_imods = sub.add_parser("import-mods", help="Copy .zip mod archives from Steam into runtime/mod-cache (and optionally a profile)")
    p_imods.add_argument("mods", nargs="*", help="Mod names or .zip filenames")
    p_imods.add_argument("--all", action="store_true", help="Import all .zip mods from Steam")
    p_imods.add_argument("--enabled-only", action="store_true", help="Import mods enabled in Steam mod-list.json")
    p_imods.add_argument("--profile", help="Also link/copy imported mods into profile's mods/")
    p_imods.add_argument("--copy", action="store_true", help="Copy into profile instead of symlinking")
    p_imods.add_argument("--with-mod-list", action="store_true", help="Copy Steam mod-list.json into profile")
    p_imods.add_argument("--with-settings", action="store_true", help="Copy Steam mod-settings.dat into profile")
    p_imods.add_argument("--force", action="store_true", help="Overwrite cached archives")

    p_ims = sub.add_parser("import-mod-settings", help="Copy mod-settings.dat from Steam")
    p_ims.add_argument("--profile", help="Target standalone profile (default: default)")
    p_ims.add_argument("--dest", help="Target mods directory instead of profile mods/")
    p_ims.add_argument("--force", action="store_true", help="Overwrite existing mod-settings.dat")

    args = parser.parse_args()
    paths = load_paths()

    if args.cmd == "status":
        cmd_status(args, paths)
    elif args.cmd == "saves":
        cmd_saves(args, paths)
    elif args.cmd == "import-save":
        cmd_import_save(args, paths)
    elif args.cmd == "mods":
        cmd_mods(args, paths)
    elif args.cmd == "import-mods":
        cmd_import_mods(args, paths)
    elif args.cmd == "import-mod-settings":
        cmd_import_mod_settings(args, paths)


if __name__ == "__main__":
    main()
