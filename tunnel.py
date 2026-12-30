"""
PhonePC Remote - Cloudflare quick tunnel (works across different routers/LTE).
Starts cloudflared, reports its public address once it really works and restarts it when it dies.
Only processes that belong to PhonePC Remote are ever ended.
"""

import ctypes
from ctypes import wintypes
import http.client
import json
import os
import re
import secrets
import socket
import ssl
import struct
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

# cloudflared names the new address before Cloudflare serves it: usually seconds, but more than
# ten minutes have been measured. A phone that tries it in between fails, and its network
# remembers "no such name" for a minute.
TUNNEL_DOMAIN = "trycloudflare.com"  # its own addresses serve every quick tunnel
NAME_SERVERS = ("kevin.ns.cloudflare.com", "marjory.ns.cloudflare.com")
NOT_ROUTED = 530                     # Cloudflare's answer for a tunnel it does not know yet
READY_TIMEOUT = 1800                 # then a new tunnel is requested. Each new one waits in line again.
UNCHECKABLE_SECONDS = 20             # this network allows neither check: show the address anyway
READY_POLL = 1
# Cloudflare's servers learn about a tunnel one after the other: for some seconds one answers
# and the next still does not know it. The address counts once it was served this often in a row.
READY_STREAK = 4
SETTLE_SECONDS = 20                  # the name exists but Cloudflare cannot be asked: wait this long
STABLE_SECONDS = 60
ERROR_BAD_EXE = 193  # not a valid application, e.g. a broken download


def ask_name_server(server, name, timeout=2.0, port=53):
    """True if the name server has an address for name, False if it has none, None if it did not say"""
    ident = secrets.randbits(16)
    try:
        labels = b"".join(bytes([len(part)]) + part.encode("ascii") for part in name.rstrip(".").split("."))
        question = labels + b"\0" + struct.pack(">HH", 1, 1)  # A record, internet
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(timeout)
            sock.sendto(struct.pack(">HHHHHH", ident, 0, 1, 0, 0, 0) + question, (server, port))
            data = sock.recv(1500)
    except (OSError, ValueError):
        return None
    if len(data) < 12:
        return None
    answer_id, flags, _, answers, _, _ = struct.unpack(">HHHHHH", data[:12])
    is_authoritative, result = flags & 0x0400, flags & 0x000F
    if answer_id != ident or not is_authoritative:
        return None
    if result == 0:
        return True if answers else None
    return False if result == 3 else None


def is_name_published(host):
    """Asks the tunnel domain's own name servers, which nobody caches from. Asking an ordinary
    resolver too early would make it remember that the name does not exist."""
    known = None
    for name_server in NAME_SERVERS:
        try:
            server = socket.gethostbyname(name_server)
        except OSError:
            continue
        answer = ask_name_server(server, host)
        if answer:
            return True
        if answer is False:
            known = False
    return known


def edge_addresses():
    try:
        found = socket.getaddrinfo(TUNNEL_DOMAIN, 443, socket.AF_INET, socket.SOCK_STREAM)
    except OSError:
        return []
    return sorted({entry[4][0] for entry in found})


def edge_status(host, address, timeout=6):
    """HTTP status Cloudflare gives for this tunnel name, 0 if it could not be asked.
    The request goes straight to an address of the tunnel domain: no resolver hears the new name."""
    try:
        context = ssl.create_default_context()
        connection = http.client.HTTPSConnection(host, 443, timeout=timeout, context=context)
        connection.sock = context.wrap_socket(
            socket.create_connection((address, 443), timeout=timeout), server_hostname=host
        )
        try:
            connection.request("GET", "/api/version", headers={"User-Agent": "PhonePC-Remote"})
            return connection.getresponse().status
        finally:
            connection.close()
    except (OSError, http.client.HTTPException):
        return 0


def address_state(host):
    """How far Cloudflare is with a new address:
    "served"    every server that was asked routes it to this PC
    "waiting"   the name does not exist yet, or a server does not know the tunnel yet
    "named"     the name exists, but Cloudflare's servers could not be asked from this network
    "unknown"   neither could be asked"""
    published = is_name_published(host)
    if published is False:
        return "waiting"
    statuses = [edge_status(host, address) for address in edge_addresses()]
    if NOT_ROUTED in statuses:
        return "waiting"
    if any(statuses):
        return "served"
    return "named" if published else "unknown"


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
        named_at = None  # when cloudflared first named its address
        streak = 0       # how often in a row Cloudflare served it
        settling_since = None
        while process.poll() is None:
            if self.url:
                pause = 3
            elif named_at is None:
                pause = 0.5
            else:  # a wait that is long already is asked about less often, until the first success
                pause = READY_POLL * (5 if not streak and time.monotonic() - named_at > 30 else 1)
            if self._wake.wait(pause):
                return
            log = log_path.read_text(encoding="utf-8", errors="ignore") if log_path.exists() else ""
            if (self.url or named_at) and any(text in log[-4096:] for text in LOST_MESSAGES):
                print("[Tunnel] Cloudflare tunnel expired or revoked.")
                return
            if self.url:
                continue
            found = PUBLIC_URL.findall(log)
            if not found:
                if time.monotonic() > url_deadline:
                    print("[Tunnel] No public address received.")
                    return
                continue
            if named_at is None:
                named_at = time.monotonic()
                print("[Tunnel] Address received. Waiting until Cloudflare serves it...")
            state = address_state(found[-1][len("https://"):])
            if self._wake.is_set() or process.poll() is not None:
                return
            now = time.monotonic()
            streak = streak + 1 if state == "served" else 0
            if state != "named":
                settling_since = None
            elif settling_since is None:
                settling_since = now
            unchecked = (state == "named" and now - settling_since > SETTLE_SECONDS) or (
                state == "unknown" and now - named_at > UNCHECKABLE_SECONDS
            )
            if streak >= READY_STREAK or unchecked:
                print(f"[Tunnel] Address is {'shown unchecked' if unchecked else 'ready'} after {now - named_at:.0f} seconds.")
                self._set_url(found[-1])
            elif now - named_at > READY_TIMEOUT:
                print("[Tunnel] Cloudflare never served the address.")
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
