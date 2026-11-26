"""Апстримы: как туннель выходит наружу.

direct            — напрямую (работает, если провайдер не блокирует)
socks5://         — SOCKS5, локальный или удаленный, с логином/паролем
socks5h://        — то же, DNS решает прокси
http:// https://  — HTTP CONNECT, https = CONNECT через TLS до прокси
ssh://user@host   — поднимает `ssh -N -D`, socks на 127.0.0.1
wss://            — Cloudflare Worker (cloudflare/worker.js), TCP через WebSocket
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .config import Settings, app_dir
from .duplex import Duplex, StreamDuplex
from .ws import WebSocket


class UpstreamError(Exception):
    pass


class Upstream:
    async def start(self) -> None:
        return None

    async def open(self, host: str, port: int) -> Duplex:
        raise NotImplementedError

    async def close(self) -> None:
        return None


class DirectUpstream(Upstream):
    def __init__(self, timeout: float) -> None:
        self.timeout = timeout

    async def open(self, host: str, port: int) -> Duplex:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port), self.timeout
        )
        return StreamDuplex(reader, writer)


class ProxyUpstream(Upstream):
    def __init__(self, url: str, insecure: bool, timeout: float) -> None:
        u = urlsplit(url)
        scheme = u.scheme.lower()
        if scheme not in ("socks5", "socks5h", "http", "https"):
            raise UpstreamError(f"unsupported proxy scheme: {scheme}")
        if not u.hostname:
            raise UpstreamError("proxy host missing")
        self.scheme = scheme
        self.host = u.hostname
        self.port = u.port or (443 if scheme == "https" else 1080 if scheme.startswith("socks") else 8080)
        self.user = unquote(u.username) if u.username else None
        self.password = unquote(u.password) if u.password else None
        self.insecure = insecure
        self.timeout = timeout

    async def open(self, host: str, port: int) -> Duplex:
        ctx = None
        if self.scheme == "https":
            import ssl

            ctx = ssl.create_default_context()
            if self.insecure:
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE

        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(
                self.host, self.port, ssl=ctx, server_hostname=self.host if ctx else None
            ),
            self.timeout,
        )
        try:
            if self.scheme.startswith("socks"):
                await _socks5(reader, writer, host, port, self.user, self.password, self.timeout)
            else:
                await _http_connect(reader, writer, host, port, self.user, self.password, self.timeout)
        except Exception:
            writer.close()
            raise
        return StreamDuplex(reader, writer)


class WssUpstream(Upstream):
    def __init__(self, url: str, insecure: bool, timeout: float) -> None:
        self.url = url
        self.insecure = insecure
        self.timeout = timeout

    async def open(self, host: str, port: int) -> Duplex:
        ws = await WebSocket.connect(self.url, insecure=self.insecure, timeout=self.timeout)
        try:
            await ws.send(b"\x01" + port.to_bytes(2, "big") + host.encode("idna"))
        except Exception:
            await ws.close()
            raise
        return WsDuplex(ws)


class WsDuplex:
    __slots__ = ("ws", "buf")

    def __init__(self, ws: WebSocket) -> None:
        self.ws = ws
        self.buf = bytearray()

    async def read(self, n: int = 65536) -> bytes:
        while not self.buf:
            data = await self.ws.recv()
            if data is None:
                return b""
            self.buf += data
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    async def write(self, data: bytes) -> None:
        await self.ws.send(data)

    async def close(self) -> None:
        await self.ws.close()


class SshUpstream(Upstream):
    """ssh -N -D: локальный SOCKS5 через SSH-сервер. Ключ должен быть настроен."""

    def __init__(self, url: str, timeout: float) -> None:
        u = urlsplit(url)
        if not u.hostname:
            raise UpstreamError("ssh host missing")
        self.user = u.username or "root"
        self.host = u.hostname
        self.port = u.port or 22
        self.timeout = timeout
        self.proc: asyncio.subprocess.Process | None = None
        self.local_port = 0

    async def start(self) -> None:
        self.local_port = _free_port()
        cmd = [
            "ssh",
            "-N",
            "-D",
            f"127.0.0.1:{self.local_port}",
            "-o",
            "BatchMode=yes",
            "-o",
            "ExitOnForwardFailure=yes",
            "-o",
            "ServerAliveInterval=30",
            "-o",
            "ServerAliveCountMax=3",
            "-o",
            "StrictHostKeyChecking=accept-new",
            "-p",
            str(self.port),
            f"{self.user}@{self.host}",
        ]
        try:
            self.proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError as exc:
            raise UpstreamError("ssh не найден в PATH") from exc

        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.timeout
        while loop.time() < deadline:
            if self.proc.returncode is not None:
                err = b""
                if self.proc.stderr is not None:
                    err = await self.proc.stderr.read()
                raise UpstreamError(
                    "ssh завершился: " + err.decode("utf-8", "replace").strip()
                )
            try:
                _, w = await asyncio.open_connection("127.0.0.1", self.local_port)
                w.close()
                return
            except OSError:
                await asyncio.sleep(0.2)
        raise UpstreamError("ssh-туннель не поднялся за отведенное время")

    async def open(self, host: str, port: int) -> Duplex:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection("127.0.0.1", self.local_port), self.timeout
        )
        try:
            await _socks5(reader, writer, host, port, None, None, self.timeout)
        except Exception:
            writer.close()
            raise
        return StreamDuplex(reader, writer)

    async def close(self) -> None:
        if self.proc is not None and self.proc.returncode is None:
            self.proc.terminate()
            try:
                await asyncio.wait_for(self.proc.wait(), 5)
            except asyncio.TimeoutError:
                self.proc.kill()


def build_upstream(settings: Settings) -> Upstream:
    raw = (settings.upstream or "direct").strip()
    low = raw.lower()
    if low in ("", "direct", "none", "off"):
        return DirectUpstream(settings.connect_timeout)
    if low.startswith("xray:"):
        rest = raw[5:]
        if rest.startswith("//"):
            rest = rest[2:]
        return XrayUpstream(rest, settings.connect_timeout)
    if low.startswith("ssh://"):
        return SshUpstream(raw, settings.connect_timeout)
    if low.startswith(("ws://", "wss://")):
        return WssUpstream(raw, settings.insecure_upstream, settings.connect_timeout)
    if low.startswith(("socks5://", "socks5h://", "http://", "https://")):
        return ProxyUpstream(raw, settings.insecure_upstream, settings.connect_timeout)
    raise UpstreamError(f"неизвестный апстрим: {raw}")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _neko_config() -> Path | None:
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        return None
    path = Path(local) / "nekobox" / "settings" / "extra.json"
    return path if path.exists() else None


XRAY_URL = "https://github.com/XTLS/Xray-core/releases/latest/download/Xray-windows-64.zip"

# Где xray.exe лежит у популярных клиентов.
_XRAY_HINTS = (
    r"%LOCALAPPDATA%\Happ\core\xray.exe",
    r"%ProgramFiles%\FlyFrogLLC\Happ\core\xray.exe",
    r"%APPDATA%\NekoBox\xray.exe",
    r"%LOCALAPPDATA%\nekobox\xray.exe",
    r"%APPDATA%\v2rayN\xray.exe",
    r"%APPDATA%\v2rayN\bin\xray\xray.exe",
    r"%LOCALAPPDATA%\v2rayN\xray.exe",
    r"%LOCALAPPDATA%\Programs\v2rayN\xray.exe",
    r"%APPDATA%\Hiddify\xray.exe",
    r"%LOCALAPPDATA%\Programs\Hiddify\core\xray.exe",
    r"%LOCALAPPDATA%\Programs\Hiddify\xray.exe",
    r"%APPDATA%\nekoray\xray.exe",
    r"%LOCALAPPDATA%\Programs\nekoray\xray.exe",
)

# Каталоги, в которых имеет смысл поискать xray.exe, если точных путей нет.
_XRAY_ROOTS = (
    r"%LOCALAPPDATA%\Programs",
    r"%LOCALAPPDATA%\Happ",
    r"%APPDATA%\v2rayN",
    r"%APPDATA%\Hiddify",
    r"%APPDATA%\NekoBox",
    r"%ProgramFiles%\FlyFrogLLC",
)


def _script_dirs() -> list[Path]:
    dirs: list[Path] = [app_dir()]
    for raw in (sys.argv[0] if sys.argv else "", __file__):
        try:
            dirs.append(Path(raw).resolve().parent)
        except (OSError, ValueError):
            continue
    return dirs


def _locate_xray() -> Path | None:
    # 1) рядом со скриптом и в своем каталоге
    for base in _script_dirs():
        for name in ("xray.exe", "xray"):
            path = base / name
            if path.exists():
                return path

    # 2) известные клиенты
    for raw in _XRAY_HINTS:
        path = Path(os.path.expandvars(raw))
        if path.exists():
            return path

    # 3) неглубокий поиск в папках клиентов
    for raw in _XRAY_ROOTS:
        root = Path(os.path.expandvars(raw))
        if not root.is_dir():
            continue
        try:
            for path in root.rglob("xray.exe"):
                if len(path.relative_to(root).parts) <= 5:
                    return path
        except OSError:
            continue

    found = shutil.which("xray")
    return Path(found) if found else None


def _download_xray(dest: Path, timeout: float = 90.0) -> Path:
    """Скачивает официальную сборку Xray-core, если рядом ничего нет."""
    import io
    import urllib.request
    import zipfile

    with urllib.request.urlopen(XRAY_URL, timeout=timeout) as resp:
        data = resp.read()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        member = next(
            (n for n in archive.namelist() if n.lower().endswith("xray.exe")), None
        )
        if member is None:
            raise UpstreamError("в скачанном архиве нет xray.exe")
        with archive.open(member) as src, open(dest, "wb") as out:
            shutil.copyfileobj(src, out)
    return dest


def _ensure_xray() -> Path:
    """Копирует xray.exe к себе, чтобы не зависеть от клиента, из которого он взят."""
    local = app_dir() / "xray.exe"
    if local.exists():
        return local

    source = _locate_xray()
    if source is not None:
        try:
            shutil.copy2(source, local)
            return local
        except OSError:
            return source

    if os.environ.get("CODEX_RU_NO_DOWNLOAD"):
        raise UpstreamError(
            "xray.exe не найден. Положи его рядом со скриптом или скачай: " + XRAY_URL
        )
    try:
        return _download_xray(local)
    except Exception as exc:  # noqa: BLE001
        raise UpstreamError(
            "xray.exe не найден и не скачался. Поставь Happ/NekoBox/v2rayN, "
            f"положи xray.exe рядом со скриптом или скачай вручную: {XRAY_URL}"
        ) from exc


class XrayUpstream(Upstream):
    """Гоняет VLESS/REALITY напрямую через xray.exe — без NekoBox и его ядра.

    spec: путь к json-конфигу xray, либо "auto" — тогда берется конфиг NekoBox
    и один раз копируется в свой каталог, чтобы не зависеть от NekoBox.
    """

    def __init__(self, spec: str, timeout: float) -> None:
        self.spec = spec.strip().strip('"')
        self.timeout = timeout
        self.proc: asyncio.subprocess.Process | None = None
        self.port = 0
        self._err: list[bytes] = []
        self._err_task: asyncio.Task | None = None
        self._lock = asyncio.Lock()

    def _stderr_text(self) -> str:
        return b"".join(self._err).decode("utf-8", "replace").strip()[:800]

    async def _drain_stderr(self) -> None:
        proc = self.proc
        if proc is None or proc.stderr is None:
            return
        while True:
            chunk = await proc.stderr.read(4096)
            if not chunk:
                return
            self._err.append(chunk)
            if len(self._err) > 16:
                del self._err[0]

    def _source(self) -> Path:
        if self.spec in ("", "auto"):
            cached = app_dir() / "vless.json"
            if cached.exists():
                return cached
            found = _neko_config()
            if found is None:
                raise UpstreamError(
                    "нет конфига xray. Выбери сервер: python codex_ru_patcher.py node --auto "
                    "(или укажи путь: xray:C:\\path\\config.json)"
                )
            shutil.copy2(found, cached)
            return cached
        path = Path(self.spec)
        if not path.exists():
            raise UpstreamError(f"конфиг не найден: {path}")
        return path

    async def start(self) -> None:
        async with self._lock:
            await self._start_locked()

    async def _start_locked(self) -> None:
        source = self._source()
        try:
            cfg = json.loads(source.read_text("utf-8"))
        except (OSError, ValueError) as exc:
            raise UpstreamError(f"битый json в {source}: {exc}") from exc
        if not isinstance(cfg, dict):
            raise UpstreamError("конфиг xray должен быть объектом")

        self.port = _free_port()
        cfg["inbounds"] = [
            {
                "listen": "127.0.0.1",
                "port": self.port,
                "protocol": "socks",
                "settings": {"udp": False},
                "tag": "codex-ru-in",
            }
        ]
        log_cfg = cfg.get("log")
        cfg["log"] = {**(log_cfg if isinstance(log_cfg, dict) else {}), "loglevel": "warning"}

        runtime = app_dir() / "xray.json"
        runtime.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), "utf-8")

        exe = _ensure_xray()

        try:
            self.proc = await asyncio.create_subprocess_exec(
                str(exe),
                "-c",
                str(runtime),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            raise UpstreamError(f"не запустился xray: {exc}") from exc

        (app_dir() / "xray.pid").write_text(str(self.proc.pid), "utf-8")

        self._err.clear()
        self._err_task = asyncio.create_task(self._drain_stderr())

        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.timeout
        while loop.time() < deadline:
            if self.proc.returncode is not None:
                await asyncio.sleep(0.05)
                raise UpstreamError("xray завершился: " + (self._stderr_text() or "без вывода"))
            try:
                _, w = await asyncio.open_connection("127.0.0.1", self.port)
                w.close()
                return
            except OSError:
                await asyncio.sleep(0.15)
        raise UpstreamError("xray не открыл локальный порт")

    async def open(self, host: str, port: int) -> Duplex:
        if self.proc is None or self.proc.returncode is not None:
            await self.start()
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection("127.0.0.1", self.port), self.timeout
        )
        try:
            await _socks5(reader, writer, host, port, None, None, self.timeout)
        except Exception:
            writer.close()
            raise
        return StreamDuplex(reader, writer)

    async def close(self) -> None:
        if self._err_task is not None:
            self._err_task.cancel()
            self._err_task = None
        if self.proc is not None and self.proc.returncode is None:
            self.proc.terminate()
            try:
                await asyncio.wait_for(self.proc.wait(), 5)
            except asyncio.TimeoutError:
                self.proc.kill()
        (app_dir() / "xray.pid").unlink(missing_ok=True)


async def _socks5(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    host: str,
    port: int,
    user: str | None,
    password: str | None,
    timeout: float,
) -> None:
    if user is not None:
        writer.write(b"\x05\x02\x00\x02")
    else:
        writer.write(b"\x05\x01\x00")
    await writer.drain()

    ver, method = await asyncio.wait_for(reader.readexactly(2), timeout)
    if ver != 5:
        raise UpstreamError("не SOCKS5-прокси")
    if method == 0x02:
        if user is None:
            raise UpstreamError("прокси требует логин/пароль")
        ub = user.encode("utf-8")
        pb = (password or "").encode("utf-8")
        writer.write(b"\x01" + bytes([len(ub)]) + ub + bytes([len(pb)]) + pb)
        await writer.drain()
        _, status = await asyncio.wait_for(reader.readexactly(2), timeout)
        if status != 0:
            raise UpstreamError("SOCKS5: неверный логин/пароль")
    elif method != 0x00:
        raise UpstreamError(f"SOCKS5: нет подходящего метода ({method})")

    hb = host.encode("idna")
    writer.write(b"\x05\x01\x00\x03" + bytes([len(hb)]) + hb + port.to_bytes(2, "big"))
    await writer.drain()

    _, rep, _, atyp = await asyncio.wait_for(reader.readexactly(4), timeout)
    if rep != 0:
        raise UpstreamError(f"SOCKS5: отказ в CONNECT (код {rep})")
    if atyp == 0x01:
        await reader.readexactly(4)
    elif atyp == 0x03:
        n = (await reader.readexactly(1))[0]
        await reader.readexactly(n)
    elif atyp == 0x04:
        await reader.readexactly(16)
    await reader.readexactly(2)


async def _http_connect(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    host: str,
    port: int,
    user: str | None,
    password: str | None,
    timeout: float,
) -> None:
    auth = ""
    if user is not None:
        token = base64.b64encode(f"{user}:{password or ''}".encode("utf-8")).decode("ascii")
        auth = f"Proxy-Authorization: Basic {token}\r\n"
    request = (
        f"CONNECT {host}:{port} HTTP/1.1\r\n"
        f"Host: {host}:{port}\r\n"
        f"{auth}"
        "Proxy-Connection: keep-alive\r\n"
        "\r\n"
    )
    writer.write(request.encode("ascii"))
    await writer.drain()

    buf = bytearray()
    while b"\r\n\r\n" not in buf:
        chunk = await asyncio.wait_for(reader.read(4096), timeout)
        if not chunk:
            raise UpstreamError("прокси закрыл соединение")
        buf += chunk
        if len(buf) > 32768:
            raise UpstreamError("слишком длинный ответ прокси")
    status = bytes(buf).split(b"\r\n", 1)[0]
    if b" 200 " not in status:
        raise UpstreamError(f"прокси отказал: {status.decode('latin-1', 'replace')}")
