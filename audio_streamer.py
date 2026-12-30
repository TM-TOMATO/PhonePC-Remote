"""
Windows System Audio Loopback Streamer for PhonePC Remote
Captures default output device (speakers/headphones) using WASAPI Loopback via pyaudiowpatch,
and broadcasts PCM audio frames to subscribed clients.

The wire format is always 48 kHz / 16 bit / stereo, whatever the PC's device uses.
The device is open only while somebody is listening.
"""

import asyncio
import threading
import time
import numpy as np
import pyaudiowpatch as pyaudio

OUTPUT_RATE = 48000
CHUNK_FRAMES = 1024
# A loopback device delivers nothing while the PC is silent, so a changed default
# device can only be noticed by opening it again after some silence.
SILENCE_REOPEN_SECONDS = 5.0
# Drop live audio instead of queueing it when a phone cannot keep up
MAX_BUFFERED_BYTES = 64 * 1024


def to_stereo(samples):
    """(frames, channels) int16 -> (frames, 2) float32"""
    data = samples.astype(np.float32)
    channels = data.shape[1]
    if channels == 1:
        return np.repeat(data, 2, axis=1)
    stereo = data[:, :2].copy()
    if channels >= 6:
        stereo += 0.7 * data[:, 2:3]  # centre: speech in films
        for i in range(4, channels - 1, 2):
            stereo += 0.7 * data[:, i:i + 2]
    elif channels == 4:
        stereo += 0.7 * data[:, 2:4]
    return stereo


class Resampler:
    """Linear resampler that carries its position over chunk borders (no clicks)"""

    def __init__(self, rate_in, rate_out=OUTPUT_RATE):
        self.step = rate_in / rate_out
        self.position = 0.0
        self.tail = None

    def process(self, data):
        if self.step == 1.0:
            return data
        if self.tail is not None:
            data = np.concatenate((self.tail, data))
        last = len(data) - 1
        count = max(0, int(np.ceil((last - self.position) / self.step)))
        at = self.position + self.step * np.arange(count)
        index = at.astype(np.int64)
        weight = (at - index)[:, None].astype(np.float32)
        result = data[index] * (1 - weight) + data[index + 1] * weight

        position = self.position + self.step * count
        keep = min(int(position), last)
        self.tail = data[keep:]
        self.position = position - keep
        return result


class AudioStreamer:
    def __init__(self):
        self.is_running = False
        self.thread = None
        self.subscribers = {}  # ws -> (event loop, transport)
        self.lock = threading.Lock()
        self._listening = threading.Event()
        self._sending = {}  # ws -> send task, touched only on the event loop
        self._p = None
        self._stream = None

    def add_subscriber(self, ws, transport):
        """Call from the event loop that owns ws"""
        with self.lock:
            self.subscribers[ws] = (asyncio.get_running_loop(), transport)
            self._listening.set()

    def remove_subscriber(self, ws):
        with self.lock:
            self.subscribers.pop(ws, None)
            if not self.subscribers:
                self._listening.clear()

    def start(self):
        if self.is_running:
            return
        self.is_running = True
        self.thread = threading.Thread(target=self._capture_loop, daemon=True)
        self.thread.start()

    def stop(self):
        self.is_running = False
        self._listening.set()
        if self.thread:
            self.thread.join(timeout=1.0)

    def _cleanup(self):
        if self._stream:
            try:
                self._stream.stop_stream()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        if self._p:
            try:
                self._p.terminate()
            except Exception:
                pass
            self._p = None

    def _open_loopback(self):
        """Open the loopback of the current default output. Returns (rate, channels) or None."""
        self._p = pyaudio.PyAudio()
        wasapi_info = self._p.get_host_api_info_by_type(pyaudio.paWASAPI)
        default_speakers = self._p.get_device_info_by_index(wasapi_info['defaultOutputDevice'])
        for device in self._p.get_loopback_device_info_generator():
            if default_speakers['name'] in device['name']:
                rate = int(device['defaultSampleRate'])
                channels = device['maxInputChannels']
                self._stream = self._p.open(
                    format=pyaudio.paInt16,
                    channels=channels,
                    rate=rate,
                    input=True,
                    input_device_index=device['index'],
                    frames_per_buffer=CHUNK_FRAMES
                )
                return rate, channels
        return None

    def _capture_loop(self):
        while self.is_running:
            self._listening.wait()
            if not self.is_running:
                break
            try:
                opened = self._open_loopback()
                if opened:
                    self._pump(*opened)
                else:
                    time.sleep(2.0)
            except Exception:
                # Device might have changed or temporarily unavailable
                time.sleep(1.0)
            finally:
                self._cleanup()

    def _pump(self, rate, channels):
        resampler = Resampler(rate)
        last_data = time.monotonic()
        while self.is_running and self._listening.is_set():
            if self._stream.get_read_available() < CHUNK_FRAMES:
                if time.monotonic() - last_data > SILENCE_REOPEN_SECONDS:
                    return
                time.sleep(0.005)
                continue
            last_data = time.monotonic()
            data = self._stream.read(CHUNK_FRAMES, exception_on_overflow=False)
            samples = np.frombuffer(data, dtype=np.int16).reshape(-1, channels)
            audio = resampler.process(to_stereo(samples))
            self._broadcast(np.clip(audio, -32768, 32767).astype(np.int16).tobytes())

    def _broadcast(self, data):
        with self.lock:
            targets = list(self.subscribers.items())
        for ws, (loop, transport) in targets:
            try:
                loop.call_soon_threadsafe(self._send, ws, transport, data)
            except RuntimeError:  # event loop already closed
                self.remove_subscriber(ws)

    def _send(self, ws, transport, data):
        if ws.closed:
            self.remove_subscriber(ws)
            return
        if ws in self._sending or transport is None or transport.is_closing():
            return
        if transport.get_write_buffer_size() > MAX_BUFFERED_BYTES:
            return
        self._sending[ws] = asyncio.ensure_future(self._send_chunk(ws, data))

    async def _send_chunk(self, ws, data):
        try:
            await ws.send_bytes(data)
        except Exception:
            pass
        finally:
            self._sending.pop(ws, None)
