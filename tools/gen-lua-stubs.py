#!/usr/bin/env python3
"""Generate LuaCATS (`---@meta`) stubs from cached Factorio 2.1 API JSON docs.

Reads `.cache/factorio-api/runtime-api.json` and writes LuaLS definition files
under `.cache/factorio-api/stubs/` (`builtins.lua`, `defines.lua`, `concepts.lua`,
`events.lua`, `classes.lua`).
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
API_CACHE_DIR = WORKSPACE_ROOT / ".cache" / "factorio-api"
STUBS_DIR = API_CACHE_DIR / "stubs"

IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
LUA_KEYWORDS = frozenset({
    "and", "break", "do", "else", "elseif", "end", "false", "for",
    "function", "goto", "if", "in", "local", "nil", "not", "or",
    "repeat", "return", "then", "true", "until", "while",
})

BUILTIN_TYPE_MAP = {
    "Any": "any",
    "any": "any",
    "int8": "integer",
    "int16": "integer",
    "int32": "integer",
    "uint": "integer",
    "uint8": "integer",
    "uint16": "integer",
    "uint32": "integer",
    "uint64": "integer",
    "float": "number",
    "double": "number",
    "boolean": "boolean",
    "string": "string",
    "number": "number",
    "table": "table",
    "nil": "nil",
    "LuaObject": "LuaObject",
}


def safe_param_name(name: str, fallback: str = "arg") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", name or fallback)
    if not cleaned or cleaned[0].isdigit():
        cleaned = f"_{cleaned}"
    if cleaned in LUA_KEYWORDS:
        cleaned = f"{cleaned}_"
    return cleaned


def safe_field_key(name: str) -> str:
    if IDENT_RE.match(name) and name not in LUA_KEYWORDS:
        return name
    return f"[{json.dumps(name)}]"


def safe_table_access(parent_expr: str, key: str) -> str:
    if IDENT_RE.match(key) and key not in LUA_KEYWORDS:
        return f"{parent_expr}.{key}"
    return f"{parent_expr}[{json.dumps(key)}]"


def wrap_union_elem(s: str) -> str:
    if " " in s or "|" in s or ":" in s:
        return f"({s})"
    return s


def render_type(t: Any, depth: int = 0) -> str:
    if t is None:
        return "any"
    if isinstance(t, str):
        return BUILTIN_TYPE_MAP.get(t, t)
    if not isinstance(t, dict):
        return "any"

    ct = t.get("complex_type")
    if ct == "builtin":
        name = t.get("value") or t.get("name") or "any"
        return BUILTIN_TYPE_MAP.get(str(name), str(name))
    if ct == "type":
        return render_type(t.get("value"), depth)
    if ct == "array":
        inner = render_type(t.get("value"), depth + 1)
        if "|" in inner or " " in inner or inner.startswith("fun"):
            return f"({inner})[]"
        return f"{inner}[]"
    if ct in ("dictionary", "LuaCustomTable"):
        kt = render_type(t.get("key"), depth + 1)
        vt = render_type(t.get("value"), depth + 1)
        return f"table<{kt}, {vt}>"
    if ct == "LuaLazyLoadedValue":
        vt = render_type(t.get("value"), depth + 1)
        return f"LuaLazyLoadedValue<{vt}>"
    if ct == "union":
        opts: list[str] = []
        for opt in t.get("options", []):
            r = render_type(opt, depth + 1)
            if r not in opts:
                opts.append(r)
        return " | ".join(opts) if opts else "any"
    if ct == "tuple":
        vals = [render_type(v, depth + 1) for v in t.get("values", [])]
        if not vals:
            return "any[]"
        return f"[{', '.join(vals)}]"
    if ct == "literal":
        val = t.get("value")
        if isinstance(val, str):
            return json.dumps(val)
        if isinstance(val, bool):
            return "true" if val else "false"
        if isinstance(val, (int, float)):
            return str(val)
        return "any"
    if ct == "function":
        params = t.get("parameters", [])
        if not params:
            return "function"
        parts = []
        for idx, p in enumerate(params):
            if isinstance(p, dict):
                pname = safe_param_name(p.get("name", f"p{idx + 1}"))
                ptype = render_type(p.get("type", p), depth + 1)
                opt = "?" if p.get("optional") else ""
                parts.append(f"{pname}{opt}: {ptype}")
            else:
                parts.append(f"p{idx + 1}: {render_type(p, depth + 1)}")
        return f"fun({', '.join(parts)})"
    if ct in ("table", "LuaStruct"):
        if depth >= 4:
            return "table"
        entries = list(t.get("parameters") or t.get("attributes") or [])
        vpgs = t.get("variant_parameter_groups") or []
        fields: list[str] = []
        seen_names: set[str] = set()
        for entry in sorted(entries, key=lambda x: x.get("order", 0)):
            fname = entry.get("name")
            if not fname or fname in seen_names:
                continue
            seen_names.add(fname)
            opt = "?" if entry.get("optional") else ""
            if "type" in entry:
                ftype = render_type(entry["type"], depth + 1)
            else:
                ftype = render_attr_type(entry, depth + 1)
            fields.append(f"{safe_field_key(fname)}{opt}: {ftype}")
        for grp in vpgs:
            for entry in sorted(grp.get("parameters", []), key=lambda x: x.get("order", 0)):
                fname = entry.get("name")
                if not fname or fname in seen_names:
                    continue
                seen_names.add(fname)
                ftype = render_type(entry.get("type"), depth + 1)
                fields.append(f"{safe_field_key(fname)}?: {ftype}")
        if not fields:
            return "table"
        return "{ " + ", ".join(fields) + " }"

    return "any"


def render_attr_type(attr: dict[str, Any], depth: int = 0) -> str:
    rt = attr.get("read_type")
    wt = attr.get("write_type")
    types: list[str] = []
    if rt is not None:
        types.append(render_type(rt, depth))
    if wt is not None:
        wstr = render_type(wt, depth)
        if wstr not in types:
            types.append(wstr)
    if not types:
        return "any"
    return " | ".join(types)


def emit_builtins(rt: dict[str, Any], out_dir: Path) -> None:
    lines: list[str] = [
        "---@meta",
        "-- Auto-generated Factorio runtime builtins & globals",
        "",
        "---@alias uint integer",
        "---@alias uint8 integer",
        "---@alias uint16 integer",
        "---@alias uint32 integer",
        "---@alias uint64 integer",
        "---@alias int8 integer",
        "---@alias int16 integer",
        "---@alias int32 integer",
        "---@alias float number",
        "---@alias double number",
        "",
        "---@class LuaObject",
        "---@field valid boolean",
        "---@field object_name string",
        "",
        "---@class LuaLazyLoadedValue<T>",
        "local LuaLazyLoadedValue = {}",
        "---@return T",
        "function LuaLazyLoadedValue.get() end",
        "",
        "---@class EventData",
        "---@field name defines.events | string",
        "---@field tick uint",
        "---@field mod_name? string",
        "",
    ]

    for gobj in sorted(rt.get("global_objects", []), key=lambda x: x["name"]):
        gname = gobj["name"]
        gtype = render_type(gobj.get("type", "table"))
        lines.append(f"---@type {gtype}")
        lines.append(f"{gname} = nil")
        lines.append("")

    for gfn in sorted(rt.get("global_functions", []), key=lambda x: x["name"]):
        fname = gfn["name"]
        params = sorted(gfn.get("parameters", []), key=lambda x: x.get("order", 0))
        pnames: list[str] = []
        for idx, p in enumerate(params):
            pname = safe_param_name(p.get("name", f"arg{idx + 1}"))
            opt = "?" if p.get("optional") else ""
            lines.append(f"---@param {pname}{opt} {render_type(p.get('type'))}")
            pnames.append(pname)
        for rv in sorted(gfn.get("return_values", []), key=lambda x: x.get("order", 0)):
            opt = "?" if rv.get("optional") else ""
            lines.append(f"---@return {render_type(rv.get('type'))}{opt}")
        lines.append(f"function {fname}({', '.join(pnames)}) end")
        lines.append("")

    lines.extend([
        "---@type table<string, any>",
        "storage = {}",
        "",
        "---@class Serpent",
        "---@field block fun(t: any, opts?: table): string",
        "---@field line fun(t: any, opts?: table): string",
        "---@field dump fun(t: any, opts?: table): string",
        "---@type Serpent",
        "serpent = {}",
        "",
        "---@class DataRaw",
        "---@field [string] table<string, any>",
        "---@class DataGlobal",
        "---@field raw DataRaw",
        "---@field extend fun(self: DataGlobal, other_data: table[])",
        "---@type DataGlobal",
        "data = {}",
        "",
        "---@type table<string, string>",
        "mods = {}",
        "",
        "---@type table<string, boolean>",
        "feature_flags = {}",
        "",
        "---@class UtilTable",
        "---@field deepcopy fun(t: any): any",
        "---@field compare fun(a: any, b: any): boolean",
        "---@field merge fun(tables: table[]): table",
        "---@class FactorioUtil",
        "---@field table UtilTable",
        "---@field [string] any",
        "---@type FactorioUtil",
        "util = {}",
        "",
        "---@type table<string, fun(...: integer): integer>",
        "bit32 = {}",
        "",
        "---@type table<string, any>",
        "circuit_connector_definitions = {}",
        "---@type table<string, any>",
        "universal_connector_template = {}",
        "---@type number",
        "default_circuit_wire_max_distance = 9",
        "",
    ])

    (out_dir / "builtins.lua").write_text("\n".join(lines), encoding="utf-8")


def emit_defines(rt: dict[str, Any], out_dir: Path) -> None:
    lines: list[str] = [
        "---@meta",
        "-- Auto-generated Factorio defines",
        "",
        "---@class defines",
        "defines = {}",
        "",
    ]

    def walk_define(node: dict[str, Any], path_str: str) -> None:
        name = node["name"]
        expr = safe_table_access(path_str, name)
        dotted = f"{path_str}.{name}"
        values = node.get("values") or []
        subkeys = node.get("subkeys") or []
        if values and not subkeys:
            lines.append(f"---@enum {dotted}")
            lines.append(f"{expr} = {{")
            for idx, v in enumerate(sorted(values, key=lambda x: x.get("order", 0))):
                vname = v["name"]
                if IDENT_RE.match(vname) and vname not in LUA_KEYWORDS:
                    lines.append(f"  {vname} = {idx},")
                else:
                    lines.append(f"  [{json.dumps(vname)}] = {idx},")
            lines.append("}")
            lines.append("")
        else:
            lines.append(f"---@class {dotted}")
            lines.append(f"{expr} = {{}}")
            for idx, v in enumerate(sorted(values, key=lambda x: x.get("order", 0))):
                vexpr = safe_table_access(expr, v["name"])
                lines.append(f"{vexpr} = {idx}")
            if values:
                lines.append("")
            for sub in sorted(subkeys, key=lambda x: x.get("order", 0)):
                walk_define(sub, expr)

    for d in sorted(rt.get("defines", []), key=lambda x: x.get("order", 0)):
        walk_define(d, "defines")

    (out_dir / "defines.lua").write_text("\n".join(lines), encoding="utf-8")


def emit_concepts(rt: dict[str, Any], out_dir: Path) -> None:
    lines: list[str] = [
        "---@meta",
        "-- Auto-generated Factorio runtime concepts",
        "",
    ]

    for c in sorted(rt.get("concepts", []), key=lambda x: x["name"]):
        cname = c["name"]
        ctype = c.get("type")
        if isinstance(ctype, dict) and ctype.get("complex_type") == "builtin":
            continue

        if isinstance(ctype, dict) and ctype.get("complex_type") in ("table", "LuaStruct"):
            lines.append(f"---@class {cname}")
            entries = list(ctype.get("parameters") or ctype.get("attributes") or [])
            vpgs = ctype.get("variant_parameter_groups") or []
            seen: set[str] = set()
            for entry in sorted(entries, key=lambda x: x.get("order", 0)):
                fname = entry.get("name")
                if not fname or fname in seen:
                    continue
                seen.add(fname)
                opt = "?" if entry.get("optional") else ""
                ftype = (
                    render_type(entry["type"])
                    if "type" in entry
                    else render_attr_type(entry)
                )
                lines.append(f"---@field {safe_field_key(fname)}{opt} {ftype}")
            for grp in vpgs:
                for entry in sorted(grp.get("parameters", []), key=lambda x: x.get("order", 0)):
                    fname = entry.get("name")
                    if not fname or fname in seen:
                        continue
                    seen.add(fname)
                    lines.append(f"---@field {safe_field_key(fname)}? {render_type(entry.get('type'))}")
            lines.append("")
        else:
            lines.append(f"---@alias {cname} {render_type(ctype)}")
            lines.append("")

    (out_dir / "concepts.lua").write_text("\n".join(lines), encoding="utf-8")


def emit_events(rt: dict[str, Any], out_dir: Path) -> None:
    lines: list[str] = [
        "---@meta",
        "-- Auto-generated Factorio runtime events",
        "",
    ]

    for ev in sorted(rt.get("events", []), key=lambda x: x["name"]):
        ename = ev["name"]
        cls_name = f"EventData.{ename}" if ename.startswith("on_") else ename
        lines.append(f"---@class {cls_name} : EventData")
        for field in sorted(ev.get("data", []), key=lambda x: x.get("order", 0)):
            fname = field.get("name")
            if not fname:
                continue
            opt = "?" if field.get("optional") else ""
            ftype = render_type(field.get("type"))
            lines.append(f"---@field {safe_field_key(fname)}{opt} {ftype}")
        if ename.startswith("on_"):
            lines.append(f"---@alias {ename} {cls_name}")
        lines.append("")

    (out_dir / "events.lua").write_text("\n".join(lines), encoding="utf-8")


def emit_classes(rt: dict[str, Any], out_dir: Path) -> None:
    lines: list[str] = [
        "---@meta",
        "-- Auto-generated Factorio runtime classes",
        "",
    ]

    for cls in sorted(rt.get("classes", []), key=lambda x: x["name"]):
        cname = cls["name"]
        parent = cls.get("parent")
        if parent:
            lines.append(f"---@class {cname} : {parent}")
        elif cname != "LuaObject":
            lines.append(f"---@class {cname} : LuaObject")
        else:
            lines.append(f"---@class {cname}")

        for attr in sorted(cls.get("attributes", []), key=lambda x: x.get("order", 0)):
            aname = attr["name"]
            opt = "?" if attr.get("optional") else ""
            atype = render_attr_type(attr)
            lines.append(f"---@field {safe_field_key(aname)}{opt} {atype}")

        for op in cls.get("operators", []):
            if op.get("name") == "index":
                op_type = render_attr_type(op)
                op_opt = "?" if op.get("optional") else ""
                idx_key = "string" if cname == "LuaGuiElement" else "integer|string"
                lines.append(f"---@field [{idx_key}]{op_opt} {op_type}")

        lines.append(f"local {cname} = {{}}")
        lines.append("")

        for m in sorted(cls.get("methods", []), key=lambda x: x.get("order", 0)):
            mname = m["name"]
            fmt = m.get("format") or {}
            pnames: list[str] = []

            if fmt.get("takes_table"):
                tbl_type = render_type({
                    "complex_type": "table",
                    "parameters": m.get("parameters", []),
                    "variant_parameter_groups": m.get("variant_parameter_groups", []),
                })
                opt = "?" if fmt.get("table_optional") else ""
                lines.append(f"---@param args{opt} {tbl_type}")
                pnames.append("args")
            else:
                params = sorted(m.get("parameters", []), key=lambda x: x.get("order", 0))
                used_names: set[str] = set()
                for idx, p in enumerate(params):
                    pname = safe_param_name(p.get("name", f"arg{idx + 1}"))
                    while pname in used_names:
                        pname = f"{pname}_"
                    used_names.add(pname)
                    opt = "?" if p.get("optional") else ""
                    ptype = render_type(p.get("type"))
                    lines.append(f"---@param {pname}{opt} {ptype}")
                    pnames.append(pname)
                vp = m.get("variadic_parameter")
                if vp:
                    lines.append(f"---@param ... {render_type(vp.get('type'))}")
                    pnames.append("...")

            for rv in sorted(m.get("return_values", []), key=lambda x: x.get("order", 0)):
                opt = "?" if rv.get("optional") else ""
                rtype = render_type(rv.get("type"))
                lines.append(f"---@return {rtype}{opt}")

            lines.append(f"function {cname}.{mname}({', '.join(pnames)}) end")
            lines.append("")

    (out_dir / "classes.lua").write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    rt_path = API_CACHE_DIR / "runtime-api.json"
    if not rt_path.is_file():
        print(
            f"Error: {rt_path} not found. Run ./tools/sync-api-docs.sh first.",
            file=sys.stderr,
        )
        sys.exit(1)

    rt = json.loads(rt_path.read_text(encoding="utf-8"))
    STUBS_DIR.mkdir(parents=True, exist_ok=True)

    emit_builtins(rt, STUBS_DIR)
    emit_defines(rt, STUBS_DIR)
    emit_concepts(rt, STUBS_DIR)
    emit_events(rt, STUBS_DIR)
    emit_classes(rt, STUBS_DIR)

    print(
        f"Generated Factorio {rt.get('application_version', '?')} LuaLS stubs in {STUBS_DIR}"
    )


if __name__ == "__main__":
    main()
