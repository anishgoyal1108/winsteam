"""Where the modules that were tidied take their imports from.

The standard library and winsteam.env are imported at the top of a module.
A function-level import is kept only where it has a reason the module says:
perms.main reads the shared environment when it runs.
"""
import ast
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

MODULES = (
    "winsteam/compat.py", "winsteam_compat.py", "winsteam_migrate.py",
    "winsteam/ui/wizard.py", "winsteam/logs.py", "winsteam/flatpak.py",
    "winsteam/ui/theme.py", "winsteam/ui/art.py", "winsteam/hid.py",
    "winsteam/gpu.py", "winsteam/perms.py", "winsteam/renderer/config.py",
)

# (module, function, imported module): the deferrals that stay, each with
# its reason beside it in the code.
KEPT = {("winsteam/perms.py", "main", "winsteam.env")}


def function_imports(path):
    """(function, imported module) for every import inside a function."""
    tree = ast.parse((ROOT / path).read_text())
    found = []
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(function):
            if isinstance(node, ast.Import):
                found += [(function.name, alias.name) for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                found.append((function.name, node.module))
    return found


class ModuleImportTests(unittest.TestCase):
    def test_the_standard_library_is_imported_at_the_top(self):
        for path in MODULES:
            with self.subTest(module=path):
                self.assertEqual(
                    [(fn, name) for fn, name in function_imports(path)
                     if name.split(".")[0] in sys.stdlib_module_names],
                    [],
                )

    def test_the_shared_environment_is_imported_at_the_top(self):
        for path in MODULES:
            with self.subTest(module=path):
                self.assertEqual(
                    [(fn, name) for fn, name in function_imports(path)
                     if name == "winsteam.env"
                     and (path, fn, name) not in KEPT],
                    [],
                )

    def test_each_module_imports_on_its_own_and_in_either_order(self):
        """An import cycle shows as an ImportError in a fresh interpreter."""
        names = [p[:-3].replace("/", ".") for p in MODULES]
        orders = [[name] for name in names]
        orders += [["winsteam.compat", "winsteam.gpu"],
                   ["winsteam.gpu", "winsteam.compat"]]
        environment = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        for order in orders:
            with self.subTest(order=order):
                result = subprocess.run(
                    [sys.executable, "-B", "-c",
                     "import " + ", ".join(order)],
                    cwd=ROOT, capture_output=True, text=True, timeout=60,
                    env=environment,
                )
                self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
