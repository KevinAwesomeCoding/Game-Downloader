"""Conservative identification and migration of existing Among Us installs."""
import json
import os
import re
from pathlib import Path


NORMAL_MARKER = ".game-installer-among-us.json"


def known_normal_version(folder):
    folder = Path(folder)
    try:
        data = json.loads((folder / NORMAL_MARKER).read_text(encoding="utf-8"))
        if data.get("edition") == "normal" and isinstance(data.get("version"), str) and re.fullmatch(r"[A-Za-z0-9._-]+", data["version"]):
            return data["version"]
    except (OSError, ValueError, AttributeError):
        pass
    name = folder.name
    if name.startswith("Among Us (Normal ") and name.endswith(")"):
        version = name[len("Among Us (Normal "):-1]
        return version if re.fullmatch(r"[A-Za-z0-9._-]+", version) else None
    return None


def is_known_modded(folder):
    """Recognize the app's recorded modded install or a Town of Us plugin."""
    folder = Path(folder)
    if folder.is_symlink() or not folder.is_dir() or known_normal_version(folder):
        return False
    try:
        marker = json.loads((folder / ".game-installer-receipt.json").read_text(encoding="utf-8"))
        if marker.get("gameID") == "among-us":
            return True
    except (OSError, ValueError, AttributeError):
        pass
    bepinex = folder / "BepInEx"
    plugins = bepinex / "plugins"
    if bepinex.is_symlink() or plugins.is_symlink() or not plugins.is_dir():
        return False
    for root, dirs, files in os.walk(plugins, followlinks=False):
        if len(Path(root).relative_to(plugins).parts) >= 3:
            dirs[:] = []
        for name in dirs + files:
            normalized = "".join(c for c in name.lower() if c.isalnum())
            if "townofus" in normalized or "toumira" in normalized:
                return True
    return False


def migrate_modded_folder(base):
    """Move only a positively identified old folder, never replacing a target."""
    base = Path(base)
    source = base / "Among Us"
    destination = base / "Modded Among Us"
    if not is_known_modded(source):
        return "unidentified"
    if os.path.lexists(destination):
        return "destination_exists"
    # On Windows, os.rename refuses an existing destination. Other platforms
    # require their own no-replace move implementation.
    if os.name != "nt":
        return "unsupported"
    try:
        os.rename(source, destination)
    except OSError:
        return "move_failed"
    return "moved"


def migrate_legacy_normal_folder(base):
    """Move a single legacy normal version into the standard folder."""
    base = Path(base)
    destination = base / "Among Us"
    if os.path.lexists(destination):
        return "destination_exists"
    try:
        candidates = [p for p in base.iterdir() if p.name.startswith("Among Us (Normal ")
                      and p.name.endswith(")") and not p.is_symlink() and p.is_dir()
                      and known_normal_version(p)]
    except OSError:
        return "unavailable"
    if len(candidates) != 1:
        return "ambiguous"
    source = candidates[0]
    version = known_normal_version(source)
    if os.name != "nt":
        return "unsupported"
    try:
        os.rename(source, destination)
        marker = destination / NORMAL_MARKER
        if not marker.exists():
            with marker.open("x", encoding="utf-8") as stream:
                json.dump({"edition": "normal", "version": version}, stream)
        return "moved"
    except OSError:
        if destination.is_dir() and not source.exists():
            try:
                os.rename(destination, source)
            except OSError:
                pass
        return "move_failed"
