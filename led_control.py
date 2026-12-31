import asyncio
import json
import os
import sys
import threading
import time
import traceback
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from tkinter import colorchooser, messagebox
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
    import pycaw.pycaw as pycaw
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

APP_VERSION = "v4.1-dual-audio"
WRITE_UUID = "0000fff3-0000-1000-8000-00805f9b34fb"
HTTP_HOST = "127.0.0.1"
HTTP_PORT = 8765

CHANNEL_ORDERS = {
    "GRB": (1, 0, 2),
    "RGB": (0, 1, 2),
    "BRG": (2, 0, 1),
    "RBG": (0, 2, 1),
    "GBR": (1, 2, 0),
    "BGR": (2, 1, 0),
}

DEFAULT_CONFIG = {
    "version": APP_VERSION,
    "last_address": "",
    "last_name": "",
    "write_uuid": WRITE_UUID,
    "channel_order": "GRB",
    "base_rgb": [0, 200, 255],
    "brightness": 100,
    "audio_mode": "brightness",
    "audio_source_type": "loopback",
    "last_app_name": "",
    "sensitivity": 4.0,
    "bass_only": False,
    "presets": {
        "Neon": [0, 255, 220],
        "Stream": [147, 51, 234],
        "Warm": [255, 160, 60],
        "Red": [255, 0, 0],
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
                cfg.update({k: v for k, v in data.items() if k != "presets"})
                if isinstance(data.get("presets"), dict):
                    cfg["presets"].update(data["presets"])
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
            rgb = hex_to_rgb(params.get("hex", ["ffffff"])[0])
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

        if parsed.path == "/flash":
            rgb = hex_to_rgb(params.get("color", ["ff0000"])[0])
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

        self.root.title(f"ALS-009 LED Control - Stream Edition ({APP_VERSION})")
        self.root.geometry("520x890")
        self.root.resizable(False, False)

        self.loop = asyncio.new_event_loop()
        self.ble_thread = threading.Thread(target=self._run_loop, daemon=True)
        self.ble_thread.start()

        self.client = None
        self.devices = {}
        self.write_uuid = self.cfg.get("write_uuid", WRITE_UUID)
        self.base_rgb = tuple(self.cfg.get("base_rgb", [0, 200, 255]))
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

        self._build_ui()
        self._load_audio_devices()
        self._refresh_apps_list()

        if self.cfg.get("last_address"):
            self.set_status(f"Auto-connecting to {self.cfg['last_address']}...", "#60a5fa")
            self._run_coro(self._connect_device(self.cfg["last_address"], silent=True))

    def _run_loop(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def _run_coro(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def _persist_config(self):
        self.cfg["write_uuid"] = self.write_uuid
        self.cfg["channel_order"] = self.channel_order_var.get()
        self.cfg["base_rgb"] = list(self.base_rgb)
        self.cfg["brightness"] = int(self.brightness)
        self.cfg["audio_mode"] = self.audio_mode_var.get()
        self.cfg["audio_source_type"] = self.audio_source_type.get()
        self.cfg["last_app_name"] = self.app_combo.get()
        self.cfg["sensitivity"] = float(self.sens_slider.get())
        self.cfg["bass_only"] = bool(self.bass_only_var.get())
        save_config(self.cfg)

    def _build_ui(self):
        pad = {"padx": 14, "pady": 5}

        ctk.CTkLabel(
            self.root,
            text=f"ALS-009 - Stream Edition ({APP_VERSION})",
            font=ctk.CTkFont(size=19, weight="bold"),
        ).pack(pady=(12, 2))

        self.status_label = ctk.CTkLabel(
            self.root,
            text="Status: Disconnected",
            text_color="#9ca3af",
            font=ctk.CTkFont(size=12),
        )
        self.status_label.pack(pady=(0, 6))

        # 1. Bluetooth
        ble_frame = ctk.CTkFrame(self.root)
        ble_frame.pack(fill="x", **pad)
        ctk.CTkLabel(ble_frame, text="1. Bluetooth & Diagnostics", font=ctk.CTkFont(weight="bold")).pack(anchor="w", padx=12, pady=(8, 4))

        scan_row = ctk.CTkFrame(ble_frame, fg_color="transparent")
        scan_row.pack(fill="x", padx=12, pady=3)
        self.scan_btn = ctk.CTkButton(scan_row, text="Scan", width=95, command=self.on_scan)
        self.scan_btn.pack(side="left", padx=(0, 6))
        self.connect_btn = ctk.CTkButton(scan_row, text="Connect", width=115, fg_color="#0284c7", command=self.on_connect)
        self.connect_btn.pack(side="left", padx=(0, 6))
        self.gatt_btn = ctk.CTkButton(scan_row, text="Scan UUIDs", width=110, fg_color="#475569", command=self.on_scan_uuids)
        self.gatt_btn.pack(side="left")

        default_dev = [f"{self.cfg['last_name']} ({self.cfg['last_address']})"] if self.cfg.get("last_address") else ["Click Scan"]
        self.device_combo = ctk.CTkComboBox(ble_frame, values=default_dev, width=465)
        self.device_combo.set(default_dev[0])
        self.device_combo.pack(padx=12, pady=4)

        uuid_row = ctk.CTkFrame(ble_frame, fg_color="transparent")
        uuid_row.pack(fill="x", padx=12, pady=(2, 8))
        ctk.CTkLabel(uuid_row, text="Write UUID:").pack(side="left", padx=(0, 6))
        self.uuid_entry = ctk.CTkEntry(uuid_row, width=330)
        self.uuid_entry.insert(0, self.write_uuid)
        self.uuid_entry.pack(side="left", padx=(0, 6))
        ctk.CTkButton(uuid_row, text="Apply", width=60, command=self.on_apply_uuid).pack(side="left")

        # 2. Color & Sync
        ctrl_frame = ctk.CTkFrame(self.root)
        ctrl_frame.pack(fill="x", **pad)
        ctk.CTkLabel(ctrl_frame, text="2. Color & Channel Sync", font=ctk.CTkFont(weight="bold")).pack(anchor="w", padx=12, pady=(8, 4))

        pwr_row = ctk.CTkFrame(ctrl_frame, fg_color="transparent")
        pwr_row.pack(fill="x", padx=12, pady=3)
        ctk.CTkButton(pwr_row, text="ON", width=85, fg_color="#16a34a", hover_color="#15803d", command=lambda: self.send_power(True)).pack(side="left", padx=(0, 6))
        ctk.CTkButton(pwr_row, text="OFF", width=85, fg_color="#dc2626", hover_color="#b91c1c", command=lambda: self.send_power(False)).pack(side="left", padx=(0, 6))
        ctk.CTkButton(pwr_row, text="Palette", width=95, command=self.on_color_pick).pack(side="left", padx=(0, 6))
        self.color_preview = ctk.CTkLabel(pwr_row, text="RGB", width=85, corner_radius=6, fg_color=self._rgb_hex(self.base_rgb))
        self.color_preview.pack(side="left")

        preset_row = ctk.CTkFrame(ctrl_frame, fg_color="transparent")
        preset_row.pack(fill="x", padx=12, pady=5)
        presets = self.cfg.get("presets", DEFAULT_CONFIG["presets"])
        for name, rgb in list(presets.items())[:4]:
            rgb_t = tuple(rgb)
            ctk.CTkButton(
                preset_row,
                text=name,
                width=108,
                height=28,
                fg_color=self._rgb_hex(rgb_t),
                text_color="#000000" if sum(rgb_t) > 480 else "#ffffff",
                command=lambda c=rgb_t: self.set_base_color(c),
            ).pack(side="left", padx=2)

        order_row = ctk.CTkFrame(ctrl_frame, fg_color="transparent")
        order_row.pack(fill="x", padx=12, pady=3)
        ctk.CTkLabel(order_row, text="Wiring order:").pack(side="left", padx=(0, 8))
        self.channel_order_var = ctk.StringVar(value=self.cfg.get("channel_order", "GRB"))
        self.order_menu = ctk.CTkSegmentedButton(
            order_row,
            values=list(CHANNEL_ORDERS.keys()),
            variable=self.channel_order_var,
            command=self.on_order_change,
        )
        self.order_menu.pack(side="left", fill="x", expand=True)

        calib_row = ctk.CTkFrame(ctrl_frame, fg_color="transparent")
        calib_row.pack(fill="x", padx=12, pady=3)
        ctk.CTkButton(calib_row, text="Test R", width=70, fg_color="#dc2626", command=lambda: self.send_raw_rgb((255, 0, 0))).pack(side="left", padx=(0, 6))
        ctk.CTkButton(calib_row, text="Test G", width=70, fg_color="#16a34a", command=lambda: self.send_raw_rgb((0, 255, 0))).pack(side="left", padx=(0, 6))
        ctk.CTkButton(calib_row, text="Test B", width=70, fg_color="#2563eb", command=lambda: self.send_raw_rgb((0, 0, 255))).pack(side="left", padx=(0, 6))
        ctk.CTkButton(calib_row, text="Restore Base", width=110, command=lambda: self.set_base_color(self.base_rgb)).pack(side="left")

        self.bright_label = ctk.CTkLabel(ctrl_frame, text=f"Brightness: {self.brightness}%")
        self.bright_label.pack(anchor="w", padx=12, pady=(2, 0))
        self.bright_slider = ctk.CTkSlider(ctrl_frame, from_=1, to=100, command=self.on_brightness_slide)
        self.bright_slider.set(self.brightness)
        self.bright_slider.pack(fill="x", padx=12, pady=(2, 8))

        # 3. Audio Reactive (3 modes: Loopback, Specific App, Mic/Cable)
        audio_frame = ctk.CTkFrame(self.root)
        audio_frame.pack(fill="x", **pad)
        ctk.CTkLabel(audio_frame, text="3. Audio Reactive (2 System Variants + Mic)", font=ctk.CTkFont(weight="bold")).pack(anchor="w", padx=12, pady=(8, 4))

        src_row = ctk.CTkFrame(audio_frame, fg_color="transparent")
        src_row.pack(fill="x", padx=12, pady=2)
        self.audio_source_type = ctk.StringVar(value=self.cfg.get("audio_source_type", "loopback"))
        ctk.CTkRadioButton(src_row, text="Desktop Audio (Loopback)", variable=self.audio_source_type, value="loopback").pack(side="left", padx=(0, 10))
        ctk.CTkRadioButton(src_row, text="Specific App (pycaw)", variable=self.audio_source_type, value="app").pack(side="left", padx=(0, 10))
        ctk.CTkRadioButton(src_row, text="Mic / Cable", variable=self.audio_source_type, value="mic").pack(side="left")

        self.audio_combo = ctk.CTkComboBox(audio_frame, values=["Loading..."], width=465)
        self.audio_combo.pack(padx=12, pady=3)

        app_row = ctk.CTkFrame(audio_frame, fg_color="transparent")
        app_row.pack(fill="x", padx=12, pady=3)
        self.app_combo = ctk.CTkComboBox(app_row, values=["Spotify.exe"], width=355)
        self.app_combo.pack(side="left", padx=(0, 6))
        ctk.CTkButton(app_row, text="Refresh Apps", width=100, command=self._refresh_apps_list).pack(side="left")

        sens_row = ctk.CTkFrame(audio_frame, fg_color="transparent")
        sens_row.pack(fill="x", padx=12, pady=2)
        ctk.CTkLabel(sens_row, text="Sensitivity:").pack(side="left")
        self.sens_slider = ctk.CTkSlider(sens_row, from_=1, to=10, width=320)
        self.sens_slider.set(float(self.cfg.get("sensitivity", 4.0)))
        self.sens_slider.pack(side="left", padx=10)

        mode_row = ctk.CTkFrame(audio_frame, fg_color="transparent")
        mode_row.pack(fill="x", padx=12, pady=3)
        self.audio_mode_var = ctk.StringVar(value=self.cfg.get("audio_mode", "brightness"))
        ctk.CTkRadioButton(mode_row, text="Brightness pulse", variable=self.audio_mode_var, value="brightness").pack(side="left", padx=(0, 10))
        ctk.CTkRadioButton(mode_row, text="Volume color", variable=self.audio_mode_var, value="color").pack(side="left", padx=(0, 10))
        self.bass_only_var = ctk.BooleanVar(value=bool(self.cfg.get("bass_only", False)))
        ctk.CTkCheckBox(mode_row, text="Bass filter", variable=self.bass_only_var).pack(side="left")

        self.audio_btn = ctk.CTkButton(audio_frame, text="Start Audio Reactive", fg_color="#7c3aed", hover_color="#6d28d9", command=self.toggle_audio)
        self.audio_btn.pack(fill="x", padx=12, pady=(4, 4))

        self.level_bar = ctk.CTkProgressBar(audio_frame, width=465)
        self.level_bar.set(0.0)
        self.level_bar.pack(padx=12, pady=(2, 4))

        diag_txt = f"Modules: pycaw={'OK' if HAS_PYCAW else 'NO'} | soundcard={'OK' if HAS_SOUNDCARD else 'NO'}"
        self.audio_diag_label = ctk.CTkLabel(audio_frame, text=diag_txt, text_color="#9ca3af", font=ctk.CTkFont(size=11))
        self.audio_diag_label.pack(anchor="w", padx=12, pady=(0, 6))

        # 4. Stream HTTP API
        stream_frame = ctk.CTkFrame(self.root)
        stream_frame.pack(fill="x", **pad)
        ctk.CTkLabel(stream_frame, text="4. Stream HTTP API & Alert Queue", font=ctk.CTkFont(weight="bold")).pack(anchor="w", padx=12, pady=(8, 4))

        srv_row = ctk.CTkFrame(stream_frame, fg_color="transparent")
        srv_row.pack(fill="x", padx=12, pady=3)
        self.srv_btn = ctk.CTkButton(srv_row, text="Start API Server", width=190, command=self.toggle_http_server)
        self.srv_btn.pack(side="left", padx=(0, 8))
        ctk.CTkButton(srv_row, text="Test Flash (Queue)", width=180, fg_color="#ea580c", hover_color="#c2410c", command=lambda: self.enqueue_flash((255, 0, 0), 3)).pack(side="left")

        ctk.CTkLabel(
            stream_frame,
            text=f"http://{HTTP_HOST}:{HTTP_PORT}/flash?color=ff0000&times=3",
            text_color="#9ca3af",
            font=ctk.CTkFont(size=11),
        ).pack(anchor="w", padx=12, pady=(2, 8))

    @staticmethod
    def _rgb_hex(rgb):
        return "#{:02x}{:02x}{:02x}".format(*[max(0, min(255, int(v))) for v in rgb])

    def set_status(self, text: str, color: str = "#d1d5db"):
        if not self.closing:
            self.root.after(0, lambda: self.status_label.configure(text=f"Status: {text}", text_color=color))

    def on_apply_uuid(self):
        val = self.uuid_entry.get().strip()
        if val:
            self.write_uuid = val
            self._persist_config()
            self.set_status(f"UUID updated: {val[:8]}...", "#4ade80")

    def on_order_change(self, _value):
        self._persist_config()
        self.send_raw_rgb(self.base_rgb)

    def on_scan(self):
        self.set_status("Scanning BLE...", "#60a5fa")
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
                    self.set_status(f"Found: {len(items)}", "#4ade80")
                else:
                    self.device_combo.configure(values=["No devices"])
                    self.device_combo.set("No devices")
                    self.set_status("No devices", "#f87171")
                self.scan_btn.configure(state="normal")

            self.root.after(0, update)
        except Exception as e:
            self.set_status(f"Scan error: {e}", "#f87171")
            self.root.after(0, lambda: self.scan_btn.configure(state="normal"))

    def on_connect(self):
        choice = self.device_combo.get()
        if choice in self.devices:
            name, addr = self.devices[choice]
            self.cfg["last_name"] = name
        else:
            addr = self.cfg.get("last_address", "")
        if not addr:
            messagebox.showwarning("Warning", "Scan and select a device first.")
            return
        self.set_status("Connecting...", "#60a5fa")
        self._run_coro(self._connect_device(addr, silent=False))

    async def _connect_device(self, address: str, silent: bool = False):
        try:
            if self.client and self.client.is_connected:
                await self.client.disconnect()
            self.client = BleakClient(address)
            await self.client.connect()
            self.cfg["last_address"] = address
            self._persist_config()
            self.set_status(f"Connected ({address})", "#4ade80")
            await self._write_cmd(encode_ble_rgb_packet(self.base_rgb, self.channel_order_var.get(), self.brightness))
        except Exception as e:
            if not silent:
                self.set_status(f"Connect error: {e}", "#f87171")
            else:
                self.set_status("Auto-connect skipped (click Scan)", "#9ca3af")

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
            self.set_status(f"GATT error: {e}", "#f87171")

    async def _write_cmd(self, data: bytes):
        if self.client and self.client.is_connected:
            try:
                await self.client.write_gatt_char(self.write_uuid, data, response=False)
            except Exception as e:
                self.set_status(f"Write error: {e}", "#f87171")

    def send_power(self, on: bool):
        cmd = bytes([0x7e, 0x00, 0x04, 0xf0 if on else 0x00, 0x00, 0x01 if on else 0x00, 0xff, 0x00, 0xef])
        self._run_coro(self._write_cmd(cmd))

    def send_raw_rgb(self, rgb):
        pkt = encode_ble_rgb_packet(rgb, self.channel_order_var.get(), self.brightness)
        self._run_coro(self._write_cmd(pkt))

    def set_base_color(self, rgb):
        self.base_rgb = tuple(max(0, min(255, int(v))) for v in rgb)
        self.color_preview.configure(
            fg_color=self._rgb_hex(self.base_rgb),
            text_color="#000000" if sum(self.base_rgb) > 480 else "#ffffff",
        )
        self._persist_config()
        self.send_raw_rgb(self.base_rgb)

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
        self.smoothed_level = max(raw_level, self.smoothed_level * 0.72)
        level = max(0.0, min(1.0, self.smoothed_level))
        self.root.after(0, lambda l=level: self.level_bar.set(l))

        if self.flash_active or not (self.client and self.client.is_connected):
            return

        if self.audio_mode_var.get() == "brightness":
            factor = max(0.05, level)
            rgb = tuple(int(c * factor) for c in self.base_rgb)
        else:
            if level < 0.35:
                rgb = (0, int(100 + level * 400), 255)
            elif level < 0.7:
                rgb = (int((level - 0.35) * 700), 40, 255)
            else:
                rgb = (255, int(max(0, (1.0 - level) * 180)), 40)

        pkt = encode_ble_rgb_packet(rgb, self.channel_order_var.get(), self.brightness)
        self._run_coro(self._write_cmd(pkt))

    def _loopback_worker(self):
        try:
            speaker = sc.default_speaker()
            mic = sc.get_microphone(id=str(speaker.name), include_loopback=True)
            sr = 48000
            with mic.recorder(samplerate=sr, channels=2, blocksize=2048) as rec:
                self.set_status(f"Loopback: {speaker.name}", "#4ade80")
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
            self.set_status(f"Loopback error: {e}", "#f87171")
            self.root.after(0, lambda err=str(e): self.audio_diag_label.configure(text=f"Loopback err: {err}", text_color="#f87171"))

    def _app_audio_worker(self, target_name: str):
        try:
            comtypes.CoInitialize()
            self.set_status(f"App Audio: {target_name}", "#4ade80")
            while not self.closing and self.audio_active and self.audio_source_type.get() == "app":
                peak_max = 0.0
                found_sessions = 0
                last_err = ""
                sessions = AudioUtilities.GetAllSessions()
                for s in sessions:
                    if s.Process:
                        try:
                            pname = s.Process.name()
                            if pname.lower() == target_name.lower():
                                found_sessions += 1
                                meter = s._ctl.QueryInterface(IAudioMeterInformation)
                                val = float(meter.GetPeakValue())
                                if val > peak_max:
                                    peak_max = val
                        except Exception as inner_e:
                            last_err = str(inner_e)
                if found_sessions == 0 and last_err:
                    self.root.after(0, lambda err=last_err: self.audio_diag_label.configure(text=f"App err: {err}", text_color="#f87171"))
                sens = float(self.sens_slider.get())
                raw_level = min(1.0, peak_max * (0.4 + sens * 0.25))
                self._apply_audio_level(raw_level)
                time.sleep(0.085)
        except Exception as e:
            self.set_status(f"App audio error: {e}", "#f87171")
            self.root.after(0, lambda err=str(e): self.audio_diag_label.configure(text=f"App err: {err}", text_color="#f87171"))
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
            self.audio_btn.configure(text="Start Audio Reactive", fg_color="#7c3aed")
            self.send_raw_rgb(self.base_rgb)
            return

        src = self.audio_source_type.get()
        if src == "loopback":
            if not HAS_SOUNDCARD:
                messagebox.showerror("Loopback", "soundcard module is not available in this build.")
                return
            self.audio_active = True
            self.audio_btn.configure(text="Stop Audio Reactive", fg_color="#dc2626")
            self._persist_config()
            self.audio_worker_thread = threading.Thread(target=self._loopback_worker, daemon=True)
            self.audio_worker_thread.start()
            return

        if src == "app":
            if not HAS_PYCAW:
                messagebox.showerror("App Audio", "pycaw is not available in this build.")
                return
            target = self.app_combo.get()
            if not target or target.startswith(("No active", "pycaw ", "Error:")):
                messagebox.showwarning("App Audio", "Select a running audio app first (click Refresh Apps).")
                return
            self.audio_active = True
            self.audio_btn.configure(text="Stop Audio Reactive", fg_color="#dc2626")
            self._persist_config()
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
            self.audio_btn.configure(text="Stop Audio Reactive", fg_color="#dc2626")
            self._persist_config()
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
            self.srv_btn.configure(text="Start API Server", fg_color=["#3b8ed0", "#1f6aa5"])
            return

        def serve():
            try:
                self.http_server = StreamHTTPServer((HTTP_HOST, HTTP_PORT), StreamRequestHandler, self)
                self.http_running = True
                self.root.after(0, lambda: self.srv_btn.configure(text="Stop API Server", fg_color="#16a34a"))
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
