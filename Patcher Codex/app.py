"""Codex Patcher — окно, которое включает туннель одним нажатием.

Запускается как GUI. С флагом --cli работает как обычный codex_ru_patcher.py:
это нужно, чтобы exe мог поднять сам себя с правами администратора и чтобы
задача автозапуска тоже указывала на exe.
"""

from __future__ import annotations

import ctypes
import math
import os
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

import tkinter as tk
import tkinter.font as tkfont

from PIL import Image, ImageDraw, ImageTk

FROZEN = bool(getattr(sys, "frozen", False))


def _project_dir() -> Path:
    if FROZEN:
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


if not FROZEN:
    sys.path.insert(0, str(_project_dir()))

from codex_ru import hosts, win
from codex_ru.cli import port_open
from codex_ru.config import Settings, app_dir

# ------------------------------------------------------------------ backend


def _patch_frozen() -> None:
    """В onefile-сборке backend должен запускать сам exe, а не pythonw."""
    if not FROZEN:
        return
    exe = Path(sys.executable).resolve()

    def script_path() -> Path:
        return exe

    def write_launcher() -> Path:
        vbs = win.vbs_path()
        body = (
            'Set sh = CreateObject("WScript.Shell")\r\n'
            f'sh.Run """{exe}"" ""--cli"" ""run""", 0, False\r\n'
        )
        vbs.write_text(body, "utf-8")
        return vbs

    def start_detached() -> int:
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        proc = subprocess.Popen(
            [str(exe), "--cli", "run"],
            creationflags=flags,
            close_fds=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
        )
        win.pid_path().write_text(str(proc.pid), "utf-8")
        return proc.pid

    win.script_path = script_path
    win.pythonw = lambda: exe
    win.write_launcher = write_launcher
    win.start_detached = start_detached


def _self_cmd() -> list[str]:
    if FROZEN:
        return [str(Path(sys.executable).resolve())]
    return [sys.executable, str(Path(__file__).resolve())]


def _cli_log() -> Path:
    return app_dir() / "gui.log"


def run_cli(argv: list[str]) -> int:
    """Выполняет команду патчера, весь вывод пишет в gui.log."""
    log = _cli_log()
    with open(log, "a", encoding="utf-8") as stream:
        stream.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} {' '.join(argv)}\n")
        stream.flush()
        old_out, old_err = sys.stdout, sys.stderr
        sys.stdout = stream
        sys.stderr = stream
        try:
            from codex_ru import cli

            code = cli.main(argv)
        except SystemExit as exc:
            code = int(exc.code or 0)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            code = 1
        finally:
            sys.stdout, sys.stderr = old_out, old_err
        stream.flush()
    return int(code or 0)


# ------------------------------------------------------------- elevation

_SEE_MASK_NOCLOSEPROCESS = 0x00000040
_ERROR_CANCELLED = 1223


class _SHELLEXECUTEINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_ulong),
        ("fMask", ctypes.c_size_t),
        ("hwnd", ctypes.c_void_p),
        ("lpVerb", ctypes.c_wchar_p),
        ("lpFile", ctypes.c_wchar_p),
        ("lpParameters", ctypes.c_wchar_p),
        ("lpDirectory", ctypes.c_wchar_p),
        ("nShow", ctypes.c_int),
        ("hInstApp", ctypes.c_void_p),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", ctypes.c_wchar_p),
        ("hkeyClass", ctypes.c_void_p),
        ("dwHotKey", ctypes.c_ulong),
        ("hIcon", ctypes.c_void_p),
        ("hProcess", ctypes.c_void_p),
    ]


def _run_elevated(args: list[str], timeout: float = 240.0) -> int:
    """Запускает себя же с UAC и ждет завершения. 1223 = пользователь отменил."""
    cmd = _self_cmd()
    params = subprocess.list2cmdline(cmd[1:] + ["--cli"] + args)
    sei = _SHELLEXECUTEINFO()
    sei.cbSize = ctypes.sizeof(sei)
    sei.fMask = _SEE_MASK_NOCLOSEPROCESS
    sei.lpVerb = "runas"
    sei.lpFile = cmd[0]
    sei.lpParameters = params
    sei.lpDirectory = str(Path(cmd[0]).parent)
    sei.nShow = 0

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_SHELLEXECUTEINFO)]
    shell32.ShellExecuteExW.restype = ctypes.c_bool

    if not shell32.ShellExecuteExW(ctypes.byref(sei)):
        err = ctypes.get_last_error()
        if err == _ERROR_CANCELLED:
            return _ERROR_CANCELLED
        raise OSError(err, ctypes.FormatError(err))

    handle = sei.hProcess
    if not handle:
        return 0
    try:
        kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        kernel32.WaitForSingleObject.restype = ctypes.c_ulong
        kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        kernel32.GetExitCodeProcess.restype = ctypes.c_bool

        wait_ms = int(timeout * 1000)
        if kernel32.WaitForSingleObject(handle, wait_ms) != 0:
            return -1
        code = ctypes.c_ulong(0)
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return -1
        return int(code.value)
    finally:
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle(handle)


def _run_local(args: list[str], timeout: float = 240.0) -> int:
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    proc = subprocess.run(
        _self_cmd() + ["--cli"] + args,
        creationflags=flags,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=timeout,
    )
    return int(proc.returncode)


def _log_tail(lines: int = 2) -> str:
    try:
        text = _cli_log().read_text("utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    tail = [row.strip() for row in text if row.strip()]
    return " / ".join(tail[-lines:])


# ------------------------------------------------------------------- look

BG = "#1e1e1e"
CARD = "#24345c"
PILL = "#2a3a63"
BUTTON = "#2e4070"
BUTTON_HOVER = "#374d84"
BUTTON_OFF = "#28375c"
DANGER = "#7e2123"
DANGER_HOVER = "#96302f"
TEXT = "#ffffff"
SUB = "#b9b9b9"
MUTED = "#b6c3dd"
RED = "#ff2b2b"
GREEN = "#2be06b"
AMBER = "#e0b45c"
AMBER_DIM = "#a8843f"


def _blend(first: str, second: str, t: float) -> str:
    a = tuple(int(first[i : i + 2], 16) for i in (1, 3, 5))
    b = tuple(int(second[i : i + 2], 16) for i in (1, 3, 5))
    return "#%02x%02x%02x" % tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def _rgb(color: str) -> tuple[int, int, int]:
    return tuple(int(color[i : i + 2], 16) for i in (1, 3, 5))


def _rounded(x1: float, y1: float, x2: float, y2: float, radius: float, steps: int = 8):
    points: list[float] = []
    corners = (
        (x2 - radius, y1 + radius, -90),
        (x2 - radius, y2 - radius, 0),
        (x1 + radius, y2 - radius, 90),
        (x1 + radius, y1 + radius, 180),
    )
    for cx, cy, start in corners:
        for i in range(steps + 1):
            angle = math.radians(start + 90 * i / steps)
            points.extend((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
    return points


class App:
    WIDTH = 560
    HEIGHT = 600
    CARD = (26, 26, 534, 574)
    CARD_R = 12
    PILL_R = 10
    BTN = (70, 488, 490, 552)
    BTN_R = 24
    PILL_Y = 68
    DOT_R = 7

    def __init__(self) -> None:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:  # noqa: BLE001
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:  # noqa: BLE001
                pass
        try:
            self.scale = ctypes.windll.user32.GetDpiForSystem() / 96.0
        except Exception:  # noqa: BLE001
            self.scale = 1.0

        self.root = tk.Tk()
        self.root.title("Codex Patcher")
        self.root.configure(bg=BG)
        self.root.overrideredirect(True)
        self.root.resizable(False, False)

        width = self.s(self.WIDTH)
        height = self.s(self.HEIGHT)
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        self.root.geometry(f"{width}x{height}+{(screen_w - width) // 2}+{(screen_h - height) // 2}")
        self.root.attributes("-alpha", 0.0)

        self.canvas = tk.Canvas(
            self.root, width=width, height=height, bg=BG, highlightthickness=0, bd=0
        )
        self.canvas.pack(fill="both", expand=True)

        families = set(tkfont.families())
        if "Segoe UI Semilight" in families:
            self.f_title = "Segoe UI Semilight"
        elif "Segoe UI Light" in families:
            self.f_title = "Segoe UI Light"
        else:
            self.f_title = "Segoe UI" if "Segoe UI" in families else "TkDefaultFont"
        self.f_semi = "Segoe UI Semibold" if "Segoe UI Semibold" in families else "Segoe UI"
        self.f_body = "Segoe UI" if "Segoe UI" in families else "TkDefaultFont"

        # плашка статуса: «Статус:» и точка сразу после текста
        label = tkfont.Font(family=self.f_semi, size=-self.s(19))
        label_w = label.measure("Статус:") / self.scale
        self._dot_x = 60 + label_w + 16 + self.DOT_R
        self._pill = (44, 44, self._dot_x + self.DOT_R + 24, 92)
        self._btn_size = (self.BTN[2] - self.BTN[0], self.BTN[3] - self.BTN[1])
        self._btn_cache: dict[str, Image.Image] = {}
        self._btn_color = ""
        self._btn_current: ImageTk.PhotoImage | None = None
        self._pill_current: ImageTk.PhotoImage | None = None

        try:
            self.initial_on = hosts.is_patched() and port_open(
                "127.0.0.1", Settings.load().listen_port, 0.3
            )
        except Exception:  # noqa: BLE001
            self.initial_on = False

        self.enabled = self.initial_on
        self.btn_enabled = True
        self.busy = False
        self.row_ready = False
        self.hwnd = 0
        self._drag_origin: tuple[int, int] | None = None
        self._pulse_phase = False
        self._status_color = GREEN if self.initial_on else SUB
        self._dot_color = GREEN if self.initial_on else RED

        self._build()
        self._bind()
        self.root.deiconify()
        self.root.update_idletasks()
        self._taskbar()
        self._fade_window(0.0)

        self.root.after(350, lambda: self._fade_in(900, self._intro_items(), rise=10))
        self.root.after(3650, self._show_row)

    # ------------------------------------------------------------- helpers

    def s(self, value: float) -> int:
        return int(round(value * self.scale))

    def _points(self, box, radius: float):
        x1, y1, x2, y2 = box
        return _rounded(self.s(x1), self.s(y1), self.s(x2), self.s(y2), self.s(radius))

    def _make_round(self, width: float, height: float, radius: float, color: str) -> Image.Image:
        """Ровный прямоугольник со скруглением: рисуем крупно и уменьшаем."""
        k = 4
        w, h = max(1, self.s(width)), max(1, self.s(height))
        img = Image.new("RGBA", (w * k, h * k), (0, 0, 0, 0))
        ImageDraw.Draw(img).rounded_rectangle(
            [0, 0, w * k - 1, h * k - 1], radius=self.s(radius) * k, fill=_rgb(color) + (255,)
        )
        return img.resize((w, h), Image.LANCZOS)

    def _make_bg(self) -> ImageTk.PhotoImage:
        k = 4
        w, h = self.s(self.WIDTH), self.s(self.HEIGHT)
        img = Image.new("RGB", (w * k, h * k), _rgb(BG))
        x1, y1, x2, y2 = (self.s(v) for v in self.CARD)
        ImageDraw.Draw(img).rounded_rectangle(
            [x1 * k, y1 * k, x2 * k, y2 * k], radius=self.s(self.CARD_R) * k, fill=_rgb(CARD)
        )
        return ImageTk.PhotoImage(img.resize((w, h), Image.LANCZOS))

    def _btn_rgba(self, color: str) -> Image.Image:
        img = self._btn_cache.get(color)
        if img is None:
            img = self._make_round(self._btn_size[0], self._btn_size[1], self.BTN_R, color)
            self._btn_cache[color] = img
        return img

    def _alpha_photo(self, base: Image.Image, t: float) -> ImageTk.PhotoImage:
        frame = base.copy()
        if t < 1.0:
            alpha = frame.getchannel("A").point(lambda v: int(v * t))
            frame.putalpha(alpha)
        return ImageTk.PhotoImage(frame)

    def _set_btn_image(self, color: str) -> None:
        self._btn_color = color
        photo = ImageTk.PhotoImage(self._btn_rgba(color))
        self.canvas.itemconfig(self.btn_id, image=photo)
        self._btn_current = photo

    # ------------------------------------------------------------- drawing

    def _build(self) -> None:
        self.bg_photo = self._make_bg()
        self.canvas.create_image(0, 0, image=self.bg_photo, anchor="nw")

        # статус в левом верхнем углу карточки
        self._pill_rgba = self._make_round(
            self._pill[2] - self._pill[0], self._pill[3] - self._pill[1], self.PILL_R, PILL
        )
        self.pill_id = self.canvas.create_image(
            self.s(self._pill[0]), self.s(self._pill[1]),
            image=self._alpha_photo(self._pill_rgba, 0.0), anchor="nw",
        )
        self.pill_text_id = self.canvas.create_text(
            self.s(60), self.s(self.PILL_Y), text="Статус:", fill=CARD, anchor="w",
            font=(self.f_semi, -self.s(19)),
        )
        self.dot_id = self.canvas.create_oval(
            self.s(self._dot_x - self.DOT_R), self.s(self.PILL_Y - self.DOT_R),
            self.s(self._dot_x + self.DOT_R), self.s(self.PILL_Y + self.DOT_R),
            fill=CARD, outline="",
        )

        # центр
        self.title_id = self.canvas.create_text(
            self.s(280), self.s(230), text="Привет", fill=CARD,
            font=(self.f_title, -self.s(48)),
        )
        self.sub_id = self.canvas.create_text(
            self.s(280), self.s(285), text="Пользователь", fill=CARD,
            font=(self.f_body, -self.s(32)),
        )

        # кнопка
        self.btn_id = self.canvas.create_image(
            self.s(self.BTN[0]), self.s(self.BTN[1]),
            image=self._alpha_photo(self._btn_rgba(self._btn_fill()), 0.0), anchor="nw",
        )
        self.btn_text_id = self.canvas.create_text(
            self.s(280), self.s(520),
            text="ВЫКЛЮЧИТЬ ПАТЧЕР" if self.initial_on else "ВКЛЮЧИТЬ ПАТЧЕР",
            fill=CARD,
            font=(self.f_semi, -self.s(24)),
        )

        self.hint_id = self.canvas.create_text(
            self.s(280), self.s(452), text="", fill=CARD,
            width=self.s(420), justify="center", font=(self.f_body, -self.s(11)),
        )
        self.close_id = self.canvas.create_text(
            self.s(536), self.s(3), text="×", fill="#6a6a6a", anchor="ne",
            font=(self.f_body, -self.s(24)),
        )

    def _intro_items(self):
        return [(self.title_id, TEXT), (self.sub_id, SUB)]

    def _row_items(self):
        return [
            (self.pill_text_id, TEXT),
            (self.dot_id, lambda: self._dot_color),
            (self.btn_text_id, lambda: TEXT if self.btn_enabled else MUTED),
        ]

    # ----------------------------------------------------------- анимация

    def _fade_window(self, alpha: float) -> None:
        alpha = min(1.0, alpha)
        try:
            self.root.attributes("-alpha", alpha)
        except Exception:  # noqa: BLE001
            return
        if alpha < 1.0:
            self.root.after(16, self._fade_window, alpha + 0.06)

    def _fade_in(self, duration: int, items, rise: int = 0, images=(), on_done=None) -> None:
        steps = max(1, duration // 16)
        dy = rise / steps

        def step(i: int) -> None:
            t = i / steps
            eased = 1 - (1 - t) ** 3
            for item, target in items:
                color = target() if callable(target) else target
                self.canvas.itemconfig(item, fill=_blend(CARD, color, eased))
            for item, base, attr in images:
                photo = self._alpha_photo(base, eased)
                self.canvas.itemconfig(item, image=photo)
                setattr(self, attr, photo)
            if rise:
                for item, _target in items:
                    self.canvas.move(item, 0, -dy)
                for item, _base, _attr in images:
                    self.canvas.move(item, 0, -dy)
            if i < steps:
                self.root.after(16, step, i + 1)
            elif on_done is not None:
                on_done()

        step(0)

    def _show_row(self) -> None:
        self._fade_in(
            450,
            self._row_items(),
            rise=8,
            images=[
                (self.pill_id, self._pill_rgba, "_pill_current"),
                (self.btn_id, self._btn_rgba(self._btn_fill()), "_btn_current"),
            ],
            on_done=self._row_done,
        )

    def _row_done(self) -> None:
        self.row_ready = True
        if self.initial_on:
            self._on_enabled()

    # -------------------------------------------------------------- events

    def _bind(self) -> None:
        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._drag)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        self.canvas.bind("<Motion>", self._hover)
        self.root.bind("<Escape>", lambda _e: self.root.destroy())

    def _inside(self, x: int, y: int, box) -> bool:
        x1, y1, x2, y2 = (self.s(v) for v in box)
        return x1 <= x <= x2 and y1 <= y <= y2

    def _press(self, event) -> None:
        if self._inside(event.x, event.y, (self.WIDTH - 44, 0, self.WIDTH, 42)):
            self.root.destroy()
            return
        if self.row_ready and self._inside(event.x, event.y, self.BTN):
            if self.btn_enabled and not self.busy:
                self._start("off" if self.enabled else "on")
            return
        self._drag_origin = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())

    def _drag(self, event) -> None:
        if self._drag_origin is None:
            return
        dx, dy = self._drag_origin
        self.root.geometry(f"+{event.x_root - dx}+{event.y_root - dy}")

    def _release(self, _event) -> None:
        self._drag_origin = None

    def _hover(self, event) -> None:
        over_btn = self.row_ready and self.btn_enabled and self._inside(event.x, event.y, self.BTN)
        over_close = self._inside(event.x, event.y, (self.WIDTH - 44, 0, self.WIDTH, 42))
        if self.row_ready:
            color = self._btn_fill(over_btn)
            if color != self._btn_color:
                self._set_btn_image(color)
        self.canvas.itemconfig(self.close_id, fill="#ffffff" if over_close else "#6a6a6a")
        self.canvas.config(cursor="hand2" if (over_btn or over_close) else "")

    def _btn_fill(self, hover: bool = False) -> str:
        if not self.btn_enabled:
            return BUTTON_OFF
        if self.enabled:
            return DANGER_HOVER if hover else DANGER
        return BUTTON_HOVER if hover else BUTTON

    # --------------------------------------------------------------- state

    def _start(self, action: str) -> None:
        self.busy = True
        if action == "off":
            self._set_button("ОТКЛЮЧАЮ…", False)
            self._set_status("выключаю…", AMBER)
        else:
            self._set_button("ПОДКЛЮЧАЮ…", False)
            self._set_status("включаю…", AMBER)
        self._dot_color = AMBER
        self.canvas.itemconfig(self.hint_id, text="", fill=CARD)
        self._pulse()
        threading.Thread(target=self._worker, args=(action,), daemon=True).start()

    def _worker(self, action: str) -> None:
        try:
            if action == "off":
                if win.is_admin():
                    code = _run_local(["off"])
                else:
                    code = _run_elevated(["off"])
                if code == _ERROR_CANCELLED:
                    raise RuntimeError("нужны права администратора")
                if code != 0:
                    raise RuntimeError(f"патчер вернул код {code}")
                port = Settings.load().listen_port
                for _ in range(50):
                    if not port_open("127.0.0.1", port, 0.4):
                        break
                    time.sleep(0.2)
                self.root.after(0, self._on_disabled)
                return

            if hosts.is_patched() and win.task_exists():
                code = _run_local(["start"])
            elif win.is_admin():
                code = _run_local(["install", "--upstream", "xray:auto"])
            else:
                code = _run_elevated(["install", "--upstream", "xray:auto"])

            if code == _ERROR_CANCELLED:
                raise RuntimeError("нужны права администратора")
            if code != 0:
                raise RuntimeError(f"патчер вернул код {code}")

            port = Settings.load().listen_port
            for _ in range(150):
                if port_open("127.0.0.1", port, 0.6):
                    self.root.after(0, self._on_enabled)
                    return
                time.sleep(0.4)
            raise RuntimeError("порт 443 не открылся")
        except Exception as exc:  # noqa: BLE001
            message = str(exc) or type(exc).__name__
            self.root.after(0, lambda: self._on_failed(action, message))

    def _pulse(self) -> None:
        if not self.busy:
            return
        self._pulse_phase = not self._pulse_phase
        self.canvas.itemconfig(self.dot_id, fill=AMBER if self._pulse_phase else AMBER_DIM)
        self.root.after(420, self._pulse)

    def _on_enabled(self) -> None:
        self.busy = False
        self.enabled = True
        self._dot_color = GREEN
        self.canvas.itemconfig(self.dot_id, fill=GREEN)
        self._set_status("включен", GREEN)
        self._set_button("ВЫКЛЮЧИТЬ ПАТЧЕР", True)
        self.canvas.itemconfig(self.hint_id, text="", fill=CARD)

    def _on_disabled(self) -> None:
        self.busy = False
        self.enabled = False
        self._dot_color = RED
        self.canvas.itemconfig(self.dot_id, fill=RED)
        self._set_status("выключен", RED)
        self._set_button("ВКЛЮЧИТЬ ПАТЧЕР", True)
        self.canvas.itemconfig(self.hint_id, text="", fill=CARD)

    def _on_failed(self, action: str, message: str) -> None:
        self.busy = False
        self._dot_color = RED
        self.canvas.itemconfig(self.dot_id, fill=RED)
        self._set_status("ошибка", RED)
        if self.enabled:
            self._set_button("ВЫКЛЮЧИТЬ ПАТЧЕР", True)
        else:
            self._set_button("ВКЛЮЧИТЬ ПАТЧЕР", True)
        tail = _log_tail(2)
        hint = message if not tail else f"{message}. {tail}"
        self.canvas.itemconfig(self.hint_id, text=hint[:180], fill="#d98a8a")

    def _set_status(self, _text: str, color: str) -> None:
        self._dot_color = color
        self.canvas.itemconfig(self.dot_id, fill=color)

    def _set_button(self, text: str, enabled: bool) -> None:
        self.btn_enabled = enabled
        self.canvas.itemconfig(self.btn_text_id, text=text)
        self._set_btn_image(self._btn_fill())
        self.canvas.itemconfig(self.btn_text_id, fill=TEXT if enabled else MUTED)

    # -------------------------------------------------------------- misc

    def _taskbar(self) -> None:
        """Возвращает безрамочное окно в панель задач и Alt+Tab."""
        try:
            user32 = ctypes.windll.user32
            hwnd = user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            self.hwnd = hwnd
            gwl_exstyle = -20
            ws_ex_appwindow = 0x00040000
            ws_ex_toolwindow = 0x00000080
            style = user32.GetWindowLongW(hwnd, gwl_exstyle)
            style = (style | ws_ex_appwindow) & ~ws_ex_toolwindow
            user32.SetWindowLongW(hwnd, gwl_exstyle, style)
            user32.ShowWindow(hwnd, 5)

            # Windows 11 сам скругляет углы и рисует рамку/тень — нам это не нужно
            try:
                dwm = ctypes.windll.dwmapi
                value = ctypes.c_int(1)
                dwm.DwmSetWindowAttribute(
                    hwnd, 33, ctypes.byref(value), ctypes.sizeof(value)
                )  # DWMWA_WINDOW_CORNER_PREFERENCE = DONOTROUND
                dwm.DwmSetWindowAttribute(
                    hwnd, 2, ctypes.byref(value), ctypes.sizeof(value)
                )  # DWMWA_NCRENDERING_POLICY = DISABLED
            except Exception:  # noqa: BLE001
                pass
        except Exception:  # noqa: BLE001
            pass

    def run(self) -> None:
        self.root.mainloop()


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "--cli":
        _patch_frozen()
        return run_cli(sys.argv[2:])

    _patch_frozen()
    App().run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
