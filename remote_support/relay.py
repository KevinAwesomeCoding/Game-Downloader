"""Local-only reference relay and stateless Streamable HTTP MCP server.

This server intentionally binds to loopback by default. It is a development
fixture for protocol and client tests, not a public deployment server.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit


PAIR_TTL = 300
SESSION_TTL = 3600
REQUEST_TTL = 600
REPORT_LIMIT = 512 * 1024
TOOL_DEFINITIONS = [
    {"name": "pair_device", "description": "Claim a device's one-time code. The device owner confirms the session once; access is then active until paused or disconnected.", "inputSchema": {"type": "object", "properties": {"pairing_code": {"type": "string"}}, "required": ["pairing_code"]}},
    {"name": "list_join_requests", "description": "List unexpired assistance requests in the waiting room. Updated clients grant access when the owner starts assistance; older clients may prompt when pairing.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "clear_expired_join_requests", "description": "Remove expired assistance join requests and their revoked device records from this waiting room.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "accept_join_request", "description": "Claim one waiting assistance request. Updated clients pair automatically using access granted at session start; older clients may prompt.", "inputSchema": {"type": "object", "properties": {"device_id": {"type": "string"}, "requested_capabilities": {"type": "object"}}, "required": ["device_id"]}},
    {"name": "accept_join_requests", "description": "Claim up to ten selected waiting requests serially. Updated clients pair automatically; older clients may prompt.", "inputSchema": {"type": "object", "properties": {"requests": {"type": "array", "minItems": 1, "maxItems": 10, "items": {"type": "object", "required": ["device_id"]}}}, "required": ["requests"]}},
    {"name": "deny_join_request", "description": "Decline and revoke one waiting assistance request.", "inputSchema": {"type": "object", "properties": {"device_id": {"type": "string"}}, "required": ["device_id"]}},
    {"name": "deny_join_requests", "description": "Decline up to ten selected waiting requests independently.", "inputSchema": {"type": "object", "properties": {"device_ids": {"type": "array", "minItems": 1, "maxItems": 10, "items": {"type": "string"}}}, "required": ["device_ids"]}},
    {"name": "list_devices", "description": "List this supporter's active, consented diagnostic and assistance sessions.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "run_remote_assistance_batch", "description": "Send the same explicit assistance action independently to up to ten selected devices. Each result and permission check is per device. Serial by default; parallel only for independent actions. Game Installer catalog tasks are Windows-only and require the owner's repair grant.", "inputSchema": {"type": "object", "properties": {"device_ids": {"type": "array", "minItems": 1, "maxItems": 10, "items": {"type": "string", "minLength": 1, "maxLength": 64}}, "task": {"type": "object", "properties": {"type": {"type": "string", "enum": ["windows", "screenshot", "diagnostic", "command", "input", "accessibility", "game"]}, "window_id": {"type": "string", "maxLength": 20}, "operation": {"type": "string", "enum": ["system_summary", "visible_windows", "running_processes", "search", "availability", "install", "update", "launch", "status"]}, "game_id": {"type": "string", "maxLength": 128}, "query": {"type": "string", "maxLength": 120}, "command": {"type": "string", "minLength": 1, "maxLength": 4000}, "action": {"type": "string", "enum": ["click", "move", "scroll", "key", "text", "list_apps", "observe", "press", "set_value"]}, "bundle_id": {"type": "string", "maxLength": 255}, "process_id": {"type": "integer", "minimum": 1}, "snapshot_id": {"type": "string", "maxLength": 64}, "element_id": {"type": "string", "maxLength": 64}, "value": {"type": "string", "maxLength": 1000}, "x": {"type": "integer", "minimum": 0, "maximum": 10000}, "y": {"type": "integer", "minimum": 0, "maximum": 10000}, "delta": {"type": "integer", "minimum": -1200, "maximum": 1200}, "key": {"type": "string", "maxLength": 30}, "text": {"type": "string", "maxLength": 200}}, "required": ["type"]}, "parallel": {"type": "boolean", "default": False}}, "required": ["device_ids", "task"]}},
    {"name": "request_diagnostics", "description": "Ask the device owner to approve a diagnostics report for the locally selected game.", "inputSchema": {"type": "object", "properties": {"device_id": {"type": "string"}}, "required": ["device_id"]}},
    {"name": "get_diagnostics", "description": "Check a report request, or retrieve its one-time report after local approval.", "inputSchema": {"type": "object", "properties": {"request_id": {"type": "string"}}, "required": ["request_id"]}},
    {"name": "end_diagnostics_session", "description": "End one of this supporter's active diagnostic sessions.", "inputSchema": {"type": "object", "properties": {"device_id": {"type": "string"}}, "required": ["device_id"]}},
    {"name": "list_remote_windows", "description": "List visible windows while the owner's remote-assistance session is active and not paused.", "inputSchema": {"type": "object", "properties": {"device_id": {"type": "string"}}, "required": ["device_id"]}},
    {"name": "capture_remote_screen", "description": "Capture one screenshot while the owner's remote-assistance session is active and not paused.", "inputSchema": {"type": "object", "properties": {"device_id": {"type": "string"}, "window_id": {"type": "string"}}, "required": ["device_id"]}},
    {"name": "run_remote_diagnostic", "description": "Run one fixed diagnostic operation while the owner's remote-assistance session is active and not paused.", "inputSchema": {"type": "object", "properties": {"device_id": {"type": "string"}, "operation": {"type": "string", "enum": ["system_summary", "visible_windows", "running_processes"]}}, "required": ["device_id", "operation"]}},
    {"name": "run_remote_command", "description": "Run one PowerShell command while the owner's remote-assistance session is active and not paused. It uses Game Installer's current Windows permissions (which may be administrator) and does not bypass UAC or the secure desktop.", "inputSchema": {"type": "object", "properties": {"device_id": {"type": "string"}, "command": {"type": "string", "minLength": 1, "maxLength": 4000}}, "required": ["device_id", "command"]}},
    {"name": "send_remote_input", "description": "Send one bounded mouse or keyboard action while the owner's remote-assistance session is active and not paused.", "inputSchema": {"type": "object", "properties": {"device_id": {"type": "string"}, "action": {"type": "string", "enum": ["click", "move", "scroll", "key", "text"]}, "x": {"type": "integer"}, "y": {"type": "integer"}, "delta": {"type": "integer"}, "key": {"type": "string"}, "text": {"type": "string"}}, "required": ["device_id", "action"]}},
    {"name": "remote_accessibility", "description": "Inspect an app's native Accessibility controls and press or set a non-secure control without moving the pointer. Some target apps may bring themselves forward. Requires the owner's interactive-control grant and macOS Accessibility permission.", "inputSchema": {"type": "object", "properties": {"device_id": {"type": "string"}, "action": {"type": "string", "enum": ["list_apps", "observe", "press", "set_value"]}, "bundle_id": {"type": "string"}, "process_id": {"type": "integer"}, "snapshot_id": {"type": "string"}, "element_id": {"type": "string"}, "value": {"type": "string", "maxLength": 1000}}, "required": ["device_id", "action"]}},
    {"name": "get_remote_assistance_result", "description": "Retrieve a one-time assistance result.", "inputSchema": {"type": "object", "properties": {"request_id": {"type": "string"}}, "required": ["request_id"]}},
    {"name": "pause_remote_control", "description": "Pause all remote actions for an assistance session. The device owner can also pause locally.", "inputSchema": {"type": "object", "properties": {"device_id": {"type": "string"}}, "required": ["device_id"]}},
    {"name": "end_remote_assistance", "description": "End an assistance session.", "inputSchema": {"type": "object", "properties": {"device_id": {"type": "string"}}, "required": ["device_id"]}},
]


class RelayState:
    def __init__(self, supporter_token, supporter_name="Supporter", clock=time.time):
        if not supporter_token:
            raise ValueError("A supporter token is required")
        self._token = supporter_token
        self.supporter_name = supporter_name
        self.clock = clock
        self.lock = threading.RLock()
        self.devices = {}
        self.pairing_codes = {}
        self.requests = {}
        self.assistance = {}

    def authenticate(self, authorization):
        candidate = (authorization or "").removeprefix("Bearer ")
        return bool(candidate) and hmac.compare_digest(candidate, self._token)

    def _cleanup(self):
        now = self.clock()
        for code, record in list(self.pairing_codes.items()):
            if now - record["created_at"] > PAIR_TTL:
                device = self.devices.get(record["device_id"])
                if device and device["status"] == "pairing":
                    device.update({"status": "ended", "pairing_code": None})
                del self.pairing_codes[code]
        for device_id, device in list(self.devices.items()):
            if device.get("status") in ("waiting", "pairing", "consent_pending") and device.get("pair_expires_at", now + 1) <= now:
                device.update({"status": "expired", "token_hash": None, "pairing_code": None})
            if device["status"] == "active" and now - device["last_seen"] > SESSION_TTL:
                device["status"] = "ended"
                device["token"] = None
        for request_id, request in list(self.requests.items()):
            if now - request["created_at"] > REQUEST_TTL or request["status"] in ("read", "rejected", "expired"):
                device = self.devices.get(request["device_id"])
                if device and device.get("pending_request") == request_id:
                    device["pending_request"] = None
                del self.requests[request_id]
        for request_id, request in list(self.assistance.items()):
            if request.get("status") == "ready" and request.get("expires_at", now + 1) <= now:
                request.update({"status": "expired", "result": None})
            if now - request["created_at"] > REQUEST_TTL:
                device = self.devices.get(request["device_id"])
                if device and device.get("pending_request") == request_id:
                    device["pending_request"] = None
                del self.assistance[request_id]
        for device_id, device in list(self.devices.items()):
            if device["status"] == "ended" and now - device["last_seen"] > SESSION_TTL:
                del self.devices[device_id]

    def start_pairing(self, payload):
        game_id = str(payload.get("game_id", ""))[:120]
        game_name = str(payload.get("game_name", ""))[:160]
        device_label = str(payload.get("device_label", "") or "Windows PC")[:120]
        person_name = str(payload.get("person_name", "") or "")[:120]
        requested = payload.get("requested_capabilities") if isinstance(payload.get("requested_capabilities"), dict) else {}
        session_mode = "assistance" if payload.get("session_mode") == "assistance" else "diagnostics"
        waiting_room = session_mode == "assistance" and payload.get("waiting_room") is True
        platform = payload.get("platform") if payload.get("platform") in ("macOS", "Windows") else "unknown"
        if not game_id or not game_name:
            raise ValueError("Select a game before starting support")
        with self.lock:
            self._cleanup()
            device_id = secrets.token_urlsafe(12)
            code = None if waiting_room else secrets.token_urlsafe(10)
            device_token = secrets.token_urlsafe(32) if waiting_room else None
            created_at = self.clock()
            self.devices[device_id] = {
                "device_id": device_id, "game_id": game_id, "game_name": game_name, "device_label": device_label, "person_name": person_name,
                "status": "waiting" if waiting_room else "pairing", "pairing_code": code, "pairing_request_id": None,
                "token_hash": hashlib.sha256(device_token.encode()).hexdigest() if device_token else None, "created_at": created_at, "pair_expires_at": created_at + PAIR_TTL,
                "last_seen": created_at, "pending_request": None, "session_mode": session_mode, "platform": platform,
                "grants": {"screen": False, "commands": False, "repair": False, "control": False}, "control_paused": True,
                "requested_capabilities": {key: requested.get(key) is True for key in ("screen", "commands", "repair", "control")},
            }
            if code: self.pairing_codes[code] = {"device_id": device_id, "created_at": created_at}
            return ({"device_id": device_id, "device_token": device_token, "status": "waiting", "expires_in_seconds": PAIR_TTL}
                    if waiting_room else {"device_id": device_id, "pairing_code": code, "expires_in_seconds": PAIR_TTL})

    def list_join_requests(self):
        with self.lock:
            self._cleanup()
            now = self.clock()
            return [{"device_id": d["device_id"], "status": "waiting" if d.get("status") == "waiting" else "awaiting_device_approval", "person_name": d.get("person_name", ""), "game_id": d["game_id"], "game_name": d["game_name"], "device_label": d.get("device_label", "Windows PC"), "platform": d.get("platform", "unknown"), "session_mode": d.get("session_mode"), "requested_capabilities": d.get("requested_capabilities", {}), "created_at": d["created_at"], "expires_at": d["pair_expires_at"]}
                    for d in self.devices.values() if d.get("pair_expires_at", 0) > now and (d.get("status") == "waiting" or (d.get("status") == "consent_pending" and d.get("supporter_name") == self.supporter_name))]

    def clear_expired_join_requests(self):
        with self.lock:
            now = self.clock()
            self._cleanup()
            expired_ids = [device_id for device_id, device in self.devices.items()
                           if device.get("session_mode") == "assistance"
                           and device.get("pair_expires_at") is not None
                           and device["pair_expires_at"] <= now
                           and device.get("status") == "expired"]
            for device_id in expired_ids:
                del self.devices[device_id]
            return {"cleared": len(expired_ids)}

    def accept_join_request(self, device_id, requested_capabilities=None):
        with self.lock:
            self._cleanup()
            device = self.devices.get(device_id)
            if not device or device.get("session_mode") != "assistance":
                raise ValueError("Waiting request was not found or has expired")
            if device.get("status") == "consent_pending" and device.get("supporter_name") == self.supporter_name:
                return {"request_id": device["pairing_request_id"], "device_id": device_id, "status": "awaiting_device_approval"}
            if device.get("status") != "waiting": raise ValueError("Waiting request was not found or has expired")
            device["status"] = "consent_pending"
            device["pairing_request_id"] = secrets.token_urlsafe(16)
            device["supporter_name"] = self.supporter_name
            if isinstance(requested_capabilities, dict):
                device["requested_capabilities"] = {key: requested_capabilities.get(key) is True for key in ("screen", "commands", "repair", "control")}
            return {"request_id": device["pairing_request_id"], "device_id": device_id, "status": "awaiting_device_approval"}

    def deny_join_request(self, device_id):
        with self.lock:
            self._cleanup()
            device = self.devices.get(device_id)
            if not device or device.get("session_mode") != "assistance" or device.get("status") not in ("waiting", "consent_pending") or (device.get("status") == "consent_pending" and device.get("supporter_name") != self.supporter_name):
                raise ValueError("Waiting request was not found or has expired")
            device.update({"status": "declined", "token_hash": None, "pairing_code": None})
            return {"status": "declined", "device_id": device_id}

    def claim_pairing(self, code):
        with self.lock:
            self._cleanup()
            record = None
            for candidate, value in self.pairing_codes.items():
                if hmac.compare_digest(str(code), candidate):
                    record = value
                    break
            if record is None:
                raise ValueError("Pairing code is invalid or expired")
            device = self.devices[record["device_id"]]
            if device["status"] != "pairing":
                raise ValueError("This pairing code has already been used")
            request_id = secrets.token_urlsafe(12)
            device["status"] = "consent_pending"
            device["pairing_request_id"] = request_id
            device["supporter_name"] = self.supporter_name
            del self.pairing_codes[code]
            return {"request_id": request_id, "device_id": device["device_id"], "status": "awaiting_device_approval"}

    def device_poll(self, payload):
        with self.lock:
            self._cleanup()
            device = self._device_from_credentials(payload)
            device["last_seen"] = self.clock()
            if device["status"] == "consent_pending":
                return {"event": {"type": "pairing_request", "request_id": device["pairing_request_id"], "supporter_name": device["supporter_name"], "person_name": device.get("person_name", ""), "device_label": device.get("device_label", "Windows PC"), "requested_capabilities": device.get("requested_capabilities", {}), "game_name": device["game_name"], "session_mode": device.get("session_mode", "diagnostics")}}
            if device["status"] != "active":
                return {"event": None, "status": device["status"]}
            request_id = device.get("pending_request")
            if request_id:
                task = self.assistance.get(request_id)
                if task and device.get("control_paused") and task["status"] == "pending":
                    task["status"] = "rejected"; device["pending_request"] = None
                if task and task["status"] == "pending":
                    return {"event": {"type": "assistance_request", "request_id": request_id, "task": task["task"]}, "control_paused": device.get("control_paused", True)}
                request = self.requests.get(request_id)
                if request and request["status"] == "pending":
                    return {"event": {"type": "diagnostics_request", "request_id": request_id, "game_name": device["game_name"]}}
            return {"event": None, "status": device["status"], "control_paused": device.get("control_paused", True)}

    def device_pairing_decision(self, payload):
        with self.lock:
            device = self._device_from_credentials(payload)
            if payload.get("request_id") != device["pairing_request_id"]:
                raise ValueError("Pairing request is no longer active")
            if not payload.get("allow"):
                if device["status"] == "ended":
                    return {"status": "declined"}
                if device["status"] != "consent_pending":
                    raise ValueError("Pairing request is no longer active")
                device.update({"status": "declined", "pairing_code": None, "token_hash": None})
                return {"status": "declined"}
            token = payload.get("device_token", "")
            if len(token) < 40:
                raise ValueError("Device credential is too short")
            token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
            if device["status"] == "active" and hmac.compare_digest(device.get("token_hash", ""), token_hash):
                return {"status": "active"}
            if device["status"] != "consent_pending":
                raise ValueError("Pairing request is no longer active")
            is_assistance = device.get("session_mode") == "assistance"
            requested = payload.get("grants") if isinstance(payload.get("grants"), dict) else {}
            device.update({
                "status": "active",
                "token_hash": token_hash,
                "pairing_code": None,
                "last_seen": self.clock(),
                # Capability grants come from the owner's explicit consent UI.
                # Diagnostics sessions never inherit assistance permissions.
                "grants": ({"screen": requested.get("screen") is True,
                            "commands": requested.get("commands") is True,
                            "repair": requested.get("repair") is True,
                            "control": requested.get("control") is True} if is_assistance else
                           {"screen": False, "commands": False, "repair": False, "control": False}),
                "control_paused": not is_assistance,
            })
            return {"status": "active"}

    def device_cancel_pairing(self, payload):
        with self.lock:
            device = self._device_from_credentials(payload)
            if device["status"] not in ("waiting", "pairing", "consent_pending"):
                raise ValueError("Pairing is no longer pending")
            code = device.get("pairing_code")
            if code:
                self.pairing_codes.pop(code, None)
            device.update({"status": "ended", "pairing_code": None, "token": None, "token_hash": None})
            return {"status": "ended"}

    def request_diagnostics(self, device_id):
        with self.lock:
            self._cleanup()
            device = self._owned_device(device_id)
            if device.get("session_mode", "diagnostics") != "diagnostics":
                raise ValueError("Diagnostics reports require a diagnostics-only session")
            if device["status"] != "active":
                raise ValueError("Diagnostic session is not active")
            if device.get("pending_request"):
                previous = self.requests.get(device["pending_request"])
                if previous and previous["status"] in ("pending", "ready"):
                    raise ValueError("A diagnostics request is already active for this device")
            request_id = secrets.token_urlsafe(12)
            self.requests[request_id] = {"request_id": request_id, "device_id": device_id, "status": "pending", "created_at": self.clock(), "delivered": False, "report": None}
            device["pending_request"] = request_id
            return {"request_id": request_id, "status": "awaiting_device_approval", "game_name": device["game_name"]}

    def device_diagnostics_decision(self, payload):
        with self.lock:
            device = self._device_from_credentials(payload)
            request_id = payload.get("request_id")
            request = self.requests.get(request_id)
            if not device or device["status"] != "active" or not request or request["device_id"] != device["device_id"]:
                raise ValueError("Diagnostics request is no longer active")
            if request["status"] == "approved" and payload.get("allow") and request.get("include_logs") == bool(payload.get("include_logs")):
                return {"status": "approved", "include_logs": request["include_logs"]}
            if request["status"] != "pending":
                raise ValueError("Diagnostics request is no longer active")
            if not payload.get("allow"):
                request["status"] = "rejected"
                device["pending_request"] = None
                return {"status": "rejected"}
            request["include_logs"] = bool(payload.get("include_logs"))
            request["status"] = "approved"
            return {"status": "approved", "include_logs": request["include_logs"]}

    def device_publish_report(self, payload):
        raw = json.dumps(payload.get("report"), ensure_ascii=False).encode("utf-8")
        if len(raw) > REPORT_LIMIT:
            raise ValueError("Report exceeds the size limit")
        with self.lock:
            device = self._device_from_credentials(payload)
            request = self.requests.get(payload.get("request_id"))
            if not device or device["status"] != "active" or not request or request["device_id"] != device["device_id"]:
                raise ValueError("The device owner has not approved this report")
            if request["status"] == "ready" and request["report"] == payload.get("report"):
                return {"status": "ready"}
            if request["status"] != "approved":
                raise ValueError("The device owner has not approved this report")
            request["report"] = payload["report"]
            request["status"] = "ready"
            device["pending_request"] = None
            return {"status": "ready"}

    def end_session(self, device_id, expected_mode=None):
        with self.lock:
            device = self._owned_device(device_id)
            if expected_mode and device.get("session_mode", "diagnostics") != expected_mode:
                raise ValueError(f"This is not a {expected_mode}-only session")
            device["status"] = "ended"
            device["token_hash"] = None
            request_id = device.get("pending_request")
            if request_id in self.requests:
                self.requests[request_id]["status"] = "rejected"
                self.requests[request_id]["report"] = None
            for assistance in self.assistance.values():
                if assistance["device_id"] == device_id:
                    assistance.update({"status": "expired", "result": None})
            device["pending_request"] = None
            return {"status": "ended", "device_id": device_id}

    def end_session_for_token(self, payload):
        with self.lock:
            device = self._device_from_credentials(payload)
            return self.end_session(device["device_id"])

    def request_assistance(self, device_id, task):
        with self.lock:
            self._cleanup()
            device = self._owned_device(device_id)
            if device.get("session_mode") != "assistance": raise ValueError("This is a diagnostics-only session")
            if device.get("control_paused"): raise ValueError("Remote access is paused on the device")
            grants = device.get("grants", {})
            if task.get("type") in ("windows", "screenshot") and not grants.get("screen"): raise ValueError("Screen sharing is not enabled")
            if task.get("type") == "diagnostic" and (not grants.get("commands") or task.get("operation") not in ("system_summary", "visible_windows", "running_processes")): raise ValueError("Diagnostic operation is not enabled")
            if task.get("type") == "command" and (not grants.get("repair") or not isinstance(task.get("command"), str) or not task["command"].strip() or len(task["command"]) > 4000 or "\x00" in task["command"]): raise ValueError("Remote commands are not enabled or the command is invalid")
            if task.get("type") == "game":
                if device.get("platform") != "Windows": raise ValueError("Game Installer actions are available only on Windows")
                if not grants.get("repair"): raise ValueError("Game Installer actions require the owner's repair-command grant")
                if task.get("operation") not in ("search", "availability", "install", "update", "launch", "status"): raise ValueError("Game Installer operation is not supported")
                if task.get("game_id") is not None and (not isinstance(task["game_id"], str) or len(task["game_id"]) > 128 or "\x00" in task["game_id"]): raise ValueError("Game ID is invalid")
                if task.get("query") is not None and (not isinstance(task["query"], str) or len(task["query"]) > 120 or "\x00" in task["query"]): raise ValueError("Game search query is invalid")
                if task.get("operation") not in ("search", "status") and not str(task.get("game_id", "")).strip(): raise ValueError("This Game Installer operation requires a game ID")
            if task.get("type") not in ("windows", "screenshot", "diagnostic", "command", "input", "accessibility", "game"): raise ValueError("Assistance action is not supported")
            if task.get("type") == "input" and not grants.get("control"): raise ValueError("Remote control is disabled")
            if task.get("type") == "accessibility":
                if not grants.get("control"): raise ValueError("Remote control is disabled")
                if device.get("platform") != "macOS": raise ValueError("App-scoped Accessibility control is available only for macOS sessions")
                action = task.get("action")
                if action not in ("list_apps", "observe", "press", "set_value"): raise ValueError("Accessibility action is not supported")
                bundle_id = task.get("bundle_id")
                if action != "list_apps" and (not isinstance(bundle_id, str) or len(bundle_id) > 255 or not re.fullmatch(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+", bundle_id)): raise ValueError("App bundle ID is invalid")
                if task.get("process_id") is not None and (not isinstance(task["process_id"], int) or task["process_id"] < 1 or task["process_id"] > 2147483647): raise ValueError("App process ID is invalid")
                if action in ("press", "set_value") and (not isinstance(task.get("snapshot_id"), str) or len(task["snapshot_id"]) > 64 or not isinstance(task.get("element_id"), str) or not re.fullmatch(r"w\d+(?:\.\d+)*", task["element_id"])): raise ValueError("Accessibility element reference is invalid")
                if action == "set_value" and (not isinstance(task.get("value"), str) or len(task["value"]) > 1000 or "\x00" in task["value"]): raise ValueError("Accessibility value is invalid")
            if device.get("pending_request"): raise ValueError("Another assistance action is pending")
            request_id = secrets.token_urlsafe(16)
            self.assistance[request_id] = {"request_id": request_id, "device_id": device_id, "task": task, "status": "pending", "created_at": self.clock(), "result": None}
            device["pending_request"] = request_id
            return {"request_id": request_id, "status": "awaiting_device_approval", "task": task}

    def device_assistance_decision(self, payload):
        with self.lock:
            device = self._device_from_credentials(payload)
            request = self.assistance.get(payload.get("request_id"))
            if not request or request.get("device_id") != device["device_id"]: raise ValueError("Assistance action is no longer active")
            if request["status"] == "approved" and payload.get("allow"): return {"status": "approved", "task": request["task"]}
            if request["status"] == "rejected" and not payload.get("allow"): return {"status": "rejected"}
            if request["status"] != "pending": raise ValueError("Assistance action is no longer active")
            if not payload.get("allow"):
                request["status"] = "rejected"; device["pending_request"] = None
                return {"status": "rejected"}
            if device.get("control_paused"): raise ValueError("Remote access is paused on the device")
            if request["task"].get("type") in ("input", "accessibility") and not device.get("grants", {}).get("control"): raise ValueError("Interactive control is not active")
            if request["task"].get("type") == "command" and not device.get("grants", {}).get("repair"): raise ValueError("Remote commands are not enabled")
            if request["task"].get("type") == "game" and (device.get("platform") != "Windows" or not device.get("grants", {}).get("repair")): raise ValueError("Game Installer actions are not enabled for this device")
            request["status"] = "approved"
            return {"status": "approved", "task": request["task"]}

    def device_publish_assistance(self, payload):
        with self.lock:
            device = self._device_from_credentials(payload)
            request = self.assistance.get(payload.get("request_id"))
            if not request or request["device_id"] != device["device_id"]: raise ValueError("The device owner has not approved this assistance action")
            if len(json.dumps(payload.get("result"), ensure_ascii=False).encode("utf-8")) > 420 * 1024: raise ValueError("Assistance result exceeds the size limit")
            if request["status"] == "ready" and request["result"] == payload.get("result"): return {"status": "ready"}
            if request["status"] != "approved": raise ValueError("The device owner has not approved this assistance action")
            request.update({"status": "ready", "result": payload.get("result"), "expires_at": self.clock() + 60})
            device["pending_request"] = None
            return {"status": "ready"}

    def supporter_get_assistance(self, request_id):
        with self.lock:
            self._cleanup()
            request = self.assistance.get(request_id)
            if not request: raise ValueError("Assistance result expired")
            self._owned_device(request["device_id"])
            if request["status"] == "ready":
                result = request["result"]; request.update({"result": None, "status": "read"})
                return {"status": "ready", "result": result}
            return {"status": request["status"], "result": None}

    def device_pause_control(self, payload):
        with self.lock:
            device = self._device_from_credentials(payload)
            device["control_paused"] = bool(payload.get("paused", True))
            if device["control_paused"] and device.get("pending_request"):
                pending = self.assistance.get(device["pending_request"])
                if pending and pending["status"] in ("pending", "approved"):
                    pending["status"] = "rejected"; pending["result"] = None
                device["pending_request"] = None
            return {"status": "paused" if device["control_paused"] else "active"}

    def supporter_list_devices(self):
        with self.lock:
            self._cleanup()
            return [{"device_id": d["device_id"], "person_name": d.get("person_name", ""), "device_label": d.get("device_label", "Windows PC"), "game_id": d["game_id"], "game_name": d["game_name"], "status": d["status"], "supporter_name": d.get("supporter_name"), "session_mode": d.get("session_mode", "diagnostics"), "platform": d.get("platform", "unknown"), "grants": d.get("grants", {}), "control_paused": d.get("control_paused", True), "current_action": ((self.assistance.get(d.get("pending_request")) or {}).get("task", {}).get("type") if (self.assistance.get(d.get("pending_request")) or {}).get("status") in ("pending", "approved") else None)}
                    for d in self.devices.values() if d["status"] == "active"]

    def supporter_get_report(self, request_id):
        with self.lock:
            self._cleanup()
            request = self.requests.get(request_id)
            if not request:
                raise ValueError("Diagnostics request was not found or has expired")
            self._owned_device(request["device_id"])
            if request["status"] == "ready":
                report = request.pop("report")
                request["status"] = "read"
                return {"status": "ready", "report": report}
            return {"status": request["status"], "report": None}

    def _owned_device(self, device_id):
        device = self.devices.get(device_id)
        if not device or device.get("supporter_name") != self.supporter_name or device.get("status") != "active":
            raise ValueError("Device is not paired to this supporter")
        return device

    def _device_from_credentials(self, payload):
        code = payload.get("pairing_code")
        if code:
            for candidate, record in self.pairing_codes.items():
                if hmac.compare_digest(str(code), candidate):
                    device = self.devices.get(record["device_id"])
                    if device:
                        return device
            # Pairing code remains usable only while pairing is being confirmed.
            for device in self.devices.values():
                if device.get("pairing_code") and hmac.compare_digest(str(code), device["pairing_code"]):
                    return device
        token = payload.get("device_token")
        if token:
            token_hash = hashlib.sha256(str(token).encode("utf-8")).hexdigest()
            for device in self.devices.values():
                saved = device.get("token_hash")
                if saved and hmac.compare_digest(token_hash, saved):
                    return device
        raise ValueError("Device session is invalid or expired")

    def supporter_tool(self, name, arguments):
        if name == "pair_device":
            return self.claim_pairing(str(arguments.get("pairing_code", "")))
        if name == "list_join_requests": return {"requests": self.list_join_requests()}
        if name == "clear_expired_join_requests": return self.clear_expired_join_requests()
        if name == "accept_join_request": return self.accept_join_request(str(arguments.get("device_id", "")), arguments.get("requested_capabilities"))
        if name == "accept_join_requests":
            entries = arguments.get("requests")
            if not isinstance(entries, list) or not 1 <= len(entries) <= 10 or any(not isinstance(entry, dict) or not isinstance(entry.get("device_id"), str) for entry in entries) or len({entry["device_id"] for entry in entries}) != len(entries): raise ValueError("Select one to ten distinct waiting requests")
            results = []
            for entry in entries:
                try: results.append(self.accept_join_request(entry["device_id"], entry.get("requested_capabilities")))
                except ValueError as exc: results.append({"device_id": entry["device_id"], "status": "skipped", "reason": str(exc)[:200]})
            return {"mode": "serial", "results": results}
        if name == "deny_join_request": return self.deny_join_request(str(arguments.get("device_id", "")))
        if name == "deny_join_requests":
            ids = arguments.get("device_ids")
            if not isinstance(ids, list) or not 1 <= len(ids) <= 10 or any(not isinstance(item, str) for item in ids) or len(set(ids)) != len(ids): raise ValueError("Select one to ten distinct waiting requests")
            results = []
            for device_id in ids:
                try: results.append(self.deny_join_request(device_id))
                except ValueError as exc: results.append({"device_id": device_id, "status": "skipped", "reason": str(exc)[:200]})
            return {"mode": "serial", "results": results}
        if name == "list_devices":
            return {"devices": self.supporter_list_devices()}
        if name == "run_remote_assistance_batch":
            device_ids, task = arguments.get("device_ids"), arguments.get("task")
            if not isinstance(device_ids, list) or not 1 <= len(device_ids) <= 10 or len(set(device_ids)) != len(device_ids) or not isinstance(task, dict):
                raise ValueError("Select between one and ten distinct devices and a valid task")
            def run_one(device_id):
                identity = {"device_id": device_id}
                try:
                    device = self._owned_device(device_id)
                    identity = {"device_id": device_id, "person_name": device.get("person_name", ""), "device_label": device.get("device_label", "Windows PC"), "game_name": device["game_name"]}
                    return {**identity, **self.request_assistance(device_id, dict(task))}
                except (ValueError, TypeError) as exc: return {**identity, "status": "skipped", "reason": str(exc)[:200]}
            if arguments.get("parallel") is True:
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(max_workers=min(10, len(device_ids))) as pool: results = list(pool.map(run_one, device_ids))
                mode = "parallel"
            else:
                results = [run_one(device_id) for device_id in device_ids]; mode = "serial"
            return {"mode": mode, "results": results}
        if name == "request_diagnostics":
            return self.request_diagnostics(str(arguments.get("device_id", "")))
        if name == "get_diagnostics":
            return self.supporter_get_report(str(arguments.get("request_id", "")))
        if name == "end_diagnostics_session":
            return self.end_session(str(arguments.get("device_id", "")), "diagnostics")
        if name == "list_remote_windows": return self.request_assistance(str(arguments.get("device_id", "")), {"type": "windows"})
        if name == "capture_remote_screen": return self.request_assistance(str(arguments.get("device_id", "")), {"type": "screenshot", "window_id": str(arguments.get("window_id", ""))})
        if name == "run_remote_diagnostic": return self.request_assistance(str(arguments.get("device_id", "")), {"type": "diagnostic", "operation": arguments.get("operation")})
        if name == "run_remote_command": return self.request_assistance(str(arguments.get("device_id", "")), {"type": "command", "command": arguments.get("command")})
        if name == "send_remote_input": return self.request_assistance(str(arguments.get("device_id", "")), {"type": "input", **arguments})
        if name == "remote_accessibility": return self.request_assistance(str(arguments.get("device_id", "")), {"type": "accessibility", **arguments})
        if name == "get_remote_assistance_result": return self.supporter_get_assistance(str(arguments.get("request_id", "")))
        if name == "pause_remote_control":
            with self.lock:
                device = self._owned_device(str(arguments.get("device_id", ""))); device["control_paused"] = True
                if device.get("pending_request"):
                    pending = self.assistance.get(device["pending_request"])
                    if pending and pending["status"] == "pending": pending["status"] = "rejected"; device["pending_request"] = None
                return {"status": "paused"}
        if name == "end_remote_assistance": return self.end_session(str(arguments.get("device_id", "")), "assistance")
        raise ValueError("Unknown tool")


def make_handler(state):
    class Handler(BaseHTTPRequestHandler):
        server_version = "GameInstallerLocalRelay/0.1"

        def log_message(self, _format, *_args):
            # Pairing codes, tokens, and report content must not reach console logs.
            return

        def _json(self, status, value):
            data = json.dumps(value, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def _read(self):
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                raise ValueError("Invalid request size")
            if length < 0 or length > REPORT_LIMIT + 16 * 1024:
                raise ValueError("Request exceeds the size limit")
            try:
                return json.loads(self.rfile.read(length) or b"{}")
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise ValueError("Invalid JSON")

        def _dispatch(self, path, payload):
            if path == "/v1/device/pairing":
                return state.start_pairing(payload)
            if path == "/v1/device/poll":
                return state.device_poll(payload)
            if path == "/v1/device/pairing-decision":
                return state.device_pairing_decision(payload)
            if path == "/v1/device/cancel":
                return state.device_cancel_pairing(payload)
            if path == "/v1/device/diagnostics-decision":
                return state.device_diagnostics_decision(payload)
            if path == "/v1/device/report":
                return state.device_publish_report(payload)
            if path == "/v1/device/end":
                return state.end_session_for_token(payload)
            if path == "/v1/device/assistance-decision": return state.device_assistance_decision(payload)
            if path == "/v1/device/assistance-result": return state.device_publish_assistance(payload)
            if path == "/v1/device/assistance-pause": return state.device_pause_control(payload)
            if path == "/mcp":
                if not state.authenticate(self.headers.get("Authorization")):
                    return (401, {"jsonrpc": "2.0", "id": payload.get("id"), "error": {"code": -32001, "message": "Authentication required"}})
                method = payload.get("method")
                request_id = payload.get("id")
                if method == "initialize":
                    return {"jsonrpc": "2.0", "id": request_id, "result": {"protocolVersion": "2025-06-18", "capabilities": {"tools": {"listChanged": False}}, "serverInfo": {"name": "game-installer-remote-diagnostics", "version": "0.1.0"}}}
                if method == "notifications/initialized":
                    return None
                if method == "tools/list":
                    return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": TOOL_DEFINITIONS}}
                if method == "tools/call":
                    params = payload.get("params", {})
                    try:
                        result = state.supporter_tool(params.get("name", ""), params.get("arguments", {}))
                        return {"jsonrpc": "2.0", "id": request_id, "result": {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}], "structuredContent": result}}
                    except ValueError as exc:
                        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32000, "message": str(exc)}}
                return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "Method not found"}}
            raise ValueError("Unknown route")

        def do_POST(self):
            try:
                path = urlsplit(self.path).path
                payload = self._read()
                # State methods take the lock around each operation. Do not
                # hold it around MCP dispatch: batch calls may fan out to
                # worker threads that need the same state lock.
                result = self._dispatch(path, payload)
                if result is None:
                    self.send_response(202)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                elif isinstance(result, tuple) and len(result) == 2 and isinstance(result[0], int):
                    self._json(result[0], result[1])
                else:
                    self._json(200, result)
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
            except (BrokenPipeError, ConnectionResetError):
                return
            except Exception:
                self._json(500, {"error": "Internal relay error"})

    return Handler


def serve(host="127.0.0.1", port=8765, supporter_token=None, supporter_name="Supporter"):
    token = supporter_token or os.environ.get("GAME_INSTALLER_SUPPORTER_TOKEN")
    if not token:
        raise ValueError("Set GAME_INSTALLER_SUPPORTER_TOKEN before starting the local relay")
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("The Python reference relay is loopback-only; do not expose it to a network")
    state = RelayState(token, supporter_name)
    server = ThreadingHTTPServer((host, port), make_handler(state))
    try:
        server.serve_forever(poll_interval=0.25)
    finally:
        server.server_close()


def main():
    parser = argparse.ArgumentParser(description="Local-only Game Installer diagnostics relay")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--supporter-name", default=os.environ.get("GAME_INSTALLER_SUPPORTER_NAME", "Supporter"))
    args = parser.parse_args()
    serve(args.host, args.port, supporter_name=args.supporter_name)


if __name__ == "__main__":
    main()
