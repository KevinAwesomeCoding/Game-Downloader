import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from support_diagnostics import build_report, format_report, matching_crash_dump_metadata, read_sanitized_log


class SupportDiagnosticsTests(unittest.TestCase):
    def test_report_contains_selected_game_without_install_path(self):
        with tempfile.TemporaryDirectory() as temporary:
            install = Path(temporary) / "Chosen Game"
            install.mkdir()
            report = build_report(
                SimpleNamespace(id="chosen-game", name="Chosen Game"), str(install), None,
                now=datetime(2026, 1, 2, tzinfo=timezone.utc),
            )

        self.assertEqual(report["schema_version"], 1)
        self.assertEqual(report["game"]["name"], "Chosen Game")
        self.assertEqual(report["game"]["install_folder_name"], "Chosen Game")
        self.assertNotIn(temporary, format_report(report))
        self.assertNotIn("app_logs", report)

    def test_opt_in_log_tail_redacts_urls_credentials_profile_paths_and_ips(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "debug.log"
            path.write_text(
                "GET https://example.test/file?token=secret\n"
                "password=hunter2 at C:\\Users\\alice\\AppData\\Local\\x from 192.168.1.7\n",
                encoding="utf-8",
            )
            sanitized = read_sanitized_log(path)

        self.assertNotIn("example.test", sanitized)
        self.assertNotIn("secret", sanitized)
        self.assertNotIn("hunter2", sanitized)
        self.assertNotIn("alice", sanitized)
        self.assertNotIn("192.168.1.7", sanitized)
        self.assertIn("[redacted]", sanitized)

    def test_crash_report_contains_metadata_without_dump_contents(self):
        with tempfile.TemporaryDirectory() as temporary:
            dump = Path(temporary) / "ChosenGame.dmp"
            dump.write_bytes(b"private dump contents")
            unrelated = Path(temporary) / "other.dmp"
            unrelated.write_bytes(b"other")
            with patch("support_diagnostics.sys.platform", "win32"):
                rows = matching_crash_dump_metadata("ChosenGame.exe", crash_dir=temporary)

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["file"], "chosengame.dmp")
        self.assertFalse(rows[0]["contents_included"])
        self.assertNotIn("private dump contents", format_report({"crash_dumps": rows}))


if __name__ == "__main__":
    unittest.main()
