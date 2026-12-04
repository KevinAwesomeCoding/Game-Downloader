"""Private stdio bridge to the pinned WinReach MCP server.

The public Game Installer Worker remains the only network-facing MCP endpoint.
This client starts WinReach locally and only calls it after Game Installer's
existing per-command owner approval has succeeded. Screenshot and computer
input stay on the existing adapters because WinReach captures the whole virtual
desktop and cannot observe Game Installer's immediate local pause flag.
"""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path


WINREACH_VERSION = "0.2.1"
MAX_COMMAND_SECONDS = 35
MAX_COMMAND_OUTPUT_BYTES = 48 * 1024
_PROTOCOL_VERSION = "2025-06-18"


class WinReachUnavailable(RuntimeError):
    """The bundled or development WinReach runtime is unavailable."""


class WinReachError(RuntimeError):
    """WinReach could not complete a local MCP operation."""


def _runtime_paths():
    """Find the packaged WinReach runtime, or the pinned development package."""
    bundle_root = getattr(sys, "_MEIPASS", None)
    if bundle_root:
        base = Path(bundle_root) / "WinReach"
        node = base / "node.exe"
        cli = base / "node_modules" / "winreach-mcp" / "dist" / "src" / "cli.js"
        return node, cli

    base = Path(__file__).resolve().parent / "winreach"
    node = Path(os.environ.get("GAME_INSTALLER_WINREACH_NODE", "")) if os.environ.get("GAME_INSTALLER_WINREACH_NODE") else None
    node = node or Path(shutil.which("node.exe") or shutil.which("node") or "")
    cli = base / "node_modules" / "winreach-mcp" / "dist" / "src" / "cli.js"
    return node, cli


def runtime_available():
    node, cli = _runtime_paths()
    return bool(node and str(node) not in (".", "") and node.is_file() and cli.is_file())


class WinReachMcpClient:
    """Small single-process MCP stdio client for the approved command tool."""

    def __init__(self, *, node_path=None, cli_path=None, startup_timeout=12):
        resolved_node, resolved_cli = _runtime_paths()
        self.node_path = Path(node_path) if node_path else resolved_node
        self.cli_path = Path(cli_path) if cli_path else resolved_cli
        self.startup_timeout = startup_timeout
        self._process = None
        self._responses = queue.Queue()
        self._write_lock = threading.Lock()
        self._call_lock = threading.Lock()
        self._next_id = 1
        self._reader = None
        self._stderr_reader = None

    def _environment(self):
        env = os.environ.copy()
        # Do not inherit operator environment switches into this privileged
        # child. Its only enabled capability is PowerShell; audit is opt-in and
        # file transfer, screenshots, tunnels, and desktop input remain off.
        for key in tuple(env):
            if key.startswith("WINREACH_"):
                env.pop(key, None)
        env.update({
            "WINREACH_ALLOW_SCREENSHOT": "0",
            "WINREACH_ALLOW_COMPUTER_USE": "0",
            "WINREACH_AUDIT_LOG": "",
            "WINREACH_FILE_ROOT": "",
            "WINREACH_TIMEOUT_MS": str(MAX_COMMAND_SECONDS * 1000),
            "WINREACH_MAX_OUTPUT_BYTES": str(MAX_COMMAND_OUTPUT_BYTES),
        })
        return env

    def start(self):
        if self._process:
            if self._process.poll() is None:
                return
            self.close()
        self._responses = queue.Queue()
        if not self.node_path or not self.node_path.is_file():
            raise WinReachUnavailable("The bundled Node.js runtime is missing")
        if not self.cli_path or not self.cli_path.is_file():
            raise WinReachUnavailable("The bundled WinReach MCP package is missing")
        try:
            version = subprocess.run(
                [str(self.node_path), "--version"], capture_output=True, text=True,
                timeout=4, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).stdout.strip().lstrip("v").split(".", 1)[0]
            if int(version) < 24:
                raise WinReachUnavailable("WinReach requires Node.js 24 or newer")
        except WinReachUnavailable:
            raise
        except Exception as exc:
            raise WinReachUnavailable("Could not start the bundled Node.js runtime") from exc

        try:
            self._process = subprocess.Popen(
                [str(self.node_path), str(self.cli_path), "--stdio"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                env=self._environment(), cwd=str(self.cli_path.parent), shell=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception as exc:
            raise WinReachUnavailable("Could not start the local WinReach MCP server") from exc

        self._reader = threading.Thread(target=self._read_stdout, daemon=True)
        self._reader.start()
        self._stderr_reader = threading.Thread(target=self._drain_stderr, daemon=True)
        self._stderr_reader.start()
        try:
            self._request("initialize", {
                "protocolVersion": _PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "game-installer", "version": "1.0"},
            }, timeout=self.startup_timeout)
            self._notify("notifications/initialized", {})
        except Exception:
            self.close()
            raise

    def _read_stdout(self):
        process = self._process
        try:
            for line in process.stdout:
                try:
                    message = json.loads(line)
                except (json.JSONDecodeError, TypeError):
                    continue
                if isinstance(message, dict) and "id" in message:
                    self._responses.put(message)
        except (OSError, ValueError):
            pass
        finally:
            self._responses.put(None)

    def _drain_stderr(self):
        # WinReach writes startup diagnostics to stderr. Drain it so the process
        # cannot block, but deliberately do not persist or surface command text.
        try:
            for _line in self._process.stderr:
                pass
        except (OSError, ValueError):
            pass

    def _write(self, message):
        process = self._process
        if not process or process.poll() is not None:
            raise WinReachError("The local WinReach MCP server stopped")
        with self._write_lock:
            process.stdin.write(json.dumps(message, separators=(",", ":")) + "\n")
            process.stdin.flush()

    def _notify(self, method, params):
        self._write({"jsonrpc": "2.0", "method": method, "params": params})

    def _request(self, method, params, *, timeout=10, cancel_event=None):
        request_id = self._next_id
        self._next_id += 1
        self._write({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        deferred = []
        while True:
            if cancel_event is not None and cancel_event.is_set():
                self._kill_process_tree()
                raise _WinReachCancelled()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._kill_process_tree()
                raise TimeoutError("WinReach MCP request timed out")
            try:
                response = self._responses.get(timeout=min(0.1, remaining))
            except queue.Empty:
                continue
            if response is None:
                raise WinReachError("The local WinReach MCP server closed its connection")
            if response.get("id") == request_id:
                break
            deferred.append(response)
        for message in deferred:
            self._responses.put(message)
        if "error" in response:
            raise WinReachError("WinReach MCP rejected the local request")
        return response.get("result") or {}

    def call_tool(self, name, arguments, *, timeout=45, cancel_event=None):
        if not self._process or self._process.poll() is not None:
            self.start()
        with self._call_lock:
            result = self._request(
                "tools/call", {"name": name, "arguments": arguments},
                timeout=timeout, cancel_event=cancel_event,
            )
        if result.get("isError"):
            message = "WinReach MCP tool returned an error"
            for item in result.get("content", []):
                if item.get("type") == "text":
                    try:
                        detail = json.loads(item.get("text", "{}"))
                        message = str(detail.get("error") or message)[:300]
                    except (json.JSONDecodeError, AttributeError):
                        pass
                    break
            raise WinReachError(message)
        return result

    def run_approved_command(self, command, *, cancel_event=None):
        if not isinstance(command, str) or not command.strip() or len(command) > 4000 or "\x00" in command:
            raise ValueError("Command must contain 1 to 4000 valid characters")
        try:
            result = self.call_tool("powershell_execute", {
                "command": command,
                "timeoutMs": MAX_COMMAND_SECONDS * 1000,
                "maxOutputBytes": MAX_COMMAND_OUTPUT_BYTES,
            }, timeout=MAX_COMMAND_SECONDS + 10, cancel_event=cancel_event)
        except _WinReachCancelled:
            return {"exit_code": None, "stdout": "", "stderr": "", "truncated": False,
                    "timed_out": False, "cancelled": True, "elevated": False}
        payload = _text_payload(result)
        return {
            "exit_code": payload.get("exitCode"),
            "stdout": str(payload.get("stdout", ""))[:48 * 1024],
            "stderr": str(payload.get("stderr", ""))[:48 * 1024],
            "truncated": bool(payload.get("truncated")),
            "timed_out": payload.get("exitCode") is None and not payload.get("cancelled", False),
            "cancelled": bool(payload.get("cancelled", False)),
            "elevated": _is_elevated(),
            "duration_ms": payload.get("durationMs"),
            "command_id": payload.get("commandId"),
        }

    def close(self):
        process = self._process
        if process is None:
            return
        self._process = None
        try:
            if process.stdin:
                process.stdin.close()
        except OSError:
            pass
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            _terminate_process_tree(process)
        for stream in (process.stdout, process.stderr):
            try:
                if stream:
                    stream.close()
            except OSError:
                pass

    def _kill_process_tree(self):
        process = self._process
        if process is not None:
            _terminate_process_tree(process)


class _WinReachCancelled(Exception):
    pass


def _terminate_process_tree(process):
    if process.poll() is not None:
        return
    if os.name == "nt":
        taskkill = shutil.which("taskkill.exe")
        if taskkill:
            try:
                subprocess.run([taskkill, "/PID", str(process.pid), "/T", "/F"],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=4, check=False,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except (OSError, subprocess.TimeoutExpired):
                pass
    if process.poll() is None:
        process.kill()
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def _text_payload(result):
    for item in result.get("content", []):
        if item.get("type") == "text":
            try:
                payload = json.loads(item.get("text", "{}"))
            except json.JSONDecodeError as exc:
                raise WinReachError("WinReach returned an invalid command result") from exc
            if isinstance(payload, dict):
                return payload
    raise WinReachError("WinReach returned no command result")


def _is_elevated():
    if os.name != "nt":
        return False
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False
