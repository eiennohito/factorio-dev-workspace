#!/usr/bin/env python3
"""Reusable low-priority, off-screen virtual display runner for automated Factorio runs.

Use this module whenever a script needs graphical Factorio (for example,
`game.take_screenshot`, which is a no-op in headless mode) without showing a
window on the user's desktop, stealing focus/input, starving foreground tasks,
or stalling on base/freeplay intro prompts.

Lua staging notes for screenshot/visual capture scripts:
  - Call `surface.request_to_generate_chunks(pos, radius)` followed by
    `surface.force_generate_chunk_requests()` and destroy existing
    `resource`/`tree`/`simple-entity`/`cliff` entities *before* calling
    `surface.set_tiles(...)`, otherwise async chunk generation overwrites
    concrete with grass, ore patches, and boulders.
  - Call `game.forces["player"].research_all_technologies()` so machines do not
    display Factorio's unresearched-recipe overlay icon.
  - Separate world mutations / `rendering.draw_text` updates and
    `game.take_screenshot(...)` onto distinct ticks (`take_screenshot` executes
    asynchronously at the end of the tick).
  - Keep different-fluid `infinity-pipe` sources separated by at least 1 tile
    (or placed diagonally); orthogonally adjacent infinity pipes connect and
    flood into each other.

CLI usage:
  ./tools/factorio_virtual.py --self-test
  ./tools/factorio_virtual.py [--width 1280] [--height 800] [--timeout 120] -- <cmd...>
"""

from __future__ import annotations

import argparse
import os
import secrets
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

CRASH_MARKERS = (
    "Error CrashHandler",
    "Unexpected error occurred",
)


@dataclass
class OffscreenRunResult:
    """Outcome summary for an isolated virtual-display run."""

    ok: bool
    crashed: bool
    timed_out: bool
    returncode: int | None
    kwin_log_tail: str
    factorio_log_tail: str


def lower_process_priority() -> None:
    """Lower the current Python process to the lowest standard scheduling priority."""
    try:
        os.nice(19)
    except OSError:
        pass


def low_priority_prefix() -> list[str]:
    """Return a command prefix for idle I/O and lowest CPU scheduling priority.

    Falls back gracefully if either `ionice` or `nice` is missing.
    """
    prefix: list[str] = []
    if shutil.which("ionice"):
        prefix.extend(["ionice", "-c", "3"])
    if shutil.which("nice"):
        prefix.extend(["nice", "-n", "19"])
    return prefix


def write_empty_scenario(mod_dir: Path, scenario_name: str = "stage") -> str:
    """Create a minimal empty scenario inside `mod_dir` and return `<mod>/<scenario>`.

    Loading an empty scenario via `--load-scenario` bypasses `base/freeplay`,
    which otherwise spawns the crashsite intro and waits for Tab input before
    normal gameplay/testing proceeds.
    """
    scen_dir = mod_dir / "scenarios" / scenario_name
    scen_dir.mkdir(parents=True, exist_ok=True)
    (scen_dir / "control.lua").write_text(
        "-- Minimal empty scenario: disables base/freeplay intro and crashsite.\n",
        encoding="utf-8",
    )
    (scen_dir / "description.json").write_text(
        '{"multiplayer-compatible": true, "order": "a"}\n',
        encoding="utf-8",
    )
    return f"{mod_dir.name}/{scenario_name}"


def append_virtual_graphics_config(config_ini: Path) -> None:
    """Append windowed / no-VSync settings suited for an off-screen display.

    Factorio 2.1 expects the hyphenated key `full-screen` (not `fullscreen`).
    Disabling fullscreen avoids grabbing virtual outputs and disabling VSync
    avoids 60 Hz throttling during accelerated `game.speed > 1` warmups.
    """
    existing = config_ini.read_text(encoding="utf-8") if config_ini.is_file() else ""
    if "[graphics]" in existing:
        return
    with config_ini.open("a", encoding="utf-8") as cfg:
        cfg.write("\n[graphics]\nfull-screen=false\nv-sync=false\n")


def build_automated_factorio_args(
    factorio_bin: Path,
    config_ini: Path,
    mods_dir: Path,
    *,
    scenario: str | None = None,
    save_path: Path | None = None,
    window_size: str = "1280x800",
    extra_args: list[str] | None = None,
) -> list[str]:
    """Build standard non-interactive Factorio CLI arguments."""
    if bool(scenario) == bool(save_path):
        raise ValueError("Specify exactly one of 'scenario' or 'save_path'.")

    args = [
        str(factorio_bin),
        "-c",
        str(config_ini),
        "--mod-directory",
        str(mods_dir),
    ]
    if scenario is not None:
        args.extend(["--load-scenario", scenario])
    else:
        args.extend(["--load-game", str(save_path)])

    # Suppress migration GUI prompts, controller polling, and audio initialization.
    args.extend(
        [
            "--disable-migration-window",
            "--nogamepad",
            "--disable-audio",
            "--window-size",
            window_size,
        ]
    )
    if extra_args:
        args.extend(extra_args)
    return args


def _tail_file(path: Path, lines: int = 60) -> str:
    if not path.is_file():
        return ""
    try:
        return "\n".join(path.read_text(errors="replace").splitlines()[-lines:])
    except OSError:
        return ""


def _log_has_crash(factorio_log: Path) -> bool:
    if not factorio_log.is_file():
        return False
    try:
        text = factorio_log.read_text(errors="replace")
    except OSError:
        return False
    return any(marker in text for marker in CRASH_MARKERS)


def _cleanup_wayland_socket(runtime_dir: str, sock_name: str) -> None:
    if not runtime_dir:
        return
    for suffix in ("", ".lock"):
        sock_path = Path(runtime_dir) / f"{sock_name}{suffix}"
        try:
            if sock_path.exists():
                sock_path.unlink()
        except OSError:
            pass


def run_factorio_offscreen(
    factorio_args: list[str],
    run_dir: Path,
    *,
    done_file: Path | None = None,
    timeout_s: float = 120.0,
    width: int = 1280,
    height: int = 800,
    poll_interval_s: float = 0.3,
) -> OffscreenRunResult:
    """Run a command inside an isolated, low-priority `kwin_wayland --virtual --xwayland`.

    Design notes:
      - We strip `WAYLAND_DISPLAY`, `DISPLAY`, and `QT_QPA_PLATFORM` from KWin's
        environment so it creates a purely off-screen virtual compositor that
        never opens a window on the user's desktop or steals focus/input.
      - Inside the wrapper we unset `WAYLAND_DISPLAY` and force X11
        (`SDL_VIDEO_DRIVER=x11` for SDL3 and `SDL_VIDEODRIVER=x11` for SDL2) so
        Factorio renders via KWin's isolated virtual Xwayland GLX server.
        Direct Wayland inside `kwin_wayland --virtual` crashes at
        `ShaderOpenGL.cpp:15` (`sprite.vert`) under both NVIDIA EGL and Mesa
        `llvmpipe`, whereas virtual Xwayland exposes full hardware OpenGL.
      - We poll `factorio-current.log` for crash markers because Factorio hangs
        waiting on `MessageDialog` inside a virtual display instead of exiting.
      - We launch KWin with `start_new_session=True` and terminate the whole
        process group (SIGTERM -> SIGKILL) plus unlink the socket files so no
        `kwin_wayland`, `Xwayland`, or `factorio` process lingers on exit.
    """
    if not shutil.which("kwin_wayland"):
        raise RuntimeError("kwin_wayland is not installed; cannot create virtual display.")

    lower_process_priority()
    run_dir.mkdir(parents=True, exist_ok=True)
    virt_sock = f"factorio-virt-{secrets.token_hex(4)}"
    wrapper = run_dir / "run_offscreen.sh"
    prio_cmd = low_priority_prefix()
    full_cmd = " ".join(shlex.quote(part) for part in [*prio_cmd, *factorio_args])
    wrapper.write_text(
        f"""#!/usr/bin/env bash
set -euo pipefail
unset WAYLAND_DISPLAY
export SDL_VIDEO_DRIVER=x11
export SDL_VIDEODRIVER=x11
exec {full_cmd}
""",
        encoding="utf-8",
    )
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    kwin_env = os.environ.copy()
    kwin_env.pop("WAYLAND_DISPLAY", None)
    kwin_env.pop("DISPLAY", None)
    kwin_env.pop("QT_QPA_PLATFORM", None)
    runtime_dir = kwin_env.get("XDG_RUNTIME_DIR", "")

    kwin_cmd = [
        *prio_cmd,
        "kwin_wayland",
        "--virtual",
        "--xwayland",
        "--width",
        str(width),
        "--height",
        str(height),
        "--no-lockscreen",
        "--no-global-shortcuts",
        "--no-kactivities",
        "--socket",
        virt_sock,
        "--exit-with-session",
        str(wrapper),
    ]

    kwin_log = run_dir / "kwin-virtual.log"
    factorio_log = run_dir / "factorio-current.log"
    ok = False
    crashed = False
    timed_out = False
    returncode: int | None = None

    with kwin_log.open("w", encoding="utf-8") as log_fp:
        proc = subprocess.Popen(
            kwin_cmd,
            env=kwin_env,
            stdout=log_fp,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        deadline = time.time() + timeout_s
        try:
            while time.time() < deadline:
                if done_file is not None and done_file.is_file():
                    ok = True
                    break
                if _log_has_crash(factorio_log):
                    crashed = True
                    break
                polled = proc.poll()
                if polled is not None:
                    returncode = polled
                    if done_file is None:
                        ok = polled == 0
                    else:
                        ok = done_file.is_file()
                    break
                time.sleep(poll_interval_s)
            else:
                timed_out = True
        finally:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                rc = proc.wait(timeout=10)
                if returncode is None:
                    returncode = rc
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                rc = proc.wait(timeout=5)
                if returncode is None:
                    returncode = rc
            _cleanup_wayland_socket(runtime_dir, virt_sock)

    return OffscreenRunResult(
        ok=ok and not crashed and not timed_out,
        crashed=crashed,
        timed_out=timed_out,
        returncode=returncode,
        kwin_log_tail=_tail_file(kwin_log, 40),
        factorio_log_tail=_tail_file(factorio_log, 60),
    )


def _run_self_test(width: int, height: int, timeout_s: float) -> int:
    probe_cmd = (
        ["bash", "-c", "echo DISPLAY=$DISPLAY; glxinfo -B"]
        if shutil.which("glxinfo")
        else ["bash", "-c", "echo DISPLAY=$DISPLAY"]
    )
    with tempfile.TemporaryDirectory(prefix="factorio-virt-test-") as tmp:
        res = run_factorio_offscreen(
            probe_cmd,
            Path(tmp),
            timeout_s=timeout_s,
            width=width,
            height=height,
        )
        print(res.kwin_log_tail)
        if not res.ok:
            print(
                f"Self-test failed (crashed={res.crashed}, timed_out={res.timed_out}, rc={res.returncode})",
                file=sys.stderr,
            )
            return 1
        print("Self-test OK: isolated off-screen virtual Xwayland session succeeded.")
        return 0


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run Factorio or a probe command inside an isolated off-screen virtual display."
    )
    parser.add_argument("--width", type=int, default=1280, help="Virtual output width (default: 1280)")
    parser.add_argument("--height", type=int, default=800, help="Virtual output height (default: 800)")
    parser.add_argument("--timeout", type=float, default=120.0, help="Timeout in seconds (default: 120)")
    parser.add_argument("--self-test", action="store_true", help="Probe off-screen virtual Xwayland + OpenGL")
    parser.add_argument("cmd", nargs=argparse.REMAINDER, help="Command to execute (after '--')")
    args = parser.parse_args()

    if args.self_test:
        sys.exit(_run_self_test(args.width, args.height, args.timeout))

    cmd = list(args.cmd)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        parser.error("Provide --self-test or a command after '--'.")

    with tempfile.TemporaryDirectory(prefix="factorio-virt-run-") as tmp:
        res = run_factorio_offscreen(
            cmd,
            Path(tmp),
            timeout_s=args.timeout,
            width=args.width,
            height=args.height,
        )
        if res.kwin_log_tail:
            print(res.kwin_log_tail)
        sys.exit(0 if res.ok else 1)


if __name__ == "__main__":
    main()
