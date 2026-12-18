# Factorio Mods Workspace

Personal workspace for developing Factorio (2.1+, defaulting to the `experimental` channel) mods using standalone Factorio builds.

## Layout

- `mods/` — Individual mod repositories (`mods/<mod-name>/`), each an independent git repo gitignored by this workspace
- `dist/` — Packaged release `.zip` archives (gitignored)
- `runtime/` — Standalone Factorio runtime state (gitignored):
  - `runtime/versions/<build>-<version>/` — Installed standalone Factorio versions
  - `runtime/current` — Symlink to active standalone Factorio version
  - `runtime/profiles/<name>/` — Persistent standalone user-data profiles (mods, saves, config, sprite/prototype caches)
  - `runtime/runs/` — Ephemeral isolated test run directories (automatically garbage-collected)
  - `runtime/mod-cache/` — Shared downloaded/imported `.zip` mod archive cache
  - `runtime/downloads/` — Temporary Factorio archive downloads
- `tools/` — Helper scripts for installing/running Factorio, Mod Portal ops, Steam debug interop, scaffolding, checking, linking, API lookup, and packaging
- `.cache/factorio-api/` — Local copy of Factorio's `runtime-api.json` and `prototype-api.json` (gitignored)
- `factorio-paths.env` — Central path configuration (standalone primary target + Steam read-only debug reference; override locally via gitignored `factorio-paths.local.env`)
- `factorio-credentials.env` — Gitignored Factorio.com credentials (`chmod 600`; template in `factorio-credentials.env.example`)
- `AGENTS.md` — Antigravity agent guidelines for Factorio 2.1 modding

## First-Time Standalone Setup

1. Populate `factorio-credentials.env` (see `factorio-credentials.env.example`) with `FACTORIO_USERNAME` and `FACTORIO_TOKEN` (from `https://factorio.com/profile` or `~/.factorio/player-data.json`), and optionally `FACTORIO_MOD_PORTAL_API_KEY`.
2. Check available versions and install standalone Factorio (defaults to `FACTORIO_DEFAULT_CHANNEL=experimental`; pass `stable` or an explicit `<version>` to override):
   ```bash
   ./tools/factorio-install.py latest
   ./tools/factorio-install.py install --use
   ./tools/factorio-install.py info
   ```
   (Or import an existing local archive with `./tools/factorio-install.py install --from-archive /path/to/factorio.tar.xz --use`.)

## Quick Commands

### Standalone Versions & API Docs
```bash
./tools/factorio-install.py list
./tools/factorio-install.py use 2.1.26
./tools/factorio-install.py remove 2.1.25
./tools/sync-api-docs.sh                    # Sync from active standalone install
./tools/sync-api-docs.sh --steam            # Or sync from Steam install
./tools/api-lookup.py search LuaEntity
./tools/api-lookup.py show LuaEntity
```

### Mod Authoring, Checking & Packaging
```bash
./tools/new-mod.py my-mod --title "My Mod" --author eien
./tools/check-mod.py my-mod
./tools/link-mod.sh my-mod                  # Link into default profile
./tools/link-mod.sh --profile dev-sa my-mod # Link into a named profile
./tools/package-mod.py my-mod               # Output: dist/<name>_<version>.zip
```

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
```

### Steam Debugging Interop (Read-Only on Steam)
```bash
./tools/steam-interop.py status
./tools/steam-interop.py saves
./tools/steam-interop.py import-save my-save --profile debug
./tools/steam-interop.py mods
./tools/steam-interop.py import-mods --enabled-only --profile debug --with-mod-list --with-settings
./tools/run-factorio.sh --steam --log       # Read Steam log or launch Steam client if needed
```
