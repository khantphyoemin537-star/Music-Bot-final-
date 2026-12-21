#!/usr/bin/env python3
"""
Static check of command / callback registration (no Telegram, no Pyrogram needed).

Parses every plugins/*.py with ``ast`` and verifies:
  1. every required command is registered;
  2. no command is registered twice in overlapping scopes (a duplicate would
     silently shadow the second handler - Pyrogram runs only the first match
     per handler group);
  3. every admin command is protected by ``sudo_only`` or ``owner_only``;
  4. every command mentioned in /help is registered;
  5. every inline-button action has a handler, and callback patterns don't overlap.

Run:  python scripts/check_commands.py        (exit code 1 on problems)
"""

from __future__ import annotations

import ast
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGINS = os.path.join(ROOT, "plugins")

REQUIRED_PLAYBACK = ["play", "vplay", "pause", "resume", "skip", "stop", "queue", "shuffle", "loop", "volume", "clearqueue"]
REQUIRED_ADMIN = ["addassistant", "removeassistant", "assistants", "addsudo", "delsudo", "sudoers",
                  "broadcast", "stats", "leaveallvc"]
PROTECTED_FILTERS = {"sudo_only", "owner_only"}


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def _names(node: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)} | {
        n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)
    }


def _string_literals(node: ast.AST) -> list[str]:
    return [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def collect() -> tuple[list[dict], list[dict]]:
    messages, callbacks = [], []
    for fname in sorted(os.listdir(PLUGINS)):
        if not fname.endswith(".py") or fname.startswith("_"):
            continue
        tree = ast.parse(_read(os.path.join(PLUGINS, fname)))
        for fn in [n for n in ast.walk(tree) if isinstance(n, (ast.AsyncFunctionDef, ast.FunctionDef))]:
            for deco in fn.decorator_list:
                if not (isinstance(deco, ast.Call) and isinstance(deco.func, ast.Attribute)):
                    continue
                kind = deco.func.attr
                if kind not in ("on_message", "on_callback_query") or not deco.args:
                    continue
                expr = deco.args[0]
                used = _names(expr)
                entry = {"file": fname, "func": fn.name, "names": used}
                if kind == "on_message":
                    commands: list[str] = []
                    for call in [n for n in ast.walk(expr) if isinstance(n, ast.Call)]:
                        if getattr(call.func, "attr", "") == "command":
                            commands += _string_literals(call)
                    scope = "private" if "private" in used else "group" if "group_only" in used else "any"
                    entry.update(commands=commands, scope=scope)
                    messages.append(entry)
                else:
                    entry["patterns"] = _string_literals(expr)
                    callbacks.append(entry)
    return messages, callbacks


def check() -> list[str]:
    problems: list[str] = []
    messages, callbacks = collect()

    registered: dict[str, list[dict]] = {}
    for entry in messages:
        for cmd in entry["commands"]:
            registered.setdefault(cmd, []).append(entry)

    for cmd in REQUIRED_PLAYBACK + REQUIRED_ADMIN:
        if cmd not in registered:
            problems.append(f"required command /{cmd} is not registered")

    for cmd, entries in registered.items():
        for i, a in enumerate(entries):
            for b in entries[i + 1:]:
                if a["scope"] == b["scope"] or "any" in (a["scope"], b["scope"]):
                    problems.append(
                        f"/{cmd} registered twice in overlapping scope: {a['file']}:{a['func']} and {b['file']}:{b['func']}"
                    )

    for cmd in REQUIRED_ADMIN + ["admin"]:
        for entry in registered.get(cmd, []):
            if not entry["names"] & PROTECTED_FILTERS:
                problems.append(f"admin command /{cmd} ({entry['func']}) has no sudo_only/owner_only filter")

    ui_source = _read(os.path.join(ROOT, "utils", "ui.py"))
    help_body = ui_source.split("def help_text", 1)[1].split("# ----", 1)[0]
    for cmd in set(re.findall(r"(?<![<\w/])/([a-z]+)", help_body)):
        if cmd not in registered:
            problems.append(f"/help mentions /{cmd} but no handler is registered for it")

    kb_source = _read(os.path.join(ROOT, "utils", "keyboards.py"))
    controls_src = _read(os.path.join(PLUGINS, "controls.py"))
    admin_src = _read(os.path.join(PLUGINS, "admin.py"))
    player_actions = re.search(r"PLAYER_ACTIONS = \((.*?)\)", kb_source, re.S).group(1)
    admin_actions = re.search(r"ADMIN_ACTIONS = \((.*?)\)", kb_source, re.S).group(1)
    for action in re.findall(r'"(\w+)"', player_actions):
        if f'"{action}"' not in controls_src:
            problems.append(f"player button action '{action}' has no handler in plugins/controls.py")
    for action in re.findall(r'"(\w+)"', admin_actions):
        if f'"{action}"' not in admin_src:
            problems.append(f"admin button action '{action}' has no handler in plugins/admin.py")

    patterns = [(p, e["func"]) for e in callbacks for p in e["patterns"]]
    for i, (p1, f1) in enumerate(patterns):
        for p2, f2 in patterns[i + 1:]:
            if f1 != f2 and (p1.startswith(p2.rstrip("$")) or p2.startswith(p1.rstrip("$"))):
                problems.append(f"callback patterns may overlap: {p1} ({f1}) vs {p2} ({f2})")
    for needle in ("ctrl:", "adm:", "show_help", "show_start"):
        if not any(needle in p for p, _ in patterns):
            problems.append(f"no callback handler registered for '{needle}' buttons")
    return problems


def main() -> int:
    messages, callbacks = collect()
    commands = sorted({c for e in messages for c in e["commands"]})
    print(f"{len(messages)} message handlers, {len(callbacks)} callback handlers")
    print("commands:", " ".join("/" + c for c in commands))
    problems = check()
    for problem in problems:
        print("PROBLEM:", problem)
    print("OK: command registration is consistent" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
