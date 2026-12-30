"""
PhonePC Remote - Rendezvous
Leaves the current addresses of this PC where its saved phones can find them.

The internet address changes whenever the tunnel restarts. A phone that is not on the same
Wi-Fi at that moment has no way to learn the new one, so the PC writes it to a small public
relay (rendezvous-worker/worker.js). Each saved phone has a slot of its own there, and what
is written is encrypted with a key derived from that phone's token: the relay cannot read it.

The same calculations are in web/app.js (askRelay).
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
import urllib.error
import urllib.request

DEFAULT_URL = "https://phonepc-rendezvous.limpatchs.workers.dev"
NONCE_BYTES = 16
TAG_BYTES = 32


def relay_url():
    """PHONEPC_RENDEZVOUS replaces the relay, or switches it off with any value that is no https address"""
    url = os.environ.get("PHONEPC_RENDEZVOUS", DEFAULT_URL).strip().rstrip("/")
    return url if url.startswith(("https://", "http://127.0.0.1:")) else ""


def _derive(key_hex, purpose):
    return hmac.new(bytes.fromhex(key_hex), b"phonepc-rendezvous:" + purpose, hashlib.sha256).digest()


def write_key(key_hex):
    """Shown to the relay with every write: nobody else can fill the slot of this phone"""
    return _derive(key_hex, b"write").hex()


def slot(key_hex):
    return hashlib.sha256(write_key(key_hex).encode("ascii")).hexdigest()[:32]


def _keystream(key, nonce, length):
    blocks = (hmac.new(key, nonce + i.to_bytes(4, "big"), hashlib.sha256).digest() for i in range(length // 32 + 1))
    return b"".join(blocks)[:length]


def seal(key_hex, addresses):
    """Encrypt addresses for the phone that holds the token of key_hex"""
    text = json.dumps({"lan": addresses.get("lan", ""), "tunnel": addresses.get("tunnel", ""), "time": int(time.time())})
    plain = text.encode("ascii")
    nonce = secrets.token_bytes(NONCE_BYTES)
    cipher = bytes(a ^ b for a, b in zip(plain, _keystream(_derive(key_hex, b"encrypt"), nonce, len(plain))))
    tag = hmac.new(_derive(key_hex, b"mac"), nonce + cipher, hashlib.sha256).digest()
    return "1." + base64.urlsafe_b64encode(nonce + cipher + tag).rstrip(b"=").decode("ascii")


def unseal(key_hex, sealed):
    """What seal() got, or None when sealed was not made with this key"""
    try:
        version, _, body = sealed.partition(".")
        raw = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
        nonce, cipher, tag = raw[:NONCE_BYTES], raw[NONCE_BYTES:-TAG_BYTES], raw[-TAG_BYTES:]
        expected = hmac.new(_derive(key_hex, b"mac"), nonce + cipher, hashlib.sha256).digest()
        if version != "1" or len(raw) <= NONCE_BYTES + TAG_BYTES or not hmac.compare_digest(tag, expected):
            return None
        plain = bytes(a ^ b for a, b in zip(cipher, _keystream(_derive(key_hex, b"encrypt"), nonce, len(cipher))))
        return json.loads(plain)
    except (ValueError, TypeError):
        return None


def publish(url, key_hex, addresses, timeout=10):
    """Write the addresses into the slot of one saved phone. Blocks; False when it did not work."""
    request = urllib.request.Request(
        f"{url}/v1/{slot(key_hex)}",
        data=seal(key_hex, addresses).encode("ascii"),
        method="PUT",
        headers={"X-Write-Key": write_key(key_hex), "Content-Type": "text/plain", "User-Agent": "PhonePC-Remote"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return 200 <= response.status < 300
    except (urllib.error.URLError, OSError, ValueError):
        return False
