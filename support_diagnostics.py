"""Privacy-conscious local diagnostics for an explicitly selected game."""

from __future__ import annotations

import json
import os
import platform
import re
import sys
from datetime import datetime, timezone
from pathlib import Path


REPORT_VERSION = 1
MAX_LOG_BYTES = 256 * 1024
_URL_RE = re.compile(r"\b(?:https?|ftp)://[^\s<>\"']+", re.IGNORECASE)
_SECRET_RE = re.compile(
    r"(?i)\b(authorization|access[_ -]?token|refresh[_ -]?token|api[_ -]?key|"
    r"password|passwd|cookie|session[_ -]?id)\b\s*[:=]\s*([^\s,;]+)"
)
_USER_PATH_RE = re.compile(r"(?i)([a-z]:\\Users\\)[^\\\s]+")
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")


def _safe_text(value):
    text = str(value or "")
    text = _URL_RE.sub("[URL redacted]", text)
    text = _SECRET_RE.sub(r"\1=[redacted]", text)
    text = _USER_PATH_RE.sub(r"\1[redacted]", text)
    return _IPV4_RE.sub("[IP redacted]", text)


def read_sanitized_log(path, *, max_bytes=MAX_LOG_BYTES):
    """Return a bounded tail of a log after removing common private values."""
    try:
        with open(path, "rb") as stream:
            stream.seek(0, os.SEEK_END)
            size = stream.tell()
            stream.seek(max(0, size - max_bytes))
            raw = stream.read(max_bytes)
    except OSError:
        return None
    text = raw.decode("utf-8", errors="replace")
    if size > max_bytes:
        text = "[Earlier log content omitted to limit report size]\n" + text
    return _safe_text(text)


def _memory_gb():
    if sys.platform == "win32":
        try:
            import ctypes

            class _MemoryStatus(ctypes.Structure):
                _fields_ = [
                    ("length", ctypes.c_ulong), ("memory_load", ctypes.c_ulong),
                    ("total_phys", ctypes.c_ulonglong), ("available_phys", ctypes.c_ulonglong),
                    ("total_page_file", ctypes.c_ulonglong), ("available_page_file", ctypes.c_ulonglong),
                    ("total_virtual", ctypes.c_ulonglong), ("available_virtual", ctypes.c_ulonglong),
                    ("available_extended_virtual", ctypes.c_ulonglong),
                ]

            status = _MemoryStatus()
            status.length = ctypes.sizeof(status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return round(status.total_phys / (1024 ** 3), 1)
        except (AttributeError, OSError, TypeError):
            pass
    return None


def system_summary():
    """Collect coarse OS and hardware details without host/user identifiers."""
    return {
        "os": _safe_text(f"{platform.system()} {platform.release()} {platform.version()}"),
        "architecture": platform.machine(),
        "python": platform.python_version(),
        "processor": _safe_text(platform.processor())[:160],
        "memory_gb": _memory_gb(),
    }


def matching_crash_dump_metadata(game_executable, *, crash_dir=None):
    """List metadata only for recent Windows Error Reporting dumps of the game."""
    if sys.platform != "win32" or not game_executable:
        return []
    root = Path(crash_dir or Path(os.environ.get("LOCALAPPDATA", "")) / "CrashDumps")
    stem = Path(game_executable).stem.casefold()
    if not stem or not root.is_dir():
        return []
    found = []
    try:
        for entry in root.iterdir():
            name = entry.name.casefold()
            if (entry.is_file() and entry.suffix.casefold() == ".dmp"
                    and (entry.stem.casefold() == stem or name.startswith(stem + "."))):
                try:
                    info = entry.stat()
                except OSError:
                    continue
                found.append({
                    "file": f"{stem}.dmp",
                    "size_mb": round(info.st_size / (1024 * 1024), 2),
                    "modified_utc": datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat(),
                    "contents_included": False,
                })
    except OSError:
        return []
    return sorted(found, key=lambda row: row["modified_utc"], reverse=True)[:5]


def build_report(game, install_folder, executable=None, *, include_logs=False, log_paths=None,
                 crash_dir=None, now=None):
    """Build an in-memory report; no network or filesystem writes are performed."""
    game_id = getattr(game, "id", "")
    game_name = getattr(game, "name", "Selected game")
    folder = Path(install_folder) if install_folder else None
    exe_name = Path(executable).name if executable else None
    report = {
        "schema_version": REPORT_VERSION,
        "collected_at_utc": (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(),
        "game": {
            "id": _safe_text(game_id),
            "name": _safe_text(game_name),
            "install_folder_name": folder.name if folder else None,
            "executable_name": _safe_text(exe_name) if exe_name else None,
            "install_folder_found": bool(folder and folder.is_dir()),
        },
        "system": system_summary(),
        "crash_dumps": matching_crash_dump_metadata(executable, crash_dir=crash_dir),
    }
    if include_logs:
        report["app_logs"] = {}
        for label, path in (log_paths or {}).items():
            text = read_sanitized_log(path)
            if text:
                report["app_logs"][_safe_text(label)[:80]] = text
    return report


def format_report(report):
    """Render a stable, readable preview and export representation."""
    return json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
