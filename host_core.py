"""
PhonePC Remote - host logic shared by the desktop app (gui_app.py) and the
terminal version (server.py): settings, login, saved phones, web server,
WebSocket protocol and screen stream.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

from aiohttp import web
from PIL import Image, ImageDraw, ImageFont

import rendezvous

APP_VERSION = "2.3.2"
ANDROID_VERSION_CODE = 232


def _port():
    """8080, unless the PHONEPC_PORT environment variable names another port"""
    try:
        port = int(os.environ.get("PHONEPC_PORT", ""))
    except ValueError:
        return 8080
    return port if 1024 <= port <= 65535 else 8080


PORT = _port()
RELEASES_URL = "https://github.com/TM-TOMATO/PhonePC-Remote/releases/latest"

# App directory resolution (supports both python script and compiled .exe)
if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).parent.resolve()
    BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR)).resolve()
else:
    BASE_DIR = BUNDLE_DIR = Path(__file__).parent.resolve()


def bundled(name):
    path = BUNDLE_DIR / name
    return path if path.exists() else BASE_DIR / name


STATIC_DIR = bundled("web")
HOST_CONFIG_FILE = BASE_DIR / "host_config.json"
TRUSTED_DEVICES_FILE = BASE_DIR / "trusted_devices.json"

# Must stay the same until the program itself changes: 2.2.0 phones offer an
# update whenever this number grows.
_build_file = Path(sys.executable) if getattr(sys, "frozen", False) else STATIC_DIR / "app.js"
BUILD_TIME = int(_build_file.stat().st_mtime) if _build_file.exists() else 0

LOOPBACK = ("127.0.0.1", "::1")
NO_STORE = {
    "Cache-Control": "no-cache, no-store, must-revalidate",
    "Pragma": "no-cache",
    "Expires": "0",
}
NONCE = re.compile(r"[A-Za-z0-9_-]{16,64}")
TOKEN_REFUSED = "저장된 컴퓨터 인증 토큰이 유효하지 않거나 등록이 해제되었습니다."
CLOSE_GOING_AWAY = 1001
CLOSE_REVOKED = 4001  # tells the phone not to retry with the same PIN
STREAM_WRITE_TIMEOUT = 30.0
STREAM_REPEAT_SECONDS = 1.0
CONFIRM_TIMEOUT = 70.0
MAX_REFUSED_LOGINS_PER_SOCKET = 20
RELAY_RETRY_SECONDS = 60
RELAY_REFRESH_SECONDS = 3 * 24 * 3600
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def get_local_lan_ip():
    """Detect local LAN IP address"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def reachable_addresses(lan_ip, port, tunnel_url=""):
    """Where phones can reach this PC. Saved phones keep both and try them all."""
    return {
        "lan": "" if lan_ip in LOOPBACK else f"{lan_ip}:{port}",
        "tunnel": (tunnel_url or "").split("://", 1)[-1].strip("/"),
    }


def login_proof(key, role, first_nonce, second_nonce):
    """What each side sends to show that it knows a saved phone's key, without sending the key"""
    message = f"{role}:{first_nonce}:{second_nonce}".encode()
    return hmac.new(bytes.fromhex(key), message, hashlib.sha256).hexdigest()


def write_json(path, data):
    """Write through a temporary file, so a crash never leaves half a file"""
    temp = path.with_name(path.name + ".tmp")
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    for attempt in range(5):
        try:
            os.replace(temp, path)
            return
        except PermissionError:  # a virus scanner or OneDrive is looking at the file
            if attempt == 4:
                raise
            time.sleep(0.05)


def read_json(path):
    """Return the stored dict, or {} when the file is missing or damaged"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (FileNotFoundError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


# -----------------------------------------------------------------------------
# Partner ID, PIN and connection mode
# -----------------------------------------------------------------------------
class HostConfig:
    """TeamViewer style: ID and PIN persist until the user renews them"""

    def __init__(self, path=HOST_CONFIG_FILE):
        self.path = path
        readable = True
        try:
            data = read_json(path)
        except OSError as e:
            print(f"[Config] {path.name} 읽기 실패: {e}")
            data, readable = {}, False
        partner_id = str(data.get("partner_id", "")).replace(" ", "")
        pin = str(data.get("pin", "")).strip()
        id_ok = re.fullmatch(r"[0-9]{9}", partner_id)
        pin_ok = re.fullmatch(r"[0-9]{4}", pin)
        self.partner_id = partner_id if id_ok else self._random_id()
        self.pin = pin if pin_ok else self._random_pin()
        self.mode = "wifi" if data.get("mode") == "wifi" else "tunnel"
        if readable and not (id_ok and pin_ok):
            self.save()

    @staticmethod
    def _random_id():
        return str(secrets.randbelow(900000000) + 100000000)

    @staticmethod
    def _random_pin():
        return str(secrets.randbelow(9000) + 1000)

    @property
    def formatted_id(self):
        return f"{self.partner_id[0:3]} {self.partner_id[3:6]} {self.partner_id[6:9]}"

    def save(self):
        try:
            write_json(self.path, {"partner_id": self.partner_id, "pin": self.pin, "mode": self.mode})
        except OSError as e:
            print(f"[Config] {self.path.name} 저장 실패: {e}")

    def renew_id(self):
        self.partner_id = self._random_id()
        self.save()

    def renew_pin(self):
        self.pin = self._random_pin()
        self.save()

    def set_mode(self, mode):
        if mode != self.mode:
            self.mode = mode
            self.save()

    def connect_url(self, base):
        return f"{base}/?id={self.partner_id}&pin={self.pin}"


# -----------------------------------------------------------------------------
# Saved phones (login without PIN)
# -----------------------------------------------------------------------------
class TrustedDevices:
    """Only a hash of each token is stored: it is the key of the login without sending the token"""

    def __init__(self, path=TRUSTED_DEVICES_FILE):
        self.path = path

    @staticmethod
    def hash(token):
        return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()

    def load(self):
        stored = read_json(self.path)
        devices = {}
        changed = False
        for key, record in stored.items():
            if not isinstance(record, dict):
                changed = True
                continue
            if re.fullmatch(r"[0-9a-f]{32}", key):  # raw token written by 2.2.0 and older
                key = self.hash(key)
                changed = True
            devices[key] = record
        if changed:
            try:
                write_json(self.path, devices)
            except OSError as e:
                print(f"[!] {self.path.name} 변환 저장 실패: {e}")
        return devices

    def count(self):
        try:
            return len(self.load())
        except OSError:
            return 0

    def add(self, device_id, device_name):
        """Register a phone, replacing its earlier entry. Returns its token."""
        token = secrets.token_urlsafe(32)
        devices = {
            key: record for key, record in self.load().items()
            if not device_id or record.get("device_id") != device_id
        }
        devices[self.hash(token)] = {
            "device_id": device_id,
            "device_name": device_name,
            "created_at": int(time.time()),
            "created_date": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        write_json(self.path, devices)
        return token

    def find(self, token):
        """Return (key, record) for a valid token, else (None, None)"""
        key = self.hash(token)
        record = self.load().get(key)
        return (key, record) if record else (None, None)

    @staticmethod
    def key_id(key):
        """Name of a key that a phone may send openly to say which saved phone it is"""
        return hashlib.sha256(b"phonepc-key-id:" + bytes.fromhex(key)).hexdigest()[:16]

    def find_by_key_id(self, key_id):
        for key, record in self.load().items():
            if re.fullmatch(r"[0-9a-f]{64}", key) and hmac.compare_digest(self.key_id(key), key_id):
                return key, record
        return None, None

    def remove(self, key):
        devices = self.load()
        if devices.pop(key, None):
            write_json(self.path, devices)

    def clear(self):
        self.path.unlink(missing_ok=True)


# -----------------------------------------------------------------------------
# PIN guessing protection
# -----------------------------------------------------------------------------
class LoginLimiter:
    """Locks one address after 5 wrong logins, and PIN login as a whole after 10
    wrong PINs, because an attacker can switch addresses. Each further mistake
    doubles the lock."""

    ADDRESS_FAILURES, ADDRESS_LOCK = 5, 60
    GLOBAL_FAILURES, GLOBAL_LOCK = 10, 30
    MAX_LOCK = 3600

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.reset()

    def reset(self):
        self.addresses = {}  # address -> [failures, locked until, last failure]
        self.failures = 0
        self.locked_until = 0.0

    def retry_after(self, address):
        """Seconds to wait before the next attempt, 0 when allowed"""
        until = max(self.locked_until, self.addresses.get(address, (0, 0.0))[1])
        return max(0, int(until - self.clock() + 0.999))

    def fail(self, address, id_was_right):
        now = self.clock()
        for key in [k for k, v in self.addresses.items() if now - v[2] > 2 * self.MAX_LOCK]:
            del self.addresses[key]
        entry = self.addresses.setdefault(address, [0, 0.0, now])
        entry[0] += 1
        entry[1] = now + self._lock(entry[0], self.ADDRESS_FAILURES, self.ADDRESS_LOCK)
        entry[2] = now
        if id_was_right:
            self.failures += 1
            self.locked_until = now + self._lock(self.failures, self.GLOBAL_FAILURES, self.GLOBAL_LOCK)

    def succeed(self, address):
        self.addresses.pop(address, None)
        self.failures = 0
        self.locked_until = 0.0

    def _lock(self, failures, allowed, first_lock):
        if failures < allowed:
            return 0
        return min(self.MAX_LOCK, first_lock * 2 ** min(failures - allowed, 12))


# -----------------------------------------------------------------------------
# Sessions
# -----------------------------------------------------------------------------
class Session:
    """One WebSocket of a phone. It counts as logged in only while HostServer.sessions holds it."""

    def __init__(self, ws, request):
        self.ws = ws
        self.transport = request.transport
        self.via_tunnel = request.remote in LOOPBACK and "Cf-Connecting-Ip" in request.headers
        self.address = client_address(request)
        self.refused_logins = 0
        self.token_key = None  # saved phone this session logged in with
        self.challenge = None  # (key, phone nonce, host nonce) while a saved phone logs in
        self.stream_token = None
        self.stream_transport = None
        self.held_keys = set()
        self.held_buttons = set()


class PendingSave:
    """The one 'save this PC' question currently shown on the PC screen"""

    def __init__(self, session, device_id, device_name):
        self.session = session
        self.device_id = device_id
        self.device_name = device_name
        self.task = None


def client_address(request):
    """Every tunnel visitor arrives from 127.0.0.1; cloudflared adds the real address.
    Anybody on the LAN could send that header too, so it only counts from loopback."""
    if request.remote in LOOPBACK:
        return request.headers.get("Cf-Connecting-Ip", request.remote)
    return request.remote or ""


def in_daemon_thread(function, *args):
    """Run a blocking function without holding back the end of the program. Returns a future."""
    loop = asyncio.get_running_loop()
    future = loop.create_future()

    def finish(result):
        if not future.done():
            future.set_result(result)

    def work():
        result = function(*args)
        try:
            loop.call_soon_threadsafe(finish, result)
        except RuntimeError:
            pass  # the loop ended meanwhile

    threading.Thread(target=work, daemon=True).start()
    return future


def same_text(a, b):
    return hmac.compare_digest(a.encode("utf-8", "surrogatepass"), b.encode("utf-8", "surrogatepass"))


def clean_name(value):
    """The name is shown in the approval window, so it must not be able to fake its text"""
    name = "".join(c for c in str(value or "") if c.isprintable())[:40].strip()
    return name or "스마트폰 기기"


class HostEvents:
    """What the server needs from the user interface. Called on the server's event loop."""

    def clients_changed(self, addresses):
        """Logged-in phones changed"""

    def devices_changed(self, count):
        """Number of saved phones"""

    def login_locked(self, seconds):
        """PIN login is blocked after too many wrong attempts"""

    async def confirm_device(self, device_name):
        """Ask the person at the PC. The task is cancelled when the phone gives up."""
        return False


class HostServer:
    def __init__(self, config, devices, controller, streamer, audio, events=None):
        self.config = config
        self.devices = devices
        self.controller = controller
        self.streamer = streamer
        self.audio = audio
        self.events = events or HostEvents()
        self.limiter = LoginLimiter()
        self.sessions = {}  # ws -> Session, logged-in phones only
        self.streams = {}   # stream token -> Session
        self.pending_save = None
        self.addresses = {}  # see reachable_addresses()
        self.relay_url = rendezvous.relay_url()
        self._relay_wanted = asyncio.Event()
        self._relay_task = None
        self._relayed = {}  # key of a saved phone -> the addresses its slot on the relay holds
        self.runner = None
        self._update_notice = None
        # Input calls sleep between press and release. One worker keeps their order
        # without blocking the event loop.
        self._input = ThreadPoolExecutor(max_workers=1, thread_name_prefix="input")

    # ------------------------------------------------------------ life cycle
    def add_routes(self, router):
        router.add_get("/", self.handle_index)
        router.add_get("/download/apk", self.handle_download_apk)
        router.add_get("/download/setup", self.handle_download_setup)
        router.add_get("/download/pc", self.handle_download_pc)
        router.add_get("/screen_stream", self.handle_screen_stream)
        router.add_get("/api/version", self.handle_version)
        router.add_get("/ws", self.handle_ws)

    def make_app(self):
        app = web.Application()
        self.add_routes(app.router)
        app.router.add_static("/", path=STATIC_DIR, name="static")
        app.on_response_prepare.append(self._revalidate_static_files)
        return app

    @staticmethod
    async def _revalidate_static_files(request, response):
        # Otherwise a browser may run an old app.js against a newer host
        response.headers.setdefault("Cache-Control", "no-cache")

    async def start(self, port, host="0.0.0.0"):
        self.runner = web.AppRunner(self.make_app(), shutdown_timeout=1)
        await self.runner.setup()
        await web.TCPSite(self.runner, host, port).start()
        self.streamer.start()
        self.audio.start()
        self.events.devices_changed(self.devices.count())

    async def stop(self):
        if self._relay_task:
            self._relay_task.cancel()
        await self.drop_clients(code=CLOSE_GOING_AWAY)
        if self.runner:
            await self.runner.cleanup()
        self._input.shutdown(wait=True)

    async def drop_clients(self, token_key=None, code=CLOSE_REVOKED):
        """End sessions: all of them, or only those of one saved phone"""
        dropped = [s for s in self.sessions.values() if token_key is None or s.token_key == token_key]
        # Take the rights away first: closing can wait for a peer that does not answer
        for session in dropped:
            self._logout(session)
        await asyncio.gather(*(self._close(s.ws, code) for s in dropped))

    @staticmethod
    async def _close(ws, code=CLOSE_REVOKED):
        try:
            await asyncio.wait_for(ws.close(code=code), 3)
        except Exception:
            pass

    async def credentials_changed(self):
        """Call after a new ID or PIN: nobody stays connected with the old one"""
        self.limiter.reset()
        await self.drop_clients()

    async def forget_all_devices(self):
        self.devices.clear()
        await self.drop_clients()
        self.events.devices_changed(self.devices.count())

    async def announce_addresses(self):
        """Call after self.addresses changed: phones that are connected store the new ones"""
        self.update_relay()
        sessions = list(self.sessions.values())
        await asyncio.gather(*(self._send(session, "host_addresses", self.addresses) for session in sessions))

    # ----------------------------------------------------------------- relay
    def update_relay(self):
        """Call on the server's loop after the addresses or the saved phones changed"""
        if not self.relay_url:
            return
        self._relay_wanted.set()
        if self._relay_task is None or self._relay_task.done():
            self._relay_task = asyncio.ensure_future(self._keep_relay_current())

    async def _keep_relay_current(self):
        wait = None
        complete = False
        while True:
            try:
                await asyncio.wait_for(self._relay_wanted.wait(), wait)
            except asyncio.TimeoutError:
                if complete:
                    self._relayed.clear()  # the relay forgets slots that are not written for a month
            self._relay_wanted.clear()
            complete = await self._write_relay_slots()
            wait = RELAY_REFRESH_SECONDS if complete else RELAY_RETRY_SECONDS

    async def _write_relay_slots(self):
        """Phones outside the Wi-Fi only need the internet address, so nothing is written without one"""
        addresses = dict(self.addresses)
        if not addresses.get("tunnel"):
            return True
        try:
            keys = [key for key in self.devices.load() if re.fullmatch(r"[0-9a-f]{64}", key)]
        except OSError:
            return False
        self._relayed = {key: written for key, written in self._relayed.items() if key in keys}
        late = [key for key in keys if self._relayed.get(key) != addresses]
        written = await asyncio.gather(*(
            in_daemon_thread(rendezvous.publish, self.relay_url, key, addresses) for key in late
        ))
        for key, ok in zip(late, written):
            if ok:
                self._relayed[key] = addresses
        if late:
            print(f"[*] 주소 중계 서버 갱신: {sum(written)}/{len(late)}")
        return all(written)

    def has_tunnel_clients(self):
        return any(s.via_tunnel for s in list(self.sessions.values()))

    # ----------------------------------------------------------------- pages
    async def handle_index(self, request):
        return web.FileResponse(STATIC_DIR / "index.html", headers=NO_STORE)

    async def handle_version(self, request):
        return web.json_response({
            "version": APP_VERSION,
            "build_time": BUILD_TIME,
            "android_version_code": ANDROID_VERSION_CODE,
        }, headers={**NO_STORE, "Access-Control-Allow-Origin": "*"})

    @staticmethod
    def _download(pattern, content_type):
        """Newest matching file next to the program, otherwise the GitHub release page"""
        def version(path):
            return [int(n) for n in re.findall(r"\d+", path.name)], path.stat().st_mtime

        for folder in (STATIC_DIR, BASE_DIR):
            files = sorted(folder.glob(pattern), key=version)
            if files:
                return web.FileResponse(files[-1], headers={
                    "Content-Disposition": f'attachment; filename="{files[-1].name}"',
                    "Content-Type": content_type,
                })
        raise web.HTTPFound(RELEASES_URL)

    async def handle_download_apk(self, request):
        return self._download("PhonePC_Remote*.apk", "application/vnd.android.package-archive")

    async def handle_download_setup(self, request):
        return self._download("PhonePC_Remote*_Setup.exe", "application/octet-stream")

    async def handle_download_pc(self, request):
        return self._download("PhonePC_Remote.exe", "application/octet-stream")

    # ---------------------------------------------------------------- screen
    async def handle_screen_stream(self, request):
        """Multipart MJPEG live desktop screen, only for a logged-in phone"""
        token = request.query.get("token")
        if token is None:
            # App 2.2.0 and older cannot send a token: tell the user instead of a black screen
            if self._update_notice is None:
                self._update_notice = draw_update_notice()
            return web.Response(body=self._update_notice, content_type="image/jpeg", headers=NO_STORE)
        session = self.streams.get(token)
        if session is None:
            return web.Response(status=403, text="login required", headers=NO_STORE)

        self._end_stream(session)
        transport = session.stream_transport = request.transport
        response = web.StreamResponse(headers={
            **NO_STORE,
            "Content-Type": "multipart/x-mixed-replace; boundary=frame",
        })
        stalled = False
        self.streamer.add_viewer()
        try:
            await response.prepare(request)
            await self._send_frames(session, transport, response)
        except asyncio.TimeoutError:
            stalled = True
        except (ConnectionError, RuntimeError):
            pass  # the phone closed the picture
        finally:
            self.streamer.remove_viewer()
            current = session.stream_transport is transport
            if current:
                session.stream_transport = None
        if stalled:
            # Browsers do not report the end of a multipart image, so say it on the WebSocket
            if transport:
                transport.abort()
            if current and session.ws in self.sessions:
                await self._send(session, "stream_ended")
        return response

    async def _send_frames(self, session, transport, response):
        # Browsers paint a part only when the next part begins, so every write
        # already contains the header of the following frame.
        part = b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"
        await response.write(part)
        last_id, last_sent = 0, 0.0
        while session.stream_transport is transport:
            frame_id, frame = self.streamer.get_frame()
            now = time.monotonic()
            if frame and (frame_id != last_id or now - last_sent >= STREAM_REPEAT_SECONDS):
                await asyncio.wait_for(response.write(frame + b"\r\n" + part), STREAM_WRITE_TIMEOUT)
                last_id, last_sent = frame_id, now
            await asyncio.sleep(0.015)

    @staticmethod
    def _end_stream(session):
        transport, session.stream_transport = session.stream_transport, None
        if transport:
            transport.abort()

    # ------------------------------------------------------------- WebSocket
    async def handle_ws(self, request):
        ws = web.WebSocketResponse(heartbeat=15)
        await ws.prepare(request)
        session = Session(ws, request)
        try:
            async for msg in ws:
                if msg.type != web.WSMsgType.TEXT:
                    continue
                try:
                    data = json.loads(msg.data)
                    payload = data.get("payload") or {}
                    await self._on_message(session, data.get("type"), payload)
                except (ValueError, TypeError, AttributeError, OSError) as e:
                    print(f"[!] 메시지 처리 실패: {type(e).__name__}")
        finally:
            self._logout(session)
        return ws

    @staticmethod
    async def _send(session, kind, payload=None):
        message = {"type": kind}
        if payload is not None:
            message["payload"] = payload
        try:
            await session.ws.send_json(message)
            return True
        except (ConnectionError, RuntimeError):
            return False

    async def _on_message(self, session, kind, payload):
        if kind == "auth":
            await self._login_with_pin(session, payload)
        elif kind == "auth_token":
            await self._login_with_token(session, payload)
        elif kind == "auth_token_start":
            await self._start_token_login(session, payload)
        elif kind == "auth_token_proof":
            await self._finish_token_login(session, payload)
        elif session.ws not in self.sessions:
            await self._send(session, "auth_required", {"message": "인증이 필요합니다."})
        elif kind == "ping":
            await session.ws.send_json({
                "type": "pong",
                "time": payload.get("time"),
                "stream": session.stream_transport is not None,
            })
        elif kind == "request_save_pc":
            await self._request_save(session, payload)
        elif kind == "cancel_save_pc":
            self._cancel_save(session)
        elif kind == "forget_pc":
            await self._forget(session)
        elif kind == "audio_enable":
            if payload.get("enabled", True):
                self.audio.add_subscriber(session.ws, session.transport)
            else:
                self.audio.remove_subscriber(session.ws)
        elif kind == "screen_quality":
            self.streamer.set_preset(payload.get("preset", "high"))
        else:
            self._on_input(session, kind, payload)

    # ----------------------------------------------------------------- login
    async def _login_with_pin(self, session, payload):
        # The lock is checked first: while it is on, not even the right PIN gets an answer
        wait = self.limiter.retry_after(session.address)
        if wait:
            await self._refuse(session, f"로그인 시도 횟수를 초과했습니다. {wait}초 후 다시 시도해 주세요.", wait)
            return
        id_ok = same_text(str(payload.get("id", "")).replace(" ", ""), self.config.partner_id)
        pin_ok = same_text(str(payload.get("pin", "")).strip(), self.config.pin)
        if not (id_ok and pin_ok):
            self.limiter.fail(session.address, id_ok)
            print(f"[!] 인증 실패 (ID/PIN 불일치): {session.address}")
            wait = self.limiter.retry_after(session.address)
            if wait:
                self.events.login_locked(wait)
                await self._refuse(session, f"ID 또는 비밀번호가 일치하지 않습니다. {wait}초 후 다시 시도해 주세요.", wait)
            else:
                await self._refuse(session, "ID 또는 비밀번호가 일치하지 않습니다.")
            return
        self.limiter.succeed(session.address)
        await self._accept(session, None, "인증 성공! 원격 제어가 활성화되었습니다.")

    async def _login_with_token(self, session, payload):
        # Apps before 2.3.0 send the token itself.
        # Not limited: tokens cannot be guessed, and an attacker must not lock out saved phones
        try:
            key, _ = self.devices.find(str(payload.get("token", "")).strip())
        except OSError as e:
            print(f"[!] 저장된 기기 목록 읽기 실패: {e}")
            key = None
        if not key:
            print(f"[!] 저장된 기기 토큰 인증 실패: {session.address}")
            await self._refuse(session, TOKEN_REFUSED)
            return
        await self._accept(session, key, "저장된 컴퓨터 인증 성공!")

    async def _start_token_login(self, session, payload):
        """Login of a saved phone since 2.3.0. The token is never sent: the PC proves first
        that it knows it, so a stranger at an old address of this PC learns nothing."""
        session.challenge = None
        phone_nonce = str(payload.get("nonce", ""))
        key = None
        if NONCE.fullmatch(phone_nonce):
            try:
                key, _ = self.devices.find_by_key_id(str(payload.get("key_id", "")))
            except OSError as e:
                print(f"[!] 저장된 기기 목록 읽기 실패: {e}")
        if not key:
            await self._refuse(session, TOKEN_REFUSED)
            return
        host_nonce = secrets.token_urlsafe(24)
        session.challenge = (key, phone_nonce, host_nonce)
        await self._send(session, "auth_challenge", {
            "nonce": host_nonce,
            "proof": login_proof(key, "host", phone_nonce, host_nonce),
        })

    async def _finish_token_login(self, session, payload):
        challenge, session.challenge = session.challenge, None  # every challenge counts once
        if challenge:
            key, phone_nonce, host_nonce = challenge
            record = None
            if same_text(str(payload.get("proof", "")), login_proof(key, "phone", host_nonce, phone_nonce)):
                try:
                    record = self.devices.load().get(key)  # it may have been removed since the challenge
                except OSError as e:
                    print(f"[!] 저장된 기기 목록 읽기 실패: {e}")
            if record:
                await self._accept(session, key, "저장된 컴퓨터 인증 성공!")
                return
        print(f"[!] 저장된 기기 토큰 인증 실패: {session.address}")
        await self._refuse(session, TOKEN_REFUSED)

    async def _refuse(self, session, message, retry_after=None):
        # The socket stays open: phones replace the reason with 'cannot connect' when it closes
        self._logout(session)
        payload = {"message": message}
        if retry_after:
            payload["retry_after"] = retry_after
        await self._send(session, "auth_fail", payload)
        session.refused_logins += 1
        if session.refused_logins >= MAX_REFUSED_LOGINS_PER_SOCKET:
            await self._close(session.ws)

    async def _accept(self, session, token_key, message):
        session.refused_logins = 0
        session.token_key = token_key
        if session.stream_token is None:
            session.stream_token = secrets.token_urlsafe(32)
        self.sessions[session.ws] = session
        self.streams[session.stream_token] = session
        print(f"[★] 인증 성공! 원격 제어 시작: {session.address}")
        payload = {
            "message": message,
            "pc_id": self.config.partner_id,
            "pc_name": socket.gethostname(),
            "version": APP_VERSION,
            "stream_token": session.stream_token,
            "addresses": self.addresses,
        }
        await self._send(session, "auth_success", payload)
        self._notify_clients()

    def _logout(self, session):
        """Take every right of this socket away and release what it was holding"""
        self._cancel_save(session)
        session.challenge = None
        if self.sessions.pop(session.ws, None) is None:
            return
        self.streams.pop(session.stream_token, None)
        session.stream_token = None
        self._end_stream(session)
        self.audio.remove_subscriber(session.ws)
        self._release_held(session)
        print(f"[-] 모바일 기기 연결 종료: {session.address}")
        self._notify_clients()

    def _notify_clients(self):
        self.events.clients_changed([s.address for s in self.sessions.values()])

    # ----------------------------------------------------------- saved phones
    async def _request_save(self, session, payload):
        device_id = str(payload.get("device_id") or "")[:64]
        pending = self.pending_save
        if pending:
            if device_id and pending.device_id == device_id:
                pending.session = session  # the phone reconnected while the question is open
            else:
                await self._send(session, "save_pc_rejected", {"message": "다른 기기의 등록 요청을 확인 중입니다. 잠시 후 다시 시도해 주세요."})
            return
        self.pending_save = PendingSave(session, device_id, clean_name(payload.get("device_name")))
        self.pending_save.task = asyncio.create_task(self._ask_and_save(self.pending_save))
        for other in self.sessions.values():
            self._release_held(other)

    def _cancel_save(self, session):
        pending = self.pending_save
        if pending and pending.session is session:
            self.pending_save = None
            pending.task.cancel()

    async def _ask_and_save(self, pending):
        confirmed = False
        try:
            # Clicks and keys sent just before the request must not reach the window
            await asyncio.get_running_loop().run_in_executor(self._input, int)
            confirmed = await asyncio.wait_for(self.events.confirm_device(pending.device_name), CONFIRM_TIMEOUT)
        except asyncio.TimeoutError:
            pass
        except Exception as e:
            print(f"[Confirm] 확인 창 오류: {e}")
        finally:
            if self.pending_save is pending:
                self.pending_save = None

        session = pending.session
        if session.ws.closed or session.ws not in self.sessions:
            return
        if not confirmed:
            await self._send(session, "save_pc_rejected", {"message": "PC 화면에서 등록 승인이 거부되었습니다."})
            return
        try:
            token = self.devices.add(pending.device_id, pending.device_name)
        except OSError as e:
            print(f"[!] 기기 저장 실패: {e}")
            await self._send(session, "save_pc_rejected", {"message": "PC에 기기 정보를 저장하지 못했습니다."})
            return
        sent = await self._send(session, "save_pc_success", {
            "token": token,
            "pc_id": self.config.partner_id,
            "pc_name": socket.gethostname(),
        })
        if not sent:
            self.devices.remove(self.devices.hash(token))
        self.events.devices_changed(self.devices.count())
        self.update_relay()

    async def _forget(self, session):
        if session.token_key is None:
            return
        key = session.token_key
        self.devices.remove(key)
        self.events.devices_changed(self.devices.count())
        await self.drop_clients(token_key=key)

    # ----------------------------------------------------------------- input
    def _run_input(self, function, *args, release=False):
        def run():
            # While the approval window is open only somebody at the PC may click it.
            # Checked here so that input already waiting in the queue is dropped too.
            # Releases still pass, so nothing stays pressed.
            if self.pending_save and not release:
                return
            try:
                function(*args)
            except Exception as e:
                print(f"[!] 입력 처리 오류: {type(e).__name__}")
        self._input.submit(run)

    def _release_held(self, session):
        if session.held_keys or session.held_buttons:
            self._run_input(self.controller.release, tuple(session.held_keys), tuple(session.held_buttons), release=True)
            session.held_keys.clear()
            session.held_buttons.clear()

    def _on_input(self, session, kind, payload):
        control = self.controller
        key = str(payload.get("key", "")).lower()

        if kind == "mouse_move":
            self._run_input(control.mouse_move, float(payload.get("dx", 0)), float(payload.get("dy", 0)))
        elif kind == "mouse_move_abs":
            self._run_input(control.mouse_move_abs, float(payload.get("rx", 0)), float(payload.get("ry", 0)))
        elif kind == "mouse_click":
            button = str(payload.get("button", "left"))
            action = payload.get("action", "click")
            if action == "down" and not self.pending_save:
                session.held_buttons.add(button)
            elif action == "up":
                session.held_buttons.discard(button)
            self._run_input(control.mouse_click, button, action, release=action == "up")
        elif kind == "mouse_scroll":
            self._run_input(control.mouse_scroll, float(payload.get("amount", 0)))
        elif kind == "key_press":
            self._run_input(control.key_press, key, payload.get("modifiers") or [])
        elif kind == "key_down":
            if not self.pending_save:
                session.held_keys.add(key)
            self._run_input(control.key_down, key)
        elif kind == "key_up":
            session.held_keys.discard(key)
            self._run_input(control.key_up, key, release=True)
        elif kind == "release_all_keys":
            # Mouse buttons stay: phones send this when the keyboard panel closes during a drag
            self._run_input(control.release, tuple(session.held_keys), release=True)
            session.held_keys.clear()
            self._run_input(control.release_stuck_modifiers, release=True)
        elif kind == "text_input":
            self._run_input(control.text_input, str(payload.get("text", "")))


def draw_update_notice():
    """Picture for apps that are too old to receive the live screen"""
    image = Image.new("RGB", (1280, 720), "#0b0f19")
    draw = ImageDraw.Draw(image)
    fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    lines = [
        (54, "#38bdf8", "앱 업데이트가 필요합니다", "Please update the app"),
        (32, "#e2e8f0", "보안 강화로 이전 버전의 앱에는 PC 화면이 표시되지 않습니다.", "Old versions can no longer show the PC screen."),
        (32, "#e2e8f0", "앱의 업데이트 버튼을 누르거나, 웹 브라우저라면 새로고침해 주세요.", "Install the latest app or reload this page."),
    ]
    y = 250
    for size, color, korean, english in lines:
        try:
            font, text = ImageFont.truetype(str(fonts / "malgun.ttf"), size), korean
        except OSError:
            font, text = ImageFont.load_default(size), english
        draw.text((640, y), text, font=font, fill=color, anchor="mm")
        y += 90 if size == 54 else 60
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=85)
    return buffer.getvalue()


# -----------------------------------------------------------------------------
# Port 8080
# -----------------------------------------------------------------------------
def _run_hidden(*command):
    return subprocess.run(command, capture_output=True, text=True, errors="ignore", creationflags=NO_WINDOW).stdout


def _port_owners(port):
    owners = set()
    for line in _run_hidden("netstat", "-ano", "-p", "TCP").splitlines():
        parts = line.split()
        # Proto, local address, remote address, state, PID. The state is translated
        # on some systems; a listening socket has remote port 0.
        if len(parts) == 5 and parts[1].endswith(f":{port}") and parts[2].endswith(":0") and parts[4].isdigit():
            owners.add(int(parts[4]))
    return owners - {0}


def _process_name(pid):
    match = re.match(r'"([^"]+)"', _run_hidden("tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH").strip())
    return match.group(1) if match else "알 수 없는 프로그램"


def _is_phonepc(port):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/api/version", timeout=2) as res:
            info = json.loads(res.read(4096))
        return isinstance(info, dict) and "version" in info and "build_time" in info
    except (OSError, ValueError):
        return False


def take_over_port(port):
    """End an earlier PhonePC Remote on this port. Any other program is left alone.
    Returns None when the port is free, otherwise a message for the user."""
    owners = _port_owners(port)
    if not owners:
        return None
    answers_as_phonepc = _is_phonepc(port)
    for pid in owners:
        name = _process_name(pid)
        if not answers_as_phonepc and name.lower() != "phonepc_remote.exe":
            return (
                f"다른 프로그램이 {port} 포트를 사용 중입니다: {name} (PID {pid})\n"
                "그 프로그램을 종료한 뒤 PhonePC Remote를 다시 실행해 주세요."
            )
        _run_hidden("taskkill", "/F", "/PID", str(pid))
    for _ in range(20):
        if not _port_owners(port):
            return None
        time.sleep(0.2)
    return f"이전에 실행한 PhonePC Remote가 {port} 포트를 놓지 않습니다. 작업 관리자에서 종료해 주세요."
