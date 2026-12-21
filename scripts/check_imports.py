#!/usr/bin/env python3
"""
Static import audit (no third-party packages needed):
  * every ``from <project module> import name`` names something that module really defines;
  * the project's module-level import graph has no cycles (function-level imports are ignored,
    they are the standard way to break a cycle);
  * every third-party package imported anywhere is declared in requirements.txt.

Run:  python scripts/check_imports.py        (exit code 1 on problems)
"""

from __future__ import annotations

import ast
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP_DIRS = {"tests", "scripts", "docs", "__pycache__", ".git"}
# import name -> pip distribution name
THIRD_PARTY = {
    "pyrogram": "kurigram", "pytgcalls": "py-tgcalls", "motor": "motor", "aiohttp": "aiohttp",
    "yt_dlp": "yt-dlp", "dotenv": "python-dotenv", "cryptography": "cryptography", "tgcrypto": "tgcrypto",
}
STDLIB = set(sys.stdlib_module_names)


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def modules() -> dict[str, str]:
    found = {}
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        for fname in filenames:
            if fname.endswith(".py"):
                path = os.path.join(dirpath, fname)
                rel = os.path.relpath(path, ROOT)[:-3].replace(os.sep, ".")
                found[rel[: -len(".__init__")] if rel.endswith(".__init__") else rel] = path
    return found


def defined_names(tree: ast.Module) -> set[str]:
    names = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                names |= {n.id for n in ast.walk(t) if isinstance(n, ast.Name)}
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names |= {(a.asname or a.name).split(".")[0] for a in node.names}
        elif isinstance(node, (ast.If, ast.Try)):
            for sub in ast.walk(node):
                if isinstance(sub, (ast.FunctionDef, ast.ClassDef)):
                    names.add(sub.name)
                elif isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store):
                    names.add(sub.id)
    return names


def check() -> list[str]:
    problems: list[str] = []
    mods = modules()
    trees = {name: ast.parse(_read(path)) for name, path in mods.items()}
    defs = {name: defined_names(tree) for name, tree in trees.items()}
    graph: dict[str, set[str]] = {name: set() for name in mods}
    third_party_used: dict[str, set[str]] = {}

    for name, tree in trees.items():
        module_level = {id(n) for n in tree.body}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                targets = [(a.name, None) for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                targets = [(node.module, [a.name for a in node.names])]
            else:
                continue
            top_level_stmt = id(node) in module_level
            for target, imported in targets:
                top = target.split(".")[0]
                if target in mods or any(m == target or m.startswith(target + ".") for m in mods):
                    if top_level_stmt and target in mods:
                        graph[name].add(target)
                    if imported and target in defs:
                        for sym in imported:
                            if sym != "*" and sym not in defs[target] and f"{target}.{sym}" not in mods:
                                problems.append(f"{name}: 'from {target} import {sym}' - {sym} is not defined there")
                elif top in THIRD_PARTY:
                    third_party_used.setdefault(top, set()).add(name)
                elif top not in STDLIB and top not in {m.split('.')[0] for m in mods}:
                    problems.append(f"{name}: imports unknown module '{target}'")

    # cycles (module-level imports only)
    state: dict[str, int] = {}

    def visit(node: str, stack: list[str]) -> None:
        state[node] = 1
        for nxt in graph.get(node, ()):
            if state.get(nxt) == 1:
                problems.append("circular import: " + " -> ".join(stack[stack.index(nxt):] + [node, nxt]) if nxt in stack else f"circular import: {node} -> {nxt}")
            elif nxt not in state:
                visit(nxt, stack + [node])
        state[node] = 2

    for name in graph:
        if name not in state:
            visit(name, [])

    req = _read(os.path.join(ROOT, "requirements.txt")).lower()
    declared = {line.split("[")[0].split(">")[0].split("=")[0].split("<")[0].split("~")[0].strip()
                for line in req.splitlines() if line.strip() and not line.startswith("#")}
    for top, users in sorted(third_party_used.items()):
        if THIRD_PARTY[top].lower() not in declared:
            problems.append(f"'{top}' is imported by {sorted(users)} but '{THIRD_PARTY[top]}' is not in requirements.txt")
    return problems


def main() -> int:
    mods = modules()
    problems = check()
    print(f"{len(mods)} project modules analysed")
    for p in problems:
        print("PROBLEM:", p)
    print("OK: no broken imports, no cycles, requirements cover all third-party imports" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
