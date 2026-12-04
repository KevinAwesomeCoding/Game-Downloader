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
             "run_remote_command",
             "get_remote_assistance_result", "pause_remote_control", "end_remote_assistance"},
        )

    def test_remote_assistance_session_gates_each_action_and_expires_results(self):
        game = type("Game", (), {"id": "assist", "name": "Assist Game"})()
        pairing = self.device.start_pairing(game, session_mode="assistance")
        self.supporter.supporter_pair(pairing["pairing_code"])
        pair_event = self.device.poll_device(pairing_code=pairing["pairing_code"])["event"]
        token = secrets.token_urlsafe(32)
        self.device.decide_pairing(pairing["pairing_code"], pair_event["request_id"], True, token,
                                   grants={"screen": False, "commands": True, "control": True})
        with self.assertRaisesRegex(RuntimeError, "diagnostics-only session"):
            self.supporter.supporter_request_diagnostics(pairing["device_id"])
        with self.assertRaisesRegex(RuntimeError, "not a diagnostics-only session"):
            self.supporter.supporter_end_session(pairing["device_id"])
        with self.assertRaisesRegex(RuntimeError, "Screen sharing is not enabled"):
            self.supporter.supporter_list_windows(pairing["device_id"])
        input_request = self.supporter.supporter_input(pairing["device_id"], "key", key="ENTER")
        self.device.pause_assistance(token, paused=True)
        self.assertIsNone(self.device.poll_device(device_token=token)["event"])
        with self.assertRaisesRegex(RuntimeError, "expired"):
            self.supporter.supporter_get_assistance_result(input_request["request_id"])
        self.device.pause_assistance(token, paused=False)
        request = self.supporter.supporter_run_diagnostic(pairing["device_id"], "system_summary")
        event = self.device.poll_device(device_token=token)["event"]
        self.assertEqual(event["type"], "assistance_request")
        self.assertEqual(event["task"]["operation"], "system_summary")
        with self.assertRaisesRegex(RuntimeError, "not approved"):
            self.device.publish_assistance_result(token, request["request_id"], {"os": "Windows"})
        self.device.decide_assistance(token, request["request_id"], allow=True)
        self.device.publish_assistance_result(token, request["request_id"], {"os": "Windows"})
        self.assertEqual(self.supporter.supporter_get_assistance_result(request["request_id"]),
                         {"status": "ready", "result": {"os": "Windows"}})
        self.assertEqual(self.supporter.supporter_get_assistance_result(request["request_id"])["status"], "read")
        with self.assertRaisesRegex(RuntimeError, "not enabled"):
            self.supporter.supporter_run_diagnostic(pairing["device_id"], "arbitrary_shell")
        with self.assertRaisesRegex(RuntimeError, "not enabled|not enabled or the command is invalid"):
            self.supporter.supporter_run_command(pairing["device_id"], "Write-Output no-grant")


if __name__ == "__main__":
    unittest.main()
