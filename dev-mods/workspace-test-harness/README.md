# Workspace Test Harness (`workspace-test-harness`)

Local non-portal development mod providing the shared Lua test runner library (`runner.lua`), empty test scenario (`scenarios/empty/`), headless `--test-scenario` / `--test-save` driver (`control.lua`), and interactive `/ws-test` command for all workspace mods.

## Running Tests

```bash
./tools/test-mod.py <mod-name> --list-profiles
./tools/test-mod.py <mod-name> --all-profiles
./tools/test-mod.py <mod-name> --profile <name> [--filter <substr>] [--verbose]
./tools/test-mod.py <mod-name> --profile <runtime-profile> --save <save>
```

CLI overrides combinable with any profile: `--filter <substr>`, `--with-mod <name>` (repeatable), `--with-dlc`, `--setting KEY=VALUE` (repeatable), `--config-change` / `--no-config-change`, `--save <spec>`, `--ticks <N>`, `--keep`, `--verbose`.

## Interactive Dev-Profile Usage

Link into any persistent dev profile and run in-game as admin:

```bash
./tools/link-mod.sh --profile <name> workspace-test-harness
```

- `/ws-test` or `/ws-test list` — List mods exposing `<mod>-tests` remote interfaces
- `/ws-test <mod> list` — List suites and cases for `<mod>`
- `/ws-test <mod> [filter]` — Run all or filtered cases for `<mod>`

## Per-Mod `tests/` Layout

Every testable mod uses this structure under `mods/<mod>/tests/` (automatically excluded from release `.zip` archives by `tools/package-mod.py`):

- `tests/manifest.lua` — Pure Lua array of suite names (safe to probe with `pcall(require, "tests.manifest")` in any stage).
- `tests/harness.lua` — Exports `create_context()` returning a context table with:
  - `reset_case()` (optional): runs before every case to reset surfaces, entities, GUI, or `storage`.
  - `teardown()` (optional): runs after all selected cases complete.
  - Any mod-specific helpers/fixtures passed to each case's `run(ctx)`.
- `tests/suites/<domain>.lua` — Returns a suite table:
  ```lua
  return {
    name = "<domain>", -- must match filename
    description = "...",
    cases = {
      {
        name = "case_name",
        description = "...",
        run = function(ctx)
          -- return true, "detail" or raise via assert(...)
          return true, "ok"
        end,
      },
    },
  }
  ```
- `tests/profiles/<name>.json` — Declarative run profiles (see schema below).

## Registration in `control.lua`

Call `runner.register(...)` at `control.lua` top-level (Factorio forbids `require` after control initialization):

```lua
if script.active_mods["workspace-test-harness"] and pcall(require, "tests.manifest") then
  require("__workspace-test-harness__.runner").register({
    mod_name = "<mod-name>",
    tag = "MOD-TEST",              -- optional log prefix (default: <MOD>-TEST)
    -- manifest = ...,             -- optional override table
    -- harness = ...,              -- optional override table
    extra_summary = function()     -- optional extra fields appended to [SUMMARY]
      return "key=val"
    end,
  })
end
```

`runner.register(opts)` eagerly loads `tests.manifest`, `tests.harness`, and every `tests.suites.<name>`, validates metadata, wraps each case in `pcall`, logs `[TAG][PASS|FAIL]` and `[TAG][SUMMARY]`, returns `all_ok, results` (each entry `{ suite, case, id, ok, detail }`), and registers remote interface `<mod-name>-tests` with `run(filter?)`, `list()`, and `format_list()`.

## Declarative Profiles (`tests/profiles/*.json`)

```json
{
  "description": "Human-readable profile description",
  "dlcs": false,
  "mods": [],
  "settings": {},
  "config_change": true,
  "filter": null,
  "ticks": 10,
  "save": null,
  "enabled": true
}
```

- `dlcs`: `false`, `true` (all installed DLCs), or an array (e.g. `["quality"]`). In Factorio 2.1, `quality` automatically enables `recycler`, and `space-age` automatically enables `elevated-rails`, `quality`, and `recycler`.
- `mods`: Extra mod names to enable; transitive mandatory dependencies are resolved recursively from `runtime/mod-cache/`, profile mods, and Steam mods.
- `settings`: Startup setting overrides applied via a temporary `workspace-test-config` overlay mod (created **only** when `settings` is non-empty).
- `config_change`: Defaults to `true` on fresh maps (runs `--create`, enables `workspace-config-bump`, then runs `--test-save` so real `script.on_configuration_changed` fires). When `false`, runs in a single `--test-scenario workspace-test-harness/empty` invocation.
- `ticks`: Safety cap passed to `--test-ticks` (default: `10`; `script.finish_test` normally exits on tick 1).
- `enabled`: Set to `false` to skip a profile during `--all-profiles`.

## How `tools/test-mod.py` Executes Runs

- Uses Factorio 2.1's native `--test-scenario workspace-test-harness/empty` and `--test-save <save>` with `--test-arg "<mod>[:<filter>]"` and `--test-ticks <N>`.
- Every profile executes with a real, valid `LuaPlayer` (`game.players[1]`) headlessly.
- `control.lua` parses `script.test_arg`, calls `remote.call("<mod>-tests", "run", filter)` inside `pcall` on tick 1, writes `script-output/test-result.txt`, and exits via `script.finish_test(ok)`.
- `tools/test-mod.py` checks exit code, `test-result.txt`, and scans `factorio-current.log` for errors, preserving the temp run directory under `runtime/runs/` on failure.
- `--profile <name>` checks `mods/<mod>/tests/profiles/<name>.json` first, falling back to `runtime/profiles/<name>/mods/mod-list.json` (or force with `--runtime-profile <name>`).
