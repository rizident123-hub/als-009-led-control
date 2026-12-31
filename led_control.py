import asyncio
import json
import os
import sys
import threading
import time
import traceback
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from tkinter import colorchooser, filedialog, messagebox
from urllib.parse import parse_qs, urlparse

import customtkinter as ctk
import numpy as np
import sounddevice as sd
from bleak import BleakClient, BleakScanner

try:
    import psutil
    HAS_PSUTIL = True
except Exception:
    HAS_PSUTIL = False

try:
    from pycaw.pycaw import AudioUtilities, IAudioMeterInformation
    import comtypes
    HAS_PYCAW = True
except Exception as e:
    HAS_PYCAW = False
    PYCAW_IMPORT_ERR = str(e)

try:
    import soundcard as sc
    HAS_SOUNDCARD = True
except Exception as e:
    HAS_SOUNDCARD = False
    SOUNDCARD_IMPORT_ERR = str(e)

APP_VERSION = "v5.0-cyber-pro"
WRITE_UUID = "0000fff3-0000-1000-8000-00805f9b34fb"
HTTP_HOST = "127.0.0.1"
HTTP_PORT = 8765

# Cyberpunk HUD Theme Palette
BG_MAIN = "#090d14"
BG_CARD = "#111927"
BORDER_CARD = "#1e3a4c"
ACCENT_CYAN = "#00f0ff"
ACCENT_CYAN_DARK = "#0099aa"
ACCENT_PINK = "#ff2a85"
ACCENT_PINK_DARK = "#b81d60"
ACCENT_GREEN = "#22c55e"
ACCENT_PURPLE = "#7c3aed"
TEXT_MAIN = "#e5e7eb"
TEXT_MUTED = "#7dd3fc"
TEXT_DIM = "#64748b"

CHANNEL_ORDERS = {
    "GRB": (1, 0, 2),
    "RGB": (0, 1, 2),
    "BRG": (2, 0, 1),
    "RBG": (0, 2, 1),
    "GBR": (1, 2, 0),
    "BGR": (2, 1, 0),
}

DEFAULT_PRESETS = {
    "Grid Cyan": [0, 240, 255],
    "Vice Pink": [255, 42, 133],
    "Acid Lime": [132, 255, 0],
    "Amber Alert": [255, 170, 0],
    "Deep Cobalt": [37, 99, 235],
    "Crimson": [220, 38, 38],
}

DEFAULT_CONFIG = {
    "version": APP_VERSION,
    "last_address": "",
    "last_name": "",
    "write_uuid": WRITE_UUID,
    "channel_order": "GRB",
    "base_rgb": [0, 240, 255],
    "brightness": 100,
    "audio_mode": "brightness",
    "audio_source_type": "loopback",
    "last_app_name": "",
    "sensitivity": 4.5,
    "noise_gate": 0.03,
    "decay_rate": 0.72,
    "bass_only": False,
    "auto_reconnect": True,
    "presets": DEFAULT_PRESETS,
    "profiles": {
        "Spotify Music": {
            "source_type": "app",
            "app_name": "Spotify.exe",
            "mode": "brightness",
            "sensitivity": 5.0,
            "noise_gate": 0.02,
            "decay_rate": 0.70,
            "bass_only": False,
            "rgb": [0, 240, 255],
        },
        "Gaming / Loopback": {
            "source_type": "loopback",
            "app_name": "",
            "mode": "color",
            "sensitivity": 4.5,
            "noise_gate": 0.04,
            "decay_rate": 0.75,
            "bass_only": True,
            "rgb": [255, 42, 133],
        },
        "Stream Chill": {
            "source_type": "mic",
            "app_name": "",
            "mode": "brightness",
            "sensitivity": 3.5,
            "noise_gate": 0.05,
            "decay_rate": 0.80,
            "bass_only": False,
            "rgb": [147, 51, 234],
        },
    },
}

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")


def get_app_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def crash_log_path() -> str:
    return os.path.join(get_app_dir(), "crash.log")


def write_crash_log(exc_text: str) -> None:
    try:
        with open(crash_log_path(), "w", encoding="utf-8") as f:
            f.write(f"Version: {APP_VERSION}\n")
            f.write(exc_text)
    except Exception:
        pass


def config_path() -> str:
    return os.path.join(get_app_dir(), "als009_config.json")


def load_config() -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    path = config_path()
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                for k, v in data.items():
                    if k not in ("presets", "profiles"):
                        cfg[k] = v
                if isinstance(data.get("presets"), dict):
                    cfg["presets"].update(data["presets"])
                if isinstance(data.get("profiles"), dict):
                    cfg["profiles"].update(data["profiles"])
        except Exception:
            pass
    return cfg


def save_config(cfg: dict) -> None:
    try:
        cfg["version"] = APP_VERSION
        with open(config_path(), "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def hex_to_rgb(hex_str: str):
    h = hex_str.lstrip("#")
    if len(h) != 6:
        return (255, 255, 255)
    try:
        return tuple(max(0, min(255, int(h[i:i + 2], 16))) for i in (0, 2, 4))
    except ValueError:
        return (255, 255, 255)


def scale_rgb(rgb, brightness_pct: int):
    factor = max(0.0, min(1.0, brightness_pct / 100.0))
    return tuple(max(0, min(255, int(round(c * factor)))) for c in rgb)


def encode_ble_rgb_packet(rgb, channel_order: str = "GRB", brightness_pct: int = 100) -> bytes:
    order = CHANNEL_ORDERS.get(channel_order.upper(), CHANNEL_ORDERS["GRB"])
    scaled = scale_rgb(rgb, brightness_pct)
    c1, c2, c3 = scaled[order[0]], scaled[order[1]], scaled[order[2]]
    return bytes([0x7e, 0x00, 0x05, 0x03, c1, c2, c3, 0x00, 0xef])


class StreamHTTPServer(ThreadingHTTPServer):
    def __init__(self, server_address, RequestHandlerClass, app_ref):
        super().__init__(server_address, RequestHandlerClass)
        self.app_ref = app_ref


class StreamRequestHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def _send_json(self, code: int, payload: dict):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)
        app = self.server.app_ref
        app.log_event(f"HTTP {parsed.path}?{parsed.query}" if parsed.query else f"HTTP {parsed.path}")

        if parsed.path == "/status":
            connected = bool(app.client and app.client.is_connected)
            self._send_json(200, {
                "version": APP_VERSION,
                "connected": connected,
                "base_rgb": list(app.base_rgb),
                "brightness": app.brightness,
                "channel_order": app.channel_order_var.get(),
                "write_uuid": app.write_uuid,
                "audio_reactive": app.audio_active,
                "audio_source_type": app.audio_source_type.get(),
                "target_app": app.app_combo.get(),
                "noise_gate": round(float(app.gate_slider.get()), 3),
                "decay_rate": round(float(app.decay_slider.get()), 2),
                "auto_reconnect": bool(app.auto_reconnect_var.get()),
                "has_pycaw": HAS_PYCAW,
                "has_soundcard": HAS_SOUNDCARD,
            })
            return

        if parsed.path == "/power":
            state = params.get("on", ["1"])[0]
            app.root.after(0, lambda: app.send_power(state == "1"))
            self._send_json(200, {"ok": True, "power": state == "1"})
            return

        if parsed.path == "/color":
            rgb = hex_to_rgb(params.get("hex", ["00f0ff"])[0])
            app.root.after(0, lambda: app.set_base_color(rgb))
            self._send_json(200, {"ok": True, "rgb": list(rgb)})
            return

        if parsed.path == "/brightness":
            try:
                val = max(1, min(100, int(params.get("val", ["100"])[0])))
            except ValueError:
                val = 100
            app.root.after(0, lambda: app.set_brightness_value(val))
            self._send_json(200, {"ok": True, "brightness": val})
            return

        if parsed.path == "/audio":
            on = params.get("on", ["1"])[0] == "1"
            app.root.after(0, lambda: app.toggle_audio_external(on))
            self._send_json(200, {"ok": True, "audio_reactive": on})
            return

        if parsed.path == "/profile":
            name = params.get("name", [""])[0]
            app.root.after(0, lambda n=name: app.apply_profile(n))
            self._send_json(200, {"ok": True, "profile": name})
            return

        if parsed.path == "/flash":
            rgb = hex_to_rgb(params.get("color", ["ff2a85"])[0])
            try:
                times = max(1, min(10, int(params.get("times", ["3"])[0])))
            except ValueError:
                times = 3
            app.enqueue_flash(rgb, times)
            self._send_json(200, {"ok": True, "flash": list(rgb), "times": times})
            return

        self._send_json(404, {"ok": False, "error": "Unknown endpoint"})


class LEDStreamApp:
    def __init__(self, root: ctk.CTk):
        self.root = root
        self.cfg = load_config()

        self.root.title(f"ALS-009 Stream Edition — Cyberpunk HUD ({APP_VERSION})")
        self.root.geometry("980x660")
        self.root.minsize(920, 620)
        self.root.configure(fg_color=BG_MAIN)

        self.loop = asyncio.new_event_loop()
        self.ble_thread = threading.Thread(target=self._run_loop, daemon=True)
        self.ble_thread.start()

        self.client = None
        self.devices = {}
        self.write_uuid = self.cfg.get("write_uuid", WRITE_UUID)
        self.base_rgb = tuple(self.cfg.get("base_rgb", [0, 240, 255]))
        self.brightness = int(self.cfg.get("brightness", 100))

        self.audio_active = False
        self.audio_stream = None
        self.audio_worker_thread = None
        self.last_audio_send = 0.0
        self.smoothed_level = 0.0
        self.audio_devices_map = {}

        self.flash_queue = deque()
        self.flash_lock = threading.Lock()
        self.flash_active = False

        self.http_server = None
        self.http_running = False
        self.closing = False
        self.reconnecting = False
        self.log_lines = deque(maxlen=150)

        self._build_ui()
        self._load_audio_devices()
        self._refresh_apps_list()
        self._bind_hotkeys()

        self.log_event(f"Initialized {APP_VERSION} (pycaw={HAS_PYCAW}, soundcard={HAS_SOUNDCARD})")

        if self.cfg.get("last_address"):
            self.set_status(f"Auto-connecting to {self.cfg['last_address']}...", ACCENT_CYAN)
            self._run_coro(self._connect_device(self.cfg["last_address"], silent=True))

        threading.Thread(target=self._ble_watchdog, daemon=True).start()

    def _run_loop(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def _run_coro(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def _bind_hotkeys(self):
        self.root.bind("<Control-Shift-L>", lambda _e: self.send_power(True))
        self.root.bind("<Control-Shift-O>", lambda _e: self.send_power(False))
        self.root.bind("<Control-Shift-F>", lambda _e: self.enqueue_flash((255, 42, 133), 3))
        self.root.bind("<Control-Shift-A>", lambda _e: self.toggle_audio())

    def log_event(self, msg: str):
        ts = time.strftime("%H:%M:%S")
        line = f"[{ts}] {msg}"
        self.log_lines.append(line)
        if hasattr(self, "log_box") and not self.closing:
            def _append():
                try:
                    self.log_box.configure(state="normal")
                    self.log_box.insert("end", line + "\n")
                    self.log_box.see("end")
                    self.log_box.configure(state="disabled")
                except Exception:
                    pass
            self.root.after(0, _append)

    def _persist_config(self):
        self.cfg["write_uuid"] = self.write_uuid
        self.cfg["channel_order"] = self.channel_order_var.get()
        self.cfg["base_rgb"] = list(self.base_rgb)
        self.cfg["brightness"] = int(self.brightness)
        self.cfg["audio_mode"] = self.audio_mode_var.get()
        self.cfg["audio_source_type"] = self.audio_source_type.get()
        self.cfg["last_app_name"] = self.app_combo.get()
        self.cfg["sensitivity"] = float(self.sens_slider.get())
        self.cfg["noise_gate"] = float(self.gate_slider.get())
        self.cfg["decay_rate"] = float(self.decay_slider.get())
        self.cfg["bass_only"] = bool(self.bass_only_var.get())
        self.cfg["auto_reconnect"] = bool(self.auto_reconnect_var.get())
        save_config(self.cfg)

    def _make_card(self, parent, title: str):
        card = ctk.CTkFrame(
            parent,
            fg_color=BG_CARD,
            border_color=BORDER_CARD,
            border_width=1,
            corner_radius=12,
        )
        ctk.CTkLabel(
            card,
            text=title,
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=ACCENT_CYAN,
        ).pack(anchor="w", padx=14, pady=(10, 6))
        return card

    def _build_ui(self):
        header = ctk.CTkFrame(self.root, fg_color=BG_CARD, border_color=BORDER_CARD, border_width=1, corner_radius=10)
        header.pack(fill="x", padx=14, pady=(10, 6))

        left_h = ctk.CTkFrame(header, fg_color="transparent")
        left_h.pack(side="left", padx=14, pady=8)

        self.status_dot = ctk.CTkLabel(left_h, text="●", font=ctk.CTkFont(size=16), text_color=ACCENT_PINK)
        self.status_dot.pack(side="left", padx=(0, 8))

        ctk.CTkLabel(
            left_h,
            text="ALS-009 STREAM EDITION",
            font=ctk.CTkFont(size=17, weight="bold"),
            text_color=TEXT_MAIN,
        ).pack(side="left")

        ctk.CTkLabel(
            left_h,
            text=f" {APP_VERSION} ",
            font=ctk.CTkFont(size=11, weight="bold"),
            fg_color="#172554",
            text_color=ACCENT_CYAN,
            corner_radius=6,
        ).pack(side="left", padx=10)

        self.status_label = ctk.CTkLabel(
            header,
            text="Status: Disconnected",
            text_color=TEXT_DIM,
            font=ctk.CTkFont(size=12),
        )
        self.status_label.pack(side="right", padx=14)

        main = ctk.CTkFrame(self.root, fg_color="transparent")
        main.pack(fill="both", expand=True, padx=14, pady=4)
        main.grid_columnconfigure(0, weight=1)
        main.grid_columnconfigure(1, weight=1)
        main.grid_rowconfigure(0, weight=1)

        left_col = ctk.CTkFrame(main, fg_color="transparent")
        left_col.grid(row=0, column=0, sticky="nsew", padx=(0, 6))

        right_col = ctk.CTkFrame(main, fg_color="transparent")
        right_col.grid(row=0, column=1, sticky="nsew", padx=(6, 0))

        ble_card = self._make_card(left_col, "1. BLUETOOTH & DEVICE")
        ble_card.pack(fill="x", pady=(0, 8))

        scan_row = ctk.CTkFrame(ble_card, fg_color="transparent")
        scan_row.pack(fill="x", padx=12, pady=3)
        self.scan_btn = ctk.CTkButton(
            scan_row, text="SCAN", width=90, fg_color=ACCENT_CYAN_DARK, hover_color=ACCENT_CYAN,
            text_color="#000000", font=ctk.CTkFont(weight="bold"), command=self.on_scan
        )
        self.scan_btn.pack(side="left", padx=(0, 6))

        self.connect_btn = ctk.CTkButton(
            scan_row, text="CONNECT", width=110, fg_color=ACCENT_PINK, hover_color=ACCENT_PINK_DARK,
            font=ctk.CTkFont(weight="bold"), command=self.on_connect
        )
        self.connect_btn.pack(side="left", padx=(0, 6))

        self.gatt_btn = ctk.CTkButton(
            scan_row, text="UUIDs", width=80, fg_color="#1e293b", hover_color="#334155",
            command=self.on_scan_uuids
        )
        self.gatt_btn.pack(side="left", padx=(0, 8))

        self.auto_reconnect_var = ctk.BooleanVar(value=bool(self.cfg.get("auto_reconnect", True)))
        ctk.CTkCheckBox(
            scan_row, text="Auto-reconnect", variable=self.auto_reconnect_var,
            checkbox_width=18, checkbox_height=18, fg_color=ACCENT_CYAN,
            command=self._persist_config
        ).pack(side="left")

        default_dev = [f"{self.cfg['last_name']} ({self.cfg['last_address']})"] if self.cfg.get("last_address") else ["Click SCAN"]
        self.device_combo = ctk.CTkComboBox(ble_card, values=default_dev, height=30)
        self.device_combo.set(default_dev[0])
        self.device_combo.pack(fill="x", padx=12, pady=(4, 10))

        ctrl_card = self._make_card(left_col, "2. COLOR & CHANNEL SYNC")
        ctrl_card.pack(fill="both", expand=True)

        pwr_row = ctk.CTkFrame(ctrl_card, fg_color="transparent")
        pwr_row.pack(fill="x", padx=12, pady=4)
        ctk.CTkButton(pwr_row, text="ON", width=80, fg_color="#16a34a", hover_color="#15803d", font=ctk.CTkFont(weight="bold"), command=lambda: self.send_power(True)).pack(side="left", padx=(0, 6))
        ctk.CTkButton(pwr_row, text="OFF", width=80, fg_color="#dc2626", hover_color="#b91c1c", font=ctk.CTkFont(weight="bold"), command=lambda: self.send_power(False)).pack(side="left", padx=(0, 6))
        ctk.CTkButton(pwr_row, text="PALETTE", width=100, fg_color="#1e293b", hover_color="#334155", command=self.on_color_pick).pack(side="left", padx=(0, 8))
        self.color_preview = ctk.CTkLabel(
            pwr_row, text=self._rgb_hex(self.base_rgb).upper(), corner_radius=6,
            fg_color=self._rgb_hex(self.base_rgb),
            text_color="#000000" if sum(self.base_rgb) > 400 else "#ffffff",
            font=ctk.CTkFont(size=11, weight="bold"), height=28,
        )
        self.color_preview.pack(side="left", fill="x", expand=True)

        ctk.CTkLabel(ctrl_card, text="PRESETS", font=ctk.CTkFont(size=11, weight="bold"), text_color=TEXT_DIM).pack(anchor="w", padx=12, pady=(8, 2))
        preset_grid = ctk.CTkFrame(ctrl_card, fg_color="transparent")
        preset_grid.pack(fill="x", padx=10, pady=2)
        for c in range(3):
            preset_grid.grid_columnconfigure(c, weight=1)

        presets = self.cfg.get("presets", DEFAULT_PRESETS)
        for idx, (name, rgb) in enumerate(list(presets.items())[:6]):
            rgb_t = tuple(rgb)
            r, c = divmod(idx, 3)
            ctk.CTkButton(
                preset_grid,
                text=name,
                height=34,
                corner_radius=8,
                fg_color=self._rgb_hex(rgb_t),
                hover_color=self._rgb_hex(rgb_t),
                text_color="#000000" if sum(rgb_t) > 430 else "#ffffff",
                font=ctk.CTkFont(size=11, weight="bold"),
                command=lambda col=rgb_t: self.set_base_color(col),
            ).grid(row=r, column=c, sticky="ew", padx=3, pady=3)

        order_row = ctk.CTkFrame(ctrl_card, fg_color="transparent")
        order_row.pack(fill="x", padx=12, pady=(10, 4))
        ctk.CTkLabel(order_row, text="Order:", font=ctk.CTkFont(size=11), text_color=TEXT_DIM).pack(side="left", padx=(0, 6))
        self.channel_order_var = ctk.StringVar(value=self.cfg.get("channel_order", "GRB"))
        self.order_menu = ctk.CTkSegmentedButton(
            order_row,
            values=list(CHANNEL_ORDERS.keys()),
            variable=self.channel_order_var,
            selected_color=ACCENT_CYAN_DARK,
            command=self.on_order_change,
        )
        self.order_menu.pack(side="left", fill="x", expand=True)

        calib_row = ctk.CTkFrame(ctrl_card, fg_color="transparent")
        calib_row.pack(fill="x", padx=12, pady=4)
        ctk.CTkButton(calib_row, text="Test R", width=65, height=26, fg_color="#991b1b", command=lambda: self.send_raw_rgb((255, 0, 0))).pack(side="left", padx=(0, 5))
        ctk.CTkButton(calib_row, text="Test G", width=65, height=26, fg_color="#166534", command=lambda: self.send_raw_rgb((0, 255, 0))).pack(side="left", padx=(0, 5))
        ctk.CTkButton(calib_row, text="Test B", width=65, height=26, fg_color="#1e40af", command=lambda: self.send_raw_rgb((0, 0, 255))).pack(side="left", padx=(0, 5))
        ctk.CTkButton(calib_row, text="Base", height=26, fg_color="#334155", command=lambda: self.set_base_color(self.base_rgb)).pack(side="left", fill="x", expand=True)

        b_row = ctk.CTkFrame(ctrl_card, fg_color="transparent")
        b_row.pack(fill="x", padx=12, pady=(8, 0))
        self.bright_label = ctk.CTkLabel(b_row, text=f"Brightness: {self.brightness}%", font=ctk.CTkFont(size=12))
        self.bright_label.pack(side="left")
        self.bright_slider = ctk.CTkSlider(
            ctrl_card, from_=1, to=100, progress_color=ACCENT_CYAN, button_color=ACCENT_CYAN,
            command=self.on_brightness_slide
        )
        self.bright_slider.set(self.brightness)
        self.bright_slider.pack(fill="x", padx=12, pady=(4, 10))

        uuid_row = ctk.CTkFrame(ctrl_card, fg_color="transparent")
        uuid_row.pack(fill="x", padx=12, pady=(2, 10))
        ctk.CTkLabel(uuid_row, text="UUID:", font=ctk.CTkFont(size=11), text_color=TEXT_DIM).pack(side="left", padx=(0, 6))
        self.uuid_entry = ctk.CTkEntry(uuid_row, height=26, font=ctk.CTkFont(size=11))
        self.uuid_entry.insert(0, self.write_uuid)
        self.uuid_entry.pack(side="left", fill="x", expand=True, padx=(0, 6))
        ctk.CTkButton(uuid_row, text="Set", width=48, height=26, fg_color="#334155", command=self.on_apply_uuid).pack(side="left")

        audio_card = self._make_card(right_col, "3. AUDIO REACTIVE (DUAL + MIC)")
        audio_card.pack(fill="x", pady=(0, 8))

        self.audio_source_type = ctk.StringVar(value=self.cfg.get("audio_source_type", "loopback"))
        src_seg = ctk.CTkSegmentedButton(
            audio_card,
            values=["loopback", "app", "mic"],
            variable=self.audio_source_type,
            selected_color=ACCENT_PINK,
            selected_hover_color=ACCENT_PINK_DARK,
        )
        src_seg.pack(fill="x", padx=12, pady=(2, 6))

        app_row = ctk.CTkFrame(audio_card, fg_color="transparent")
        app_row.pack(fill="x", padx=12, pady=3)
        self.app_combo = ctk.CTkComboBox(app_row, values=["Spotify.exe"], height=28)
        self.app_combo.pack(side="left", fill="x", expand=True, padx=(0, 6))
        ctk.CTkButton(app_row, text="Refresh", width=76, height=28, fg_color="#1e293b", hover_color="#334155", command=self._refresh_apps_list).pack(side="left")

        self.audio_combo = ctk.CTkComboBox(audio_card, values=["Loading..."], height=28)
        self.audio_combo.pack(fill="x", padx=12, pady=3)

        def _slider_row(parent, label_text, from_, to_, init_val, fmt_cb):
            row = ctk.CTkFrame(parent, fg_color="transparent")
            row.pack(fill="x", padx=12, pady=2)
            lbl = ctk.CTkLabel(row, text=fmt_cb(init_val), width=115, anchor="w", font=ctk.CTkFont(size=11), text_color=TEXT_MAIN)
            lbl.pack(side="left")
            sld = ctk.CTkSlider(
                row, from_=from_, to=to_, progress_color=ACCENT_CYAN, button_color=ACCENT_CYAN,
                command=lambda v, l=lbl, cb=fmt_cb: l.configure(text=cb(v))
            )
            sld.set(init_val)
            sld.pack(side="left", fill="x", expand=True, padx=(6, 0))
            return sld

        self.sens_slider = _slider_row(audio_card, "Sens", 1.0, 10.0, float(self.cfg.get("sensitivity", 4.5)), lambda v: f"Sens: {v:.1f}")
        self.gate_slider = _slider_row(audio_card, "Gate", 0.0, 0.25, float(self.cfg.get("noise_gate", 0.03)), lambda v: f"Noise Gate: {v:.2f}")
        self.decay_slider = _slider_row(audio_card, "Decay", 0.20, 0.95, float(self.cfg.get("decay_rate", 0.72)), lambda v: f"Smooth: {v:.2f}")

        mode_row = ctk.CTkFrame(audio_card, fg_color="transparent")
        mode_row.pack(fill="x", padx=12, pady=(4, 2))
        self.audio_mode_var = ctk.StringVar(value=self.cfg.get("audio_mode", "brightness"))
        ctk.CTkRadioButton(mode_row, text="Pulse", variable=self.audio_mode_var, value="brightness", radiobutton_width=16, radiobutton_height=16, fg_color=ACCENT_CYAN).pack(side="left", padx=(0, 12))
        ctk.CTkRadioButton(mode_row, text="Color Ramp", variable=self.audio_mode_var, value="color", radiobutton_width=16, radiobutton_height=16, fg_color=ACCENT_CYAN).pack(side="left", padx=(0, 12))
        self.bass_only_var = ctk.BooleanVar(value=bool(self.cfg.get("bass_only", False)))
        ctk.CTkCheckBox(mode_row, text="Bass ≤220Hz", variable=self.bass_only_var, checkbox_width=16, checkbox_height=16, fg_color=ACCENT_PINK).pack(side="left")

        btn_row = ctk.CTkFrame(audio_card, fg_color="transparent")
        btn_row.pack(fill="x", padx=12, pady=(6, 4))
        self.audio_btn = ctk.CTkButton(
            btn_row, text="START AUDIO REACTIVE", height=34, fg_color=ACCENT_PURPLE, hover_color="#6d28d9",
            font=ctk.CTkFont(weight="bold"), command=self.toggle_audio
        )
        self.audio_btn.pack(fill="x")

        self.level_bar = ctk.CTkProgressBar(audio_card, height=12, progress_color=ACCENT_CYAN, fg_color="#0f172a")
        self.level_bar.set(0.0)
        self.level_bar.pack(fill="x", padx=12, pady=(2, 4))

        diag_txt = f"pycaw={'OK' if HAS_PYCAW else 'NO'}  |  soundcard={'OK' if HAS_SOUNDCARD else 'NO'}  |  Hotkeys: Ctrl+Shift+L/O/F/A"
        self.audio_diag_label = ctk.CTkLabel(audio_card, text=diag_txt, text_color=TEXT_DIM, font=ctk.CTkFont(size=10))
        self.audio_diag_label.pack(anchor="w", padx=12, pady=(0, 8))

        right_tabs = ctk.CTkTabview(
            right_col,
            fg_color=BG_CARD,
            border_color=BORDER_CARD,
            border_width=1,
            segmented_button_selected_color=ACCENT_CYAN_DARK,
            corner_radius=12,
        )
        right_tabs.pack(fill="both", expand=True)
        tab_api = right_tabs.add("API & Alerts")
        tab_prof = right_tabs.add("Profiles")
        tab_log = right_tabs.add("Logs")

        srv_row = ctk.CTkFrame(tab_api, fg_color="transparent")
        srv_row.pack(fill="x", padx=6, pady=(6, 4))
        self.srv_btn = ctk.CTkButton(srv_row, text="Start API Server", fg_color=ACCENT_CYAN_DARK, hover_color=ACCENT_CYAN, text_color="#000000", font=ctk.CTkFont(weight="bold"), command=self.toggle_http_server)
        self.srv_btn.pack(side="left", fill="x", expand=True, padx=(0, 6))
        ctk.CTkButton(srv_row, text="Test Flash (3x)", fg_color=ACCENT_PINK, hover_color=ACCENT_PINK_DARK, font=ctk.CTkFont(weight="bold"), command=lambda: self.enqueue_flash((255, 42, 133), 3)).pack(side="left", fill="x", expand=True)

        ep_box = ctk.CTkTextbox(tab_api, height=88, font=ctk.CTkFont(size=11), fg_color="#0b1220", text_color=TEXT_MUTED)
        ep_box.pack(fill="x", padx=6, pady=(4, 4))
        ep_box.insert("1.0", (
            f"GET http://{HTTP_HOST}:{HTTP_PORT}/status\n"
            f"GET http://{HTTP_HOST}:{HTTP_PORT}/power?on=1|0\n"
            f"GET http://{HTTP_HOST}:{HTTP_PORT}/color?hex=00f0ff\n"
            f"GET http://{HTTP_HOST}:{HTTP_PORT}/flash?color=ff2a85&times=3\n"
            f"GET http://{HTTP_HOST}:{HTTP_PORT}/profile?name=Spotify%20Music"
        ))
        ep_box.configure(state="disabled")

        prof_row = ctk.CTkFrame(tab_prof, fg_color="transparent")
        prof_row.pack(fill="x", padx=6, pady=(6, 4))
        prof_names = list(self.cfg.get("profiles", {}).keys()) or ["Default"]
        self.profile_combo = ctk.CTkComboBox(prof_row, values=prof_names, height=28)
        self.profile_combo.set(prof_names[0])
        self.profile_combo.pack(side="left", fill="x", expand=True, padx=(0, 6))
        ctk.CTkButton(prof_row, text="Apply", width=70, height=28, fg_color=ACCENT_CYAN_DARK, text_color="#000000", command=lambda: self.apply_profile(self.profile_combo.get())).pack(side="left")

        save_row = ctk.CTkFrame(tab_prof, fg_color="transparent")
        save_row.pack(fill="x", padx=6, pady=4)
        self.new_profile_entry = ctk.CTkEntry(save_row, placeholder_text="New profile name...", height=28)
        self.new_profile_entry.pack(side="left", fill="x", expand=True, padx=(0, 6))
        ctk.CTkButton(save_row, text="Save", width=70, height=28, fg_color=ACCENT_PURPLE, command=self.save_current_profile).pack(side="left")

        io_row = ctk.CTkFrame(tab_prof, fg_color="transparent")
        io_row.pack(fill="x", padx=6, pady=(6, 4))
        ctk.CTkButton(io_row, text="Export JSON", height=28, fg_color="#1e293b", hover_color="#334155", command=self.export_config).pack(side="left", fill="x", expand=True, padx=(0, 4))
        ctk.CTkButton(io_row, text="Import JSON", height=28, fg_color="#1e293b", hover_color="#334155", command=self.import_config).pack(side="left", fill="x", expand=True, padx=(4, 0))

        self.log_box = ctk.CTkTextbox(tab_log, height=130, font=ctk.CTkFont(size=10), fg_color="#0b1220", text_color=TEXT_MAIN)
        self.log_box.pack(fill="both", expand=True, padx=4, pady=4)
        self.log_box.configure(state="disabled")

        footer = ctk.CTkFrame(self.root, fg_color=BG_CARD, border_color=BORDER_CARD, border_width=1, corner_radius=8, height=28)
        footer.pack(fill="x", padx=14, pady=(2, 10))
        self.footer_label = ctk.CTkLabel(
            footer,
            text=f"{APP_VERSION}  •  API: OFF ({HTTP_PORT})  •  Audio: OFF  •  Base: {self._rgb_hex(self.base_rgb).upper()}",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_DIM,
        )
        self.footer_label.pack(side="left", padx=12, pady=3)

    def _update_footer(self):
        if self.closing:
            return
        api_txt = f"ON ({HTTP_PORT})" if self.http_running else f"OFF ({HTTP_PORT})"
        aud_txt = self.audio_source_type.get().upper() if self.audio_active else "OFF"
        txt = f"{APP_VERSION}  •  API: {api_txt}  •  Audio: {aud_txt}  •  Base: {self._rgb_hex(self.base_rgb).upper()}"
        self.root.after(0, lambda t=txt: self.footer_label.configure(text=t))

    @staticmethod
    def _rgb_hex(rgb):
        return "#{:02x}{:02x}{:02x}".format(*[max(0, min(255, int(v))) for v in rgb])

    def set_status(self, text: str, color: str = TEXT_MAIN):
        if not self.closing:
            def _upd():
                self.status_label.configure(text=f"Status: {text}", text_color=color)
                if "Connected" in text:
                    self.status_dot.configure(text_color=ACCENT_GREEN)
                elif "error" in text.lower() or "Disconnected" in text:
                    self.status_dot.configure(text_color=ACCENT_PINK)
                else:
                    self.status_dot.configure(text_color=ACCENT_CYAN)
            self.root.after(0, _upd)

    def on_apply_uuid(self):
        val = self.uuid_entry.get().strip()
        if val:
            self.write_uuid = val
            self._persist_config()
            self.set_status(f"UUID updated: {val[:8]}...", ACCENT_GREEN)
            self.log_event(f"Write UUID set to {val}")

    def on_order_change(self, _value):
        self._persist_config()
        self.send_raw_rgb(self.base_rgb)

    def on_scan(self):
        self.set_status("Scanning BLE...", ACCENT_CYAN)
        self.scan_btn.configure(state="disabled")
        self._run_coro(self._scan_devices())

    async def _scan_devices(self):
        try:
            found = await BleakScanner.discover(timeout=5.0)
            self.devices.clear()
            items = []
            for d in found:
                name = d.name or "Unknown"
                label = f"{name} ({d.address})"
                self.devices[label] = (name, d.address)
                items.append(label)

            def update():
                if items:
                    self.device_combo.configure(values=items)
                    selected = items[0]
                    for it in items:
                        if any(k in it.upper() for k in ["ELK", "LED", "BLEDOM", "MELK", "TRIONES", "ALS"]):
                            selected = it
                            break
                    self.device_combo.set(selected)
                    self.set_status(f"Found {len(items)} BLE devices", ACCENT_GREEN)
                    self.log_event(f"BLE scan found {len(items)} devices")
                else:
                    self.device_combo.configure(values=["No devices"])
                    self.device_combo.set("No devices")
                    self.set_status("No BLE devices found", ACCENT_PINK)
                self.scan_btn.configure(state="normal")

            self.root.after(0, update)
        except Exception as e:
            self.set_status(f"Scan error: {e}", ACCENT_PINK)
            self.log_event(f"BLE scan error: {e}")
            self.root.after(0, lambda: self.scan_btn.configure(state="normal"))

    def on_connect(self):
        choice = self.device_combo.get()
        if choice in self.devices:
            name, addr = self.devices[choice]
            self.cfg["last_name"] = name
        else:
            addr = self.cfg.get("last_address", "")
        if not addr:
            messagebox.showwarning("BLE", "Scan and select a device first.")
            return
        self.set_status("Connecting...", ACCENT_CYAN)
        self._run_coro(self._connect_device(addr, silent=False))

    async def _connect_device(self, address: str, silent: bool = False):
        try:
            if self.client and self.client.is_connected:
                await self.client.disconnect()
            self.client = BleakClient(address)
            await self.client.connect()
            self.cfg["last_address"] = address
            self._persist_config()
            self.set_status(f"Connected ({address})", ACCENT_GREEN)
            self.log_event(f"BLE connected to {address}")
            await self._write_cmd(encode_ble_rgb_packet(self.base_rgb, self.channel_order_var.get(), self.brightness))
        except Exception as e:
            if not silent:
                self.set_status(f"Connect error: {e}", ACCENT_PINK)
                self.log_event(f"BLE connect error: {e}")
            else:
                self.set_status("Auto-connect skipped", TEXT_DIM)

    def _ble_watchdog(self):
        while not self.closing:
            time.sleep(8.0)
            if not self.auto_reconnect_var.get() or self.reconnecting:
                continue
            addr = self.cfg.get("last_address", "")
            if addr and (self.client is None or not self.client.is_connected):
                self.reconnecting = True
                self.log_event(f"Watchdog: reconnecting to {addr}...")
                try:
                    fut = self._run_coro(self._connect_device(addr, silent=True))
                    fut.result(timeout=10.0)
                except Exception:
                    pass
                finally:
                    self.reconnecting = False

    def on_scan_uuids(self):
        if not (self.client and self.client.is_connected):
            messagebox.showwarning("GATT", "Connect to the controller first.")
            return
        self._run_coro(self._dump_uuids())

    async def _dump_uuids(self):
        try:
            lines = []
            for srv in self.client.services:
                for ch in srv.characteristics:
                    props = ",".join(ch.properties)
                    if "write" in props or "write-without-response" in props:
                        lines.append(f"{ch.uuid}  [{props}]")
            text = "\n".join(lines) if lines else "No writable characteristics found."

            def show():
                win = ctk.CTkToplevel(self.root)
                win.title("Writable GATT UUIDs")
                win.geometry("460x260")
                box = ctk.CTkTextbox(win, width=430, height=190)
                box.pack(padx=12, pady=12)
                box.insert("1.0", text)

            self.root.after(0, show)
        except Exception as e:
            self.set_status(f"GATT error: {e}", ACCENT_PINK)

    async def _write_cmd(self, data: bytes):
        if self.client and self.client.is_connected:
            try:
                await self.client.write_gatt_char(self.write_uuid, data, response=False)
            except Exception as e:
                self.set_status(f"Write error: {e}", ACCENT_PINK)

    def send_power(self, on: bool):
        cmd = bytes([0x7e, 0x00, 0x04, 0xf0 if on else 0x00, 0x00, 0x01 if on else 0x00, 0xff, 0x00, 0xef])
        self._run_coro(self._write_cmd(cmd))
        self.log_event(f"Power {'ON' if on else 'OFF'}")

    def send_raw_rgb(self, rgb):
        pkt = encode_ble_rgb_packet(rgb, self.channel_order_var.get(), self.brightness)
        self._run_coro(self._write_cmd(pkt))

    def set_base_color(self, rgb):
        self.base_rgb = tuple(max(0, min(255, int(v))) for v in rgb)
        hex_c = self._rgb_hex(self.base_rgb)
        self.color_preview.configure(
            fg_color=hex_c,
            text=hex_c.upper(),
            text_color="#000000" if sum(self.base_rgb) > 400 else "#ffffff",
        )
        self._persist_config()
        self.send_raw_rgb(self.base_rgb)
        self._update_footer()

    def on_color_pick(self):
        col = colorchooser.askcolor(color=self._rgb_hex(self.base_rgb), title="Pick color")
        if col and col[0]:
            self.set_base_color(col[0])

    def set_brightness_value(self, val: int):
        self.brightness = max(1, min(100, int(val)))
        self.bright_slider.set(self.brightness)
        self.bright_label.configure(text=f"Brightness: {self.brightness}%")
        self._persist_config()
        self.send_raw_rgb(self.base_rgb)

    def on_brightness_slide(self, val):
        self.brightness = max(1, min(100, int(val)))
        self.bright_label.configure(text=f"Brightness: {self.brightness}%")
        if self.client and self.client.is_connected:
            self._persist_config()
            self.send_raw_rgb(self.base_rgb)

    def apply_profile(self, name: str):
        prof = self.cfg.get("profiles", {}).get(name)
        if not prof:
            self.log_event(f"Profile not found: {name}")
            return
        self.audio_source_type.set(prof.get("source_type", "loopback"))
        if prof.get("app_name"):
            self.app_combo.set(prof["app_name"])
        self.audio_mode_var.set(prof.get("mode", "brightness"))
        self.sens_slider.set(float(prof.get("sensitivity", 4.5)))
        self.gate_slider.set(float(prof.get("noise_gate", 0.03)))
        self.decay_slider.set(float(prof.get("decay_rate", 0.72)))
        self.bass_only_var.set(bool(prof.get("bass_only", False)))
        if "rgb" in prof:
            self.set_base_color(tuple(prof["rgb"]))
        self._persist_config()
        self.log_event(f"Applied profile: {name}")
        self.set_status(f"Profile: {name}", ACCENT_CYAN)

    def save_current_profile(self):
        name = self.new_profile_entry.get().strip()
        if not name:
            return
        self.cfg.setdefault("profiles", {})[name] = {
            "source_type": self.audio_source_type.get(),
            "app_name": self.app_combo.get(),
            "mode": self.audio_mode_var.get(),
            "sensitivity": round(float(self.sens_slider.get()), 2),
            "noise_gate": round(float(self.gate_slider.get()), 3),
            "decay_rate": round(float(self.decay_slider.get()), 2),
            "bass_only": bool(self.bass_only_var.get()),
            "rgb": list(self.base_rgb),
        }
        names = list(self.cfg["profiles"].keys())
        self.profile_combo.configure(values=names)
        self.profile_combo.set(name)
        self.new_profile_entry.delete(0, "end")
        self._persist_config()
        self.log_event(f"Saved profile: {name}")

    def export_config(self):
        path = filedialog.asksaveasfilename(defaultextension=".json", filetypes=[("JSON", "*.json")])
        if path:
            self._persist_config()
            with open(path, "w", encoding="utf-8") as f:
                json.dump(self.cfg, f, ensure_ascii=False, indent=2)
            self.log_event(f"Exported config to {os.path.basename(path)}")

    def import_config(self):
        path = filedialog.askopenfilename(filetypes=[("JSON", "*.json")])
        if path:
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    self.cfg.update(data)
                    save_config(self.cfg)
                    if "profiles" in data:
                        self.profile_combo.configure(values=list(self.cfg["profiles"].keys()))
                    if "base_rgb" in data:
                        self.set_base_color(tuple(data["base_rgb"]))
                    self.log_event(f"Imported config from {os.path.basename(path)}")
            except Exception as e:
                messagebox.showerror("Import error", str(e))

    def _load_audio_devices(self):
        try:
            devs = sd.query_devices()
            items = []
            for idx, d in enumerate(devs):
                if d["max_input_channels"] > 0:
                    label = f"[{idx}] {d['name']}"
                    self.audio_devices_map[label] = idx
                    items.append(label)
            if items:
                self.audio_combo.configure(values=items)
                self.audio_combo.set(items[0])
            else:
                self.audio_combo.configure(values=["No mic"])
                self.audio_combo.set("No mic")
        except Exception as e:
            self.audio_combo.configure(values=[f"Audio error: {e}"])

    def _refresh_apps_list(self):
        if not HAS_PYCAW:
            self.app_combo.configure(values=["pycaw unavailable"])
            self.app_combo.set("pycaw unavailable")
            return
        names = set()
        try:
            comtypes.CoInitialize()
            sessions = AudioUtilities.GetAllSessions()
            for s in sessions:
                if s.Process:
                    try:
                        names.add(s.Process.name())
                    except Exception:
                        pass
        except Exception as e:
            names.add(f"Error: {e}")
        finally:
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass
        sorted_names = sorted(names) if names else ["No active audio apps"]
        self.app_combo.configure(values=sorted_names)
        last_app = self.cfg.get("last_app_name", "")
        if last_app in sorted_names:
            self.app_combo.set(last_app)
        else:
            self.app_combo.set(sorted_names[0])

    def _compute_samples_rms(self, samples: np.ndarray, samplerate: int = 44100) -> float:
        if self.bass_only_var.get():
            fft_vals = np.abs(np.fft.rfft(samples))
            freqs = np.fft.rfftfreq(len(samples), d=1.0 / samplerate)
            bass_mask = freqs <= 220.0
            if np.any(bass_mask):
                return float(np.sqrt(np.mean(np.square(fft_vals[bass_mask])))) / max(1.0, len(samples) * 0.25)
        return float(np.sqrt(np.mean(np.square(samples))))

    def _apply_audio_level(self, raw_level: float):
        gate = float(self.gate_slider.get())
        decay = float(self.decay_slider.get())
        if raw_level < gate:
            raw_level = 0.0
        self.smoothed_level = max(raw_level, self.smoothed_level * decay)
        level = max(0.0, min(1.0, self.smoothed_level))

        bar_color = ACCENT_PINK if level > 0.72 else ACCENT_CYAN
        self.root.after(0, lambda l=level, c=bar_color: (self.level_bar.set(l), self.level_bar.configure(progress_color=c)))

        if self.flash_active or not (self.client and self.client.is_connected):
            return

        if self.audio_mode_var.get() == "brightness":
            factor = max(0.05, level)
            rgb = tuple(int(c * factor) for c in self.base_rgb)
        else:
            if level < 0.35:
                rgb = (0, int(180 + level * 200), 255)
            elif level < 0.70:
                rgb = (int((level - 0.35) * 700), 42, 255)
            else:
                rgb = (255, 42, 133)

        pkt = encode_ble_rgb_packet(rgb, self.channel_order_var.get(), self.brightness)
        self._run_coro(self._write_cmd(pkt))

    def _loopback_worker(self):
        try:
            speaker = sc.default_speaker()
            mic = sc.get_microphone(id=str(speaker.name), include_loopback=True)
            sr = 48000
            with mic.recorder(samplerate=sr, channels=2, blocksize=2048) as rec:
                self.set_status(f"Loopback: {speaker.name}", ACCENT_GREEN)
                self.log_event(f"Started loopback on {speaker.name}")
                while not self.closing and self.audio_active and self.audio_source_type.get() == "loopback":
                    data = rec.record(numframes=2048)
                    now = time.time()
                    if now - self.last_audio_send < 0.085:
                        continue
                    self.last_audio_send = now
                    mono = np.mean(data, axis=1).astype(np.float32) if data.ndim > 1 else data.astype(np.float32)
                    rms = self._compute_samples_rms(mono, samplerate=sr)
                    sens = float(self.sens_slider.get())
                    self._apply_audio_level(min(1.0, rms * sens * 4.5))
        except Exception as e:
            self.set_status(f"Loopback error: {e}", ACCENT_PINK)
            self.log_event(f"Loopback error: {e}")

    def _app_audio_worker(self, target_name: str):
        try:
            comtypes.CoInitialize()
            self.set_status(f"App Audio: {target_name}", ACCENT_GREEN)
            self.log_event(f"Started app audio on {target_name}")
            while not self.closing and self.audio_active and self.audio_source_type.get() == "app":
                peak_max = 0.0
                sessions = AudioUtilities.GetAllSessions()
                for s in sessions:
                    if s.Process:
                        try:
                            if s.Process.name().lower() == target_name.lower():
                                meter = s._ctl.QueryInterface(IAudioMeterInformation)
                                val = float(meter.GetPeakValue())
                                if val > peak_max:
                                    peak_max = val
                        except Exception:
                            pass
                sens = float(self.sens_slider.get())
                raw_level = min(1.0, peak_max * (0.4 + sens * 0.25))
                self._apply_audio_level(raw_level)
                time.sleep(0.085)
        except Exception as e:
            self.set_status(f"App audio error: {e}", ACCENT_PINK)
            self.log_event(f"App audio error: {e}")
        finally:
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass

    def toggle_audio_external(self, on: bool):
        if on != self.audio_active:
            self.toggle_audio()

    def toggle_audio(self):
        if self.audio_active:
            self.audio_active = False
            if self.audio_stream:
                try:
                    self.audio_stream.stop()
                    self.audio_stream.close()
                except Exception:
                    pass
                self.audio_stream = None
            self.level_bar.set(0.0)
            self.audio_btn.configure(text="START AUDIO REACTIVE", fg_color=ACCENT_PURPLE)
            self.send_raw_rgb(self.base_rgb)
            self._update_footer()
            self.log_event("Audio reactive stopped")
            return

        src = self.audio_source_type.get()
        if src == "loopback":
            if not HAS_SOUNDCARD:
                messagebox.showerror("Loopback", "soundcard module is not available.")
                return
            self.audio_active = True
            self.audio_btn.configure(text="STOP AUDIO REACTIVE", fg_color=ACCENT_PINK)
            self._persist_config()
            self._update_footer()
            self.audio_worker_thread = threading.Thread(target=self._loopback_worker, daemon=True)
            self.audio_worker_thread.start()
            return

        if src == "app":
            if not HAS_PYCAW:
                messagebox.showerror("App Audio", "pycaw module is not available.")
                return
            target = self.app_combo.get()
            if not target or target.startswith(("No active", "pycaw ", "Error:")):
                messagebox.showwarning("App Audio", "Select a running audio app first (click Refresh).")
                return
            self.audio_active = True
            self.audio_btn.configure(text="STOP AUDIO REACTIVE", fg_color=ACCENT_PINK)
            self._persist_config()
            self._update_footer()
            self.audio_worker_thread = threading.Thread(target=self._app_audio_worker, args=(target,), daemon=True)
            self.audio_worker_thread.start()
            return

        choice = self.audio_combo.get()
        if choice not in self.audio_devices_map:
            messagebox.showwarning("Audio", "No audio input selected.")
            return

        dev_idx = self.audio_devices_map[choice]
        try:
            self.audio_active = True
            self.audio_stream = sd.InputStream(
                device=dev_idx,
                channels=1,
                samplerate=44100,
                blocksize=2048,
                callback=self._audio_callback,
            )
            self.audio_stream.start()
            self.audio_btn.configure(text="STOP AUDIO REACTIVE", fg_color=ACCENT_PINK)
            self._persist_config()
            self._update_footer()
            self.log_event(f"Started mic audio on device [{dev_idx}]")
        except Exception as e:
            self.audio_active = False
            messagebox.showerror("Audio error", str(e))

    def _audio_callback(self, indata, frames, time_info, status):
        if self.closing or not self.audio_active or self.audio_source_type.get() != "mic":
            return
        now = time.time()
        if now - self.last_audio_send < 0.085:
            return
        self.last_audio_send = now

        samples = indata[:, 0].astype(np.float32)
        rms = self._compute_samples_rms(samples, samplerate=44100)
        sens = float(self.sens_slider.get())
        raw_level = min(1.0, rms * sens * 8.0)
        self._apply_audio_level(raw_level)

    def toggle_http_server(self):
        if self.http_running:
            if self.http_server:
                self.http_server.shutdown()
                self.http_server.server_close()
                self.http_server = None
            self.http_running = False
            self.srv_btn.configure(text="Start API Server", fg_color=ACCENT_CYAN_DARK, text_color="#000000")
            self._update_footer()
            self.log_event("HTTP API stopped")
            return

        def serve():
            try:
                self.http_server = StreamHTTPServer((HTTP_HOST, HTTP_PORT), StreamRequestHandler, self)
                self.http_running = True
                self.root.after(0, lambda: self.srv_btn.configure(text="Stop API Server", fg_color="#16a34a", text_color="#ffffff"))
                self._update_footer()
                self.log_event(f"HTTP API listening on http://{HTTP_HOST}:{HTTP_PORT}")
                self.http_server.serve_forever()
            except Exception as e:
                self.http_running = False
                self.root.after(0, lambda: messagebox.showerror("HTTP API", str(e)))

        threading.Thread(target=serve, daemon=True).start()

    def enqueue_flash(self, rgb, times: int = 3):
        with self.flash_lock:
            self.flash_queue.append((tuple(rgb), int(times)))
            if self.flash_active:
                return
            self.flash_active = True
        self.log_event(f"Flash queued: {self._rgb_hex(rgb)} x{times}")
        threading.Thread(target=self._drain_flash_queue, daemon=True).start()

    def _drain_flash_queue(self):
        order = self.channel_order_var.get()
        try:
            while not self.closing:
                with self.flash_lock:
                    if not self.flash_queue:
                        self.flash_active = False
                        break
                    rgb, times = self.flash_queue.popleft()
                for _ in range(times):
                    self._run_coro(self._write_cmd(encode_ble_rgb_packet(rgb, order, self.brightness)))
                    time.sleep(0.22)
                    self._run_coro(self._write_cmd(encode_ble_rgb_packet((0, 0, 0), order, 100)))
                    time.sleep(0.18)
                self._run_coro(self._write_cmd(encode_ble_rgb_packet(self.base_rgb, order, self.brightness)))
        finally:
            with self.flash_lock:
                self.flash_active = False

    def on_close(self):
        self.closing = True
        self.audio_active = False
        self._persist_config()
        if self.audio_stream:
            try:
                self.audio_stream.stop()
                self.audio_stream.close()
            except Exception:
                pass
        if self.http_server:
            try:
                self.http_server.shutdown()
            except Exception:
                pass
        self.root.destroy()


if __name__ == "__main__":
    try:
        print(f"Starting ALS-009 LED Control {APP_VERSION}...")
        root = ctk.CTk()
        app = LEDStreamApp(root)
        root.protocol("WM_DELETE_WINDOW", app.on_close)
        root.mainloop()
    except Exception:
        err = traceback.format_exc()
        write_crash_log(err)
        print(err)
