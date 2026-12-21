"""Zero-dependency Windows System Tray (hidden icon tray) helper for Just a Token Meter.

Uses pure Win32 ctypes (`Shell_NotifyIconW`, `CreateIconIndirect`, `TrackPopupMenu`) so
no third-party packages (Pillow / pystray) are required. Safely no-ops on macOS/Linux.
"""

from __future__ import annotations

import ctypes
import math
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable


class SystemTrayIcon:
    """Manages a Windows notification-area (hidden tray) icon on a background message loop."""

    def __init__(
        self,
        tooltip: str = "Just a Token Meter",
        on_show: Callable[[], None] | None = None,
        on_toggle_compact: Callable[[], None] | None = None,
        on_refresh: Callable[[], None] | None = None,
        on_quit: Callable[[], None] | None = None,
    ) -> None:
        self.tooltip = tooltip[:127]
        self._on_show = on_show
        self._on_toggle_compact = on_toggle_compact
        self._on_refresh = on_refresh
        self._on_quit = on_quit
        self._hwnd = None
        self._hicon = None
        self._thread: threading.Thread | None = None
        self._stopped = threading.Event()
        self._wndproc_ref = None

    def start(self) -> None:
        if sys.platform != "win32":
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._stopped.clear()
        self._thread = threading.Thread(target=self._run_win32, name="TokenMeterTray", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if sys.platform != "win32":
            return
        self._stopped.set()
        hwnd = self._hwnd
        if hwnd:
            try:
                WM_CLOSE = 0x0010
                ctypes.windll.user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            except Exception:
                pass

    def notify(self, title: str, message: str, chime: bool = True) -> None:
        """Displays a 100% local native desktop notification (+ optional gentle chime)."""
        clean_title = (title or "Just a Token Meter").strip()[:63]
        clean_msg = (message or "").strip()[:255]
        if not clean_msg:
            return

        def _worker() -> None:
            if sys.platform == "win32":
                if chime:
                    try:
                        import winsound

                        winsound.MessageBeep(winsound.MB_ICONASTERISK)
                    except Exception:
                        pass
                hwnd = self._hwnd
                if hwnd:
                    try:
                        from ctypes import wintypes

                        NIM_MODIFY = 0x00000001
                        NIF_INFO = 0x00000010
                        NIIF_INFO = 0x00000001

                        class _NID(ctypes.Structure):
                            _fields_ = [
                                ("cbSize", wintypes.DWORD),
                                ("hWnd", wintypes.HWND),
                                ("uID", wintypes.UINT),
                                ("uFlags", wintypes.UINT),
                                ("uCallbackMessage", wintypes.UINT),
                                ("hIcon", wintypes.HICON),
                                ("szTip", wintypes.WCHAR * 128),
                                ("dwState", wintypes.DWORD),
                                ("dwStateMask", wintypes.DWORD),
                                ("szInfo", wintypes.WCHAR * 256),
                                ("uTimeoutOrVersion", wintypes.UINT),
                                ("szInfoTitle", wintypes.WCHAR * 64),
                                ("dwInfoFlags", wintypes.DWORD),
                            ]

                        nid = _NID()
                        nid.cbSize = ctypes.sizeof(_NID)
                        nid.hWnd = hwnd
                        nid.uID = 1
                        nid.uFlags = NIF_INFO
                        nid.szInfoTitle = clean_title
                        nid.szInfo = clean_msg
                        nid.dwInfoFlags = NIIF_INFO
                        ctypes.windll.shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))
                    except Exception:
                        pass
            elif sys.platform == "darwin":
                try:
                    esc_t = clean_title.replace("\\", "\\\\").replace('"', '\\"')
                    esc_m = clean_msg.replace("\\", "\\\\").replace('"', '\\"')
                    snd = ' sound name "Glass"' if chime else ""
                    subprocess.run(
                        ["osascript", "-e", f'display notification "{esc_m}" with title "{esc_t}"{snd}'],
                        timeout=4,
                        check=False,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                except Exception:
                    pass
            else:
                if shutil.which("notify-send"):
                    try:
                        subprocess.run(
                            ["notify-send", clean_title, clean_msg],
                            timeout=4,
                            check=False,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                    except Exception:
                        pass

        threading.Thread(target=_worker, name="TokenMeterNotify", daemon=True).start()

    def _load_app_hicon(self) -> int:
        """Loads assets/token_meter.ico at the small-icon size (0 when missing)."""
        ico = Path(__file__).resolve().parent / "assets" / "token_meter.ico"
        if not ico.exists():
            return 0
        try:
            user32 = ctypes.windll.user32  # type: ignore[attr-defined]
            IMAGE_ICON, LR_LOADFROMFILE = 1, 0x10
            SM_CXSMICON, SM_CYSMICON = 49, 50
            user32.LoadImageW.restype = ctypes.c_void_p
            user32.LoadImageW.argtypes = [
                ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_int, ctypes.c_int, ctypes.c_uint
            ]
            return int(
                user32.LoadImageW(
                    None,
                    str(ico),
                    IMAGE_ICON,
                    user32.GetSystemMetrics(SM_CXSMICON),
                    user32.GetSystemMetrics(SM_CYSMICON),
                    LR_LOADFROMFILE,
                )
                or 0
            )
        except Exception:
            return 0

    def _create_gauge_hicon(self, size: int = 32) -> int:
        """Creates a crisp 32x32 RGBA speedometer/gauge HICON in memory via CreateIconIndirect."""
        from ctypes import wintypes

        gdi32 = ctypes.windll.gdi32
        user32 = ctypes.windll.user32

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", wintypes.DWORD),
                ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD),
            ]

        class ICONINFO(ctypes.Structure):
            _fields_ = [
                ("fIcon", wintypes.BOOL),
                ("xHotspot", wintypes.DWORD),
                ("yHotspot", wintypes.DWORD),
                ("hbmMask", wintypes.HBITMAP),
                ("hbmColor", wintypes.HBITMAP),
            ]

        bmi = BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.biWidth = size
        bmi.biHeight = -size  # top-down DIB
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0  # BI_RGB

        bits = ctypes.c_void_p()
        user32.GetDC.argtypes = [wintypes.HWND]
        user32.GetDC.restype = wintypes.HDC
        user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        user32.ReleaseDC.restype = ctypes.c_int
        hdc = user32.GetDC(0)
        gdi32.CreateDIBSection.argtypes = [
            wintypes.HDC,
            ctypes.POINTER(BITMAPINFOHEADER),
            wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p),
            wintypes.HANDLE,
            wintypes.DWORD,
        ]
        gdi32.CreateDIBSection.restype = wintypes.HBITMAP
        hbm_color = gdi32.CreateDIBSection(hdc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        user32.ReleaseDC(0, hdc)
        if not hbm_color or not bits.value:
            return 0

        # Draw BGRA pixels: dark rounded badge + sky-blue gauge arc + bright white needle
        buf = (ctypes.c_ubyte * (size * size * 4)).from_address(bits.value)
        cx = (size - 1) / 2.0
        cy = (size - 1) / 2.0
        r_badge = size * 0.46
        cy_gauge = size * 0.62
        r_outer = size * 0.34
        r_inner = size * 0.22

        for y in range(size):
            for x in range(size):
                dx = x - cx
                dy = y - cy
                dist = math.hypot(dx, dy)
                idx = (y * size + x) * 4

                # Transparent outside circular badge
                if dist > r_badge:
                    buf[idx : idx + 4] = (0, 0, 0, 0)
                    continue

                # Base dark slate badge (#111827) with subtle border (#38BDF8)
                if dist > r_badge - 1.6:
                    r, g, b, a = 56, 189, 248, 255
                else:
                    r, g, b, a = 17, 24, 39, 255

                # Gauge semi-circle arc centered at (cx, cy_gauge)
                gdx = x - cx
                gdy = cy_gauge - y  # positive upward
                gdist = math.hypot(gdx, gdy)
                if gdy >= -1.0 and r_inner <= gdist <= r_outer:
                    ang = math.atan2(gdy, gdx)  # 0 (right) to pi (left)
                    if ang >= 0.0:
                        if ang > math.pi * 0.30:
                            r, g, b, a = 56, 189, 248, 255  # sky blue active arc
                        else:
                            r, g, b, a = 34, 197, 94, 255   # green right zone

                # Needle pointing up-right at ~52 deg
                ang_n = math.radians(52.0)
                nx, ny = math.cos(ang_n), math.sin(ang_n)
                proj = gdx * nx + gdy * ny
                perp = abs(-gdx * ny + gdy * nx)
                if 0.0 <= proj <= r_outer * 0.92 and perp <= 1.25:
                    r, g, b, a = 248, 250, 252, 255

                # Center hub dot
                if gdist <= 2.3:
                    r, g, b, a = 56, 189, 248, 255

                buf[idx] = b
                buf[idx + 1] = g
                buf[idx + 2] = r
                buf[idx + 3] = a

        gdi32.CreateBitmap.argtypes = [
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.c_void_p,
        ]
        gdi32.CreateBitmap.restype = wintypes.HBITMAP
        hbm_mask = gdi32.CreateBitmap(size, size, 1, 1, None)

        ii = ICONINFO()
        ii.fIcon = True
        ii.xHotspot = 0
        ii.yHotspot = 0
        ii.hbmMask = hbm_mask
        ii.hbmColor = hbm_color

        user32.CreateIconIndirect.argtypes = [ctypes.POINTER(ICONINFO)]
        user32.CreateIconIndirect.restype = wintypes.HICON
        hicon = user32.CreateIconIndirect(ctypes.byref(ii))

        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        gdi32.DeleteObject.restype = wintypes.BOOL
        gdi32.DeleteObject(hbm_color)
        if hbm_mask:
            gdi32.DeleteObject(hbm_mask)
        return int(hicon or 0)

    def _run_win32(self) -> None:
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        shell32 = ctypes.windll.shell32
        kernel32 = ctypes.windll.kernel32

        WM_DESTROY = 0x0002
        WM_CLOSE = 0x0010
        WM_COMMAND = 0x0111
        WM_APP = 0x8000
        WM_TRAYICON = WM_APP + 1
        WM_LBUTTONUP = 0x0202
        WM_LBUTTONDBLCLK = 0x0203
        WM_RBUTTONUP = 0x0205

        NIM_ADD = 0x00000000
        NIM_DELETE = 0x00000002
        NIF_MESSAGE = 0x00000001
        NIF_ICON = 0x00000002
        NIF_TIP = 0x00000004

        MF_STRING = 0x0000
        MF_SEPARATOR = 0x0800
        TPM_RIGHTALIGN = 0x0008
        TPM_BOTTOMALIGN = 0x0020
        TPM_RETURNCMD = 0x0100

        ID_SHOW = 1001
        ID_COMPACT = 1002
        ID_REFRESH = 1003
        ID_QUIT = 1004

        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [
                ("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
            ]

        class NOTIFYICONDATAW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("hWnd", wintypes.HWND),
                ("uID", wintypes.UINT),
                ("uFlags", wintypes.UINT),
                ("uCallbackMessage", wintypes.UINT),
                ("hIcon", wintypes.HICON),
                ("szTip", wintypes.WCHAR * 128),
                ("dwState", wintypes.DWORD),
                ("dwStateMask", wintypes.DWORD),
                ("szInfo", wintypes.WCHAR * 256),
                ("uTimeoutOrVersion", wintypes.UINT),
                ("szInfoTitle", wintypes.WCHAR * 64),
                ("dwInfoFlags", wintypes.DWORD),
            ]

        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = LRESULT
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.DestroyWindow.restype = wintypes.BOOL
        user32.DestroyIcon.argtypes = [wintypes.HICON]
        user32.DestroyIcon.restype = wintypes.BOOL
        user32.CreatePopupMenu.restype = wintypes.HMENU
        user32.DestroyMenu.argtypes = [wintypes.HMENU]
        user32.DestroyMenu.restype = wintypes.BOOL
        user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
        user32.AppendMenuW.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        user32.TrackPopupMenu.argtypes = [
            wintypes.HMENU,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HWND,
            ctypes.c_void_p,
        ]
        user32.TrackPopupMenu.restype = wintypes.BOOL
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.PostMessageW.restype = wintypes.BOOL
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE

        def _show_context_menu(hwnd: int) -> None:
            hmenu = user32.CreatePopupMenu()
            if not hmenu:
                return
            try:
                user32.AppendMenuW(hmenu, MF_STRING, ID_SHOW, "Show / Bring to Front")
                user32.AppendMenuW(hmenu, MF_STRING, ID_COMPACT, "Toggle Compact View")
                user32.AppendMenuW(hmenu, MF_STRING, ID_REFRESH, "Refresh Now")
                user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
                user32.AppendMenuW(hmenu, MF_STRING, ID_QUIT, "Quit Token Meter")
                pt = wintypes.POINT()
                user32.GetCursorPos(ctypes.byref(pt))
                user32.SetForegroundWindow(hwnd)
                cmd = user32.TrackPopupMenu(
                    hmenu,
                    TPM_RIGHTALIGN | TPM_BOTTOMALIGN | TPM_RETURNCMD,
                    pt.x,
                    pt.y,
                    0,
                    hwnd,
                    None,
                )
                if cmd == ID_SHOW and self._on_show:
                    self._on_show()
                elif cmd == ID_COMPACT and self._on_toggle_compact:
                    self._on_toggle_compact()
                elif cmd == ID_REFRESH and self._on_refresh:
                    self._on_refresh()
                elif cmd == ID_QUIT and self._on_quit:
                    self._on_quit()
            finally:
                user32.DestroyMenu(hmenu)

        def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == WM_TRAYICON:
                ev = lparam & 0xFFFF
                if ev in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                    if self._on_show:
                        self._on_show()
                    return 0
                if ev == WM_RBUTTONUP:
                    _show_context_menu(hwnd)
                    return 0
            elif msg == WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            elif msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

        self._wndproc_ref = WNDPROC(_wnd_proc)
        hinst = kernel32.GetModuleHandleW(None)
        cls_name = f"TokenMeterTrayCls_{id(self)}"
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.lpszClassName = cls_name

        user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
        user32.RegisterClassW.restype = wintypes.ATOM
        user32.RegisterClassW(ctypes.byref(wc))
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HWND,
            wintypes.HMENU,
            wintypes.HINSTANCE,
            wintypes.LPVOID,
        ]
        user32.CreateWindowExW.restype = wintypes.HWND
        hwnd = user32.CreateWindowExW(
            0, cls_name, "TokenMeterTray", 0, 0, 0, 0, 0, None, None, hinst, None
        )
        if not hwnd:
            return
        self._hwnd = hwnd

        hicon = self._load_app_hicon()
        if not hicon:
            hicon = self._create_gauge_hicon(32)
        if not hicon:
            # Fallback to standard Windows app icon
            IDI_APPLICATION = 32512
            user32.LoadIconW.restype = wintypes.HICON
            hicon = user32.LoadIconW(0, IDI_APPLICATION)
        self._hicon = hicon

        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAYICON
        nid.hIcon = hicon
        nid.szTip = self.tooltip

        shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
        shell32.Shell_NotifyIconW.restype = wintypes.BOOL
        shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))

        msg = wintypes.MSG()
        while not self._stopped.is_set() and user32.GetMessageW(ctypes.byref(msg), 0, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        try:
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
        except Exception:
            pass
        if hicon:
            try:
                user32.DestroyIcon(hicon)
            except Exception:
                pass
        self._hwnd = None
        self._hicon = None
