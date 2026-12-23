# Factorio Dev Workspace

Shared development workspace for Factorio 2.1+ mods (defaulting to the `experimental` channel). Individual mods live as independent git repositories under `mods/<mod-name>/` while sharing standalone Factorio installs, API docs/LuaLS stubs, a cached mod pool, headless multi-profile testing, and packaging/Mod Portal tooling.

## Layout

- `mods/` — Individual mod repositories (`mods/<mod-name>/`), each an independent git repo gitignored by this workspace
- `dev-mods/` — Workspace-owned non-portal dev mods tracked in this repo (currently [`dev-mods/workspace-test-harness/`](dev-mods/workspace-test-harness/README.md))
- `tools/` — Helper scripts for installing/running Factorio, API lookup, LuaLS stub generation, static checks, headless testing, packaging, Mod Portal operations, Steam read-only interop, and off-screen graphical runs
- `dist/` — Packaged release `.zip` archives (gitignored)
- `runtime/` — Standalone Factorio runtime state (gitignored):
  - `runtime/versions/<build>-<version>/` — Installed standalone Factorio versions
  - `runtime/current` — Symlink to the active standalone Factorio version
  - `runtime/profiles/<name>/` — Persistent standalone user-data profiles (mods, saves, config, sprite/prototype caches)
  - `runtime/runs/` — Ephemeral isolated test/dev run directories (auto-GC'd by TTL/count)
  - `runtime/mod-cache/` — Shared downloaded/imported `.zip` mod archive cache
  - `runtime/downloads/` — Temporary Factorio archive downloads
- `.cache/factorio-api/` — Local `runtime-api.json`, `prototype-api.json`, and generated LuaLS stubs (gitignored)
- `factorio-paths.env` — Central path configuration (override locally via gitignored `factorio-paths.local.env`)
- `factorio-credentials.env` — Gitignored Factorio.com credentials (`chmod 600`; template in `factorio-credentials.env.example`)
- `AGENTS.md` — Coding-agent rules for Factorio 2.1 modding in this workspace

## Quick Start

1. **Clone this workspace:**
   ```bash
   git clone https://github.com/eiennohito/factorio-dev-workspace.git
   cd factorio-dev-workspace
   ```
2. **Clone one or more mod repos into `mods/`** (or scaffold a new mod with `./tools/new-mod.py`):
   ```bash
   git clone https://github.com/eiennohito/factorio-compact-fluid-handling-mod.git mods/compact-fluid-handling
   git clone https://github.com/eiennohito/factorio-fewer-clicks-mod.git mods/fewer-clicks
   ```
3. **Configure credentials & install standalone Factorio:**
   Populate `factorio-credentials.env` (see `factorio-credentials.env.example`) with `FACTORIO_USERNAME` and `FACTORIO_TOKEN` (from `https://factorio.com/profile` or your local `player-data.json`), and optionally `FACTORIO_MOD_PORTAL_API_KEY` for uploads.
   ```bash
   ./tools/factorio-install.py latest
   ./tools/factorio-install.py install --use
   ./tools/factorio-install.py info
   ```
   (Alternatively, import a local archive with `./tools/factorio-install.py install --from-archive /path/to/factorio.tar.xz --use`.)
4. **Sync local API docs & LuaLS stubs:**
   ```bash
   ./tools/sync-api-docs.sh                    # Sync from active standalone install
   ./tools/sync-api-docs.sh --steam            # Or sync from Steam install
   ```

## Common Workflows

### Static Checking & LuaLS Typechecking
```bash
./tools/check-mod.py compact-fluid-handling
./tools/check-mod.py compact-fluid-handling --strict   # Fail on LuaLS warnings
./tools/check-mod.py --all --strict                    # Check all mods/ and dev-mods/
```
Validates `info.json`, Factorio Lua 5.2 syntax, locale `.cfg` files, bytecode globals, and LuaCATS types generated from `.cache/factorio-api/runtime-api.json`.

### Headless Runtime Testing
```bash
./tools/test-mod.py compact-fluid-handling --list-profiles
./tools/test-mod.py compact-fluid-handling --all-profiles
./tools/test-mod.py fewer-clicks --profile quality --verbose
./tools/test-mod.py fewer-clicks --profile base --filter mask_editor
./tools/test-mod.py fewer-clicks --profile nillus --save nillus_3
```
`test-mod.py` runs Factorio 2.1's native `--test-scenario` / `--test-save` (`script.finish_test`) using `dev-mods/workspace-test-harness/`, resolves transitive mandatory dependencies from `runtime/mod-cache/`, supports per-profile DLCs and startup settings, and exercises real `script.on_configuration_changed` on fresh maps by default (`config_change: true`).

For interactive testing in a persistent dev profile, link the harness and use `/ws-test [mod] [filter|list]` in-game:
```bash
./tools/link-mod.sh --profile dev-sa workspace-test-harness
```
See [`dev-mods/workspace-test-harness/README.md`](dev-mods/workspace-test-harness/README.md) when writing tests or adding `tests/profiles/*.json` entries.

### Standalone Versions & API Lookup
```bash
./tools/factorio-install.py list
./tools/factorio-install.py use 2.1.26
./tools/factorio-install.py remove 2.1.25
./tools/api-lookup.py search LuaEntity
./tools/api-lookup.py show LuaEntity
```

### Scaffolding, Linking & Packaging
```bash
./tools/new-mod.py my-mod --title "My Mod" --author yourname
./tools/link-mod.sh my-mod                  # Link into default profile
./tools/link-mod.sh --profile dev-sa my-mod # Link into a named profile
./tools/package-mod.py my-mod               # Output: dist/<name>_<version>.zip
```
`package-mod.py` excludes `.git/`, `.github/`, `tools/`, `dev/`, and `tests/`, so workspace organization and dev tooling never leak into Mod Portal release archives.

### Persistent Profiles vs Ephemeral Auto-GC'd Runs
```bash
# Launch with a persistent profile (preserves crop-cache.dat, saves, settings)
./tools/run-factorio.sh
./tools/run-factorio.sh --profile dev-sa --check-data
./tools/run-factorio.sh --list-profiles
./tools/run-factorio.sh --profile dev-sa --clear-cache

# Launch an isolated ephemeral run for testing a specific mod combination
./tools/run-factorio.sh --temp-run --with-mod my-mod --base-only --check-data
./tools/run-factorio.sh --temp-run --with-mod my-mod --with-mod flib --copy-save steam:my-save.zip
./tools/run-factorio.sh --log               # Default profile log
./tools/run-factorio.sh --log --last-run    # Newest temp run log

# Inspect and garbage-collect ephemeral runs (also auto-runs on --temp-run)
./tools/run-factorio.sh --list-runs
./tools/run-factorio.sh --gc-runs --dry-run
./tools/run-factorio.sh --gc-runs --all
```

### Mod Portal (`mod-portal.py`)
```bash
./tools/mod-portal.py info flib
./tools/mod-portal.py download flib --with-deps --profile dev-sa
./tools/mod-portal.py download --from-mod-list mods.json --with-deps
./tools/mod-portal.py upload my-mod --package --dry-run
./tools/mod-portal.py publish my-mod --package --dry-run
./tools/mod-portal.py edit-details my-mod --description-file dev/mod-portal.md --dry-run
```

### Off-Screen Graphical Runs & Steam Read-Only Interop
- `tools/factorio_virtual.py` provides helpers (`run_factorio_offscreen`, `write_empty_scenario`, `append_virtual_graphics_config`) for automated screenshot/visual verification in an isolated off-screen `kwin_wayland --virtual --xwayland` session.
- Steam paths are read-only debugging references:
  ```bash
  ./tools/steam-interop.py status
  ./tools/steam-interop.py saves
  ./tools/steam-interop.py import-save my-save --profile debug
  ./tools/steam-interop.py mods
  ./tools/steam-interop.py import-mods --enabled-only --profile debug --with-mod-list --with-settings
  ./tools/run-factorio.sh --steam --log
  ```
