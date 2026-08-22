#!/usr/bin/env python
"""Code ka naksha code se hi banao — doc purana pad jaata hai, yeh nahi.

Do cheezein dikhata hai:
  1. Layers  — kaun kisko import kar sakta hai (aur kya koi niyam tod raha hai)
  2. Usage   — har module kaun-kaun use karta hai

Chalayein:
  python scripts/code_map.py              # poora naksha
  python scripts/code_map.py voice/vad    # sirf ek file ka rishta
"""

from __future__ import annotations

import ast
import collections
import pathlib
import sys

ROOTS = ["app", "mcp_server", "mock_backend", "scripts", "evals", "tests"]

# Layer 1 = sabse neeche (foundation). Teer sirf neeche ki taraf jaane chahiye.
LAYERS = {
    1: ["app.config", "app.logging_setup", "app.observability", "app.llm.budget",
        "app.voice.audio", "app.voice.normalize", "app.schemas", "app.deps"],
    2: ["app.rag.", "app.tools.", "app.llm.client", "app.voice.stt",
        "app.voice.tts", "app.voice.vad"],
    3: ["app.agent."],
    4: ["app.runtime", "app.voice.session"],
    5: ["app.main", "app.api.", "mcp_server.", "mock_backend."],
}


def layer_of(module: str) -> int:
    for level in sorted(LAYERS, reverse=True):
        for prefix in LAYERS[level]:
            if module == prefix.rstrip(".") or module.startswith(prefix):
                return level
    return 0  # tests / scripts


def build_graph() -> dict[str, set[str]]:
    graph: dict[str, set[str]] = {}
    for root in ROOTS:
        for path in pathlib.Path(root).rglob("*.py"):
            if path.name == "__init__.py":
                continue
            module = str(path.with_suffix("")).replace("/", ".")
            deps: set[str] = set()
            for node in ast.walk(ast.parse(path.read_text())):
                targets = []
                if isinstance(node, ast.ImportFrom) and node.module:
                    targets = [node.module]
                elif isinstance(node, ast.Import):
                    targets = [a.name for a in node.names]
                deps.update(
                    t for t in targets if t.startswith(("app", "mcp_server", "mock_backend"))
                )
            graph[module] = deps
    return graph


def main() -> int:
    graph = build_graph()
    users: dict[str, set[str]] = collections.defaultdict(set)
    for module, deps in graph.items():
        for dep in deps:
            users[dep].add(module)

    query = sys.argv[1] if len(sys.argv) > 1 else ""
    if query:
        matches = [m for m in graph if query.replace("/", ".") in m]
        if not matches:
            print(f"'{query}' se koi module match nahi hua")
            return 1
        for module in sorted(matches):
            print(f"\n{module}  (layer {layer_of(module)})")
            print("  imports:")
            for dep in sorted(graph[module]):
                print(f"    -> {dep}  (layer {layer_of(dep)})")
            print("  used by:")
            for user in sorted(users.get(module, [])):
                print(f"    <- {user}")
        return 0

    print("=" * 76)
    print("LAYERS  (5 = entry point, 1 = foundation; teer neeche ki taraf)")
    print("=" * 76)
    by_layer: dict[int, list[str]] = collections.defaultdict(list)
    for module in graph:
        by_layer[layer_of(module)].append(module)
    for level in sorted(by_layer, reverse=True):
        label = {0: "tests/scripts"}.get(level, f"layer {level}")
        print(f"\n{label}")
        for module in sorted(by_layer[level]):
            fan_in = len(users.get(module, []))
            print(f"  {module:<34} <- {fan_in} users")

    print("\n" + "=" * 76)
    print("LAYER VIOLATIONS  (neeche wali layer ne upar wali ko import kiya)")
    print("=" * 76)
    violations = [
        (m, d)
        for m, deps in graph.items()
        for d in deps
        if layer_of(m) and layer_of(d) and layer_of(d) > layer_of(m)
    ]
    if violations:
        for module, dep in sorted(violations):
            print(f"  {module} (L{layer_of(module)})  ->  {dep} (L{layer_of(dep)})")
    else:
        print("  koi nahi — layering saaf hai")

    print("\n" + "=" * 76)
    print("SABSE ZYADA ISTEMAAL HONE WALE MODULE (inhe pehle padhein)")
    print("=" * 76)
    for module, us in sorted(users.items(), key=lambda kv: -len(kv[1]))[:10]:
        app_users = [u for u in us if u.startswith(("app", "mcp_server"))]
        print(f"  {module:<28} {len(us):>2} total  ({len(app_users)} app files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
