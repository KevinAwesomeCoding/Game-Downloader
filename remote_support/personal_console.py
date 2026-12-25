"""Personal remote-support console backed by the user's OpenCode install.

The console never reads OpenCode OAuth files. It starts a loopback-only
OpenCode server, which loads the user's configured MCP connection itself.
"""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass

from PyQt6.QtCore import QThread, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QMessageBox, QPushButton, QPlainTextEdit, QTabWidget, QVBoxLayout, QWidget,
)


SUPPORT_CONSOLE_AGENTS = {
    "support_inventory": {
        "description": "Read the support waiting room and active session inventory only.",
        "mode": "primary",
        "permission": {
            "*": "deny",
            "mcp_game_installer_support_list_join_requests": "allow",
            "mcp_game_installer_support_list_devices": "allow",
            "game_installer_support_list_join_requests": "allow",
            "game_installer_support_list_devices": "allow",
            "game-installer-support_list_join_requests": "allow",
            "game-installer-support_list_devices": "allow",
            # OpenCode can expose MCP servers through Code Mode's execute tool.
            # Nested MCP calls still pass through the exact allow/deny rules above.
            "execute": "allow",
        },
    },
    "support_plan": {
        "description": "Prepare a per-computer support plan without using tools.",
        "mode": "primary",
        "permission": {"*": "deny"},
    },
    "support_execute": {
        "description": "Run a user-reviewed task using only the support MCP tools.",
        "mode": "primary",
        "permission": {
            "*": "deny",
            "mcp_game_installer_support_*": "ask",
            "game_installer_support_*": "ask",
            "game-installer-support_*": "ask",
            # The code-mode wrapper is reviewed before its nested support calls.
            "execute": "ask",
        },
    },
}

LOCAL_SUPPORT_MODEL = "qwen-local/qwen3-coder-30b-heretic-q4"


def select_support_model(model_options):
    """Select only the verified loopback model for sessions containing device data."""
    for option in model_options or []:
        if isinstance(option, dict) and option.get("value") == LOCAL_SUPPORT_MODEL:
            return option
    return None


def support_console_config():
    """Return the isolated OpenCode policy used by the support console."""
    return {"$schema": "https://opencode.ai/config.json", "agent": SUPPORT_CONSOLE_AGENTS}


def prepare_support_console_workspace(directory=None):
    """Create the app-owned OpenCode project config without touching user config."""
    if directory is None:
        root = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or os.path.expanduser("~")
        directory = os.path.join(root, "GameInstaller", "SupportConsoleOpenCode")
    directory = os.path.abspath(os.fspath(directory))
    os.makedirs(directory, exist_ok=True)
    config_path = os.path.join(directory, "opencode.json")
    data = json.dumps(support_console_config(), indent=2) + "\n"
    descriptor, temporary_path = tempfile.mkstemp(prefix=".opencode-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as config_file:
            config_file.write(data)
        os.replace(temporary_path, config_path)
    finally:
        try:
            os.unlink(temporary_path)
        except FileNotFoundError:
            pass
    return directory


def permission_choice(params, allow):
    """Choose only an advertised one-time permission option; never persist it."""
    options = params.get("options") if isinstance(params, dict) else None
    options = options if isinstance(options, list) else []
    accepted_kinds = {"allow_once", "allow-once"}
    rejected_kinds = {"reject_once", "reject-once"}
    for option in options:
        if not isinstance(option, dict):
            continue
        kind = str(option.get("kind", "")).lower()
        if allow and kind in accepted_kinds and option.get("optionId"):
            return {"outcome": {"outcome": "selected", "optionId": str(option["optionId"])} }
        if not allow and kind in rejected_kinds and option.get("optionId"):
            return {"outcome": {"outcome": "selected", "optionId": str(option["optionId"])} }
    return {"outcome": {"outcome": "cancelled"}}


class OpenCodeError(RuntimeError):
    pass


class OpenCodeBridge:
    """ACP client for a private OpenCode process using the user's config."""

    def __init__(self, *, executable="opencode", directory=None, timeout=120):
        self.executable = executable
        self.directory = directory
        self.timeout = timeout
        self.process = None
        self._rpc_id = 0
        self._incoming = queue.Queue()
        self._reader_thread = None
        self.session_id = None
        self.model = None
        self.model_name = "OpenCode default model"
        self.events = []
        self.version = "unknown"
        self.config_options = []
        self.available_modes = []
        self.current_mode = None
        self._lock = threading.RLock()

    def _send(self, message):
        if not self.process or self.process.poll() is not None:
            raise OpenCodeError("OpenCode ACP process is not running.")
        try:
            self.process.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
            self.process.stdin.flush()
        except (OSError, BrokenPipeError) as exc:
            raise OpenCodeError("Could not write to the OpenCode ACP process.") from exc

    @staticmethod
    def _read_messages(process, incoming):
        try:
            for line in process.stdout:
                try:
                    message = json.loads(line)
                except json.JSONDecodeError:
                    incoming.put({"_acp_parse_error": True})
                    continue
                incoming.put(message)
        finally:
            incoming.put(None)

    def _rpc(self, method, params, *, on_event=None, permission_handler=None):
        with self._lock:
            self._rpc_id += 1
            request_id = self._rpc_id
            deadline = time.monotonic() + max(0.01, float(self.timeout))
            self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
            while True:
                try:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise queue.Empty
                    message = self._incoming.get(timeout=remaining)
                except queue.Empty as exc:
                    raise OpenCodeError("OpenCode stopped responding before the request completed.") from exc
                if message is None:
                    raise OpenCodeError("OpenCode closed the ACP connection.")
                if message.get("_acp_parse_error"):
                    raise OpenCodeError("OpenCode returned invalid ACP data.")
                if message.get("method"):
                    self.events.append(message)
                    if message.get("id") is not None:
                        try:
                            if message.get("method") == "session/request_permission" and permission_handler:
                                result = permission_handler(message.get("params") or {})
                            else:
                                result = permission_choice(message.get("params") or {}, allow=False)
                        except Exception:
                            result = permission_choice(message.get("params") or {}, allow=False)
                        self._send({"jsonrpc": "2.0", "id": message["id"], "result": result})
                    elif on_event:
                        on_event(message)
                    continue
                if message.get("id") == request_id:
                    if "error" in message:
                        detail = (message.get("error") or {}).get("message", "OpenCode request failed")
                        raise OpenCodeError(str(detail)[:300])
                    return message.get("result") or {}

    def connect(self):
        if self.process and self.process.poll() is None and self.session_id:
            return {"healthy": True, "version": self.version,
                    "support_mcp": "available through OpenCode; verify on refresh",
                    "model": self.model_name}
        executable = shutil.which(self.executable)
        if os.name == "nt" and executable:
            # npm's PowerShell/cmd wrappers detach the ACP process. Prefer the
            # package's native executable so closing this console closes ACP.
            from pathlib import Path
            candidate = Path(executable).parent / "node_modules" / "opencode-ai" / "bin" / "opencode.exe"
            if candidate.is_file():
                executable = str(candidate)
        if not executable:
            raise OpenCodeError("OpenCode CLI was not found. Install it or add it to PATH.")
        self.directory = prepare_support_console_workspace(self.directory)
        args = [executable, "acp"]
        self.process = subprocess.Popen(
            args, cwd=self.directory, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._incoming = queue.Queue()
        self._reader_thread = threading.Thread(
            target=self._read_messages, args=(self.process, self._incoming),
            name="GameInstaller-OpenCode-ACP-reader", daemon=True,
        )
        self._reader_thread.start()
        initialized = self._rpc("initialize", {
            "protocolVersion": 1,
            "clientInfo": {"name": "Game Installer Support Console", "version": "0.1"},
            "clientCapabilities": {"mcp": {"http": True, "sse": False}},
        })
        self.version = (initialized.get("agentInfo") or {}).get("version", "unknown")
        session = self._rpc("session/new", {
            "cwd": self.directory,
            "mcpServers": [],
        })
        self.session_id = session.get("sessionId")
        if not self.session_id:
            self.close()
            raise OpenCodeError("OpenCode did not create a console session.")
        self.config_options = list(session.get("configOptions") or [])
        self.available_modes = list((session.get("modes") or {}).get("availableModes") or [])
        self.current_mode = (session.get("modes") or {}).get("currentModeId")
        model_options = next((item.get("options", []) for item in session.get("configOptions", [])
                              if item.get("id") == "model"), [])
        preferred = select_support_model(model_options)
        if preferred:
            self._rpc("session/set_config_option", {
                "sessionId": self.session_id, "configId": "model", "value": preferred["value"],
            })
            self.model = preferred["value"]
            self.model_name = preferred.get("name", preferred["value"])
        else:
            self.close()
            raise OpenCodeError(
                "The support console needs the local Qwen model "
                f"({LOCAL_SUPPORT_MODEL}) so remote computer data stays on this PC. "
                "No hosted model was selected."
            )
        return {"healthy": True, "version": self.version,
                "support_mcp": "available through OpenCode; verify on refresh",
                "model": self.model_name}

    def prompt(self, prompt, *, system=None, on_event=None, permission_handler=None):
        if not self.session_id:
            raise OpenCodeError("Connect to OpenCode before sending a task.")
        with self._lock:
            self.events.clear()
            blocks = []
            if system:
                blocks.append({"type": "text", "text": str(system),
                               "annotations": {"audience": ["assistant"]}})
            blocks.append({"type": "text", "text": str(prompt)})
            result = self._rpc("session/prompt", {"sessionId": self.session_id, "prompt": blocks},
                               on_event=on_event, permission_handler=permission_handler)
            return {"events": list(self.events), "result": result}

    def set_mode(self, mode_id):
        if not self.session_id:
            raise OpenCodeError("Connect to OpenCode before changing the support mode.")
        available = {str(item.get("id")) for item in self.available_modes if isinstance(item, dict)}
        if str(mode_id) in available:
            self._rpc("session/set_mode", {"sessionId": self.session_id, "modeId": str(mode_id)})
        else:
            options = next((item.get("options", []) for item in self.config_options
                            if item.get("id") == "mode"), [])
            if str(mode_id) not in {str(item.get("value")) for item in options if isinstance(item, dict)}:
                raise OpenCodeError(f"OpenCode did not load the required {mode_id} support policy.")
            self._rpc("session/set_config_option", {
                "sessionId": self.session_id, "configId": "mode", "value": str(mode_id),
            })
        self.current_mode = str(mode_id)

    def close(self):
        process, self.process = self.process, None
        self.session_id = None
        if process and process.poll() is None:
            try:
                process.stdin.close()
            except (OSError, AttributeError):
                pass
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
        reader, self._reader_thread = self._reader_thread, None
        if reader and reader is not threading.current_thread():
            reader.join(timeout=1)


@dataclass
class ConsoleTarget:
    device_id: str
    label: str
    grants: dict
    paused: bool = False
    session_mode: str = "assistance"


def build_support_prompt(task, targets):
    """Bound the request to an explicit per-session target selection."""
    ids = [str(item.device_id) for item in targets]
    if not ids or len(ids) > 10:
        raise ValueError("Select between one and ten active computers.")
    if not str(task).strip():
        raise ValueError("Describe the task first.")
    inventory = [{"device_id": t.device_id, "computer": t.label,
                  "grants": t.grants, "paused": bool(t.paused)} for t in targets]
    return (
        "You are the task planner for a multi-computer remote support console.\n"
        "Use only the game-installer-support MCP tools. Never use local shell, filesystem, "
        "browser, or desktop tools on the supporter computer. Never target a device outside "
        "the explicit inventory below. First inspect each selected host's grants and paused "
        "state, then make an independent plan per host. If the user's request requires an "
        "action, use only capabilities already granted and the existing MCP actions. "
        "For catalog search, availability, install, update, launch, or status requests, use "
        "run_remote_assistance_batch with task type game and its matching operation/game_id/query. "
        "This API is catalog-scoped, requires the owner's repair grant, and accepts no paths "
        "or shell text. Never substitute shell or mouse/keyboard actions for a game API task. "
        "For the same independent action across computers, use one batch call and enable "
        "parallel only when those actions do not conflict. For different plans or catalog IDs, "
        "make separate calls and keep each result attached to its device_id. Keep failures "
        "isolated per host.\n\n"
        f"Selected inventory JSON: {json.dumps(inventory, ensure_ascii=False)}\n"
        f"User task: {str(task).strip()}\n\n"
        "Return a concise per-computer plan and use run_remote_assistance_batch only when "
        "the requested operation maps cleanly to an existing MCP task. Do not issue a "
        "command unless the selected device has the repair grant. Return one independent "
        "JSON result per selected device with device_id, plan, status, action, result, and "
        "error fields. A failure or denial on one computer must not hide other results."
    )


def build_support_plan_prompt(task, targets):
    ids = [str(item.device_id) for item in targets]
    if not ids or len(ids) > 10:
        raise ValueError("Select between one and ten active computers.")
    if not str(task).strip():
        raise ValueError("Describe the task first.")
    inventory = [{"device_id": target.device_id, "computer": target.label,
                  "grants": target.grants, "paused": bool(target.paused),
                  "session_mode": target.session_mode} for target in targets]
    return (
        "Prepare the task plan only. Do not call tools, start sessions, send any action, "
        "or claim that a check was performed. The selected computer inventory and grants "
        "are provided below. Write a separate short plan for each target, state which "
        "granted capabilities it needs, and call out anything unknown that must be "
        "inspected after the supporter approves execution. Skip paused or diagnostics-only "
        "targets and explain why. Prefer the structured Game Installer API for catalog, "
        "install, update, launch, and status work. Do not put commands in the plan unless "
        "the target has repair=true; describe the intended effect, not a command to run.\n\n"
        f"Selected inventory JSON: {json.dumps(inventory, ensure_ascii=False)}\n"
        f"User task: {str(task).strip()}\n\n"
        "Return a concise plan with one section per device_id and an explicit list of "
        "planned tool classes. This is a proposal for supporter review; no action has run."
    )


def extract_device_results(value):
    """Find result rows from nested MCP tool output without inventing missing rows."""
    found = {}

    def visit(node):
        if isinstance(node, str):
            try:
                visit(json.loads(node))
            except (json.JSONDecodeError, TypeError):
                return
        elif isinstance(node, list):
            for item in node:
                visit(item)
        elif isinstance(node, dict):
            ident = node.get("device_id")
            if ident is not None and any(key in node for key in ("status", "reason", "error", "result")):
                details = {key: node[key] for key in ("status", "reason", "error", "result") if key in node}
                found[str(ident)] = details
            for child in node.values():
                visit(child)

    visit(value)
    return found


def parse_inventory_payload(text):
    """Find a JSON object containing both MCP inventory arrays in model text."""
    decoder = json.JSONDecoder()
    text = str(text or "")
    offset = 0
    while True:
        start = text.find("{", offset)
        if start < 0:
            return None
        try:
            value, _end = decoder.raw_decode(text[start:])
        except json.JSONDecodeError:
            offset = start + 1
            continue
        if (isinstance(value, dict) and isinstance(value.get("requests"), list)
                and isinstance(value.get("devices"), list)):
            return value
        offset = start + 1


class _ConsoleJob(QThread):
    ready = pyqtSignal(object)
    failed = pyqtSignal(str)
    progress = pyqtSignal(object)

    def __init__(self, operation, *args, stream=False, **kwargs):
        super().__init__()
        self.operation, self.args, self.kwargs = operation, args, kwargs
        self.stream = stream

    def run(self):
        try:
            if self.stream:
                value = self.operation(*self.args, on_progress=self.progress.emit, **self.kwargs)
            else:
                value = self.operation(*self.args, **self.kwargs)
            self.ready.emit(value)
        except Exception as exc:
            self.failed.emit(str(exc))


class TaskPlanReviewDialog(QDialog):
    def __init__(self, plan, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Review per-computer plan")
        self.resize(720, 520)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("No remote actions have run yet. Review the plan before continuing."))
        self.plan = QPlainTextEdit(str(plan))
        self.plan.setReadOnly(True)
        layout.addWidget(self.plan, 1)
        buttons = QDialogButtonBox()
        self.run_button = buttons.addButton("Run this plan", QDialogButtonBox.ButtonRole.AcceptRole)
        self.cancel_button = buttons.addButton("Cancel", QDialogButtonBox.ButtonRole.RejectRole)
        self.run_button.clicked.connect(self.accept)
        self.cancel_button.clicked.connect(self.reject)
        layout.addWidget(buttons)


class PersonalSupportConsole(QDialog):
    """Single-user queue, session overview, and OpenCode task surface."""

    acp_update = pyqtSignal(object)
    permission_requested = pyqtSignal(object, object)

    def __init__(self, parent=None, *, bridge_factory=OpenCodeBridge):
        super().__init__(parent)
        self.setWindowTitle("Remote Support Console")
        self.resize(900, 680)
        self.bridge_factory = bridge_factory
        self.bridge = bridge_factory()
        self.session_id = None
        self.targets = {}
        self.queue_requests = {}
        self.jobs = []
        self.lane_items = {}
        self.completed_device_ids = set()
        self.task_targets = {}
        self.task_text = ""
        self.task_plan = ""
        self._closing = False
        self._permission_lock = threading.RLock()
        self._pending_permissions = {}
        self.acp_update.connect(self._on_acp_update)
        self.permission_requested.connect(self._show_tool_permission)
        root = QVBoxLayout(self)
        self.connection = QLabel("OpenCode not connected")
        root.addWidget(self.connection)
        self.tabs = QTabWidget()
        self.queue = QListWidget()
        self.sessions = QListWidget()
        self.tabs.addTab(self.queue, "Waiting room")
        self.tabs.addTab(self.sessions, "Active computers")
        root.addWidget(self.tabs, 1)
        actions = QHBoxLayout()
        self.connect_button = QPushButton("Connect to OpenCode")
        self.connect_button.clicked.connect(self._connect)
        actions.addWidget(self.connect_button)
        self.refresh_button = QPushButton("Refresh queue and sessions")
        self.refresh_button.clicked.connect(self._refresh)
        self.refresh_button.setEnabled(False)
        actions.addWidget(self.refresh_button)
        self.accept_button = QPushButton("Accept selected")
        self.accept_button.clicked.connect(lambda: self._queue_action("accept"))
        self.deny_button = QPushButton("Deny selected")
        self.deny_button.clicked.connect(lambda: self._queue_action("deny"))
        self.pause_button = QPushButton("Pause selected")
        self.pause_button.clicked.connect(lambda: self._session_action("pause"))
        self.disconnect_button = QPushButton("Disconnect selected")
        self.disconnect_button.clicked.connect(lambda: self._session_action("disconnect"))
        actions.addWidget(self.accept_button)
        actions.addWidget(self.deny_button)
        actions.addWidget(self.pause_button)
        actions.addWidget(self.disconnect_button)
        root.addLayout(actions)
        root.addWidget(QLabel("Task for selected active computers (OpenCode plans per computer):"))
        self.task = QPlainTextEdit()
        self.task.setPlaceholderText("Example: Find why the game fails to launch and report evidence before trying a fix.")
        self.task.setMaximumHeight(90)
        root.addWidget(self.task)
        target_row = QHBoxLayout()
        self.target_list = QListWidget()
        self.target_list.setMaximumHeight(100)
        target_row.addWidget(self.target_list, 1)
        self.submit_button = QPushButton("Plan and run task")
        self.submit_button.setEnabled(False)
        self.submit_button.clicked.connect(self._submit_task)
        target_row.addWidget(self.submit_button)
        root.addLayout(target_row)
        self.activity = QPlainTextEdit()
        self.activity.setReadOnly(True)
        self.activity.setPlaceholderText("Per-computer activity and results appear here.")
        root.addWidget(self.activity, 1)
        root.addWidget(QLabel("Live per-computer activity"))
        self.activity_lanes = QListWidget()
        self.activity_lanes.setMaximumHeight(150)
        root.addWidget(self.activity_lanes)
        close = QPushButton("Close console")
        close.clicked.connect(self.close)
        root.addWidget(close)

    def _job(self, operation, *args, done=None, stream=False, **kwargs):
        job = _ConsoleJob(operation, *args, stream=stream, **kwargs)
        self.jobs.append(job)
        if done:
            job.ready.connect(done)
        if stream:
            job.progress.connect(self._on_acp_update)
        job.failed.connect(lambda message: self._show_error(message))
        job.finished.connect(lambda: self.jobs.remove(job) if job in self.jobs else None)
        job.start()

    def _show_error(self, message):
        self.connection.setText("Console error: " + message)

    def _wait_for_tool_permission(self, params):
        state = {"event": threading.Event(), "result": permission_choice(params, allow=False)}
        with self._permission_lock:
            if self._closing:
                return state["result"]
            self._pending_permissions[id(state)] = state
        self.permission_requested.emit(params, state)
        state["event"].wait(180)
        with self._permission_lock:
            self._pending_permissions.pop(id(state), None)
        return state["result"]

    def _show_tool_permission(self, params, state):
        if self._closing or state["event"].is_set():
            state["result"] = permission_choice(params, allow=False)
            state["event"].set()
            return
        tool_call = params.get("toolCall") if isinstance(params, dict) else {}
        tool_call = tool_call if isinstance(tool_call, dict) else {}
        title = str(tool_call.get("title") or tool_call.get("name") or "OpenCode support tool")
        raw_input = tool_call.get("rawInput", tool_call.get("arguments", {}))
        detail = json.dumps(raw_input, ensure_ascii=False, indent=2)[:12000]
        allow_available = any(
            isinstance(option, dict) and str(option.get("kind", "")).lower() in {"allow_once", "allow-once"}
            for option in (params.get("options") or [])
        )
        box = QMessageBox(self)
        box.setWindowTitle("Review support action")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText("OpenCode is requesting permission to call this support tool once:")
        box.setInformativeText(title)
        box.setDetailedText(detail or "No arguments were supplied.")
        box.setTextFormat(Qt.TextFormat.PlainText)
        allow_button = None
        if allow_available:
            allow_button = box.addButton("Allow once", QMessageBox.ButtonRole.AcceptRole)
        reject_button = box.addButton("Reject", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        allow = allow_button is not None and box.clickedButton() is allow_button
        state["result"] = permission_choice(params, allow=allow)
        state["event"].set()

    def _set_lane(self, device_id, status, detail=""):
        item = self.lane_items.get(str(device_id))
        if item is None:
            return
        label = self.task_targets.get(str(device_id))
        name = label.label if label else str(device_id)
        suffix = f" — {detail}" if detail else ""
        item.setText(f"{name}: {status}{suffix}")

    def _start_lanes(self, targets, status):
        self.activity_lanes.clear()
        self.lane_items.clear()
        self.completed_device_ids.clear()
        self.task_targets = {target.device_id: target for target in targets}
        for target in targets:
            item = QListWidgetItem()
            self.activity_lanes.addItem(item)
            self.lane_items[target.device_id] = item
            self._set_lane(target.device_id, status)

    def _on_acp_update(self, message):
        if not isinstance(message, dict):
            return
        update = (message.get("params") or {}).get("update") or {}
        kind = update.get("sessionUpdate")
        if kind not in {"tool_call", "tool_call_update"}:
            return
        title = str(update.get("title") or "Support tool")
        status = str(update.get("status") or "running")
        raw_input = update.get("rawInput", update.get("arguments", {}))
        encoded = json.dumps(raw_input, ensure_ascii=False, default=str)
        details = extract_device_results(update.get("rawOutput"))
        if not details:
            details = extract_device_results(update.get("content", []))
        for device_id, result in details.items():
            state = str(result.get("status") or "result returned")
            extra = result.get("reason") or result.get("error") or result.get("result")
            self._set_lane(device_id, state, str(extra)[:500] if extra else title)
            if state.lower() in {"ready", "rejected", "skipped", "failed", "completed", "error"}:
                self.completed_device_ids.add(device_id)
        if details:
            return
        for device_id, target in self.task_targets.items():
            if device_id in encoded or len(self.task_targets) == 1:
                self._set_lane(device_id, f"{status}: {title}", encoded[:800])

    def _connect(self):
        self.connect_button.setEnabled(False)
        self.connection.setText("Connecting to local OpenCode server…")
        self._job(self.bridge.connect, done=self._connected)

    def _connected(self, status):
        state = status.get("support_mcp", "missing")
        self.connection.setText(f"OpenCode {status.get('version')} · game-installer-support: {state} · localhost only")
        self.refresh_button.setEnabled(True)
        self.submit_button.setEnabled(True)
        self.connection.setText(self.connection.text() + f" · model: {status.get('model', 'default')}")
        self._refresh()

    def _request_text(self, prompt, *, mode="support_execute", on_progress=None, bridge=None):
        system = (
            "You are operating a personal remote support console. Use only the "
            "game-installer-support MCP tools for remote hosts. Do not run commands "
            "or access local files on the supporter machine. Return compact JSON where requested."
        )
        bridge = bridge or self.bridge
        bridge.set_mode(mode)
        response = bridge.prompt(
            prompt, system=system, on_event=on_progress,
            permission_handler=self._wait_for_tool_permission,
        )
        answer_chunks = []
        activity_lines = []
        for event in response.get("events", []):
            update = (event.get("params") or {}).get("update") or {}
            kind = update.get("sessionUpdate")
            if kind == "agent_message_chunk":
                content = update.get("content") or {}
                if content.get("type") == "text" and content.get("text"):
                    answer_chunks.append(str(content["text"]))
            elif kind in {"tool_call", "tool_call_update"}:
                title = str(update.get("title") or "OpenCode tool")
                status = update.get("status") or "running"
                activity_lines.append(f"[{title} · {status}]")
                for content in update.get("content", []) if isinstance(update.get("content"), list) else []:
                    if isinstance(content, dict) and content.get("type") == "content" and content.get("content", {}).get("type") == "text":
                        activity_lines.append(str(content["content"].get("text", "")))
            elif kind == "plan" and update.get("entries"):
                activity_lines.append("OpenCode updated the per-computer plan.")
        answer = "".join(answer_chunks).strip()
        if not answer and not activity_lines:
            stop = (response.get("result") or {}).get("stopReason", "unknown")
            answer = f"OpenCode finished with status: {stop}. No readable text or tool activity was returned."
        if answer and activity_lines:
            return answer + "\n\nActivity\n" + "\n".join(activity_lines)
        return answer or "\n".join(activity_lines)

    def _request_control_text(self, prompt, *, on_progress=None):
        """Use a separate ACP process so Pause/Disconnect can run during a task."""
        bridge = self.bridge_factory()
        bridge.directory = self.bridge.directory
        try:
            bridge.connect()
            return self._request_text(prompt, mode="support_execute",
                                      on_progress=on_progress, bridge=bridge)
        finally:
            bridge.close()

    def _refresh(self):
        if not self.bridge.session_id:
            return
        self.refresh_button.setEnabled(False)
        self._job(self._request_text,
                  "Use game-installer-support tools list_join_requests and list_devices. "
                  "Return the exact tool results as compact JSON with keys requests and devices. "
                  "Do not accept, deny, or send actions.", mode="support_inventory",
                  done=self._show_inventory, stream=True)

    def _show_inventory(self, text):
        self.refresh_button.setEnabled(True)
        self.activity.setPlainText(text)
        # OpenCode's model may add formatting. Keep the raw result visible when
        # it does not return the requested JSON; do not invent queue entries.
        data = parse_inventory_payload(text)
        if data is None:
            self.queue.clear(); self.sessions.clear(); self.target_list.clear()
            self.connection.setText("OpenCode responded, but did not return parseable session lists. See activity output.")
            return
        self.queue.clear(); self.sessions.clear(); self.target_list.clear(); self.targets.clear(); self.queue_requests.clear()
        for request in data.get("requests", []):
            ident = request.get("device_id", "")
            if not ident:
                continue
            self.queue_requests[str(ident)] = request
            label = " · ".join(str(request.get(k) or "") for k in ("person_name", "device_label", "game_name", "platform") if request.get(k))
            item = QListWidgetItem(f"{label} · expires {request.get('expires_at', 'unknown')}")
            item.setData(256, ident)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            self.queue.addItem(item)
        for device in data.get("devices", []):
            ident = str(device.get("device_id", ""))
            label = " · ".join(str(device.get(k) or "") for k in ("person_name", "device_label", "game_name") if device.get(k))
            status = "paused" if device.get("control_paused") else "active"
            grants = device.get("grants") or {}
            mode = str(device.get("session_mode", "assistance"))
            line = f"{label} · {device.get('platform', 'unknown')} · {mode} · {status} · access {', '.join(k for k,v in grants.items() if v) or 'none'}"
            self.sessions.addItem(QListWidgetItem(line))
            self.targets[ident] = ConsoleTarget(ident, label or ident, grants,
                                                bool(device.get("control_paused")), mode)
            target = QListWidgetItem(line)
            target.setData(256, ident)
            if mode == "assistance":
                target.setFlags(target.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                target.setCheckState(Qt.CheckState.Unchecked)
            else:
                target.setFlags(target.flags() & ~Qt.ItemFlag.ItemIsEnabled)
            self.target_list.addItem(target)

    def _selected(self, widget):
        return [widget.item(i).data(256) for i in range(widget.count())
                if widget.item(i).checkState().value == 2 and widget.item(i).data(256)]

    def _queue_action(self, action):
        ids = self._selected(self.queue)
        if not ids:
            QMessageBox.information(self, "Select requests", "Check one or more waiting computers first.")
            return
        if len(ids) > 10:
            QMessageBox.warning(self, "Batch limit", "Select at most ten requests at a time.")
            return
        action_text = "accept_join_requests" if action == "accept" else "deny_join_requests"
        if action == "accept":
            requests = [{"device_id": ident,
                         "requested_capabilities": (self.queue_requests.get(ident, {}).get("requested_capabilities") or {})}
                        for ident in ids]
            prompt = (f"Call game-installer-support tool {action_text} with exactly this requests array: "
                      f"{json.dumps(requests)}. Preserve each listed requested_capabilities value exactly. "
                      "Return each per-device result. Do not touch any other device.")
        else:
            prompt = (f"Call game-installer-support tool {action_text} for exactly these device IDs: "
                      f"{json.dumps(ids)}. Return each per-device result. Do not touch any other device.")
        labels = [ConsoleTarget(ident, str((self.queue_requests.get(ident) or {}).get("device_label") or ident), {})
                  for ident in ids]
        self._start_lanes(labels, "Queue action requested")
        self._job(self._request_control_text, prompt,
                  done=lambda text: (self.activity.setPlainText(text), self._finish_lanes(), self._refresh()), stream=True)

    def _session_action(self, action):
        ids = self._selected(self.target_list)
        if not ids:
            QMessageBox.information(self, "Select computers", "Check one or more active computers first.")
            return
        if action == "disconnect" and QMessageBox.question(
                self, "Disconnect computers", f"Disconnect {len(ids)} selected computer session(s)?") != QMessageBox.StandardButton.Yes:
            return
        if action == "pause":
            tools = {"pause_remote_control": ids}
        else:
            assistance = [ident for ident in ids if self.targets.get(ident) and self.targets[ident].session_mode == "assistance"]
            diagnostics = [ident for ident in ids if self.targets.get(ident) and self.targets[ident].session_mode == "diagnostics"]
            tools = {"end_remote_assistance": assistance, "end_diagnostics_session": diagnostics}
        calls = [f"call tool {tool} for exactly these IDs {json.dumps(device_ids)}"
                 for tool, device_ids in tools.items() if device_ids]
        prompt = ("; ".join(calls) + ". Return an independent result for every device; continue after any one failure.")
        self._start_lanes([self.targets[ident] for ident in ids if ident in self.targets],
                          "Session action requested")
        self._job(self._request_control_text, prompt,
                  done=lambda text: (self.activity.setPlainText(text), self._finish_lanes(), self._refresh()), stream=True)

    def _submit_task(self):
        ids = self._selected(self.target_list)
        if not ids:
            QMessageBox.information(self, "Select computers", "Check one or more active computers first.")
            return
        selected = [self.targets[i] for i in ids if i in self.targets]
        paused = [target for target in selected if target.paused]
        selected = [target for target in selected if not target.paused]
        if paused and QMessageBox.question(
                self, "Paused computers",
                f"{len(paused)} selected computer(s) are paused and will be skipped. Continue with the other selected computers?") != QMessageBox.StandardButton.Yes:
            return
        task = self.task.toPlainText().strip()
        try:
            prompt = build_support_plan_prompt(task, selected)
        except ValueError as exc:
            QMessageBox.warning(self, "Task", str(exc)); return
        self.task_text = task
        self.task_plan = ""
        self._start_lanes(selected, "Preparing plan")
        self.activity.setPlainText("Preparing a per-computer plan. Planning mode has no tool access.")
        self.submit_button.setEnabled(False)
        self._job(self._request_text, prompt, mode="support_plan", done=self._review_plan, stream=True)

    def _review_plan(self, plan):
        self.submit_button.setEnabled(True)
        self.task_plan = str(plan or "").strip()
        self.activity.setPlainText("Proposed plan (no remote action has run):\n\n" + self.task_plan)
        for device_id in self.task_targets:
            self._set_lane(device_id, "Plan ready; waiting for review")
        dialog = TaskPlanReviewDialog(self.task_plan, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            for device_id in self.task_targets:
                self._set_lane(device_id, "Plan cancelled")
            return
        selected = list(self.task_targets.values())
        try:
            prompt = build_support_prompt(self.task_text, selected)
        except ValueError as exc:
            self._show_error(str(exc))
            return
        prompt += "\n\nSupporter-reviewed plan:\n" + self.task_plan
        prompt += "\nExecute the reviewed plan only within each listed target's grants."
        for device_id in self.task_targets:
            self._set_lane(device_id, "Running reviewed plan")
        self.activity.appendPlainText("\n\nExecution started after supporter approval. Support-tool calls require one-time review.")
        self.submit_button.setEnabled(False)
        self._job(self._request_text, prompt, mode="support_execute",
                  done=lambda text: (self.activity.setPlainText(text), self._finish_lanes(), self._refresh()),
                  stream=True)

    def _finish_lanes(self):
        for device_id in list(self.lane_items):
            if device_id not in self.completed_device_ids:
                self._set_lane(device_id, "OpenCode turn finished; no terminal device result observed")

    def closeEvent(self, event):
        self._closing = True
        with self._permission_lock:
            pending = list(self._pending_permissions.values())
            self._pending_permissions.clear()
        for state in pending:
            state["result"] = {"outcome": {"outcome": "cancelled"}}
            state["event"].set()
        self.bridge.close()
        for job in list(self.jobs):
            if job.isRunning():
                job.wait(5000)
        super().closeEvent(event)
