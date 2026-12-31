import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import customtkinter as ctk
import numpy as np
import sounddevice as sd
from bleak import BleakClient, BleakScanner
from tkinter import colorchooser, messagebox

# Стандартний UUID для ELK-BLEDOM / ALS-009
WRITE_UUID = "0000fff3-0000-1000-8000-00805f9b34fb"
HTTP_HOST = "127.0.0.1"
HTTP_PORT = 8765

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")


def hex_to_rgb(hex_str: str):
    h = hex_str.lstrip("#")
    if len(h) != 6:
        return (255, 255, 255)
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


class StreamHTTPServer(ThreadingHTTPServer):
    def __init__(self, server_address, RequestHandlerClass, app_ref):
        super().__init__(server_address, RequestHandlerClass)
        self.app_ref = app_ref


class StreamRequestHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return  # Вимикаємо спам у консоль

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
                "rgb": app.current_rgb,
                "brightness": app.brightness,
                "audio_reactive": app.audio_active,
            })
            return

        if parsed.path == "/power":
            state = params.get("on", ["1"])[0]
            app.root.after(0, lambda: app.send_power(state == "1"))
            self._send_json(200, {"ok": True, "power": state == "1"})
            return

        if parsed.path == "/color":
            hex_val = params.get("hex", ["ffffff"])[0]
            rgb = hex_to_rgb(hex_val)
            app.root.after(0, lambda: app.set_color_rgb(rgb))
            self._send_json(200, {"ok": True, "rgb": rgb})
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
            state = params.get("on", ["1"])[0]
            on = state == "1"
            app.root.after(0, lambda: app.toggle_audio_external(on))
            self._send_json(200, {"ok": True, "audio_reactive": on})
            return

        if parsed.path == "/flash":
            hex_val = params.get("color", ["ff0000"])[0]
            try:
                times = max(1, min(10, int(params.get("times", ["3"])[0])))
            except ValueError:
                times = 3
            rgb = hex_to_rgb(hex_val)
            app.trigger_flash(rgb, times)
            self._send_json(200, {"ok": True, "flash": hex_val, "times": times})
            return

        self._send_json(404, {"ok": False, "error": "Unknown endpoint"})


class LEDStreamApp:
    def __init__(self, root: ctk.CTk):
        self.root = root
        self.root.title("ALS-009 LED Control — Stream Edition")
        self.root.geometry("460x700")
        self.root.resizable(False, False)

        # Asyncio loop для BLE
        self.loop = asyncio.new_event_loop()
        self.ble_thread = threading.Thread(target=self._run_loop, daemon=True)
        self.ble_thread.start()

        self.client = None
        self.devices = {}
        self.current_rgb = (0, 200, 255)
        self.brightness = 100
        self.grb_mode = ctk.BooleanVar(value=True)
        self.audio_active = False
        self.audio_stream = None
        self.last_audio_send = 0.0
        self.audio_mode_var = ctk.StringVar(value="brightness")
        self.http_server = None
        self.http_running = False
        self.audio_devices_map = {}

        self._build_ui()
        self._load_audio_devices()

    def _run_loop(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def _run_coro(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def _build_ui(self):
        pad = {"padx": 16, "pady": 6}

        # Заголовок
        header = ctk.CTkLabel(
            self.root,
            text="ALS-009 • Stream Edition",
            font=ctk.CTkFont(size=20, weight="bold"),
        )
        header.pack(pady=(14, 2))

        self.status_label = ctk.CTkLabel(
            self.root,
            text="Статус: Не підключено",
            text_color="#9ca3af",
            font=ctk.CTkFont(size=12),
        )
        self.status_label.pack(pady=(0, 8))

        # --- Секція 1: Bluetooth ---
        ble_frame = ctk.CTkFrame(self.root)
        ble_frame.pack(fill="x", **pad)

        ctk.CTkLabel(ble_frame, text="1. Bluetooth-підключення", font=ctk.CTkFont(weight="bold")).pack(anchor="w", padx=12, pady=(8, 4))

        scan_row = ctk.CTkFrame(ble_frame, fg_color="transparent")
        scan_row.pack(fill="x", padx=12, pady=4)
        self.scan_btn = ctk.CTkButton(scan_row, text="Сканувати", width=120, command=self.on_scan)
        self.scan_btn.pack(side="left", padx=(0, 8))
        self.connect_btn = ctk.CTkButton(scan_row, text="Підключитися", width=140, fg_color="#0284c7", command=self.on_connect)
        self.connect_btn.pack(side="left")

        self.device_combo = ctk.CTkComboBox(ble_frame, values=["Натисни «Сканувати»"], width=400)
        self.device_combo.pack(padx=12, pady=(4, 10))

        # --- Секція 2: Колір та яскравість ---
        ctrl_frame = ctk.CTkFrame(self.root)
        ctrl_frame.pack(fill="x", **pad)

        ctk.CTkLabel(ctrl_frame, text="2. Колір і яскравість", font=ctk.CTkFont(weight="bold")).pack(anchor="w", padx=12, pady=(8, 4))

        pwr_row = ctk.CTkFrame(ctrl_frame, fg_color="transparent")
        pwr_row.pack(fill="x", padx=12, pady=4)
        ctk.CTkButton(pwr_row, text="УВІМК", width=110, fg_color="#16a34a", hover_color="#15803d", command=lambda: self.send_power(True)).pack(side="left", padx=(0, 8))
        ctk.CTkButton(pwr_row, text="ВИМК", width=110, fg_color="#dc2626", hover_color="#b91c1c", command=lambda: self.send_power(False)).pack(side="left", padx=(0, 8))
        ctk.CTkButton(pwr_row, text="Палітра", width=110, command=self.on_color_pick).pack(side="left")

        preset_row = ctk.CTkFrame(ctrl_frame, fg_color="transparent")
        preset_row.pack(fill="x", padx=12, pady=6)
        presets = [
            ("Неон", (0, 255, 220), "#0891b2"),
            ("Стрім", (147, 51, 234), "#7e22ce"),
            ("Теплий", (255, 160, 60), "#d97706"),
            ("Червоний", (255, 0, 0), "#dc2626"),
        ]
        for name, rgb, btn_col in presets:
            ctk.CTkButton(
                preset_row,
                text=name,
                width=92,
                height=28,
                fg_color=btn_col,
                command=lambda c=rgb: self.set_color_rgb(c),
            ).pack(side="left", padx=3)

        ctk.CTkLabel(ctrl_frame, text="Яскравість").pack(anchor="w", padx=12, pady=(4, 0))
        self.bright_slider = ctk.CTkSlider(ctrl_frame, from_=1, to=100, command=self.on_brightness_slide)
        self.bright_slider.set(100)
        self.bright_slider.pack(fill="x", padx=12, pady=(2, 6))

        ctk.CTkCheckBox(ctrl_frame, text="Режим GRB (для контролера ALS-009)", variable=self.grb_mode).pack(anchor="w", padx=12, pady=(0, 10))

        # --- Секція 3: Звук / Мікрофон ---
        audio_frame = ctk.CTkFrame(self.root)
        audio_frame.pack(fill="x", **pad)

        ctk.CTkLabel(audio_frame, text="3. Реакція на мікрофон / звук ПК", font=ctk.CTkFont(weight="bold")).pack(anchor="w", padx=12, pady=(8, 4))

        self.audio_combo = ctk.CTkComboBox(audio_frame, values=["Пошук пристроїв..."], width=400)
        self.audio_combo.pack(padx=12, pady=4)

        sens_row = ctk.CTkFrame(audio_frame, fg_color="transparent")
        sens_row.pack(fill="x", padx=12, pady=2)
        ctk.CTkLabel(sens_row, text="Чутливість:").pack(side="left")
        self.sens_slider = ctk.CTkSlider(sens_row, from_=1, to=10, width=260)
        self.sens_slider.set(4)
        self.sens_slider.pack(side="left", padx=10)

        mode_row = ctk.CTkFrame(audio_frame, fg_color="transparent")
        mode_row.pack(fill="x", padx=12, pady=4)
        ctk.CTkRadioButton(mode_row, text="Пульсація яскравості", variable=self.audio_mode_var, value="brightness").pack(side="left", padx=(0, 12))
        ctk.CTkRadioButton(mode_row, text="Колір від гучності", variable=self.audio_mode_var, value="color").pack(side="left")

        self.audio_btn = ctk.CTkButton(audio_frame, text="Увімкнути реакцію на звук", fg_color="#7c3aed", hover_color="#6d28d9", command=self.toggle_audio)
        self.audio_btn.pack(fill="x", padx=12, pady=(4, 10))

        # --- Секція 4: Інтеграція зі стрімом ---
        stream_frame = ctk.CTkFrame(self.root)
        stream_frame.pack(fill="x", **pad)

        ctk.CTkLabel(stream_frame, text="4. Стрім / OBS / Донати (HTTP API)", font=ctk.CTkFont(weight="bold")).pack(anchor="w", padx=12, pady=(8, 4))

        srv_row = ctk.CTkFrame(stream_frame, fg_color="transparent")
        srv_row.pack(fill="x", padx=12, pady=4)
        self.srv_btn = ctk.CTkButton(srv_row, text="Запустити API-сервер", width=190, command=self.toggle_http_server)
        self.srv_btn.pack(side="left", padx=(0, 8))
        ctk.CTkButton(srv_row, text="Тест: Блимнути (Донат)", width=180, fg_color="#ea580c", hover_color="#c2410c", command=lambda: self.trigger_flash((255, 0, 0), 3)).pack(side="left")

        self.srv_info = ctk.CTkLabel(
            stream_frame,
            text=f"Адреса: http://{HTTP_HOST}:{HTTP_PORT}/flash?color=ff0000&times=3",
            text_color="#9ca3af",
            font=ctk.CTkFont(size=11),
        )
        self.srv_info.pack(anchor="w", padx=12, pady=(2, 10))

    # --- Bluetooth ---
    def set_status(self, text: str, color: str = "#d1d5db"):
        self.root.after(0, lambda: self.status_label.configure(text=f"Статус: {text}", text_color=color))

    def on_scan(self):
        self.set_status("Сканування Bluetooth...", "#60a5fa")
        self.scan_btn.configure(state="disabled")
        self._run_coro(self._scan_devices())

    async def _scan_devices(self):
        try:
            found = await BleakScanner.discover(timeout=5.0)
            self.devices.clear()
            items = []
            for d in found:
                name = d.name or "Без назви"
                label = f"{name} ({d.address})"
                self.devices[label] = d.address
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
                    self.set_status(f"Знайдено пристроїв: {len(items)}", "#4ade80")
                else:
                    self.device_combo.configure(values=["Нічого не знайдено"])
                    self.device_combo.set("Нічого не знайдено")
                    self.set_status("Пристрої не знайдено", "#f87171")
                self.scan_btn.configure(state="normal")

            self.root.after(0, update)
        except Exception as e:
            self.set_status(f"Помилка сканування: {e}", "#f87171")
            self.root.after(0, lambda: self.scan_btn.configure(state="normal"))

    def on_connect(self):
        choice = self.device_combo.get()
        if choice not in self.devices:
            messagebox.showwarning("Увага", "Спочатку проскануй і вибери стрічку зі списку!")
            return
        addr = self.devices[choice]
        self.set_status("Підключення...", "#60a5fa")
        self._run_coro(self._connect_device(addr))

    async def _connect_device(self, address: str):
        try:
            if self.client and self.client.is_connected:
                await self.client.disconnect()
            self.client = BleakClient(address)
            await self.client.connect()
            self.set_status("Підключено!", "#4ade80")
        except Exception as e:
            self.set_status(f"Помилка підключення: {e}", "#f87171")

    async def _write_cmd(self, data: bytes):
        if self.client and self.client.is_connected:
            try:
                await self.client.write_gatt_char(WRITE_UUID, data, response=False)
            except Exception as e:
                self.set_status(f"Помилка відправки: {e}", "#f87171")

    def _rgb_to_cmd(self, r: int, g: int, b: int) -> bytes:
        if self.grb_mode.get():
            c1, c2, c3 = g, r, b
        else:
            c1, c2, c3 = r, g, b
        return bytes([0x7e, 0x00, 0x05, 0x03, c1, c2, c3, 0x00, 0xef])

    def send_power(self, on: bool):
        if on:
            cmd = bytes([0x7e, 0x00, 0x04, 0xf0, 0x00, 0x01, 0xff, 0x00, 0xef])
        else:
            cmd = bytes([0x7e, 0x00, 0x04, 0x00, 0x00, 0x00, 0xff, 0x00, 0xef])
        self._run_coro(self._write_cmd(cmd))

    def set_color_rgb(self, rgb):
        r, g, b = [max(0, min(255, int(v))) for v in rgb]
        self.current_rgb = (r, g, b)
        self._run_coro(self._write_cmd(self._rgb_to_cmd(r, g, b)))

    def on_color_pick(self):
        col = colorchooser.askcolor(title="Вибери колір")
        if col and col[0]:
            self.set_color_rgb(col[0])

    def set_brightness_value(self, val: int):
        self.brightness = max(1, min(100, int(val)))
        self.bright_slider.set(self.brightness)
        cmd = bytes([0x7e, 0x00, 0x01, self.brightness, 0x00, 0x00, 0x00, 0x00, 0xef])
        self._run_coro(self._write_cmd(cmd))

    def on_brightness_slide(self, val):
        if self.client and self.client.is_connected:
            self.brightness = int(val)
            cmd = bytes([0x7e, 0x00, 0x01, self.brightness, 0x00, 0x00, 0x00, 0x00, 0xef])
            self._run_coro(self._write_cmd(cmd))

    # --- Audio Reactive ---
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
                self.audio_combo.configure(values=["Мікрофон не знайдено"])
                self.audio_combo.set("Мікрофон не знайдено")
        except Exception as e:
            self.audio_combo.configure(values=[f"Помилка аудіо: {e}"])

    def toggle_audio_external(self, on: bool):
        if on and not self.audio_active:
            self.toggle_audio()
        elif not on and self.audio_active:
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
            self.audio_btn.configure(text="Увімкнути реакцію на звук", fg_color="#7c3aed")
            self.set_color_rgb(self.current_rgb)
            return

        choice = self.audio_combo.get()
        if choice not in self.audio_devices_map:
            messagebox.showwarning("Аудіо", "Не знайдено доступного аудіовходу!")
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
            self.audio_btn.configure(text="Зупинити реакцію на звук", fg_color="#dc2626")
        except Exception as e:
            self.audio_active = False
            messagebox.showerror("Помилка аудіо", f"Не вдалося запустити захоплення звуку: {e}")

    def _audio_callback(self, indata, frames, time_info, status):
        if not self.audio_active or not (self.client and self.client.is_connected):
            return
        now = time.time()
        # Оптимально для BLE: ~10 пакетів/сек
        if now - self.last_audio_send < 0.095:
            return
        self.last_audio_send = now

        rms = float(np.sqrt(np.mean(np.square(indata))))
        sens = float(self.sens_slider.get())
        level = min(1.0, rms * sens * 8.0)

        if self.audio_mode_var.get() == "brightness":
            factor = max(0.05, level)
            r, g, b = (int(self.current_rgb[0] * factor), int(self.current_rgb[1] * factor), int(self.current_rgb[2] * factor))
        else:
            # Колір від гучності: тихо -> синій, середньо -> фіолетовий/зелений, голосно -> червоний
            if level < 0.35:
                r, g, b = 0, int(100 + level * 400), 255
            elif level < 0.7:
                r, g, b = int((level - 0.35) * 700), 40, 255
            else:
                r, g, b = 255, int(max(0, (1.0 - level) * 180)), 40

        self._run_coro(self._write_cmd(self._rgb_to_cmd(r, g, b)))

    # --- Stream HTTP Server & Flash ---
    def toggle_http_server(self):
        if self.http_running:
            if self.http_server:
                self.http_server.shutdown()
                self.http_server.server_close()
                self.http_server = None
            self.http_running = False
            self.srv_btn.configure(text="Запустити API-сервер", fg_color=["#3b8ed0", "#1f6aa5"])
            return

        def serve():
            try:
                self.http_server = StreamHTTPServer((HTTP_HOST, HTTP_PORT), StreamRequestHandler, self)
                self.http_running = True
                self.root.after(0, lambda: self.srv_btn.configure(text="Зупинити API-сервер", fg_color="#16a34a"))
                self.http_server.serve_forever()
            except Exception as e:
                self.http_running = False
                self.root.after(0, lambda: messagebox.showerror("HTTP API", f"Помилка запуску сервера: {e}"))

        threading.Thread(target=serve, daemon=True).start()

    def trigger_flash(self, rgb, times: int = 3):
        def worker():
            saved = self.current_rgb
            for _ in range(times):
                self._run_coro(self._write_cmd(self._rgb_to_cmd(*rgb)))
                time.sleep(0.22)
                self._run_coro(self._write_cmd(self._rgb_to_cmd(0, 0, 0)))
                time.sleep(0.18)
            self._run_coro(self._write_cmd(self._rgb_to_cmd(*saved)))

        threading.Thread(target=worker, daemon=True).start()

    def on_close(self):
        self.audio_active = False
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
    root = ctk.CTk()
    app = LEDStreamApp(root)
    root.protocol("WM_DELETE_WINDOW", app.on_close)
    root.mainloop()
