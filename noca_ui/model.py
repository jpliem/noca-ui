"""Talks to the model server: opens connections, lists models, and checks that a model can do what NOCA needs."""
import base64
import json
import struct
import time
import zlib
from http.client import HTTPConnection, HTTPException, HTTPSConnection, HTTPResponse
from urllib.parse import urlsplit

TEST_SECONDS = 120
PING = {"type": "function", "function": {"name": "ping", "description": "Reports the color.", "parameters": {
    "type": "object", "properties": {"color": {"type": "string"}}, "required": ["color"]}}}


def request(url: str, path: str, key: str, body: bytes | None = None, accept: str = "application/json",
            timeout: float = TEST_SECONDS) -> tuple[HTTPConnection, HTTPResponse]:
    """The caller closes the connection. Redirects are not followed, so the key stays with this server."""
    parts = urlsplit(url)
    kind = HTTPSConnection if parts.scheme == "https" else HTTPConnection
    connection = kind(parts.hostname, parts.port, timeout=timeout)
    headers = {"Content-Type": "application/json", "Accept": accept, **({"Authorization": f"Bearer {key}"} if key else {})}
    try:
        connection.request("POST" if body else "GET", parts.path + path, body, headers)
        return connection, connection.getresponse()
    except BaseException:
        connection.close()
        raise


def fetch(url: str, path: str, key: str, body: dict | None = None) -> dict:
    try:
        connection, reply = request(url, path, key, json.dumps(body).encode() if body else None)
        try:
            raw = reply.read(8 << 20)
        finally:
            connection.close()
    except (OSError, HTTPException) as error:
        raise RuntimeError(f"Cannot reach the model server: {error}") from error
    if reply.status != 200:
        raise RuntimeError(f"The model server answered {reply.status}: {raw.decode(errors='replace')[:300]}")
    try:
        return json.loads(raw)
    except ValueError as error:
        raise RuntimeError("The model server did not answer with JSON. Check the address; it often ends in /v1.") from error


def names(url: str, key: str) -> list[str]:
    return sorted(str(m["id"]) for m in fetch(url, "/models", key).get("data") or [] if isinstance(m, dict) and "id" in m)


def red_square(size: int = 64) -> str:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = (b"\0" + b"\xff\0\0" * size) * size
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")
    return "data:image/png;base64," + base64.b64encode(png).decode()


def test(url: str, name: str, key: str, effort: str = "") -> dict:
    """NOCA needs tool calls, and images to see the desktop. One request checks both."""
    if not name:
        raise ValueError("Choose a model first.")
    ask = [{"type": "text", "text": "Call the ping tool with the color of this image."}, {"type": "image_url", "image_url": {"url": red_square()}}]
    body = {"model": name, "tools": [PING], "max_tokens": 2000, "messages": [{"role": "user", "content": ask}],
            **({"reasoning_effort": effort} if effort not in ("", "omit") else {})}
    started, images = time.time(), True
    try:
        answer = fetch(url, "/chat/completions", key, body)
    except RuntimeError as error:
        if "answered 4" not in str(error) or "answered 401" in str(error):
            raise
        images = False  # Many text-only models refuse the request; see whether it works without the image.
        answer = fetch(url, "/chat/completions", key, {**body, "messages": [{"role": "user", "content": "Call the ping tool with the color red."}]})
    message = ((answer.get("choices") or [{}])[0]).get("message") or {}
    calls = json.dumps(message.get("tool_calls") or "").lower()
    return {"seconds": round(time.time() - started, 1), "tools": "ping" in calls, "images": images and "red" in calls}
