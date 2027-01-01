"""The Windows window for choosing a folder.

Uses IFileOpenDialog through ctypes, because the bundled Python has no tkinter. The window runs in its own process,
so an Explorer add-on that hangs or crashes cannot take ScriptCut down with it.

    python folder_picker.py "Window title"     -> prints {"folder": "..."} as JSON, or null after Cancel
"""
from __future__ import annotations

import ctypes
import json
import subprocess
import sys
import threading
import uuid
from ctypes import wintypes
from typing import Optional

TIMEOUT_SEC = 15 * 60
_ONE_AT_A_TIME = threading.Lock()


class PickerBusy(RuntimeError):
    """A File Explorer window from ScriptCut is already open."""


class PickerFailed(RuntimeError):
    """File Explorer could not be opened."""


def pick(title: str) -> Optional[str]:
    """Open the window on this PC and wait. None when the user cancels."""
    if sys.platform != "win32":
        raise PickerFailed("Choosing a folder only works on Windows.")
    if not _ONE_AT_A_TIME.acquire(blocking=False):
        raise PickerBusy("A File Explorer window is already open. Look for it on the taskbar.")
    try:
        run = subprocess.run([sys.executable, "-I", "-B", __file__, title], capture_output=True, text=True,
                             encoding="utf-8", timeout=TIMEOUT_SEC, creationflags=subprocess.CREATE_NO_WINDOW)
        if run.returncode != 0:
            raise PickerFailed("File Explorer could not be opened: " + (run.stderr or "").strip()[-200:])
        return json.loads(run.stdout)["folder"]
    except subprocess.TimeoutExpired:
        return None
    finally:
        _ONE_AT_A_TIME.release()


# ---------------------------------------------------------------- the window itself (separate process)
class _Guid(ctypes.Structure):
    _fields_ = [("raw", ctypes.c_ubyte * 16)]

    def __init__(self, text: str):
        super().__init__((ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(text).bytes_le))


_CLSID_DIALOG = "DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7"
_IID_DIALOG = "D57C7288-D4AD-4768-BE02-9D969532D960"
_REMEMBER_AS = "6F0F5C57-7C0B-4B0E-9A43-0C2B5B7E1803"
_PICK_FOLDERS, _FILE_SYSTEM_ONLY = 0x20, 0x40
_CANCELLED = 0x800704C7
_FILE_PATH = 0x80058000


def _call(obj, slot: int, *args, types=(), check=True) -> int:
    """Call method number `slot` of a COM object."""
    table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    method = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *types)(table[slot])
    code = method(obj, *args) & 0xFFFFFFFF
    if check and code & 0x80000000:
        raise OSError(f"Windows error 0x{code:08X}")
    return code


def _show(title: str) -> Optional[str]:
    user32, ole32 = ctypes.windll.user32, ctypes.windll.ole32
    pointer = ctypes.POINTER(ctypes.c_void_p)
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))    # sharp text on scaled screens
    except AttributeError:
        pass
    ole32.CoInitializeEx(None, 2)
    # An invisible always-on-top owner keeps the window in front of the browser that asked for it.
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU,
                                       wintypes.HINSTANCE, wintypes.LPVOID]
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    x, y = user32.GetSystemMetrics(0) // 2, user32.GetSystemMetrics(1) // 3
    owner = user32.CreateWindowExW(0x8 | 0x80, "STATIC", "ScriptCut", 0x80000000 | 0x10000000, x, y, 0, 0,
                                   None, None, None, None)
    user32.SetForegroundWindow(owner)

    dialog = ctypes.c_void_p()
    code = ole32.CoCreateInstance(ctypes.byref(_Guid(_CLSID_DIALOG)), None, 1, ctypes.byref(_Guid(_IID_DIALOG)),
                                  ctypes.byref(dialog)) & 0xFFFFFFFF
    if code:
        raise OSError(f"Windows error 0x{code:08X}")
    remember = _Guid(_REMEMBER_AS)
    _call(dialog, 24, ctypes.byref(remember), types=[ctypes.POINTER(_Guid)])            # reopen in the last folder
    options = wintypes.DWORD()
    _call(dialog, 10, ctypes.byref(options), types=[ctypes.POINTER(wintypes.DWORD)])
    _call(dialog, 9, options.value | _FILE_SYSTEM_ONLY | _PICK_FOLDERS, types=[wintypes.DWORD])
    _call(dialog, 17, title, types=[wintypes.LPCWSTR])
    code = _call(dialog, 3, owner, types=[wintypes.HWND], check=False)
    if code == _CANCELLED:
        return None
    if code & 0x80000000:
        raise OSError(f"Windows error 0x{code:08X}")

    item, text = ctypes.c_void_p(), ctypes.c_void_p()
    _call(dialog, 20, ctypes.byref(item), types=[pointer])
    _call(item, 5, _FILE_PATH, ctypes.byref(text), types=[wintypes.DWORD, pointer])
    folder = ctypes.wstring_at(text.value)
    ole32.CoTaskMemFree(text)
    return folder


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps({"folder": _show(sys.argv[1])}))
