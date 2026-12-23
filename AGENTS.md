# Factorio Mod Development Workspace Rules

This workspace is for developing personal Factorio mods (targeting the **`experimental` channel, Factorio 2.1+** by default).

## Workspace Layout & Paths

- Mod sources live in `mods/<mod-name>/` (each containing `info.json`).
- Workspace-owned non-portal dev mods (such as `dev-mods/workspace-test-harness/`) live in `dev-mods/` and are tracked in the workspace root repo. `link-mod.sh`, `check-mod.py`, `run-factorio.py`, and `test-mod.py` resolve them automatically.
- Each `mods/<mod-name>/` directory is its own independent git repository (ignored via `mods/*` in the workspace `.gitignore`). Mod-specific dev scripts belong in `mods/<mod-name>/tools/` and are excluded from release archives by `tools/package-mod.py`.
- Packaged releases go in `dist/<name>_<version>.zip` (gitignored).
- Central paths are configured in `factorio-paths.env` (defaulting to `FACTORIO_DEFAULT_CHANNEL="experimental"` and `DEFAULT_FACTORIO_VERSION="2.1"`, with optional gitignored overrides in `factorio-paths.local.env`). Never hardcode Factorio paths in scripts — source `factorio-paths.env` (or import `tools/factorio_env.py`).
- Standalone Factorio installs and user data live in gitignored `runtime/`:
  - `runtime/current` -> active standalone install under `runtime/versions/` (managed via `./tools/factorio-install.py`; `./tools/factorio-install.py install --use` installs/updates to the default `experimental` release).
  - `runtime/profiles/<name>/` -> persistent user-data profiles (preserving saves and sprite/prototype caches).
  - `runtime/runs/` -> isolated ephemeral test runs (auto-GC'd by TTL/count).
  - `runtime/mod-cache/` -> cached Mod Portal / imported `.zip` archives.
- Steam paths (`STEAM_FACTORIO_*` in `factorio-paths.env`) are preserved as **read-only** debugging references; use `./tools/steam-interop.py` to inspect or import Steam saves/mods/settings into standalone profiles.
- Factorio.com credentials live in gitignored `factorio-credentials.env` (`chmod 600`; template in `factorio-credentials.env.example`). Never read, print, or commit secret values.
- Local copies of Factorio's `runtime-api.json` and `prototype-api.json` are cached in `.cache/factorio-api/` (refreshed via `./tools/sync-api-docs.sh`).

## Factorio 2.1 Modding Rules

### 1. Always Verify APIs Locally
- Do **not** guess Factorio 2.0/2.1 API names, prototype fields, or event payloads from memory.
- Query the exact installed version's API docs using `./tools/api-lookup.py search <pattern>` and `./tools/api-lookup.py show <Name>`.
- When extending or cloning vanilla prototypes, inspect the actual vanilla files in `$FACTORIO_DATA_DIR/{core,base,space-age,quality,elevated-rails}` if needed.

### 2. Lua Dialect (Factorio Lua 5.2)
- Factorio embeds a customized **Lua 5.2** runtime.
- Do **not** use Lua 5.3+ syntax: no `//` integer division, no `&`, `|`, `~`, `<<`, `>>` bitwise operators. Use `math.floor(a / b)` and `bit32.*`.
- Prefer `local` variables everywhere; avoid polluting the global namespace.

### 3. Stage Separation
- **Settings stage** (`settings.lua`, `settings-updates.lua`, `settings-final-fixes.lua`): defines mod settings only.
- **Data stage** (`data.lua`, `data-updates.lua`, `data-final-fixes.lua`): defines/modifies `data.raw` prototypes. Use `util.table.deepcopy` when cloning prototypes. Never assume `game` or `storage` exists here.
- **Control stage** (`control.lua` + `require`d scripts): runtime simulation. `data.raw` does **not** exist here; read runtime prototypes via `prototypes.*` (e.g., `prototypes.entity`, `prototypes.item`, `prototypes.recipe`).

### 4. Factorio 2.0+ / 2.1 Conventions & Desync Safety
- Use `storage` (NOT `global`) for persistent runtime state in `control.lua`.
- Never mutate `storage` or `game` state inside `script.on_load` — only restore metatables, local references, or conditional event handlers.
- Guard entity/object handles with `if entity and entity.valid then ... end` before accessing properties across ticks.
- Keep `on_tick` / `on_nth_tick` handlers lightweight; prefer event-driven logic (`on_built_entity`, `on_entity_died`, `on_player_mined_entity`, etc.).
- Put all user-facing strings in `locale/en/<mod-name>.cfg` (UTF-8 without BOM) using localized string tables `{"section.key", arg1}` rather than hardcoded English strings.
- When adding translations (`ru`, `ja`, etc.), inspect vanilla (`$FACTORIO_DATA_DIR/{core,base}/locale/<lang>/`) and cached companion/overhaul `.zip` locales (`runtime/mod-cache/`) so shared item, tier, pump, and valve terms stay consistent with existing mods.

## Verification Workflow

- After editing any mod files, run `./tools/check-mod.py <mod-name>` to validate `info.json`, Lua syntax, locale `.cfg` files, bytecode globals, and (when `lua-language-server` is installed) Factorio 2.1 LuaCATS types generated from `.cache/factorio-api/runtime-api.json` (`./tools/sync-api-docs.sh` refreshes both docs and stubs; pass `--strict` to fail on type warnings).
- To test in a persistent standalone profile, symlink the mod with `./tools/link-mod.sh [--profile <name>] <mod-name>` and run `./tools/run-factorio.sh [--profile <name>] --check-data` (or launch Factorio and inspect `./tools/run-factorio.sh [--profile <name>] --log`).
- To test isolated mod combinations cleanly (e.g. base-only vs Space Age + dependencies), use an auto-GC'd ephemeral run: `./tools/run-factorio.sh --temp-run --with-mod <mod-name> [--base-only] --check-data` (and inspect with `--log --last-run`).
- Run headless runtime tests with `./tools/test-mod.py <mod-name> [--profile <name> | --all-profiles | --filter <substr> | --save <save>]` (use `--list-profiles` to inspect profiles). See `dev-mods/workspace-test-harness/README.md` when writing or configuring tests.
- For automated graphical runs (screenshots, visual checks), use `tools/factorio_virtual.py` (`run_factorio_offscreen`, `write_empty_scenario`, `append_virtual_graphics_config`) so Factorio runs off-screen in an isolated low-priority `kwin_wayland --virtual --xwayland` session without touching the desktop or triggering freeplay/migration prompts.
- Never commit or push changes unless explicitly asked by the user.

## Release & Versioning Workflow

- Regular development commits are **not** releases: do not finalize version numbers or `changelog.txt` release dates during normal dev commits, and avoid labeling dev commits with finalized release versions.
- A real release (pushing to the Mod Portal) follows this sequence:
  0. Pre-release verification: run `./tools/check-mod.py <mod-name> --strict` and `./tools/test-mod.py <mod-name> --all-profiles` (for mods with `tests/profiles/`).
  1. Version finalization (`info.json`) + changelog finalization (`changelog.txt`) + commit
  2. Git tagging the release commit
  3. Upload/publish to the Mod Portal (`./tools/mod-portal.py`)
  4. Version bump (`info.json`) for the next dev cycle + commit
- Keep Mod Portal-facing content (`dev/mod-portal.md`, `info.json`, `changelog.txt`) free of references to the workspace layout, `factorio-dev-workspace`, or `workspace-test-harness`.
- Never commit, tag, push, or upload unless explicitly asked by the user.
