"""
Windows Input Controller for PhonePC Remote
Pure ctypes / user32 implementation:
- mouse_event / SetCursorPos for zero-latency mouse operations
- SendInput with scan codes for keys (games read scan codes, not virtual keys)
- SendInput with KEYEVENTF_UNICODE for text (Korean, emoji) without touching the clipboard
"""
import ctypes
from ctypes import wintypes
import time

# Private handle: argtypes set here must not leak into other modules using ctypes.windll.user32
user32 = ctypes.WinDLL("user32", use_last_error=True)

# Screen metrics, cursor position and screen capture must all use physical pixels.
# Has to run before any window is created or any metric is read.
user32.SetProcessDPIAware()

# Windows mouse_event flags
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_WHEEL = 0x0800
MOUSE_DOWN_FLAGS = {"left": 0x0002, "right": 0x0008, "middle": 0x0020}
MOUSE_UP_FLAGS = {"left": 0x0004, "right": 0x0010, "middle": 0x0040}

INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

VK_RETURN = 0x0D
VK_TAB = 0x09
TEXT_EVENTS_PER_CALL = 200

KEY_NAMES = {
    "backspace": 0x08, "bksp": 0x08, "tab": 0x09, "clear": 0x0C,
    "enter": 0x0D, "return": 0x0D,
    "shift": 0x10, "ctrl": 0x11, "control": 0x11, "alt": 0x12,
    "pause": 0x13, "capslock": 0x14,
    "hangul": 0x15, "hanguel": 0x15, "hanja": 0x19,
    "esc": 0x1B, "escape": 0x1B, "space": 0x20,
    "pageup": 0x21, "pgup": 0x21, "pagedown": 0x22, "pgdn": 0x22,
    "end": 0x23, "home": 0x24,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "printscreen": 0x2C, "prtsc": 0x2C, "prtscr": 0x2C, "prntscrn": 0x2C,
    "insert": 0x2D, "ins": 0x2D, "delete": 0x2E, "del": 0x2E,
    "win": 0x5B, "windows": 0x5B, "super": 0x5B, "winleft": 0x5B, "winright": 0x5C,
    "apps": 0x5D, "sleep": 0x5F,
    "multiply": 0x6A, "add": 0x6B, "separator": 0x6C,
    "subtract": 0x6D, "decimal": 0x6E, "divide": 0x6F,
    "numlock": 0x90, "scrolllock": 0x91,
    "shiftleft": 0xA0, "shiftright": 0xA1,
    "ctrlleft": 0xA2, "ctrlright": 0xA3, "altleft": 0xA4, "altright": 0xA5,
    "browserback": 0xA6, "browserforward": 0xA7, "browserrefresh": 0xA8,
    "browserstop": 0xA9, "browsersearch": 0xAA, "browserfavorites": 0xAB, "browserhome": 0xAC,
    "volumemute": 0xAD, "volumedown": 0xAE, "volumeup": 0xAF,
    "nexttrack": 0xB0, "prevtrack": 0xB1, "stop": 0xB2, "playpause": 0xB3,
    "launchmail": 0xB4, "launchmediaselect": 0xB5, "launchapp1": 0xB6, "launchapp2": 0xB7,
}
KEY_NAMES.update({f"f{n}": 0x6F + n for n in range(1, 25)})
KEY_NAMES.update({f"num{n}": 0x60 + n for n in range(10)})

# Keys that sit in the extended (E0) block. Without the flag Windows treats the
# arrows as numpad keys, which breaks Shift+arrow selection while NumLock is on.
EXTENDED_VKS = {
    0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2C, 0x2D, 0x2E,
    0x5B, 0x5C, 0x5D, 0x6F, 0x90, 0xA3, 0xA5,
} | set(range(0xA6, 0xB8))

MODIFIERS = ("ctrl", "alt", "shift", "win")


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _INPUTUNION(ctypes.Union):
    # MOUSEINPUT is the largest member; SendInput rejects a smaller INPUT size
    _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT)]


class _INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT
user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
user32.MapVirtualKeyW.restype = wintypes.UINT
user32.VkKeyScanW.argtypes = [wintypes.WCHAR]
user32.VkKeyScanW.restype = ctypes.c_short
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short


def _key_event(vk: int, up: bool = False) -> _INPUT:
    flags = KEYEVENTF_KEYUP if up else 0
    if vk in EXTENDED_VKS:
        flags |= KEYEVENTF_EXTENDEDKEY
    event = _INPUT(type=INPUT_KEYBOARD)
    event.ki = _KEYBDINPUT(vk, user32.MapVirtualKeyW(vk, 0), flags, 0, 0)
    return event


def _unicode_event(code_unit: int, up: bool = False) -> _INPUT:
    event = _INPUT(type=INPUT_KEYBOARD)
    event.ki = _KEYBDINPUT(0, code_unit, KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if up else 0), 0, 0)
    return event


def _send(events: list):
    if events:
        user32.SendInput(len(events), (_INPUT * len(events))(*events), ctypes.sizeof(_INPUT))


class InputController:
    def __init__(self):
        self.pressed_keys = set()
        self.pressed_buttons = set()
        self._move_rest_x = 0.0
        self._move_rest_y = 0.0

    # ------------------------------------------------------------------ mouse
    def mouse_move(self, dx: float, dy: float):
        """Ultra-fast relative mouse movement via Windows API"""
        # Carry the fraction over, otherwise slow finger movement rounds to nothing
        dx += self._move_rest_x
        dy += self._move_rest_y
        idx = int(dx)
        idy = int(dy)
        self._move_rest_x = dx - idx
        self._move_rest_y = dy - idy
        if idx != 0 or idy != 0:
            user32.mouse_event(MOUSEEVENTF_MOVE, idx, idy, 0, 0)

    def mouse_move_abs(self, rx: float, ry: float):
        """Move cursor directly to normalized screen coordinates (0.0 ~ 1.0)"""
        self._move_rest_x = self._move_rest_y = 0.0
        screen_w = user32.GetSystemMetrics(0)
        screen_h = user32.GetSystemMetrics(1)
        x = max(0, min(screen_w - 1, int(round(rx * screen_w))))
        y = max(0, min(screen_h - 1, int(round(ry * screen_h))))
        user32.SetCursorPos(x, y)

    def mouse_down(self, button: str = "left"):
        """Press and hold mouse button"""
        if button in MOUSE_DOWN_FLAGS:
            user32.mouse_event(MOUSE_DOWN_FLAGS[button], 0, 0, 0, 0)
            self.pressed_buttons.add(button)

    def mouse_up(self, button: str = "left"):
        """Release mouse button"""
        if button in MOUSE_UP_FLAGS:
            user32.mouse_event(MOUSE_UP_FLAGS[button], 0, 0, 0, 0)
            self.pressed_buttons.discard(button)

    def mouse_click(self, button: str = "left", action: str = "click"):
        """Handle single click, double click, down, or up"""
        if action == "down":
            self.mouse_down(button)
        elif action == "up":
            self.mouse_up(button)
        elif action in ("click", "double"):
            for i in range(2 if action == "double" else 1):
                if i:
                    time.sleep(0.04)
                self.mouse_down(button)
                time.sleep(0.01)
                self.mouse_up(button)

    def mouse_scroll(self, amount: float):
        """Scroll vertical wheel. Positive = up, Negative = down"""
        # Windows wheel tick is typically 120 per notch
        wheel_delta = int(round(amount * 120))
        if wheel_delta != 0:
            user32.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, wheel_delta, 0)

    # --------------------------------------------------------------- keyboard
    @staticmethod
    def _resolve_key(key: str):
        """Return (virtual key, needs_shift), or None for an unknown key.
        Letters are always lowercase: the phone sends Shift as its own key."""
        key = str(key).lower()
        if key in KEY_NAMES:
            return KEY_NAMES[key], False
        if len(key) == 1:
            scan = user32.VkKeyScanW(key)
            if scan != -1:
                return scan & 0xFF, bool(scan & 0x100)
        return None

    def key_down(self, key: str):
        """Press and hold key down (for multi-touch & combos like Alt+Tab)"""
        resolved = self._resolve_key(key)
        if resolved:
            _send([_key_event(resolved[0])])
            self.pressed_keys.add(str(key).lower())

    def key_up(self, key: str):
        """Release a pressed key"""
        resolved = self._resolve_key(key)
        if resolved:
            _send([_key_event(resolved[0], up=True)])
            self.pressed_keys.discard(str(key).lower())

    def key_press(self, key: str, modifiers: list = None):
        """Press a key or key combination"""
        resolved = self._resolve_key(key)
        if not resolved:
            return
        vk, needs_shift = resolved
        names = [str(m).lower() for m in (modifiers or [])]
        if needs_shift and "shift" not in names:
            names.append("shift")
        # A modifier the phone is already holding must stay down afterwards
        mods = [self._resolve_key(m) for m in names if m not in self.pressed_keys]
        mod_vks = [m[0] for m in mods if m]
        _send(
            [_key_event(m) for m in mod_vks]
            + [_key_event(vk), _key_event(vk, up=True)]
            + [_key_event(m, up=True) for m in reversed(mod_vks)]
        )

    def text_input(self, text: str):
        """Type unicode text (including Korean) directly into the focused window"""
        if not text:
            return
        # A held Ctrl/Alt/Win would turn the characters into shortcuts
        held = [m for m in MODIFIERS if self._is_down(m)]
        _send([_key_event(KEY_NAMES[m], up=True) for m in held])

        events = []
        for char in text.replace("\r\n", "\n"):
            if char == "\n":
                events += [_key_event(VK_RETURN), _key_event(VK_RETURN, up=True)]
            elif char == "\t":
                events += [_key_event(VK_TAB), _key_event(VK_TAB, up=True)]
            else:
                raw = char.encode("utf-16-le", "surrogatepass")
                units = [int.from_bytes(raw[i:i + 2], "little") for i in range(0, len(raw), 2)]
                events += [_unicode_event(u) for u in units]
                events += [_unicode_event(u, up=True) for u in units]
        for i in range(0, len(events), TEXT_EVENTS_PER_CALL):
            _send(events[i:i + TEXT_EVENTS_PER_CALL])

        _send([_key_event(KEY_NAMES[m]) for m in held if m in self.pressed_keys])

    # ---------------------------------------------------------------- release
    @staticmethod
    def _is_down(key: str) -> bool:
        return bool(user32.GetAsyncKeyState(KEY_NAMES[key]) & 0x8000)

    def release(self, keys=(), buttons=()):
        """Release the given held keys and mouse buttons (e.g. of a phone that disconnected)"""
        for key in list(keys):
            self.key_up(key)
        for button in list(buttons):
            self.mouse_up(button)

    def release_stuck_modifiers(self):
        """Release modifier keys Windows still considers pressed"""
        _send([_key_event(KEY_NAMES[m], up=True) for m in MODIFIERS if self._is_down(m)])
        self.pressed_keys.difference_update(MODIFIERS)
