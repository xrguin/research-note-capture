"""Offline release checks for the installed runtime and its window."""
import ast
from pathlib import Path
import sys

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
import lifecycle_install as install
import cleanup_assets as assets
import setup_release as release

def require(valid, message):
    if not valid:
        raise SystemExit("Release lint failed. " + message)

def imports(path):
    """The top names that one file imports, anywhere in it."""
    for node in ast.walk(ast.parse(path.read_bytes())):
        if isinstance(node, ast.Import):
            yield from (name.name.split(".")[0] for name in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module.split(".")[0]

def lint():
    # Compile each Python file without leaving bytecode in the verified checkout.
    for path in [*BASE.glob("*.py"), *(BASE/"labpilot").glob("*.py")]:
        compile(path.read_bytes(), path.name, "exec")
    require(all((BASE/name).is_file() for name in install.FILES), "Incomplete runtime.")
    require(not any((BASE/name).exists() for name in install.REMOVED_IN_24), "The page of version 23 is still here.")
    require({v for v in install.PREVIOUS.values()} <= {v[:7] for v in assets.KNOWN}, "Missing historical revision.")
    # An installation holds only the listed files, so every local import must be listed.
    for name in install.FILES:
        if name.endswith(".py"):
            missing = {module + ".py" for module in imports(BASE/name)
                       if (BASE/(module + ".py")).is_file()} - set(install.FILES)
            require(not missing, name + " imports a file that is not installed: " + ", ".join(sorted(missing)))
    # The window runs alone, possibly with another Python.
    window = [name for name in install.FILES if name.startswith("window")]
    for path in (BASE/name for name in window):
        foreign = set(imports(path)) - set(sys.stdlib_module_names) - {name[:-3] for name in window}
        require(not foreign, path.name + " must use only the standard library: " + ", ".join(sorted(foreign)))
    window = (BASE/"window.py").read_text(encoding="utf-8")
    require("setupProbe" in window and "'ready'" in window, "The window does not acknowledge Setup.")
    guide = (BASE/"SOURCE_SETUP.md").read_text(encoding="utf-8")
    for label in ("setup_release.py", "PM-READY", "PM-RETAINED", "PM-WINDOW", "Project Monitor 24"):
        require(label in guide, "Missing setup instruction " + label)
    # Narrow guardrails complement the dynamic failure-injection tests.
    tree = ast.parse((BASE/"setup_release.py").read_bytes())
    forbidden = {"rmtree", "kill", "killpg", "system", "terminate", "uninstall"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            require(getattr(node.func, "attr", "") not in forbidden, "Unsafe operation in setup driver.")
    require(release.READY_TIMEOUT > 0, "No window verification.")
    print("PASS desktop release lint")

if __name__ == "__main__":
    lint()
