"""Выбор сервера из подписки (Happ / Tesla / любой vless-список).

Зачем: OpenAI не работает с российских адресов. Узел, который стоял по
умолчанию, находится в Москве — поэтому Codex висел. Здесь можно посмотреть
список серверов из подписки и переключить туннель на зарубежный.

Подписка ищется в логах Happ (subscription_log.txt) или задается ссылкой:

    python codex_ru_patcher.py node --list
    python codex_ru_patcher.py node "Швейцария 2"
    python codex_ru_patcher.py node --auto
"""

from __future__ import annotations

import base64
import json
import os
import re
import socket
import ssl
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

from .config import app_dir

# Страны, с которых OpenAI работает. Порядок = приоритет для --auto.
GOOD_COUNTRIES = {
    "CH": 1, "NL": 2, "DE": 3, "PL": 4, "FR": 5, "SE": 6, "DK": 7,
    "LV": 8, "GB": 9, "US": 10, "CA": 11, "FI": 12, "EE": 13, "LT": 14,
    "KZ": 20, "TR": 21, "AE": 22, "SG": 23, "JP": 24,
}
BLOCKED_COUNTRIES = {"RU", "BY", "IR", "KP", "SY", "CU"}

FLAG_TO_CODE = {
    "🇨🇭": "CH", "🇳🇱": "NL", "🇩🇪": "DE", "🇵🇱": "PL", "🇫🇷": "FR",
    "🇸🇪": "SE", "🇩🇰": "DK", "🇱🇻": "LV", "🇬🇧": "GB", "🇺🇸": "US",
    "🇨🇦": "CA", "🇫🇮": "FI", "🇪🇪": "EE", "🇱🇹": "LT", "🇰🇿": "KZ",
    "🇹🇷": "TR", "🇦🇪": "AE", "🇸🇬": "SG", "🇯🇵": "JP", "🇷🇺": "RU",
    "🇧🇾": "BY", "🇮🇷": "IR", "🇫🇲": "FM", "🇪🇺": "EU",
}

XRAY_XMUX = {
    "maxConcurrency": 2,
    "cMaxReuseTimes": 0,
    "hMaxRequestTimes": "600-900",
    "hMaxReusableSecs": "120-300",
    "hKeepAlivePeriod": 0,
}


class NodeError(Exception):
    pass


@dataclass
class Node:
    name: str
    host: str
    port: int
    uid: str
    params: dict = field(default_factory=dict)
    raw: dict | None = None

    @property
    def country(self) -> str:
        for flag, code in FLAG_TO_CODE.items():
            if flag in self.name:
                return code
        return ""

    @property
    def label(self) -> str:
        cc = self.country
        return f"{self.name.strip()}  [{cc or '??'}]" if cc else self.name.strip()

    @property
    def usable(self) -> bool:
        return self.country not in BLOCKED_COUNTRIES


# ------------------------------------------------------------------ подписка


def subscription_urls() -> list[str]:
    """Ссылки на подписки из логов Happ (самая свежая первой)."""
    found: list[str] = []
    local = os.environ.get("LOCALAPPDATA")
    candidates: list[Path] = []
    if local:
        candidates.append(Path(local) / "Happ" / "logs" / "subscription_log.txt")
        candidates.append(app_dir() / "subscription.txt")
    for path in candidates:
        if not path.exists():
            continue
        try:
            text = path.read_text("utf-8", "replace")
        except OSError:
            continue
        for url in re.findall(r"https?://[^\s\"'<>]+", text):
            if "/api/subscription/" in url and url not in found:
                found.append(url)
    return found


def fetch_subscription(url: str, timeout: float = 25.0) -> str:
    import urllib.request

    # Happ/5 отдает готовые конфиги xray (со всеми настройками транспорта),
    # остальные клиенты — base64-список vless://
    req = urllib.request.Request(url, headers={"User-Agent": "Happ/5"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    text = raw.decode("utf-8", "replace")
    if text.lstrip().startswith("["):
        return text
    if "://" not in text:
        try:
            text = base64.b64decode(raw + b"=" * (-len(raw) % 4)).decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001
            raise NodeError(f"не разобрал ответ подписки: {exc}") from exc
    return text


def _nodes_from_configs(configs: list) -> list[Node]:
    nodes: list[Node] = []
    for cfg in configs:
        if not isinstance(cfg, dict):
            continue
        name = str(cfg.get("remarks") or "").strip()
        outbound = None
        for item in cfg.get("outbounds") or []:
            if isinstance(item, dict) and item.get("protocol") == "vless":
                outbound = item
                break
        if outbound is None:
            continue
        try:
            vnext = outbound["settings"]["vnext"][0]
            host = vnext["address"]
            port = int(vnext.get("port", 443))
            uid = vnext["users"][0]["id"]
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        nodes.append(Node(name=name or f"{host}:{port}", host=host, port=port, uid=uid, raw=cfg))
    return nodes


def parse_nodes(text: str) -> list[Node]:
    stripped = text.lstrip()
    if stripped.startswith("["):
        try:
            configs = json.loads(stripped)
        except ValueError as exc:
            raise NodeError(f"битый json в подписке: {exc}") from exc
        return _nodes_from_configs(configs if isinstance(configs, list) else [])

    nodes: list[Node] = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("vless://"):
            continue
        u = urlsplit(line)
        if not u.hostname or not u.username:
            continue
        params = dict(parse_qsl(u.query))
        nodes.append(
            Node(
                name=unquote(u.fragment) or f"{u.hostname}:{u.port}",
                host=u.hostname,
                port=u.port or 443,
                uid=u.username,
                params=params,
            )
        )
    return nodes


def load_nodes(url: str | None = None) -> list[Node]:
    urls = [url] if url else subscription_urls()
    if not urls:
        raise NodeError(
            "не нашел ссылку на подписку. укажи: node --url https://.../api/subscription/vless/..."
        )
    last: Exception | None = None
    best: list[Node] = []
    for candidate in urls:
        try:
            parsed = parse_nodes(fetch_subscription(candidate))
        except Exception as exc:  # noqa: BLE001
            last = exc
            continue
        if len(parsed) > len(best):
            best = parsed
    if best:
        return best
    raise NodeError(f"подписка не дала серверов: {last or 'пустой ответ'}")


# ------------------------------------------------------------------ xray


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def build_xray(node: Node, port: int) -> dict:
    if node.raw is not None:
        raw = node.raw
        return {
            "log": {"loglevel": "warning"},
            "inbounds": [
                {
                    "listen": "127.0.0.1",
                    "port": port,
                    "protocol": "socks",
                    "settings": {"udp": False},
                    "tag": "codex-ru-in",
                }
            ],
            # из конфига панели берем только сами выходы: dns/routing/geoip
            # тянут за собой geodata-файлы и ломают запуск
            "outbounds": raw.get("outbounds") or [],
            "routing": {"domainStrategy": "AsIs"},
        }

    p = node.params
    net = p.get("type", "tcp")
    sec = p.get("security", "none")
    stream: dict = {"network": net, "security": sec}

    if sec == "reality":
        stream["realitySettings"] = {
            "fingerprint": p.get("fp", "chrome"),
            "password": p.get("pbk", ""),
            "serverName": p.get("sni", node.host),
            "shortId": p.get("sid", ""),
            "spiderX": p.get("spx", "/"),
            "show": False,
        }
    elif sec == "tls":
        stream["tlsSettings"] = {
            "serverName": p.get("sni", node.host),
            "fingerprint": p.get("fp", "chrome"),
            "allowInsecure": False,
        }

    if net == "ws":
        stream["wsSettings"] = {
            "path": p.get("path", "/"),
            "headers": {"Host": p.get("host") or p.get("sni") or node.host},
        }
    elif net == "xhttp":
        xmux = dict(XRAY_XMUX)
        try:
            extra = json.loads(p.get("extra", "{}"))
        except ValueError:
            extra = {}
        src = extra.get("xmux") if isinstance(extra, dict) else None
        if isinstance(src, dict):
            if src.get("maxConnections"):
                xmux["maxConcurrency"] = src["maxConnections"]
            if src.get("maxConcurrency"):
                xmux["maxConcurrency"] = src["maxConcurrency"]
            if src.get("hMaxReusableSecs"):
                xmux["hMaxReusableSecs"] = src["hMaxReusableSecs"]
            if src.get("hMaxRequestTimes"):
                xmux["hMaxRequestTimes"] = src["hMaxRequestTimes"]
            if src.get("hKeepAlivePeriod") is not None:
                xmux["hKeepAlivePeriod"] = src["hKeepAlivePeriod"]
        settings = {
            "path": p.get("path", "/"),
            "host": p.get("host") or p.get("sni") or node.host,
            "mode": p.get("mode", "auto"),
            "xmux": xmux,
        }
        if isinstance(extra, dict) and extra.get("xPaddingBytes"):
            settings["xPaddingBytes"] = extra["xPaddingBytes"]
        stream["xhttpSettings"] = settings

    user = {"id": node.uid, "encryption": p.get("encryption", "none")}
    if p.get("flow"):
        user["flow"] = p["flow"]

    return {
        "log": {"loglevel": "warning"},
        "inbounds": [
            {
                "listen": "127.0.0.1",
                "port": port,
                "protocol": "socks",
                "settings": {"udp": False},
                "tag": "codex-ru-in",
            }
        ],
        "outbounds": [
            {
                "protocol": "vless",
                "tag": "proxy",
                "settings": {"vnext": [{"address": node.host, "port": int(node.port), "users": [user]}]},
                "streamSettings": stream,
            },
            {"protocol": "freedom", "tag": "direct"},
        ],
        "routing": {"domainStrategy": "AsIs"},
    }


def xray_exe() -> Path:
    local = app_dir() / "xray.exe"
    if local.exists():
        return local
    raise NodeError("xray.exe не найден в " + str(app_dir()))


def save_node(node: Node) -> Path:
    """Пишет конфиг узла туда, откуда его берет туннель (vless.json)."""
    cfg = build_xray(node, _free_port())
    path = app_dir() / "vless.json"
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), "utf-8")
    (app_dir() / "node.txt").write_text(node.name.strip() + "\n", "utf-8")
    return path


def current_node_name() -> str:
    path = app_dir() / "node.txt"
    try:
        return path.read_text("utf-8").strip()
    except OSError:
        return ""


# ------------------------------------------------------------------ проверка


def _socks_open(host: str, port: int, proxy: tuple[str, int], timeout: float) -> socket.socket:
    s = socket.create_connection(proxy, timeout=timeout)
    s.sendall(b"\x05\x01\x00")
    if s.recv(2) != b"\x05\x00":
        raise NodeError("socks handshake")
    hb = host.encode("idna")
    s.sendall(b"\x05\x01\x00\x03" + bytes([len(hb)]) + hb + port.to_bytes(2, "big"))
    reply = s.recv(10)
    if len(reply) < 2 or reply[1] != 0:
        raise NodeError("socks connect failed")
    return s


def check_node(node: Node, tries: int = 3, timeout: float = 15.0) -> tuple[bool, float, str]:
    """Поднимает временный xray и дергает chatgpt.com. Возвращает (ok, ms, причина)."""
    exe = xray_exe()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    cfg = build_xray(node, port)
    path = Path(tempfile.gettempdir()) / f"codex-ru-check-{port}.json"
    path.write_text(json.dumps(cfg), "utf-8")
    proc = subprocess.Popen(
        [str(exe), "-c", str(path)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    total = 0.0
    try:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.4).close()
                break
            except OSError:
                if proc.poll() is not None:
                    return False, 0.0, "xray не запустился"
                time.sleep(0.2)
        else:
            return False, 0.0, "xray не открыл порт"

        for i in range(tries):
            started = time.monotonic()
            try:
                s = _socks_open("chatgpt.com", 443, ("127.0.0.1", port), timeout)
                ctx = ssl.create_default_context()
                tls = ctx.wrap_socket(s, server_hostname="chatgpt.com")
                tls.sendall(
                    b"GET /backend-api/me HTTP/1.1\r\nHost: chatgpt.com\r\n"
                    b"User-Agent: codex-ru\r\nConnection: close\r\n\r\n"
                )
                head = tls.recv(200).split(b"\r\n", 1)[0].decode("latin-1", "replace")
                tls.close()
            except Exception as exc:  # noqa: BLE001
                return False, 0.0, f"{type(exc).__name__}: {exc}"[:80]
            total += (time.monotonic() - started) * 1000
            if " 401" not in head and " 200" not in head:
                return False, 0.0, head or "пустой ответ"
            if i + 1 < tries:
                time.sleep(0.4)
        return True, total / tries, "ok"
    finally:
        proc.terminate()
        try:
            proc.wait(3)
        except Exception:  # noqa: BLE001
            proc.kill()
        path.unlink(missing_ok=True)


def pick_auto(nodes: list[Node], limit: int = 12) -> Node:
    """Перебирает зарубежные узлы и возвращает первый, который стабильно работает."""
    ranked = sorted(
        (n for n in nodes if n.usable),
        key=lambda n: (GOOD_COUNTRIES.get(n.country, 50), n.name),
    )[:limit]
    if not ranked:
        raise NodeError("в подписке нет зарубежных узлов")
    errors: list[str] = []
    for node in ranked:
        ok, ms, why = check_node(node)
        print(f"  {'OK  ' if ok else 'FAIL'} {node.label:<40} {ms:5.0f} ms  {why}")
        if ok:
            return node
        errors.append(node.label)
    raise NodeError("ни один узел не прошел проверку: " + ", ".join(errors[:5]))
