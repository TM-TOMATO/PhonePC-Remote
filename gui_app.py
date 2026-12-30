"""
PhonePC Remote - Windows Native Desktop GUI Host Application
TeamViewer-style native desktop window displaying Partner ID, PIN, live QR code,
and automatic Cloudflare Internet Tunnel (works across different routers/LTE).
"""

import asyncio
import hashlib
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import urllib.request
import webbrowser
from tkinter import messagebox
from pathlib import Path
from PIL import Image, ImageTk
import qrcode

from audio_streamer import AudioStreamer
from confirm_dialog import fill_dialog
from host_core import (
    APP_VERSION, PORT, RELEASES_URL, STATIC_DIR,
    HostConfig, HostEvents, HostServer, TrustedDevices, get_local_lan_ip, reachable_addresses, take_over_port,
)
from input_controller import InputController
from screen_streamer import ScreenStreamer
from tray import TrayIcon, claim_instance, show_running_instance
from tunnel import Tunnel

LATEST_RELEASE_API = "https://api.github.com/repos/TM-TOMATO/PhonePC-Remote/releases/latest"
FONT = "Malgun Gothic"
TRAY_TITLE = "PhonePC Remote"
# Copies with the same version and port are one program: starting it again opens its window
INSTANCE_KEY = f"{APP_VERSION}:{PORT}"


class GuiEvents(HostEvents):
    """Passes server events to the window. Tk may only be used from its own thread."""

    def __init__(self, post):
        self.post = post  # post(callback) runs callback(app) on the Tk thread

    def clients_changed(self, addresses):
        self.post(lambda app: app.show_clients(len(addresses)))

    def devices_changed(self, count):
        self.post(lambda app: app.show_device_count(count))

    def login_locked(self, seconds):
        self.post(lambda app: app.show_login_lock(seconds))

    async def confirm_device(self, device_name):
        loop = asyncio.get_running_loop()
        answer = loop.create_future()

        def on_choice(accepted):
            loop.call_soon_threadsafe(lambda: answer.done() or answer.set_result(accepted))

        self.post(lambda app: app.open_confirm_popup(device_name, on_choice))
        try:
            return await answer
        finally:
            self.post(lambda app: app.close_confirm_popup())


class ServerThread(threading.Thread):
    """Runs the web server, and the tunnel once the server accepts connections"""

    def __init__(self, server, tunnel, post):
        super().__init__(daemon=True)
        self.server = server
        self.tunnel = tunnel
        self.post = post
        self.loop = asyncio.new_event_loop()

    def run(self):
        asyncio.set_event_loop(self.loop)
        error = take_over_port(PORT)
        if not error:
            try:
                self.loop.run_until_complete(self.server.start(PORT))
            except OSError as e:
                error = f"{PORT} 포트에서 서버를 시작하지 못했습니다.\n{e}"
        if error:
            self.post(lambda app: app.show_server_error(error))
            return
        self.tunnel.start()
        self.loop.run_forever()

    def call(self, coroutine, on_error=None):
        """Run a coroutine of the server from the Tk thread"""
        if not self.loop.is_running():
            coroutine.close()
            return None
        future = asyncio.run_coroutine_threadsafe(coroutine, self.loop)
        if on_error:
            future.add_done_callback(lambda f: f.exception() and self.post(lambda app: on_error(f.exception())))
        return future


def is_newer_version(remote, local):
    def parts(version):
        numbers = [int(n) for n in re.findall(r"\d+", version)][:4]
        return numbers + [0] * (4 - len(numbers))
    return parts(remote) > parts(local)


def fetch_latest_release():
    """Return {tag, url, size, sha256, notes} of the newest GitHub release"""
    request = urllib.request.Request(LATEST_RELEASE_API, headers={"User-Agent": "PhonePC-Remote-PC"})
    with urllib.request.urlopen(request, timeout=8) as res:
        data = json.loads(res.read().decode("utf-8"))
    setup = next((a for a in data.get("assets", []) if a.get("name", "").endswith("_Setup.exe")), {})
    digest = setup.get("digest") or ""
    return {
        "tag": str(data.get("tag_name", "")).lstrip("v"),
        "url": setup.get("browser_download_url", ""),
        "size": setup.get("size", 0),
        "sha256": digest[len("sha256:"):] if digest.startswith("sha256:") else "",
        "notes": data.get("body") or "",
    }


def download_setup(release, on_progress):
    """Download the installer and check it against size and hash from the GitHub API"""
    folder = Path(tempfile.gettempdir()) / "PhonePC_Remote_update"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(exist_ok=True)
    part = folder / "PhonePC_Remote_Setup.exe.part"
    checksum = hashlib.sha256()
    done = 0
    request = urllib.request.Request(release["url"], headers={"User-Agent": "PhonePC-Remote-PC"})
    with urllib.request.urlopen(request, timeout=60) as res, open(part, "wb") as f:
        while chunk := res.read(64 * 1024):
            f.write(chunk)
            checksum.update(chunk)
            done += len(chunk)
            on_progress(done * 100 // release["size"])
    if done != release["size"] or checksum.hexdigest() != release["sha256"]:
        part.unlink()
        raise RuntimeError("다운로드한 파일이 원본과 다릅니다. 다시 시도해 주세요.")
    installer = part.with_suffix("")
    os.replace(part, installer)
    return installer


# -----------------------------------------------------------------------------
# Desktop Native GUI (Tkinter Modern Dark Theme)
# -----------------------------------------------------------------------------
class PhonePCApp(tk.Tk):
    def __init__(self, start_hidden=False):
        super().__init__()
        self.ui_queue = queue.SimpleQueue()
        self.heartbeat = time.monotonic()  # last time the window thread handled its queue
        self.tray = TrayIcon(
            TRAY_TITLE,
            on_open=self.request_window,
            on_quit=lambda: self.post(lambda app: app.quit_app()),
            key=INSTANCE_KEY,
        )
        self.tray_hint_shown = False
        self.config_data = HostConfig()
        self.streamer = ScreenStreamer(preset="high")
        self.audio = AudioStreamer()
        self.server = HostServer(
            self.config_data, TrustedDevices(), InputController(),
            self.streamer, self.audio, GuiEvents(self.post)
        )
        self.tunnel = Tunnel(
            PORT, lambda url: self.post(lambda app: app.show_connection()),
            enabled=self.config_data.mode == "tunnel"
        )
        self.server_thread = ServerThread(self.server, self.tunnel, self.post)

        self.lan_ip = get_local_lan_ip()
        self.client_count = 0
        self.server_failed = False
        self.login_lock_timer = None
        self.confirm_popup = None
        self.latest_release = None
        self.is_downloading_update = False

        self.title("PhonePC Remote - PC 원격 제어 호스트")
        self.resizable(False, False)
        self.configure(bg="#0b0f19")
        self.scale = self.winfo_fpixels("1i") / 96  # display scaling, 1.0 = 100%
        try:
            self.icon_image = ImageTk.PhotoImage(Image.open(STATIC_DIR / "icon.png"))
            self.iconphoto(True, self.icon_image)
        except (OSError, tk.TclError):
            pass

        self.build_ui()
        self.show_connection()
        # The X button only hides the window: phones can still connect
        self.protocol("WM_DELETE_WINDOW", self.hide_to_tray)
        self.tray.start()
        if start_hidden:
            self.hide_to_tray(announce=False)

        self.after(50, self._run_posted)
        self.after(10000, self._watch_lan_ip)
        self.after(3000, lambda: self._find_update(quiet=True))
        self.server_thread.start()

    # ------------------------------------------------- calls from other threads
    def post(self, callback):
        """Run callback(app) on the Tk thread"""
        self.ui_queue.put(callback)

    def _run_posted(self):
        # Scheduled first: a message box opened below must not hold back later calls
        self.after(50, self._run_posted)
        self.heartbeat = time.monotonic()
        while True:
            try:
                callback = self.ui_queue.get_nowait()
            except queue.Empty:
                return
            try:
                callback(self)
            except Exception as e:
                print(f"[GUI] {type(e).__name__}: {e}")

    # ------------------------------------------------------------------ layout
    def px(self, value):
        return int(value * self.scale)

    def make_button(self, parent, text, command, size=9, bold=False, bg="#334155", fg="#ffffff", padx=8, pady=2):
        font = (FONT, size, "bold") if bold else (FONT, size)
        return tk.Button(parent, text=text, font=font, bg=bg, fg=fg, bd=0, padx=padx, pady=pady, command=command, cursor="hand2")

    def build_credential_row(self, card, title, color, copy, renew_text, renew):
        frame = tk.Frame(card, bg="#161f31", padx=16, pady=10)
        frame.pack(fill=tk.X)
        tk.Label(frame, text=title, font=(FONT, 9), fg="#94a3b8", bg="#161f31").pack(anchor=tk.W)
        row = tk.Frame(frame, bg="#161f31")
        row.pack(fill=tk.X, pady=2)
        value = tk.Label(row, font=("Consolas", 18, "bold"), fg=color, bg="#161f31")
        value.pack(side=tk.LEFT)
        self.make_button(row, "복사", copy).pack(side=tk.RIGHT)
        self.make_button(row, renew_text, renew, size=8, bg="#1e293b", fg="#94a3b8", padx=6).pack(side=tk.RIGHT, padx=(0, 4))
        return value

    def build_ui(self):
        # Header Frame
        header = tk.Frame(self, bg="#111827")
        header.pack(fill=tk.X, side=tk.TOP)
        tk.Label(header, text="🖥️ PhonePC Remote", font=(FONT, 15, "bold"), fg="#f8fafc", bg="#111827").pack(side=tk.LEFT, padx=18, pady=12)
        self.status_badge = tk.Label(header, font=(FONT, 10, "bold"), padx=10, pady=4)
        self.status_badge.pack(side=tk.RIGHT, padx=18, pady=12)
        self.show_clients(0)

        content = tk.Frame(self, bg="#0b0f19", padx=20, pady=15)
        content.pack(fill=tk.BOTH, expand=True)

        # Bottom Buttons. Packed before the rest, so they stay visible on small screens.
        btn_box = tk.Frame(content, bg="#0b0f19")
        btn_box.pack(fill=tk.X, side=tk.BOTTOM, pady=4)
        self.make_button(btn_box, "🔄 새 비밀번호", self.regen_pin, bg="#1e293b", fg="#e2e8f0", pady=7).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=(0, 4))
        self.update_btn = self.make_button(btn_box, "", self.check_update, bold=True, pady=7)
        self.update_btn.pack(side=tk.LEFT, expand=True, fill=tk.X, padx=2)
        self.show_update_button()
        self.make_button(btn_box, "❌ 종료", self.quit_app, bg="#ef4444", pady=7).pack(side=tk.RIGHT, expand=True, fill=tk.X, padx=(4, 0))

        # Saved phones
        device_box = tk.Frame(content, bg="#0b0f19")
        device_box.pack(fill=tk.X, side=tk.BOTTOM, pady=(0, 4))
        self.device_lbl = tk.Label(device_box, font=(FONT, 9), fg="#94a3b8", bg="#0b0f19")
        self.device_lbl.pack(side=tk.LEFT)
        self.forget_btn = self.make_button(device_box, "모두 해제", self.forget_devices, size=8, bg="#1e293b", fg="#94a3b8", padx=6)
        self.forget_btn.pack(side=tk.RIGHT)
        self.show_device_count(0)

        # TeamViewer Credentials Card
        card = tk.Frame(content, bg="#161f31", bd=1, relief=tk.SOLID, highlightbackground="#334155", highlightthickness=1)
        card.pack(fill=tk.X, pady=(0, 10))
        self.id_lbl = self.build_credential_row(card, "파트너 접속 ID (고정)", "#38bdf8", self.copy_id, "🔄 ID 변경", self.regen_id)
        tk.Frame(card, bg="#334155", height=1).pack(fill=tk.X)
        self.pin_lbl = self.build_credential_row(card, "접속 비밀번호 (PIN)", "#06b6d4", self.copy_pin, "🔄 새 PIN", self.regen_pin)

        # QR Code Display
        qr_box = tk.Frame(content, bg="#161f31", bd=1, relief=tk.SOLID, highlightbackground="#334155", highlightthickness=1, pady=10)
        qr_box.pack(fill=tk.X, pady=(0, 10))
        self.qr_label = tk.Label(qr_box, bg="#ffffff", bd=0)
        self.qr_label.pack(pady=4)
        tk.Label(qr_box, text="📷 스마트폰 카메라로 QR 코드를 비추면 즉시 페어링됩니다", font=(FONT, 9, "bold"), fg="#cbd5e1", bg="#161f31").pack(pady=2)

        # Connection Mode Switcher
        mode_box = tk.Frame(content, bg="#0b0f19")
        mode_box.pack(fill=tk.X, pady=(0, 6))
        self.btn_mode_tunnel = self.make_button(mode_box, "🌍 인터넷 (LTE/외부)", self.set_mode_tunnel, padx=6, pady=5)
        self.btn_mode_tunnel.pack(side=tk.LEFT, expand=True, fill=tk.X, padx=(0, 2))
        self.make_button(mode_box, "🔄 갱신", self.refresh_tunnel, size=8, bold=True, bg="#0369a1", padx=5, pady=5).pack(side=tk.LEFT, padx=(0, 3))
        self.btn_mode_wifi = self.make_button(mode_box, "📶 Wi-Fi 로컬", self.set_mode_wifi, padx=6, pady=5)
        self.btn_mode_wifi.pack(side=tk.RIGHT, expand=True, fill=tk.X, padx=(3, 0))

        # Connection Mode Banner
        banner = tk.Frame(content, bg="#1e293b", padx=12, pady=7)
        banner.pack(fill=tk.X, pady=(0, 4))
        self.conn_type_lbl = tk.Label(banner, font=(FONT, 9), bg="#1e293b", anchor="w", justify="left", wraplength=self.px(420))
        self.conn_type_lbl.pack(fill=tk.X)

        # LAN Direct IP info banner
        self.lan_info_lbl = tk.Label(content, font=(FONT, 8), fg="#64748b", bg="#0b0f19")
        self.lan_info_lbl.pack(anchor="w", pady=(0, 6))

    def fit_window(self):
        """Fonts grow with the display scaling, so the size has to come from the content.
        On a screen that is too low the QR code gives up the missing height."""
        available = self.winfo_screenheight() - self.px(80)
        self.show_qr(self.px(190))
        self.update_idletasks()
        missing = self.winfo_reqheight() - available
        if missing > 0:
            self.show_qr(max(120, self.px(190) - missing))
            self.update_idletasks()
        width = max(self.px(480), self.winfo_reqwidth())
        self.geometry(f"{width}x{min(self.winfo_reqheight(), available)}")

    def show_qr(self, size):
        self.tk_qr_img = ImageTk.PhotoImage(self.qr_image.resize((size, size), Image.Resampling.LANCZOS))
        self.qr_label.configure(image=self.tk_qr_img)

    # -------------------------------------------------------------- connection
    def show_connection(self):
        """Redraw ID, PIN, QR code and banner from the current state"""
        lan_url = f"http://{self.lan_ip}:{PORT}"
        tunnel_mode = self.config_data.mode == "tunnel"
        base = self.tunnel.url if tunnel_mode and self.tunnel.url else lan_url

        # Saved phones remember both addresses, so they still find this PC when one of them changes
        addresses = reachable_addresses(self.lan_ip, PORT, self.tunnel.url if tunnel_mode else "")
        if addresses != self.server.addresses:
            self.server.addresses = addresses
            self.server_thread.call(self.server.announce_addresses())

        self.id_lbl.configure(text=self.config_data.formatted_id)
        self.pin_lbl.configure(text=self.config_data.pin)
        self.lan_info_lbl.configure(text=f"💡 동일 Wi-Fi 접속 주소: {lan_url}")

        active, idle = {"fg": "#ffffff", "font": (FONT, 9, "bold")}, {"bg": "#1e293b", "fg": "#94a3b8", "font": (FONT, 9)}
        self.btn_mode_tunnel.configure(**({"bg": "#0284c7", **active} if tunnel_mode else idle))
        self.btn_mode_wifi.configure(**(idle if tunnel_mode else {"bg": "#10b981", **active}))
        if self.server_failed:
            self.conn_type_lbl.configure(text="⚠️ 서버가 실행되지 않아 스마트폰에서 연결할 수 없습니다.", fg="#f87171")
        elif not tunnel_mode:
            self.conn_type_lbl.configure(text=f"📶 동일 Wi-Fi 로컬 연결 (인터넷 터널 꺼짐):\n{lan_url}", fg="#34d399")
        elif self.tunnel.url:
            self.conn_type_lbl.configure(text=f"🌍 인터넷 터널 활성화 (LTE/외부 어디서나):\n{self.tunnel.url}", fg="#38bdf8")
        else:
            self.conn_type_lbl.configure(
                text="🌍 인터넷 터널 주소가 열리기를 기다리는 중입니다 (보통 몇 초, 길면 몇 분)...\n(그동안 QR 코드는 동일 Wi-Fi 주소로 연결됩니다)", fg="#facc15"
            )

        qr = qrcode.QRCode(box_size=6, border=1)
        qr.add_data(self.config_data.connect_url(base))
        qr.make(fit=True)
        self.qr_image = qr.make_image(fill_color="#000000", back_color="#ffffff").convert("RGB")
        self.fit_window()

    def _watch_lan_ip(self):
        self.after(10000, self._watch_lan_ip)
        ip = get_local_lan_ip()
        if ip != self.lan_ip:
            self.lan_ip = ip
            self.show_connection()

    def set_mode_tunnel(self):
        self.config_data.set_mode("tunnel")
        self.tunnel.enable()
        self.show_connection()

    def refresh_tunnel(self):
        self.tunnel.refresh()
        self.set_mode_tunnel()

    def set_mode_wifi(self):
        if self.config_data.mode != "wifi" and self.server.has_tunnel_clients():
            if not messagebox.askyesno(
                "Wi-Fi 로컬 모드",
                "인터넷으로 연결된 스마트폰이 있습니다.\nWi-Fi 로컬 모드로 바꾸면 그 연결이 끊어집니다.\n\n계속하시겠습니까?"
            ):
                return
        self.config_data.set_mode("wifi")
        self.tunnel.disable()
        self.show_connection()

    # ------------------------------------------------------------------ status
    def show_clients(self, count):
        self.client_count = count
        if self.login_lock_timer:
            self.after_cancel(self.login_lock_timer)
            self.login_lock_timer = None
        if count:
            text = "● 스마트폰 연결됨" if count == 1 else f"● 스마트폰 {count}대 연결됨"
            self.status_badge.configure(text=text, fg="#10b981", bg="#064e3b")
        else:
            text = "● 대기 중"
            self.status_badge.configure(text=text, fg="#facc15", bg="#1f2937")
        self.tray.set_tooltip(f"{TRAY_TITLE} - {text[2:]}")

    def show_login_lock(self, seconds):
        self.show_clients(self.client_count)
        self.status_badge.configure(text="● 로그인 반복 실패, 잠시 차단", fg="#fecaca", bg="#7f1d1d")
        self.login_lock_timer = self.after(seconds * 1000, lambda: self.show_clients(self.client_count))

    def show_server_error(self, message):
        self.server_failed = True
        self.status_badge.configure(text="● 서버 시작 실패", fg="#fecaca", bg="#7f1d1d")
        self.show_connection()
        messagebox.showerror("서버 시작 실패", message)

    # ------------------------------------------------------------- credentials
    def copy_id(self):
        self.clipboard_clear()
        self.clipboard_append(self.config_data.partner_id)
        messagebox.showinfo("복사 완료", f"파트너 ID [{self.config_data.partner_id}] 가 클립보드에 복사되었습니다.")

    def copy_pin(self):
        self.clipboard_clear()
        self.clipboard_append(self.config_data.pin)
        messagebox.showinfo("복사 완료", f"비밀번호 [{self.config_data.pin}] 가 클립보드에 복사되었습니다.")

    def regen_id(self):
        if messagebox.askyesno(
            "파트너 ID 변경",
            "파트너 접속 ID를 새로 생성하시겠습니까?\n지금 연결된 스마트폰은 모두 끊어집니다.\n\n"
            "(참고: '저장된 컴퓨터'로 등록된 스마트폰은 ID를 변경해도 바로 다시 연결할 수 있습니다.)"
        ):
            self.config_data.renew_id()
            self.server_thread.call(self.server.credentials_changed())
            self.show_connection()
            messagebox.showinfo("ID 변경 완료", f"새 파트너 ID [{self.config_data.formatted_id}] 가 설정되었습니다.")

    def regen_pin(self):
        self.config_data.renew_pin()
        self.server_thread.call(self.server.credentials_changed())
        self.show_connection()
        messagebox.showinfo(
            "비밀번호 갱신",
            f"새 비밀번호 [{self.config_data.pin}] 가 설정되었습니다.\n이전 비밀번호로 연결된 스마트폰은 끊었습니다.\n\n"
            "(참고: '저장된 컴퓨터'로 등록된 스마트폰은 비밀번호 없이 다시 연결할 수 있습니다. 이것도 막으려면 '모두 해제'를 누르세요.)"
        )

    # ------------------------------------------------------------ saved phones
    def show_device_count(self, count):
        self.device_lbl.configure(text=f"📱 PIN 없이 연결되는 저장된 기기: {count}대")
        self.forget_btn.configure(state=tk.NORMAL if count else tk.DISABLED)

    def forget_devices(self):
        if messagebox.askyesno(
            "저장된 기기 모두 해제",
            "PIN 없이 연결되도록 등록한 스마트폰을 모두 해제하고, 지금 연결된 스마트폰도 끊습니다.\n"
            "다시 쓰려면 스마트폰마다 ID와 PIN으로 연결해 새로 등록해야 합니다.\n\n계속하시겠습니까?"
        ):
            self.server_thread.call(
                self.server.forget_all_devices(),
                lambda e: messagebox.showerror("해제 실패", f"저장된 기기 목록을 지우지 못했습니다.\n{e}")
            )

    def open_confirm_popup(self, device_name, on_choice):
        self.close_confirm_popup()
        popup = self.confirm_popup = tk.Toplevel(self)

        def choose(accepted):
            on_choice(accepted)
            popup.destroy()

        fill_dialog(popup, device_name, choose)

    def close_confirm_popup(self):
        if self.confirm_popup:
            self.confirm_popup.destroy()
            self.confirm_popup = None

    # ----------------------------------------------------------------- updates
    def show_update_button(self):
        if self.latest_release:
            self.update_btn.configure(text=f"⚡ v{self.latest_release['tag']} 업데이트 가능!", bg="#e11d48", activebackground="#be123c")
        else:
            self.update_btn.configure(text=f"⚡ 버전 v{APP_VERSION} 확인", bg="#0284c7")

    def _find_update(self, quiet=False):
        """Ask GitHub in the background. quiet: only change the button, no message box."""
        def show(release, error):
            if release and is_newer_version(release["tag"], APP_VERSION):
                self.latest_release = release
            self.show_update_button()
            if quiet:
                return
            if error:
                messagebox.showinfo("업데이트 확인", f"현재 버전: v{APP_VERSION}\n\n(업데이트 서버 연결 확인 실패: {error})")
            elif self.latest_release:
                self.check_update()
            else:
                messagebox.showinfo("최신 버전", f"PhonePC Remote v{APP_VERSION}\n\n현재 최신 버전이 실행 중입니다.\n새로운 업데이트가 없습니다.")

        def work():
            release = error = None
            try:
                release = fetch_latest_release()
            except Exception as e:
                error = str(e)
            self.post(lambda app: show(release, error))

        threading.Thread(target=work, daemon=True).start()

    def check_update(self):
        if self.is_downloading_update:
            messagebox.showinfo("다운로드 진행 중", "현재 최신 버전 설치 프로그램을 다운로드하고 있습니다.\n잠시만 기다려주세요.")
            return
        release = self.latest_release
        if not release:
            self.update_btn.configure(text="⏳ 확인 중...")
            self._find_update()
            return

        notes = release["notes"]
        note_preview = f"\n\n[주요 변경 사항]\n{notes[:200]}" + ("..." if len(notes) > 200 else "") if notes else ""
        if messagebox.askyesno(
            "새 버전 업데이트",
            f"새로운 버전 (v{release['tag']})이 출시되었습니다!{note_preview}\n\n"
            f"지금 바로 최신 설치 프로그램을 다운로드하여\n"
            f"자동으로 업데이트를 진행하시겠습니까?"
        ):
            self.start_update_download(release)

    def start_update_download(self, release):
        if not (release["url"] and release["size"] and release["sha256"]):
            messagebox.showinfo("직접 다운로드", "설치 파일을 자동으로 확인할 수 없어 다운로드 페이지를 엽니다.")
            webbrowser.open(RELEASES_URL)
            return

        self.is_downloading_update = True
        self.update_btn.configure(text="📥 다운로드 중...", bg="#d97706")
        shown = [-1]

        def show_progress(percent):
            if percent != shown[0]:
                shown[0] = percent
                self.post(lambda app: app.update_btn.configure(text=f"📥 다운로드 중 ({percent}%)..."))

        def work():
            try:
                installer = download_setup(release, show_progress)
                self.post(lambda app: app.launch_installer(installer))
            except Exception as e:
                error = str(e)
                self.post(lambda app: app.update_failed(error))

        threading.Thread(target=work, daemon=True).start()

    def launch_installer(self, installer):
        messagebox.showinfo("다운로드 완료", "최신 버전 다운로드가 완료되었습니다.\n업데이트 설치 프로그램을 실행합니다.")
        try:
            # The installer starts the new version, which must not reuse this exe's unpacked files
            subprocess.Popen([str(installer)], env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})
        except OSError as e:
            self.update_failed(str(e))
            return
        self.quit_app()

    def update_failed(self, error):
        self.is_downloading_update = False
        self.show_update_button()
        messagebox.showerror("업데이트 실패", f"업데이트 중 오류가 발생했습니다:\n{error}\n\n웹 브라우저에서 직접 다운로드해 주세요.\n{RELEASES_URL}")

    # ------------------------------------------------------------ tray and exit
    def request_window(self):
        """Called on the tray thread. False when this window does not react any more."""
        self.post(lambda app: app.show_window())
        return time.monotonic() - self.heartbeat < 5

    def hide_to_tray(self, announce=True):
        if self.server_failed:
            self.quit_app()  # nothing left to keep running: the next start tries the port again
            return
        if not self.tray.visible:
            self.iconify()  # no notification area to come back from
            return
        self.withdraw()
        if announce and not self.tray_hint_shown:
            self.tray_hint_shown = True
            self.tray.show_message(
                "PhonePC Remote가 계속 실행 중입니다",
                "스마트폰에서 계속 연결할 수 있습니다. 알림 영역(트레이)의 아이콘을 누르면 창이 다시 열리고, "
                "완전히 끝내려면 [종료]를 누르세요.",
            )

    def show_window(self):
        self.deiconify()
        self.lift()
        self.focus_force()
        if self.confirm_popup:
            self.confirm_popup.lift()

    def quit_app(self):
        self.withdraw()
        self.tray.stop()
        self.tunnel.stop()
        stopping = self.server_thread.call(self.server.stop())
        if stopping:
            try:
                stopping.result(timeout=5)  # releases keys and buttons phones were holding
            except Exception:
                pass
        self.streamer.stop()
        self.audio.stop()
        self.destroy()


def main():
    if sys.stdout:  # a log file may not be able to store every character
        sys.stdout.reconfigure(errors="replace")
    start_hidden = "--tray" in sys.argv  # started with Windows: wait in the notification area
    if not claim_instance(INSTANCE_KEY):
        if start_hidden:
            return
        # It already runs, usually hidden in the notification area: starting it again only opens
        # its window. A copy that is still starting has no window yet, so this waits a little.
        for _ in range(40):
            if show_running_instance(INSTANCE_KEY):
                return
            time.sleep(0.25)
    PhonePCApp(start_hidden).mainloop()


if __name__ == "__main__":
    main()
