# Factorio Mods Workspace

Personal workspace for developing Factorio (2.1+) mods.

## Layout

- `mods/` — Individual mod repositories (`mods/<mod-name>/`), each an independent git repo gitignored by this workspace
- `dist/` — Packaged release `.zip` archives (gitignored)
- `tools/` — Helper scripts for scaffolding, checking, linking, API lookup, running, and packaging (`package-mod.py` excludes `.git/`, `.github/`, `tools/`, `dev/`, `.gitignore`, etc. from release zips)
- `.cache/factorio-api/` — Local copy of Factorio's `runtime-api.json` and `prototype-api.json` (gitignored; synced from the Steam install so sandboxed tools can query them)
- `factorio-paths.env` — Central path configuration (Steam install now; easily switched to a standalone client later)
- `AGENTS.md` — Antigravity agent guidelines for Factorio 2.1 modding

## Quick Commands

```bash
# 1. Sync local Factorio API JSON into .cache/factorio-api/ (re-run after Factorio updates)
./tools/sync-api-docs.sh

# 2. Create a new mod
./tools/new-mod.py my-mod --title "My Mod" --author eien

# 3. Run static checks (info.json, Lua syntax, locale, 2.0+ gotchas)
./tools/check-mod.py my-mod

# 4. Symlink mod into Factorio's mods directory for live testing
./tools/link-mod.sh my-mod

# 5. Query Factorio 2.1 runtime/prototype API
./tools/api-lookup.py search LuaEntity
./tools/api-lookup.py show LuaEntity

# 6. Launch Factorio (or dump data / tail log)
./tools/run-factorio.sh
./tools/run-factorio.sh --check-data
./tools/run-factorio.sh --log

# 7. Package a release zip into dist/<name>_<version>.zip
./tools/package-mod.py my-mod
```

## Switching to a Standalone Client Later

Edit [factorio-paths.env](factorio-paths.env) and point `FACTORIO_INSTALL_DIR` and `FACTORIO_USER_DATA_DIR` to your standalone Factorio folder, then re-run `./tools/sync-api-docs.sh`.
