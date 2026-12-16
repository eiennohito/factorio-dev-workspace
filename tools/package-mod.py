#!/usr/bin/env python3
"""Package a Factorio mod into dist/<name>_<version>.zip.

Usage:
  ./tools/package-mod.py <mod-name>
"""

import argparse
import json
import sys
import zipfile
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
MODS_DIR = WORKSPACE_ROOT / "mods"
DIST_DIR = WORKSPACE_ROOT / "dist"

EXCLUDED_DIRS = {".git", ".github", ".vscode", ".idea", "__pycache__", "tools", "dev", "tests"}
EXCLUDED_SUFFIXES = {".xcf", ".psd", ".swp", ".swo", ".zip"}
EXCLUDED_NAMES = {".DS_Store", "Thumbs.db", ".gitignore", ".gitattributes"}


def main():
    parser = argparse.ArgumentParser(description="Package a Factorio mod as a release zip")
    parser.add_argument("mod", help="Mod name under mods/")
    args = parser.parse_args()

    mod_dir = MODS_DIR / args.mod
    info_path = mod_dir / "info.json"
    if not info_path.is_file():
        print(f"Error: {info_path} not found.", file=sys.stderr)
        sys.exit(1)

    info = json.loads(info_path.read_text(encoding="utf-8"))
    name = info["name"]
    version = info["version"]
    root_prefix = f"{name}_{version}"

    DIST_DIR.mkdir(parents=True, exist_ok=True)
    out_zip = DIST_DIR / f"{root_prefix}.zip"

    file_count = 0
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(mod_dir.rglob("*")):
            if path.is_dir():
                continue
            rel = path.relative_to(mod_dir)
            if any(part in EXCLUDED_DIRS for part in rel.parts):
                continue
            if path.name in EXCLUDED_NAMES or path.suffix.lower() in EXCLUDED_SUFFIXES:
                continue
            zf.write(path, arcname=f"{root_prefix}/{rel.as_posix()}")
            file_count += 1

    print(f"Packaged {file_count} files -> {out_zip}")


if __name__ == "__main__":
    main()
