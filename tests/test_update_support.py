import hashlib
import os
import tempfile
import unittest

from update_support import (
    UpdateNoticeState,
    compatible_release,
    download_verified_file,
    schedule_background_check,
    select_update_release,
    windows_update_script,
)
from search_support import matches_game_search


class Response:
    def __init__(self, data, status=200):
        self.data = data
        self.status = status
        self.headers = {"Content-Length": str(len(data))}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def raise_for_status(self):
        if self.status >= 400:
            raise RuntimeError(f"HTTP {self.status}")

    def iter_content(self, chunk_size):
        for start in range(0, len(self.data), chunk_size):
            yield self.data[start:start + chunk_size]


class UpdateFlowTests(unittest.TestCase):
    def setUp(self):
        self.payload = b"verified Windows x64 release payload"
        self.release = {
            "tag_name": "v1.4-20261027-22",
            "html_url": "https://github.com/example/project/releases/tag/v1.4-20261027-22",
            "body": "Release notes",
            "assets": [{
                "name": "GameInstaller-windows-x64.exe",
                "browser_download_url": "https://example.invalid/GameInstaller-windows-x64.exe",
                "digest": "sha256:" + hashlib.sha256(self.payload).hexdigest(),
            }],
        }

    def test_stable_update_channel_skips_prereleases(self):
        prerelease = dict(self.release, tag_name="v1.4-20261027-23", prerelease=True)
        stable = dict(self.release, tag_name="v1.4-20261027-21", prerelease=False)
        self.assertIs(select_update_release([prerelease, stable]), stable)
        self.assertIsNone(select_update_release([prerelease]))

    def test_test_update_channel_can_select_prereleases(self):
        stable = dict(self.release, tag_name="v1.4-20261027-21", prerelease=False)
        older_prerelease = dict(self.release, tag_name="v1.4-20261027-22", prerelease=True)
        newer_prerelease = dict(self.release, tag_name="v1.4-20261027-23", prerelease=True)
        self.assertIs(select_update_release(
            [stable, older_prerelease, newer_prerelease], allow_prerelease=True
        ), newer_prerelease)

    def test_platform_specific_version_prevents_unrelated_update(self):
        platform = dict(self.release)
        platform['tag_name'] = 'v1.4-20261027-22'
        manifest = dict(self.release, tag_name='v1.4-20261027-23', platforms={'windows': platform})
        self.assertIsNone(compatible_release(manifest, 'v1.4-20261027-22', 'Windows', 'AMD64'))
        self.assertEqual(compatible_release(manifest, 'v1.4-20261027-21', 'Windows', 'AMD64').tag, platform['tag_name'])
        self.assertIsNone(compatible_release(dict(manifest, platforms={}), 'v1.4-20261027-21', 'Windows', 'AMD64'))

    def test_no_update_or_incompatible_target(self):
        self.assertIsNone(compatible_release(self.release, "v1.4-20261027-22", "Windows", "AMD64"))
        self.assertIsNotNone(compatible_release(self.release, "v1.4-20261026-21", "Windows", "AMD64"))
        self.assertIsNone(compatible_release(self.release, "v1.3", "Darwin", "arm64"))
        self.assertIsNone(compatible_release(self.release, "v1.3", "Windows", "ARM64"))

    def test_newer_compatible_update_found(self):
        update = compatible_release(self.release, "v1.3", "Windows", "AMD64")
        self.assertIsNotNone(update)
        self.assertEqual(update.tag, "v1.4-20261027-22")
        self.assertEqual(update.notes, "Release notes")
        self.assertEqual(update.sha256, self.release["assets"][0]["digest"].removeprefix("sha256:"))
        self.assertTrue(update.self_updatable)
        self.assertEqual(update.build_date, 'October 27, 2026 (UTC)')

    def test_build_date_unknown_for_unexpected_or_invalid_tags(self):
        from update_support import UpdateRelease
        for tag in ('v1.4', 'v1.4-20261399-22', 'v1.4-20261027-beta'):
            self.assertIsNone(UpdateRelease(tag, '', '', None, None).build_date)

    def test_change_summary_and_prepared_time_from_release(self):
        self.release.update(commit_title='Fix startup', commit_sha='1234567890abcdef',
                            created_at='2026-11-14T15:30:00+00:00')
        update = compatible_release(self.release, 'v1.3', 'Windows', 'AMD64')
        self.assertEqual(update.display_changes, 'Latest release commit: Fix startup (12345678)')
        self.assertIsNotNone(update.build_time)
        self.release['created_at'] = 'bad date'
        self.assertIsNone(compatible_release(self.release, 'v1.3', 'Windows', 'AMD64').build_time)

    def test_legacy_release_does_not_show_generic_download_instructions(self):
        update = compatible_release(self.release, 'v1.3', 'Windows', 'AMD64')
        self.assertIn('unavailable', update.display_changes)

    def test_skipped_releases_show_all_commits_since_installed_tag(self):
        self.release.update(commit_title='Newest', commit_sha='cccccccc',
                            commit_history=[{'sha': 'cccccccc', 'title': 'Newest'},
                                            {'sha': 'bbbbbbbb', 'title': 'Earlier'},
                                            {'sha': 'aaaaaaaa', 'title': 'Installed'}],
                            tag_commits={'v1.3': 'aaaaaaaa'})
        update = compatible_release(self.release, 'v1.3', 'Windows', 'AMD64')
        changes = update.changes_for('v1.3')
        self.assertIn('Newest (cccccccc)', changes)
        self.assertIn('Earlier (bbbbbbbb)', changes)
        self.assertNotIn('Installed (aaaaaaaa)', changes)
        self.assertIn('unavailable', update.changes_for('v1.2'))

    def test_public_release_manifest(self):
        digest = hashlib.sha256(self.payload).hexdigest()
        release = {
            "tag_name": "v1.5-20261030-1",
            "html_url": "https://github.com/example/app/releases/tag/v1.5-20261030-1",
            "body": "GitHub release notes",
            "assets": [{
                "name": "GameInstaller-windows-x64.exe",
                "browser_download_url": "https://github.com/example/app/releases/download/v1.5-20261030-1/GameInstaller-windows-x64.exe",
                "digest": "sha256:" + digest,
            }],
        }
        update = compatible_release(release, "v1.4", "Windows", "AMD64")
        self.assertEqual(update.sha256, digest)
        self.assertTrue(update.self_updatable)
        self.assertEqual(update.notes, "GitHub release notes")

    def test_missing_asset_checksum_or_source_build_use_manual_release_page(self):
        no_digest = dict(self.release, assets=[dict(self.release["assets"][0], digest=None)])
        update = compatible_release(no_digest, "v1.3", "Windows", "AMD64")
        self.assertFalse(update.self_updatable)
        self.assertIn("checksum", update.manual_reason)
        source_run = compatible_release(self.release, "v1.3", "Windows", "AMD64", packaged=False)
        self.assertFalse(source_run.self_updatable)
        no_asset = dict(self.release, assets=[])
        manual = compatible_release(no_asset, "v1.3", "Windows", "AMD64")
        self.assertFalse(manual.self_updatable)
        self.assertTrue(manual.release_url)

    def test_previous_windows_asset_name_remains_compatible(self):
        legacy = dict(self.release, assets=[dict(
            self.release["assets"][0], name="GameInstaller.exe"
        )])
        update = compatible_release(legacy, "v1.3", "Windows", "AMD64")
        self.assertTrue(update.self_updatable)

    def test_update_notice_later_preserves_indicator_and_reopens(self):
        update = compatible_release(self.release, "v1.3", "Windows", "AMD64")
        state = UpdateNoticeState()
        self.assertFalse(state.indicator_visible)
        state.offer(update)
        self.assertTrue(state.indicator_visible)
        self.assertIs(state.open_details(), update)
        state.later()
        self.assertFalse(state.details_open)
        self.assertTrue(state.indicator_visible)
        self.assertIs(state.open_details(), update)
        self.assertTrue(state.details_open)

    def test_background_check_is_scheduled_off_the_call_stack(self):
        queued = []
        called = []
        schedule_background_check(lambda delay, callback: queued.append((delay, callback)),
                                  lambda: called.append(True))
        self.assertEqual(called, [])
        self.assertEqual(queued[0][0], 15_000)
        queued[0][1]()
        self.assertEqual(called, [True])

    def test_verified_download_succeeds_and_bad_checksum_deletes_partial(self):
        with tempfile.TemporaryDirectory() as folder:
            good = os.path.join(folder, "good.exe")
            get = lambda *args, **kwargs: Response(self.payload)
            download_verified_file("https://example.invalid/file", good,
                                  hashlib.sha256(self.payload).hexdigest(), get=get)
            with open(good, "rb") as fh:
                self.assertEqual(fh.read(), self.payload)

            bad = os.path.join(folder, "bad.exe")
            with self.assertRaisesRegex(ValueError, "checksum"):
                download_verified_file("https://example.invalid/file", bad, "0" * 64, get=get)
            self.assertFalse(os.path.exists(bad))

    def test_windows_apply_script_waits_for_app_then_retries_swap(self):
        script = windows_update_script(
            r"C:\Temp\new.exe", r"C:\Apps\GameInstaller.exe", 4242,
            r"C:\Users\User\AppData\Roaming\GameInstaller\update-status.txt",
            r"C:\Users\User\AppData\Roaming\GameInstaller\updater_debug.log",
        )
        self.assertIn("$updaterPid = 4242", script)
        self.assertIn("Get-Process -Id $updaterPid", script)
        self.assertIn("Get-CimInstance Win32_Process", script)
        self.assertIn("ExecutablePath", script)
        self.assertIn("AddSeconds(120)", script)
        self.assertIn("Copy-Item -LiteralPath $package -Destination $stage -Force", script)
        self.assertIn("[System.IO.File]::Replace($stage, $target, $backup, $true)", script)
        self.assertIn("The staged update copy failed SHA-256 verification.", script)
        self.assertIn("The installed launcher failed SHA-256 verification.", script)
        self.assertIn("function Get-FileSha256([string]$path)", script)
        self.assertNotIn("Get-FileHash -LiteralPath", script)
        self.assertIn("could not append updater log", script)
        self.assertIn("Restored the previous launcher after the failed update.", script)
        self.assertLess(
            script.index("Start-Process -FilePath $target"),
            script.index("if (Test-Path -LiteralPath $backup) { Remove-Item -LiteralPath $backup -Force -ErrorAction Stop }")
        )
        self.assertIn("Start-Process -FilePath $target", script)
        self.assertIn("Set-Content -LiteralPath $statusFile -Value 'installed'", script)
        self.assertIn("Set-Content -LiteralPath $statusFile -Value 'failed'", script)
        self.assertIn('Update helper started. pid=$updaterPid target=`"$target`"', script)
        self.assertIn('Update failed during $phase`:', script)
        self.assertIn('Updated launcher installed and restart command issued.', script)
        self.assertIn("C:\\Users\\User\\AppData\\Roaming\\GameInstaller\\updater_debug.log", script)

    def test_windows_apply_script_defaults_failure_log_beside_status(self):
        script = windows_update_script(
            r"C:\Temp\new.exe", r"C:\Apps\GameInstaller.exe", 4242,
            r"C:\Users\User\AppData\Roaming\GameInstaller\update-status.txt",
        )
        self.assertIn("'C:\\Users\\User\\AppData\\Roaming\\GameInstaller\\update-status.txt.log'", script)


class LibrarySearchTests(unittest.TestCase):
    def test_search_matches_name_and_description_case_insensitively(self):
        self.assertTrue(matches_game_search("Café Racer", "Arcade racing", "CAFE"))
        self.assertTrue(matches_game_search("Example", "Online co-op adventure", "co-op online"))
        self.assertFalse(matches_game_search("Example", "Online co-op adventure", "co-op missing"))

    def test_search_trims_whitespace_and_empty_query_shows_everything(self):
        self.assertTrue(matches_game_search("Example", "Description", "  "))
        self.assertTrue(matches_game_search("Café", "Racing", "  cafe  "))


if __name__ == "__main__":
    unittest.main()
