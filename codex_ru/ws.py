"""Минимальный RFC6455 клиент: бинарные фреймы поверх wss:// до Cloudflare Worker."""

from __future__ import annotations

import asyncio
import base64
import os
import ssl
from urllib.parse import urlsplit

OP_CONT = 0x0
OP_TEXT = 0x1
OP_BIN = 0x2
OP_CLOSE = 0x8
OP_PING = 0x9
OP_PONG = 0xA


class WebSocketError(Exception):
    pass


def _build_frame(opcode: int, payload: bytes) -> bytes:
    head = bytearray()
    head.append(0x80 | opcode)
    n = len(payload)
    if n < 126:
        head.append(0x80 | n)
    elif n < 65536:
        head.append(0x80 | 126)
        head += n.to_bytes(2, "big")
    else:
        head.append(0x80 | 127)
        head += n.to_bytes(8, "big")
    key = os.urandom(4)
    head += key
    masked = bytes(b ^ key[i & 3] for i, b in enumerate(payload))
    return bytes(head) + masked


class WebSocket:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, timeout: float) -> None:
        self._r = reader
        self._w = writer
        self._timeout = timeout
        self._closed = False
        self._frag = bytearray()

    @classmethod
    async def connect(cls, url: str, *, insecure: bool = False, timeout: float = 15.0) -> "WebSocket":
        u = urlsplit(url)
        if u.scheme not in ("ws", "wss"):
            raise WebSocketError(f"unsupported scheme: {u.scheme}")
        if not u.hostname:
            raise WebSocketError("missing host")

        host = u.hostname
        port = u.port or (443 if u.scheme == "wss" else 80)
        ctx = None
        if u.scheme == "wss":
            ctx = ssl.create_default_context()
            if insecure:
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE

        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port, ssl=ctx, server_hostname=host if ctx else None),
            timeout,
        )

        path = u.path or "/"
        if u.query:
            path += "?" + u.query
        key = base64.b64encode(os.urandom(16)).decode()
        host_header = host if u.port is None else f"{host}:{u.port}"
        request = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host_header}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "User-Agent: codex-ru/1.0\r\n"
            "\r\n"
        )
        writer.write(request.encode("ascii"))
        await writer.drain()

        head = await asyncio.wait_for(_read_until(reader, b"\r\n\r\n", 32768), timeout)
        status = head.split(b"\r\n", 1)[0]
        if b" 101 " not in status:
            writer.close()
            raise WebSocketError(f"handshake failed: {status.decode('latin-1', 'replace')}")

        return cls(reader, writer, timeout)

    async def send(self, data: bytes) -> None:
        if self._closed:
            raise WebSocketError("closed")
        self._w.write(_build_frame(OP_BIN, data))
        await self._w.drain()

    async def recv(self) -> bytes | None:
        while True:
            fin, opcode, payload = await self._read_frame()
            if opcode == OP_CLOSE:
                self._closed = True
                return None
            if opcode == OP_PING:
                self._w.write(_build_frame(OP_PONG, payload))
                await self._w.drain()
                continue
            if opcode == OP_PONG:
                continue
            if opcode in (OP_BIN, OP_TEXT):
                if fin:
                    return payload
                self._frag = bytearray(payload)
                continue
            if opcode == OP_CONT:
                self._frag += payload
                if fin:
                    out = bytes(self._frag)
                    self._frag.clear()
                    return out

    async def _read_frame(self) -> tuple[bool, int, bytes]:
        hdr = await asyncio.wait_for(self._r.readexactly(2), self._timeout)
        fin = bool(hdr[0] & 0x80)
        opcode = hdr[0] & 0x0F
        masked = bool(hdr[1] & 0x80)
        length = hdr[1] & 0x7F
        if length == 126:
            length = int.from_bytes(await self._r.readexactly(2), "big")
        elif length == 127:
            length = int.from_bytes(await self._r.readexactly(8), "big")
        mask = await self._r.readexactly(4) if masked else b""
        payload = await asyncio.wait_for(self._r.readexactly(length), self._timeout) if length else b""
        if masked:
            payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        return fin, opcode, payload

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._w.write(_build_frame(OP_CLOSE, b"\x03\xe8"))
            await self._w.drain()
        except Exception:
            pass
        try:
            self._w.close()
            await self._w.wait_closed()
        except Exception:
            pass


async def _read_until(reader: asyncio.StreamReader, delim: bytes, limit: int) -> bytes:
    buf = bytearray()
    while delim not in buf:
        chunk = await reader.read(4096)
        if not chunk:
            raise WebSocketError("connection closed during handshake")
        buf += chunk
        if len(buf) > limit:
            raise WebSocketError("handshake header too large")
    return bytes(buf)
