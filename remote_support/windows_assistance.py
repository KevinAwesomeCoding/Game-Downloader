"""Windows operations for owner-approved remote assistance.

Screen capture, input, diagnostics, and commands are called only after the
visible Qt session UI has approved the request. Commands run with the current
Game Installer process token, with bounded runtime and returned output.
"""

from __future__ import annotations

import ctypes
import platform
import shutil
import subprocess
import sys
import threading
import time
from ctypes import wintypes

from PyQt6.QtCore import QBuffer, QByteArray, QIODevice, Qt
from PyQt6.QtWidgets import QApplication

user32 = ctypes.windll.user32 if sys.platform == "win32" else None
if user32 is not None:
    user32.IsWindowVisible.argtypes = [wintypes.HWND]; user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]; user32.IsIconic.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]; user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]; user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.c_void_p]; user32.GetWindowRect.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.EnumWindows.argtypes = [ctypes.c_void_p, wintypes.LPARAM]; user32.EnumWindows.restype = wintypes.BOOL
    user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]; user32.SetCursorPos.restype = wintypes.BOOL
    user32.SendInput.argtypes = [wintypes.UINT, ctypes.c_void_p, ctypes.c_int]; user32.SendInput.restype = wintypes.UINT

_KEYS = {
    "ENTER": 0x0D, "ESC": 0x1B, "TAB": 0x09, "SPACE": 0x20,
    "BACKSPACE": 0x08, "DELETE": 0x2E, "UP": 0x26, "DOWN": 0x28,
    "LEFT": 0x25, "RIGHT": 0x27, "HOME": 0x24, "END": 0x23,
}
_PROCESSENTRY32W = None
MAX_COMMAND_CHARS = 4000
MAX_COMMAND_OUTPUT_CHARS = 48 * 1024
# UTF-8 may need four bytes per Unicode code point. Keep a strict per-stream
# memory bound while draining excess output so the child cannot block on a full
# pipe and prevent its runtime limit from taking effect.
MAX_COMMAND_OUTPUT_BYTES = MAX_COMMAND_OUTPUT_CHARS * 4
MAX_COMMAND_SECONDS = 35


def _require_windows():
    if user32 is None:
        raise RuntimeError("Remote assistance is currently supported on Windows only")


def process_is_elevated():
    """Return whether this process has an elevated Windows access token."""
    _require_windows()
    TOKEN_QUERY = 0x0008
    TokenElevation = 20
    class TOKEN_ELEVATION(ctypes.Structure):
        _fields_ = [("TokenIsElevated", wintypes.DWORD)]
    token = wintypes.HANDLE()
    advapi32 = ctypes.windll.advapi32
    kernel32 = ctypes.windll.kernel32
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    advapi32.GetTokenInformation.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)):
        raise OSError("Windows could not check this app's permission level")
    try:
        elevation = TOKEN_ELEVATION()
        returned = wintypes.DWORD()
        if not advapi32.GetTokenInformation(token, TokenElevation, ctypes.byref(elevation), ctypes.sizeof(elevation), ctypes.byref(returned)):
            raise OSError("Windows could not check this app's permission level")
        return bool(elevation.TokenIsElevated)
    finally:
        kernel32.CloseHandle(token)


def list_visible_windows():
    """Return visible, titled top-level windows, excluding this helper dialog."""
    _require_windows()
    rows = []
    current_pid = ctypes.windll.kernel32.GetCurrentProcessId()
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    @callback_type
    def visit(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        title = ctypes.create_unicode_buffer(min(length + 1, 512))
        user32.GetWindowTextW(hwnd, title, len(title))
        if not title.value:
            return True
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)) or rect.right - rect.left < 40 or rect.bottom - rect.top < 30:
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        # Exclude every Game Installer-owned window, including consent dialogs
        # whose title might include a game name or a one-time pairing code.
        if pid.value == current_pid:
            return True
        rows.append({
            "window_id": str(int(hwnd)), "title": title.value[:240], "process_id": int(pid.value),
            "bounds": {"left": rect.left, "top": rect.top, "width": max(0, rect.right - rect.left), "height": max(0, rect.bottom - rect.top)},
        })
        return True

    user32.EnumWindows(visit, 0)
    return rows[:100]


def system_summary():
    """Small, read-only process-local diagnostic summary; no logs or commands."""
    _require_windows()
    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
    memory = MEMORYSTATUSEX()
    memory.dwLength = ctypes.sizeof(memory)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):
        raise OSError("Windows could not read memory status")
    return {
        "os": f"{platform.system()} {platform.release()} ({platform.version()[:80]})",
        "architecture": platform.machine()[:80], "python": platform.python_version(),
        "processor": platform.processor()[:160],
        "memory_total_gb": round(memory.ullTotalPhys / (1024 ** 3), 2),
        "memory_available_gb": round(memory.ullAvailPhys / (1024 ** 3), 2),
    }


def list_processes():
    """Read process names using Toolhelp; never invokes tasklist or a shell."""
    _require_windows()
    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]; kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]; kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]; kernel32.CloseHandle.restype = wintypes.BOOL
    snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    invalid = ctypes.c_void_p(-1).value
    if snapshot == invalid:
        raise OSError("Windows could not read the process list")
    rows = []
    entry = PROCESSENTRY32W(); entry.dwSize = ctypes.sizeof(entry)
    try:
        ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok and len(rows) < 250:
            rows.append({"process_id": int(entry.th32ProcessID), "name": entry.szExeFile[:180]})
            entry.dwSize = ctypes.sizeof(entry)
            ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return rows


def run_approved_command(command, *, timeout=MAX_COMMAND_SECONDS, cancel_event=None):
    """Run one owner-approved PowerShell script as this user, without elevation.

    The script is sent over stdin rather than placed in the process command
    line. Output is returned to the caller and is never written to a log/file.
    """
    _require_windows()
    if not isinstance(command, str) or not command.strip() or len(command) > MAX_COMMAND_CHARS:
        raise ValueError(f"Command must contain 1 to {MAX_COMMAND_CHARS} characters")
    if "\x00" in command:
        raise ValueError("Command contains an invalid NUL character")
    executable = shutil.which("pwsh.exe") or shutil.which("powershell.exe") or shutil.which("powershell")
    if not executable:
        raise RuntimeError("PowerShell is not installed or could not be found")
    bounded_timeout = max(1, min(int(timeout), MAX_COMMAND_SECONDS))
    kwargs = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "shell": False, "bufsize": 0}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    process = subprocess.Popen(
        [executable, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", "-"],
        **kwargs,
    )
    deadline = time.monotonic() + bounded_timeout
    output = bytearray()
    error_output = bytearray()
    output_truncated = threading.Event()

    def drain(stream, target):
        try:
            while True:
                chunk = stream.read(8192)
                if not chunk:
                    return
                remaining = MAX_COMMAND_OUTPUT_BYTES - len(target)
                if remaining > 0:
                    target.extend(chunk[:remaining])
                if len(chunk) > remaining:
                    output_truncated.set()
        except OSError:
            return

    def send_command():
        remaining = memoryview(command.encode("utf-8"))
        try:
            while remaining:
                written = process.stdin.write(remaining)
                if not written:
                    break
                remaining = remaining[written:]
        except (BrokenPipeError, OSError):
            pass
        finally:
            try:
                process.stdin.close()
            except OSError:
                pass

    stdout_reader = threading.Thread(target=drain, args=(process.stdout, output), daemon=True)
    stderr_reader = threading.Thread(target=drain, args=(process.stderr, error_output), daemon=True)
    input_writer = threading.Thread(target=send_command, daemon=True)
    stdout_reader.start()
    stderr_reader.start()
    input_writer.start()
    timed_out = False
    cancelled = False

    def terminate_process_tree():
        """Stop PowerShell and its still-running descendants on cancellation."""
        if process.poll() is not None:
            return
        if sys.platform == "win32":
            taskkill = shutil.which("taskkill.exe")
            if taskkill:
                try:
                    subprocess.run(
                        [taskkill, "/PID", str(process.pid), "/T", "/F"],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL, check=False, timeout=3,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                except (OSError, subprocess.TimeoutExpired):
                    pass
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()

    try:
        while process.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                terminate_process_tree()
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                terminate_process_tree()
                break
            time.sleep(min(0.05, remaining))
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    except Exception:
        if process.poll() is None:
            process.kill(); process.wait()
        raise
    finally:
        for thread in (input_writer, stdout_reader, stderr_reader):
            thread.join(timeout=2)
        for stream in (process.stdin, process.stdout, process.stderr):
            try:
                stream.close()
            except OSError:
                pass
    stdout = output.decode("utf-8", errors="replace")
    stderr = error_output.decode("utf-8", errors="replace")
    return {
        "exit_code": None if timed_out or cancelled else int(process.returncode),
        "stdout": stdout[:MAX_COMMAND_OUTPUT_CHARS],
        "stderr": stderr[:MAX_COMMAND_OUTPUT_CHARS],
        "truncated": output_truncated.is_set() or len(stdout) > MAX_COMMAND_OUTPUT_CHARS or len(stderr) > MAX_COMMAND_OUTPUT_CHARS,
        "timed_out": timed_out,
        "cancelled": cancelled,
        "elevated": process_is_elevated(),
    }


def capture_screenshot(window_id=""):
    """Capture a single visible window or primary display, bounded JPEG bytes."""
    _require_windows()
    app = QApplication.instance()
    if app is None or app.primaryScreen() is None:
        raise RuntimeError("The Windows display is unavailable")
    hwnd = 0
    if window_id:
        try:
            hwnd = int(window_id)
        except (TypeError, ValueError):
            raise ValueError("Window id is invalid")
        allowed = {int(item["window_id"]) for item in list_visible_windows()}
        if hwnd not in allowed:
            raise ValueError("Choose a visible window from the current window list")
    pixmap = app.primaryScreen().grabWindow(hwnd)
    if pixmap.isNull():
        raise RuntimeError("Windows did not provide a screenshot")
    if pixmap.width() > 1024 or pixmap.height() > 640:
        pixmap = pixmap.scaled(1024, 640, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    data = QByteArray()
    buffer = QBuffer(data)
    if not buffer.open(QIODevice.OpenModeFlag.WriteOnly) or not pixmap.save(buffer, "JPEG", 58):
        raise RuntimeError("Screenshot could not be encoded")
    buffer.close()
    if data.size() > 300 * 1024:
        raise RuntimeError("Screenshot is larger than the relay limit")
    return bytes(data)


def perform_mouse_keyboard(task, control_allowed=None):
    """Perform one schema-bounded action. Returns only a small acknowledgement."""
    _require_windows()
    action = task.get("action")
    is_allowed = control_allowed or (lambda: True)
    if not is_allowed():
        raise PermissionError("Remote control was paused")
    if action not in {"click", "move", "scroll", "key", "text"}:
        raise ValueError("Unsupported input action")
    if action == "text":
        text = task.get("text")
        if not isinstance(text, str) or not text or len(text) > 200:
            raise ValueError("Text input must be 1 to 200 characters")
        units = text.encode("utf-16-le", errors="strict")
        for index in range(0, len(units), 2):
            if not is_allowed(): raise PermissionError("Remote control was paused")
            code = int.from_bytes(units[index:index + 2], "little")
            _send_key(code, True, unicode=True)
            _send_key(code, False, unicode=True)
        return {"status": "sent", "characters": len(text)}
    if action == "key":
        if not is_allowed(): raise PermissionError("Remote control was paused")
        key = task.get("key")
        if key in _KEYS:
            _send_key(_KEYS[key], True); _send_key(_KEYS[key], False)
        elif key in {"CTRL+L", "CTRL+C", "CTRL+V"}:
            vk = {"CTRL+L": 0x4C, "CTRL+C": 0x43, "CTRL+V": 0x56}[key]
            _send_key(0x11, True); _send_key(vk, True); _send_key(vk, False); _send_key(0x11, False)
        else:
            raise ValueError("Keyboard key is not supported")
        return {"status": "sent", "key": key}
    if action in {"move", "click"}:
        if not is_allowed(): raise PermissionError("Remote control was paused")
        x, y = task.get("x"), task.get("y")
        if not isinstance(x, int) or not isinstance(y, int) or not (0 <= x <= 10000 and 0 <= y <= 10000):
            raise ValueError("Mouse coordinates are invalid")
        width, height = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
        px = round(x * max(1, width - 1) / 10000)
        py = round(y * max(1, height - 1) / 10000)
        if not user32.SetCursorPos(px, py): raise OSError("Windows could not move the pointer")
        if action == "click":
            _mouse_button(True); _mouse_button(False)
        return {"status": "sent", "action": action}
    delta = task.get("delta")
    if not is_allowed(): raise PermissionError("Remote control was paused")
    if not isinstance(delta, int) or not -1200 <= delta <= 1200:
        raise ValueError("Scroll amount is invalid")
    user32.mouse_event(0x0800, 0, 0, ctypes.c_long(delta).value, 0)
    return {"status": "sent", "action": "scroll"}


def _send_key(code, down, unicode=False):
    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_void_p)]
    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_void_p)]
    class INPUTUNION(ctypes.Union):
        # INPUT's union is sized by MOUSEINPUT on 64-bit Windows (32 bytes).
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]
    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("union", INPUTUNION)]
    flags = (0x0004 if unicode else 0) | (0 if down else 0x0002)
    inp = INPUT(1, INPUTUNION(ki=KEYBDINPUT(0 if unicode else code, code if unicode else 0, flags, 0, None)))
    sent = user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
    if sent != 1:
        error_code = ctypes.windll.kernel32.GetLastError()
        raise OSError(f"Windows blocked the keyboard action (SendInput={sent}, error={error_code}); elevated or secure desktop prompts cannot be controlled")


def _mouse_button(down):
    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_void_p)]
    class INPUTUNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT)]
    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("union", INPUTUNION)]
    inp = INPUT(0, INPUTUNION(mi=MOUSEINPUT(0, 0, 0, 0x0002 if down else 0x0004, 0, None)))
    if user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT)) != 1:
        raise OSError("Windows blocked the mouse action; elevated or secure desktop prompts cannot be controlled")
