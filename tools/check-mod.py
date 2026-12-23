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
import tempfile
import urllib.parse
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
MODS_DIR = WORKSPACE_ROOT / "mods"
DEV_MODS_DIR = WORKSPACE_ROOT / "dev-mods"
API_CACHE_DIR = WORKSPACE_ROOT / ".cache" / "factorio-api"
STUBS_DIR = API_CACHE_DIR / "stubs"
LUARC_PATH = WORKSPACE_ROOT / ".luarc.json"
GEN_STUBS_SCRIPT = Path(__file__).resolve().parent / "gen-lua-stubs.py"

REQUIRED_INFO_FIELDS = ("name", "version", "title", "author", "factorio_version")
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
GLOBAL_USAGE_RE = re.compile(r"(?<![.\w])global\s*(\.|\[)")
BYTECODE_ENV_RE = re.compile(
    r"^\s*\d+\s+\[(\d+)\]\s+(GETTABUP|SETTABUP)\b.*;\s+_ENV\s+\"([^\"]+)\""
)
ALLOW_GLOBALS_RE = re.compile(r"--\s*check-mod:\s*allow-globals\s+(.+)")

LUA52_GLOBALS = frozenset({
    "_G", "_VERSION", "assert", "bit32", "collectgarbage", "coroutine",
    "debug", "error", "getmetatable", "ipairs", "load", "loadstring",
    "math", "next", "os", "pairs", "pcall", "print", "rawequal",
    "rawget", "rawlen", "rawset", "require", "select", "setmetatable",
    "string", "table", "tonumber", "tostring", "type", "unpack", "xpcall",
})
FACTORIO_COMMON_GLOBALS = frozenset({
    "defines", "helpers", "log", "serpent", "table_size",
})
SETTINGS_ONLY_GLOBALS = frozenset({
    "data", "mods", "feature_flags",
})
DATA_ONLY_GLOBALS = frozenset({
    "data", "mods", "feature_flags", "settings", "util",
    "circuit_connector_definitions", "universal_connector_template",
    "default_circuit_wire_max_distance",
})
CONTROL_ONLY_GLOBALS = frozenset({
    "commands", "game", "localised_print", "prototypes", "rcon",
    "remote", "rendering", "script", "settings", "storage",
})


def classify_lua_stage(rel: Path) -> str:
    if rel.name in ("settings.lua", "settings-updates.lua", "settings-final-fixes.lua"):
        return "settings"
    if rel.name in ("data.lua", "data-updates.lua", "data-final-fixes.lua") or "prototypes" in rel.parts:
        return "data"
    if rel.name == "control.lua" or any(p in rel.parts for p in ("scripts", "migrations", "tests")):
        return "control"
    return "shared"


def parse_allowed_globals_directive(text: str) -> set[str]:
    allowed: set[str] = set()
    for line in text.splitlines():
        m = ALLOW_GLOBALS_RE.search(line)
        if m:
            for tok in re.split(r"[\s,]+", m.group(1).strip()):
                if tok:
                    allowed.add(tok)
    return allowed


def check_lua_globals(
    luac_bin: str,
    lua_file: Path,
    rel: Path,
    text: str,
    errors: list,
    warnings: list,
) -> None:
    if "tools" in rel.parts:
        return
    res = subprocess.run(
        [luac_bin, "-l", "-p", str(lua_file)],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        return

    stage = classify_lua_stage(rel)
    file_allowed = parse_allowed_globals_directive(text)
    base_allowed = LUA52_GLOBALS | FACTORIO_COMMON_GLOBALS | file_allowed
    if stage == "settings":
        allowed = base_allowed | SETTINGS_ONLY_GLOBALS
    elif stage == "data":
        allowed = base_allowed | DATA_ONLY_GLOBALS
    elif stage == "control":
        allowed = base_allowed | CONTROL_ONLY_GLOBALS
    else:
        allowed = base_allowed | DATA_ONLY_GLOBALS | CONTROL_ONLY_GLOBALS

    control_strict_globals = CONTROL_ONLY_GLOBALS - {"settings"}
    grouped: dict[tuple[str, str], list[int]] = {}
    for line in res.stdout.splitlines():
        m = BYTECODE_ENV_RE.search(line)
        if not m:
            continue
        lineno = int(m.group(1))
        op = m.group(2)
        name = m.group(3)
        if op == "GETTABUP" and name in allowed:
            continue
        if op == "SETTABUP" and name in file_allowed:
            continue
        grouped.setdefault((op, name), []).append(lineno)

    for (op, name), lines in grouped.items():
        first_line = lines[0]
        count_suffix = f" ({len(lines)}×)" if len(lines) > 1 else ""
        if stage == "control":
            if op == "SETTABUP":
                errors.append(
                    f"{rel}:{first_line}: writes to global '{name}' — use 'local'{count_suffix}"
                )
            else:
                errors.append(
                    f"{rel}:{first_line}: undefined or wrong-stage global '{name}'{count_suffix}"
                )
        else:
            if op == "GETTABUP" and stage in ("settings", "data") and name in control_strict_globals:
                errors.append(
                    f"{rel}:{first_line}: uses runtime-only global '{name}' in {stage} stage{count_suffix}"
                )
            elif op == "SETTABUP":
                warnings.append(
                    f"{rel}:{first_line}: writes to global '{name}' ({stage} stage){count_suffix}"
                )
            else:
                warnings.append(
                    f"{rel}:{first_line}: unknown or implicit global '{name}' ({stage} stage){count_suffix}"
                )


def resolve_mod_dir(name: str) -> Path:
    p = Path(name)
    if p.is_dir() and (p / "info.json").is_file():
        return p.resolve()
    for base_dir in (MODS_DIR, DEV_MODS_DIR):
        candidate = base_dir / name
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
        if ".git" in rel.parts:
            continue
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

        text = lua_file.read_text(encoding="utf-8", errors="replace")

        if luac:
            check_lua_globals(luac, lua_file, rel, text, errors, warnings)

        # Factorio 2.0+ pitfall check in control-stage files
        if lua_file.name == "control.lua" or "scripts" in rel.parts or "tests" in rel.parts:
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


def check_lua_types(
    mod_dir: Path, errors: list, warnings: list, strict: bool = False
) -> None:
    luals = shutil.which("lua-language-server")
    if not luals:
        return

    if not STUBS_DIR.is_dir() or not (STUBS_DIR / "classes.lua").is_file():
        if (API_CACHE_DIR / "runtime-api.json").is_file() and GEN_STUBS_SCRIPT.is_file():
            subprocess.run([sys.executable, str(GEN_STUBS_SCRIPT)], capture_output=True)
    if not STUBS_DIR.is_dir():
        warnings.append("Missing Factorio LuaLS stubs; run ./tools/sync-api-docs.sh or ./tools/gen-lua-stubs.py")
        return

    if LUARC_PATH.is_file():
        cfg = json.loads(LUARC_PATH.read_text(encoding="utf-8"))
    else:
        cfg = {
            "runtime.version": "Lua 5.2",
            "runtime.path": ["?.lua", "?/init.lua"],
            "workspace.checkThirdParty": False,
        }

    cfg["workspace.library"] = [str(STUBS_DIR.resolve())]
    ignore_dirs = set(cfg.get("workspace.ignoreDir") or [])
    ignore_dirs.update({".git", "tools"})
    cfg["workspace.ignoreDir"] = sorted(ignore_dirs)

    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        cfg_path = td_path / "luarc.json"
        out_path = td_path / "check.json"
        log_path = td_path / "logs"
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

        subprocess.run(
            [
                luals,
                f"--check={mod_dir.resolve()}",
                f"--configpath={cfg_path}",
                "--check_format=json",
                f"--check_out_path={out_path}",
                f"--logpath={log_path}",
                "--checklevel=Warning",
            ],
            capture_output=True,
            text=True,
        )

        if not out_path.is_file():
            return
        raw = out_path.read_text(encoding="utf-8").strip()
        if not raw:
            return
        try:
            report = json.loads(raw)
        except json.JSONDecodeError as e:
            warnings.append(f"LuaLS JSON parse failed: {e}")
            return

        if not isinstance(report, dict):
            return

        mod_resolved = mod_dir.resolve()
        for uri, diags in sorted(report.items()):
            parsed_path = Path(urllib.parse.unquote(urllib.parse.urlparse(uri).path)).resolve()
            try:
                rel = parsed_path.relative_to(mod_resolved)
            except ValueError:
                continue
            if ".git" in rel.parts or "tools" in rel.parts:
                continue
            stage = classify_lua_stage(rel)
            for d in diags:
                line = int(d.get("range", {}).get("start", {}).get("line", 0)) + 1
                code = d.get("code") or "diag"
                msg = (d.get("message") or "").replace("\n", " ").strip()
                sev = int(d.get("severity", 2))
                formatted = f"{rel}:{line}: [luals/{code}] {msg}"
                if strict:
                    errors.append(formatted)
                elif sev == 1 and not (code == "undefined-global" and stage != "control"):
                    errors.append(formatted)
                else:
                    warnings.append(formatted)


def check_mod(mod_dir: Path, run_typecheck: bool = True, strict: bool = False) -> bool:
    errors = []
    warnings = []
    check_info_json(mod_dir, errors, warnings)
    check_lua_files(mod_dir, errors, warnings)
    check_locale_files(mod_dir, errors, warnings)
    if run_typecheck:
        check_lua_types(mod_dir, errors, warnings, strict=strict)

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
    parser.add_argument("--no-typecheck", action="store_true", help="Skip lua-language-server type checking")
    parser.add_argument("--strict", action="store_true", help="Promote LuaLS warnings to errors")
    args = parser.parse_args()

    run_typecheck = not args.no_typecheck
    if args.all:
        mod_dirs = []
        for base_dir in (MODS_DIR, DEV_MODS_DIR):
            if base_dir.is_dir():
                mod_dirs.extend(
                    p for p in sorted(base_dir.iterdir())
                    if p.is_dir() and (p / "info.json").is_file()
                )
        if not mod_dirs:
            print("No mods found in mods/ or dev-mods/.")
            return
        ok = all(check_mod(d, run_typecheck=run_typecheck, strict=args.strict) for d in mod_dirs)
        sys.exit(0 if ok else 1)

    if not args.mod:
        parser.error("Provide a mod name or --all")

    ok = check_mod(resolve_mod_dir(args.mod), run_typecheck=run_typecheck, strict=args.strict)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
