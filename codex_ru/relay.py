from __future__ import annotations

import asyncio
import logging

from .config import Settings
from .duplex import StreamDuplex, pipe
from .sni import extract_sni, tls_record_end
from .upstream import Upstream, build_upstream

log = logging.getLogger("codex-ru.relay")

LOOPBACK = {"127.0.0.1", "::1", "localhost"}


class Relay:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.upstream: Upstream = build_upstream(settings)
        self._servers: list[asyncio.AbstractServer] = []
        self._stop = asyncio.Event()
        self._conns: set[asyncio.Task] = set()

    async def start(self) -> None:
        await self.upstream.start()
        bind_hosts = [self.settings.listen_host]
        if self.settings.listen_host == "127.0.0.1":
            bind_hosts.append("::1")

        for host in bind_hosts:
            try:
                server = await asyncio.start_server(
                    self._handle_client, host, self.settings.listen_port, backlog=256
                )
            except OSError as exc:
                if host == "::1":
                    log.debug("ipv6 недоступен: %s", exc)
                    continue
                raise
            self._servers.append(server)
            log.info("слушаю %s:%d", host, self.settings.listen_port)

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._conns.add(task)
        peer = writer.get_extra_info("peername")
        try:
            hello = await self._read_client_hello(reader)
            if not hello:
                return
            host = extract_sni(hello) or self.settings.fallback_host
            if not self._allowed(host):
                log.warning("отказ: %s (пир %s)", host, peer)
                return
            try:
                upstream = await self.upstream.open(host, 443)
            except Exception as exc:
                log.warning("апстрим не открылся для %s: %s", host, exc)
                return

            await upstream.write(hello)
            local = StreamDuplex(reader, writer)
            log.info("туннель %s", host)
            await asyncio.gather(pipe(local, upstream), pipe(upstream, local))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.debug("ошибка клиента %s: %s", peer, exc)
        finally:
            try:
                writer.close()
            except Exception:
                pass
            if task is not None:
                self._conns.discard(task)

    def _allowed(self, host: str) -> bool:
        if self.settings.listen_host in LOOPBACK:
            return True
        return host in self.settings.hosts or host == self.settings.fallback_host

    async def _read_client_hello(
        self, reader: asyncio.StreamReader, limit: int = 16384
    ) -> bytes:
        buf = bytearray()
        while len(buf) < limit:
            end = tls_record_end(bytes(buf))
            if end is None:
                need = 5 - len(buf)
            elif end < 0:
                return bytes(buf)
            elif len(buf) >= end:
                return bytes(buf[:end])
            else:
                need = end - len(buf)

            try:
                chunk = await asyncio.wait_for(reader.read(max(need, 1)), 15.0)
            except asyncio.TimeoutError:
                return b""
            if not chunk:
                return b""
            buf += chunk
        return bytes(buf)

    async def run_forever(self) -> None:
        await self.start()
        loop = asyncio.get_running_loop()
        for sig in ("SIGINT", "SIGTERM"):
            try:
                import signal

                loop.add_signal_handler(getattr(signal, sig), self._stop.set)
            except (NotImplementedError, AttributeError, ValueError):
                pass
        await self._stop.wait()
        await self.close()

    async def close(self) -> None:
        for server in self._servers:
            server.close()
        for server in self._servers:
            try:
                await server.wait_closed()
            except Exception:
                pass
        for task in list(self._conns):
            task.cancel()
        if self._conns:
            await asyncio.gather(*self._conns, return_exceptions=True)
        await self.upstream.close()
