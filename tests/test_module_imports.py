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


def shipped_files():
    """The winsteam package and the top-level winsteam_ modules."""
    return sorted([*ROOT.glob("winsteam/**/*.py"), *ROOT.glob("winsteam_*.py")])


def python_files():
    """The shipped modules and the tests."""
    return shipped_files() + sorted(ROOT.glob("tests/*.py"))


def is_main_guard(node):
    """Whether a top-level statement is if __name__ == "__main__":."""
    test = getattr(node, "test", None)
    return (isinstance(node, ast.If) and isinstance(test, ast.Compare)
            and isinstance(test.left, ast.Name) and test.left.id == "__name__"
            and len(test.comparators) == 1
            and isinstance(test.comparators[0], ast.Constant)
            and test.comparators[0].value == "__main__")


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

    def test_atomic_write_is_imported_only_from_its_own_module(self):
        """The archive clients write through winsteam.atomicfile, as every
        other writer does; no module passes the function on."""
        found = []
        for path in python_files():
            for node in ast.walk(ast.parse(path.read_text())):
                if (isinstance(node, ast.ImportFrom)
                        and any(a.name == "atomic_write" for a in node.names)):
                    found.append((path.relative_to(ROOT).as_posix(), node.module))
        self.assertTrue(found)
        self.assertEqual(
            [(path, module) for path, module in found
             if module != "winsteam.atomicfile"],
            [],
        )



class SingleDefinitionTests(unittest.TestCase):
    def test_a_main_guard_is_the_last_statement_of_its_module(self):
        """Code below the guard is not defined when the module runs as a
        script, so a guard in the middle runs against half a module."""
        guarded = 0
        for path in shipped_files():
            body = ast.parse(path.read_text()).body
            guards = [index for index, node in enumerate(body)
                      if is_main_guard(node)]
            if guards:
                guarded += 1
                with self.subTest(module=path.relative_to(ROOT).as_posix()):
                    self.assertEqual(guards, [len(body) - 1])
        self.assertGreater(guarded, 1)

    def test_the_patched_proton_marker_is_compiled_in_one_module(self):
        """The Python half reads winsteam_compat.PROTON_MARKER; the shell
        scripts and the patch's own test keep their copies."""
        holders = [path.relative_to(ROOT).as_posix() for path in shipped_files()
                   if "bypassing (the )?builtin steam" in path.read_text()]
        self.assertEqual(holders, ["winsteam_compat.py"])


if __name__ == "__main__":
    unittest.main()
