import ast
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
DESKTOP = ROOT / "vendor-userspace/desktop"


class BundleImportTest(unittest.TestCase):
    def test_every_local_desktop_module_is_bundled(self):
        bundled = set(re.findall(r'"([a-z_]+\.py)"', (ROOT / "tools/build_ram_bundle.py").read_text()))
        local = {p.name for p in DESKTOP.glob("*.py")}
        for source in ("native.py", "share_server.py"):
            for node in ast.walk(ast.parse((DESKTOP / source).read_text())):
                names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                         else [node.module] if isinstance(node, ast.ImportFrom) and node.module else [])
                for name in names:
                    if f"{name}.py" in local:
                        self.assertIn(f"{name}.py", bundled, f"{source} imports {name}")


if __name__ == "__main__":
    unittest.main()
