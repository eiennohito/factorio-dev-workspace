-- Shared modular test runner library for workspace mods.
-- Loaded inside a target mod's Lua VM via:
--   require("__workspace-test-harness__.runner").register({ mod_name = "<mod>", ... })

local M = {}

---@class WTH.TestCase
---@field name string
---@field description string
---@field run fun(ctx: table): boolean, string?

---@class WTH.TestSuite
---@field name string
---@field description string
---@field cases WTH.TestCase[]

---@class WTH.TestResult
---@field suite string
---@field case string
---@field id string
---@field ok boolean
---@field detail? string

---@class WTH.RunnerOptions
---@field mod_name string
---@field tag? string
---@field manifest? string[]
---@field harness? table
---@field extra_summary? fun(): string?

---@class WTH.Runner
---@field list fun(): { name: string, description: string, cases: { name: string, description: string }[] }[]
---@field format_list fun(): string
---@field run fun(filter?: string): boolean, WTH.TestResult[]
---@field run_all fun(): boolean, WTH.TestResult[]

---@param s? string
---@return string?
local function trim(s)
  if type(s) ~= "string" then return nil end
  local out = s:match("^%s*(.-)%s*$")
  if out == "" then return nil end
  return out
end

---@param mod_name string
---@param manifest string[]
---@return WTH.TestSuite[]
local function load_suites(mod_name, manifest)
  local suites = {}
  local seen_suites = {}
  local prefix = "__" .. mod_name .. "__.tests.suites."

  for _, suite_name in ipairs(manifest) do
    assert(type(suite_name) == "string" and suite_name ~= "", "Invalid suite name in tests.manifest for " .. mod_name)
    assert(not seen_suites[suite_name], "Duplicate suite name in tests.manifest: " .. suite_name)
    seen_suites[suite_name] = true

    local suite = require(prefix .. suite_name)
    assert(type(suite) == "table", "Suite did not return a table: " .. suite_name)
    assert(
      suite.name == suite_name,
      string.format("Suite name mismatch: expected '%s', got '%s'", suite_name, tostring(suite.name))
    )
    assert(type(suite.description) == "string" and suite.description ~= "", "Missing description in suite: " .. suite_name)
    assert(type(suite.cases) == "table" and #suite.cases > 0, "Suite has no cases: " .. suite_name)

    local seen_cases = {}
    for idx, c in ipairs(suite.cases) do
      assert(type(c.name) == "string" and c.name ~= "", string.format("Case #%d missing name in suite '%s'", idx, suite_name))
      assert(not seen_cases[c.name], string.format("Duplicate case '%s' in suite '%s'", c.name, suite_name))
      seen_cases[c.name] = true
      assert(type(c.description) == "string" and c.description ~= "", string.format("Case '%s/%s' missing description", suite_name, c.name))
      assert(type(c.run) == "function", string.format("Case '%s/%s' missing run function", suite_name, c.name))
    end

    table.insert(suites, suite)
  end
  return suites
end

--- Create a modular test runner bound to `opts.mod_name`.
--- Must be called at control.lua top-level so Factorio allows eager `require()`.
---@param opts WTH.RunnerOptions
---@return WTH.Runner
function M.create(opts)
  assert(type(opts) == "table", "workspace-test-harness: opts table required")
  local mod_name = opts.mod_name
  assert(type(mod_name) == "string" and mod_name ~= "", "workspace-test-harness: opts.mod_name required")

  local tag = opts.tag or (mod_name:upper() .. "-TEST")
  local manifest = opts.manifest or require("__" .. mod_name .. "__.tests.manifest")
  local harness = opts.harness or require("__" .. mod_name .. "__.tests.harness")
  assert(type(manifest) == "table", "workspace-test-harness: tests.manifest must return an array")
  assert(type(harness) == "table" and type(harness.create_context) == "function", "workspace-test-harness: tests.harness must export create_context()")

  local extra_summary = opts.extra_summary
  local cached_suites = load_suites(mod_name, manifest)

  ---@type WTH.Runner
  ---@diagnostic disable-next-line: missing-fields
  local runner = {}

  function runner.list()
    local out = {}
    for _, suite in ipairs(cached_suites) do
      local cases = {}
      for _, c in ipairs(suite.cases) do
        table.insert(cases, { name = c.name, description = c.description })
      end
      table.insert(out, {
        name = suite.name,
        description = suite.description,
        cases = cases,
      })
    end
    return out
  end

  function runner.format_list()
    local lines = {}
    local suite_cnt = 0
    local case_cnt = 0
    for _, suite in ipairs(cached_suites) do
      suite_cnt = suite_cnt + 1
      table.insert(lines, string.format("[%s] %s (%d): %s", tag, suite.name, #suite.cases, suite.description))
      for _, c in ipairs(suite.cases) do
        case_cnt = case_cnt + 1
        table.insert(lines, string.format("  - %s/%s: %s", suite.name, c.name, c.description))
      end
    end
    table.insert(lines, string.format("[%s] Total: %d suites, %d cases", tag, suite_cnt, case_cnt))
    return table.concat(lines, "\n")
  end

  ---@param filter? string
  ---@return boolean, WTH.TestResult[]
  function runner.run(filter)
    local norm_filter = trim(filter)
    local selected = {}
    for _, suite in ipairs(cached_suites) do
      for _, c in ipairs(suite.cases) do
        local full_name = suite.name .. "/" .. c.name
        if (not norm_filter) or string.find(full_name, norm_filter, 1, true) then
          table.insert(selected, { suite = suite, case = c, full_name = full_name })
        end
      end
    end

    local results = {}
    if #selected == 0 then
      local msg = string.format("[%s][SUMMARY] all_ok=false passed=0 total=0 filter=%s (no matching cases)", tag, tostring(norm_filter))
      print(msg)
      log(msg)
      return false, results
    end

    local ctx = harness.create_context()
    local total = 0
    local passed = 0

    local function execute_selected()
      for _, entry in ipairs(selected) do
        if type(ctx.reset_case) == "function" then
          ctx.reset_case()
        end
        total = total + 1
        local call_ok, res_ok, detail = pcall(entry.case.run, ctx)
        local ok = call_ok and (res_ok == true)
        if not call_ok then
          detail = "runtime error: " .. tostring(res_ok)
        end
        if ok then
          passed = passed + 1
        end
        local status = ok and "PASS" or "FAIL"
        local line = string.format("[%s][%s] %s: %s", tag, status, entry.full_name, tostring(detail or ""))
        print(line)
        log(line)
        table.insert(results, {
          suite = entry.suite.name,
          case = entry.case.name,
          id = entry.full_name,
          ok = ok,
          detail = detail,
        })
      end
    end

    local run_ok, run_err = pcall(execute_selected)
    local td_ok = true
    local td_err = nil
    if type(ctx.teardown) == "function" then
      td_ok, td_err = pcall(ctx.teardown)
    end
    if not td_ok then
      local err_line = string.format("[%s][ERROR] teardown failed: %s", tag, tostring(td_err))
      print(err_line)
      log(err_line)
    end
    if not run_ok then
      error(run_err)
    end

    local all_ok = td_ok and (passed == total)
    local extra = extra_summary and extra_summary() or nil
    local suffix = (extra and extra ~= "") and (" " .. extra) or ""
    local summary = string.format(
      "[%s][SUMMARY] all_ok=%s passed=%d total=%d filter=%s%s",
      tag, tostring(all_ok), passed, total, tostring(norm_filter or "all"), suffix
    )
    print(summary)
    log(summary)
    return all_ok, results
  end

  function runner.run_all()
    return runner.run(nil)
  end

  return runner
end

--- Create a runner and register `<mod_name>-tests` remote interface.
---@param opts WTH.RunnerOptions
---@return WTH.Runner
function M.register(opts)
  local runner = M.create(opts)
  remote.add_interface(opts.mod_name .. "-tests", {
    run = function(filter)
      return runner.run(filter)
    end,
    list = function()
      return runner.list()
    end,
    format_list = function()
      return runner.format_list()
    end,
  })
  return runner
end

return M
