"""Choose the co-op role without running the interactive Windows batch file."""
import os
from pathlib import Path
import re
import tempfile


def configure_mortuary_role(root, role):
    if role not in ("Host", "Client"):
        raise ValueError("Choose Host or Join before starting co-op.")
    root = Path(root).resolve(strict=True)
    matches = [p for p in root.rglob("coop.mortuaryassistant.cfg")
               if p.parent.name.casefold() == "config"
               and p.parent.parent.name.casefold() == "bepinex"
               and p.is_file() and not p.is_symlink()
               and p.resolve().is_relative_to(root)]
    if len(matches) != 1:
        raise ValueError("Could not find exactly one Mortuary Coop configuration in the game folder.")
    path = matches[0]
    data = path.read_bytes()
    # Restrict the change to the Role key in the [Coop] section.
    section = re.search(rb"(?im)^\[Coop\][^\r\n]*(?:\r?\n|$)(.*?)(?=^\[|\Z)", data, re.DOTALL)
    if not section:
        raise ValueError("The Mortuary Coop configuration has no [Coop] section.")
    body = section.group(1)
    updated, count = re.subn(rb"(?im)^(Role[ \t]*=[ \t]*)[^\r\n]*", lambda m: m.group(1) + role.encode("ascii"), body)
    if count != 1:
        raise ValueError("The Mortuary Coop role setting is missing or ambiguous.")
    result = data[:section.start(1)] + updated + data[section.end(1):]
    fd, name = tempfile.mkstemp(prefix=".mortuary-role-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(result)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)
