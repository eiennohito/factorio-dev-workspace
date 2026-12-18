#!/usr/bin/env python3
"""Query Factorio's local runtime-api.json and prototype-api.json.

Usage:
  ./tools/api-lookup.py info
  ./tools/api-lookup.py search <pattern> [--stage runtime|prototype|all] [--kind <kind>]
  ./tools/api-lookup.py show <name> [--member <member>] [--stage runtime|prototype|all]
"""

import argparse
import json
import os
import re
import sys
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = WORKSPACE_ROOT / ".cache" / "factorio-api"


def find_api_file(filename: str) -> Path:
    cached = CACHE_DIR / filename
    if cached.is_file():
        return cached
    docs_dir = os.environ.get("FACTORIO_DOCS_DIR")
    if docs_dir:
        candidate = Path(docs_dir) / filename
        if candidate.is_file():
            return candidate
    standalone_docs = WORKSPACE_ROOT / "runtime" / "current" / "doc-html" / filename
    if standalone_docs.is_file():
        return standalone_docs
    fallback = Path("/home/eien/.local/share/Steam/steamapps/common/Factorio/doc-html") / filename
    if fallback.is_file():
        return fallback
    print(
        f"Error: {filename} not found. Run ./tools/sync-api-docs.sh first.",
        file=sys.stderr,
    )
    sys.exit(1)


def load_stage(stage: str) -> dict:
    filename = "runtime-api.json" if stage == "runtime" else "prototype-api.json"
    with open(find_api_file(filename), "r", encoding="utf-8") as f:
        return json.load(f)


def fmt_type(t) -> str:
    if isinstance(t, str):
        return t
    if not isinstance(t, dict):
        return str(t)
    ct = t.get("complex_type", "")
    if ct == "array":
        return f"array[{fmt_type(t.get('value'))}]"
    if ct == "dictionary":
        return f"dict[{fmt_type(t.get('key'))}, {fmt_type(t.get('value'))}]"
    if ct == "union":
        return " | ".join(fmt_type(o) for o in t.get("options", []))
    if ct == "literal":
        return repr(t.get("value"))
    if ct == "type":
        return fmt_type(t.get("value"))
    if ct == "table":
        return "table"
    if ct == "tuple":
        return "(" + ", ".join(fmt_type(v) for v in t.get("values", [])) + ")"
    if ct == "function":
        params = ", ".join(fmt_type(p) for p in t.get("parameters", []))
        return f"function({params})"
    if ct == "LuaCustomTable":
        return f"LuaCustomTable[{fmt_type(t.get('key'))}, {fmt_type(t.get('value'))}]"
    if ct == "LuaLazyLoadedValue":
        return f"LuaLazyLoadedValue[{fmt_type(t.get('value'))}]"
    if ct == "struct":
        return "struct"
    return ct or json.dumps(t)


def iter_entries(data: dict, stage: str):
    if stage == "runtime":
        sections = [
            ("class", "classes"),
            ("event", "events"),
            ("concept", "concepts"),
            ("define", "defines"),
            ("global_object", "global_objects"),
            ("global_function", "global_functions"),
        ]
    else:
        sections = [
            ("prototype", "prototypes"),
            ("type", "types"),
            ("define", "defines"),
        ]
    for kind, key in sections:
        for item in data.get(key, []):
            yield stage, kind, item


def cmd_info(_args):
    for stage in ("runtime", "prototype"):
        data = load_stage(stage)
        print(
            f"{stage}: Factorio {data.get('application_version')} "
            f"(api_version {data.get('api_version')})"
        )
        for key in (
            "classes",
            "events",
            "concepts",
            "prototypes",
            "types",
            "defines",
            "global_objects",
            "global_functions",
        ):
            if key in data:
                print(f"  {key}: {len(data[key])}")


def cmd_search(args):
    rx = re.compile(args.pattern, re.IGNORECASE)
    stages = ["runtime", "prototype"] if args.stage == "all" else [args.stage]
    matches = []
    for stage in stages:
        data = load_stage(stage)
        for st, kind, item in iter_entries(data, stage):
            if args.kind and kind != args.kind:
                continue
            name = item.get("name", "")
            if rx.search(name):
                desc = (item.get("description") or "").splitlines()[0:1]
                summary = desc[0][:90] if desc else ""
                matches.append((st, kind, name, summary))
    for st, kind, name, summary in matches[: args.limit]:
        print(f"[{st}:{kind}] {name}" + (f" — {summary}" if summary else ""))
    if len(matches) > args.limit:
        print(f"... ({len(matches) - args.limit} more; use --limit to show more)")
    if not matches:
        print("No matches found.")


def print_member_list(title: str, items: list, member_rx=None):
    filtered = [
        m for m in items if not member_rx or member_rx.search(m.get("name", ""))
    ]
    if not filtered:
        return
    print(f"\n  {title} ({len(filtered)}):")
    for m in filtered:
        name = m.get("name", "")
        if "parameters" in m:
            params = ", ".join(
                f"{p['name']}: {fmt_type(p.get('type'))}"
                + ("?" if p.get("optional") else "")
                for p in m.get("parameters", [])
            )
            rets = ", ".join(
                fmt_type(r.get("type")) for r in m.get("return_values", [])
            )
            sig = f"{name}({params})" + (f" -> {rets}" if rets else "")
        else:
            t = fmt_type(m.get("type")) if "type" in m else ""
            rw = ""
            if "read_type" in m or "write_type" in m:
                rw = f" [R:{fmt_type(m['read_type']) if 'read_type' in m else '-'} W:{fmt_type(m['write_type']) if 'write_type' in m else '-'}]"
            elif t:
                rw = f": {t}"
            if m.get("optional"):
                rw += " (optional)"
            if "default" in m:
                rw += f" = {m['default']}"
            sig = f"{name}{rw}"
        desc = (m.get("description") or "").strip().splitlines()
        first = f" — {desc[0][:100]}" if desc else ""
        print(f"    - {sig}{first}")


def print_define_tree(item: dict, prefix: str = "defines", depth: int = 0):
    indent = "  " * depth
    full = f"{prefix}.{item['name']}" if prefix else item["name"]
    print(f"{indent}{full}")
    for val in item.get("values", []):
        desc = (val.get("description") or "").splitlines()
        s = f" — {desc[0][:80]}" if desc else ""
        print(f"{indent}  .{val['name']}{s}")
    for sub in item.get("subkeys", []):
        print_define_tree(sub, full, depth + 1)


def cmd_show(args):
    stages = ["runtime", "prototype"] if args.stage == "all" else [args.stage]
    member_rx = re.compile(args.member, re.IGNORECASE) if args.member else None
    found = False
    for stage in stages:
        data = load_stage(stage)
        for st, kind, item in iter_entries(data, stage):
            if item.get("name", "").lower() != args.name.lower():
                continue
            found = True
            print(f"=== [{st}:{kind}] {item['name']} ===")
            if item.get("parent"):
                print(f"  parent: {item['parent']}")
            if item.get("typename"):
                print(f"  prototype type: {item['typename']}")
            if item.get("description"):
                print(f"  {item['description'].strip()}")
            if kind == "define":
                print_define_tree(item, "defines", 1)
                continue
            if "type" in item and kind in ("concept", "type", "global_object"):
                print(f"  type: {fmt_type(item['type'])}")
            if "data" in item:
                print_member_list("event data", item["data"], member_rx)
            if "attributes" in item:
                print_member_list("attributes", item["attributes"], member_rx)
            if "methods" in item:
                print_member_list("methods", item["methods"], member_rx)
            if "properties" in item:
                print_member_list("properties", item["properties"], member_rx)
            if "parameters" in item:
                print_member_list("parameters", item["parameters"], member_rx)
    if not found:
        print(f"No exact match for '{args.name}'. Try: api-lookup.py search {args.name}")
        sys.exit(1)


def main():
    parser = argparse.ArgumentParser(description="Query Factorio local API JSON docs")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("info", help="Show Factorio API version and counts")

    p_search = sub.add_parser("search", help="Regex search across API symbols")
    p_search.add_argument("pattern", help="Case-insensitive regex pattern")
    p_search.add_argument("--stage", choices=["runtime", "prototype", "all"], default="all")
    p_search.add_argument("--kind", help="Filter by kind (class, event, prototype, type, concept, define)")
    p_search.add_argument("--limit", type=int, default=40)

    p_show = sub.add_parser("show", help="Show full details for an exact symbol name")
    p_show.add_argument("name", help="Exact symbol name (e.g. LuaEntity, on_built_entity, InserterPrototype)")
    p_show.add_argument("--member", help="Regex filter for methods/attributes/properties")
    p_show.add_argument("--stage", choices=["runtime", "prototype", "all"], default="all")

    args = parser.parse_args()
    if args.cmd == "info":
        cmd_info(args)
    elif args.cmd == "search":
        cmd_search(args)
    elif args.cmd == "show":
        cmd_show(args)


if __name__ == "__main__":
    main()
