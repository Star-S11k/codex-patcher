from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

APP_NAME = "codex-ru"

# Хосты, которые Codex дергает при логине и работе.
# api.openai.com      — режим API-ключа
# chatgpt.com         — backend-api/codex (режим аккаунта ChatGPT)
# auth.openai.com     — OAuth-логин
# ab.chatgpt.com      — служебный бекенд, дергается десктопом
DEFAULT_HOSTS = [
    "api.openai.com",
    "chatgpt.com",
    "auth.openai.com",
    "ab.chatgpt.com",
]


def app_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_STATE_HOME")
    root = Path(base) if base else Path.home() / ".local" / "state"
    path = root / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def settings_path() -> Path:
    return app_dir() / "settings.json"


def pid_path() -> Path:
    return app_dir() / "relay.pid"


def log_path() -> Path:
    return app_dir() / "relay.log"


@dataclass
class Settings:
    upstream: str = "direct"
    listen_host: str = "127.0.0.1"
    listen_port: int = 443
    fallback_host: str = "api.openai.com"
    hosts: list[str] = field(default_factory=lambda: list(DEFAULT_HOSTS))
    connect_timeout: float = 15.0
    insecure_upstream: bool = False
    log_level: str = "info"

    @classmethod
    def load(cls) -> "Settings":
        path = settings_path()
        if not path.exists():
            return cls()
        try:
            raw = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            return cls()
        if not isinstance(raw, dict):
            return cls()
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in raw.items() if k in known})

    def save(self) -> None:
        settings_path().write_text(
            json.dumps(asdict(self), indent=2, ensure_ascii=False),
            "utf-8",
        )
