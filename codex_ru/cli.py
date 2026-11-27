from __future__ import annotations

import argparse
import asyncio
import json
import logging
import logging.handlers
import os
import socket
import ssl
import sys
import time
from pathlib import Path

from . import codexcfg, config, hosts, win
from .config import Settings

LOG = logging.getLogger("codex-ru.cli")

LEGACY_FLAGS = {
    "--provider",
    "--model",
    "--base-url",
    "--wire-api",
    "--env-key",
    "--name",
}


# ---------------------------------------------------------------- logging


def setup_logging(level: str, to_file: bool) -> None:
    handlers: list[logging.Handler] = []
    if to_file:
        handlers.append(
            logging.handlers.RotatingFileHandler(
                config.log_path(), maxBytes=5 * 1024 * 1024, backupCount=2, encoding="utf-8"
            )
        )
    handlers.append(logging.StreamHandler())
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        handlers=handlers,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )


# ---------------------------------------------------------------- helpers


def apply_overrides(base: Settings, args: argparse.Namespace) -> Settings:
    if getattr(args, "upstream", None):
        base.upstream = args.upstream
    if getattr(args, "port", None):
        base.listen_port = args.port
    if getattr(args, "fallback_host", None):
        base.fallback_host = args.fallback_host
    if getattr(args, "insecure_upstream", False):
        base.insecure_upstream = True
    if getattr(args, "log_level", None):
        base.log_level = args.log_level
    return base


def port_open(host: str, port: int, timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def wait_port(host: str, port: int, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if port_open(host, port, 0.5):
            return True
        time.sleep(0.25)
    return False


def probe(host: str, port: int, timeout: float = 12.0) -> tuple[bool, str]:
    """TLS до настоящего сервера сквозь туннель. Проверяет и сеть, и сертификат."""
    ctx = ssl.create_default_context()
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout) as raw:
            with ctx.wrap_socket(raw, server_hostname=host) as tls:
                cert = tls.getpeercert()
                issuer = dict(x[0] for x in cert.get("issuer", ())).get("organizationName", "?")
                tls.sendall(
                    f"HEAD / HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode()
                )
                data = tls.recv(512)
        status = data.split(b"\r\n", 1)[0].decode("latin-1", "replace")
        return True, f"{status or 'нет ответа'} | cert: {issuer}"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def resolve(host: str) -> str | None:
    try:
        return socket.gethostbyname(host)
    except OSError:
        return None


def _node_name() -> str:
    from . import nodes as nodecfg

    return nodecfg.current_node_name() or "из NekoBox (по умолчанию)"


def exit_info(port: int, timeout: float = 12.0) -> dict:
    """Куда фактически выходит туннель: страна и город по ipinfo.io."""
    ctx = ssl.create_default_context()
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout) as raw:
            with ctx.wrap_socket(raw, server_hostname="ipinfo.io") as tls:
                tls.sendall(
                    b"GET /json HTTP/1.1\r\nHost: ipinfo.io\r\n"
                    b"User-Agent: codex-ru\r\nConnection: close\r\n\r\n"
                )
                buf = b""
                while len(buf) < 8192:
                    chunk = tls.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
        body = buf.split(b"\r\n\r\n", 1)[-1]
        data = json.loads(body.decode("utf-8", "replace"))
        return {
            "ip": data.get("ip", "?"),
            "country": data.get("country", "?"),
            "city": data.get("city", "?"),
            "org": data.get("org", "?"),
        }
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"}


# ---------------------------------------------------------------- commands


def _ensure_node() -> bool:
    """Первый запуск: сам выбирает зарубежный сервер.

    Возвращает False, только если xray недоступен вообще — тогда туннель
    поднимать бессмысленно.
    """
    from . import nodes as nodecfg

    if nodecfg.current_node_name():
        return True
    try:
        from .upstream import _ensure_xray

        _ensure_xray()
    except Exception as exc:  # noqa: BLE001
        print(f"[!] xray.exe не найден: {exc}")
        return False
    print("[*] выбираю зарубежный сервер (с российских адресов OpenAI не работает)...")
    try:
        node = nodecfg.pick_auto(nodecfg.load_nodes())
    except nodecfg.NodeError as exc:
        print(f"[!] сам выбрать не смог: {exc}")
        print("    после установки: python codex_ru_patcher.py node --auto")
        return True
    nodecfg.save_node(node)
    print(f"[+] сервер: {node.label}")
    return True


def cmd_install(args: argparse.Namespace) -> int:
    if win.is_windows() and not win.is_admin():
        print("! нужен запуск от администратора: правка hosts требует прав")
        print("  запусти install.bat или открой терминал от имени администратора")
        return 2

    settings = apply_overrides(Settings.load(), args)
    settings.save()

    try:
        hosts.patch(settings.hosts)
    except PermissionError:
        print("! hosts защищен от записи. сними атрибут read-only или запусти от админа")
        return 2
    print(f"[+] hosts: {len(settings.hosts)} хостов -> 127.0.0.1")

    if args.official:
        path = codexcfg.write_official(getattr(args, "model", None))
        print(f"[+] config.toml переведен на официальные эндпоинты: {path}")
    else:
        provider = codexcfg.current_provider()
        if provider and provider != "openai":
            print(f"[!] в config.toml стоит сторонний провайдер '{provider}'")
            print("    тогда Codex ходит мимо туннеля. вернуть официальные эндпоинты:")
            print("    python codex_ru_patcher.py install --official")

    if not args.no_autostart:
        try:
            win.create_task()
            print(f"[+] автозапуск при входе: задача {win.TASK_NAME}")
        except Exception as exc:
            print(f"[!] автозапуск не создан: {exc}")

    if settings.upstream.lower().startswith("xray"):
        if not _ensure_node():
            print("[!] без xray.exe туннель не поднимется.")
            print("    поставь Happ/NekoBox/v2rayN или положи xray.exe рядом со скриптом")
            return 1

    win.stop()
    time.sleep(0.6)
    if port_open("127.0.0.1", settings.listen_port):
        print(f"[!] порт {settings.listen_port} все еще занят: старый туннель не остановился")
        print("    перезагрузись и запусти install.bat заново")
        return 1

    if not args.no_autostart:
        win.run_task()
    if not wait_port("127.0.0.1", settings.listen_port, 12):
        pid = win.start_detached()
        print(f"[+] туннель запущен, pid {pid}")
    if not wait_port("127.0.0.1", settings.listen_port, 12):
        print("[!] порт не открылся, смотри лог:")
        print(f"    {config.log_path()}")
        return 1

    print(f"[+] слушает 127.0.0.1:{settings.listen_port}, апстрим: {settings.upstream}")

    ok, detail = probe("api.openai.com", settings.listen_port)
    if ok:
        print(f"[+] сквозная проверка: {detail}")
    else:
        print(f"[!] сквозная проверка не прошла: {detail}")
        print("    апстрим не пропускает. проверь --upstream (ssh/socks5/wss)")

    print()
    print("дальше:")
    print("  аккаунт ChatGPT : codex login")
    print("  API-ключ        : setx OPENAI_API_KEY \"sk-...\"  (потом новый терминал)")
    print("  проверка        : python codex_ru_patcher.py doctor")
    print("  сменить сервер  : python codex_ru_patcher.py node --auto")
    print()
    print("desktop-приложение подхватит hosts автоматически, отдельная настройка не нужна.")
    return 0


def cmd_uninstall(args: argparse.Namespace) -> int:
    if win.is_windows() and not win.is_admin():
        print("! нужен запуск от администратора: hosts защищен")
        return 2

    win.stop()
    win.delete_task()
    if hosts.unpatch():
        print("[+] hosts восстановлен")
    else:
        print("[=] в hosts нечего было убирать")

    if not args.keep_config and codexcfg.restore_config():
        print("[+] config.toml восстановлен из бэкапа")

    print("[+] готово, патч снят")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    settings = apply_overrides(Settings.load(), args)
    setup_logging(settings.log_level, to_file=True)

    from .relay import Relay

    relay = Relay(settings)
    config.pid_path().write_text(str(os.getpid()), "utf-8")
    try:
        asyncio.run(relay.run_forever())
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        LOG.error("туннель упал: %s", exc)
        return 1
    finally:
        if win.read_pid() == os.getpid():
            config.pid_path().unlink(missing_ok=True)
    return 0


def cmd_start(args: argparse.Namespace) -> int:
    pid = win.running_pid()
    if pid:
        print(f"[=] уже работает, pid {pid}")
        return 0

    settings = Settings.load()
    if port_open("127.0.0.1", settings.listen_port):
        print(f"[=] порт {settings.listen_port} уже занят, туннель, похоже, работает")
        return 0

    if settings.upstream.lower().startswith("xray") and not (config.app_dir() / "vless.json").exists():
        if not _ensure_node():
            print("[!] нет конфига xray и нет xray.exe. Выбери сервер:")
            print("    python codex_ru_patcher.py node --auto")
            return 1

    win.run_task()
    if not wait_port("127.0.0.1", settings.listen_port, 12):
        pid = win.start_detached()
        if not wait_port("127.0.0.1", settings.listen_port, 12):
            print("[!] не поднялся, смотри лог: " + str(config.log_path()))
            return 1
    print(f"[+] запущен, pid {win.running_pid()}")
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    if not win.running_pid():
        win.stop()
        print("[=] не был запущен")
        return 0
    if win.stop():
        print("[+] остановлен")
        return 0
    print("[!] не смог остановить: нужны права администратора")
    return 1


def cmd_off(args: argparse.Namespace) -> int:
    """Выключает патчер: гасит туннель, убирает hosts и автозапуск."""
    if win.is_windows() and not win.is_admin():
        print("! нужен запуск от администратора: правка hosts требует прав")
        return 2
    win.stop()
    win.delete_task()
    if hosts.unpatch():
        print("[+] hosts восстановлен")
    else:
        print("[=] hosts уже чистый")
    print("[+] патчер выключен")
    return 0


def cmd_restart(args: argparse.Namespace) -> int:
    if win.running_pid() and not win.stop():
        print("[!] не смог остановить: нужны права администратора")
        return 1
    time.sleep(0.5)
    return cmd_start(args)


def cmd_status(args: argparse.Namespace) -> int:
    settings = Settings.load()
    auth = codexcfg.auth_state()
    pid = win.running_pid()

    print("codex-ru")
    print(f"  апстрим      : {settings.upstream}")
    print(f"  слушает      : {settings.listen_host}:{settings.listen_port}")
    print(f"  hosts пропатч: {'да' if hosts.is_patched() else 'нет'}")
    print(f"  туннель      : {'pid ' + str(pid) if pid else 'остановлен'}")
    print(f"  автозапуск   : {'задача ' + win.TASK_NAME if win.task_exists() else 'нет'}")
    print(f"  порт открыт  : {'да' if port_open('127.0.0.1', settings.listen_port) else 'нет'}")
    if port_open("127.0.0.1", settings.listen_port):
        info = exit_info(settings.listen_port)
        if "error" in info:
            print(f"  выход        : ? ({info['error'][:60]})")
        else:
            print(f"  выход        : {info['country']} / {info['city']} ({info['ip']})")
    print(f"  сервер       : {_node_name()}")
    mode = auth["mode"]
    label = {
        "chatgpt": "аккаунт ChatGPT",
        "apikey": f"API-ключ (…{auth.get('key_tail', '????')})",
        "none": "нет авторизации",
    }.get(mode, mode)
    print(f"  codex auth   : {label}")
    print(f"  лог          : {config.log_path()}")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    settings = Settings.load()
    ok = True

    print("== hosts ==")
    for host in settings.hosts:
        ip = resolve(host)
        good = ip == "127.0.0.1"
        ok = ok and good
        print(f"  {'OK  ' if good else 'FAIL'} {host} -> {ip}")

    print("== локальный порт ==")
    listening = port_open("127.0.0.1", settings.listen_port)
    ok = ok and listening
    print(f"  {'OK  ' if listening else 'FAIL'} 127.0.0.1:{settings.listen_port}")

    print("== сквозной TLS ==")
    for host in settings.hosts:
        if host == "ab.chatgpt.com":
            continue
        good, detail = probe(host, settings.listen_port)
        ok = ok and good
        print(f"  {'OK  ' if good else 'FAIL'} {host}: {detail}")

    if listening:
        print("== выход в интернет ==")
        info = exit_info(settings.listen_port)
        if "error" in info:
            ok = False
            print(f"  FAIL {info['error']}")
        else:
            blocked = info["country"] in {"RU", "BY", "IR", "KP"}
            ok = ok and not blocked
            print(
                f"  {'FAIL' if blocked else 'OK  '} {info['country']} / {info['city']} "
                f"({info['ip']}, {info['org']})"
            )
            if blocked:
                print("       OpenAI не работает из этой страны. выбери другой сервер:")
                print('       python codex_ru_patcher.py node --auto')

    print("== codex ==")
    auth = codexcfg.auth_state()
    print(f"  режим  : {auth['mode']} ({auth.get('source')})")
    print(f"  config : {codexcfg.config_path()}")
    print(f"  provider: {codexcfg.current_provider() or 'openai (по умолчанию)'}")

    if not listening:
        print()
        print("порт закрыт — туннель не запущен. подними: python codex_ru_patcher.py start")

    print()
    print("ИТОГ: " + ("все проверки прошли" if ok else "есть ошибки, см. выше"))
    return 0 if ok else 1


def cmd_hosts(args: argparse.Namespace) -> int:
    if args.action == "on":
        if win.is_windows() and not win.is_admin():
            print("! нужен администратор")
            return 2
        hosts.patch(Settings.load().hosts)
        print("[+] hosts пропатчен")
    else:
        if win.is_windows() and not win.is_admin():
            print("! нужен администратор")
            return 2
        print("[+] hosts восстановлен" if hosts.unpatch() else "[=] нечего убирать")
    return 0


def cmd_node(args: argparse.Namespace) -> int:
    from . import nodes as nodecfg

    try:
        nodes = nodecfg.load_nodes(getattr(args, "url", None))
    except nodecfg.NodeError as exc:
        print(f"! {exc}")
        return 1

    current = nodecfg.current_node_name()

    if args.list or (not args.name and not args.auto):
        print(f"серверов в подписке: {len(nodes)}\n")
        for i, node in enumerate(nodes, 1):
            mark = "*" if node.name.strip() == current else " "
            warn = "" if node.usable else "  <- OpenAI не работает"
            print(f"{mark}{i:2}. {node.label}{warn}")
        print()
        print(f"сейчас: {current or 'не выбран (стоит узел из NekoBox)'}")
        print('переключить: node "Швейцария 2"   или   node --auto')
        return 0

    if args.auto:
        print("проверяю узлы по очереди, это займет до минуты...")
        try:
            node = nodecfg.pick_auto(nodes)
        except nodecfg.NodeError as exc:
            print(f"! {exc}")
            return 1
    else:
        node = _match_node(nodes, args.name)
        if node is None:
            print(f"! нет узла с именем «{args.name}». список: node --list")
            return 1

    if not node.usable:
        print(f"[!] {node.label}: страна {node.country} — OpenAI ее блокирует")
        print("    выбери другой узел: node --list")

    path = nodecfg.save_node(node)
    print(f"[+] узел: {node.label}")
    print(f"[+] конфиг: {path}")

    settings = Settings.load()
    if win.running_pid():
        win.stop()
        time.sleep(0.6)
    win.run_task()
    if not wait_port("127.0.0.1", settings.listen_port, 12):
        win.start_detached()
        if not wait_port("127.0.0.1", settings.listen_port, 12):
            print("[!] туннель не поднялся, смотри лог: " + str(config.log_path()))
            return 1

    info = exit_info(settings.listen_port)
    if "error" in info:
        print(f"[!] проверка выхода не прошла: {info['error']}")
        return 1
    print(f"[+] выход: {info['country']} / {info['city']} ({info['ip']}, {info['org']})")
    if info["country"] in nodecfg.BLOCKED_COUNTRIES:
        print("[!] это заблокированная страна, Codex не заработает. выбери другой узел")
        return 1

    ok, detail = probe("chatgpt.com", settings.listen_port)
    print(f"[{'+' if ok else '!'}] chatgpt.com: {detail}")
    if ok:
        print()
        print("Готово, теперь запускайте codex и он будет работать.")
        return 0
    return 1


def _match_node(nodes, query: str):
    query = (query or "").strip().lower()
    if not query:
        return None
    if query.isdigit():
        i = int(query) - 1
        return nodes[i] if 0 <= i < len(nodes) else None
    exact = [n for n in nodes if n.name.strip().lower() == query]
    if exact:
        return exact[0]
    partial = [n for n in nodes if query in n.name.lower()]
    return partial[0] if partial else None


def cmd_gateway(args: argparse.Namespace) -> int:
    if args.restore:
        print("[+] config.toml восстановлен" if codexcfg.restore_config() else "[=] бэкапа нет")
        return 0

    backup = codexcfg.backup_config()
    if backup:
        print(f"[+] бэкап: {backup}")
    path = codexcfg.write_gateway(
        base_url=args.base_url,
        model=args.model,
        name=args.name,
        env_key=args.env_key,
        wire_api=args.wire_api,
    )
    print(f"[+] записан: {path}")
    print(f"    base_url = {args.base_url}")
    print(f"    model    = {args.model}")
    print(f"    env_key  = {args.env_key}")
    print()
    print(f"дальше: задай {args.env_key} и запусти codex")
    return 0


# ---------------------------------------------------------------- parser


def add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--upstream",
        help="direct | socks5://user:pass@host:port | http://... | https://... | "
        "ssh://user@host:22 | wss://worker.dev/tunnel | xray:auto | xray:C:\\path\\cfg.json",
    )
    parser.add_argument("--port", type=int, help="локальный порт (по умолчанию 443)")
    parser.add_argument("--fallback-host", help="хост, если SNI не разобрался")
    parser.add_argument("--insecure-upstream", action="store_true", help="не проверять сертификат прокси")
    parser.add_argument("--log-level", help="debug | info | warning")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="codex-ru",
        description="Codex CLI и desktop без VPN: прозрачный SNI-туннель через ваш апстрим.",
    )
    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("install", help="прописать hosts, автозапуск и поднять туннель")
    add_common(p)
    p.add_argument("--no-autostart", action="store_true")
    p.add_argument("--official", action="store_true", help="вернуть config.toml на официальные эндпоинты")
    p.add_argument("--model", default=None, help="модель для config.toml (с --official)")

    p = sub.add_parser("uninstall", help="снять патч полностью")
    p.add_argument("--keep-config", action="store_true")

    p = sub.add_parser("run", help="запустить туннель на переднем плане")
    add_common(p)

    for name, help_text in (
        ("start", "запустить в фоне"),
        ("stop", "остановить"),
        ("off", "выключить патчер: туннель, hosts и автозапуск"),
        ("restart", "перезапустить"),
        ("status", "показать состояние"),
        ("doctor", "сквозная диагностика"),
    ):
        sub.add_parser(name, help=help_text)

    p = sub.add_parser("hosts", help="только правка hosts")
    p.add_argument("action", choices=["on", "off"])

    p = sub.add_parser("node", help="выбрать сервер (страну) для туннеля")
    p.add_argument("name", nargs="?", help="имя или номер узла; без него — список")
    p.add_argument("--list", action="store_true", help="показать серверы из подписки")
    p.add_argument("--auto", action="store_true", help="сам найти рабочий зарубежный узел")
    p.add_argument("--url", help="ссылка на подписку (по умолчанию ищется в логах Happ)")

    p = sub.add_parser("gateway", help="настроить сторонний OpenAI-совместимый шлюз")
    p.add_argument("--base-url", required=False)
    p.add_argument("--model", default="gpt-5-codex")
    p.add_argument("--name", default="gateway")
    p.add_argument("--env-key", default="OPENAI_API_KEY")
    p.add_argument("--wire-api", choices=["chat", "responses"], default="responses")
    p.add_argument("--restore", action="store_true")

    return parser


def legacy_gateway_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="codex-ru gateway")
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--model", default="gpt-5-codex")
    parser.add_argument("--provider", dest="name", default="gateway")
    parser.add_argument("--name", dest="name")
    parser.add_argument("--env-key", default="OPENAI_API_KEY")
    parser.add_argument("--wire-api", choices=["chat", "responses"], default="responses")
    parser.add_argument("--restore", action="store_true")
    return parser


COMMANDS = {
    "install": cmd_install,
    "uninstall": cmd_uninstall,
    "run": cmd_run,
    "start": cmd_start,
    "stop": cmd_stop,
    "off": cmd_off,
    "restart": cmd_restart,
    "status": cmd_status,
    "doctor": cmd_doctor,
    "hosts": cmd_hosts,
    "node": cmd_node,
    "gateway": cmd_gateway,
}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)

    if argv and argv[0].split("=", 1)[0] in LEGACY_FLAGS:
        return cmd_gateway(legacy_gateway_parser().parse_args(argv))

    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0

    if args.command == "gateway" and not args.restore and not args.base_url:
        parser.error("gateway: нужен --base-url")

    return COMMANDS[args.command](args)
