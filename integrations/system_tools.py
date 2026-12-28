"""Cheap local probes and argv construction. No installation or provider calls."""
import os
import shutil
import sys
from pathlib import Path

def executable(name, *, path=None, system=None):
    system = system or sys.platform
    search = path if path is not None else os.environ.get("PATH", os.defpath)
    extra = []
    if system == "darwin":
        extra = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin",
                 str(Path.home() / ".local/bin")]
        bundle = {"soffice": "LibreOffice.app/Contents/MacOS/soffice",
                  "chrome": "Google Chrome.app/Contents/MacOS/Google Chrome"}.get(name)
        if bundle:
            extra.extend(str((base / bundle).parent) for base in (Path("/Applications"), Path.home() / "Applications"))
            if name == "chrome":
                name = "Google Chrome"
    elif system == "win32":
        extra = [str(Path(os.environ["APPDATA"]) / "npm")] if os.environ.get("APPDATA") else []
        for var in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            if base := os.environ.get(var):
                extra.extend(str(Path(base) / folder) for folder in
                             ("LibreOffice/program", "Google/Chrome/Application", "nodejs"))
        if name == "explorer" and os.environ.get("SystemRoot"):
            extra.append(os.environ["SystemRoot"])
        if name == "codex":
            name = "codex.exe"
    search = os.pathsep.join([p for p in search.split(os.pathsep) if os.path.isabs(p)] + extra)
    command = shutil.which(name, path=search) if search else None
    if command and system == "win32" and Path(command).suffix.lower() in (".cmd", ".bat") and name not in ("codex.cmd", "npm"):
        return None
    return command


def codex_prefix(path=None, system=None):
    """Never invoke cmd.exe with generated arguments, even for an npm shim."""
    system = system or sys.platform
    binary = executable("codex", path=path, system=system)
    if binary:
        return [binary]
    if system == "win32":
        shim = executable("codex.cmd", path=path, system=system)
        node = executable("node.exe", path=path, system=system)
        if shim and node:
            script = Path(shim).parent / "node_modules/@openai/codex/bin/codex.js"
            if script.is_file():
                return [node, str(script)]
    return []

