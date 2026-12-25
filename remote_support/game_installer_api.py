"""Bounded structured actions against an existing Game Installer instance.

No shell or arbitrary path input is accepted here. The caller must already
have passed the relay's repair-capability gate for this remote session.
"""

from __future__ import annotations

import os
import re

from search_support import matches_game_search


class GameInstallerActionError(ValueError):
    pass


class GameInstallerAssistantApi:
    OPERATIONS = {"search", "availability", "install", "update", "launch", "status"}

    def __init__(self, *, games, install_root, manager, is_installed, launch):
        self.games = list(games or [])
        self.install_root = str(install_root or "").strip()
        self.manager = manager
        self.is_installed = is_installed
        self.launch = launch
        self.by_id = {str(game.id): game for game in self.games if getattr(game, "id", None)}

    def execute(self, operation, *, game_id="", query=""):
        operation = str(operation or "").strip().lower()
        if operation not in self.OPERATIONS:
            raise GameInstallerActionError("Unsupported Game Installer operation.")
        query = str(query or "").strip()
        game_id = str(game_id or "").strip()
        if len(query) > 120 or len(game_id) > 128:
            raise GameInstallerActionError("The game search or ID is too long.")
        if operation == "search":
            return {"operation": "search", "games": [self._summary(game) for game in
                    [g for g in self.games if matches_game_search(g.name, g.description, query)][:20]]}
        if operation == "status" and not game_id:
            return {"operation": "status", "jobs": self._jobs()}
        game = self.by_id.get(game_id)
        if game is None:
            raise GameInstallerActionError("That game ID is not in this computer's loaded Game Installer catalog.")
        installed = bool(self.install_root and self.is_installed(self.install_root, game))
        if operation == "availability":
            return {"operation": operation, **self._summary(game), "installed": installed}
        if operation == "status":
            return {"operation": operation, "game_id": game.id, "installed": installed,
                    "job": next((job for job in self._jobs() if job["game_id"] == game.id), None)}
        if operation == "install":
            if not game.is_available:
                raise GameInstallerActionError("This catalog entry does not have a downloadable archive.")
            if installed:
                return {"operation": operation, "game_id": game.id, "status": "already_installed"}
            return self._enqueue(game, operation)
        if operation == "update":
            if not installed:
                raise GameInstallerActionError("The game is not installed on this computer.")
            if not game.update_parts:
                raise GameInstallerActionError("This game has no in-place update archive in the loaded catalog.")
            return self._enqueue(game, operation)
        if operation == "launch":
            if not installed:
                raise GameInstallerActionError("The game is not installed on this computer.")
            self.launch(game)
            return {"operation": operation, "game_id": game.id, "status": "launch_requested"}
        raise GameInstallerActionError("Unsupported Game Installer operation.")

    def _enqueue(self, game, operation):
        if not self.install_root:
            raise GameInstallerActionError("Game Installer has no selected games folder.")
        root = os.path.abspath(self.install_root)
        folder_name = str(getattr(game, "safe_folder_name", "") or "")
        if (not folder_name or folder_name in (".", "..")
                or os.path.basename(folder_name) != folder_name
                or "\x00" in folder_name):
            raise GameInstallerActionError("The catalog game folder is not a safe folder name.")
        target = os.path.abspath(os.path.join(root, folder_name))
        try:
            if os.path.commonpath((root, target)) != root:
                raise GameInstallerActionError("The catalog game folder escapes the selected games folder.")
        except ValueError as exc:
            raise GameInstallerActionError("The catalog game folder is outside the selected games folder.") from exc
        duplicate = next((card for card in self.manager.cards
                          if card.game.id == game.id
                          and os.path.normcase(os.path.abspath(card.target)) == os.path.normcase(target)
                          and card.state not in ("done", "error", "canceled")), None)
        if duplicate:
            return {"operation": operation, "game_id": game.id, "status": duplicate.state}
        self.manager.enqueue(game, target)
        return {"operation": operation, "game_id": game.id, "status": "queued"}

    @staticmethod
    def _summary(game):
        return {"game_id": game.id, "name": game.name, "version": game.version,
                "available": bool(game.is_available), "update_available": bool(game.update_parts)}

    def _jobs(self):
        result = []
        for card in self.manager.cards:
            if card.state in ("done", "canceled"):
                continue
            item = {"game_id": card.game.id, "name": card.game.name, "state": card.state,
                    "progress_percent": int(card.overall_bar.value()), "failed": card.state == "error"}
            if item["failed"]:
                message = str(getattr(card, "_last_error", "") or "Installation failed.")
                message = re.sub(r"(?i)[a-z]:\\[^\r\n]+", "[local path]", message)
                item["error_summary"] = message[:240]
            result.append(item)
        return result
