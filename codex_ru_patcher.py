#!/usr/bin/env python3
# codex_ru_patcher.py
# Python 3.10+, Windows 10/11
# Codex CLI и desktop без VPN: локальный SNI-туннель + hosts.
#
#   python codex_ru_patcher.py install --upstream ssh://root@1.2.3.4
#   python codex_ru_patcher.py doctor
#   python codex_ru_patcher.py uninstall

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from codex_ru.cli import main

if __name__ == "__main__":
    sys.exit(main())
