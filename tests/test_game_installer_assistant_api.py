import tempfile
import unittest

from remote_support.game_installer_api import GameInstallerActionError, GameInstallerAssistantApi


class Game:
    def __init__(self, game_id, name, *, available=True, update=False):
        self.id = game_id
        self.name = name
        self.description = "A test catalog entry"
        self.version = "1.0"
        self.is_available = available
        self.update_parts = [{"url": "test"}] if update else []
        self.safe_folder_name = name


class Bar:
    def value(self):
        return 38


class Card:
    def __init__(self, game, target):
        self.game, self.target = game, target
        self.state, self.overall_bar = "queued", Bar()


class Manager:
    def __init__(self):
        self.cards = []

    def enqueue(self, game, target):
        self.cards.append(Card(game, target))


class GameInstallerAssistantApiTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.games = [Game("one", "One Game", update=True), Game("two", "Two Game")]
        self.manager = Manager()
        self.installed = set()
        self.launched = []
        self.api = GameInstallerAssistantApi(
            games=self.games,
            install_root=self.folder.name,
            manager=self.manager,
            is_installed=lambda _root, game: game.id in self.installed,
            launch=lambda game: self.launched.append(game.id),
        )

    def tearDown(self):
        self.folder.cleanup()

    def test_search_and_availability_return_bounded_catalog_data(self):
        result = self.api.execute("search", query="One")
        self.assertEqual([item["game_id"] for item in result["games"]], ["one"])
        self.assertTrue(self.api.execute("availability", game_id="one")["available"])

    def test_install_queues_only_catalog_game_and_duplicate_is_idempotent(self):
        result = self.api.execute("install", game_id="one")
        self.assertEqual(result["status"], "queued")
        self.assertEqual(len(self.manager.cards), 1)
        self.assertEqual(self.api.execute("install", game_id="one")["status"], "queued")
        self.assertEqual(len(self.manager.cards), 1)

    def test_update_requires_install_and_catalog_update_archive(self):
        with self.assertRaises(GameInstallerActionError):
            self.api.execute("update", game_id="one")
        self.installed.add("one")
        self.assertEqual(self.api.execute("update", game_id="one")["status"], "queued")
        with self.assertRaises(GameInstallerActionError):
            self.api.execute("update", game_id="two")

    def test_launch_requires_installed_catalog_game(self):
        with self.assertRaises(GameInstallerActionError):
            self.api.execute("launch", game_id="two")
        self.installed.add("two")
        self.assertEqual(self.api.execute("launch", game_id="two")["status"], "launch_requested")
        self.assertEqual(self.launched, ["two"])

    def test_status_only_returns_progress_and_error_flag(self):
        self.api.execute("install", game_id="one")
        job = self.api.execute("status", game_id="one")["job"]
        self.assertEqual(job["progress_percent"], 38)
        self.assertFalse(job["failed"])
        self.assertNotIn("target", job)
        card = self.manager.cards[0]
        card.state = "error"
        card._last_error = r"Could not write C:\Users\Player\Games\One Game\file.dll"
        failed = self.api.execute("status", game_id="one")["job"]
        self.assertTrue(failed["failed"])
        self.assertNotIn(r"C:\Users\Player", failed["error_summary"])

    def test_unknown_ids_operations_and_oversized_inputs_reject(self):
        with self.assertRaises(GameInstallerActionError):
            self.api.execute("launch", game_id="C:\\arbitrary.exe")
        with self.assertRaises(GameInstallerActionError):
            self.api.execute("shell", query="whoami")
        with self.assertRaises(GameInstallerActionError):
            self.api.execute("search", query="x" * 121)

    def test_catalog_folder_cannot_escape_selected_games_root(self):
        malicious = Game("escape", "Escape Game")
        malicious.safe_folder_name = "..\\outside"
        self.api.games.append(malicious)
        self.api.by_id[malicious.id] = malicious
        with self.assertRaisesRegex(GameInstallerActionError, "safe folder name"):
            self.api.execute("install", game_id="escape")


if __name__ == "__main__":
    unittest.main()
