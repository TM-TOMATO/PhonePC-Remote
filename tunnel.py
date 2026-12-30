"""
PhonePC Remote - Cloudflare quick tunnel (works across different routers/LTE).
Starts cloudflared, reports its public address and restarts it when it dies.
Only processes that belong to PhonePC Remote are ever ended.
"""

import ctypes
from ctypes import wintypes
import json
import os
import re
import subprocess
import threading
import time
import urllib.request

from host_core import BASE_DIR, NO_WINDOW, bundled

DOWNLOAD_URL = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
# api.trycloudflare.com appears in the log when creating the tunnel failed
PUBLIC_URL = re.compile(r"https://(?!api\.)[a-zA-Z0-9-]+\.trycloudflare\.com")
LOST_MESSAGES = ("Unauthorized: Tunnel not found", "Register tunnel error from server side")

FIRST_DELAY, MAX_DELAY = 3, 60
URL_TIMEOUT = 30
STABLE_SECONDS = 60
ERROR_BAD_EXE = 193  # not a valid application, e.g. a broken download


class _BasicLimits(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimits),
        ("IoInfo", ctypes.c_uint64 * 6),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class KillOnCloseJob:
    """Windows ends every process in this job together with the host, even after a crash"""

    EXTENDED_LIMIT_INFORMATION = 9
    KILL_ON_JOB_CLOSE = 0x2000

    def __init__(self):
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        self.kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        self.kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD
        ]
        self.kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self.handle = self.kernel32.CreateJobObjectW(None, None)
        limits = _ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = self.KILL_ON_JOB_CLOSE
        self.kernel32.SetInformationJobObject(
            self.handle, self.EXTENDED_LIMIT_INFORMATION, ctypes.byref(limits), ctypes.sizeof(limits)
        )

    def add(self, process):
        if not self.kernel32.AssignProcessToJobObject(self.handle, int(process._handle)):
            print(f"[Tunnel] Job object error {ctypes.get_last_error()}")


class Tunnel:
    def __init__(self, port, on_change, enabled=True):
        """on_change(url) is called on the worker thread; url is '' while there is no tunnel"""
        self.target = f"http://127.0.0.1:{port}"
        self.on_change = on_change
        self.url = ""
        self.exe = bundled("cloudflared.exe")
        self._process = None
        self._job = None
        self._lock = threading.Lock()  # guards _process against a stop from the GUI
        self._enabled = threading.Event()
        self._wake = threading.Event()
        self._stopping = False
        if enabled:
            self._enabled.set()

    # ------------------------------------------------------- called by the UI
    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def enable(self):
        self._enabled.set()

    def disable(self):
        """Close the public address and keep it closed"""
        self._enabled.clear()
        self.refresh()

    def refresh(self):
        """Drop the current tunnel now. The worker opens a new one if enabled."""
        self._set_url("")
        self._wake.set()
        self._end_process()

    def stop(self):
        self._stopping = True
        self.on_change = lambda url: None
        self._enabled.set()
        self.refresh()

    # ---------------------------------------------------------------- worker
    def _set_url(self, url):
        if url != self.url:
            self.url = url
            self.on_change(url)

    def _end_process(self):
        with self._lock:
            process, self._process = self._process, None
        if process and process.poll() is None:
            process.kill()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass

    def _run(self):
        self._end_leftovers()
        self._job = KillOnCloseJob()
        delay = FIRST_DELAY
        while not self._stopping:
            self._enabled.wait()
            self._wake.clear()
            if self._stopping:
                break
            if not self._enabled.is_set():  # switched off in the meantime
                continue
            started = time.monotonic()
            try:
                self._run_once()
            except Exception as e:
                print(f"[Tunnel] {type(e).__name__}: {e}")
            self._end_process()
            self._set_url("")
            if time.monotonic() - started > STABLE_SECONDS:
                delay = FIRST_DELAY
            if self._wake.is_set():  # refresh or mode change: no waiting
                delay = FIRST_DELAY
                continue
            print(f"[Tunnel] Tunnel lost or not available. Next attempt in {delay} seconds...")
            if self._wake.wait(delay):
                delay = FIRST_DELAY
            else:
                delay = min(delay * 2, MAX_DELAY)

    def _run_once(self):
        """Run cloudflared until it ends, loses its tunnel or is no longer wanted"""
        self._ensure_exe()
        for old_log in BASE_DIR.glob("tunnel*.log"):
            try:
                old_log.unlink()
            except OSError:
                pass
        log_path = BASE_DIR / f"tunnel_{os.getpid()}_{int(time.time())}.log"
        command = [str(self.exe), "tunnel", "--url", self.target, "--logfile", str(log_path)]
        with self._lock:
            if self._wake.is_set():
                return
            try:
                process = self._process = subprocess.Popen(command, creationflags=NO_WINDOW)
            except OSError as e:
                if getattr(e, "winerror", None) == ERROR_BAD_EXE:
                    self.exe.unlink(missing_ok=True)
                raise
            self._job.add(process)

        url_deadline = time.monotonic() + URL_TIMEOUT
        while process.poll() is None:
            if self._wake.wait(3 if self.url else 0.5):
                return
            log = log_path.read_text(encoding="utf-8", errors="ignore") if log_path.exists() else ""
            if self.url:
                if any(text in log[-4096:] for text in LOST_MESSAGES):
                    print("[Tunnel] Cloudflare tunnel expired or revoked.")
                    return
                continue
            found = PUBLIC_URL.findall(log)
            if found:
                self._set_url(found[-1])
            elif time.monotonic() > url_deadline:
                print("[Tunnel] No public address received.")
                return

    def _ensure_exe(self):
        if self.exe.exists():
            return
        print("[Tunnel] cloudflared.exe not found. Downloading from official Cloudflare...")
        part = self.exe.with_name(self.exe.name + ".part")
        try:
            with urllib.request.urlopen(DOWNLOAD_URL, timeout=30) as res, open(part, "wb") as f:
                expected = int(res.headers.get("Content-Length") or 0)
                while chunk := res.read(256 * 1024):
                    if self._wake.is_set():
                        raise RuntimeError("download cancelled")
                    f.write(chunk)
            if expected and part.stat().st_size != expected:
                raise RuntimeError("cloudflared download is incomplete")
            os.replace(part, self.exe)
        finally:
            part.unlink(missing_ok=True)

    def _end_leftovers(self):
        """End cloudflared processes that a crashed or older PhonePC Remote left behind.
        They would keep a public address open that nobody sees."""
        script = (
            "Get-CimInstance Win32_Process -Filter \"Name='cloudflared.exe'\" | "
            "Select-Object ProcessId, CommandLine | ConvertTo-Json -Compress"
        )
        try:
            output = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True, text=True, errors="ignore", timeout=20, creationflags=NO_WINDOW
            ).stdout.strip()
            found = json.loads(output) if output else []
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            print(f"[Tunnel] Could not look for old tunnels: {e}")
            return
        for process in found if isinstance(found, list) else [found]:
            if is_own_command(process.get("CommandLine") or "", self.target):
                subprocess.run(
                    ["taskkill", "/F", "/PID", str(process["ProcessId"])],
                    capture_output=True, creationflags=NO_WINDOW
                )


def is_own_command(command_line, target):
    return bool(
        re.search(rf"--url\s+{re.escape(target)}(\s|$)", command_line)
        and re.search(r"[\\/]tunnel_\d+_\d+\.log", command_line)
    )
