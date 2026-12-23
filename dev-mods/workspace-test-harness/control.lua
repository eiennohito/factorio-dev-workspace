-- Control stage entry point for Workspace Test Harness (non-portal dev mod).
-- Provides:
--   1. One-shot headless runner for Factorio 2.1 `--test-scenario` / `--test-save`
--      driven by `--test-arg "<mod>[:<filter>]"` and exiting via `script.finish_test`.
--   2. Interactive `/ws-test [mod] [filter|list]` command for dev profiles.

---@param raw? string
---@return string?, string?
local function parse_test_arg(raw)
  if type(raw) ~= "string" or raw == "" then
    return nil, nil
  end
  local mod_name, rest = raw:match("^([^:]+):?(.*)$")
  if not mod_name or mod_name == "" then
    return nil, nil
  end
  local filter = (rest and rest ~= "") and rest or nil
  return mod_name, filter
end

local function write_result_file(ok, lines, passed, failed, total)
  local header = string.format(
    "ALL_OK=%s passed=%d failed=%d total=%d",
    tostring(ok == true), passed, failed, total
  )
  local body = (#lines > 0) and (header .. "\n" .. table.concat(lines, "\n") .. "\n") or (header .. "\n")
  helpers.write_file("test-result.txt", body, false)
end

local target_mod, target_filter = parse_test_arg(script.test_arg)
if target_mod then
  local ran = false
  script.on_event(defines.events.on_tick, function()
    if ran then return end
    ran = true
    script.on_event(defines.events.on_tick, nil)

    local iface = target_mod .. "-tests"
    if not remote.interfaces[iface] then
      local msg = "Test interface '" .. iface .. "' was not registered by mod '" .. target_mod .. "'"
      log("[WS-TEST][FAIL] " .. msg)
      write_result_file(false, { "[FAIL] " .. target_mod .. ": " .. msg }, 0, 1, 1)
      script.finish_test(false)
      return
    end

    local call_ok, ok, results = pcall(remote.call, iface, "run", target_filter)
    if not call_ok then
      local msg = "runtime error: " .. tostring(ok)
      log("[WS-TEST][FAIL] " .. target_mod .. ": " .. msg)
      write_result_file(false, { "[FAIL] " .. target_mod .. ": " .. msg }, 0, 1, 1)
      script.finish_test(false)
      return
    end

    local passed = 0
    local failed = 0
    local lines = {}
    for _, r in ipairs(results or {}) do
      local rid = tostring(r.id or (tostring(r.suite) .. "/" .. tostring(r.case)))
      local detail = tostring(r.detail or r.msg or "")
      if r.ok then
        passed = passed + 1
        lines[#lines + 1] = string.format("[PASS] %s: %s", rid, detail)
      else
        failed = failed + 1
        lines[#lines + 1] = string.format("[FAIL] %s: %s", rid, detail)
      end
    end

    local all_ok = (ok == true)
    write_result_file(all_ok, lines, passed, failed, #(results or {}))
    script.finish_test(all_ok)
  end)
end

---@return string[]
local function find_test_interfaces()
  local out = {}
  for name, funcs in pairs(remote.interfaces) do
    local mod_name = name:match("^(.+)%-tests$")
    if mod_name and funcs and funcs["run"] then
      table.insert(out, mod_name)
    end
  end
  table.sort(out)
  return out
end

---@param player LuaPlayer?
---@param msg string
local function emit(player, msg)
  if player and player.valid then
    player.print(msg)
  else
    print(msg)
    log(msg)
  end
end

commands.add_command(
  "ws-test",
  "Run workspace mod tests (/ws-test [mod] [filter|list])",
  ---@param cmd CustomCommandData
  function(cmd)
    local player = cmd.player_index and game.get_player(cmd.player_index)
    if player and player.valid and not player.admin then
      player.print("Admin privileges required to run /ws-test.")
      return
    end

    local raw = cmd.parameter and cmd.parameter:match("^%s*(.-)%s*$") or ""
    local mod_arg, rest = raw:match("^(%S+)%s*(.-)$")
    local available = find_test_interfaces()

    if not mod_arg or mod_arg == "list" then
      if #available == 0 then
        emit(player, "[WS-TEST] No <mod>-tests remote interfaces registered.")
        return
      end
      emit(player, "[WS-TEST] Available testable mods: " .. table.concat(available, ", "))
      return
    end

    local iface = mod_arg .. "-tests"
    if not remote.interfaces[iface] then
      emit(player, string.format("[WS-TEST] Mod '%s' does not expose '%s'. Available: %s", mod_arg, iface, table.concat(available, ", ")))
      return
    end

    local arg = (rest and rest ~= "") and rest or nil
    if arg == "list" then
      if remote.interfaces[iface]["format_list"] then
        emit(player, tostring(remote.call(iface, "format_list")))
      else
        local suites = remote.call(iface, "list") or {}
        for _, s in ipairs(suites) do
          emit(player, string.format("[WS-TEST] %s (%d): %s", tostring(s.name), #(s.cases or {}), tostring(s.description or "")))
        end
      end
      return
    end

    local ok, results = remote.call(iface, "run", arg)
    local passed = 0
    for _, r in ipairs(results or {}) do
      if r.ok then passed = passed + 1 end
    end
    emit(player, string.format("[WS-TEST] %s: all_ok=%s passed=%d/%d", mod_arg, tostring(ok == true), passed, #(results or {})))
  end
)
