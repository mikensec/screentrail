"""Best-effort lookup of the focused window: returns (app_name, window_title)."""
from __future__ import annotations

import subprocess
import sys
import threading
import time

import psutil

_cache: tuple[float, tuple[str, str]] = (0.0, ("", ""))
_lock = threading.Lock()


def active_window(max_age: float = 0.3) -> tuple[str, str]:
    global _cache
    with _lock:
        if time.time() - _cache[0] < max_age:
            return _cache[1]
        try:
            if sys.platform.startswith("linux"):
                result = _linux()
            elif sys.platform == "darwin":
                result = _mac()
            elif sys.platform == "win32":
                result = _windows()
            else:
                result = ("", "")
        except Exception:
            result = ("", "")
        _cache = (time.time(), result)
        return result


def _proc_name(pid: int | None) -> str:
    try:
        return psutil.Process(pid).name() if pid else ""
    except Exception:
        return ""


_xdisplay = None


def _linux() -> tuple[str, str]:
    global _xdisplay
    from Xlib import X, display  # python-xlib ships with pynput on Linux

    if _xdisplay is None:
        _xdisplay = display.Display()
    d = _xdisplay
    root = d.screen().root
    net_active = d.intern_atom("_NET_ACTIVE_WINDOW")
    prop = root.get_full_property(net_active, X.AnyPropertyType)
    if not prop or not prop.value or not prop.value[0]:
        return ("", "")
    win = d.create_resource_object("window", prop.value[0])
    title = ""
    name = win.get_full_property(d.intern_atom("_NET_WM_NAME"), d.intern_atom("UTF8_STRING"))
    if name and name.value:
        title = name.value.decode("utf-8", "replace") if isinstance(name.value, bytes) else str(name.value)
    else:
        title = win.get_wm_name() or ""
    pid_prop = win.get_full_property(d.intern_atom("_NET_WM_PID"), X.AnyPropertyType)
    app = _proc_name(int(pid_prop.value[0])) if pid_prop and pid_prop.value else ""
    if not app:
        cls = win.get_wm_class()
        app = cls[1] if cls else ""
    return (app, title)


_MAC_SCRIPT = '''
tell application "System Events"
  set p to first application process whose frontmost is true
  set n to name of p
  set t to ""
  try
    set t to name of front window of p
  end try
end tell
return n & "\n" & t
'''


def _mac() -> tuple[str, str]:
    out = subprocess.run(["osascript", "-e", _MAC_SCRIPT], capture_output=True, text=True,
                         timeout=2).stdout
    app, _, title = out.strip().partition("\n")
    return (app, title)


def _windows() -> tuple[str, str]:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return (_proc_name(pid.value), buf.value)
