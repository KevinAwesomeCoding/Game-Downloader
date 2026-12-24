"""Version metadata for the independently maintained AU Launcher archives."""
import json
import re
from pathlib import Path
from urllib.parse import quote

import requests


def load_versions(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return data


def refresh_versions(data, get=requests.get):
    """Return verified release metadata; retain the bundled list on failures."""
    versions = []
    failures = []
    for repo in data["repositories"]:
        try:
            response = get(f"https://api.github.com/repos/{repo}/releases?per_page=100", timeout=10)
            response.raise_for_status()
            for release in response.json():
                tag = release.get("tag_name", "")
                if release.get("draft") or release.get("prerelease") or not re.fullmatch(r"[A-Za-z0-9._-]+", tag):
                    continue
                expected = f"https://github.com/{repo}/releases/download/{quote(tag, safe='')}/app.zip"
                for asset in release.get("assets", []):
                    if asset.get("name") == "app.zip" and asset.get("browser_download_url") == expected:
                        versions.append({"version": tag, "url": expected, "size": asset.get("size", 0)})
        except (requests.RequestException, ValueError, TypeError, KeyError):
            failures.append(repo)
    for item in data["versions"]:
        if any(f"github.com/{repo}/" in item["url"] for repo in failures):
            versions.append(item)
    try:
        response = get(data["latest_version_url"], timeout=10)
        response.raise_for_status()
        latest = response.text.strip()
        verified_latest = True
    except requests.RequestException:
        latest, verified_latest = data["last_known_latest"], False
    return versions, latest, verified_latest, bool(failures)
