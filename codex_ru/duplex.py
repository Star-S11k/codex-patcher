from __future__ import annotations

import asyncio
from typing import Protocol

CHUNK = 65536


class Duplex(Protocol):
    async def read(self, n: int = CHUNK) -> bytes: ...
    async def write(self, data: bytes) -> None: ...
    async def close(self) -> None: ...


class StreamDuplex:
    __slots__ = ("reader", "writer")

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader = reader
        self.writer = writer

    async def read(self, n: int = CHUNK) -> bytes:
        return await self.reader.read(n)

    async def write(self, data: bytes) -> None:
        self.writer.write(data)
        await self.writer.drain()

    async def close(self) -> None:
        try:
            self.writer.close()
        except Exception:
            pass
        try:
            await self.writer.wait_closed()
        except Exception:
            pass


async def pipe(src: Duplex, dst: Duplex) -> None:
    try:
        while True:
            data = await src.read()
            if not data:
                break
            await dst.write(data)
    except (ConnectionError, OSError, asyncio.IncompleteReadError):
        pass
    except asyncio.CancelledError:
        raise
    finally:
        try:
            await dst.close()
        except Exception:
            pass
