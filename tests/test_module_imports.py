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
    "winsteam/vulkan_layers.py",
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


def python_files():
    """The winsteam package, the top-level winsteam_ modules and the tests."""
    return sorted([*ROOT.glob("winsteam/**/*.py"), *ROOT.glob("winsteam_*.py"),
                   *ROOT.glob("tests/*.py")])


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

    def test_the_display_module_loads_no_environment_validator(self):
        """winsteam_hdr runs on every start and needs only the layer probe,
        not the environment validator and its catalogues."""
        result = subprocess.run(
            [sys.executable, "-B", "-c",
             "import sys, winsteam.display; "
             "print('winsteam.game_env.validation' in sys.modules)"],
            cwd=ROOT, capture_output=True, text=True, timeout=60,
            env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "False")


class SharedRecordImportTests(unittest.TestCase):
    def test_the_issue_record_is_imported_only_from_severity(self):
        """Renderer configs and dxwrapper INI files report through one
        ConfigIssue, defined in winsteam.severity; no module passes it on."""
        found = []
        for path in python_files():
            for node in ast.walk(ast.parse(path.read_text())):
                if (isinstance(node, ast.ImportFrom)
                        and any(a.name == "ConfigIssue" for a in node.names)):
                    found.append((path.relative_to(ROOT).as_posix(), node.module))
        self.assertTrue(found)
        self.assertEqual(
            [(path, module) for path, module in found
             if module != "winsteam.severity"],
            [],
        )


if __name__ == "__main__":
    unittest.main()
