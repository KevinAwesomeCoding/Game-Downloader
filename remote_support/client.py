"""HTTP client used by Game Installer's visible, consent-driven session UI."""

from __future__ import annotations

import json
import http.client
import os
import socket
import ssl
import urllib.error
import urllib.request
from urllib.parse import urlsplit


class RelayHTTPError(RuntimeError):
    def __init__(self, status, message):
        super().__init__(f"Relay returned HTTP {status}: {message}")
        self.status = status
        self.retryable = status == 429 or status >= 500


class RelayConnectionError(RuntimeError):
    """A transient transport failure; callers may retry the same operation."""


def windows_tls_check(host, timeout=3):
    """Check the relay with Windows' verified WinHTTP/Schannel path."""
    if os.name != "nt" or not host:
        return None
    import ctypes
    from ctypes import wintypes

    winhttp = ctypes.WinDLL("winhttp", use_last_error=True)
    handle = wintypes.HANDLE
    winhttp.WinHttpOpen.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPCWSTR,
                                    wintypes.LPCWSTR, wintypes.DWORD]
    winhttp.WinHttpOpen.restype = handle
    winhttp.WinHttpConnect.argtypes = [handle, wintypes.LPCWSTR, wintypes.WORD, wintypes.DWORD]
    winhttp.WinHttpConnect.restype = handle
    winhttp.WinHttpOpenRequest.argtypes = [handle, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                           wintypes.LPCWSTR, wintypes.LPCWSTR,
                                           ctypes.POINTER(wintypes.LPCWSTR), wintypes.DWORD]
    winhttp.WinHttpOpenRequest.restype = handle
    winhttp.WinHttpSetTimeouts.argtypes = [handle, ctypes.c_int, ctypes.c_int,
                                           ctypes.c_int, ctypes.c_int]
    winhttp.WinHttpSendRequest.argtypes = [handle, wintypes.LPCWSTR, wintypes.DWORD,
                                           wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                                           ctypes.c_size_t]
    winhttp.WinHttpReceiveResponse.argtypes = [handle, wintypes.LPVOID]
    winhttp.WinHttpQueryHeaders.argtypes = [handle, wintypes.DWORD, wintypes.LPCWSTR,
                                            wintypes.LPVOID, ctypes.POINTER(wintypes.DWORD),
                                            wintypes.LPVOID]
    winhttp.WinHttpCloseHandle.argtypes = [handle]

    session = connection = request = None
    try:
        # AUTOMATIC_PROXY follows the Windows user's normal proxy configuration.
        session = winhttp.WinHttpOpen("GameInstaller TLS diagnostic", 4, None, None, 0)
        if not session:
            return f"failed:{ctypes.get_last_error()}"
        winhttp.WinHttpSetTimeouts(session, timeout * 1000, timeout * 1000,
                                   timeout * 1000, timeout * 1000)
        connection = winhttp.WinHttpConnect(session, host, 443, 0)
        if not connection:
            return f"failed:{ctypes.get_last_error()}"
        request = winhttp.WinHttpOpenRequest(connection, "GET", "/", None, None, None,
                                             0x00800000)  # WINHTTP_FLAG_SECURE
        if not request:
            return f"failed:{ctypes.get_last_error()}"
        if not winhttp.WinHttpSendRequest(request, None, 0, None, 0, 0, 0):
            return f"failed:{ctypes.get_last_error()}"
        if not winhttp.WinHttpReceiveResponse(request, None):
            return f"failed:{ctypes.get_last_error()}"
        status = wintypes.DWORD()
        status_size = wintypes.DWORD(ctypes.sizeof(status))
        if not winhttp.WinHttpQueryHeaders(request, 19 | 0x20000000, None,
                                           ctypes.byref(status), ctypes.byref(status_size), None):
            return f"failed:{ctypes.get_last_error()}"
        return f"verified:{status.value}"
    except Exception:
        return "unavailable"
    finally:
        for item in (request, connection, session):
            if item:
                winhttp.WinHttpCloseHandle(item)


def connection_message(exc, *, windows_check=None):
    """Describe transport failures without exposing URLs or credentials."""
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(reason, ssl.SSLCertVerificationError):
        # Only include known OpenSSL verification descriptions. The raw exception
        # can contain peer-controlled text, so never copy it into UI/diagnostics.
        detail = str(getattr(reason, "verify_message", "") or "").strip().lower()
        known_details = {
            "unable to get local issuer certificate": "the issuer certificate is not trusted",
            "unable to verify the first certificate": "the issuer certificate is not trusted",
            "self-signed certificate": "the certificate is self-signed",
            "self-signed certificate in certificate chain": "the certificate chain contains a self-signed certificate",
            "certificate has expired": "the certificate has expired",
            "certificate is not yet valid": "the certificate is not yet valid",
            "hostname mismatch": "the certificate name does not match the server",
        }
        parts = ["TLS certificate verification failed"]
        code = getattr(reason, "verify_code", None)
        if isinstance(code, int):
            parts.append(f"verification code {code}")
        if detail in known_details:
            parts.append(known_details[detail])
        message = ". ".join(["; ".join(parts), "Check Windows date, time and trusted certificates."])
        if windows_check and windows_check.startswith("verified:"):
            message += f" Windows TLS check passed (HTTP {windows_check.partition(':')[2]}), so the Python and Windows certificate paths differ."
        elif windows_check and windows_check.startswith("failed:"):
            message += f" Windows TLS check also failed (WinHTTP error {windows_check.partition(':')[2]})."
        return message
    if isinstance(reason, ssl.SSLError):
        return "TLS handshake failed. Check your network or HTTPS proxy."
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return "The support relay connection timed out."
    if isinstance(reason, socket.gaierror):
        return "DNS could not resolve the support relay."
    if isinstance(reason, OSError):
        return f"Could not reach the support relay ({type(reason).__name__}, code {reason.errno or 'unknown'})."
    return "Could not reach the support relay. Check your network or proxy settings."


class RelayClient:
    def __init__(self, base_url, *, supporter_token=None, timeout=20):
        self.base_url = base_url.rstrip("/")
        self.supporter_token = supporter_token
        self.timeout = timeout
        parsed = urlsplit(self.base_url)
        if parsed.scheme != "https" and parsed.hostname not in ("localhost", "127.0.0.1", "::1"):
            raise ValueError("Remote support relays must use HTTPS")
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("Enter a valid HTTP(S) relay URL")

    def post(self, path, payload, *, supporter=False):
        request = urllib.request.Request(
            self.base_url + path,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Cache-Control": "no-store",
                # Cloudflare blocks urllib's default User-Agent on workers.dev.
                "User-Agent": "GameInstaller-RemoteDiagnostics/1.0",
            },
            method="POST",
        )
        if supporter:
            if not self.supporter_token:
                raise ValueError("Supporter authentication is not configured")
            request.add_header("Authorization", "Bearer " + self.supporter_token)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                if response.status == 202:
                    return None
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                body = json.loads(exc.read().decode("utf-8"))
                message = body.get("error") or body.get("message") or "Relay request failed"
            except Exception:
                message = "Relay request failed"
            raise RelayHTTPError(exc.code, message) from exc
        except (urllib.error.URLError, TimeoutError, socket.timeout, http.client.HTTPException, ConnectionError) as exc:
            reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
            windows_check = None
            if isinstance(reason, ssl.SSLCertVerificationError):
                windows_check = windows_tls_check(urlsplit(self.base_url).hostname)
            raise RelayConnectionError(connection_message(exc, windows_check=windows_check)) from exc

    def start_pairing(self, game, session_mode="diagnostics", platform="Windows", waiting_room=False,
                      device_label=None, person_name=None, requested_capabilities=None):
        if game is None:
            game_id, game_name = "windows-general", "Windows PC (general assistance)"
        else:
            game_id, game_name = game.id, game.name
        payload = {"game_id": game_id, "game_name": game_name,
                   "device_label": str(device_label or socket.gethostname())[:120],
                   "person_name": str(person_name or "")[:120], "session_mode": session_mode,
                   "platform": platform, "waiting_room": bool(waiting_room)}
        if isinstance(requested_capabilities, dict):
            payload["requested_capabilities"] = {
                name: requested_capabilities.get(name) is True
                for name in ("screen", "commands", "repair", "control")
            }
        return self.post("/v1/device/pairing", payload)

    def poll_device(self, *, pairing_code=None, device_token=None):
        return self.post("/v1/device/poll", {"pairing_code": pairing_code, "device_token": device_token})

    def decide_pairing(self, pairing_code, request_id, allow, device_token=None, grants=None):
        return self.post("/v1/device/pairing-decision", {"pairing_code": pairing_code, "request_id": request_id, "allow": bool(allow), "device_token": device_token, "grants": grants or {}})

    def cancel_pairing(self, pairing_code=None, device_token=None):
        return self.post("/v1/device/cancel", {"pairing_code": pairing_code, "device_token": device_token})

    def decide_diagnostics(self, device_token, request_id, allow, include_logs=False):
        return self.post("/v1/device/diagnostics-decision", {"device_token": device_token, "request_id": request_id, "allow": bool(allow), "include_logs": bool(include_logs)})

    def publish_report(self, device_token, request_id, report):
        return self.post("/v1/device/report", {"device_token": device_token, "request_id": request_id, "report": report})

    def end_device_session(self, device_token):
        return self.post("/v1/device/end", {"device_token": device_token})

    def decide_assistance(self, device_token, request_id, allow):
        return self.post("/v1/device/assistance-decision", {"device_token": device_token, "request_id": request_id, "allow": bool(allow)})

    def publish_assistance_result(self, device_token, request_id, result):
        return self.post("/v1/device/assistance-result", {"device_token": device_token, "request_id": request_id, "result": result})

    def pause_assistance(self, device_token, paused=True):
        return self.post("/v1/device/assistance-pause", {"device_token": device_token, "paused": bool(paused)})

    def mcp_call(self, name, arguments, request_id=1):
        return self.post("/mcp", {"jsonrpc": "2.0", "id": request_id, "method": "tools/call", "params": {"name": name, "arguments": arguments}}, supporter=True)

    def mcp_list_tools(self):
        return self.post("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}, supporter=True)

    def supporter_call(self, name, arguments):
        response = self.mcp_call(name, arguments)
        if "error" in response:
            raise RuntimeError(response["error"]["message"])
        return response["result"]["structuredContent"]

    def supporter_pair(self, pairing_code):
        return self.supporter_call("pair_device", {"pairing_code": pairing_code})

    def supporter_list_join_requests(self):
        return self.supporter_call("list_join_requests", {})["requests"]

    def supporter_clear_expired_join_requests(self):
        return self.supporter_call("clear_expired_join_requests", {})

    def supporter_accept_join_request(self, device_id, requested_capabilities=None):
        return self.supporter_call("accept_join_request", {"device_id": device_id, "requested_capabilities": requested_capabilities or {}})

    def supporter_accept_join_requests(self, requests):
        return self.supporter_call("accept_join_requests", {"requests": list(requests)})

    def supporter_deny_join_request(self, device_id):
        return self.supporter_call("deny_join_request", {"device_id": device_id})

    def supporter_deny_join_requests(self, device_ids):
        return self.supporter_call("deny_join_requests", {"device_ids": list(device_ids)})

    def supporter_list_devices(self):
        return self.supporter_call("list_devices", {})["devices"]

    def supporter_request_diagnostics(self, device_id):
        return self.supporter_call("request_diagnostics", {"device_id": device_id})

    def supporter_get_diagnostics(self, request_id):
        return self.supporter_call("get_diagnostics", {"request_id": request_id})

    def supporter_end_session(self, device_id):
        return self.supporter_call("end_diagnostics_session", {"device_id": device_id})

    def supporter_list_windows(self, device_id):
        return self.supporter_call("list_remote_windows", {"device_id": device_id})

    def supporter_screenshot(self, device_id, window_id=""):
        return self.supporter_call("capture_remote_screen", {"device_id": device_id, "window_id": window_id})

    def supporter_run_diagnostic(self, device_id, operation):
        return self.supporter_call("run_remote_diagnostic", {"device_id": device_id, "operation": operation})

    def supporter_run_command(self, device_id, command):
        return self.supporter_call("run_remote_command", {"device_id": device_id, "command": command})

    def supporter_input(self, device_id, action, **parameters):
        return self.supporter_call("send_remote_input", {"device_id": device_id, "action": action, **parameters})

    def supporter_accessibility(self, device_id, action, **parameters):
        return self.supporter_call("remote_accessibility", {"device_id": device_id, "action": action, **parameters})

    def supporter_get_assistance_result(self, request_id):
        return self.supporter_call("get_remote_assistance_result", {"request_id": request_id})

    def supporter_pause_control(self, device_id):
        return self.supporter_call("pause_remote_control", {"device_id": device_id})

    def supporter_end_assistance(self, device_id):
        return self.supporter_call("end_remote_assistance", {"device_id": device_id})

    def supporter_run_assistance_batch(self, device_ids, task, parallel=False):
        return self.supporter_call("run_remote_assistance_batch", {"device_ids": list(device_ids), "task": dict(task), "parallel": bool(parallel)})
