import threading
import secrets
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from remote_support.client import RelayClient
from remote_support.relay import RelayState, make_handler


class RemoteSupportRelayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.state = RelayState("owner-token-for-test", "Kevin")
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.state))
        cls.server_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.server_thread.join(timeout=2)

    def setUp(self):
        self.device = RelayClient(self.url)
        self.supporter = RelayClient(self.url, supporter_token="owner-token-for-test")
        self.other_supporter = RelayClient(self.url, supporter_token="different-owner-token")

    def pair_device_with_explicit_consent(self):
        pairing = self.device.start_pairing(type("Game", (), {"id": "puzzle", "name": "Puzzle Game"})())
        claimed = self.supporter.supporter_pair(pairing["pairing_code"])
        event = self.device.poll_device(pairing_code=pairing["pairing_code"])["event"]
        self.assertEqual(event["type"], "pairing_request")
        self.assertEqual(event["supporter_name"], "Kevin")
        device_token = secrets.token_urlsafe(32)
        decision = self.device.decide_pairing(pairing["pairing_code"], event["request_id"], allow=True, device_token=device_token)
        retried = self.device.decide_pairing(pairing["pairing_code"], event["request_id"], allow=True, device_token=device_token)
        self.assertEqual(decision["status"], "active")
        self.assertEqual(retried["status"], "active")
        return pairing, claimed, device_token

    def test_general_assistance_pairing_uses_windows_target_without_game_selection(self):
        pairing = self.device.start_pairing(None, session_mode="assistance")
        device = self.state.devices[pairing["device_id"]]
        self.assertEqual(device["game_id"], "windows-general")
        self.assertEqual(device["game_name"], "Windows PC (general assistance)")
        self.assertEqual(device["session_mode"], "assistance")
        self.device.cancel_pairing(pairing["pairing_code"])

    def test_pair_and_retrieve_report_between_two_authenticated_clients(self):
        pairing, claimed, device_token = self.pair_device_with_explicit_consent()
        self.assertEqual(claimed["status"], "awaiting_device_approval")
        self.assertEqual(len(self.supporter.supporter_list_devices()), 1)
        with self.assertRaisesRegex(RuntimeError, "401"):
            self.other_supporter.supporter_list_devices()

        request = self.supporter.supporter_request_diagnostics(pairing["device_id"])
        self.assertEqual(request["status"], "awaiting_device_approval")
        event = self.device.poll_device(device_token=device_token)["event"]
        self.assertEqual(event["type"], "diagnostics_request")
        self.assertEqual(self.device.poll_device(device_token=device_token)["event"]["request_id"], event["request_id"])
        self.device.decide_diagnostics(device_token, event["request_id"], allow=True, include_logs=False)
        self.device.decide_diagnostics(device_token, event["request_id"], allow=True, include_logs=False)
        report = {"schema_version": 1, "game": {"id": "puzzle"}, "crash_dumps": []}
        self.device.publish_report(device_token, event["request_id"], report)
        self.device.publish_report(device_token, event["request_id"], report)

        received = self.supporter.supporter_get_diagnostics(event["request_id"])
        self.assertEqual(received, {"status": "ready", "report": report})
        with self.assertRaisesRegex(RuntimeError, "not found or has expired"):
            self.supporter.supporter_get_diagnostics(event["request_id"])
        self.device.end_device_session(device_token)

    def test_pairing_code_is_one_time_and_device_can_decline(self):
        pairing = self.device.start_pairing(type("Game", (), {"id": "g", "name": "Game"})())
        self.supporter.supporter_pair(pairing["pairing_code"])
        event = self.device.poll_device(pairing_code=pairing["pairing_code"])["event"]
        result = self.device.decide_pairing(pairing["pairing_code"], event["request_id"], allow=False)
        self.assertEqual(result["status"], "declined")
        with self.assertRaisesRegex(RuntimeError, "invalid or expired"):
            self.supporter.supporter_pair(pairing["pairing_code"])

    def test_device_disconnect_revokes_token_and_ends_session(self):
        pairing, _claimed, device_token = self.pair_device_with_explicit_consent()
        result = self.device.end_device_session(device_token)
        self.assertEqual(result["status"], "ended")
        self.assertEqual(self.supporter.supporter_list_devices(), [])
        with self.assertRaisesRegex(RuntimeError, "invalid or expired"):
            self.device.poll_device(device_token=device_token)

    def test_report_requires_local_approval_and_supporter_authentication(self):
        pairing, _claimed, device_token = self.pair_device_with_explicit_consent()
        request = self.supporter.supporter_request_diagnostics(pairing["device_id"])
        with self.assertRaisesRegex(RuntimeError, "not approved"):
            self.device.publish_report(device_token, request["request_id"], {"secret": "not sent"})
        with self.assertRaisesRegex(ValueError, "authentication is not configured"):
            RelayClient(self.url).supporter_list_devices()

    def test_remote_url_requires_https(self):
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            RelayClient("http://example.com")

    def test_client_sends_descriptive_user_agent_for_workers_dev(self):
        class Response:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *_args): return False
            def read(self): return b"{}"

        with patch("remote_support.client.urllib.request.urlopen", return_value=Response()) as urlopen:
            self.device.post("/test", {})
        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_header("User-agent"), "GameInstaller-RemoteDiagnostics/1.0")

    def test_mcp_exposes_only_authenticated_support_tools(self):
        response = self.supporter.mcp_list_tools()
        tools = response["result"]["tools"]
        self.assertEqual(
            {tool["name"] for tool in tools},
            {"pair_device", "list_devices", "request_diagnostics", "get_diagnostics", "end_diagnostics_session",
             "list_remote_windows", "capture_remote_screen", "run_remote_diagnostic", "send_remote_input",
             "run_remote_command", "remote_accessibility",
             "get_remote_assistance_result", "pause_remote_control", "end_remote_assistance"},
        )
        pair_tool = next(tool for tool in tools if tool["name"] == "pair_device")
        self.assertEqual(pair_tool["inputSchema"]["properties"]["pairing_code"], {"type": "string"})
        self.assertNotIn("six", pair_tool["description"].lower())

    def test_remote_assistance_uses_owner_grants_and_pause_blocks_all(self):
        game = type("Game", (), {"id": "assist", "name": "Assist Game"})()
        pairing = self.device.start_pairing(game, session_mode="assistance", platform="macOS")
        self.assertGreaterEqual(len(pairing["pairing_code"]), 12)
        self.supporter.supporter_pair(pairing["pairing_code"])
        pair_event = self.device.poll_device(pairing_code=pairing["pairing_code"])["event"]
        token = secrets.token_urlsafe(32)
        # Windows' existing UI explicitly approves all four capabilities.
        self.device.decide_pairing(pairing["pairing_code"], pair_event["request_id"], True, token,
                                   grants={"screen": True, "commands": True, "repair": True, "control": True})
        devices = self.supporter.supporter_list_devices()
        session = next(item for item in devices if item["device_id"] == pairing["device_id"])
        self.assertEqual(session["grants"], {"screen": True, "commands": True, "repair": True, "control": True})
        with self.assertRaisesRegex(RuntimeError, "diagnostics-only session"):
            self.supporter.supporter_request_diagnostics(pairing["device_id"])
        with self.assertRaisesRegex(RuntimeError, "not a diagnostics-only session"):
            self.supporter.supporter_end_session(pairing["device_id"])

        cases = [
            (lambda: self.supporter.supporter_list_windows(pairing["device_id"]), {"windows": []}, {"windows": []}),
            (lambda: self.supporter.supporter_screenshot(pairing["device_id"], "12345"),
             {"mime_type": "image/jpeg", "data_base64": "dGVzdA=="}, None),
            (lambda: self.supporter.supporter_run_diagnostic(pairing["device_id"], "system_summary"),
             {"os": "Windows"}, {"os": "Windows"}),
            (lambda: self.supporter.supporter_run_command(pairing["device_id"], "Write-Output ok"),
             {"exit_code": 0, "stdout": "ok"}, None),
            (lambda: self.supporter.supporter_input(pairing["device_id"], "key", key="ENTER"),
             {"status": "sent"}, {"status": "sent"}),
            (lambda: self.supporter.supporter_accessibility(pairing["device_id"], "list_apps"),
             {"apps": [{"bundle_id": "com.apple.TextEdit", "process_id": 42, "name": "TextEdit", "frontmost": False}]},
             {"apps": [{"bundle_id": "com.apple.TextEdit", "process_id": 42, "name": "TextEdit", "frontmost": False}]}),
        ]
        for start, published, expected in cases:
            request = start()
            self.assertEqual(request["status"], "awaiting_device_approval")
            event = self.device.poll_device(device_token=token)["event"]
            self.assertEqual(event["type"], "assistance_request")
            self.assertEqual(event["request_id"], request["request_id"])
            self.device.decide_assistance(token, event["request_id"], allow=True)
            self.device.publish_assistance_result(token, event["request_id"], published)
            result = self.supporter.supporter_get_assistance_result(request["request_id"])
            self.assertEqual(result["status"], "ready")
            if expected is not None:
                self.assertEqual(result["result"], expected)

        with self.assertRaisesRegex(RuntimeError, "not enabled"):
            self.supporter.supporter_run_diagnostic(pairing["device_id"], "arbitrary_shell")

        self.device.pause_assistance(token, paused=True)
        self.assertIsNone(self.device.poll_device(device_token=token)["event"])
        blocked = (
            lambda: self.supporter.supporter_list_windows(pairing["device_id"]),
            lambda: self.supporter.supporter_screenshot(pairing["device_id"]),
            lambda: self.supporter.supporter_run_diagnostic(pairing["device_id"], "system_summary"),
            lambda: self.supporter.supporter_run_command(pairing["device_id"], "Write-Output blocked"),
            lambda: self.supporter.supporter_input(pairing["device_id"], "key", key="ENTER"),
            lambda: self.supporter.supporter_accessibility(pairing["device_id"], "list_apps"),
        )
        for call in blocked:
            with self.assertRaisesRegex(RuntimeError, "paused"):
                call()
        self.device.pause_assistance(token, paused=False)
        resumed = self.supporter.supporter_list_windows(pairing["device_id"])
        self.assertEqual(resumed["status"], "awaiting_device_approval")
        event = self.device.poll_device(device_token=token)["event"]
        self.device.decide_assistance(token, event["request_id"], allow=False)
        self.assertEqual(self.supporter.supporter_end_assistance(pairing["device_id"])["status"], "ended")
        self.assertEqual(self.supporter.supporter_list_devices(), [])

    def test_mac_accessibility_rejects_malformed_references_values_and_unknown_platform(self):
        game = type("Game", (), {"id": "mac-ax-validation", "name": "Mac AX Validation"})()
        pairing = self.device.start_pairing(game, session_mode="assistance", platform="macOS")
        self.supporter.supporter_pair(pairing["pairing_code"])
        pair_event = self.device.poll_device(pairing_code=pairing["pairing_code"])["event"]
        token = secrets.token_urlsafe(32)
        self.device.decide_pairing(pairing["pairing_code"], pair_event["request_id"], True, token,
                                   grants={"control": True})
        with self.assertRaisesRegex(RuntimeError, "App bundle ID is invalid"):
            self.supporter.supporter_accessibility(pairing["device_id"], "observe", bundle_id="com..bad", process_id=5)
        with self.assertRaisesRegex(RuntimeError, "App process ID is invalid"):
            self.supporter.supporter_accessibility(pairing["device_id"], "observe", bundle_id="com.example.app", process_id=0)
        with self.assertRaisesRegex(RuntimeError, "element reference is invalid"):
            self.supporter.supporter_accessibility(pairing["device_id"], "press", bundle_id="com.example.app", process_id=5,
                                                  snapshot_id="snapshot", element_id="w0.bad")
        with self.assertRaisesRegex(RuntimeError, "value is invalid"):
            self.supporter.supporter_accessibility(pairing["device_id"], "set_value", bundle_id="com.example.app", process_id=5,
                                                  snapshot_id="snapshot", element_id="w0.1", value="x" * 1001)
        self.device.end_device_session(token)

        unknown = self.device.start_pairing(game, session_mode="assistance", platform="Linux")
        self.supporter.supporter_pair(unknown["pairing_code"])
        event = self.device.poll_device(pairing_code=unknown["pairing_code"])["event"]
        token = secrets.token_urlsafe(32)
        self.device.decide_pairing(unknown["pairing_code"], event["request_id"], True, token,
                                   grants={"control": True})
        with self.assertRaisesRegex(RuntimeError, "only for macOS sessions"):
            self.supporter.supporter_accessibility(unknown["device_id"], "list_apps")
        self.device.end_device_session(token)

    def _start_relay(self, state):
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def test_pairing_code_is_long_and_single_use(self):
        pairing = self.device.start_pairing(type("Game", (), {"id": "single", "name": "Single"})())
        code = pairing["pairing_code"]
        self.assertGreaterEqual(len(code), 12)
        self.supporter.supporter_pair(code)
        event = self.device.poll_device(pairing_code=code)["event"]
        token = secrets.token_urlsafe(32)
        self.device.decide_pairing(code, event["request_id"], True, token)
        self.device.end_device_session(token)
        with self.assertRaisesRegex(RuntimeError, "invalid or expired"):
            self.supporter.supporter_pair(code)

    def test_owner_can_select_capabilities_independently(self):
        game = type("Game", (), {"id": "assist-selected", "name": "Selected Assist"})()
        pairing = self.device.start_pairing(game, session_mode="assistance")
        self.supporter.supporter_pair(pairing["pairing_code"])
        event = self.device.poll_device(pairing_code=pairing["pairing_code"])["event"]
        token = secrets.token_urlsafe(32)
        grants = {"screen": True, "commands": False, "repair": False, "control": False}
        self.device.decide_pairing(pairing["pairing_code"], event["request_id"], True, token, grants=grants)
        session = next(item for item in self.supporter.supporter_list_devices() if item["device_id"] == pairing["device_id"])
        self.assertEqual(session["grants"], grants)
        with self.assertRaisesRegex(RuntimeError, "not enabled"):
            self.supporter.supporter_run_diagnostic(pairing["device_id"], "system_summary")
        with self.assertRaisesRegex(RuntimeError, "not enabled"):
            self.supporter.supporter_run_command(pairing["device_id"], "echo blocked")
        self.device.pause_assistance(token, True)
        self.device.pause_assistance(token, False)
        self.assertEqual(self.device.poll_device(device_token=token)["control_paused"], False)
        self.device.end_device_session(token)

    def test_pause_revokes_an_approved_action_before_output_is_shared(self):
        assist_game = type("Game", (), {"id": "in-flight", "name": "In-Flight"})()
        pairing = self.device.start_pairing(assist_game, session_mode="assistance")
        self.supporter.supporter_pair(pairing["pairing_code"])
        event = self.device.poll_device(pairing_code=pairing["pairing_code"])["event"]
        token = secrets.token_urlsafe(32)
        self.device.decide_pairing(pairing["pairing_code"], event["request_id"], True, token,
                                   grants={"screen": True, "commands": True, "repair": True, "control": True})
        request = self.supporter.supporter_run_command(pairing["device_id"], "echo blocked")
        event = self.device.poll_device(device_token=token)["event"]
        self.device.decide_assistance(token, event["request_id"], True)
        self.device.pause_assistance(token, True)
        self.assertEqual(self.supporter.supporter_get_assistance_result(request["request_id"])["status"], "rejected")
        with self.assertRaisesRegex(RuntimeError, "has not approved"):
            self.device.publish_assistance_result(token, request["request_id"], {"stdout": "blocked"})
        self.device.end_device_session(token)

    def test_wrong_pairing_code_does_not_consume_the_valid_code(self):
        pairing = self.device.start_pairing(type("Game", (), {"id": "wrong", "name": "Wrong"})())
        wrong = "not-a-real-pairing-code-000000"
        with self.assertRaisesRegex(RuntimeError, "invalid or expired"):
            self.supporter.supporter_pair(wrong)
        claimed = self.supporter.supporter_pair(pairing["pairing_code"])
        self.assertEqual(claimed["status"], "awaiting_device_approval")
        self.device.cancel_pairing(pairing["pairing_code"])

    def test_expired_pairing_code_is_rejected(self):
        class FakeClock:
            def __init__(self): self.value = 1_000_000
            def __call__(self): return self.value

        clock = FakeClock()
        state = RelayState("owner-token-for-test", "Kevin", clock=clock)
        url = self._start_relay(state)
        device = RelayClient(url)
        supporter = RelayClient(url, supporter_token="owner-token-for-test")
        pairing = device.start_pairing(type("Game", (), {"id": "exp", "name": "Expired"})())
        clock.value += 301
        with self.assertRaisesRegex(RuntimeError, "invalid or expired"):
            supporter.supporter_pair(pairing["pairing_code"])

    def test_concurrent_assistance_sessions_are_independent(self):
        state = RelayState("owner-token-for-test", "Kevin")
        url = self._start_relay(state)
        device = RelayClient(url)
        supporter = RelayClient(url, supporter_token="owner-token-for-test")
        game = type("Game", (), {"id": "concurrent", "name": "Concurrent"})()
        sessions = []
        for _ in range(2):
            pairing = device.start_pairing(game, session_mode="assistance")
            supporter.supporter_pair(pairing["pairing_code"])
            event = device.poll_device(pairing_code=pairing["pairing_code"])["event"]
            token = secrets.token_urlsafe(32)
            device.decide_pairing(pairing["pairing_code"], event["request_id"], True, token,
                                  grants={"screen": True, "commands": True, "repair": True, "control": True})
            pairing["token"] = token
            sessions.append(pairing)
        self.assertEqual(len(supporter.supporter_list_devices()), 2)

        first, second = sessions
        request = supporter.supporter_list_windows(first["device_id"])
        self.assertIsNone(device.poll_device(device_token=second["token"])["event"])
        event = device.poll_device(device_token=first["token"])["event"]
        self.assertEqual(event["request_id"], request["request_id"])
        device.decide_assistance(first["token"], event["request_id"], True)
        device.publish_assistance_result(first["token"], event["request_id"], {"windows": []})
        self.assertEqual(supporter.supporter_get_assistance_result(request["request_id"])["status"], "ready")

        supporter.supporter_end_assistance(first["device_id"])
        self.assertEqual(len(supporter.supporter_list_devices()), 1)
        second_request = supporter.supporter_list_windows(second["device_id"])
        self.assertEqual(second_request["status"], "awaiting_device_approval")
        event = device.poll_device(device_token=second["token"])["event"]
        device.decide_assistance(second["token"], event["request_id"], False)


if __name__ == "__main__":
    unittest.main()
