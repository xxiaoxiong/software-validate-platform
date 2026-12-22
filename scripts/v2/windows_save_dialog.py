"""Operate only the native Save dialog owned by the named test browser window."""
import ctypes
import time
from ctypes import wintypes
from pathlib import Path


def save_as(browser_title: str, destination: Path, *, timeout: float = 30) -> None:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    enum_callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = (enum_callback, wintypes.LPARAM)
    user32.EnumChildWindows.argtypes = (wintypes.HWND, enum_callback, wintypes.LPARAM)
    user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user32.GetDlgCtrlID.argtypes = (wintypes.HWND,)
    user32.IsWindowVisible.argtypes = (wintypes.HWND,)
    user32.GetWindow.argtypes = (wintypes.HWND, wintypes.UINT)
    user32.GetWindow.restype = wintypes.HWND
    user32.SendMessageTimeoutW.argtypes = (
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM, wintypes.UINT,
        wintypes.UINT, ctypes.POINTER(ctypes.c_size_t),
    )
    user32.SendMessageTimeoutW.restype = wintypes.LPARAM
    user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    def enumerate_windows(owner=None):
        windows = []

        @enum_callback
        def record(handle, _):
            title = ctypes.create_unicode_buffer(256)
            name = ctypes.create_unicode_buffer(128)
            user32.GetWindowTextW(handle, title, len(title))
            user32.GetClassNameW(handle, name, len(name))
            if user32.IsWindowVisible(handle):
                windows.append((handle, title.value, name.value))
            return True

        if owner:
            user32.EnumChildWindows(owner, record, 0)
        else:
            user32.EnumWindows(record, 0)
        return windows

    if not destination.is_absolute() or not destination.parent.is_dir() or destination.exists():
        raise ValueError("Choose a new absolute file in the dedicated test output directory")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        windows = enumerate_windows()
        browsers = [window for window, title, cls in windows if cls == "Chrome_WidgetWin_1" and title.startswith(browser_title)]
        if len(browsers) == 1:
            for dialog, _, cls in windows:
                if cls != "#32770" or user32.GetWindow(dialog, 4) != browsers[0]:
                    continue
                children = enumerate_windows(dialog)
                filename = next((handle for handle, _, cls in children if cls == "Edit" and user32.GetDlgCtrlID(handle) == 1001), None)
                save = next((handle for handle, _, cls in children if cls == "Button" and user32.GetDlgCtrlID(handle) == 1), None)
                if filename and save:
                    text = ctypes.create_unicode_buffer(str(destination))
                    value = ctypes.c_size_t()
                    # WM_SETTEXT and WM_COMMAND(IDOK) operate the real filename and Save controls.
                    accepted = user32.SendMessageTimeoutW(filename, 0x000C, 0, ctypes.addressof(text), 2, 3000, ctypes.byref(value))
                    if not accepted or not value.value or not user32.PostMessageW(dialog, 0x0111, 1, save):
                        raise OSError("The native Save dialog rejected the test path")
                    return
        time.sleep(0.2)
    raise TimeoutError("The named Chrome window did not open its native Save dialog")
