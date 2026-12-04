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
    {"name": "pair_device", "description": "Claim a device's one-time code. The device owner must approve locally.", "inputSchema": {"type": "object", "properties": {"pairing_code": {"type": "string"}}, "required": ["pairing_code"]}},
    {"name": "list_devices", "description": "List this supporter's active, consented diagnostic sessions.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "request_diagnostics", "description": "Ask the device owner to approve a diagnostics report for the locally selected game.", "inputSchema": {"type": "object", "properties": {"device_id": {"type": "string"}}, "required": ["device_id"]}},
    {"name": "get_diagnostics", "description": "Check a report request, or retrieve its one-time report after local approval.", "inputSchema": {"type": "object", "properties": {"request_id": {"type": "string"}}, "required": ["request_id"]}},
    {"name": "end_diagnostics_session", "description": "End one of this supporter's active diagnostic sessions.", "inputSchema": {"type": "object", "properties": {"device_id": {"type": "string"}}, "required": ["device_id"]}},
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
            if device["status"] == "active" and now - device["last_seen"] > SESSION_TTL:
                device["status"] = "ended"
                device["token"] = None
        for request_id, request in list(self.requests.items()):
            if now - request["created_at"] > REQUEST_TTL or request["status"] in ("rejected", "read", "expired"):
                device = self.devices.get(request["device_id"])
                if device and device.get("pending_request") == request_id:
                    device["pending_request"] = None
                del self.requests[request_id]
        for device_id, device in list(self.devices.items()):
            if device["status"] == "ended" and now - device["last_seen"] > SESSION_TTL:
                del self.devices[device_id]

    def start_pairing(self, payload):
        game_id = str(payload.get("game_id", ""))[:120]
        game_name = str(payload.get("game_name", ""))[:160]
        if not game_id or not game_name:
            raise ValueError("Select a game before starting support")
        with self.lock:
            self._cleanup()
            device_id = secrets.token_urlsafe(12)
            code = secrets.token_urlsafe(10)
            self.devices[device_id] = {
                "device_id": device_id, "game_id": game_id, "game_name": game_name,
                "status": "pairing", "pairing_code": code, "pairing_request_id": None,
                "token_hash": None, "created_at": self.clock(),
                "last_seen": self.clock(), "pending_request": None,
            }
            self.pairing_codes[code] = {"device_id": device_id, "created_at": self.clock()}
            return {"device_id": device_id, "pairing_code": code, "expires_in_seconds": PAIR_TTL}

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
                return {"event": {"type": "pairing_request", "request_id": device["pairing_request_id"], "supporter_name": device["supporter_name"], "game_name": device["game_name"]}}
            if device["status"] != "active":
                return {"event": None, "status": device["status"]}
            request_id = device.get("pending_request")
            if request_id:
                request = self.requests.get(request_id)
                if request and request["status"] == "pending":
                    return {"event": {"type": "diagnostics_request", "request_id": request_id, "game_name": device["game_name"]}}
            return {"event": None, "status": device["status"]}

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
                device["status"] = "ended"
                device["pairing_code"] = None
                return {"status": "declined"}
            token = payload.get("device_token", "")
            if len(token) < 40:
                raise ValueError("Device credential is too short")
            token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
            if device["status"] == "active" and hmac.compare_digest(device.get("token_hash", ""), token_hash):
                return {"status": "active"}
            if device["status"] != "consent_pending":
                raise ValueError("Pairing request is no longer active")
            device.update({"status": "active", "token_hash": token_hash, "pairing_code": None, "last_seen": self.clock()})
            return {"status": "active"}

    def device_cancel_pairing(self, payload):
        with self.lock:
            device = self._device_from_credentials(payload)
            if device["status"] not in ("pairing", "consent_pending"):
                raise ValueError("Pairing is no longer pending")
            code = device.get("pairing_code")
            if code:
                self.pairing_codes.pop(code, None)
            device.update({"status": "ended", "pairing_code": None, "token": None})
            return {"status": "ended"}

    def request_diagnostics(self, device_id):
        with self.lock:
            self._cleanup()
            device = self._owned_device(device_id)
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

    def end_session(self, device_id):
        with self.lock:
            device = self._owned_device(device_id)
            device["status"] = "ended"
            device["token_hash"] = None
            request_id = device.get("pending_request")
            if request_id in self.requests:
                self.requests[request_id]["status"] = "rejected"
                self.requests[request_id]["report"] = None
            device["pending_request"] = None
            return {"status": "ended", "device_id": device_id}

    def end_session_for_token(self, payload):
        with self.lock:
            device = self._device_from_credentials(payload)
            return self.end_session(device["device_id"])

    def supporter_list_devices(self):
        with self.lock:
            self._cleanup()
            return [{"device_id": d["device_id"], "game_id": d["game_id"], "game_name": d["game_name"], "status": d["status"], "supporter_name": d.get("supporter_name")}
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
        if not device or device.get("supporter_name") != self.supporter_name:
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
        if name == "list_devices":
            return {"devices": self.supporter_list_devices()}
        if name == "request_diagnostics":
            return self.request_diagnostics(str(arguments.get("device_id", "")))
        if name == "get_diagnostics":
            return self.supporter_get_report(str(arguments.get("request_id", "")))
        if name == "end_diagnostics_session":
            return self.end_session(str(arguments.get("device_id", "")))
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
                with state.lock:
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
