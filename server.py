"""
PhonePC Remote - terminal version of the PC host (python main.py --cli).
Shows ID, PIN and QR code in the console and on a dashboard page that only a
browser on this PC can open.

    --tunnel           also open a public internet address (Cloudflare tunnel)
    --forget-devices   remove all saved phones and exit
"""

import asyncio
import io
from pathlib import Path
import sys
import threading
import webbrowser

from aiohttp import web
import qrcode

from audio_streamer import AudioStreamer
from host_core import (
    LOOPBACK, NO_STORE, NO_WINDOW, PORT, STATIC_DIR,
    HostConfig, HostEvents, HostServer, TrustedDevices, get_local_lan_ip, reachable_addresses, take_over_port,
)
from input_controller import InputController
from screen_streamer import ScreenStreamer
from tunnel import Tunnel

# Ensure UTF-8 output for Windows console
if sys.platform == "win32" and sys.stdout:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

PROXY_HEADERS = ("Cf-Connecting-Ip", "Cf-Ray", "X-Forwarded-For", "X-Forwarded-Host", "Forwarded")
DASHBOARD_HOSTS = ("localhost", "127.0.0.1", "::1")


def is_local_dashboard(request):
    """True only for a browser on this PC. The address alone proves nothing: tunnel
    visitors arrive from 127.0.0.1 too, and a web page can point its own name there."""
    return (
        request.remote in LOOPBACK
        and request.url.host in DASHBOARD_HOSTS
        and not any(name in request.headers for name in PROXY_HEADERS)
    )


class CliEvents(HostEvents):
    def __init__(self):
        self.server = None

    def clients_changed(self, addresses):
        self.server.notify_dashboards(addresses)

    def login_locked(self, seconds):
        print(f"[!] 잘못된 로그인 시도가 반복되어 PIN 로그인을 {seconds}초 동안 차단합니다.")

    async def confirm_device(self, device_name):
        script = Path(__file__).parent / "confirm_dialog.py"
        process = await asyncio.create_subprocess_exec(sys.executable, str(script), device_name, creationflags=NO_WINDOW)
        try:
            return await process.wait() == 0
        finally:
            if process.returncode is None:
                process.kill()


class CliServer(HostServer):
    def __init__(self, *args):
        super().__init__(*args)
        self.events.server = self
        self.dashboards = set()
        self.public_url = ""

    def add_routes(self, router):
        super().add_routes(router)
        router.add_get("/host", self.handle_host)
        router.add_get("/api/session-info", self.handle_session_info)
        router.add_get("/qr.png", self.handle_qr_image)

    def connect_url(self):
        return self.config.connect_url(self.public_url or f"http://{get_local_lan_ip()}:{PORT}")

    @staticmethod
    def _require_dashboard(request):
        if not is_local_dashboard(request):
            raise web.HTTPForbidden(text="이 화면은 PC에서 http://localhost 로만 열 수 있습니다.")

    async def handle_host(self, request):
        self._require_dashboard(request)
        return web.FileResponse(STATIC_DIR / "host.html", headers=NO_STORE)

    async def handle_session_info(self, request):
        self._require_dashboard(request)
        return web.json_response({
            "id": self.config.partner_id,
            "formatted_id": self.config.formatted_id,
            "pin": self.config.pin,
            "ip": get_local_lan_ip(),
            "port": PORT,
            "url": self.connect_url(),
            "is_tunnel": bool(self.public_url),
        }, headers=NO_STORE)

    async def handle_qr_image(self, request):
        """Serve QR code PNG embedding ID and PIN for 1-touch pairing"""
        self._require_dashboard(request)
        buffer = io.BytesIO()
        qrcode.make(self.connect_url()).save(buffer, format="PNG")
        return web.Response(body=buffer.getvalue(), content_type="image/png", headers=NO_STORE)

    async def handle_ws(self, request):
        if request.query.get("role") != "host":
            return await super().handle_ws(request)
        self._require_dashboard(request)
        if request.headers.get("Origin") != f"http://{request.host}":
            raise web.HTTPForbidden()
        ws = web.WebSocketResponse(heartbeat=15)
        await ws.prepare(request)
        self.dashboards.add(ws)
        try:
            await ws.send_json(self._client_status([s.address for s in self.sessions.values()]))
            async for _ in ws:
                pass
        finally:
            self.dashboards.discard(ws)
        return ws

    @staticmethod
    def _client_status(addresses):
        return {
            "type": "client_status",
            "payload": {"connected": bool(addresses), "client": addresses[0] if addresses else ""},
        }

    def notify_dashboards(self, addresses):
        message = self._client_status(addresses)

        async def send():
            await asyncio.gather(*(ws.send_json(message) for ws in list(self.dashboards)), return_exceptions=True)

        self._notify_task = asyncio.create_task(send())


def print_banner(server):
    print("=" * 62)
    print(" 🚀 PhonePC Remote - 팀뷰어 스타일 PC 원격 제어 서버")
    print("=" * 62)
    print(f" 🖥️  내 파트너 ID   :  {server.config.formatted_id}")
    print(f" 🔑  비밀번호 (PIN) :  {server.config.pin}")
    print("-" * 62)
    print(f" 🌐  PC 제어 화면   :  http://localhost:{PORT}/host")
    print(f" 📱  모바일 로컬    :  http://{get_local_lan_ip()}:{PORT}")
    if server.public_url:
        print(f" 🌍  인터넷 터널    :  {server.public_url}")
    print("=" * 62)
    print(" 📷 스마트폰 카메라로 아래 QR 코드를 스캔하면 즉시 연결됩니다:\n")
    qr = qrcode.QRCode(border=2)
    qr.add_data(server.connect_url())
    qr.make(fit=True)
    qr.print_ascii(invert=True)
    print("\n" + "=" * 62)
    print(" 💡 PC 브라우저에 팀뷰어 안내 화면(대시보드)이 열립니다.")
    print(" ⌨️  종료하려면 Ctrl+C를 누르세요.")
    print("=" * 62 + "\n")


async def serve(use_tunnel):
    streamer = ScreenStreamer(preset="high")
    audio = AudioStreamer()
    server = CliServer(HostConfig(), TrustedDevices(), InputController(), streamer, audio, CliEvents())
    try:
        await server.start(PORT)
    except OSError as e:
        print(f"[!] {PORT} 포트에서 서버를 시작하지 못했습니다: {e}")
        return 1

    loop = asyncio.get_running_loop()

    async def publish_addresses():
        addresses = reachable_addresses(get_local_lan_ip(), PORT, server.public_url)
        if addresses != server.addresses:
            server.addresses = addresses
            await server.announce_addresses()

    async def watch_lan_address():
        while True:
            await asyncio.sleep(10)
            await publish_addresses()

    def on_tunnel(url):  # called on the tunnel's thread
        server.public_url = url
        asyncio.run_coroutine_threadsafe(publish_addresses(), loop)
        if url:
            print_banner(server)
        else:
            print("[*] 인터넷 터널이 끊어졌습니다. 다시 연결합니다...")

    await publish_addresses()
    watcher = asyncio.create_task(watch_lan_address())
    tunnel = Tunnel(PORT, on_tunnel)
    print_banner(server)
    if use_tunnel:
        print("[*] 외부 인터넷 연결용 Cloudflare 터널을 시작합니다. 주소가 준비되면 새 QR 코드를 표시합니다...")
        tunnel.start()
    threading.Thread(target=webbrowser.open, args=(f"http://localhost:{PORT}/host",), daemon=True).start()
    try:
        await asyncio.Event().wait()
    finally:
        watcher.cancel()
        tunnel.stop()
        await server.stop()
        streamer.stop()
        audio.stop()


def main():
    if "--forget-devices" in sys.argv:
        TrustedDevices().clear()
        print("[*] 저장된 스마트폰을 모두 해제했습니다.")
        return 0
    error = take_over_port(PORT)
    if error:
        print(f"[!] {error}")
        return 1
    try:
        return asyncio.run(serve("--tunnel" in sys.argv))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
