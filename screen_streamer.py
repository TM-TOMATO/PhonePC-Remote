"""
Ultra-fast Screen Streamer for PhonePC Remote
Captures desktop screen using mss / GDI, overlays cursor,
and encodes to efficient JPEG frames for real-time mobile streaming.
Supports dynamic quality/resolution presets:
- 'ultra': Native PC monitor resolution (e.g. 2560x1440), JPEG quality 85
- 'high': 1920x1080 (FHD), JPEG quality 78 (Default: Crisp text, smooth FPS)
- 'normal': 1280x720 (HD), JPEG quality 60 (Data saving / slow cellular)

Capturing runs only while at least one viewer is registered, and a frame gets a
new number only when the picture really changed.
"""

import ctypes
from ctypes import wintypes
import threading
import time
import cv2
import mss
import numpy as np

user32 = ctypes.windll.user32
# Capture and cursor position must both use physical pixels
user32.SetProcessDPIAware()

FRAME_INTERVAL = 1.0 / 30.0

# preset -> (maximum width or None for native, JPEG quality)
PRESETS = {
    "ultra": (None, 85),
    "high": (1920, 78),
    "normal": (1280, 60),
}


def _screen_size():
    return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


class ScreenStreamer:
    def __init__(self, preset="high"):
        self.lock = threading.Lock()
        self.preset = preset if preset in PRESETS else "high"
        self.latest_frame = None
        self.frame_id = 0
        self.viewers = 0
        self.is_running = False
        self.thread = None
        self._active = threading.Event()

    def set_preset(self, preset="high"):
        if preset in PRESETS:
            self.preset = preset

    def add_viewer(self):
        with self.lock:
            self.viewers += 1
            self._active.set()

    def remove_viewer(self):
        with self.lock:
            self.viewers = max(0, self.viewers - 1)
            if self.viewers == 0:
                # The next viewer must never see this old picture
                self.latest_frame = None
                self._active.clear()

    def get_frame(self):
        """Return (frame number, JPEG bytes), or (0, None) before the first capture"""
        with self.lock:
            if self.latest_frame is None:
                return 0, None
            return self.frame_id, self.latest_frame

    def start(self):
        if self.is_running:
            return
        self.is_running = True
        self.thread = threading.Thread(target=self._capture_loop, daemon=True)
        self.thread.start()

    def stop(self):
        self.is_running = False
        self._active.set()
        if self.thread:
            self.thread.join(timeout=1.0)

    def _attach_desktop(self):
        """Ensure current thread is attached to interactive desktop"""
        try:
            winsta = user32.OpenWindowStationW("WinSta0", False, 0x037F)
            if winsta:
                user32.SetProcessWindowStation(winsta)
            hdesk = user32.OpenInputDesktop(0, False, 0x01FF)
            if hdesk:
                user32.SetThreadDesktop(hdesk)
        except Exception:
            pass

    @staticmethod
    def _primary_monitor(sct):
        # The primary monitor always starts at (0,0). Mouse coordinates refer to it as well.
        for monitor in sct.monitors[1:]:
            if monitor["left"] == 0 and monitor["top"] == 0:
                return monitor
        return sct.monitors[-1]

    @staticmethod
    def _encode(raw, cursor, preset):
        height, width = raw.shape[:2]
        max_width, quality = PRESETS[preset]
        if max_width is None or width <= max_width:
            image = raw.copy()  # the caller compares the untouched frame with the next one
        else:
            image = cv2.resize(raw, (max_width, int(max_width * height / width)), interpolation=cv2.INTER_LINEAR)

        # Overlay current mouse cursor position
        out_h, out_w = image.shape[:2]
        cx = int(cursor[0] * out_w / width)
        cy = int(cursor[1] * out_h / height)
        if 0 <= cx < out_w and 0 <= cy < out_h:
            cv2.circle(image, (cx, cy), 7, (0, 240, 255), 2)  # Yellow circle
            cv2.circle(image, (cx, cy), 3, (0, 0, 255), -1)   # Red dot

        ok, jpeg = cv2.imencode(".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
        return jpeg.tobytes() if ok else None

    def _capture_loop(self):
        self._attach_desktop()
        sct = None
        size = monitor = previous = None
        point = wintypes.POINT()

        while self.is_running:
            if not self._active.is_set():
                previous = None
                self._active.wait()
                continue

            started = time.perf_counter()
            try:
                # mss keeps the old rectangle after a resolution change or docking
                if sct is None or _screen_size() != size:
                    if sct:
                        sct.close()
                    size = _screen_size()
                    sct = mss.mss()
                    monitor = self._primary_monitor(sct)
                    previous = None

                shot = sct.grab(monitor)
                raw = np.frombuffer(shot.raw, dtype=np.uint8).reshape(shot.height, shot.width, 4)
                user32.GetCursorPos(ctypes.byref(point))
                state = (point.x, point.y, self.preset)

                if previous is None or previous[0] != state or not np.array_equal(previous[1], raw):
                    jpeg = self._encode(raw, state[:2], state[2])
                    previous = (state, raw)
                    with self.lock:
                        if jpeg and self.viewers:
                            self.latest_frame = jpeg
                            self.frame_id += 1
            except Exception:
                # Re-attach desktop if needed (e.g. lock screen change)
                sct = None
                self._attach_desktop()
                time.sleep(0.1)

            # Limit to ~30 FPS to conserve CPU and network bandwidth
            time.sleep(max(0.001, FRAME_INTERVAL - (time.perf_counter() - started)))

        if sct:
            sct.close()
