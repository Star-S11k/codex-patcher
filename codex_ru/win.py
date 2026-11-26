from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import time
from pathlib import Path

from .config import app_dir, pid_path

TASK_NAME = "CodexRuRelay"
VBS_NAME = "relay.vbs"


def is_windows() -> bool:
    return os.name == "nt"


def is_admin() -> bool:
    if not is_windows():
        return os.geteuid() == 0  # type: ignore[attr-defined]
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
    except Exception:
        return False


def pythonw() -> Path:
    exe = Path(sys.executable)
    candidate = exe.with_name("pythonw.exe")
    return candidate if candidate.exists() else exe


def script_path() -> Path:
    return Path(__file__).resolve().parent.parent / "codex_ru_patcher.py"


def vbs_path() -> Path:
    return app_dir() / VBS_NAME


def write_launcher() -> Path:
    """VBS-обертка: запускает pythonw без окна консоли и без проблем с кавычками в schtasks."""
    vbs = vbs_path()
    body = (
        'Set sh = CreateObject("WScript.Shell")\r\n'
        f'sh.Run """{pythonw()}"" ""{script_path()}"" run", 0, False\r\n'
    )
    vbs.write_text(body, "utf-8")
    return vbs


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, errors="replace")


def create_task() -> None:
    vbs = write_launcher()
    cmd = [
        "schtasks",
        "/Create",
        "/TN",
        TASK_NAME,
        "/TR",
        str(vbs),
        "/SC",
        "ONLOGON",
        "/RL",
        "LIMITED",
        "/F",
    ]
    result = _run(cmd)
    if result.returncode != 0:
        raise RuntimeError((result.stdout or result.stderr).strip())


def run_task() -> bool:
    result = _run(["schtasks", "/Run", "/TN", TASK_NAME])
    return result.returncode == 0


def delete_task() -> None:
    _run(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"])


def task_exists() -> bool:
    result = _run(["schtasks", "/Query", "/TN", TASK_NAME])
    return result.returncode == 0


def start_detached() -> int:
    exe = pythonw()
    flags = 0
    if is_windows():
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    proc = subprocess.Popen(
        [str(exe), str(script_path()), "run"],
        creationflags=flags,
        close_fds=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
    )
    pid_path().write_text(str(proc.pid), "utf-8")
    return proc.pid


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if not is_windows():
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    result = _run(["tasklist", "/FI", f"PID eq {pid}", "/NH"])
    return str(pid) in result.stdout


def read_pid() -> int:
    path = pid_path()
    if not path.exists():
        return 0
    try:
        return int(path.read_text("utf-8").strip() or "0")
    except ValueError:
        return 0


def xray_pid_path() -> Path:
    from .config import app_dir

    return app_dir() / "xray.pid"


def kill_xray() -> None:
    """Гасит xray, который поднимал туннель (в т.ч. осиротевший)."""
    pid = 0
    path = xray_pid_path()
    if path.exists():
        try:
            pid = int(path.read_text("utf-8").strip() or "0")
        except ValueError:
            pid = 0
    if pid and pid_alive(pid):
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
    path.unlink(missing_ok=True)

    if not is_windows():
        return
    from .config import app_dir

    exe = str(app_dir() / "xray.exe").replace("'", "''")
    script = (
        "Get-CimInstance Win32_Process -Filter \"Name='xray.exe'\" | "
        f"Where-Object {{ $_.ExecutablePath -eq '{exe}' }} | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
    )


def running_pid() -> int:
    pid = read_pid()
    return pid if pid_alive(pid) else 0


def _kill_pid(pid: int) -> None:
    if is_windows():
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
    else:
        try:
            os.kill(pid, 15)
        except OSError:
            pass


def port_owner(port: int) -> int:
    """pid процесса, слушающего loopback:port (0, если никого)."""
    if not is_windows():
        return 0
    result = subprocess.run(
        ["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, errors="replace"
    )
    wanted = {f"127.0.0.1:{port}", f"[::1]:{port}"}
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[3] == "LISTENING" and parts[1] in wanted:
            try:
                return int(parts[4])
            except ValueError:
                continue
    return 0


def _looks_like_python(pid: int) -> bool:
    out = _run(["tasklist", "/FI", f"PID eq {pid}", "/NH"]).stdout.lower()
    return "python" in out


def _kill_pid_elevated(pid: int) -> None:
    if not is_windows():
        return
    subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-Command",
            f"Start-Process -Verb RunAs -Wait -FilePath taskkill.exe "
            f"-ArgumentList '/F','/PID','{pid}'",
        ],
        capture_output=True,
    )


def stop() -> bool:
    pid = running_pid()
    if not pid:
        from .config import Settings

        candidate = port_owner(Settings.load().listen_port)
        if candidate and _looks_like_python(candidate):
            pid = candidate

    if not pid:
        pid_path().unlink(missing_ok=True)
        kill_xray()
        return False

    _kill_pid(pid)
    for _ in range(20):
        if not pid_alive(pid):
            break
        time.sleep(0.1)

    if pid_alive(pid):
        _kill_pid_elevated(pid)
        for _ in range(60):
            if not pid_alive(pid):
                break
            time.sleep(0.1)

    if pid_alive(pid):
        return False

    pid_path().unlink(missing_ok=True)
    kill_xray()
    return True
