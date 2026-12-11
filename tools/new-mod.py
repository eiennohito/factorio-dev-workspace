#!/usr/bin/env python3
"""Scaffold a new Factorio 2.1 mod under mods/<name>/.

Usage:
  ./tools/new-mod.py my-mod --title "My Mod" --author eien [--settings] [--no-data] [--no-control]
"""

import argparse
import json
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
MODS_DIR = WORKSPACE_ROOT / "mods"


def main():
    parser = argparse.ArgumentParser(description="Create a new Factorio mod skeleton")
    parser.add_argument("name", help="Internal mod name (lowercase letters, digits, hyphens, underscores)")
    parser.add_argument("--title", help="Human-readable mod title")
    parser.add_argument("--author", default="eien", help="Mod author (default: eien)")
    parser.add_argument("--description", default="", help="Short mod description")
    parser.add_argument("--factorio-version", default="2.1", help="Target Factorio version (default: 2.1)")
    parser.add_argument("--space-age", action="store_true", help="Add space-age as a dependency")
    parser.add_argument("--settings", action="store_true", help="Include settings.lua")
    parser.add_argument("--no-data", action="store_true", help="Skip data.lua")
    parser.add_argument("--no-control", action="store_true", help="Skip control.lua")
    parser.add_argument("--no-git", action="store_true", help="Do not run git init in the new mod directory")
    args = parser.parse_args()

    if not re.fullmatch(r"[a-zA-Z0-9_-]+", args.name):
        print("Error: mod name must contain only letters, digits, hyphens, or underscores.", file=sys.stderr)
        sys.exit(1)

    mod_dir = MODS_DIR / args.name
    if mod_dir.exists():
        print(f"Error: {mod_dir} already exists.", file=sys.stderr)
        sys.exit(1)

    title = args.title or args.name.replace("-", " ").replace("_", " ").title()
    deps = ["base >= 2.1"]
    if args.space_age:
        deps.append("space-age >= 2.1")

    mod_dir.mkdir(parents=True)
    (mod_dir / "locale" / "en").mkdir(parents=True)

    info = {
        "name": args.name,
        "version": "0.1.0",
        "title": title,
        "author": args.author,
        "factorio_version": args.factorio_version,
        "dependencies": deps,
        "description": args.description or f"{title} mod for Factorio.",
    }
    (mod_dir / "info.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")

    (mod_dir / "locale" / "en" / f"{args.name}.cfg").write_text(
        f"[mod-name]\n{args.name}={title}\n\n"
        f"[mod-description]\n{args.name}={info['description']}\n",
        encoding="utf-8",
    )

    today = date.today().isoformat()
    (mod_dir / "changelog.txt").write_text(
        "---------------------------------------------------------------------------------------------------\n"
        "Version: 0.1.0\n"
        f"Date: {today}\n"
        "  Features:\n"
        "    - Initial release.\n",
        encoding="utf-8",
    )

    if args.settings:
        (mod_dir / "settings.lua").write_text(
            f"-- Startup/runtime settings for {args.name}\n"
            "-- data:extend({\n"
            "--   {\n"
            "--     type = \"bool-setting\",\n"
            f"--     name = \"{args.name}-enabled\",\n"
            "--     setting_type = \"startup\",\n"
            "--     default_value = true,\n"
            "--   }\n"
            "-- })\n",
            encoding="utf-8",
        )

    if not args.no_data:
        (mod_dir / "data.lua").write_text(
            f"-- Prototype definitions for {args.name}\n",
            encoding="utf-8",
        )

    if not args.no_control:
        (mod_dir / "control.lua").write_text(
            f"-- Runtime scripting for {args.name}\n"
            "-- Remember: Factorio 2.0+ uses `storage` (not `global`) for persistent state.\n\n"
            "script.on_init(function()\n"
            "  storage = storage or {}\n"
            "end)\n",
            encoding="utf-8",
        )

    (mod_dir / ".gitignore").write_text(
        "# Build / archive outputs\n"
        "*.zip\n\n"
        "# Python / dev tool caches\n"
        "__pycache__/\n"
        "*.pyc\n\n"
        "# Image source files\n"
        "*.xcf\n"
        "*.psd\n\n"
        "# Editor & OS junk\n"
        ".DS_Store\n"
        "Thumbs.db\n"
        "*.swp\n"
        "*.swo\n"
        "*~\n"
        ".vscode/\n"
        ".idea/\n",
        encoding="utf-8",
    )

    if not args.no_git:
        subprocess.run(["git", "init"], cwd=mod_dir, check=True)

    print(f"Created mod scaffold at {mod_dir}")
    print(f"Next: ./tools/link-mod.sh {args.name}")


if __name__ == "__main__":
    main()
