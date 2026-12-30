"""
PhonePC Remote - notification area (tray) icon for the desktop app.
Pure ctypes, no extra package. The icon lives on its own thread with its own
hidden window; that window also lets a second start of the program find the
running one and bring its window back.
"""

import ctypes
from ctypes import wintypes
import sys
import threading

from host_core import BASE_DIR

user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WINDOW_CLASS = "PhonePCRemoteTray"

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_ENDSESSION = 0x0016
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_TRAY = 0x8001  # mouse action on the icon
WM_SHOW = 0x8002  # sent by a second start of the program
WM_STOP = 0x8003  # sent by stop()

NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 0x01, 0x02, 0x04, 0x10
NIIF_INFO = 0x01
MF_STRING, MF_SEPARATOR = 0x0000, 0x0800
TPM_RIGHTBUTTON, TPM_NONOTIFY, TPM_RETURNCMD = 0x0002, 0x0080, 0x0100
IMAGE_ICON, LR_LOADFROMFILE, LR_DEFAULTSIZE = 1, 0x0010, 0x0040
IDI_APPLICATION = 32512
MENU_OPEN, MENU_QUIT = 1, 2
SMTO_ABORTIFHUNG = 0x0002
ERROR_ALREADY_EXISTS = 183
SHOW_ACCEPTED = 1  # answer to WM_SHOW: the window will open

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
        ("hbrBackground", wintypes.HANDLE),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class GUID(ctypes.Structure):
    _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD), ("d", ctypes.c_ubyte * 8)]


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
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", wintypes.HICON),
    ]


def _declare(function, restype, *argtypes):
    function.restype = restype
    function.argtypes = argtypes


_declare(kernel32.GetModuleHandleW, wintypes.HMODULE, wintypes.LPCWSTR)
_declare(kernel32.CreateMutexW, wintypes.HANDLE, wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
_declare(user32.RegisterClassW, wintypes.ATOM, ctypes.POINTER(WNDCLASSW))
_declare(
    user32.CreateWindowExW, wintypes.HWND,
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
)
_declare(user32.DefWindowProcW, LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
_declare(user32.DestroyWindow, wintypes.BOOL, wintypes.HWND)
_declare(user32.PostMessageW, wintypes.BOOL, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
_declare(
    user32.SendMessageTimeoutW, LRESULT,
    wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM, wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
)
_declare(user32.PostQuitMessage, None, ctypes.c_int)
_declare(user32.GetMessageW, wintypes.BOOL, ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
_declare(user32.TranslateMessage, wintypes.BOOL, ctypes.POINTER(wintypes.MSG))
_declare(user32.DispatchMessageW, LRESULT, ctypes.POINTER(wintypes.MSG))
_declare(user32.RegisterWindowMessageW, wintypes.UINT, wintypes.LPCWSTR)
_declare(user32.FindWindowW, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR)
_declare(user32.GetWindowThreadProcessId, wintypes.DWORD, wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
_declare(user32.AllowSetForegroundWindow, wintypes.BOOL, wintypes.DWORD)
_declare(user32.SetForegroundWindow, wintypes.BOOL, wintypes.HWND)
_declare(user32.GetCursorPos, wintypes.BOOL, ctypes.POINTER(wintypes.POINT))
_declare(user32.CreatePopupMenu, wintypes.HMENU)
_declare(user32.AppendMenuW, wintypes.BOOL, wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR)
_declare(
    user32.TrackPopupMenu, wintypes.BOOL,
    wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.LPVOID,
)
_declare(user32.DestroyMenu, wintypes.BOOL, wintypes.HMENU)
_declare(
    user32.LoadImageW, wintypes.HANDLE,
    wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT,
)
_declare(user32.LoadIconW, wintypes.HICON, wintypes.HINSTANCE, wintypes.LPVOID)
_declare(
    shell32.ExtractIconExW, wintypes.UINT,
    wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(wintypes.HICON), ctypes.POINTER(wintypes.HICON), wintypes.UINT,
)
_declare(shell32.Shell_NotifyIconW, wintypes.BOOL, wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW))

_icons = {}  # window handle -> TrayIcon
_instance_mutex = None
_class_registered = False
_taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")


@WNDPROC
def _window_proc(hwnd, message, wparam, lparam):
    icon = _icons.get(hwnd)
    answer = icon._on_message(message, wparam, lparam) if icon else None
    if answer is None:
        return user32.DefWindowProcW(hwnd, message, wparam, lparam)
    return answer


def _load_icon():
    if getattr(sys, "frozen", False):
        small = wintypes.HICON()
        if shell32.ExtractIconExW(sys.executable, 0, None, ctypes.byref(small), 1) and small:
            return small.value
    icon = user32.LoadImageW(None, str(BASE_DIR / "app.ico"), IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE)
    return icon or user32.LoadIconW(None, IDI_APPLICATION)


def _window_title(key):
    return f"PhonePC Remote {key}"


def claim_instance(key):
    """True for the first running copy with this key (version and port)"""
    global _instance_mutex
    _instance_mutex = kernel32.CreateMutexW(None, False, f"PhonePCRemote_{key}")  # kept until the process ends
    return ctypes.get_last_error() != ERROR_ALREADY_EXISTS


def show_running_instance(key):
    """Ask the running copy with the same key to show its window. False when there is none
    or its window is stuck: the caller then starts normally and replaces it."""
    hwnd = user32.FindWindowW(WINDOW_CLASS, _window_title(key))
    if not hwnd:
        return False
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    user32.AllowSetForegroundWindow(pid.value)
    answer = ctypes.c_size_t()
    sent = user32.SendMessageTimeoutW(hwnd, WM_SHOW, 0, 0, SMTO_ABORTIFHUNG, 2000, ctypes.byref(answer))
    return bool(sent) and answer.value == SHOW_ACCEPTED


class TrayIcon:
    def __init__(self, tooltip, on_open, on_quit, key=""):
        """on_open and on_quit are called on the tray thread. on_open returns False when
        the window cannot open. key: see show_running_instance()."""
        self.tooltip = tooltip
        self.key = key
        self._thread = threading.Thread(target=self._run, daemon=True)
        self.on_open = on_open
        self.on_quit = on_quit
        self.visible = False  # the icon is really in the notification area
        self._hwnd = None
        self._icon = None
        self._ready = threading.Event()

    def start(self):
        self._thread.start()
        self._ready.wait(3)

    def stop(self):
        if self._hwnd:
            user32.PostMessageW(self._hwnd, WM_STOP, 0, 0)
            if threading.current_thread() is not self._thread:
                self._thread.join(1)  # or the icon stays behind when the program ends right away

    def set_tooltip(self, text):
        self.tooltip = text
        if self.visible:
            self._notify(NIM_MODIFY, NIF_TIP)

    def show_message(self, title, text):
        if self.visible:
            self._notify(NIM_MODIFY, NIF_INFO, title, text)

    # ----------------------------------------------------------- tray thread
    def _notify(self, action, flags, title="", text=""):
        data = NOTIFYICONDATAW()
        data.cbSize = ctypes.sizeof(data)
        data.hWnd = self._hwnd
        data.uID = 1
        data.uFlags = flags
        data.uCallbackMessage = WM_TRAY
        data.hIcon = self._icon
        data.szTip = self.tooltip[:127]
        data.szInfoTitle = title[:63]
        data.szInfo = text[:255]
        data.dwInfoFlags = NIIF_INFO
        return bool(shell32.Shell_NotifyIconW(action, ctypes.byref(data)))

    def _add(self):
        flags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        self.visible = self._notify(NIM_ADD, flags) or self._notify(NIM_MODIFY, flags)

    def _run(self):
        global _class_registered
        try:
            instance = kernel32.GetModuleHandleW(None)
            if not _class_registered:
                window_class = WNDCLASSW()
                window_class.lpfnWndProc = _window_proc
                window_class.hInstance = instance
                window_class.lpszClassName = WINDOW_CLASS
                user32.RegisterClassW(ctypes.byref(window_class))
                _class_registered = True
            # A normal window that is never shown. A message-only window would not
            # be found by a second start and would not hear about an Explorer restart.
            self._hwnd = user32.CreateWindowExW(0, WINDOW_CLASS, _window_title(self.key), 0, 0, 0, 0, 0, None, None, instance, None)
            if self._hwnd:
                _icons[self._hwnd] = self
                self._icon = _load_icon()
                self._add()
        finally:
            self._ready.set()
        if not self._hwnd:
            return
        message = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(message))
            user32.DispatchMessageW(ctypes.byref(message))

    def _on_message(self, message, wparam, lparam):
        """Returns the answer to the message, None when it is not one of ours"""
        if message == WM_SHOW:
            return 0 if self.on_open() is False else SHOW_ACCEPTED
        if message == WM_TRAY:
            if lparam in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                self.on_open()
            elif lparam == WM_RBUTTONUP:
                self._show_menu()
        elif message == _taskbar_created:  # Explorer was restarted and lost all icons
            self._add()
        elif message == WM_CLOSE or (message == WM_ENDSESSION and wparam):
            # An installer or Windows itself asks the program to end
            self.on_quit()
        elif message == WM_STOP:
            self._notify(NIM_DELETE, 0)
            self.visible = False
            user32.DestroyWindow(self._hwnd)
        elif message == WM_DESTROY:
            _icons.pop(self._hwnd, None)
            user32.PostQuitMessage(0)
        else:
            return None
        return 0

    def _show_menu(self):
        menu = user32.CreatePopupMenu()
        user32.AppendMenuW(menu, MF_STRING, MENU_OPEN, "PhonePC Remote 열기")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, MENU_QUIT, "종료")
        point = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(point))
        # Without this the menu stays open when the user clicks somewhere else
        user32.SetForegroundWindow(self._hwnd)
        choice = user32.TrackPopupMenu(
            menu, TPM_RIGHTBUTTON | TPM_NONOTIFY | TPM_RETURNCMD, point.x, point.y, 0, self._hwnd, None
        )
        user32.DestroyMenu(menu)
        if choice == MENU_OPEN:
            self.on_open()
        elif choice == MENU_QUIT:
            self.on_quit()
