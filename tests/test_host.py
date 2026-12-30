"""
Host tests. They use a random port, temporary files and fake input, screen and
sound, so they never touch a running PhonePC Remote or the real mouse.

    python -m unittest discover tests
"""

import asyncio
import contextlib
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import os
from pathlib import Path
import socket
import struct
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
import numpy as np

os.environ["PHONEPC_RENDEZVOUS"] = "off"  # no test may write to the real relay

import gui_app
import host_core
import rendezvous
from audio_streamer import Resampler, to_stereo
from host_core import HostConfig, HostEvents, HostServer, LoginLimiter, TrustedDevices, clean_name
from server import CliEvents, CliServer
import tunnel as tunnel_module
from tunnel import PUBLIC_URL, Tunnel, ask_name_server, is_own_command


class FakeController:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        return lambda *args, **kwargs: self.calls.append((name, *args))


class FakeStreamer:
    def __init__(self):
        self.viewers = 0
        self.frame = (1, b"JPEG-1")

    def start(self): pass
    def set_preset(self, preset): self.preset = preset
    def add_viewer(self): self.viewers += 1
    def remove_viewer(self): self.viewers -= 1
    def get_frame(self): return self.frame


class FakeAudio:
    def __init__(self):
        self.subscribers = set()

    def start(self): pass
    def add_subscriber(self, ws, transport): self.subscribers.add(ws)
    def remove_subscriber(self, ws): self.subscribers.discard(ws)


class FakeEvents(HostEvents):
    def __init__(self):
        self.clients = []
        self.answer = None
        self.asked = []
        self.closed = 0

    def clients_changed(self, addresses):
        self.clients = addresses

    async def confirm_device(self, device_name):
        self.asked.append(device_name)
        self.answer = asyncio.get_running_loop().create_future()
        try:
            return await self.answer
        finally:
            self.closed += 1


class HostTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.output = contextlib.redirect_stdout(io.StringIO())
        self.output.__enter__()
        self.addCleanup(self.output.__exit__, None, None, None)

        self.config = HostConfig(self.folder / "config.json")
        self.devices = TrustedDevices(self.folder / "devices.json")
        self.controller = FakeController()
        self.host = self.make_host()
        self.http = TestServer(self.host.make_app(), host="127.0.0.1")
        await self.http.start_server()
        self.client = aiohttp.ClientSession()
        self.addAsyncCleanup(self.http.close)
        self.addAsyncCleanup(self.client.close)

    def make_host(self):
        self.events = FakeEvents()
        return HostServer(self.config, self.devices, self.controller, FakeStreamer(), FakeAudio(), self.events)

    async def connect(self, **headers):
        return await self.client.ws_connect(self.http.make_url("/ws"), headers={k.replace("_", "-"): v for k, v in headers.items()})

    async def ask(self, ws, kind, **payload):
        await ws.send_json({"type": kind, "payload": payload})
        return await asyncio.wait_for(ws.receive_json(), 3)

    async def login(self, ws=None, **extra):
        ws = ws or await self.connect()
        reply = await self.ask(ws, "auth", id=self.config.partner_id, pin=self.config.pin, **extra)
        self.assertEqual(reply["type"], "auth_success")
        return ws, reply["payload"]

    async def inputs(self, ws):
        """All input calls so far, after everything sent on ws was handled"""
        await self.ask(ws, "ping", time=1)
        await asyncio.get_running_loop().run_in_executor(self.host._input, int)
        return self.controller.calls

    async def until(self, condition):
        for _ in range(200):
            if condition():
                return
            await asyncio.sleep(0.01)
        self.fail("condition not reached")


class LoginTests(HostTestCase):
    async def test_nothing_secret_without_login(self):
        for path in ("/api/session-info", "/qr.png", "/host"):
            async with self.client.get(self.http.make_url(path)) as res:
                self.assertEqual(res.status, 404, path)
        async with self.client.get(self.http.make_url("/api/version")) as res:
            self.assertEqual((await res.json())["version"], host_core.APP_VERSION)
        ws = await self.connect()
        self.assertEqual((await self.ask(ws, "mouse_click"))["type"], "auth_required")
        self.assertEqual(self.controller.calls, [])

    async def test_pin_lock_keeps_socket_and_refuses_the_right_pin(self):
        ws = await self.connect()
        wrong = "0000"
        for _ in range(4):
            reply = await self.ask(ws, "auth", id=self.config.partner_id, pin=wrong)
            self.assertNotIn("retry_after", reply["payload"])
        reply = await self.ask(ws, "auth", id=self.config.partner_id, pin=wrong)
        self.assertEqual(reply["payload"]["retry_after"], 60)
        reply = await self.ask(ws, "auth", id=self.config.partner_id, pin=self.config.pin)
        self.assertEqual(reply["type"], "auth_fail")
        self.assertIn("초 후", reply["payload"]["message"])

    async def test_saved_phone_ignores_the_pin_lock(self):
        token = self.devices.add("phone", "내 폰")
        for _ in range(12):
            self.host.limiter.fail("1.2.3.4", True)
        ws = await self.connect()
        reply = await self.ask(ws, "auth_token", token=token)
        self.assertEqual(reply["type"], "auth_success")

    async def test_strange_values_are_refused_not_ignored(self):
        ws = await self.connect()
        for pin in ("한글", None, ["1"], "\ud800"):
            self.assertEqual((await self.ask(ws, "auth", id="아이디", pin=pin))["type"], "auth_fail")
            self.host.limiter.reset()
        await ws.send_str("[1, 2]")
        await ws.send_str("not json")
        await ws.send_str('{"type": "auth", "payload": 5}')
        await self.login(ws)

    async def test_forwarded_address_only_counts_from_loopback(self):
        ws = await self.connect(Cf_Connecting_Ip="203.0.113.9")
        await self.login(ws)
        self.assertEqual(self.events.clients, ["203.0.113.9"])
        self.assertTrue(self.host.has_tunnel_clients())

    async def test_new_pin_ends_sessions_and_streams(self):
        ws, payload = await self.login()
        self.config.renew_pin()
        await self.host.credentials_changed()
        message = await ws.receive()
        self.assertEqual((message.type, ws.close_code), (aiohttp.WSMsgType.CLOSE, 4001))
        async with self.client.get(self.http.make_url("/screen_stream"), params={"token": payload["stream_token"]}) as res:
            self.assertEqual(res.status, 403)


class SavedPhoneLoginTests(HostTestCase):
    """Login since 2.3.0: both sides prove that they know the token, nobody sends it"""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.token = self.devices.add("phone", "내 폰")
        self.key = TrustedDevices.hash(self.token)
        self.nonce = "n" * 22

    async def start(self, ws, **changes):
        fields = {"key_id": TrustedDevices.key_id(self.key), "nonce": self.nonce, **changes}
        return await self.ask(ws, "auth_token_start", **fields)

    def phone_proof(self, challenge):
        return host_core.login_proof(self.key, "phone", challenge["payload"]["nonce"], self.nonce)

    async def test_both_sides_prove_the_token(self):
        self.host.addresses = host_core.reachable_addresses("192.168.0.2", 8080, "https://abc.trycloudflare.com")
        ws = await self.connect()
        challenge = await self.start(ws)
        self.assertEqual(challenge["type"], "auth_challenge")
        host_nonce = challenge["payload"]["nonce"]
        self.assertEqual(challenge["payload"]["proof"], host_core.login_proof(self.key, "host", self.nonce, host_nonce))
        self.assertNotEqual(host_nonce, (await self.start(await self.connect()))["payload"]["nonce"])

        reply = await self.ask(ws, "auth_token_proof", proof=self.phone_proof(challenge))
        self.assertEqual(reply["type"], "auth_success")
        self.assertEqual(reply["payload"]["addresses"], {"lan": "192.168.0.2:8080", "tunnel": "abc.trycloudflare.com"})
        self.assertEqual(self.host.sessions[next(iter(self.host.sessions))].token_key, self.key)

        self.host.addresses = host_core.reachable_addresses("127.0.0.1", 8080)
        await self.host.announce_addresses()
        self.assertEqual(await ws.receive_json(), {"type": "host_addresses", "payload": {"lan": "", "tunnel": ""}})

    async def test_a_proof_counts_once_and_only_the_right_one(self):
        ws = await self.connect()
        challenge = await self.start(ws)
        mirrored = challenge["payload"]["proof"]  # what the PC itself just sent
        self.assertEqual((await self.ask(ws, "auth_token_proof", proof=mirrored))["type"], "auth_fail")
        right = self.phone_proof(challenge)
        self.assertEqual((await self.ask(ws, "auth_token_proof", proof=right))["type"], "auth_fail")
        self.assertEqual((await self.ask(ws, "mouse_click", button="left"))["type"], "auth_required")

    async def test_unknown_phone_or_bad_nonce(self):
        ws = await self.connect()
        for wrong in ({"key_id": "0" * 16}, {"key_id": None}, {"nonce": "short"}, {"nonce": None}):
            self.assertEqual((await self.start(ws, **wrong))["type"], "auth_fail", wrong)
        self.assertEqual((await self.ask(ws, "auth_token_proof", proof="x"))["type"], "auth_fail")

    async def test_phone_removed_before_the_proof(self):
        ws = await self.connect()
        challenge = await self.start(ws)
        self.devices.clear()
        self.assertEqual((await self.ask(ws, "auth_token_proof", proof=self.phone_proof(challenge)))["type"], "auth_fail")
        self.assertEqual(self.host.sessions, {})


class RelayTests(HostTestCase):
    """The PC leaves its internet address where saved phones outside the Wi-Fi find it"""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.slots = {}
        self.writes = 0
        self.relay_status = 204
        app = web.Application()
        app.router.add_put("/v1/{slot}", self.relay_put)
        relay = TestServer(app, host="127.0.0.1")
        await relay.start_server()
        self.addAsyncCleanup(relay.close)
        self.host.relay_url = str(relay.make_url("")).rstrip("/")
        self.addCleanup(lambda: self.host._relay_task and self.host._relay_task.cancel())
        self.keys = [TrustedDevices.hash(self.devices.add(name, name)) for name in ("phone", "tablet")]
        self.home = host_core.reachable_addresses("192.168.0.2", 8080, "https://abc.trycloudflare.com")

    async def relay_put(self, request):
        slot, key = request.match_info["slot"], request.headers.get("X-Write-Key", "")
        if hashlib.sha256(key.encode()).hexdigest()[:32] != slot:
            return web.Response(status=403)
        self.writes += 1
        if self.relay_status == 204:
            self.slots[slot] = await request.text()
        return web.Response(status=self.relay_status)

    async def announce(self, addresses):
        self.host.addresses = addresses
        await self.host.announce_addresses()

    def read_slot(self, key):
        return rendezvous.unseal(key, self.slots.get(rendezvous.slot(key), ""))

    async def test_every_saved_phone_finds_the_address(self):
        await self.announce(self.home)
        await self.until(lambda: len(self.slots) == 2)
        for key in self.keys:
            found = self.read_slot(key)
            self.assertEqual((found["tunnel"], found["lan"]), ("abc.trycloudflare.com", "192.168.0.2:8080"))
        text = self.slots[rendezvous.slot(self.keys[0])]
        self.assertRegex(text, r"^1\.[A-Za-z0-9_-]{64,1024}$")  # what the relay accepts
        self.assertNotIn("trycloudflare", text)
        self.assertIsNone(rendezvous.unseal(self.keys[1], text))
        # not the last character: its unused bits can change without changing what is decoded
        self.assertIsNone(rendezvous.unseal(self.keys[0], text[:20] + ("A" if text[20] != "A" else "B") + text[21:]))
        self.assertIsNone(rendezvous.unseal(self.keys[0], "nonsense"))

    async def test_written_once_per_address(self):
        await self.announce(self.home)
        await self.until(lambda: self.writes == 2)
        await self.announce(self.home)
        new = TrustedDevices.hash(self.devices.add("watch", "watch"))
        self.host.update_relay()
        await self.until(lambda: self.writes == 3)
        self.assertEqual(self.read_slot(new)["tunnel"], "abc.trycloudflare.com")
        await self.announce(host_core.reachable_addresses("192.168.0.2", 8080, "https://next.trycloudflare.com"))
        await self.until(lambda: self.writes == 6)
        self.assertEqual(self.read_slot(self.keys[0])["tunnel"], "next.trycloudflare.com")

    async def test_nothing_is_written_without_an_internet_address(self):
        await self.announce(host_core.reachable_addresses("192.168.0.2", 8080))
        await asyncio.sleep(0.2)
        self.assertEqual(self.writes, 0)

    async def test_a_failed_write_is_tried_again(self):
        self.relay_status = 503
        retry, host_core.RELAY_RETRY_SECONDS = host_core.RELAY_RETRY_SECONDS, 0.05
        self.addCleanup(setattr, host_core, "RELAY_RETRY_SECONDS", retry)
        await self.announce(self.home)
        await self.until(lambda: self.writes >= 4)
        self.assertEqual(self.slots, {})
        self.relay_status = 204
        await self.until(lambda: len(self.slots) == 2)
        writes = self.writes
        await asyncio.sleep(0.2)
        self.assertEqual(self.writes, writes)

    async def test_switched_off(self):
        self.host.relay_url = ""
        await self.announce(self.home)
        await asyncio.sleep(0.1)
        self.assertEqual(self.writes, 0)
        self.assertIsNone(self.host._relay_task)

    def test_only_https_or_this_computer(self):
        for value, expected in (("https://my.example/", "https://my.example"), ("off", ""), ("http://other.example", "")):
            os.environ["PHONEPC_RENDEZVOUS"] = value
            self.assertEqual(rendezvous.relay_url(), expected)
        os.environ["PHONEPC_RENDEZVOUS"] = "off"


class SessionTests(HostTestCase):
    async def test_foreign_socket_does_not_disturb_a_session(self):
        ws, _ = await self.login()
        await ws.send_json({"type": "key_down", "payload": {"key": "W"}})
        stranger = await self.connect()
        await stranger.close()
        self.assertEqual(await self.inputs(ws), [("key_down", "w")])
        self.assertEqual(len(self.events.clients), 1)

    async def test_disconnect_releases_only_its_own_input(self):
        first, _ = await self.login()
        second, _ = await self.login()
        await first.send_json({"type": "key_down", "payload": {"key": "ctrl"}})
        await first.send_json({"type": "mouse_click", "payload": {"button": "left", "action": "down"}})
        await second.send_json({"type": "key_down", "payload": {"key": "a"}})
        await self.inputs(first)
        await first.close()
        await self.until(lambda: len(self.host.sessions) == 1)
        self.assertEqual((await self.inputs(second))[-1], ("release", ("ctrl",), ("left",)))

    async def test_closing_the_keyboard_keeps_a_drag(self):
        ws, _ = await self.login()
        await ws.send_json({"type": "mouse_click", "payload": {"button": "left", "action": "down"}})
        await ws.send_json({"type": "key_down", "payload": {"key": "w"}})
        await ws.send_json({"type": "release_all_keys"})
        self.assertEqual((await self.inputs(ws))[-2:], [("release", ("w",)), ("release_stuck_modifiers",)])
        self.assertEqual(self.host.sessions[next(iter(self.host.sessions))].held_buttons, {"left"})

    async def test_audio_only_on_request(self):
        ws, _ = await self.login()
        self.assertFalse(self.host.audio.subscribers)
        await ws.send_json({"type": "audio_enable", "payload": {"enabled": True}})
        await self.inputs(ws)
        self.assertEqual(len(self.host.audio.subscribers), 1)
        await ws.close()
        await self.until(lambda: not self.host.audio.subscribers)


class StreamTests(HostTestCase):
    def stream(self, **params):
        return self.client.get(self.http.make_url("/screen_stream"), params=params)

    async def test_no_token_gets_a_notice_and_a_wrong_token_nothing(self):
        async with self.stream(t="1") as res:
            self.assertEqual((res.status, res.content_type), (200, "image/jpeg"))
            self.assertNotIn(b"JPEG-1", await res.read())
        async with self.stream(token="wrong") as res:
            self.assertEqual(res.status, 403)
        self.assertEqual(self.host.streamer.viewers, 0)

    async def test_frame_is_complete_at_once_and_not_repeated(self):
        ws, payload = await self.login()
        async with self.stream(token=payload["stream_token"]) as res:
            self.assertNotIn("Access-Control-Allow-Origin", res.headers)
            head = b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"
            expected = head + b"JPEG-1\r\n" + head
            self.assertEqual(await asyncio.wait_for(res.content.readexactly(len(expected)), 2), expected)
            self.assertTrue((await self.ask(ws, "ping", time=5))["stream"])
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(res.content.readany(), 0.4)
            self.host.streamer.frame = (2, b"JPEG-2")
            self.assertIn(b"JPEG-2", await asyncio.wait_for(res.content.readany(), 1))
        await self.until(lambda: self.host.streamer.viewers == 0)
        self.assertEqual(await self.ask(ws, "ping", time=6), {"type": "pong", "time": 6, "stream": False})

    async def test_stream_ends_with_the_session_and_with_a_newer_stream(self):
        ws, payload = await self.login()
        async with self.stream(token=payload["stream_token"]) as old:
            await old.content.readany()
            async with self.stream(token=payload["stream_token"]) as new:
                await new.content.readany()
                with self.assertRaises(aiohttp.ClientError):
                    await asyncio.wait_for(old.content.read(), 3)
                self.assertEqual(self.host.streamer.viewers, 1)
                self.assertTrue((await self.ask(ws, "ping", time=1))["stream"])
                await ws.close()
                with self.assertRaises(aiohttp.ClientError):
                    await asyncio.wait_for(new.content.read(), 3)
        await self.until(lambda: self.host.streamer.viewers == 0)

    async def test_stalled_viewer_is_reported(self):
        original, host_core.STREAM_WRITE_TIMEOUT = host_core.STREAM_WRITE_TIMEOUT, 0.3
        self.addCleanup(setattr, host_core, "STREAM_WRITE_TIMEOUT", original)
        ws, payload = await self.login()
        self.host.streamer.frame = (1, bytes(40_000_000))
        async with self.stream(token=payload["stream_token"]):
            self.assertEqual(await asyncio.wait_for(ws.receive_json(), 5), {"type": "stream_ended"})
            self.assertFalse((await self.ask(ws, "ping", time=1))["stream"])


class SavePcTests(HostTestCase):
    async def request(self, ws, device_id="phone", name="내 폰"):
        await ws.send_json({"type": "request_save_pc", "payload": {"device_id": device_id, "device_name": name}})

    async def test_approve(self):
        ws, _ = await self.login()
        await self.request(ws, name="폰\n승인하세요\u202e" + "x" * 100)
        await self.until(lambda: self.events.asked)
        self.assertEqual(self.events.asked[0], ("폰승인하세요" + "x" * 100)[:40])
        self.events.answer.set_result(True)
        reply = await asyncio.wait_for(ws.receive_json(), 3)
        self.assertEqual(reply["type"], "save_pc_success")
        self.assertNotIn(reply["payload"]["token"], self.devices.path.read_text(encoding="utf-8"))
        again = await self.connect()
        login = await self.ask(again, "auth_token", token=reply["payload"]["token"])
        self.assertEqual(login["type"], "auth_success")

    async def test_no_remote_input_while_asking(self):
        ws, _ = await self.login()
        other, _ = await self.login()
        await ws.send_json({"type": "key_down", "payload": {"key": "w"}})
        await self.request(ws)
        await self.until(lambda: self.events.asked)
        before = len(await self.inputs(ws))
        for sender in (ws, other):
            await sender.send_json({"type": "mouse_click", "payload": {}})
            await sender.send_json({"type": "mouse_click", "payload": {"action": "down"}})
            await sender.send_json({"type": "text_input", "payload": {"text": "x"}})
            await sender.send_json({"type": "key_press", "payload": {"key": "enter"}})
            await sender.send_json({"type": "mouse_click", "payload": {"action": "up"}})
            await self.inputs(sender)
        self.assertEqual([c[0:1] + c[2:] for c in self.controller.calls[before:]], [("mouse_click", "up")] * 2)
        self.assertIn(("release", ("w",), ()), self.controller.calls[:before])
        self.events.answer.set_result(False)
        self.assertEqual((await asyncio.wait_for(ws.receive_json(), 3))["type"], "save_pc_rejected")
        await other.send_json({"type": "mouse_move", "payload": {"dx": 1, "dy": 2}})
        self.assertEqual((await self.inputs(other))[-1], ("mouse_move", 1.0, 2.0))

    async def test_queued_clicks_do_not_reach_the_dialog(self):
        ws, _ = await self.login()
        self.host._input.submit(time.sleep, 0.3)
        for _ in range(20):
            await ws.send_json({"type": "mouse_click", "payload": {}})
        await self.request(ws)
        await self.until(lambda: self.events.asked)
        self.assertEqual(self.controller.calls, [])

    async def test_cancel_and_ask_again(self):
        ws, _ = await self.login()
        await self.request(ws)
        await self.until(lambda: self.events.asked)
        await ws.send_json({"type": "cancel_save_pc"})
        await self.request(ws)
        await self.until(lambda: len(self.events.asked) == 2)
        self.assertEqual(self.events.closed, 1)
        self.events.answer.set_result(True)
        self.assertEqual((await asyncio.wait_for(ws.receive_json(), 3))["type"], "save_pc_success")
        self.assertEqual(self.devices.count(), 1)

    async def test_closed_socket_closes_the_dialog_and_saves_nothing(self):
        ws, _ = await self.login()
        await self.request(ws)
        await self.until(lambda: self.events.asked)
        await ws.close()
        await self.until(lambda: self.events.closed == 1)
        self.assertIsNone(self.host.pending_save)
        self.assertEqual(self.devices.count(), 0)

    async def test_reconnected_phone_joins_and_others_wait(self):
        old, _ = await self.login()
        new, _ = await self.login()
        other, _ = await self.login()
        await self.request(old)
        await self.until(lambda: self.events.asked)
        await self.request(other, device_id="other")
        self.assertEqual((await asyncio.wait_for(other.receive_json(), 3))["type"], "save_pc_rejected")
        await self.request(new)
        await self.inputs(new)
        await old.close()
        await self.until(lambda: len(self.host.sessions) == 2)
        self.events.answer.set_result(True)
        self.assertEqual((await asyncio.wait_for(new.receive_json(), 3))["type"], "save_pc_success")
        self.assertEqual(len(self.events.asked), 1)

    async def test_forget(self):
        token = self.devices.add("phone", "내 폰")
        main, helper = await self.connect(), await self.connect()
        await self.ask(main, "auth_token", token=token)
        await self.ask(helper, "auth_token", token=token)
        pin_client, _ = await self.login()
        await helper.send_json({"type": "forget_pc"})
        for ws in (main, helper):
            await asyncio.wait_for(ws.receive(), 3)
            self.assertEqual(ws.close_code, 4001)
        self.assertEqual(self.devices.count(), 0)
        await self.ask(pin_client, "ping", time=1)


class DashboardTests(HostTestCase):
    def make_host(self):
        return CliServer(self.config, self.devices, self.controller, FakeStreamer(), FakeAudio(), CliEvents())

    async def status(self, path, host=None, **headers):
        headers = {k.replace("_", "-"): v for k, v in headers.items()}
        headers["Host"] = f"{host or 'localhost'}:{self.http.port}"
        async with self.client.get(self.http.make_url(path), headers=headers) as res:
            return res.status

    async def test_only_a_browser_on_this_pc(self):
        for path in ("/host", "/api/session-info", "/qr.png"):
            self.assertEqual(await self.status(path), 200, path)
            self.assertEqual(await self.status(path, host="evil.example"), 403, path)
            self.assertEqual(await self.status(path, Cf_Connecting_Ip="203.0.113.9"), 403, path)
            self.assertEqual(await self.status(path, X_Forwarded_For="203.0.113.9"), 403, path)

    async def test_dashboard_socket(self):
        url = self.http.make_url("/ws").with_query(role="host").with_host("localhost")
        with self.assertRaises(aiohttp.WSServerHandshakeError):
            await self.client.ws_connect(url)
        with self.assertRaises(aiohttp.WSServerHandshakeError):
            await self.client.ws_connect(url, origin="http://evil.example")
        ws = await self.client.ws_connect(url, origin=f"http://localhost:{self.http.port}")
        self.assertFalse((await ws.receive_json())["payload"]["connected"])
        phone, _ = await self.login()
        self.assertEqual((await ws.receive_json())["payload"], {"connected": True, "client": "127.0.0.1"})
        await phone.close()
        self.assertFalse((await ws.receive_json())["payload"]["connected"])


class LimiterTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.limiter = LoginLimiter(clock=lambda: self.now)

    def test_address_lock_doubles_and_expires(self):
        for _ in range(5):
            self.assertEqual(self.limiter.retry_after("a"), 0)
            self.limiter.fail("a", False)
        self.assertEqual(self.limiter.retry_after("a"), 60)
        self.assertEqual(self.limiter.retry_after("b"), 0)
        self.now += 60
        self.assertEqual(self.limiter.retry_after("a"), 0)
        self.limiter.fail("a", False)
        self.assertEqual(self.limiter.retry_after("a"), 120)

    def test_changing_addresses_does_not_help(self):
        guesses = 0
        for i in range(100000):
            if self.now > 1000 + 30 * 86400:
                break
            wait = self.limiter.retry_after(str(i))
            if wait:
                self.now += wait
                continue
            self.limiter.fail(str(i), True)
            guesses += 1
        self.assertLess(guesses, 800)  # of 9000 PINs in 30 days

    def test_success_and_reset(self):
        for i in range(10):
            self.limiter.fail(str(i), True)
        self.assertEqual(self.limiter.retry_after("new"), 30)
        self.limiter.reset()
        self.assertEqual(self.limiter.retry_after("new"), 0)


class StorageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "file.json"

    def test_old_tokens_keep_working(self):
        old = "0123456789abcdef" * 2
        self.path.write_text(json.dumps({old: {"device_id": "p", "device_name": "n"}}), encoding="utf-8")
        devices = TrustedDevices(self.path)
        key, record = devices.find(old)
        self.assertEqual(key, devices.hash(old))
        self.assertNotIn(old, self.path.read_text(encoding="utf-8"))
        self.assertEqual(devices.find(old)[1], record)
        self.assertEqual(devices.find(key), (None, None))  # the stored hash is no token

    def test_registering_again_replaces(self):
        devices = TrustedDevices(self.path)
        first = devices.add("p", "n")
        second = devices.add("p", "n")
        self.assertEqual(devices.find(first), (None, None))
        self.assertTrue(devices.find(second)[0])
        devices.add("", "ohne")
        devices.add("", "ohne")
        self.assertEqual(devices.count(), 3)
        devices.clear()
        devices.clear()
        self.assertEqual(devices.count(), 0)

    def test_config_keeps_values_and_repairs_damage(self):
        first = HostConfig(self.path)
        first.set_mode("wifi")
        second = HostConfig(self.path)
        self.assertEqual((first.partner_id, first.pin, "wifi"), (second.partner_id, second.pin, second.mode))
        self.path.write_text('{"partner_id": "12', encoding="utf-8")
        third = HostConfig(self.path)
        self.assertRegex(third.partner_id, r"^\d{9}$")
        self.assertRegex(third.pin, r"^\d{4}$")

    def test_clean_name(self):
        self.assertEqual(clean_name("  Galaxy\tS25 \n"), "GalaxyS25")
        self.assertEqual(clean_name(None), "스마트폰 기기")


class TunnelTests(unittest.TestCase):
    def test_only_own_processes(self):
        target = "http://127.0.0.1:8080"
        own = r'"C:\x\_MEI1\cloudflared.exe" tunnel --url http://127.0.0.1:8080 --logfile "C:\x y\tunnel_12_345.log"'
        self.assertTrue(is_own_command(own, target))
        self.assertFalse(is_own_command("cloudflared.exe tunnel run my-site", target))
        self.assertFalse(is_own_command("cloudflared.exe tunnel --url http://127.0.0.1:8080", target))
        self.assertFalse(is_own_command(own.replace(":8080", ":80801"), target))

    def test_error_address_is_not_the_tunnel(self):
        log = 'Post "https://api.trycloudflare.com/tunnel": timeout | https://some-new-name.trycloudflare.com |'
        self.assertEqual(PUBLIC_URL.findall(log), ["https://some-new-name.trycloudflare.com"])

    def test_disabled_tunnel_does_not_start(self):
        output = contextlib.redirect_stdout(io.StringIO())
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)
        tunnel = Tunnel(1, lambda url: None, enabled=False)
        tunnel._end_leftovers = lambda: None
        started = []
        tunnel._run_once = lambda: started.append(1)
        tunnel.start()
        time.sleep(0.2)
        self.assertEqual(started, [])
        tunnel.enable()
        time.sleep(0.2)
        self.assertEqual(started, [1])
        tunnel.disable()
        time.sleep(0.2)
        self.assertEqual(started, [1])
        tunnel.stop()

    def name_server(self, make_answer):
        """A name server on this PC that answers each question with make_answer(id)"""
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        sock.settimeout(5)
        self.addCleanup(sock.close)

        def serve():
            try:
                while True:
                    data, sender = sock.recvfrom(1500)
                    answer = make_answer(struct.unpack(">H", data[:2])[0])
                    if answer:
                        sock.sendto(answer, sender)
            except OSError:
                pass

        threading.Thread(target=serve, daemon=True).start()
        return sock.getsockname()[1]

    def test_name_server_answer(self):
        def header(flags, answers):
            return lambda ident: struct.pack(">HHHHHH", ident, flags, 1, answers, 0, 0)

        def ask(make_answer):
            return ask_name_server("127.0.0.1", "new-name.trycloudflare.com", 0.3, self.name_server(make_answer))

        self.assertIs(ask(header(0x8400, 2)), True)        # its own answer: two addresses
        self.assertIs(ask(header(0x8403, 0)), False)       # its own answer: no such name
        self.assertIsNone(ask(header(0x8400, 0)))          # the name exists without an address
        self.assertIsNone(ask(header(0x8003, 0)))          # hearsay from a resolver in between
        self.assertIsNone(ask(header(0x8405, 0)))          # refused
        self.assertIsNone(ask(lambda ident: struct.pack(">HHHHHH", ident ^ 1, 0x8400, 1, 2, 0, 0)))
        self.assertIsNone(ask(lambda ident: b"\x00"))
        self.assertIsNone(ask(lambda ident: None))         # silence
        self.assertIsNone(ask_name_server("127.0.0.1", "bad..name", 0.3, 9))

    def test_address_state(self):
        def state(published, *statuses):
            with mock.patch.object(tunnel_module, "is_name_published", lambda host: published), \
                    mock.patch.object(tunnel_module, "edge_addresses", lambda: list(range(len(statuses)))), \
                    mock.patch.object(tunnel_module, "edge_status", lambda host, address: statuses[address]):
                return tunnel_module.address_state("new-name.trycloudflare.com")

        self.assertEqual(state(True, 200, 200), "served")
        self.assertEqual(state(None, 200, 200), "served")    # the name servers cannot be asked from this network
        self.assertEqual(state(True, 502, 0), "served")      # the tunnel is known; the answer is the PC's business
        self.assertEqual(state(False, 200, 200), "waiting")  # phones could not find the name yet
        self.assertEqual(state(True, 200, 530), "waiting")   # one server knows the tunnel, the next does not yet
        self.assertEqual(state(None, 530, 530), "waiting")
        self.assertEqual(state(True, 0, 0), "named")         # Cloudflare cannot be asked from this network
        self.assertEqual(state(True), "named")
        self.assertEqual(state(None, 0, 0), "unknown")

    def run_tunnel(self, checks, **limits):
        """Runs one tunnel whose address check gives these answers in turn, the last one for good"""
        output = contextlib.redirect_stdout(io.StringIO())
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)

        class FakeProcess:
            _handle = 0

            def __init__(self, command, **options):
                Path(command[-1]).write_text("INF |  https://new-name.trycloudflare.com  |", encoding="utf-8")
                self.ended = False

            def poll(self):
                return 0 if self.ended else None

            def kill(self):
                self.ended = True

            def wait(self, timeout=None):
                return 0

        answers = list(checks)
        asked = []

        def check(host):
            asked.append(host)
            return answers.pop(0) if len(answers) > 1 else answers[0]

        patches = {"BASE_DIR": Path(folder.name), "READY_POLL": 0.02, "address_state": check, **limits}
        for name, value in patches.items():
            patcher = mock.patch.object(tunnel_module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(tunnel_module.subprocess, "Popen", FakeProcess)
        patcher.start()
        self.addCleanup(patcher.stop)

        shown = []
        tunnel = Tunnel(1, shown.append)
        tunnel.exe = Path(sys.executable)
        tunnel._job = types.SimpleNamespace(add=lambda process: None)
        thread = threading.Thread(target=tunnel._run_once, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(tunnel.stop)
        return tunnel, shown, thread, asked

    def wait_for(self, shown):
        for _ in range(150):
            if shown:
                break
            time.sleep(0.02)

    def test_address_is_shown_once_it_is_served_steadily(self):
        # One server answers before the others: a single success is not enough
        checks = ["waiting", "waiting", "served", "waiting", "served", "served", "served", "served"]
        tunnel, shown, thread, asked = self.run_tunnel(checks, READY_STREAK=3)
        self.wait_for(shown)
        self.assertEqual(shown, ["https://new-name.trycloudflare.com"])
        self.assertEqual(asked, ["new-name.trycloudflare.com"] * 7)
        self.assertTrue(thread.is_alive())   # and the tunnel keeps running

    def test_address_that_is_never_served_is_not_shown(self):
        tunnel, shown, thread, asked = self.run_tunnel(["waiting"], READY_TIMEOUT=0.2)
        thread.join(3)
        self.assertFalse(thread.is_alive())  # the worker asks for a new tunnel next
        self.assertEqual(shown, [])
        self.assertGreater(len(asked), 2)

    def test_address_is_shown_when_it_cannot_be_checked(self):
        tunnel, shown, thread, asked = self.run_tunnel(["unknown"], UNCHECKABLE_SECONDS=0.3)
        time.sleep(0.1)
        self.assertEqual(shown, [])
        self.wait_for(shown)
        self.assertEqual(shown, ["https://new-name.trycloudflare.com"])

    def test_named_address_is_shown_after_settling(self):
        # The name exists but Cloudflare's servers cannot be asked: the long wait before does not count
        checks = ["waiting"] * 10 + ["named"]
        tunnel, shown, thread, asked = self.run_tunnel(checks, UNCHECKABLE_SECONDS=0.05, SETTLE_SECONDS=0.3)
        for _ in range(100):
            if len(asked) > 12:
                break
            time.sleep(0.01)
        self.assertEqual(shown, [])
        self.wait_for(shown)
        self.assertEqual(shown, ["https://new-name.trycloudflare.com"])

    def test_closing_the_tunnel_ends_the_wait(self):
        tunnel, shown, thread, asked = self.run_tunnel(["waiting"])
        time.sleep(0.1)
        tunnel.refresh()
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(shown, [])


class UpdateTests(unittest.TestCase):
    SETUP = bytes(range(256)) * 1000

    def release(self, **changes):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(UpdateTests.SETUP)

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.handle_request, daemon=True).start()
        digest = hashlib.sha256(self.SETUP).hexdigest()
        url = f"http://127.0.0.1:{server.server_port}/setup"
        return {"url": url, "size": len(self.SETUP), "sha256": digest, **changes}

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        original = tempfile.tempdir
        tempfile.tempdir = folder.name
        self.addCleanup(setattr, tempfile, "tempdir", original)
        self.folder = Path(folder.name)

    def test_complete_file(self):
        progress = []
        installer = gui_app.download_setup(self.release(), progress.append)
        self.assertEqual((installer.name, installer.read_bytes()), ("PhonePC_Remote_Setup.exe", self.SETUP))
        self.assertEqual(progress[-1], 100)

    def test_damaged_file_is_never_kept(self):
        for wrong in ({"size": 5}, {"sha256": "0" * 64}):
            with self.assertRaises(RuntimeError):
                gui_app.download_setup(self.release(**wrong), lambda percent: None)
            self.assertEqual(list(self.folder.rglob("*.exe*")), [])

    def test_versions(self):
        self.assertTrue(gui_app.is_newer_version("2.10.0", "2.9.9"))
        for same_or_older in ("2.3", "2.3.0", "2.2.9", ""):
            self.assertFalse(gui_app.is_newer_version(same_or_older, "2.3.0"), same_or_older)


class AudioTests(unittest.TestCase):
    def test_resampler_is_continuous(self):
        for rate in (44100, 48000, 96000, 192000, 16000):
            t = np.arange(rate) / rate
            wave = np.stack([np.sin(2 * np.pi * 440 * t)] * 2, axis=1).astype(np.float32)
            resampler = Resampler(rate)
            out = np.concatenate([resampler.process(wave[i:i + 1024]) for i in range(0, len(wave), 1024)])
            self.assertAlmostEqual(len(out), 48000, delta=4)
            ideal = np.sin(2 * np.pi * 440 * np.arange(len(out)) / 48000)
            self.assertLess(np.abs(out[:, 0] - ideal).max(), 0.01, rate)

    def test_channel_layouts(self):
        self.assertEqual(to_stereo(np.array([[7]], np.int16)).tolist(), [[7, 7]])
        self.assertEqual(to_stereo(np.array([[1, 2]], np.int16)).tolist(), [[1, 2]])
        six = to_stereo(np.array([[100, 200, 10, 999, 20, 30]], np.int16))
        np.testing.assert_allclose(six, [[121, 228]], rtol=1e-5)
        self.assertEqual(to_stereo(np.zeros((3, 8), np.int16)).shape, (3, 2))


if __name__ == "__main__":
    unittest.main()
