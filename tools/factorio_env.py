#!/usr/bin/env python3
"""Shared environment, credential, profile, and temp-run helpers for Factorio tools."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
PATHS_FILE = WORKSPACE_ROOT / "factorio-paths.env"
PROFILE_NAME_RE = re.compile(r"^[a-zA-Z0-9._-]+$")
CRED_LINE_RE = re.compile(r"^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$")
TOKEN_PARAM_RE = re.compile(r"(token=)[^&\s\"']+")
BEARER_RE = re.compile(r"(Bearer\s+)\S+")
SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:[-.+].*)?$")


def load_paths() -> dict[str, str]:
    """Load path configuration by sourcing factorio-paths.env in bash."""
    res = subprocess.run(
        ["bash", "-c", 'source "$1" && env -0', "_", str(PATHS_FILE)],
        capture_output=True,
        check=True,
    )
    env_map: dict[str, str] = {}
    for entry in res.stdout.split(b"\x00"):
        if not entry or b"=" not in entry:
            continue
        k, v = entry.split(b"=", 1)
        env_map[k.decode("utf-8", errors="surrogateescape")] = v.decode(
            "utf-8", errors="surrogateescape"
        )
    return env_map


def _strip_matching_quotes(val: str) -> str:
    val = val.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
        return val[1:-1]
    return val


def load_credentials(paths: dict[str, str]) -> dict[str, str]:
    """Load Factorio credentials directly from FACTORIO_CREDENTIALS_FILE and env.

    Never executes the credentials file through a shell.
    """
    creds: dict[str, str] = {
        "FACTORIO_USERNAME": "",
        "FACTORIO_TOKEN": "",
        "FACTORIO_MOD_PORTAL_API_KEY": "",
    }
    cred_path = Path(
        paths.get("FACTORIO_CREDENTIALS_FILE")
        or (WORKSPACE_ROOT / "factorio-credentials.env")
    )
    if cred_path.is_file():
        st = cred_path.stat()
        if stat.S_IMODE(st.st_mode) & 0o077:
            print(
                f"Warning: {cred_path} has permissive permissions; run: chmod 600 {cred_path}",
                file=sys.stderr,
            )
        for raw_line in cred_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            m = CRED_LINE_RE.match(line)
            if not m:
                continue
            key, val = m.group(1), _strip_matching_quotes(m.group(2))
            creds[key] = val

    for key in list(creds.keys()):
        env_val = os.environ.get(key, "").strip()
        if env_val:
            creds[key] = env_val
    return creds


def require_download_credentials(paths: dict[str, str]) -> tuple[str, str]:
    """Return (username, token) or exit with instructions."""
    creds = load_credentials(paths)
    user = creds.get("FACTORIO_USERNAME", "").strip()
    token = creds.get("FACTORIO_TOKEN", "").strip()
    if not user or not token:
        cred_file = paths.get(
            "FACTORIO_CREDENTIALS_FILE", str(WORKSPACE_ROOT / "factorio-credentials.env")
        )
        print(
            "Error: FACTORIO_USERNAME and FACTORIO_TOKEN are required.\n"
            f"Populate them in {cred_file} (see factorio-credentials.env.example) "
            "or export them in your environment.",
            file=sys.stderr,
        )
        sys.exit(1)
    return user, token


def require_mod_portal_api_key(paths: dict[str, str]) -> str:
    """Return FACTORIO_MOD_PORTAL_API_KEY or exit with instructions."""
    creds = load_credentials(paths)
    api_key = creds.get("FACTORIO_MOD_PORTAL_API_KEY", "").strip()
    if not api_key:
        cred_file = paths.get(
            "FACTORIO_CREDENTIALS_FILE", str(WORKSPACE_ROOT / "factorio-credentials.env")
        )
        print(
            "Error: FACTORIO_MOD_PORTAL_API_KEY is required for Mod Portal uploads.\n"
            f"Populate it in {cred_file} (see factorio-credentials.env.example) "
            "or export it in your environment.",
            file=sys.stderr,
        )
        sys.exit(1)
    return api_key


def redact_secrets(text: str, extra_secrets: list[str] | None = None) -> str:
    """Scrub tokens, Bearer headers, and explicit secret strings from text."""
    out = TOKEN_PARAM_RE.sub(r"\1***", text)
    out = BEARER_RE.sub(r"\1***", out)
    if extra_secrets:
        for secret in extra_secrets:
            if secret:
                out = out.replace(secret, "***")
    return out


def resolve_version_dir(versions_dir: Path, version_spec: str) -> Path:
    """Resolve a specific installed version directory by full name or version suffix."""
    if not versions_dir.is_dir():
        print(
            f"Error: Versions directory does not exist: {versions_dir}\n"
            "Install a standalone version first: ./tools/factorio-install.py install experimental --use",
            file=sys.stderr,
        )
        sys.exit(1)

    exact = versions_dir / version_spec
    if exact.is_dir() and not exact.name.startswith("."):
        return exact

    matches = sorted(
        p
        for p in versions_dir.iterdir()
        if p.is_dir()
        and not p.name.startswith(".")
        and p.name.endswith(f"-{version_spec}")
    )
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        names = ", ".join(m.name for m in matches)
        print(
            f"Error: Version '{version_spec}' is ambiguous; matches: {names}",
            file=sys.stderr,
        )
        sys.exit(1)

    print(
        f"Error: Standalone version '{version_spec}' not found in {versions_dir}.\n"
        "Run './tools/factorio-install.py list' to see installed versions.",
        file=sys.stderr,
    )
    sys.exit(1)


def resolve_install_dir(
    paths: dict[str, str], version_spec: str | None = None, use_steam: bool = False
) -> Path:
    """Resolve the Factorio installation directory (standalone or Steam reference)."""
    if use_steam:
        steam_dir = Path(paths["STEAM_FACTORIO_INSTALL_DIR"])
        if not (steam_dir / "bin" / "x64" / "factorio").exists():
            print(
                f"Error: Steam Factorio binary not found under {steam_dir}",
                file=sys.stderr,
            )
            sys.exit(1)
        return steam_dir

    if version_spec:
        return resolve_version_dir(Path(paths["FACTORIO_VERSIONS_DIR"]), version_spec)

    install_dir = Path(paths["FACTORIO_INSTALL_DIR"])
    if install_dir.is_symlink() and not install_dir.exists():
        print(
            f"Error: Active Factorio symlink {install_dir} is broken.\n"
            "Run './tools/factorio-install.py list' or install a version with "
            "'./tools/factorio-install.py install experimental --use'.",
            file=sys.stderr,
        )
        sys.exit(1)
    if not (install_dir / "bin" / "x64" / "factorio").exists():
        print(
            f"Error: Standalone Factorio is not installed at {install_dir}.\n"
            "Install one with: ./tools/factorio-install.py install experimental --use\n"
            "(Or pass --steam to use the Steam installation for debugging.)",
            file=sys.stderr,
        )
        sys.exit(1)
    return install_dir.resolve()


def validate_profile_name(profile_name: str) -> str:
    """Validate that a profile name is safe for filesystem paths."""
    if not PROFILE_NAME_RE.fullmatch(profile_name) or profile_name in (".", ".."):
        print(
            f"Error: Invalid profile name '{profile_name}'. "
            "Use only letters, digits, dots, underscores, and hyphens.",
            file=sys.stderr,
        )
        sys.exit(1)
    return profile_name


def _write_minimal_config(config_path: Path, user_data_dir: Path, cache_prototype_data: bool = False) -> None:
    lines = [
        "[path]",
        "read-data=__PATH__executable__/../../data",
        f"write-data={user_data_dir.resolve()}",
    ]
    if cache_prototype_data:
        lines.extend(["", "[other]", "cache-prototype-data=true"])
    config_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def ensure_profile(paths: dict[str, str], profile_name: str) -> Path:
    """Ensure a persistent standalone profile directory and default config.ini exist."""
    validate_profile_name(profile_name)
    profile_dir = Path(paths["FACTORIO_PROFILES_DIR"]) / profile_name
    for sub in ("config", "mods", "saves", "script-output"):
        (profile_dir / sub).mkdir(parents=True, exist_ok=True)
    config_path = profile_dir / "config" / "config.ini"
    if not config_path.exists():
        _write_minimal_config(config_path, profile_dir, cache_prototype_data=False)
    return profile_dir


def write_run_config(user_data_dir: Path, cache_prototype_data: bool = False) -> Path:
    """Write a clean config/config.ini for an ephemeral run directory."""
    config_dir = user_data_dir / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    config_path = config_dir / "config.ini"
    _write_minimal_config(config_path, user_data_dir, cache_prototype_data=cache_prototype_data)
    return config_path


def read_mod_info(path: Path) -> dict[str, Any] | None:
    """Read info.json from a mod directory or .zip archive."""
    if path.is_dir():
        info_file = path / "info.json"
        if info_file.is_file():
            try:
                return json.loads(info_file.read_text(encoding="utf-8"))
            except Exception:
                return None
        return None
    if path.is_file() and path.suffix.lower() == ".zip":
        try:
            with zipfile.ZipFile(path, "r") as zf:
                for name in zf.namelist():
                    parts = name.split("/")
                    if len(parts) == 2 and parts[1] == "info.json":
                        return json.loads(zf.read(name).decode("utf-8"))
        except Exception:
            return None
    return None


def parse_semver(version: str) -> tuple[int, ...]:
    """Parse X.Y.Z into an integer tuple for sorting."""
    m = SEMVER_RE.match(version.strip())
    if m:
        return (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    parts = []
    for part in version.split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def is_pid_alive(pid: int) -> bool:
    """Return True if a process with the given PID exists."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def dir_size_bytes(path: Path) -> int:
    """Compute total regular file size under path without following symlinks."""
    total = 0
    for root, _dirs, files in os.walk(path, followlinks=False):
        root_p = Path(root)
        for fname in files:
            fpath = root_p / fname
            try:
                if not fpath.is_symlink():
                    total += fpath.stat().st_size
            except OSError:
                pass
    return total


def format_bytes(num_bytes: int) -> str:
    """Human-readable byte formatter."""
    size = float(num_bytes)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024.0 or unit == "GiB":
            if unit == "B":
                return f"{int(size)} {unit}"
            return f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{num_bytes} B"


def _read_run_meta(run_dir: Path) -> dict[str, Any] | None:
    meta_file = run_dir / ".run-meta.json"
    if not meta_file.is_file():
        return None
    try:
        return json.loads(meta_file.read_text(encoding="utf-8"))
    except Exception:
        return {}


def gc_temp_runs(
    paths: dict[str, str],
    max_age_hours: float | None = None,
    max_count: int | None = None,
    remove_all: bool = False,
    dry_run: bool = False,
) -> list[Path]:
    """Garbage-collect finished/stale ephemeral run directories under FACTORIO_RUNS_DIR.

    Only removes direct subdirectories containing `.run-meta.json` whose PID is no
    longer running. Never follows symlinks.
    """
    runs_dir = Path(paths["FACTORIO_RUNS_DIR"])
    if not runs_dir.is_dir():
        return []

    if max_age_hours is None:
        max_age_hours = float(paths.get("FACTORIO_RUN_TTL_HOURS", "24"))
    if max_count is None:
        max_count = int(paths.get("FACTORIO_RUN_MAX_COUNT", "20"))

    now = time.time()
    candidates: list[tuple[float, Path]] = []

    for entry in sorted(runs_dir.iterdir()):
        if entry.is_symlink() or not entry.is_dir():
            continue
        meta = _read_run_meta(entry)
        if meta is None:
            continue
        pid = meta.get("pid")
        if meta.get("status") == "running" and isinstance(pid, int) and is_pid_alive(pid):
            continue
        created_at = meta.get("created_at")
        if isinstance(created_at, (int, float)):
            ts = float(created_at)
        else:
            ts = entry.stat().st_mtime
        candidates.append((ts, entry))

    candidates.sort(key=lambda item: item[0])  # oldest first
    to_remove: list[Path] = []
    kept: list[tuple[float, Path]] = []

    for ts, entry in candidates:
        age_hours = (now - ts) / 3600.0
        if remove_all or (max_age_hours >= 0 and age_hours > max_age_hours):
            to_remove.append(entry)
        else:
            kept.append((ts, entry))

    if not remove_all and max_count >= 0 and len(kept) > max_count:
        overflow = len(kept) - max_count
        for _ts, entry in kept[:overflow]:
            to_remove.append(entry)

    if not dry_run:
        for entry in to_remove:
            shutil.rmtree(entry, ignore_errors=True)

    return to_remove
