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
            {"pair_device", "list_join_requests", "clear_expired_join_requests", "accept_join_request", "accept_join_requests", "deny_join_request", "deny_join_requests", "run_remote_assistance_batch",
             "list_devices", "request_diagnostics", "get_diagnostics", "end_diagnostics_session",
             "list_remote_windows", "capture_remote_screen", "run_remote_diagnostic", "send_remote_input",
             "run_remote_command", "remote_accessibility",
             "get_remote_assistance_result", "pause_remote_control", "end_remote_assistance"},
        )
        pair_tool = next(tool for tool in tools if tool["name"] == "pair_device")
        self.assertEqual(pair_tool["inputSchema"]["properties"]["pairing_code"], {"type": "string"})
        self.assertNotIn("six", pair_tool["description"].lower())
        batch_tool = next(tool for tool in tools if tool["name"] == "run_remote_assistance_batch")
        task_schema = batch_tool["inputSchema"]["properties"]["task"]
        self.assertIn("game", task_schema["properties"]["type"]["enum"])
        self.assertEqual(
            task_schema["properties"]["operation"]["enum"],
            ["system_summary", "visible_windows", "running_processes", "search", "availability",
             "install", "update", "launch", "status"],
        )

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

    def test_waiting_room_claims_multiple_devices_and_batch_actions_are_independent(self):
        game_a = type("Game", (), {"id": "friend-a", "name": "Friend A Game"})()
        game_b = type("Game", (), {"id": "friend-b", "name": "Friend B Game"})()
        first = self.device.start_pairing(game_a, session_mode="assistance", waiting_room=True)
        second = self.device.start_pairing(game_b, session_mode="assistance", waiting_room=True)
        self.assertNotIn("pairing_code", first)
        requests = self.supporter.supporter_list_join_requests()
        self.assertEqual({item["game_name"] for item in requests}, {"Friend A Game", "Friend B Game"})
        self.assertEqual(len(requests), 2)
        claimed_batch = self.supporter.supporter_accept_join_requests([
            {"device_id": first["device_id"], "requested_capabilities": {"screen": True}},
            {"device_id": second["device_id"], "requested_capabilities": {"commands": True}},
        ])
        self.assertEqual([item["status"] for item in claimed_batch["results"]], ["awaiting_device_approval"] * 2)
        event = self.device.poll_device(device_token=first["device_token"])["event"]
        self.assertEqual(event["type"], "pairing_request")
        self.assertEqual(event["requested_capabilities"]["screen"], True)
        self.device.decide_pairing(None, event["request_id"], True, first["device_token"],
                                   grants={"screen": True, "commands": False, "repair": False, "control": False})
        self.assertEqual(self.device.poll_device(device_token=second["device_token"])["event"]["type"], "pairing_request")
        self.device.decide_pairing(None, self.device.poll_device(device_token=second["device_token"])["event"]["request_id"], False, second["device_token"])
        with self.assertRaisesRegex(RuntimeError, "invalid or expired"):
            self.device.poll_device(device_token=second["device_token"])

        batch = self.supporter.supporter_run_assistance_batch(
            [first["device_id"], second["device_id"]], {"type": "windows"})
        self.assertEqual(batch["mode"], "serial")
        self.assertEqual(batch["results"][0]["status"], "awaiting_device_approval")
        self.assertEqual(batch["results"][1]["status"], "skipped")
        self.assertIn("not paired", batch["results"][1]["reason"])
        self.supporter.supporter_pause_control(first["device_id"])
        paused = self.supporter.supporter_run_assistance_batch([first["device_id"]], {"type": "windows"})
        self.assertEqual(paused["results"][0]["status"], "skipped")
        self.assertIn("paused", paused["results"][0]["reason"])
        self.device.end_device_session(first["device_token"])

    def test_waiting_room_expiry_revokes_credentials(self):
        class FakeClock:
            def __init__(self): self.value = 10_000
            def __call__(self): return self.value

        clock = FakeClock()
        state = RelayState("owner-token-for-test", "Kevin", clock=clock)
        url = self._start_relay(state)
        device = RelayClient(url)
        supporter = RelayClient(url, supporter_token="owner-token-for-test")
        pairing = device.start_pairing(type("Game", (), {"id": "queue-exp", "name": "Queue Expiry"})(), session_mode="assistance", waiting_room=True)
        clock.value += 301
        self.assertEqual(supporter.supporter_list_join_requests(), [])
        with self.assertRaisesRegex(RuntimeError, "invalid or expired"):
            device.poll_device(device_token=pairing["device_token"])
        with self.assertRaisesRegex(RuntimeError, "not found or has expired"):
            supporter.supporter_accept_join_request(pairing["device_id"])

    def test_supporter_clears_expired_waiting_requests_without_removing_active_sessions(self):
        class FakeClock:
            def __init__(self): self.value = 20_000
            def __call__(self): return self.value

        clock = FakeClock()
        state = RelayState("clear-expired-token", "Kevin", clock=clock)
        url = self._start_relay(state)
        supporter = RelayClient(url, supporter_token="clear-expired-token")
        first = RelayClient(url)
        second = RelayClient(url)
        active_client = RelayClient(url)
        expired_waiting = first.start_pairing(
            type("Game", (), {"id": "expired-waiting", "name": "Expired Waiting"})(),
            session_mode="assistance", waiting_room=True,
        )
        expired_pending = second.start_pairing(
            type("Game", (), {"id": "expired-pending", "name": "Expired Pending"})(),
            session_mode="assistance", waiting_room=True,
        )
        supporter.supporter_accept_join_request(expired_pending["device_id"])
        active = active_client.start_pairing(
            type("Game", (), {"id": "keep-active", "name": "Keep Active"})(),
            session_mode="assistance", waiting_room=True,
        )
        supporter.supporter_accept_join_request(active["device_id"])
        pairing_request = active_client.poll_device(device_token=active["device_token"])["event"]
        active_client.decide_pairing(None, pairing_request["request_id"], True, active["device_token"], grants={"screen": True})
        clock.value += 301

        cleared = supporter.supporter_clear_expired_join_requests()
        self.assertEqual(cleared, {"cleared": 2})
        self.assertEqual(supporter.supporter_list_join_requests(), [])
        self.assertEqual([device["device_id"] for device in supporter.supporter_list_devices()], [active["device_id"]])
        with self.assertRaisesRegex(RuntimeError, "invalid or expired"):
            first.poll_device(device_token=expired_waiting["device_token"])
        with self.assertRaisesRegex(RuntimeError, "invalid or expired"):
            second.poll_device(device_token=expired_pending["device_token"])
        active_client.end_device_session(active["device_token"])

    def test_waiting_room_batch_accepts_three_computers_with_isolated_results(self):
        state = RelayState("three-computer-token", "Kevin")
        url = self._start_relay(state)
        supporter = RelayClient(url, supporter_token="three-computer-token")
        labels = ("Friend One", "Friend Two", "Friend Three")
        devices = [RelayClient(url) for _ in labels]
        sessions = [
            device.start_pairing(
                type("Game", (), {"id": label.lower().replace(" ", "-"), "name": f"{label} Game"})(),
                session_mode="assistance", waiting_room=True, device_label=label,
            )
            for device, label in zip(devices, labels)
        ]
        waiting = supporter.supporter_list_join_requests()
        self.assertEqual([request["device_label"] for request in waiting], list(labels))
        accepted = supporter.supporter_accept_join_requests([
            {"device_id": session["device_id"]} for session in sessions
        ])
        self.assertEqual([item["status"] for item in accepted["results"]], [
            "awaiting_device_approval", "awaiting_device_approval", "awaiting_device_approval",
        ])

        for device, session, label in zip(devices, sessions, labels):
            pairing_request = device.poll_device(device_token=session["device_token"])["event"]
            self.assertEqual(pairing_request["device_label"], label)
            device.decide_pairing(
                None, pairing_request["request_id"], True, session["device_token"],
                grants={"screen": True, "commands": False, "repair": False, "control": False},
            )

        batch = supporter.supporter_run_assistance_batch(
            [session["device_id"] for session in sessions], {"type": "windows"}
        )
        self.assertEqual(batch["mode"], "serial")
        self.assertEqual([item["device_label"] for item in batch["results"]], list(labels))
        self.assertEqual(len({item["request_id"] for item in batch["results"]}), 3)
        for index, (device, session) in enumerate(zip(devices, sessions), start=1):
            action = device.poll_device(device_token=session["device_token"])["event"]
            device.decide_assistance(session["device_token"], action["request_id"], True)
            device.publish_assistance_result(
                session["device_token"], action["request_id"], {"windows": [{"title": f"Window {index}"}]}
            )
        for index, item in enumerate(batch["results"], start=1):
            result = supporter.supporter_get_assistance_result(item["request_id"])
            self.assertEqual(result["result"]["windows"][0]["title"], f"Window {index}")
        for device, session in zip(devices, sessions):
            device.end_device_session(session["device_token"])

    def test_batch_command_rejection_is_independent_between_waiting_room_devices(self):
        state = RelayState("batch-command-token", "Kevin")
        url = self._start_relay(state)
        supporter = RelayClient(url, supporter_token="batch-command-token")
        devices = [RelayClient(url), RelayClient(url)]
        sessions = []
        for index, device in enumerate(devices, start=1):
            session = device.start_pairing(
                type("Game", (), {"id": f"command-pc-{index}", "name": f"Command PC {index}"})(),
                session_mode="assistance", waiting_room=True, device_label=f"Command PC {index}",
            )
            sessions.append(session)
        accepted = supporter.supporter_accept_join_requests([
            {"device_id": session["device_id"]} for session in sessions
        ])
        self.assertEqual([item["status"] for item in accepted["results"]], [
            "awaiting_device_approval", "awaiting_device_approval",
        ])
        for device, session in zip(devices, sessions):
            pairing_request = device.poll_device(device_token=session["device_token"])["event"]
            device.decide_pairing(
                None, pairing_request["request_id"], True, session["device_token"],
                grants={"screen": False, "commands": False, "repair": True, "control": False},
            )

        command = "Write-Output 'relay batch check'"
        batch = supporter.supporter_run_assistance_batch(
            [session["device_id"] for session in sessions], {"type": "command", "command": command}
        )
        action_events = [
            device.poll_device(device_token=session["device_token"])["event"]
            for device, session in zip(devices, sessions)
        ]
        self.assertTrue(all(event["task"]["command"] == command for event in action_events))
        devices[0].decide_assistance(sessions[0]["device_token"], action_events[0]["request_id"], False)
        devices[1].decide_assistance(sessions[1]["device_token"], action_events[1]["request_id"], True)
        devices[1].publish_assistance_result(
            sessions[1]["device_token"], action_events[1]["request_id"], {"stdout": "relay batch check", "exit_code": 0}
        )

        self.assertEqual(supporter.supporter_get_assistance_result(batch["results"][0]["request_id"])["status"], "rejected")
        approved = supporter.supporter_get_assistance_result(batch["results"][1]["request_id"])
        self.assertEqual(approved["status"], "ready")
        self.assertEqual(approved["result"], {"stdout": "relay batch check", "exit_code": 0})
        for device, session in zip(devices, sessions):
            device.end_device_session(session["device_token"])

    def test_structured_game_tasks_require_windows_repair_grant_and_obey_pause(self):
        state = RelayState("game-api-token", "Kevin")
        url = self._start_relay(state)
        supporter = RelayClient(url, supporter_token="game-api-token")
        devices = [RelayClient(url), RelayClient(url)]
        sessions = []
        for index, device in enumerate(devices):
            session = device.start_pairing(
                type("Game", (), {"id": f"game-api-{index}", "name": f"Game API PC {index}"})(),
                session_mode="assistance", waiting_room=True, platform="Windows",
            )
            supporter.supporter_accept_join_request(session["device_id"])
            pairing_event = device.poll_device(device_token=session["device_token"])["event"]
            device.decide_pairing(
                None, pairing_event["request_id"], True, session["device_token"],
                grants={"screen": False, "commands": False, "repair": index == 0, "control": False},
            )
            sessions.append(session)

        task = {"type": "game", "operation": "search", "query": "puzzle"}
        batch = supporter.supporter_run_assistance_batch(
            [session["device_id"] for session in sessions], task,
        )
        self.assertEqual(batch["results"][0]["status"], "awaiting_device_approval")
        self.assertEqual(batch["results"][1]["status"], "skipped")
        self.assertIn("repair-command grant", batch["results"][1]["reason"])
        action = devices[0].poll_device(device_token=sessions[0]["device_token"])["event"]
        self.assertEqual(action["task"], task)
        devices[0].decide_assistance(sessions[0]["device_token"], action["request_id"], True)
        devices[0].publish_assistance_result(
            sessions[0]["device_token"], action["request_id"], {"operation": "search", "games": []},
        )
        self.assertEqual(
            supporter.supporter_get_assistance_result(batch["results"][0]["request_id"])["result"]["games"], [],
        )
        invalid = supporter.supporter_run_assistance_batch(
            [sessions[0]["device_id"]], {"type": "game", "operation": "shell", "game_id": "one"},
        )
        self.assertEqual(invalid["results"][0]["status"], "skipped")
        self.assertIn("operation is not supported", invalid["results"][0]["reason"])
        supporter.supporter_pause_control(sessions[0]["device_id"])
        paused = supporter.supporter_run_assistance_batch([sessions[0]["device_id"]], task)
        self.assertEqual(paused["results"][0]["status"], "skipped")
        for device, session in zip(devices, sessions):
            device.end_device_session(session["device_token"])

    def test_batch_pause_skips_only_the_paused_waiting_room_device(self):
        state = RelayState("batch-pause-token", "Kevin")
        url = self._start_relay(state)
        supporter = RelayClient(url, supporter_token="batch-pause-token")
        devices = [RelayClient(url), RelayClient(url)]
        sessions = []
        for index, device in enumerate(devices, start=1):
            session = device.start_pairing(
                type("Game", (), {"id": f"pause-pc-{index}", "name": f"Pause PC {index}"})(),
                session_mode="assistance", waiting_room=True, device_label=f"Pause PC {index}",
            )
            sessions.append(session)
        accepted = supporter.supporter_accept_join_requests([
            {"device_id": session["device_id"]} for session in sessions
        ])
        self.assertEqual(len(accepted["results"]), 2)
        for device, session in zip(devices, sessions):
            pairing_request = device.poll_device(device_token=session["device_token"])["event"]
            device.decide_pairing(
                None, pairing_request["request_id"], True, session["device_token"],
                grants={"screen": True, "commands": False, "repair": False, "control": False},
            )
        supporter.supporter_pause_control(sessions[0]["device_id"])
        batch = supporter.supporter_run_assistance_batch(
            [session["device_id"] for session in sessions], {"type": "windows"}
        )
        self.assertEqual(batch["results"][0]["status"], "skipped")
        self.assertIn("paused", batch["results"][0]["reason"])
        self.assertEqual(batch["results"][1]["status"], "awaiting_device_approval")
        self.assertIsNone(devices[0].poll_device(device_token=sessions[0]["device_token"])["event"])
        action = devices[1].poll_device(device_token=sessions[1]["device_token"])["event"]
        devices[1].decide_assistance(sessions[1]["device_token"], action["request_id"], True)
        devices[1].publish_assistance_result(
            sessions[1]["device_token"], action["request_id"], {"windows": [{"title": "Unpaused PC"}]}
        )
        result = supporter.supporter_get_assistance_result(batch["results"][1]["request_id"])
        self.assertEqual(result["result"]["windows"][0]["title"], "Unpaused PC")
        for device, session in zip(devices, sessions):
            device.end_device_session(session["device_token"])

    def test_parallel_batch_keeps_results_labeled_by_computer(self):
        state = RelayState("owner-token-for-test", "Kevin")
        url = self._start_relay(state)
        supporter = RelayClient(url, supporter_token="owner-token-for-test")
        first = RelayClient(url)
        second = RelayClient(url)
        sessions = []
        for label in ("A computer", "B computer"):
            pairing = first.start_pairing(type("Game", (), {"id": label, "name": label})(), session_mode="assistance", device_label=label)
            supporter.supporter_pair(pairing["pairing_code"])
            event = first.poll_device(pairing_code=pairing["pairing_code"])["event"]
            token = secrets.token_urlsafe(32)
            first.decide_pairing(pairing["pairing_code"], event["request_id"], True, token,
                                 grants={"screen": True, "commands": False, "repair": False, "control": False})
            pairing["token"] = token
            sessions.append(pairing)
        batch = supporter.supporter_run_assistance_batch([item["device_id"] for item in sessions], {"type": "windows"}, parallel=True)
        self.assertEqual(batch["mode"], "parallel")
        self.assertEqual([item["device_label"] for item in batch["results"]], ["A computer", "B computer"])
        for index, session in enumerate(sessions):
            device = first if index == 0 else second
            event = device.poll_device(device_token=session["token"])["event"]
            device.decide_assistance(session["token"], event["request_id"], True)
            device.publish_assistance_result(session["token"], event["request_id"], {"windows": [{"name": f"Window {index}"}]})
            result = supporter.supporter_get_assistance_result(batch["results"][index]["request_id"])
            self.assertEqual(result["result"]["windows"][0]["name"], f"Window {index}")
            device.end_device_session(session["token"])


if __name__ == "__main__":
    unittest.main()
