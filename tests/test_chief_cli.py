"""Tests for the chief.py CLI foundation (#427). Subprocess-level, no network."""

import ast
import importlib.util
import pathlib
import subprocess
import sys

root = pathlib.Path(__file__).resolve().parent.parent
chief_py = root / ".github/scripts/chief.py"

fails = 0


def check(name, a, e):
    global fails
    if a == e:
        print("ok  ", name)
    else:
        print("FAIL", name, a, e)
        fails += 1


def run_cli(args, cwd):
    return subprocess.run(
        [sys.executable, str(chief_py), *args],
        capture_output=True,
        text=True,
        cwd=cwd,
    )


# Every registry entry points at a real module defining the named function.
# Checked statically (no import) so a module's runtime needs never break this test.
spec = importlib.util.spec_from_file_location(
    "chief_registry", root / ".github/scripts/chief/__init__.py"
)
reg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reg)
for name, target in reg.REGISTRY.items():
    module, func = target.rsplit(":", 1)
    path = root / ".github/scripts" / (module.replace(".", "/") + ".py")
    tree = ast.parse(path.read_text()) if path.exists() else None
    defined = tree is not None and any(
        isinstance(n, ast.FunctionDef) and n.name == func for n in tree.body
    )
    check(f"registry entry resolves: {name}", defined, True)

# Dispatch works from a different working directory (the sys.path guarantee).
r = run_cli(["--help"], cwd="/tmp")
check("--help from another cwd exits 0", r.returncode, 0)
check("--help lists the subcommands", "measure" in r.stdout, True)

r = run_cli([], cwd="/tmp")
check("no arguments exits 1 and prints usage", (r.returncode, "subcommands" in r.stdout), (1, True))

r = run_cli(["nosuch"], cwd="/")
check("unknown subcommand exits 2", r.returncode, 2)
check("unknown subcommand names the subcommands", "measure" in r.stderr, True)

if fails:
    sys.exit(1)
print("all chief CLI tests passed")
