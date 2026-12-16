#!/usr/bin/env python3
"""Static validator for a Factorio mod under mods/<name>/.

Checks:
  1. info.json schema, version format, and directory name match
  2. Lua syntax for all .lua files (via luajit -bl for Lua 5.1/5.2 compatibility, falling back to luac -p)
  3. Locale .cfg syntax (UTF-8 without BOM, valid sections, key=value lines)
  4. Common Factorio 2.0+/2.1 pitfalls (e.g. `global.` instead of `storage.` in control stage)

Usage:
  ./tools/check-mod.py <mod-name>
  ./tools/check-mod.py --all
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
MODS_DIR = WORKSPACE_ROOT / "mods"

REQUIRED_INFO_FIELDS = ("name", "version", "title", "author", "factorio_version")
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
GLOBAL_USAGE_RE = re.compile(r"(?<![.\w])global\s*(\.|\[)")


def resolve_mod_dir(name: str) -> Path:
    p = Path(name)
    if p.is_dir() and (p / "info.json").is_file():
        return p.resolve()
    candidate = MODS_DIR / name
    if candidate.is_dir():
        return candidate
    print(f"Error: mod directory not found for '{name}'", file=sys.stderr)
    sys.exit(1)


def check_info_json(mod_dir: Path, errors: list, warnings: list):
    info_path = mod_dir / "info.json"
    if not info_path.is_file():
        errors.append("Missing info.json")
        return
    try:
        info = json.loads(info_path.read_text(encoding="utf-8"))
    except Exception as e:
        errors.append(f"Invalid JSON in info.json: {e}")
        return

    for field in REQUIRED_INFO_FIELDS:
        if not info.get(field):
            errors.append(f"info.json missing required field '{field}'")

    name = info.get("name", "")
    if name and mod_dir.name not in (name, f"{name}_{info.get('version', '')}"):
        warnings.append(
            f"Directory name '{mod_dir.name}' does not match info.json name '{name}'"
        )

    version = info.get("version", "")
    if version and not VERSION_RE.match(version):
        errors.append(f"info.json version '{version}' must be X.Y.Z")


def check_lua_files(mod_dir: Path, errors: list, warnings: list):
    luajit = shutil.which("luajit")
    luac = shutil.which("luac")
    if not luajit and not luac:
        warnings.append("Neither luajit nor luac found; skipping Lua syntax check")
        return

    for lua_file in sorted(mod_dir.rglob("*.lua")):
        rel = lua_file.relative_to(mod_dir)
        if luajit:
            res = subprocess.run(
                [luajit, "-bl", str(lua_file), "/dev/null"],
                capture_output=True,
                text=True,
            )
        else:
            res = subprocess.run(
                [luac, "-p", str(lua_file)],
                capture_output=True,
                text=True,
            )
        if res.returncode != 0:
            msg = (res.stderr or res.stdout).strip()
            errors.append(f"Lua syntax error in {rel}: {msg}")

        # Factorio 2.0+ pitfall check in control-stage files
        if lua_file.name == "control.lua" or "scripts" in rel.parts or "tests" in rel.parts:
            text = lua_file.read_text(encoding="utf-8", errors="replace")
            for idx, line in enumerate(text.splitlines(), 1):
                stripped = line.lstrip()
                if stripped.startswith("--"):
                    continue
                if GLOBAL_USAGE_RE.search(line):
                    warnings.append(
                        f"{rel}:{idx}: uses `global` — Factorio 2.0+ renamed persistent state table to `storage`"
                    )


def check_locale_files(mod_dir: Path, errors: list, warnings: list):
    locale_dir = mod_dir / "locale"
    if not locale_dir.is_dir():
        return
    for cfg in sorted(locale_dir.rglob("*.cfg")):
        rel = cfg.relative_to(mod_dir)
        raw = cfg.read_bytes()
        if raw.startswith(b"\xef\xbb\xbf"):
            warnings.append(f"{rel}: has UTF-8 BOM (Factorio prefers UTF-8 without BOM)")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as e:
            errors.append(f"{rel}: not valid UTF-8 ({e})")
            continue
        section = None
        seen = set()
        for idx, line in enumerate(text.splitlines(), 1):
            s = line.strip()
            if not s or s.startswith(";") or s.startswith("#"):
                continue
            if s.startswith("[") and s.endswith("]"):
                section = s[1:-1]
                continue
            if "=" not in s:
                errors.append(f"{rel}:{idx}: expected 'key=value' or '[section]', got: {s}")
                continue
            key = s.split("=", 1)[0].strip()
            full_key = (section, key)
            if full_key in seen:
                warnings.append(f"{rel}:{idx}: duplicate key '{key}' in section [{section or ''}]")
            seen.add(full_key)


def check_mod(mod_dir: Path) -> bool:
    errors = []
    warnings = []
    check_info_json(mod_dir, errors, warnings)
    check_lua_files(mod_dir, errors, warnings)
    check_locale_files(mod_dir, errors, warnings)

    print(f"Checking {mod_dir.name}:")
    for w in warnings:
        print(f"  WARN:  {w}")
    for e in errors:
        print(f"  ERROR: {e}")
    if not errors and not warnings:
        print("  OK (no issues)")
    elif not errors:
        print(f"  OK ({len(warnings)} warning(s))")
    else:
        print(f"  FAILED ({len(errors)} error(s), {len(warnings)} warning(s))")
    return not errors


def main():
    parser = argparse.ArgumentParser(description="Static checker for Factorio mods")
    parser.add_argument("mod", nargs="?", help="Mod name under mods/ or path to mod directory")
    parser.add_argument("--all", action="store_true", help="Check all mods in mods/")
    args = parser.parse_args()

    if args.all:
        mod_dirs = sorted(p for p in MODS_DIR.iterdir() if p.is_dir() and (p / "info.json").is_file())
        if not mod_dirs:
            print("No mods found in mods/.")
            return
        ok = all(check_mod(d) for d in mod_dirs)
        sys.exit(0 if ok else 1)

    if not args.mod:
        parser.error("Provide a mod name or --all")

    ok = check_mod(resolve_mod_dir(args.mod))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
