import json
import os
import queue
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtWidgets import QApplication

from remote_support.personal_console import (
    LOCAL_SUPPORT_MODEL, ConsoleTarget, OpenCodeBridge, OpenCodeError, PersonalSupportConsole,
    build_support_plan_prompt,
    build_support_prompt, extract_device_results, parse_inventory_payload,
    permission_choice, prepare_support_console_workspace, select_support_model, support_console_config,
)


class PersonalSupportConsoleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_task_prompt_is_bound_to_selected_computer_ids_and_grants(self):
        targets = [ConsoleTarget("dev-a", "PAPA", {"screen": True, "repair": False})]
        prompt = build_support_prompt("Inspect the launch failure", targets)
        self.assertIn('"device_id": "dev-a"', prompt)
        self.assertIn('"repair": false', prompt)
        self.assertIn("explicit inventory", prompt)

    def test_tasks_require_one_to_ten_explicit_targets(self):
        with self.assertRaises(ValueError):
            build_support_prompt("check it", [])
        with self.assertRaises(ValueError):
            build_support_prompt("check it", [ConsoleTarget(str(i), str(i), {}) for i in range(11)])

    def test_empty_task_rejected(self):
        with self.assertRaises(ValueError):
            build_support_prompt("  ", [ConsoleTarget("dev-a", "PAPA", {})])

    def test_game_operations_are_limited_to_the_catalog_api(self):
        prompt = build_support_prompt("Install Stardew Valley", [ConsoleTarget("dev-a", "PAPA", {"repair": True})])
        self.assertIn("task type game", prompt)
        self.assertIn("matching operation/game_id/query", prompt)
        self.assertIn("accepts no paths or shell text", prompt)
        self.assertIn("requires the owner's repair grant", prompt)

    def test_review_plan_is_per_target_and_does_not_request_tools(self):
        prompt = build_support_plan_prompt(
            "Install Puzzle Game",
            [ConsoleTarget("dev-a", "PAPA", {"repair": True}),
             ConsoleTarget("dev-b", "Friend PC", {"repair": False})],
        )
        self.assertIn('"device_id": "dev-a"', prompt)
        self.assertIn('"device_id": "dev-b"', prompt)
        self.assertIn("Do not call tools", prompt)
        self.assertIn("no action has run", prompt)

    def test_permission_choice_uses_nested_acp_response_and_only_one_time_options(self):
        params = {"options": [
            {"optionId": "once", "kind": "allow_once"},
            {"optionId": "always", "kind": "allow_always"},
            {"optionId": "reject", "kind": "reject_once"},
        ]}
        self.assertEqual(permission_choice(params, True), {
            "outcome": {"outcome": "selected", "optionId": "once"},
        })
        self.assertEqual(permission_choice(params, False), {
            "outcome": {"outcome": "selected", "optionId": "reject"},
        })
        self.assertEqual(permission_choice({"options": []}, True), {
            "outcome": {"outcome": "cancelled"},
        })

    def test_acp_rpc_answers_permission_request_even_when_ids_collide(self):
        class Pipe:
            def __init__(self):
                self.writes = []
            def write(self, value): self.writes.append(value)
            def flush(self): pass

        class Process:
            def __init__(self):
                self.stdin = Pipe()
            def poll(self): return None

        bridge = OpenCodeBridge()
        bridge.process = Process()
        bridge._incoming.put({"jsonrpc": "2.0", "id": 1, "method": "session/request_permission",
                              "params": {"options": [{"optionId": "allow-once", "kind": "allow_once"}]}})
        bridge._incoming.put({"jsonrpc": "2.0", "id": 1, "result": {"stopReason": "end_turn"}})
        result = bridge._rpc("session/prompt", {}, permission_handler=lambda params: permission_choice(params, True))
        self.assertEqual(result, {"stopReason": "end_turn"})
        replies = [json.loads(message) for message in bridge.process.stdin.writes]
        self.assertEqual(replies[-1]["id"], 1)
        self.assertEqual(replies[-1]["result"], {
            "outcome": {"outcome": "selected", "optionId": "allow-once"},
        })

    def test_acp_rpc_timeout_is_enforced_without_waiting_on_stdout(self):
        class Pipe:
            def write(self, value): pass
            def flush(self): pass

        class Process:
            stdin = Pipe()
            def poll(self): return None

        bridge = OpenCodeBridge(timeout=0.02)
        bridge.process = Process()
        with self.assertRaisesRegex(OpenCodeError, "stopped responding"):
            bridge._rpc("session/prompt", {})

    def test_console_workspace_policy_is_isolated_and_fails_closed(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            workspace = prepare_support_console_workspace(folder)
            with open(workspace + "\\opencode.json", encoding="utf-8") as stream:
                config = json.load(stream)
        self.assertEqual(config["agent"]["support_plan"]["permission"], {"*": "deny"})
        self.assertEqual(config["agent"]["support_execute"]["permission"]["*"] , "deny")
        self.assertEqual(config["agent"]["support_execute"]["permission"]["mcp_game_installer_support_*"] , "ask")

    def test_opencode_mcp_permissions_match_normalized_hyphenated_server_name(self):
        config = support_console_config()
        inventory = config["agent"]["support_inventory"]["permission"]
        execution = config["agent"]["support_execute"]["permission"]
        self.assertEqual(inventory["game-installer-support_list_join_requests"], "allow")
        self.assertEqual(inventory["game-installer-support_list_devices"], "allow")
        self.assertEqual(inventory["execute"], "allow")
        self.assertEqual(execution["game-installer-support_*"], "ask")
        self.assertEqual(execution["execute"], "ask")

    def test_support_model_requires_the_verified_loopback_model(self):
        options = [
            {"value": "opencode/deepseek-v4.1-flash-free", "name": "Hosted DeepSeek"},
            {"value": "freepi-official/deepseek-v4.1-flash", "name": "Freepi DeepSeek"},
            {"value": LOCAL_SUPPORT_MODEL, "name": "Local Qwen"},
        ]
        self.assertEqual(select_support_model(options), options[-1])
        self.assertIsNone(select_support_model(options[:2]))

    def test_device_result_extraction_handles_mcp_json_content(self):
        result = extract_device_results([{"type": "content", "content": {"type": "text", "text":
            '{"results":[{"device_id":"dev-a","status":"ready","result":{"status":"queued"}}]}'}}])
        self.assertEqual(result["dev-a"]["status"], "ready")

    def test_live_activity_lanes_track_each_target_and_keep_terminal_results(self):
        class FakeBridge:
            directory = ""
            session_id = None
            def close(self): pass

        console = PersonalSupportConsole(bridge_factory=FakeBridge)
        targets = [ConsoleTarget("dev-a", "PAPA", {"repair": True}),
                   ConsoleTarget("dev-b", "Friend PC", {"repair": True})]
        console._start_lanes(targets, "Planning")
        console._on_acp_update({"params": {"update": {
            "sessionUpdate": "tool_call", "status": "in_progress", "title": "Install game",
            "rawInput": {"device_ids": ["dev-a", "dev-b"], "task": {"type": "game"}},
        }}})
        self.assertIn("Install game", console.lane_items["dev-a"].text())
        self.assertIn("Install game", console.lane_items["dev-b"].text())
        console._on_acp_update({"params": {"update": {
            "sessionUpdate": "tool_call_update", "status": "completed", "title": "Batch result",
            "rawOutput": {"results": [
                {"device_id": "dev-a", "status": "ready", "result": {"status": "queued"}},
                {"device_id": "dev-b", "status": "skipped", "reason": "paused"},
            ]},
        }}})
        console._finish_lanes()
        self.assertIn("ready", console.lane_items["dev-a"].text())
        self.assertIn("skipped", console.lane_items["dev-b"].text())
        console.close()

    def test_bridge_rejects_requests_before_connect(self):
        bridge = OpenCodeBridge()
        with self.assertRaises(OpenCodeError):
            bridge.prompt("not sent")

    def test_inventory_parser_ignores_tool_activity_braces_after_json(self):
        payload = parse_inventory_payload(
            '```json\n{"requests":[],"devices":[{"device_id":"d1"}]}\n```\n'
            'Activity\n[tool call · complete] {"arguments": {}}'
        )
        self.assertEqual(payload, {"requests": [], "devices": [{"device_id": "d1"}]})

    def test_inventory_parser_rejects_incomplete_model_output(self):
        self.assertIsNone(parse_inventory_payload('{"requests":[]}'))


if __name__ == "__main__":
    unittest.main()
