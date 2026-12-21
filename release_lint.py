"""Offline release checks for the website's single desktop entry point."""
import ast
from pathlib import Path
import subprocess
import sys

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
import lifecycle_install as install
import cleanup_assets as assets
import setup_release as release

def require(valid, message):
    if not valid:
        raise SystemExit("Release lint failed. " + message)

def lint():
    # Compile each Python file without leaving bytecode in the verified checkout.
    for path in [*BASE.glob("*.py"), *(BASE/"labpilot").glob("*.py")]:
        compile(path.read_bytes(), path.name, "exec")
    require(all((BASE/name).is_file() for name in install.FILES), "Incomplete runtime.")
    require({v for v in install.PREVIOUS.values()} <= {v[:7] for v in assets.KNOWN}, "Missing historical revision.")
    page = (BASE/"index.html").read_text(encoding="utf-8")
    require("Local controls · 20.1" in page and 'id="add"' in page and "Add Project" in page,
            "Missing version or project control.")
    guide = (BASE/"SOURCE_SETUP.md").read_text(encoding="utf-8")
    for label in ("setup_release.py", "PM-READY", "PM-RETAINED", "Local controls · 20.1"):
        require(label in guide, "Missing setup instruction " + label)
    script = (BASE/"app.js").read_text(encoding="utf-8")
    for action in ("pagehide", "attach_document", "detach_document", "setupProbe", "action:'ready'"):
        require(action in script, "Missing local session signal " + action)
    # Narrow guardrails complement the dynamic failure-injection tests.
    tree = ast.parse((BASE/"setup_release.py").read_bytes())
    forbidden = {"rmtree", "kill", "killpg", "system", "terminate", "uninstall"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            require(getattr(node.func, "attr", "") not in forbidden, "Unsafe operation in setup driver.")
    require(release.READY_TIMEOUT > 0, "No window verification.")
    subprocess.run(["node", "--check", str(BASE/"app.js")], check=True)
    print("PASS desktop release lint")

if __name__ == "__main__":
    lint()
