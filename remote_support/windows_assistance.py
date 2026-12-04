"""Bounded, Windows-only operations for consented remote assistance.

This module never starts a shell or launches a process. Screen capture and input
are one-shot operations and are called only after the visible Qt session UI has
approved/granted that capability.
"""

from __future__ import annotations

import ctypes
import platform
import sys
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


def _require_windows():
    if user32 is None:
        raise RuntimeError("Remote assistance is currently supported on Windows only")


def list_visible_windows():
    """Return visible, titled top-level windows, excluding this helper dialog."""
    _require_windows()
    rows = []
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
        if not title.value or title.value.startswith("Remote assistance"):
            return True
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)) or rect.right - rect.left < 40 or rect.bottom - rect.top < 30:
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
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
