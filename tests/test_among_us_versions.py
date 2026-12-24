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
        from main import Game, InstallDialog
        catalog = json.loads(Path('games.json').read_text(encoding='utf-8'))
        game = Game(next(x for x in catalog if x['id'] == 'among-us'))
        manager = Mock(cards=[])
        with tempfile.TemporaryDirectory() as folder, patch('main.load_prefs', return_value={'defender_exclusion_default': False}), patch('main.save_prefs'), patch.object(InstallDialog, '_build_system_check'), patch('main.QThreadPool.globalInstance'):
            dialog = InstallDialog(game, manager=manager)
            dialog.dest_edit.setText(folder)
            normal = dialog._target_path()
            self.assertIn('Normal', normal)
            self.assertEqual(dialog.game.version, '19.1s')
            dialog.au_edition.setCurrentIndex(1)
            self.assertEqual(dialog.game.id, 'among-us')
            self.assertNotEqual(normal, dialog._target_path())
            dialog.au_edition.setCurrentIndex(0)
            dialog._start_install()
            queued, target = manager.enqueue.call_args.args[:2]
            self.assertEqual(target, normal)
            self.assertEqual(queued.version, '19.1s')


if __name__ == '__main__':
    unittest.main()
