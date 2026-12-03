import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import importlib
import json
import sys
import types

from macos.backend.mortuary_coop import configure_mortuary_role


class MortuaryCoopRoleTests(unittest.TestCase):
    def test_changes_only_coop_role_and_preserves_line_endings(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / 'nested' / 'BepInEx' / 'config' / 'coop.mortuaryassistant.cfg'
            config.parent.mkdir(parents=True)
            original = b'[Other]\r\nRole = unchanged\r\n[Coop]\r\nRole = Host\r\nTransport = Steam\r\n[End]\r\n'
            config.write_bytes(original)
            configure_mortuary_role(directory, 'Client')
            self.assertEqual(config.read_bytes(), original.replace(b'Role = Host', b'Role = Client'))
            configure_mortuary_role(directory, 'Host')
            self.assertEqual(config.read_bytes(), original)


@unittest.skipUnless(__import__('sys').platform == 'win32', 'Windows launch flow')
class MortuaryWindowsLaunchTests(unittest.TestCase):
    def test_join_sets_role_then_launches_game_exe(self):
        from main import Game, MainWindow
        with tempfile.TemporaryDirectory() as directory:
            game = Game({'id': 'the-mortuary-assistant', 'name': 'Mortuary',
                         'launchExecutable': 'The Mortuary Assistant.exe'})
            root = Path(directory) / 'Mortuary'
            config = root / 'BepInEx' / 'config' / 'coop.mortuaryassistant.cfg'
            config.parent.mkdir(parents=True)
            config.write_text('[Coop]\nRole = Host\nTransport = Steam\n')
            exe = root / 'The Mortuary Assistant.exe'
            exe.touch()
            dialog = Mock()
            host, join, cancel = object(), object(), object()
            dialog.addButton.side_effect = [host, join, cancel]
            dialog.clickedButton.return_value = join
            with patch('main.default_game_directory', return_value=directory), \
                 patch('main.load_prefs', return_value={}), \
                 patch('main.find_gdk_helper', return_value=None), \
                 patch('main.QMessageBox', return_value=dialog) as message, \
                 patch('main.subprocess.Popen') as launch:
                message.ButtonRole.AcceptRole = 1
                message.ButtonRole.ActionRole = 2
                message.StandardButton.Cancel = 3
                MainWindow._launch_owned_game(Mock(), game)
            self.assertIn('Role = Client', config.read_text())
            launch.assert_called_once_with([str(exe)], cwd=str(root))


class MortuaryHighballFlowTests(unittest.TestCase):
    def test_join_configures_role_and_sends_highball_launch(self):
        backend = str(Path(__file__).resolve().parents[1] / 'macos' / 'backend')
        fcntl = types.ModuleType('fcntl')
        fcntl.LOCK_EX, fcntl.LOCK_NB, fcntl.flock = 1, 2, lambda *args: None
        with patch.dict(sys.modules, {'fcntl': fcntl}), patch.object(sys, 'path', [backend] + sys.path):
            worker = importlib.import_module('worker')
            with tempfile.TemporaryDirectory() as directory:
                base = Path(directory)
                game = base / 'game'
                config = game / 'BepInEx' / 'config' / 'coop.mortuaryassistant.cfg'
                config.parent.mkdir(parents=True)
                config.write_text('[Coop]\nRole = Host\n')
                (game / 'The Mortuary Assistant.exe').touch()
                state = base / 'fixture'
                state.mkdir()
                (state / 'receipt.json').write_text(json.dumps({
                    'gameID': 'the-mortuary-assistant', 'gameName': 'Mortuary',
                    'installPath': str(game), 'mainHashes': [], 'repairHashes': [],
                    'registration': {'complete': True, 'executable': 'The Mortuary Assistant.exe'}
                }))
                job = base / 'job.json'
                job.write_text(json.dumps({'id': 'fixture', 'game': {'id': 'the-mortuary-assistant'}}))
                highball = Mock()
                highball.launch.return_value = {'logPath': '/tmp/test.log'}
                with patch.object(sys, 'argv', ['worker', 'launch', '--job', str(job), '--bottle', 'Games', '--coop-role', 'Client']), \
                     patch.object(worker, 'Highball', return_value=highball), \
                     patch.object(worker.threading.Thread, 'start'), patch.object(worker, 'emit') as emit:
                    self.assertEqual(worker.main(), 0)
                self.assertIn('Role = Client', config.read_text())
                highball.launch.assert_called_once()
                highball.launch_steam_game.assert_not_called()
                self.assertEqual(emit.call_args.args[0], 'launchRequested')

    def test_missing_or_ambiguous_role_does_not_modify_config(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / 'BepInEx' / 'config' / 'coop.mortuaryassistant.cfg'
            config.parent.mkdir(parents=True)
            original = b'[Coop]\nRole = Host\nRole = Client\n'
            config.write_bytes(original)
            with self.assertRaises(ValueError):
                configure_mortuary_role(directory, 'Host')
            self.assertEqual(config.read_bytes(), original)
            with self.assertRaises(ValueError):
                configure_mortuary_role(directory, 'unexpected')
            self.assertEqual(config.read_bytes(), original)


if __name__ == '__main__':
    unittest.main()
