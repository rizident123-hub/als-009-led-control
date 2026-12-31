import asyncio
import json
import os
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from tkinter import colorchooser, messagebox
from urllib.parse import parse_qs, urlparse

import customtkinter as ctk
import numpy as np
import sounddevice as sd
from bleak import BleakClient, BleakScanner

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
    "last_address": "",
    "last_name": "",
    "write_uuid": WRITE_UUID,
    "channel_order": "GRB",
    "base_rgb": [0, 200, 255],
    "brightness": 100,
    "audio_mode": "brightness",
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
                "connected": connected,
                "base_rgb": list(app.base_rgb),
                "brightness": app.brightness,
                "channel_order": app.channel_order_var.get(),
                "write_uuid": app.write_uuid,
                "audio_reactive": app.audio_active,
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
            self._send
