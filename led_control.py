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

APP_VERSION = "v5.1-cyber-spectrum"
WRITE_UUID = "0000fff3-0000-1000-8000-00805f9b34fb"
HTTP_HOST = "127.0.0.1"
HTTP_PORT = 8765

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

CYBER_SPECTRUM = (
    (0, 240, 255),    # Grid Cyan
    (37, 99, 235),    # Deep Cobalt
    (124, 58, 237),   # Neon Purple
    (255, 42, 133),   # Vice Pink
    (239, 68, 68),    # Crimson
    (255, 170, 0),    # Amber
    (132, 255, 0),    # Acid Lime
)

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
    "audio_mode": "spectrum",
    "hue_shift_mode": "beat",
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
            "mode": "spectrum",
            "hue_shift_mode": "flow",
            "sensitivity": 5.0,
            "noise_gate": 0.02,
            "decay_rate": 0.70,
            "bass_only": False,
            "rgb": [0, 240, 255],
        },
        "Gaming / Loopback": {
            "source_type": "loopback",
            "app_name": "",
            "mode": "spectrum",
            "hue_shift_mode": "beat",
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
            "hue_shift_mode": "off",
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
    return tuple(max(0, min(255, int(h[i : i + 2], 16))) for i in (0, 2, 4))
  except ValueError:
    return (255, 255, 255)


def scale_rgb(rgb, brightness_pct: int):
  factor = max(0.0, min(1.0, brightness_pct / 100.0))
  return tuple(max(0, min(255, int(round(c * factor)))) for c in rgb)


def _lerp(a: float, b: float, t: float) -> float:
  return a + (b - a) * max(0.0, min(1.0, t))


def _lerp_rgb(c1, c2, t: float):
  return (
      int(round(_lerp(c1[0], c2[0], t))),
      int(round(_lerp(c1[1], c2[1], t))),
      int(round(_lerp(c1[2], c2[2], t))),
  )


def hsv_to_rgb(h: float, s: float = 1.0, v: float = 1.0):
  h = h % 1.0
  i = int(h * 6.0)
  f = (h * 6.0) - i
  p = v * (1.0 - s)
  q = v * (1.0 - f * s)
  t = v * (1.0 - (1.0 - f) * s)
  sectors = (
      (v, t, p),
      (q, v, p),
      (p, v, t),
      (p, q, v),
      (t, p, v),
      (v, p, q),
  )
  r, g, b = sectors[i % 6]
  return (int(round(r * 255)), int(round(g * 255)), int(round(b * 255)))


def encode_ble_rgb_packet(rgb, channel_order: str = "GRB", brightness_pct: int = 100) -> bytes:
  order = CHANNEL_ORDERS.get(channel_order.upper(), CHANNEL_ORDERS["GRB"])
  scaled = scale_rgb(rgb, brightness_pct)
  c1, c2, c3 = scaled[order[0]], scaled[order[1]], scaled[order[2]]
  return bytes([0x7E, 0x00, 0x05, 0x03, c1, c2, c3, 0x00, 0xEF])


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
          "audio_mode": app.audio_mode_var.get(),
          "hue_shift_mode": app.hue_shift_var.get(),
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
    self.root.geometry("980x690")
    self.root.minsize(920, 640)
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
    self.prev_raw_level = 0.0
    self.audio_hue = 0.52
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
    self.cfg["hue_shift_mode"] = self.hue_shift_var.get()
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

    audio_card = self._make_card(right_col, "3. AUDIO REACTIVE (SPECTRUM + MIC)")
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

    def _slider_row(parent, from_, to_, init_val, fmt_cb):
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

    self.sens_slider = _slider_row(audio_card, 1.0, 10.0, float(self.cfg.get("sensitivity", 4.5)), lambda v: f"Sens: {v:.1f}")
    self.gate_slider = _slider_row(audio_card, 0.0, 0.25, float(self.cfg.get("noise_gate", 0.03)), lambda v: f"Noise Gate: {v:.2f}")
    self.decay_slider = _slider_row(audio_card, 0.20, 0.95, float(self.cfg.get("decay_rate", 0.72)), lambda v: f"Smooth: {v:.2f}")

    mode_row = ctk.CTkFrame(audio_card, fg_color="transparent")
    mode_row.pack(fill="x", padx=12, pady=(4, 2))
    self.audio_mode_var = ctk.StringVar(value=self.cfg.get("audio_mode", "spectrum"))
    ctk.CTkRadioButton(mode_row, text="Pulse", variable=self.audio_mode_var, value="brightness", radiobutton_width=16, radiobutton_height=16, fg_color=ACCENT_CYAN).pack(side="left", padx=(0, 8))
    ctk.CTkRadioButton(mode_row, text="Ramp", variable=self.audio_mode_var, value="color", radiobutton_width=16, radiobutton_height=16, fg_color=ACCENT_CYAN).pack(side="left", padx=(0, 8))
    ctk.CTkRadioButton(mode_row, text="Spectrum", variable=self.audio_mode_var, value="spectrum", radiobutton_width=16, radiobutton_height=16, fg_color=ACCENT_PINK).pack(side="left", padx=(0, 8))
    self.bass_only_var = ctk.BooleanVar(value=bool(self.cfg.get("bass_only", False)))
    ctk.CTkCheckBox(mode_row, text="Bass ≤220Hz", variable=self.bass_only_var, checkbox_width=16, checkbox_height=16, fg_color=ACCENT_PINK).pack(side="left")

    hue_row = ctk.CTkFrame(audio_card, fg_color="transparent")
    hue_row.pack(fill="x", padx=12, pady=(2, 2))
    ctk.CTkLabel(hue_row, text="Color Shift:", font=ctk.CTkFont(size=11), text_color=TEXT_DIM).pack(side="left", padx=(0, 6))
    self.hue_shift_var = ctk.StringVar(value=self.cfg.get("hue_shift_mode", "beat"))
    ctk.CTkSegmentedButton(
        hue_row,
        values=["off", "beat", "flow"],
        variable=self.hue_shift_var,
        selected_color=ACCENT_PURPLE,
        command=lambda _v: self._persist_config(),
    ).pack(side="left", fill="x", expand=True)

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
    tab_prof = right_tabs
