import time
import tkinter as tk
from tkinter import messagebox
import cv2
from PIL import Image, ImageTk
from pyzbar import pyzbar
import serial
import serial.tools.list_ports

PRODUCTS = {
    "8690001": {"name": "Ürün A (Kırmızı)", "led": "RED", "active_bg": "#e53935"},
    "8690002": {"name": "Ürün B (Yeşil)", "led": "GREEN", "active_bg": "#43a047"},
    "8690003": {"name": "Ürün C (Mavi)", "led": "BLUE", "active_bg": "#1e88e5"},
}

OFF_BG = "#cfd8dc"
BAUDRATE = 115200
COOLDOWN_SECONDS = 2.0


class STM32SerialClient:
    def __init__(self, baudrate: int = BAUDRATE, timeout: float = 1.0):
        self.baudrate = baudrate
        self.timeout = timeout
        self.ser: serial.Serial | None = None

    @property
    def is_connected(self) -> bool:
        return bool(self.ser and self.ser.is_open)

    def connect(self, port: str) -> None:
        self.disconnect()
        self.ser = serial.Serial(port=port, baudrate=self.baudrate, timeout=self.timeout)

    def disconnect(self) -> None:
        if self.ser and self.ser.is_open:
            self.ser.close()
        self.ser = None

    def send_command(self, cmd: str) -> str:
        if not self.is_connected:
            return "ERR:NOT_CONNECTED"
        try:
            packet = (cmd.strip() + "\n").encode("utf-8")
            self.ser.reset_input_buffer()
            self.ser.write(packet)
            reply = self.ser.readline().decode("utf-8", errors="ignore").strip()
            return reply if reply else "ERR:NO_REPLY"
        except serial.SerialException as exc:
            self.disconnect()
            return f"ERR:SERIAL:{exc}"


class BarcodeCameraLedApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Barkod Okuyucu + STM32 Sanal LED ve Sayaç")
        self.root.geometry("680x710")
        self.root.resizable(False, False)

        self.stm = STM32SerialClient(baudrate=BAUDRATE, timeout=1.0)
        self.counts = {info["name"]: 0 for info in PRODUCTS.values()}
        self.led_panels = {}
        self.count_labels = {}
        self.reset_timers = {}

        self.cap: cv2.VideoCapture | None = None
        self.camera_running = False
        self.cam_photo: ImageTk.PhotoImage | None = None
        self.last_seen_barcode: str | None = None
        self.last_seen_time: float = 0.0

        self._build_ui()
        self._refresh_ports()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_ui(self):
        tk.Label(
            self.root,
            text="Barkod Okuma, STM32 Komut ve Sanal LED Paneli",
            font=("Segoe UI", 13, "bold"),
        ).pack(pady=(10, 6))

        conn_frame = tk.LabelFrame(self.root, text="STM32 Seri Port Bağlantısı", padx=10, pady=5)
        conn_frame.pack(fill="x", padx=16, pady=(0, 6))

        tk.Label(conn_frame, text="Port:").pack(side="left")
        self.selected_port = tk.StringVar()
        self.port_menu = tk.OptionMenu(conn_frame, self.selected_port, "")
        self.port_menu.config(width=14)
        self.port_menu.pack(side="left", padx=6)

        tk.Button(conn_frame, text="Yenile", command=self._refresh_ports).pack(side="left", padx=4)
        self.btn_connect = tk.Button(conn_frame, text="Bağlan", command=self._toggle_connection)
        self.btn_connect.pack(side="left", padx=4)

        self.allow_without_stm = tk.BooleanVar(value=True)
        tk.Checkbutton(
            conn_frame,
            text="STM32 olmadan da sayacı artır",
            variable=self.allow_without_stm,
        ).pack(side="left", padx=8)

        self.lbl_conn_status = tk.Label(
            conn_frame,
            text="STM32 Bağlı Değil",
            fg="#c62828",
            font=("Segoe UI", 9, "bold"),
        )
        self.lbl_conn_status.pack(side="right", padx=6)

        cam_frame = tk.LabelFrame(self.root, text="Laptop Kamerası (Barkod Tarama)", padx=10, pady=6)
        cam_frame.pack(fill="x", padx=16, pady=(0, 6))

        cam_ctrl = tk.Frame(cam_frame)
        cam_ctrl.pack(fill="x", pady=(0, 6))

        self.btn_camera = tk.Button(cam_ctrl, text="Kamerayı Başlat", command=self._toggle_camera)
        self.btn_camera.pack(side="left")

        self.lbl_last_barcode = tk.Label(
            cam_ctrl,
            text="Son Barkod: -",
            font=("Consolas", 10, "bold"),
            fg="#0d47a1",
        )
        self.lbl_last_barcode.pack(side="right", padx=6)

        self.cam_label = tk.Label(
            cam_frame,
            text="Kamera kapalı — 'Kamerayı Başlat' butonuna basın",
            bg="#1c252c",
            fg="#eceff1",
            width=64,
            height=15,
        )
        self.cam_label.pack()

        cards_frame = tk.Frame(self.root)
        cards_frame.pack(fill="x", padx=16, pady=6)

        for barcode, info in PRODUCTS.items():
            name = info["name"]
            led_color = info["led"]

            card = tk.LabelFrame(cards_frame, text=f"Barkod: {barcode}", padx=10, pady=6)
            card.pack(side="left", expand=True, fill="both", padx=4)

            canvas = tk.Canvas(card, width=40, height=40, highlightthickness=0)
            canvas.pack(pady=(2, 4))
            circle_id = canvas.create_oval(4, 4, 36, 36, fill=OFF_BG, outline="#455a64", width=2)

            tk.Label(card, text=name, font=("Segoe UI", 9, "bold")).pack()

            lbl_count = tk.Label(card, text="Adet: 0", font=("Segoe UI", 11, "bold"))
            lbl_count.pack(pady=(2, 4))

            tk.Button(
                card,
                text="Test Okut",
                command=lambda b=barcode: self._handle_barcode(b, source="TEST"),
            ).pack()

            self.led_panels[led_color] = (canvas, circle_id)
            self.count_labels[name] = lbl_count

        self.status_var = tk.StringVar(value="Durum: Hazır")
        tk.Label(
            self.root,
            textvariable=self.status_var,
            font=("Consolas", 9),
            fg="#263238",
            wraplength=640,
            justify="center",
        ).pack(pady=(6, 4))

        tk.Button(
            self.root,
            text="Sayaçları ve LED'leri Sıfırla",
            command=self._reset_all,
        ).pack(pady=(0, 8))

    def _refresh_ports(self):
        ports = [p.device for p in serial.tools.list_ports.comports()]
        menu = self.port_menu["menu"]
        menu.delete(0, "end")

        if not ports:
            self.selected_port.set("")
            menu.add_command(label="Port Yok", command=lambda: self.selected_port.set(""))
            return

        for port in ports:
            menu.add_command(label=port, command=lambda p=port: self.selected_port.set(p))

        if self.selected_port.get() not in ports:
            self.selected_port.set(ports[0])

    def _toggle_connection(self):
        if self.stm.is_connected:
            self.stm.disconnect()
            self.btn_connect.config(text="Bağlan")
            self.lbl_conn_status.config(text="STM32 Bağlı Değil", fg="#c62828")
            self.status_var.set("Durum: STM32 seri port bağlantısı kesildi.")
            return

        port = self.selected_port.get().strip()
        if not port:
            messagebox.showwarning("Uyarı", "Lütfen geçerli bir COM portu seçin.")
            return

        try:
            self.stm.connect(port)
            self.btn_connect.config(text="Bağlantıyı Kes")
            self.lbl_conn_status.config(text=f"Bağlı ({port})", fg="#2e7d32")
            self.status_var.set(f"Durum: {port} portuna bağlandı ({BAUDRATE} baud).")
        except serial.SerialException as exc:
            messagebox.showerror("Bağlantı Hatası", f"{port} açılamadı:\n{exc}")

    def _toggle_camera(self):
        if self.camera_running:
            self._stop_camera()
            return

        cap = cv2.VideoCapture(0, cv2.CAP_DSHOW)
        if not cap.isOpened():
            messagebox.showerror("Kamera Hatası", "Laptop kamerası açılamadı (index 0).")
            return

        self.cap = cap
        self.camera_running = True
        self.btn_camera.config(text="Kamerayı Durdur")
        self.status_var.set("Durum: Kamera açık — barkodu kameraya gösterin.")
        self._update_camera_frame()

    def _stop_camera(self):
        self.camera_running = False
        if self.cap is not None:
            self.cap.release()
            self.cap = None
        self.btn_camera.config(text="Kamerayı Başlat")
        self.cam_label.config(
            image="",
            text="Kamera kapalı — 'Kamerayı Başlat' butonuna basın",
            width=64,
            height=15,
        )
        self.cam_photo = None

    def _update_camera_frame(self):
        if not self.camera_running or self.cap is None:
            return

        ret, frame = self.cap.read()
        if ret:
            barcodes = pyzbar.decode(frame)
            now = time.monotonic()

            for bc in barcodes:
                code = bc.data.decode("utf-8", errors="ignore").strip()
                x, y, w, h = bc.rect
                cv2.rectangle(frame, (x, y), (x + w, y + h), (0, 220, 0), 2)
                cv2.putText(
                    frame,
                    code,
                    (x, max(20, y - 8)),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.65,
                    (0, 220, 0),
                    2,
                )

                if code and (
                    code != self.last_seen_barcode
                    or (now - self.last_seen_time) >= COOLDOWN_SECONDS
                ):
                    self.last_seen_barcode = code
                    self.last_seen_time = now
                    self.lbl_last_barcode.config(text=f"Son Barkod: {code}")
                    self._handle_barcode(code, source="KAMERA")

            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            resized = cv2.resize(rgb, (480, 250))
            img = Image.fromarray(resized)
            self.cam_photo = ImageTk.PhotoImage(image=img)
            self.cam_label.config(image=self.cam_photo, width=480, height=250, text="")

        if self.camera_running:
            self.root.after(25, self._update_camera_frame)

    def _set_led(self, led_color: str, color_hex: str):
        canvas, circle_id = self.led_panels[led_color]
        canvas.itemconfig(circle_id, fill=color_hex)

    def _turn_off_led(self, led_color: str):
        if self.stm.is_connected:
            self.stm.send_command(f"LED:{led_color}:0")
        self._set_led(led_color, OFF_BG)

    def _handle_barcode(self, barcode: str, source: str = "KAMERA"):
        info = PRODUCTS.get(barcode)
        if not info:
            self.status_var.set(f"Durum [{source}]: Tanımsız barkod -> {barcode}")
            return

        name = info["name"]
        led_color = info["led"]
        active_bg = info["active_bg"]

        if self.stm.is_connected:
            reply = self.stm.send_command(f"LED:{led_color}:1")
            should_count = reply.startswith("OK:") or self.allow_without_stm.get()
        else:
            reply = "STM32_BAGLI_DEGIL"
            should_count = self.allow_without_stm.get()

        if should_count:
            self.counts[name] += 1
            self.count_labels[name].config(text=f"Adet: {self.counts[name]}")
            self._set_led(led_color, active_bg)

            if led_color in self.reset_timers:
                self.root.after_cancel(self.reset_timers[led_color])
            self.reset_timers[led_color] = self.root.after(
                1200, lambda c=led_color: self._turn_off_led(c)
            )

        self.status_var.set(
            f"[{source}] Barkod: {barcode} | {name} | STM32: {reply}"
        )

    def _reset_all(self):
        for timer in self.reset_timers.values():
            self.root.after_cancel(timer)
        self.reset_timers.clear()

        for color in self.led_panels:
            self._set_led(color, OFF_BG)

        for name in self.counts:
            self.counts[name] = 0
            self.count_labels[name].config(text="Adet: 0")

        if self.stm.is_connected:
            reply = self.stm.send_command("RESET")
            self.status_var.set(f"Durum: Sıfırlandı | STM32: {reply}")
        else:
            self.status_var.set("Durum: Arayüz sıfırlandı (STM32 bağlı değil).")

    def _on_close(self):
        for timer in self.reset_timers.values():
            self.root.after_cancel(timer)
        self._stop_camera()
        self.stm.disconnect()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    app = BarcodeCameraLedApp(root)
    root.mainloop()
