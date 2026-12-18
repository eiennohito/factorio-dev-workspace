#!/usr/bin/env python3
"""Manage standalone Factorio installations under runtime/versions/.

Usage:
  ./tools/factorio-install.py latest [--json]
  ./tools/factorio-install.py install [version|stable|experimental|latest] [--build expansion|alpha|headless] [--use]
  ./tools/factorio-install.py install [version|auto] --from-archive <path.tar.xz> [--use]
  ./tools/factorio-install.py list
  ./tools/factorio-install.py use <id-or-version> [--no-sync-api]
  ./tools/factorio-install.py remove <id-or-version> [--force]
  ./tools/factorio-install.py info
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from factorio_env import (
    WORKSPACE_ROOT,
    dir_size_bytes,
    format_bytes,
    load_credentials,
    load_paths,
    redact_secrets,
    require_download_credentials,
    resolve_version_dir,
)

LATEST_RELEASES_URL = "https://factorio.com/api/latest-releases"
DOWNLOAD_URL_TEMPLATE = (
    "https://www.factorio.com/get-download/{version}/{build}/{distro}?{query}"
)
XZ_MAGIC = b"\xfd7zXZ\x00"
GZIP_MAGIC = b"\x1f\x8b"
VERSION_OUTPUT_RE = re.compile(r"Version:\s*(\d+\.\d+\.\d+)")


def fetch_latest_releases() -> dict:
    """Fetch JSON from factorio.com/api/latest-releases."""
    req = urllib.request.Request(
        LATEST_RELEASES_URL,
        headers={"User-Agent": "factorio-mod-workspace/1.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        print(f"Error fetching latest releases: {e}", file=sys.stderr)
        sys.exit(1)


def is_valid_archive(path: Path) -> bool:
    """Verify archive starts with xz or gzip magic bytes."""
    if not path.is_file() or path.stat().st_size < 16:
        return False
    with open(path, "rb") as f:
        head = f.read(6)
    return head.startswith(XZ_MAGIC) or head.startswith(GZIP_MAGIC)


def read_binary_version(factorio_bin: Path) -> str:
    """Run `<factorio> --version` and return the first line (or empty string)."""
    if not factorio_bin.is_file():
        return ""
    try:
        res = subprocess.run(
            [str(factorio_bin), "--version"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip().splitlines()[0]
    except Exception:
        pass
    return ""


def download_archive(
    url: str, dest: Path, extra_secrets: list[str]
) -> None:
    """Stream-download a Factorio archive to dest via a .part temp file."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part_path = dest.with_name(dest.name + ".part")
    if part_path.exists():
        part_path.unlink()

    req = urllib.request.Request(
        url, headers={"User-Agent": "factorio-mod-workspace/1.0"}
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            content_type = resp.headers.get("Content-Type", "")
            if "text/html" in content_type.lower():
                raise RuntimeError(
                    "Server returned HTML instead of an archive. "
                    "Check FACTORIO_USERNAME, FACTORIO_TOKEN, and account ownership/expansion entitlement."
                )
            total_hdr = resp.headers.get("Content-Length")
            total_bytes = int(total_hdr) if total_hdr and total_hdr.isdigit() else 0
            downloaded = 0
            last_report = 0
            with open(part_path, "wb") as out:
                while True:
                    chunk = resp.read(1024 * 256)
                    if not chunk:
                        break
                    out.write(chunk)
                    downloaded += len(chunk)
                    if total_bytes > 0:
                        pct = int(downloaded * 100 / total_bytes)
                        if pct >= last_report + 10 or downloaded == total_bytes:
                            last_report = pct
                            print(
                                f"  Downloaded {format_bytes(downloaded)} / {format_bytes(total_bytes)} ({pct}%)",
                                flush=True,
                            )
                    elif downloaded - last_report >= 32 * 1024 * 1024:
                        last_report = downloaded
                        print(f"  Downloaded {format_bytes(downloaded)}...", flush=True)
    except urllib.error.HTTPError as e:
        if part_path.exists():
            part_path.unlink()
        msg = redact_secrets(f"HTTP {e.code} {e.reason}", extra_secrets)
        print(f"Error downloading Factorio: {msg}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        if part_path.exists():
            part_path.unlink()
        msg = redact_secrets(str(e), extra_secrets)
        print(f"Error downloading Factorio: {msg}", file=sys.stderr)
        sys.exit(1)

    if not is_valid_archive(part_path):
        part_path.unlink(missing_ok=True)
        print(
            "Error: Downloaded file is not a valid .tar.xz or .tar.gz archive. "
            "Check FACTORIO_USERNAME / FACTORIO_TOKEN and account entitlement.",
            file=sys.stderr,
        )
        sys.exit(1)

    part_path.replace(dest)


def extract_archive(archive: Path, tmp_extract_dir: Path) -> Path:
    """Extract archive into tmp_extract_dir and return the Factorio root dir."""
    if tmp_extract_dir.exists():
        shutil.rmtree(tmp_extract_dir)
    tmp_extract_dir.mkdir(parents=True, exist_ok=True)

    tar_bin = shutil.which("tar")
    if tar_bin:
        res = subprocess.run(
            [tar_bin, "-xf", str(archive), "-C", str(tmp_extract_dir)],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            raise RuntimeError(f"tar extraction failed: {res.stderr.strip()}")
    else:
        with tarfile.open(archive, "r:*") as tf:
            tf.extractall(tmp_extract_dir, filter="data")

    direct_bin = tmp_extract_dir / "bin" / "x64" / "factorio"
    if direct_bin.is_file():
        return tmp_extract_dir

    nested = tmp_extract_dir / "factorio"
    if (nested / "bin" / "x64" / "factorio").is_file():
        return nested

    for candidate in tmp_extract_dir.iterdir():
        if candidate.is_dir() and (candidate / "bin" / "x64" / "factorio").is_file():
            return candidate

    raise RuntimeError(
        f"Extracted archive {archive} does not contain bin/x64/factorio"
    )


def set_active_version(paths: dict[str, str], version_dir: Path, sync_api: bool) -> None:
    """Point runtime/current symlink to version_dir and optionally sync API docs."""
    current_link = Path(paths["FACTORIO_INSTALL_DIR"])
    current_link.parent.mkdir(parents=True, exist_ok=True)

    if current_link.exists() and not current_link.is_symlink():
        print(
            f"Error: {current_link} exists and is not a symlink; cannot switch versions.",
            file=sys.stderr,
        )
        sys.exit(1)

    try:
        rel_target = os.path.relpath(version_dir, current_link.parent)
    except ValueError:
        rel_target = str(version_dir)

    if current_link.is_symlink() or current_link.exists():
        current_link.unlink()
    current_link.symlink_to(rel_target)
    print(f"Active standalone Factorio -> {version_dir.name} ({current_link} -> {rel_target})")

    if sync_api and (version_dir / "doc-html" / "runtime-api.json").is_file():
        sync_script = WORKSPACE_ROOT / "tools" / "sync-api-docs.sh"
        if sync_script.is_file():
            res = subprocess.run([str(sync_script)], check=False)
            if res.returncode != 0:
                print("Warning: sync-api-docs.sh returned non-zero status.", file=sys.stderr)


def cmd_latest(args, paths: dict[str, str]) -> None:
    data = fetch_latest_releases()
    if args.json:
        print(json.dumps(data, indent=2))
        return
    default_channel = paths.get("FACTORIO_DEFAULT_CHANNEL", "experimental")
    for channel in ("stable", "experimental"):
        info = data.get(channel, {})
        suffix = " (default)" if channel == default_channel else ""
        print(f"{channel}{suffix}:")
        for build in ("expansion", "alpha", "headless", "demo"):
            if build in info:
                print(f"  {build:10s} {info[build]}")


def cmd_install(args, paths: dict[str, str]) -> None:
    versions_dir = Path(paths["FACTORIO_VERSIONS_DIR"])
    downloads_dir = Path(paths["FACTORIO_DOWNLOADS_DIR"])
    versions_dir.mkdir(parents=True, exist_ok=True)

    requested_version = args.version
    if requested_version is None:
        if args.from_archive:
            requested_version = "auto"
        else:
            requested_version = paths.get("FACTORIO_DEFAULT_CHANNEL", "experimental")
    build = args.build
    distro = args.distro

    if args.from_archive:
        archive_path = Path(args.from_archive).expanduser().resolve()
        if not is_valid_archive(archive_path):
            print(
                f"Error: {archive_path} does not exist or is not a valid .tar.xz / .tar.gz archive.",
                file=sys.stderr,
            )
            sys.exit(1)

        tmp_dir = versions_dir / f".tmp-extract-{os.getpid()}"
        try:
            root = extract_archive(archive_path, tmp_dir)
            bin_path = root / "bin" / "x64" / "factorio"
            bin_path.chmod(bin_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

            resolved_ver = requested_version
            if resolved_ver == "auto":
                ver_line = read_binary_version(bin_path)
                m = VERSION_OUTPUT_RE.search(ver_line)
                if not m:
                    print(
                        "Error: Could not infer version from binary output; pass an explicit <version>.",
                        file=sys.stderr,
                    )
                    sys.exit(1)
                resolved_ver = m.group(1)

            install_id = f"{build}-{resolved_ver}"
            target_dir = versions_dir / install_id
            if target_dir.exists():
                if not args.force:
                    print(
                        f"Version already installed at {target_dir} (use --force to replace)."
                    )
                    if args.use:
                        set_active_version(paths, target_dir, sync_api=not args.no_sync_api)
                    return
                shutil.rmtree(target_dir)

            shutil.move(str(root), str(target_dir))
            print(f"Installed standalone Factorio from archive -> {target_dir}")
        finally:
            if tmp_dir.exists():
                shutil.rmtree(tmp_dir, ignore_errors=True)
    else:
        if requested_version == "auto":
            print(
                "Error: 'auto' version is only valid with --from-archive.",
                file=sys.stderr,
            )
            sys.exit(1)

        resolved_ver = requested_version
        if requested_version in ("stable", "experimental", "latest"):
            channel = "experimental" if requested_version == "latest" else requested_version
            releases = fetch_latest_releases()
            resolved_ver = releases.get(channel, {}).get(build, "")
            if not resolved_ver:
                print(
                    f"Error: Could not resolve '{requested_version}' for build '{build}'.",
                    file=sys.stderr,
                )
                sys.exit(1)
            print(f"Resolved {requested_version}/{build} -> {resolved_ver}")

        install_id = f"{build}-{resolved_ver}"
        target_dir = versions_dir / install_id
        if target_dir.exists():
            if not args.force:
                print(
                    f"Version already installed at {target_dir} (use --force to re-install)."
                )
                if args.use:
                    set_active_version(paths, target_dir, sync_api=not args.no_sync_api)
                return

        archive_path = downloads_dir / f"factorio-{build}-{resolved_ver}-{distro}.tar.xz"
        downloaded_now = False
        if not archive_path.is_file() or not is_valid_archive(archive_path) or args.force:
            user, token = require_download_credentials(paths)
            query = urllib.parse.urlencode({"username": user, "token": token})
            url = DOWNLOAD_URL_TEMPLATE.format(
                version=urllib.parse.quote(resolved_ver, safe="."),
                build=urllib.parse.quote(build, safe=""),
                distro=urllib.parse.quote(distro, safe=""),
                query=query,
            )
            print(f"Downloading Factorio {resolved_ver} ({build}/{distro})...")
            download_archive(url, archive_path, extra_secrets=[token])
            downloaded_now = True
        else:
            print(f"Reusing cached archive {archive_path}")

        tmp_dir = versions_dir / f".tmp-extract-{install_id}-{os.getpid()}"
        try:
            print(f"Extracting to {target_dir}...")
            root = extract_archive(archive_path, tmp_dir)
            bin_path = root / "bin" / "x64" / "factorio"
            bin_path.chmod(bin_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            if target_dir.exists():
                shutil.rmtree(target_dir)
            shutil.move(str(root), str(target_dir))
            print(f"Installed standalone Factorio -> {target_dir}")
        finally:
            if tmp_dir.exists():
                shutil.rmtree(tmp_dir, ignore_errors=True)

        if downloaded_now and not args.keep_archive and archive_path.exists():
            archive_path.unlink()

    current_link = Path(paths["FACTORIO_INSTALL_DIR"])
    if args.use or not current_link.exists():
        set_active_version(paths, target_dir, sync_api=not args.no_sync_api)


def cmd_list(_args, paths: dict[str, str]) -> None:
    versions_dir = Path(paths["FACTORIO_VERSIONS_DIR"])
    current_link = Path(paths["FACTORIO_INSTALL_DIR"])
    active_target = current_link.resolve() if current_link.exists() else None

    if not versions_dir.is_dir():
        print(f"No standalone versions installed ({versions_dir} does not exist).")
        return

    entries = sorted(
        p for p in versions_dir.iterdir() if p.is_dir() and not p.name.startswith(".")
    )
    if not entries:
        print(f"No standalone versions installed in {versions_dir}.")
        return

    print(f"Installed standalone versions ({versions_dir}):")
    for entry in entries:
        is_active = active_target is not None and entry.resolve() == active_target
        marker = "*" if is_active else " "
        has_docs = (entry / "doc-html" / "runtime-api.json").is_file()
        ver_str = read_binary_version(entry / "bin" / "x64" / "factorio")
        extras = []
        if has_docs:
            extras.append("docs")
        if ver_str:
            extras.append(ver_str)
        extra_txt = f" ({', '.join(extras)})" if extras else ""
        print(f"  {marker} {entry.name}{extra_txt}")


def cmd_use(args, paths: dict[str, str]) -> None:
    versions_dir = Path(paths["FACTORIO_VERSIONS_DIR"])
    target_dir = resolve_version_dir(versions_dir, args.version)
    if not (target_dir / "bin" / "x64" / "factorio").is_file():
        print(f"Error: Missing binary in {target_dir}", file=sys.stderr)
        sys.exit(1)
    set_active_version(paths, target_dir, sync_api=not args.no_sync_api)


def cmd_remove(args, paths: dict[str, str]) -> None:
    versions_dir = Path(paths["FACTORIO_VERSIONS_DIR"])
    target_dir = resolve_version_dir(versions_dir, args.version)
    current_link = Path(paths["FACTORIO_INSTALL_DIR"])
    is_active = current_link.exists() and current_link.resolve() == target_dir.resolve()
    if is_active and not args.force:
        print(
            f"Error: {target_dir.name} is currently active. "
            "Switch versions first or pass --force.",
            file=sys.stderr,
        )
        sys.exit(1)
    shutil.rmtree(target_dir)
    if is_active and current_link.is_symlink():
        current_link.unlink()
    print(f"Removed {target_dir}")


def cmd_info(_args, paths: dict[str, str]) -> None:
    current_link = Path(paths["FACTORIO_INSTALL_DIR"])
    print("Standalone Factorio:")
    if current_link.is_symlink() and not current_link.exists():
        print(f"  active: broken symlink ({current_link})")
    elif (current_link / "bin" / "x64" / "factorio").exists():
        resolved = current_link.resolve()
        ver = read_binary_version(resolved / "bin" / "x64" / "factorio") or "unknown"
        print(f"  active: {resolved.name} ({resolved})")
        print(f"  binary: {ver}")
    else:
        print("  active: not installed (run ./tools/factorio-install.py install experimental --use)")

    steam_dir = Path(paths["STEAM_FACTORIO_INSTALL_DIR"])
    steam_bin = Path(paths["STEAM_FACTORIO_BIN"])
    print("Steam Debug Reference:")
    if steam_bin.is_file():
        steam_ver = read_binary_version(steam_bin) or "installed"
        print(f"  install: {steam_dir} ({steam_ver})")
    else:
        print(f"  install: not found at {steam_dir}")

    creds = load_credentials(paths)
    cred_file = paths.get("FACTORIO_CREDENTIALS_FILE", "")
    print("Credentials:")
    print(f"  file:        {cred_file}")
    print(f"  username:    {'set' if creds.get('FACTORIO_USERNAME') else 'unset'}")
    print(f"  token:       {'set' if creds.get('FACTORIO_TOKEN') else 'unset'}")
    print(f"  portal key:  {'set' if creds.get('FACTORIO_MOD_PORTAL_API_KEY') else 'unset'}")

    profiles_dir = Path(paths["FACTORIO_PROFILES_DIR"])
    profiles = (
        [p for p in profiles_dir.iterdir() if p.is_dir()]
        if profiles_dir.is_dir()
        else []
    )
    mod_cache_dir = Path(paths["FACTORIO_MOD_CACHE_DIR"])
    cached_zips = (
        list(mod_cache_dir.glob("*.zip")) if mod_cache_dir.is_dir() else []
    )
    runs_dir = Path(paths["FACTORIO_RUNS_DIR"])
    runs = (
        [p for p in runs_dir.iterdir() if p.is_dir() and (p / ".run-meta.json").is_file()]
        if runs_dir.is_dir()
        else []
    )
    runs_size = sum(dir_size_bytes(r) for r in runs)
    print("Runtime State:")
    print(f"  profiles:    {len(profiles)} ({profiles_dir})")
    print(f"  mod cache:   {len(cached_zips)} zip(s) ({mod_cache_dir})")
    print(f"  temp runs:   {len(runs)} ({format_bytes(runs_size)}) ({runs_dir})")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Manage standalone Factorio versions and inspect workspace status"
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_latest = sub.add_parser("latest", help="Show latest stable/experimental releases")
    p_latest.add_argument("--json", action="store_true", help="Print raw JSON response")

    p_install = sub.add_parser("install", help="Install a standalone Factorio version")
    p_install.add_argument(
        "version",
        nargs="?",
        default=None,
        help="Version number (e.g. 2.1.27), stable, experimental, latest, or auto with --from-archive (defaults to FACTORIO_DEFAULT_CHANNEL: experimental)",
    )
    p_install.add_argument(
        "--build",
        choices=["expansion", "alpha", "headless"],
        default="expansion",
        help="Build variant (default: expansion)",
    )
    p_install.add_argument(
        "--distro", default="linux64", help="Distribution platform (default: linux64)"
    )
    p_install.add_argument(
        "--from-archive",
        help="Install from a local .tar.xz / .tar.gz archive without downloading",
    )
    p_install.add_argument(
        "--use", action="store_true", help="Switch runtime/current to this version"
    )
    p_install.add_argument(
        "--keep-archive",
        action="store_true",
        help="Keep downloaded archive in runtime/downloads/",
    )
    p_install.add_argument(
        "--force", action="store_true", help="Re-download/replace existing version"
    )
    p_install.add_argument(
        "--no-sync-api",
        action="store_true",
        help="Skip syncing API docs after switching active version",
    )

    sub.add_parser("list", help="List installed standalone versions")

    p_use = sub.add_parser("use", help="Switch active standalone version")
    p_use.add_argument("version", help="Installed version ID or version number")
    p_use.add_argument("--no-sync-api", action="store_true", help="Skip API doc sync")

    p_rm = sub.add_parser("remove", help="Remove an installed standalone version")
    p_rm.add_argument("version", help="Installed version ID or version number")
    p_rm.add_argument("--force", action="store_true", help="Allow removing active version")

    sub.add_parser("info", help="Show standalone, Steam, credentials, and cache status")

    args = parser.parse_args()
    paths = load_paths()

    if args.cmd == "latest":
        cmd_latest(args, paths)
    elif args.cmd == "install":
        cmd_install(args, paths)
    elif args.cmd == "list":
        cmd_list(args, paths)
    elif args.cmd == "use":
        cmd_use(args, paths)
    elif args.cmd == "remove":
        cmd_remove(args, paths)
    elif args.cmd == "info":
        cmd_info(args, paths)


if __name__ == "__main__":
    main()
