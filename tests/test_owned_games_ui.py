import os
import shutil
import sys
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

if sys.platform != "win32":
    raise unittest.SkipTest("Windows installer owned-games UI tests")

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtWidgets import QApplication, QMessageBox, QGraphicsBlurEffect, QDialog
from PyQt6.QtCore import QEvent, QPointF
from PyQt6.QtGui import QEnterEvent, QImage, QColor
from main import (Game, GameCard, GdkSetupWorker, MainWindow, RemoteDiagnosticsDialog,
                  RemoteDiagnosticsWorker, RemoteAssistanceDialog, RemoteAssistanceWorker,
                  AssistanceGrantDialog, artwork_accent)
from remote_support.client import RelayClient
from remote_support.relay import RelayState, make_handler
from remote_support import windows_assistance


class OwnedGamesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / "source"
        self.target = self.root / "target"
        self.source.mkdir()
        self.target.mkdir()
        self.game = Game({"id": "test", "name": "Test Game", "zipUrl": "https://example.com/game.zip"})
        self.folder = self.source / self.game.safe_folder_name
        self.folder.mkdir()
        (self.folder / "game.exe").write_bytes(b"test game")
        with patch.object(MainWindow, "load_manifest"), patch("main.schedule_background_check"), patch("main.consume_update_status", return_value=""):
            self.window = MainWindow()
        self.addCleanup(self.window.close)
        self.window._current_games = [self.game]

    @unittest.skipUnless(shutil.which("pwsh.exe") or shutil.which("powershell.exe") or shutil.which("powershell"), "PowerShell is unavailable")
    def test_approved_command_can_be_stopped(self):
        cancelled = threading.Event()
        results = []
        runner = threading.Thread(target=lambda: results.append(windows_assistance.run_approved_command("Start-Sleep -Seconds 20", cancel_event=cancelled)))
        started = time.monotonic()
        runner.start(); time.sleep(0.3); cancelled.set(); runner.join(5)
        self.assertFalse(runner.is_alive(), "disconnect should stop the active PowerShell process")
        self.assertLess(time.monotonic() - started, 5)
        self.assertTrue(results[0]["cancelled"])

    @unittest.skipUnless(shutil.which("pwsh.exe") or shutil.which("powershell.exe") or shutil.which("powershell"), "PowerShell is unavailable")
    def test_stopping_approved_command_terminates_child_process(self):
        cancelled = threading.Event()
        results = []
        script = (
            "$child = Start-Process -FilePath (Join-Path $env:SystemRoot 'System32\\WindowsPowerShell\\v1.0\\powershell.exe') "
            "-ArgumentList @('-NoProfile','-Command','Start-Sleep -Seconds 30') "
            "-PassThru -WindowStyle Hidden; "
            "Write-Output ('CHILD_PID=' + $child.Id); Start-Sleep -Seconds 30"
        )
        runner = threading.Thread(target=lambda: results.append(windows_assistance.run_approved_command(script, cancel_event=cancelled)))
        runner.start()
        deadline = time.monotonic() + 10
        child_pid = None
        while time.monotonic() < deadline:
            if results:
                break
            # The child PID is written after Start-Process returns; ask the
            # command only after it has had time to start and emit the line.
            time.sleep(0.1)
            if runner.is_alive() and time.monotonic() - deadline > -8:
                # Cancellation is safe even if PowerShell startup is slower;
                # output is captured from the bounded result afterward.
                cancelled.set()
                break
        runner.join(8)
        self.assertFalse(runner.is_alive(), "disconnect should stop the command and its child")
        self.assertTrue(results[0]["cancelled"])
        for line in results[0]["stdout"].splitlines():
            if line.startswith("CHILD_PID=") and line.partition("=")[2].isdigit():
                child_pid = int(line.partition("=")[2])
                break
        self.assertIsNotNone(child_pid, f"PowerShell did not report a child PID: {results[0]}")
        processes = subprocess.run(
            [shutil.which("tasklist.exe") or "tasklist.exe", "/FI", f"PID eq {child_pid}", "/NH"],
            capture_output=True, text=True, check=True,
        )
        self.assertNotIn(str(child_pid), processes.stdout, "the child process should have exited")

    @unittest.skipUnless(shutil.which("pwsh.exe") or shutil.which("powershell.exe") or shutil.which("powershell"), "PowerShell is unavailable")
    def test_approved_command_output_is_bounded_while_streaming(self):
        result = windows_assistance.run_approved_command("$line = 'x' * 10000; 1..100 | ForEach-Object { Write-Output $line }")
        self.assertTrue(result["truncated"])
        self.assertLessEqual(len(result["stdout"]), windows_assistance.MAX_COMMAND_OUTPUT_CHARS)
        self.assertLessEqual(len(result["stderr"]), windows_assistance.MAX_COMMAND_OUTPUT_CHARS)

    def run_move(self):
        with patch("main.default_game_directory", return_value=str(self.source)), \
             patch("main.QFileDialog.getExistingDirectory", return_value=str(self.target)), \
             patch("main.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes), \
             patch("main.QMessageBox.information"), patch("main.QMessageBox.warning") as warning, \
             patch("main.load_prefs", return_value={}), patch("main.save_prefs") as save:
            self.window._move_games_folder()
            return warning, save

    def test_owned_view_discovers_and_filters_folder(self):
        with patch("main.default_game_directory", return_value=str(self.source)):
            self.window._show_owned_games()
            self.assertEqual(self.window._library_heading.text(), "Your games")
            self.assertTrue(self.window.owned_btn.property("active"))
            self.assertEqual(self.window.cards_layout.count(), 1)
            self.window._search_bar.setText("not present")
            self.assertEqual(self.window.cards_layout.itemAt(0).widget().text(), "No installed games found in the selected games folder.")

    def test_search_remains_usable_at_minimum_window_width(self):
        self.window.resize(900, 600)
        self.window._show_library()
        self.window.show()
        self.app.processEvents()
        self.assertGreaterEqual(self.window._search_bar.width(), 200)

    def test_navigation_tracks_pages_and_filter(self):
        self.window._show_library()
        self.assertTrue(self.window.library_btn.property("active"))
        self.window._library_filter.setCurrentText("Installed games")
        self.assertTrue(self.window.owned_btn.property("active"))
        self.assertEqual(self.window._library_heading.text(), "Your games")
        self.window.stack.setCurrentWidget(self.window.settings_page)
        self.assertTrue(self.window.settings_btn.property("active"))
        self.assertFalse(self.window.owned_btn.property("active"))
        self.window.stack.setCurrentWidget(self.window.downloads_page)
        self.assertTrue(self.window.downloads_btn.property("active"))

    def test_owned_card_animates_blur_and_keeps_overlay_separate(self):
        with patch("main.default_game_directory", return_value=str(self.source)):
            self.window._show_owned_games()
            card = self.window.cards_layout.itemAt(0).widget()
            self.assertIsNone(card.thumb.graphicsEffect())
            card.enterEvent(QEnterEvent(QPointF(), QPointF(), QPointF()))
            self.assertTrue(card._hovered)
            self.assertEqual(card._hover_fade.endValue(), 1.0)
            card._on_hover_progress(0.5)
            self.assertFalse(card.thumb.pixmap().isNull())
            card.leaveEvent(QEvent(QEvent.Type.Leave))
            self.assertFalse(card._hovered)
            self.assertEqual(card._hover_fade.endValue(), 0.0)

    def test_artwork_color_and_neutral_fallback(self):
        image = QImage(32, 32, QImage.Format.Format_ARGB32)
        image.fill(QColor("#e62a24"))
        accent = artwork_accent(image)
        self.assertTrue(accent.hue() < 30 or accent.hue() > 330)
        image.fill(QColor("#888888"))
        self.assertEqual(artwork_accent(image).name(), "#2dd4bf")

    def test_catalog_color_overrides_artwork_and_survives_missing_image(self):
        game = Game({"id": "test-purple", "name": "Test", "cardColor": "#9055bd"})
        card = GameCard(game, lambda _: None)
        image = QImage(32, 32, QImage.Format.Format_ARGB32)
        image.fill(QColor("red"))
        card._apply_image(image)
        self.assertEqual(card._accent.name(), "#9055bd")
        card._show_placeholder()
        self.assertEqual(card._accent.name(), "#9055bd")
        self.assertEqual(Game({"cardColor": "invalid"}).card_color, "")

    def test_launches_detected_executable_with_game_working_directory(self):
        with patch("main.default_game_directory", return_value=str(self.source)), \
             patch("main.load_prefs", return_value={}), patch("main.subprocess.Popen") as launch:
            self.window._launch_owned_game(self.game)
        launch.assert_called_once_with([str(self.folder / "game.exe")], cwd=str(self.folder))

    def test_gdk_game_opens_helper_instead_of_executable(self):
        helper = self.folder / 'GDK_Helper.bat'
        helper.touch()
        with patch('main.default_game_directory', return_value=str(self.source)), \
             patch('main.load_prefs', return_value={}), \
             patch.object(self.window, '_start_gdk_game') as setup, \
             patch('main.subprocess.Popen') as launch:
            self.window._launch_owned_game(self.game)
        setup.assert_called_once_with(self.game, helper.resolve())
        launch.assert_not_called()

    def test_gdk_worker_does_not_launch_when_helper_fails(self):
        events = []
        worker = GdkSetupWorker(str(self.folder / 'GDK_Helper.bat'))
        worker.result_ready.connect(lambda app_id, error: events.append((app_id, error)))
        with patch('main.run_gdk_helper', side_effect=RuntimeError('setup cancelled')), \
             patch('main.registered_gdk_app', side_effect=RuntimeError('not registered')) as query:
            worker.run()
        query.assert_called_once()
        self.assertEqual(events, [('', 'setup cancelled')])

    def test_gdk_worker_verifies_registration_after_helper(self):
        events = []
        worker = GdkSetupWorker(str(self.folder / 'GDK_Helper.bat'))
        worker.result_ready.connect(lambda app_id, error: events.append((app_id, error)))
        with patch('main.run_gdk_helper') as run, \
             patch('main.registered_gdk_app', side_effect=[RuntimeError('not registered'), 'Example_family!Game']) as query:
            worker.run()
        run.assert_called_once()
        self.assertEqual(query.call_count, 2)
        self.assertEqual(events, [('Example_family!Game', '')])

    def test_already_registered_gdk_game_does_not_repeat_setup(self):
        events = []
        worker = GdkSetupWorker(str(self.folder / 'GDK_Helper.bat'))
        worker.result_ready.connect(lambda app_id, error: events.append((app_id, error)))
        with patch('main.run_gdk_helper') as setup, \
             patch('main.registered_gdk_app', return_value='Example_family!Game'):
            worker.run()
        setup.assert_not_called()
        self.assertEqual(events, [('Example_family!Game', '')])

    def test_gdk_result_launches_registered_windows_app(self):
        with patch('main.os.startfile') as start:
            self.window._gdk_setup_result('Example_family!Game', '')
        start.assert_called_once_with(r'shell:AppsFolder\Example_family!Game')

    def test_gdk_error_does_not_launch_anything(self):
        with patch('main.os.startfile') as start, patch('main.QMessageBox.warning') as warning:
            self.window._gdk_setup_result('', 'registration failed')
        start.assert_not_called()
        warning.assert_called_once()

    def test_missing_executable_can_be_cancelled(self):
        (self.folder / "game.exe").unlink()
        with patch("main.default_game_directory", return_value=str(self.source)), \
             patch("main.load_prefs", return_value={}), \
             patch("main.QMessageBox.question", return_value=QMessageBox.StandardButton.No), \
             patch("main.subprocess.Popen") as launch:
            self.window._launch_owned_game(self.game)
        launch.assert_not_called()

    def test_installed_game_context_menu_routes_to_local_support_report(self):
        from types import SimpleNamespace

        class Menu:
            def __init__(self, _parent):
                self.actions = []

            def addAction(self, label):
                self.actions.append(label)
                return label

            def exec(self, _position):
                return next(action for action in self.actions if action.startswith("Prepare support report"))

        opened = []
        card = GameCard(
            self.game, lambda _game: None, installed=True,
            on_choose=lambda _game: None,
            on_support=opened.append,
        )
        with patch("main.QMenu", Menu):
            card.contextMenuEvent(SimpleNamespace(globalPos=lambda: None))
        self.assertEqual(opened, [self.game])

    def test_remote_diagnostics_dialog_exposes_visible_status_and_disconnect(self):
        dialog = RemoteDiagnosticsDialog(self.game)
        self.assertEqual(dialog.status.text(), "Not connected")
        self.assertEqual(dialog.disconnect_button.text(), "Disconnect")
        self.assertFalse(dialog.disconnect_button.isEnabled())
        self.assertTrue(dialog.start_button.isEnabled())

    def test_remote_diagnostics_defaults_to_hosted_relay_and_honors_override(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GAME_INSTALLER_SUPPORT_URL", None)
            default_dialog = RemoteDiagnosticsDialog(self.game)
        self.assertEqual(
            default_dialog.relay_url.text(),
            "https://game-installer-support.kevinanil5.workers.dev",
        )
        with patch.dict(os.environ, {"GAME_INSTALLER_SUPPORT_URL": "http://127.0.0.1:8765"}):
            local_dialog = RemoteDiagnosticsDialog(self.game)
        self.assertEqual(local_dialog.relay_url.text(), "http://127.0.0.1:8765")

    def test_remote_assistance_starts_with_control_paused_and_visible_disconnect(self):
        dialog = RemoteAssistanceDialog(self.game)
        self.assertEqual(dialog.status.text(), "Not connected")
        self.assertEqual(dialog.access.text(), "Access: none")
        self.assertEqual(dialog.control_status.text(), "Remote control inactive")
        self.assertFalse(dialog.pause_button.isEnabled())
        self.assertFalse(dialog.disconnect_button.isEnabled())
        self.assertTrue(dialog.start_button.isEnabled())

    def test_settings_exposes_general_windows_remote_assistance(self):
        button = self.window.general_remote_assistance_btn
        self.assertEqual(button.text(), "Start Windows Remote Assistance")
        opened = []

        class Dialog:
            def __init__(self, game, parent):
                opened.append((game, parent))

            def exec(self):
                return QDialog.DialogCode.Rejected

        with patch("main.RemoteAssistanceDialog", Dialog):
            button.click()
        self.assertEqual(opened, [(None, self.window)])

    def test_remote_assistance_dialog_uses_general_windows_target_without_game(self):
        dialog = RemoteAssistanceDialog(None)
        self.assertEqual(dialog.windowTitle(), "Remote assistance — Windows PC (general assistance)")
        self.assertEqual(dialog.game_name, "Windows PC (general assistance)")
        self.assertEqual(dialog.status.text(), "Not connected")
        self.assertGreaterEqual(dialog.height(), dialog.sizeHint().height())

    def test_remote_assistance_confirmation_uses_independent_capability_choices_and_pause_is_immediate(self):
        grants = AssistanceGrantDialog({"supporter_name": "Kevin"}, self.game.name)
        self.assertEqual(grants.grants(), {"screen": False, "commands": False, "repair": False, "control": False})
        grants.screen_grant.setChecked(True)
        grants.command_grant.setChecked(True)
        self.assertEqual(grants.grants(), {"screen": True, "commands": False, "repair": True, "control": False})
        dialog = RemoteAssistanceDialog(self.game)
        worker = RemoteAssistanceWorker(RelayClient("http://127.0.0.1:8765"), self.game)
        worker._grants.update({"screen": True, "commands": True, "repair": True, "control": True})
        worker._control_paused.clear()
        dialog.worker = worker
        dialog.pause_button.setEnabled(True)
        dialog.pause_button.click()
        self.assertTrue(worker._control_paused.is_set())
        self.assertIn("paused locally", dialog.control_status.text())
        self.assertEqual(dialog.pause_button.text(), "Resume access")
        dialog.pause_button.click()
        self.assertFalse(worker._control_paused.is_set())
        self.assertIn("Remote access active", dialog.control_status.text())

    def test_remote_game_task_dispatches_to_catalog_api_and_normal_download_queue(self):
        class Manager:
            def __init__(self):
                self.cards = []
                self.enqueued = []
            def enqueue(self, game, target):
                self.enqueued.append((game.id, target))

        class Worker:
            def __init__(self):
                self._control_paused = threading.Event()
                self.response = None
            def respond(self, response):
                self.response = response

        manager = Manager()
        self.window.download_manager = manager
        dialog = RemoteAssistanceDialog(self.game, self.window)
        worker = Worker()
        dialog.worker = worker
        with patch("main.default_game_directory", return_value=str(self.source)), \
             patch.object(self.window, "_is_installed_game", return_value=False):
            dialog._execute_action("game-request", {
                "type": "game", "operation": "install", "game_id": self.game.id,
            })
        self.assertEqual(manager.enqueued, [(self.game.id, str(self.folder))])
        self.assertEqual(worker.response["result"], {
            "operation": "install", "game_id": self.game.id, "status": "queued",
        })
        self.assertIn("Sharing the remote action result", dialog.status.text())

    def test_expired_waiting_request_does_not_retry_cleanup_with_revoked_credential(self):
        class ExpiredRelay:
            cancel_calls = 0

            def start_pairing(self, *_args, **_kwargs):
                return {"device_token": "x" * 48}

            def poll_device(self, **_kwargs):
                return {"event": None, "status": "expired"}

            def cancel_pairing(self, **_kwargs):
                self.cancel_calls += 1
                raise AssertionError("expired credentials have already been revoked")

        class NoopWinReach:
            def close(self):
                pass

        relay = ExpiredRelay()
        statuses = []
        errors = []
        with patch("main.WinReachMcpClient", NoopWinReach):
            worker = RemoteAssistanceWorker(relay, self.game)
        worker.status_changed.connect(statuses.append)
        worker.error.connect(errors.append)
        worker.run()
        self.assertEqual(relay.cancel_calls, 0)
        self.assertEqual(errors, [])
        self.assertTrue(any("credential was revoked" in status for status in statuses))

    def test_remote_assistance_uses_two_local_clients_and_real_windows_diagnostics(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(RelayState("assist-test-token", "Kevin")))
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown); self.addCleanup(thread.join, 2)
        supporter = RelayClient(f"http://127.0.0.1:{server.server_port}", supporter_token="assist-test-token")
        dialog = RemoteAssistanceDialog(None); self.addCleanup(dialog.close)
        dialog.relay_url.setText(f"http://127.0.0.1:{server.server_port}")

        class ApprovedGrant:
            def __init__(self, *_args): pass
            def exec(self): return QDialog.DialogCode.Accepted
            def grants(self): return {"screen": True, "commands": True, "repair": True, "control": True}

        reviewed_commands = []
        def approve_exact_command(request):
            reviewed_commands.append(request["task"]["command"])
            dialog.worker.respond({"allow": True})

        with patch("main.AssistanceGrantDialog", side_effect=AssertionError("Pairing should not prompt")), patch.object(dialog, "_review_remote_command", approve_exact_command):
            dialog.request_screen.setChecked(True)
            dialog.request_control.setChecked(True)
            dialog._start()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and "Waiting room request" not in dialog.pairing_code.text():
                self.app.processEvents(); time.sleep(0.02)
            self.assertIn("Waiting room request", dialog.pairing_code.text())
            requests = supporter.supporter_list_join_requests()
            self.assertEqual(len(requests), 1)
            self.assertEqual(requests[0]["game_name"], "Windows PC (general assistance)")
            self.assertEqual(requests[0]["requested_capabilities"], {
                "screen": True, "commands": True, "repair": True, "control": True,
            })
            paired_answer = supporter.supporter_accept_join_request(requests[0]["device_id"], {"screen": True, "commands": True, "repair": True, "control": True})
            self.assertEqual(paired_answer["status"], "awaiting_device_approval")

            devices = []
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not devices:
                self.app.processEvents(); devices = supporter.supporter_list_devices(); time.sleep(0.02)
            self.assertEqual(len(devices), 1)
            self.assertEqual(devices[0]["game_id"], "windows-general")
            self.assertEqual(devices[0]["game_name"], "Windows PC (general assistance)")
            self.assertEqual(devices[0]["session_mode"], "assistance")
            self.assertEqual(devices[0]["device_label"], dialog.device_label.text())
            self.assertEqual(devices[0]["grants"], {"screen": True, "commands": True, "repair": True, "control": True})
            self.assertFalse(devices[0]["control_paused"])
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and "connected supporter" not in dialog.status.text().lower():
                self.app.processEvents(); time.sleep(0.02)
            self.assertIn("connected supporter", dialog.status.text().lower())
            self.assertIn("granted access: window and screen access", dialog.status.text().lower())
            self.assertIn("powershell and game installer actions", dialog.status.text().lower())
            self.assertNotIn("full session access", dialog.status.text().lower())

            request = supporter.supporter_run_diagnostic(devices[0]["device_id"], "system_summary")
            result = None
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                self.app.processEvents()
                answer = supporter.supporter_get_assistance_result(request["request_id"])
                if answer["status"] == "ready":
                    result = answer["result"]; break
                time.sleep(0.03)
            self.assertIsNotNone(result)
            self.assertIn("Windows", result["os"])
            self.assertIn("memory_total_gb", result)

            if shutil.which("pwsh.exe") or shutil.which("powershell.exe") or shutil.which("powershell"):
                command = "Write-Output 'GI_REMOTE_AUTO_COMMAND_OK'"
                request = supporter.supporter_run_command(devices[0]["device_id"], command)
                command_result = None
                deadline = time.monotonic() + 12
                while time.monotonic() < deadline:
                    self.app.processEvents(); answer = supporter.supporter_get_assistance_result(request["request_id"])
                    if answer["status"] == "ready": command_result = answer["result"]; break
                    time.sleep(0.02)
                self.assertIsNotNone(command_result)
                self.assertIn("GI_REMOTE_AUTO_COMMAND_OK", command_result["stdout"])
                self.assertEqual(command_result["exit_code"], 0)
                self.assertEqual(reviewed_commands, [])

            dialog.pause_button.click()
            self.assertTrue(dialog.worker._control_paused.is_set())
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                self.app.processEvents()
                listed = supporter.supporter_list_devices()
                if listed and listed[0].get("control_paused"):
                    break
                time.sleep(0.02)
            with self.assertRaisesRegex(RuntimeError, "paused"):
                supporter.supporter_run_diagnostic(devices[0]["device_id"], "system_summary")
            dialog.pause_button.click()
            self.assertFalse(dialog.worker._control_paused.is_set())
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                self.app.processEvents()
                listed = supporter.supporter_list_devices()
                if listed and not listed[0].get("control_paused"):
                    break
                time.sleep(0.02)

            dialog._disconnect()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and dialog.worker.isRunning():
                self.app.processEvents(); time.sleep(0.02)
            self.assertFalse(dialog.worker.isRunning())
            self.assertEqual(supporter.supporter_list_devices(), [])

    def test_remote_startup_error_is_not_reported_as_revoked_credential(self):
        class BrokenClient:
            def start_pairing(self, _game):
                raise RuntimeError("Could not reach the support relay")

        worker = RemoteDiagnosticsWorker(BrokenClient(), self.game)
        errors = []
        statuses = []
        worker.error.connect(errors.append)
        worker.status_changed.connect(statuses.append)
        worker.run()
        self.assertEqual(errors, ["Could not reach the support relay"])
        self.assertFalse(any("revoked" in status.lower() for status in statuses))

    def test_remote_session_ui_pairs_and_returns_a_report_to_separate_support_client(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(RelayState("test-token", "Kevin")))
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(server_thread.join, 2)

        supporter = RelayClient(f"http://127.0.0.1:{server.server_port}", supporter_token="test-token")
        dialog = RemoteDiagnosticsDialog(self.game)
        self.addCleanup(dialog.close)
        dialog.relay_url.setText(f"http://127.0.0.1:{server.server_port}")

        with patch("main.default_game_directory", return_value=str(self.source)), \
             patch("main.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes), \
             patch("main.DiagnosticConsentDialog.exec", return_value=1):
            dialog._start_session()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and "One-time pairing code:" not in dialog.pairing_code.text():
                self.app.processEvents()
                time.sleep(0.02)
            self.assertIn("One-time pairing code:", dialog.pairing_code.text())
            code = dialog.pairing_code.text().splitlines()[0].split(": ", 1)[1]
            claimed = supporter.supporter_pair(code)
            self.assertEqual(claimed["status"], "awaiting_device_approval")

            deadline = time.monotonic() + 5
            devices = []
            while time.monotonic() < deadline and not devices:
                self.app.processEvents()
                devices = supporter.supporter_list_devices()
                time.sleep(0.02)
            self.assertEqual(len(devices), 1)
            request = supporter.supporter_request_diagnostics(devices[0]["device_id"])

            deadline = time.monotonic() + 8
            received = None
            while time.monotonic() < deadline:
                self.app.processEvents()
                result = supporter.supporter_get_diagnostics(request["request_id"])
                if result["status"] == "ready":
                    received = result["report"]
                    break
                time.sleep(0.03)
            self.assertIsNotNone(received)
            self.assertEqual(received["game"]["id"], self.game.id)
            self.assertNotIn("app_logs", received)

            dialog._disconnect()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and dialog.worker.isRunning():
                self.app.processEvents()
                time.sleep(0.02)
            self.assertFalse(dialog.worker.isRunning())
            self.assertEqual(supporter.supporter_list_devices(), [])

    def test_moves_game_and_updates_folder(self):
        warning, save = self.run_move()
        warning.assert_not_called()
        self.assertFalse(self.folder.exists())
        self.assertEqual((self.target / self.game.safe_folder_name / "game.exe").read_bytes(), b"test game")
        self.assertEqual(save.call_args.args[0]["install_path"], str(self.target))

    def test_conflict_leaves_both_folders_untouched(self):
        (self.target / self.game.safe_folder_name).mkdir()
        warning, save = self.run_move()
        warning.assert_called_once()
        save.assert_not_called()
        self.assertTrue((self.folder / "game.exe").exists())

    def test_cross_drive_copy_retains_source_and_switches_folder(self):
        with patch("main.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes), \
             patch("main.QMessageBox.information"), patch("main.QMessageBox.warning") as warning, \
             patch("main.load_prefs", return_value={}), patch("main.save_prefs") as save:
            self.window._copy_games_between_drives(str(self.source), str(self.target), [self.game.safe_folder_name])
        warning.assert_not_called()
        self.assertTrue((self.folder / "game.exe").exists())
        self.assertEqual((self.target / self.game.safe_folder_name / "game.exe").read_bytes(), b"test game")
        self.assertEqual(save.call_args.args[0]["install_path"], str(self.target))

    def test_copy_reports_failure_if_folder_preference_cannot_be_saved(self):
        with patch("main.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes), \
             patch("main.QMessageBox.information") as success, \
             patch("main.QMessageBox.warning") as warning, \
             patch("main.load_prefs", return_value={}), patch("main.save_prefs", return_value=False):
            self.window._copy_games_between_drives(str(self.source), str(self.target), [self.game.safe_folder_name])
        success.assert_not_called()
        warning.assert_called_once()
        self.assertIn("could not be saved", warning.call_args.args[2])
        self.assertTrue((self.folder / "game.exe").exists())


if __name__ == "__main__":
    unittest.main()
