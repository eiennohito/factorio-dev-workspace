#!/usr/bin/env python3
"""Factorio Mod Portal CLI (info, download with dependencies, upload, publish).

Usage:
  ./tools/mod-portal.py info <mod-name> [--releases N]
  ./tools/mod-portal.py download <mod-spec>... [--with-deps] [--profile <name>] [--dest <dir>]
  ./tools/mod-portal.py download --from-mod-list <mod-list.json> [--with-deps] [--profile <name>]
  ./tools/mod-portal.py upload <mod-name-or-zip> [--package] [--dry-run]
  ./tools/mod-portal.py publish <mod-name-or-zip> [--package] [--description-file FILE] [--category CAT] [--license LIC] [--source-url URL] [--dry-run]
  ./tools/mod-portal.py edit-details <mod-name> [--title T] [--summary S] [--description-file FILE] [--category CAT] [--license LIC] [--homepage URL] [--source-url URL] [--tag TAG]... [--dry-run]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from pathlib import Path

from factorio_env import (
    WORKSPACE_ROOT,
    ensure_profile,
    format_bytes,
    load_paths,
    parse_semver,
    read_mod_info,
    redact_secrets,
    require_download_credentials,
    require_mod_portal_api_key,
)

BUILTIN_MODS = {"core", "base", "space-age", "quality", "elevated-rails"}
MOD_PORTAL_BASE = "https://mods.factorio.com"
MOD_PORTAL_API = f"{MOD_PORTAL_BASE}/api/mods"
INIT_UPLOAD_URL = f"{MOD_PORTAL_BASE}/api/v2/mods/releases/init_upload"
INIT_PUBLISH_URL = f"{MOD_PORTAL_BASE}/api/v2/mods/init_publish"
EDIT_DETAILS_URL = f"{MOD_PORTAL_BASE}/api/v2/mods/edit_details"

DEP_RE = re.compile(r"^\s*(\(\?\)|\?|!|~)?\s*([a-zA-Z0-9_-]+)(?:\s*([<>=]+)\s*(\S+))?\s*$")


def fetch_mod_full(mod_name: str) -> dict:
    """Fetch full mod metadata from mods.factorio.com."""
    url = f"{MOD_PORTAL_API}/{urllib.parse.quote(mod_name, safe='')}/full"
    req = urllib.request.Request(
        url, headers={"User-Agent": "factorio-mod-workspace/1.0"}
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            print(f"Error: Mod '{mod_name}' not found on Mod Portal.", file=sys.stderr)
        else:
            print(f"Error fetching mod '{mod_name}': HTTP {e.code} {e.reason}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"Error fetching mod '{mod_name}': {e}", file=sys.stderr)
        sys.exit(1)


def parse_required_dep(dep_str: str) -> str | None:
    """Return dependency mod name if required, or None if optional/incompatible/builtin."""
    m = DEP_RE.match(dep_str)
    if not m:
        return None
    prefix, name = m.group(1) or "", m.group(2)
    if prefix in ("?", "(?)", "!"):
        return None
    if name in BUILTIN_MODS:
        return None
    return name


def select_release(releases: list[dict], req_version: str | None, factorio_version: str) -> dict:
    """Pick the matching release for a mod."""
    if not releases:
        raise RuntimeError("Mod has no releases.")

    if req_version:
        for rel in releases:
            if rel.get("version") == req_version:
                return rel
        avail = ", ".join(r.get("version", "?") for r in releases[-5:])
        raise RuntimeError(f"Release '{req_version}' not found (recent: {avail})")

    candidates = releases
    if factorio_version.lower() != "any":
        matched = [
            r
            for r in releases
            if str(r.get("info_json", {}).get("factorio_version", "")) == factorio_version
        ]
        if not matched:
            avail_fv = sorted(
                {str(r.get("info_json", {}).get("factorio_version", "?")) for r in releases}
            )
            raise RuntimeError(
                f"No release targets factorio_version '{factorio_version}' "
                f"(available: {', '.join(avail_fv)}; pass --factorio-version any to override)"
            )
        candidates = matched

    return max(candidates, key=lambda r: parse_semver(str(r.get("version", "0.0.0"))))


def sha1_file(path: Path) -> str:
    """Compute SHA-1 hex digest of a file."""
    h = hashlib.sha1()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 256)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def link_or_copy(src: Path, dest_dir: Path, copy: bool) -> Path:
    """Symlink (or copy) src into dest_dir."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / src.name
    if copy:
        if dest.is_symlink():
            dest.unlink()
        shutil.copy2(src, dest)
    else:
        if dest.is_symlink() or dest.exists():
            dest.unlink()
        dest.symlink_to(src.resolve())
    return dest


def download_release_to_cache(
    mod_name: str,
    release: dict,
    cache_dir: Path,
    username: str,
    token: str,
    force: bool = False,
) -> Path:
    """Download a mod release zip into cache_dir (reusing valid cached files)."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    file_name = release.get("file_name") or f"{mod_name}_{release['version']}.zip"
    expected_sha1 = (release.get("sha1") or "").lower()
    cached_path = cache_dir / file_name

    if cached_path.is_file() and not force:
        if zipfile.is_zipfile(cached_path):
            if not expected_sha1 or sha1_file(cached_path).lower() == expected_sha1:
                print(f"  [cache] {file_name}")
                return cached_path

    download_path = release.get("download_url", "")
    if not download_path:
        raise RuntimeError(f"Release {file_name} has no download_url.")

    query = urllib.parse.urlencode({"username": username, "token": token})
    url = f"{MOD_PORTAL_BASE}{download_path}?{query}"

    part_path = cached_path.with_name(cached_path.name + ".part")
    part_path.unlink(missing_ok=True)

    req = urllib.request.Request(
        url, headers={"User-Agent": "factorio-mod-workspace/1.0"}
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            content_type = resp.headers.get("Content-Type", "")
            if "text/html" in content_type.lower():
                raise RuntimeError(
                    "Mod Portal returned HTML instead of a zip. Check FACTORIO_USERNAME / FACTORIO_TOKEN."
                )
            with open(part_path, "wb") as out:
                while True:
                    chunk = resp.read(1024 * 256)
                    if not chunk:
                        break
                    out.write(chunk)
    except urllib.error.HTTPError as e:
        part_path.unlink(missing_ok=True)
        msg = redact_secrets(f"HTTP {e.code} {e.reason}", [token])
        raise RuntimeError(f"Download failed for {file_name}: {msg}") from None
    except Exception as e:
        part_path.unlink(missing_ok=True)
        msg = redact_secrets(str(e), [token])
        raise RuntimeError(f"Download failed for {file_name}: {msg}") from None

    if not zipfile.is_zipfile(part_path):
        part_path.unlink(missing_ok=True)
        raise RuntimeError(
            f"Downloaded {file_name} is not a valid zip archive. Check credentials."
        )

    if expected_sha1:
        actual_sha1 = sha1_file(part_path).lower()
        if actual_sha1 != expected_sha1:
            part_path.unlink(missing_ok=True)
            raise RuntimeError(
                f"SHA-1 mismatch for {file_name}: expected {expected_sha1}, got {actual_sha1}"
            )

    part_path.replace(cached_path)
    print(f"  [downloaded] {file_name} ({format_bytes(cached_path.stat().st_size)})")
    return cached_path


def cmd_info(args, _paths: dict[str, str]) -> None:
    data = fetch_mod_full(args.mod)
    print(f"Name:       {data.get('name')}")
    print(f"Title:      {data.get('title')}")
    print(f"Owner:      {data.get('owner')}")
    print(f"Category:   {data.get('category', '-')}")
    print(f"Downloads:  {data.get('downloads_count', 0)}")
    if data.get("summary"):
        print(f"Summary:    {data['summary']}")
    releases = data.get("releases", [])
    print(f"Releases ({len(releases)} total, showing last {min(args.releases, len(releases))}):")
    for rel in releases[-args.releases :]:
        ij = rel.get("info_json", {})
        fv = ij.get("factorio_version", "?")
        deps = ij.get("dependencies", [])
        dep_txt = f" | deps: {', '.join(deps)}" if deps else ""
        print(f"  - {rel.get('version')} [factorio {fv}] ({rel.get('file_name')}){dep_txt}")


def cmd_download(args, paths: dict[str, str]) -> None:
    specs: list[str] = list(args.mods or [])
    if args.from_mod_list:
        ml_path = Path(args.from_mod_list).expanduser().resolve()
        if not ml_path.is_file():
            print(f"Error: mod-list.json not found: {ml_path}", file=sys.stderr)
            sys.exit(1)
        ml_data = json.loads(ml_path.read_text(encoding="utf-8"))
        for entry in ml_data.get("mods", []):
            name = entry.get("name", "")
            if entry.get("enabled") and name and name not in BUILTIN_MODS:
                specs.append(name)

    if not specs:
        print("Error: Specify at least one mod name or --from-mod-list.", file=sys.stderr)
        sys.exit(1)

    username, token = require_download_credentials(paths)
    cache_dir = Path(paths["FACTORIO_MOD_CACHE_DIR"])

    dest_dirs: list[Path] = []
    if args.profile:
        profile_dir = ensure_profile(paths, args.profile)
        dest_dirs.append(profile_dir / "mods")
    if args.dest:
        dest_dirs.append(Path(args.dest).expanduser().resolve())

    queue: list[tuple[str, str | None]] = []
    for spec in specs:
        if "@" in spec:
            name, ver = spec.split("@", 1)
            queue.append((name, ver))
        else:
            queue.append((spec, None))

    visited: set[str] = set()
    downloaded_files: list[Path] = []

    while queue:
        mod_name, req_ver = queue.pop(0)
        if mod_name in BUILTIN_MODS or mod_name in visited:
            continue
        visited.add(mod_name)

        print(f"Resolving {mod_name}" + (f"@{req_ver}" if req_ver else "") + "...")
        meta = fetch_mod_full(mod_name)
        try:
            rel = select_release(meta.get("releases", []), req_ver, args.factorio_version)
            cached = download_release_to_cache(
                mod_name, rel, cache_dir, username, token, force=args.force
            )
        except RuntimeError as e:
            print(f"Error ({mod_name}): {e}", file=sys.stderr)
            sys.exit(1)

        downloaded_files.append(cached)

        for dest_dir in dest_dirs:
            placed = link_or_copy(cached, dest_dir, copy=args.copy)
            action = "copied" if args.copy else "linked"
            print(f"  [{action}] -> {placed}")

        if args.with_deps:
            deps = rel.get("info_json", {}).get("dependencies", [])
            for dep_str in deps:
                dep_name = parse_required_dep(dep_str)
                if dep_name and dep_name not in visited:
                    queue.append((dep_name, None))

    print(f"Done: {len(downloaded_files)} mod archive(s) ready in {cache_dir}.")


def _encode_multipart(
    fields: dict[str, str] | list[tuple[str, str]],
    files: dict[str, tuple[str, bytes]],
) -> tuple[bytes, str]:
    boundary = f"----FactorioWorkspace{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    field_items = fields.items() if isinstance(fields, dict) else fields
    for k, v in field_items:
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(
            f'Content-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode("utf-8")
        )
    for k, (filename, content) in files.items():
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(
            f'Content-Disposition: form-data; name="{k}"; filename="{filename}"\r\n'
            "Content-Type: application/zip\r\n\r\n".encode("utf-8")
        )
        chunks.append(content)
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _resolve_upload_target(target: str, paths: dict[str, str], do_package: bool) -> tuple[str, Path]:
    p = Path(target)
    if p.is_file() and p.suffix.lower() == ".zip":
        info = read_mod_info(p)
        if not info or not info.get("name"):
            print(f"Error: Could not read mod name from {p}/info.json", file=sys.stderr)
            sys.exit(1)
        return info["name"], p.resolve()

    mod_dir = Path(paths["MODS_WORKSPACE_DIR"]) / target
    info_path = mod_dir / "info.json"
    if not info_path.is_file():
        print(
            f"Error: '{target}' is neither a .zip file nor a mod under {paths['MODS_WORKSPACE_DIR']}.",
            file=sys.stderr,
        )
        sys.exit(1)

    info = json.loads(info_path.read_text(encoding="utf-8"))
    mod_name = info["name"]
    version = info["version"]
    zip_path = Path(paths["DIST_DIR"]) / f"{mod_name}_{version}.zip"

    if do_package:
        pkg_tool = WORKSPACE_ROOT / "tools" / "package-mod.py"
        subprocess.run([sys.executable, str(pkg_tool), target], check=True)

    if not zip_path.is_file():
        print(
            f"Error: Packaged zip not found at {zip_path}.\n"
            f"Run './tools/package-mod.py {target}' first or pass --package.",
            file=sys.stderr,
        )
        sys.exit(1)

    return mod_name, zip_path


def _print_fields_summary(fields: list[tuple[str, str]]) -> None:
    for k, v in fields:
        if k in ("description", "faq"):
            print(f"Field {k}:   <{len(v)} chars>")
        else:
            print(f"Field {k}:   {v}")


def _upload_via_portal_v2(
    init_url: str,
    mod_name: str,
    zip_path: Path,
    api_key: str,
    dry_run: bool,
    extra_fields: list[tuple[str, str]] | None = None,
) -> None:
    print(f"Target mod: {mod_name}")
    print(f"Archive:    {zip_path} ({format_bytes(zip_path.stat().st_size)})")
    print(f"Endpoint:   {init_url}")
    if extra_fields:
        _print_fields_summary(extra_fields)
    if dry_run:
        print("[dry-run] Skipping Mod Portal network upload.")
        return

    body1, ctype1 = _encode_multipart({"mod": mod_name}, {})
    req1 = urllib.request.Request(
        init_url,
        data=body1,
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": ctype1,
            "User-Agent": "factorio-mod-workspace/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req1, timeout=30) as resp:
            init_resp = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        msg = redact_secrets(f"HTTP {e.code} {e.reason}: {err_body}", [api_key])
        print(f"Error initializing upload: {msg}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        msg = redact_secrets(str(e), [api_key])
        print(f"Error initializing upload: {msg}", file=sys.stderr)
        sys.exit(1)

    upload_url = init_resp.get("upload_url")
    if not upload_url:
        print(f"Error: Mod Portal response missing upload_url: {init_resp}", file=sys.stderr)
        sys.exit(1)

    zip_bytes = zip_path.read_bytes()
    body2, ctype2 = _encode_multipart(extra_fields or [], {"file": (zip_path.name, zip_bytes)})
    req2 = urllib.request.Request(
        upload_url,
        data=body2,
        method="POST",
        headers={
            "Content-Type": ctype2,
            "User-Agent": "factorio-mod-workspace/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req2, timeout=120) as resp:
            resp_text = resp.read().decode("utf-8", errors="replace")
            print(f"Upload complete (HTTP {resp.status}): {resp_text}")
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        msg = redact_secrets(f"HTTP {e.code} {e.reason}: {err_body}", [api_key])
        print(f"Error uploading file: {msg}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        msg = redact_secrets(str(e), [api_key])
        print(f"Error uploading file: {msg}", file=sys.stderr)
        sys.exit(1)


def _read_description_file(desc_path: str) -> str:
    p = Path(desc_path).expanduser().resolve()
    if not p.is_file():
        print(f"Error: description file not found: {p}", file=sys.stderr)
        sys.exit(1)
    return p.read_text(encoding="utf-8")


def cmd_upload(args, paths: dict[str, str], publish: bool = False) -> None:
    mod_name, zip_path = _resolve_upload_target(args.target, paths, do_package=args.package)
    extra_fields: list[tuple[str, str]] = []
    if publish:
        if args.description_file:
            extra_fields.append(("description", _read_description_file(args.description_file)))
        if args.category:
            extra_fields.append(("category", args.category))
        if args.license:
            extra_fields.append(("license", args.license))
        if args.source_url:
            extra_fields.append(("source_url", args.source_url))
    if args.dry_run:
        api_key = "DRY_RUN"
    else:
        api_key = require_mod_portal_api_key(paths)
    url = INIT_PUBLISH_URL if publish else INIT_UPLOAD_URL
    _upload_via_portal_v2(
        url, mod_name, zip_path, api_key, dry_run=args.dry_run, extra_fields=extra_fields
    )


def cmd_edit_details(args, paths: dict[str, str]) -> None:
    fields: list[tuple[str, str]] = [("mod", args.mod)]
    if args.title is not None:
        fields.append(("title", args.title))
    if args.summary is not None:
        fields.append(("summary", args.summary))
    if args.description_file:
        fields.append(("description", _read_description_file(args.description_file)))
    if args.category is not None:
        fields.append(("category", args.category))
    if args.license is not None:
        fields.append(("license", args.license))
    if args.homepage is not None:
        fields.append(("homepage", args.homepage))
    if args.source_url is not None:
        fields.append(("source_url", args.source_url))
    for tag in args.tag or []:
        fields.append(("tags", tag))

    if len(fields) == 1:
        print("Error: Specify at least one field to update.", file=sys.stderr)
        sys.exit(1)

    print(f"Target mod: {args.mod}")
    print(f"Endpoint:   {EDIT_DETAILS_URL}")
    _print_fields_summary(fields[1:])
    if args.dry_run:
        print("[dry-run] Skipping Mod Portal edit_details request.")
        return

    api_key = require_mod_portal_api_key(paths)
    body, ctype = _encode_multipart(fields, {})
    req = urllib.request.Request(
        EDIT_DETAILS_URL,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": ctype,
            "User-Agent": "factorio-mod-workspace/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            resp_text = resp.read().decode("utf-8", errors="replace")
            print(f"Details updated (HTTP {resp.status}): {resp_text}")
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        msg = redact_secrets(f"HTTP {e.code} {e.reason}: {err_body}", [api_key])
        print(f"Error editing details: {msg}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        msg = redact_secrets(str(e), [api_key])
        print(f"Error editing details: {msg}", file=sys.stderr)
        sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description="Factorio Mod Portal CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_info = sub.add_parser("info", help="Show mod details and releases")
    p_info.add_argument("mod", help="Mod name")
    p_info.add_argument("--releases", type=int, default=5, help="Number of recent releases to show")

    p_dl = sub.add_parser("download", help="Download mod(s) from the Mod Portal")
    p_dl.add_argument("mods", nargs="*", help="Mod specs (<name> or <name>@<version>)")
    p_dl.add_argument("--from-mod-list", help="Download enabled mods from a mod-list.json file")
    p_dl.add_argument(
        "--factorio-version",
        default=None,
        help="Target factorio_version (default from factorio-paths.env, or 'any')",
    )
    p_dl.add_argument("--with-deps", action="store_true", help="Recursively download required dependencies")
    p_dl.add_argument("--profile", help="Link (or copy) downloaded mods into runtime/profiles/<name>/mods")
    p_dl.add_argument("--dest", help="Link (or copy) downloaded mods into an explicit directory")
    p_dl.add_argument("--copy", action="store_true", help="Copy archives instead of symlinking from mod-cache")
    p_dl.add_argument("--force", action="store_true", help="Re-download even if cached")

    p_up = sub.add_parser("upload", help="Upload a new release for an existing mod")
    p_up.add_argument("target", help="Workspace mod name or path to packaged .zip")
    p_up.add_argument("--package", action="store_true", help="Run package-mod.py before uploading")
    p_up.add_argument("--dry-run", action="store_true", help="Validate without uploading")

    p_pub = sub.add_parser("publish", help="Publish a brand-new mod to the Mod Portal")
    p_pub.add_argument("target", help="Workspace mod name or path to packaged .zip")
    p_pub.add_argument("--package", action="store_true", help="Run package-mod.py before publishing")
    p_pub.add_argument("--description-file", help="Path to Markdown description file")
    p_pub.add_argument("--category", help="Mod Portal category enum (e.g. content, utilities)")
    p_pub.add_argument("--license", help="Mod Portal license enum (e.g. default_mit)")
    p_pub.add_argument("--source-url", help="Source repository URL")
    p_pub.add_argument("--dry-run", action="store_true", help="Validate without publishing")

    p_edit = sub.add_parser("edit-details", help="Edit details of an existing mod on the Mod Portal")
    p_edit.add_argument("mod", help="Mod name")
    p_edit.add_argument("--title", help="Display title")
    p_edit.add_argument("--summary", help="Short summary")
    p_edit.add_argument("--description-file", help="Path to Markdown description file")
    p_edit.add_argument("--category", help="Mod Portal category enum")
    p_edit.add_argument("--license", help="Mod Portal license enum")
    p_edit.add_argument("--homepage", help="Homepage URL")
    p_edit.add_argument("--source-url", help="Source repository URL")
    p_edit.add_argument("--tag", action="append", help="Tag enum (repeatable)")
    p_edit.add_argument("--dry-run", action="store_true", help="Validate without updating")

    args = parser.parse_args()
    paths = load_paths()

    if args.cmd == "info":
        cmd_info(args, paths)
    elif args.cmd == "download":
        if args.factorio_version is None:
            args.factorio_version = paths.get("DEFAULT_FACTORIO_VERSION", "2.1")
        cmd_download(args, paths)
    elif args.cmd == "upload":
        cmd_upload(args, paths, publish=False)
    elif args.cmd == "publish":
        cmd_upload(args, paths, publish=True)
    elif args.cmd == "edit-details":
        cmd_edit_details(args, paths)


if __name__ == "__main__":
    main()
