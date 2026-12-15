"""Every global name a function reads must exist (2026-12-15: native.run() used `missed`,
a local of main(), and the TV desktop crashed in a restart loop on the box).

A stdlib-only stand-in for pyflakes' undefined-name check: for each module, a name that
symtable resolves as global inside a function must be bound at module level (assignment,
def, class, import, for/with/except target, global declaration) or be a builtin."""

import ast
import builtins
import symtable
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FOLDERS = ("vendor-userspace/desktop", "vendor-userspace/runtime", "pvr", "setup", "tools")


SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda,
          ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def module_level(tree):
    """Nodes that run in the module's own scope: a def or class is yielded (its name is
    bound) but its body is not entered. `global x` inside a function still counts."""
    stack = [tree]
    while stack:
        node = stack.pop()
        yield node
        if isinstance(node, SCOPES):
            stack += [n for n in ast.walk(node) if isinstance(n, ast.Global)]
            continue
        stack += ast.iter_child_nodes(node)


def module_names(tree):
    names = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__spec__", "__builtins__"}
    for node in module_level(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            names.add(node.id)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                names.add((alias.asname or alias.name).split(".")[0])
        elif isinstance(node, ast.Global):
            names.update(node.names)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            names.add(node.name)
    return names


def undefined(path):
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, str(path))
    if any(isinstance(node, ast.ImportFrom) and any(a.name == "*" for a in node.names)
           for node in ast.walk(tree)):
        return []  # star imports: cannot tell
    known = module_names(tree)
    found = []

    def visit(table):
        if table.get_type() == "function":
            for symbol in table.get_symbols():
                if (symbol.is_referenced() and symbol.is_global()
                        and symbol.get_name() not in known):
                    found.append(f"{path.relative_to(ROOT)}: {table.get_name()}() "
                                 f"uses undefined {symbol.get_name()!r}")
        for child in table.get_children():
            visit(child)

    visit(symtable.symtable(source, str(path), "exec"))
    return found


class UndefinedNames(unittest.TestCase):
    def test_no_function_reads_an_undefined_global(self):
        problems = []
        for folder in FOLDERS:
            for path in sorted((ROOT / folder).rglob("*.py")):
                problems += undefined(path)
        self.assertEqual(problems, [])

    def test_catches_the_native_run_bug(self):
        source = "def main():\n    missed = 1\n    run()\n\ndef run():\n    return missed\n"
        table = symtable.symtable(source, "x", "exec")
        run = next(t for t in table.get_children() if t.get_name() == "run")
        self.assertTrue(run.lookup("missed").is_global())
        self.assertNotIn("missed", module_names(ast.parse(source)))


if __name__ == "__main__":
    unittest.main()
