from __future__ import annotations

import os
import subprocess
from pathlib import Path

MARK_BEGIN = "# >>> codex-ru begin >>>"
MARK_END = "# <<< codex-ru end <<<"


def hosts_path() -> Path:
    if os.name == "nt":
        root = os.environ.get("SystemRoot", r"C:\Windows")
        return Path(root) / "System32" / "drivers" / "etc" / "hosts"
    return Path("/etc/hosts")


def _read(path: Path) -> str:
    return path.read_text("utf-8", errors="surrogateescape")


def _write(path: Path, text: str) -> None:
    path.write_text(text, "utf-8", errors="surrogateescape", newline="")


def _strip_block(text: str) -> str:
    out: list[str] = []
    inside = False
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped == MARK_BEGIN:
            inside = True
            continue
        if stripped == MARK_END:
            inside = False
            continue
        if not inside:
            out.append(line)
    return "".join(out)


def is_patched() -> bool:
    path = hosts_path()
    if not path.exists():
        return False
    return MARK_BEGIN in _read(path)


def patch(hosts: list[str]) -> None:
    path = hosts_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        backup = path.with_name("hosts.codex-ru.bak")
        if not backup.exists():
            _write(backup, _read(path))
        text = _read(path)
    else:
        text = ""

    text = _strip_block(text).rstrip("\r\n") + "\n\n"
    nl = "\r\n" if os.name == "nt" else "\n"
    block = [MARK_BEGIN]
    for host in hosts:
        block.append(f"127.0.0.1 {host}")
        block.append(f"::1 {host}")
    block.append(MARK_END)
    text += nl.join(block) + nl
    _write(path, text)
    flush_dns()


def unpatch() -> bool:
    path = hosts_path()
    if not path.exists():
        return False
    text = _read(path)
    if MARK_BEGIN not in text:
        return False
    _write(path, _strip_block(text))
    flush_dns()
    return True


def flush_dns() -> None:
    if os.name != "nt":
        return
    try:
        subprocess.run(
            ["ipconfig", "/flushdns"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        pass
