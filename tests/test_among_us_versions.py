import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import requests

from among_us_versions import load_versions, refresh_versions


class VersionTests(unittest.TestCase):
    def test_fallback_and_unverified_latest_when_offline(self):
        data = load_versions('among_us_versions.json')
        def offline(*args, **kwargs):
            raise requests.ConnectionError('offline')
        versions, latest, verified, partial = refresh_versions(data, get=offline)
        self.assertEqual(len(versions), len(data['versions']))
        self.assertEqual(latest, data['last_known_latest'])
        self.assertFalse(verified)
        self.assertTrue(partial)

    def test_rejects_unexpected_asset_url(self):
        data = {'repositories': ['example/repo'], 'latest_version_url': 'latest', 'last_known_latest': '1', 'versions': []}
        def get(url, **kwargs):
            result = Mock()
            if url == 'latest':
                result.text = '1'
            else:
                result.json.return_value = [{'tag_name': '1', 'assets': [{'name': 'app.zip', 'browser_download_url': 'https://evil.test/app.zip'}]}]
            return result
        self.assertEqual(refresh_versions(data, get=get)[0], [])


@unittest.skipUnless(os.name == 'nt', 'Windows UI')
class DialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_editions_use_distinct_folders_and_queue_selected_version(self):
        from main import Game, InstallDialog, separate_among_us_games
        catalog = json.loads(Path('games.json').read_text(encoding='utf-8'))
        normal_game, modded_game = separate_among_us_games([Game(next(x for x in catalog if x['id'] == 'among-us'))])
        manager = Mock(cards=[])
        with tempfile.TemporaryDirectory() as folder, patch('main.load_prefs', return_value={'defender_exclusion_default': False}), patch('main.save_prefs'), patch.object(InstallDialog, '_build_system_check'), patch('main.QThreadPool.globalInstance'):
            dialog = InstallDialog(normal_game, manager=manager)
            dialog.dest_edit.setText(folder)
            normal = dialog._target_path()
            self.assertEqual(Path(normal).name, 'Among Us')
            self.assertEqual(dialog.game.version, '19.1s')
            modded_dialog = InstallDialog(modded_game, manager=manager)
            modded_dialog.dest_edit.setText(folder)
            self.assertEqual(Path(modded_dialog._target_path()).name, 'Modded Among Us')
            dialog._start_install()
            queued, target = manager.enqueue.call_args.args[:2]
            self.assertEqual(target, normal)
            self.assertEqual(queued.version, '19.1s')

    def test_custom_non_tou_catalog_entry_is_not_rewritten(self):
        from main import Game, separate_among_us_games
        custom = Game({'id': 'among-us', 'name': 'My Among Us', 'version': 'custom'})
        self.assertEqual([(g.id, g.name) for g in separate_among_us_games([custom])], [('among-us', 'My Among Us')])

    def test_migration_moves_only_identified_modded_folder_without_overwrite(self):
        from among_us_layout import migrate_modded_folder
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'Among Us'
            plugins = source / 'BepInEx' / 'plugins'
            plugins.mkdir(parents=True)
            (plugins / 'TownOfUs.dll').write_bytes(b'fixture')
            self.assertEqual(migrate_modded_folder(folder), 'moved')
            self.assertTrue((Path(folder) / 'Modded Among Us' / 'BepInEx' / 'plugins' / 'TownOfUs.dll').is_file())
            source.mkdir()
            (source / 'unknown.txt').write_text('keep')
            self.assertEqual(migrate_modded_folder(folder), 'unidentified')
            self.assertEqual((source / 'unknown.txt').read_text(), 'keep')

    def test_migration_keeps_existing_destination_and_owned_game_remains_visible(self):
        from among_us_layout import migrate_modded_folder
        from main import Game, old_modded_among_us
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'Among Us'
            plugins = source / 'BepInEx' / 'plugins'
            plugins.mkdir(parents=True)
            (plugins / 'TownOfUs.dll').write_bytes(b'original')
            game = Game({'id': 'among-us', 'name': 'Modded Among Us'})
            self.assertEqual(old_modded_among_us(folder, game)[0].safe_folder_name, 'Among Us')
            target = Path(folder) / 'Modded Among Us'
            target.mkdir()
            (target / 'keep.txt').write_text('keep')
            self.assertEqual(migrate_modded_folder(folder), 'destination_exists')
            self.assertEqual((plugins / 'TownOfUs.dll').read_bytes(), b'original')
            self.assertEqual((target / 'keep.txt').read_text(), 'keep')

    def test_single_legacy_normal_folder_moves_and_records_version(self):
        from among_us_layout import migrate_legacy_normal_folder, known_normal_version
        with tempfile.TemporaryDirectory() as folder:
            old = Path(folder) / 'Among Us (Normal 19I)'
            old.mkdir()
            (old / 'game.exe').write_bytes(b'fixture')
            self.assertEqual(migrate_legacy_normal_folder(folder), 'moved')
            self.assertEqual(known_normal_version(Path(folder) / 'Among Us'), '19I')
            self.assertTrue((Path(folder) / 'Among Us' / 'game.exe').is_file())


if __name__ == '__main__':
    unittest.main()
