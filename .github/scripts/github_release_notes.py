#!/usr/bin/env python3
"""Print a concise commit summary for the next GitHub release."""

import json
import os
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen


API = "https://api.github.com/repos"
SUPPORTED_ASSETS = {
    "GameInstaller-windows-x64.exe",
    "GameInstaller-macOS-arm64.zip",
}


def fetch_json(url, token):
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "GameInstaller-release-notes",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    with urlopen(Request(url, headers=headers), timeout=15) as response:
        return json.load(response)


def _commit_lines(commits):
    result = []
    for commit in commits:
        sha = commit.get("sha")
        message = ((commit.get("commit") or {}).get("message") or "").splitlines()
        if isinstance(sha, str) and message and message[0].strip():
            result.append(f"- {message[0].strip()} ({sha[:8]})")
    return result


def release_summary(repository, head_sha, token, get_json=fetch_json):
    """Summarize commits since the most recent release with a supported app asset."""
    releases_url = f"{API}/{repository}/releases?per_page=100"
    try:
        releases = get_json(releases_url, token)
        previous = next((release for release in releases
                         if not release.get("draft") and not release.get("prerelease")
                         and any(asset.get("name") in SUPPORTED_ASSETS
                                 for asset in release.get("assets", []))), None)
        if previous and previous.get("tag_name"):
            base = quote(previous["tag_name"], safe="")
            head = quote(head_sha, safe="")
            comparison = get_json(f"{API}/{repository}/compare/{base}...{head}", token)
            lines = _commit_lines(comparison.get("commits", []))
            if lines:
                return "### Changes since the previous release\n\n" + "\n".join(lines)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, TypeError, KeyError):
        pass

    # Keep release notes useful even if the compare endpoint is temporarily unavailable.
    try:
        commit = get_json(f"{API}/{repository}/commits/{quote(head_sha, safe='')}", token)
        lines = _commit_lines([commit])
        if lines:
            return "### What's new\n\n" + "\n".join(lines)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, TypeError, KeyError):
        pass
    return f"### What's new\n\n- See the [changes in this commit](https://github.com/{repository}/commit/{head_sha})."


def main():
    repository = os.environ["GITHUB_REPOSITORY"]
    head_sha = os.environ["COMMIT"]
    token = os.environ.get("GITHUB_TOKEN", "")
    print(release_summary(repository, head_sha, token))


if __name__ == "__main__":
    main()
