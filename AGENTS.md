# Factorio Mod Development Workspace Rules

This workspace is for developing personal Factorio mods (targeting **Factorio 2.1+**).

## Workspace Layout & Paths

- Mod sources live in `mods/<mod-name>/` (each containing `info.json`).
- Each `mods/<mod-name>/` directory is its own independent git repository (ignored via `mods/*` in the workspace `.gitignore`). Mod-specific dev scripts belong in `mods/<mod-name>/tools/` and are excluded from release archives by `tools/package-mod.py`.
- Packaged releases go in `dist/<name>_<version>.zip` (gitignored).
- Central paths are configured in `factorio-paths.env` (currently pointing to the Linux Steam install at `/home/eien/.local/share/Steam/steamapps/common/Factorio` and user data at `/home/eien/.factorio`). Never hardcode Factorio paths in scripts — source `factorio-paths.env`.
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

## Verification Workflow

- After editing any mod files, run `./tools/check-mod.py <mod-name>` to validate `info.json`, Lua syntax, locale `.cfg` files, and common 2.0+ pitfalls.
- To test in Factorio, symlink the mod with `./tools/link-mod.sh <mod-name>` and run `./tools/run-factorio.sh --check-data` (or launch Factorio and inspect `./tools/run-factorio.sh --log`).
- Never commit or push changes unless explicitly asked by the user.
