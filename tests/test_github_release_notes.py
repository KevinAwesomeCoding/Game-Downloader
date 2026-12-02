import unittest

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / ".github/scripts/github_release_notes.py"
SPEC = spec_from_file_location("github_release_notes", SCRIPT)
release_notes = module_from_spec(SPEC)
SPEC.loader.exec_module(release_notes)
release_summary = release_notes.release_summary


class ReleaseNotesTests(unittest.TestCase):
    def test_includes_all_commits_since_latest_supported_release(self):
        previous_releases = [{
            "tag_name": "v1.4-previous",
            "assets": [{"name": "GameInstaller-macOS-arm64.zip"}],
        }]
        comparison = {
            "commits": [
                {"sha": "a" * 40, "commit": {"message": "Add Mac update history\n\nDetails"}},
                {"sha": "b" * 40, "commit": {"message": "Fix archive merge"}},
            ],
        }

        def get_json(url, _token):
            if url.endswith("/releases?per_page=100"):
                return previous_releases
            self.assertIn("/compare/v1.4-previous..." + "c" * 40, url)
            return comparison

        notes = release_summary("owner/repo", "c" * 40, "token", get_json)
        self.assertIn("### Changes since the previous release", notes)
        self.assertIn("Add Mac update history (aaaaaaaa)", notes)
        self.assertIn("Fix archive merge (bbbbbbbb)", notes)
        self.assertNotIn("Details", notes)

    def test_falls_back_to_current_commit_if_compare_fails(self):
        def get_json(url, _token):
            if url.endswith("/releases?per_page=100"):
                return [{"tag_name": "v1.4-previous", "assets": [{"name": "GameInstaller-windows-x64.exe"}]}]
            if "/compare/" in url:
                raise OSError("compare unavailable")
            return {"sha": "d" * 40, "commit": {"message": "Keep update notes useful"}}

        notes = release_summary("owner/repo", "d" * 40, "token", get_json)
        self.assertIn("### What's new", notes)
        self.assertIn("Keep update notes useful (dddddddd)", notes)


if __name__ == "__main__":
    unittest.main()
