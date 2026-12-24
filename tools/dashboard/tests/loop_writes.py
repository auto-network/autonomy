"""Which async functions of the dashboard write to a graph store on the event
loop: read from the code, by following every call made in their own bodies
(what is handed to a thread is not such a call) down to the functions that
hold the SQL. It can miss a call made through an object; it finds no false
one that matters."""

from __future__ import annotations

import ast
import re
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
_WRITES = re.compile(r"(INSERT (OR \w+ )?INTO|UPDATE \w+ SET|DELETE FROM|BEGIN IMMEDIATE|REPLACE INTO)", re.I)
_STORES = {"tools.graph.settings_ops", "tools.graph.db", "tools.graph.ops", "tools.network.ledger.store"}
#: Opening a store may bring its tables up to date; that is not counted.
_OPENS = {"_open", "_open_read", "_pooled_read_handle", "_open_org_db_ro", "GraphDB.for_org", "read_set",
          "read_owned_set", "_open_ro", "GraphDB._open_ro"}


def _modules() -> dict[str, ast.Module]:
    out = {}
    for base in ("tools", "agents"):
        for path in (REPO / base).rglob("*.py"):
            parts = path.relative_to(REPO).with_suffix("").parts
            if "tests" not in parts and "static" not in parts and "node_modules" not in parts:
                out[".".join(parts).removesuffix(".__init__")] = ast.parse(path.read_text(encoding="utf-8"))
    return out


def _imports(module: str, tree: ast.Module) -> dict[str, str]:
    out = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for name in node.names:
                out[name.asname or name.name.split(".")[0]] = name.name if name.asname else name.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                base = ".".join(module.split(".")[:-node.level] + ([node.module] if node.module else []))
            for name in node.names:
                out[name.asname or name.name] = f"{base}.{name.name}"
    return out


def _own_calls(function):
    todo = list(ast.iter_child_nodes(function))
    while todo:
        node = todo.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        if isinstance(node, ast.Call):
            yield node
        todo.extend(ast.iter_child_nodes(node))


def find() -> set[str]:
    """``module:function`` of each."""
    modules = _modules()
    imports = {name: _imports(name, tree) for name, tree in modules.items()}
    functions = {}
    for name, tree in modules.items():
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                functions[(name, node.name)] = node
            elif isinstance(node, ast.ClassDef):
                for inner in node.body:
                    if isinstance(inner, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        functions[(name, f"{node.name}.{inner.name}")] = inner

    def named(module: str, name: str):
        if (module, name) in functions:
            return module, name
        base, _, last = imports.get(module, {}).get(name, "").rpartition(".")
        return (base, last) if (base, last) in functions else None

    def called(module: str, within: str, call: ast.Call):
        f = call.func
        if isinstance(f, ast.Name):
            return named(module, f.id)
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
            if f.value.id == "self" and "." in within:
                key = (module, f"{within.split('.')[0]}.{f.attr}")
                return key if key in functions else None
            target = imports[module].get(f.value.id)
            return named(target, f.attr) if target in modules else None
        return None

    def opens(name: str) -> bool:
        return name in _OPENS or name.endswith("__init__") or "_migrate" in name or "_seed" in name

    callers = defaultdict(set)
    calls = {key: {to for call in _own_calls(node) if (to := called(key[0], key[1], call))}
             for key, node in functions.items()}
    for key, to in calls.items():
        for one in to:
            callers[one].add(key)
    writes = {key for key, node in functions.items()
              if key[0] in _STORES and not opens(key[1]) and isinstance(node, ast.FunctionDef)
              and any(isinstance(c, ast.Constant) and isinstance(c.value, str) and _WRITES.search(c.value)
                      for c in ast.walk(node))}
    todo = list(writes)
    while todo:
        for caller in callers[todo.pop()]:
            if caller not in writes and isinstance(functions[caller], ast.FunctionDef) and not opens(caller[1]):
                writes.add(caller)
                todo.append(caller)
    return {f"{module.removeprefix('tools.dashboard.')}:{name}" for (module, name), node in functions.items()
            if isinstance(node, ast.AsyncFunctionDef) and module.startswith("tools.dashboard")
            and calls[(module, name)] & writes}
