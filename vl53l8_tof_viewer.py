import queue
import threading
import time
import tkinter as tk
from collections import deque
from tkinter import messagebox, ttk

try:
    import serial
    from serial.tools import list_ports
except ImportError:  # pragma: no cover - 运行环境缺少 pyserial 时由 GUI 友好提示
    serial = None
    list_ports = None


APP_TITLE = "VL53L8 TOF Viewer"
INVALID_DISTANCE_MM = 8192
VALID_STATUS = {5, 9}
DEFAULT_BAUDRATES = ("115200", "230400", "460800", "921600")


class FrameParseError(ValueError):
    """串口帧格式错误或校验失败。"""


def xor_checksum(payload):
    """计算 '$' 和 '*' 之间文本的 XOR 校验值。"""
    checksum = 0
    for char in payload:
        checksum ^= ord(char)
    return checksum


def parse_vl53l8_frame(line):
    """解析一行 VL53L8 原始数据帧，返回结构化字典。"""
    line = line.strip()
    if not line:
        raise FrameParseError("empty frame")
    if not line.startswith("$VL53L8,"):
        raise FrameParseError("unknown frame header")
    if "*" not in line:
        raise FrameParseError("missing checksum separator")

    payload, checksum_text = line[1:].split("*", 1)
    checksum_text = checksum_text[:2]
    if len(checksum_text) != 2:
        raise FrameParseError("bad checksum length")

    try:
        received_checksum = int(checksum_text, 16)
    except ValueError as exc:
        raise FrameParseError("bad checksum text") from exc

    calculated_checksum = xor_checksum(payload)
    if received_checksum != calculated_checksum:
        raise FrameParseError("checksum mismatch")

    fields = payload.split(",")
    if len(fields) < 5 or fields[0] != "VL53L8":
        raise FrameParseError("bad field header")

    try:
        seq = int(fields[1])
        resolution = int(fields[2])
        center = int(fields[3])
        valid_count = int(fields[4])
    except ValueError as exc:
        raise FrameParseError("bad numeric header") from exc

    if resolution not in (16, 64):
        raise FrameParseError("unsupported resolution")

    expected_fields = 5 + 2 * resolution
    if len(fields) != expected_fields:
        raise FrameParseError(f"field count {len(fields)} != {expected_fields}")

    try:
        status_values = [int(value) for value in fields[5 : 5 + resolution]]
        distance_values = [int(value) for value in fields[5 + resolution : expected_fields]]
    except ValueError as exc:
        raise FrameParseError("bad zone value") from exc

    return {
        "seq": seq,
        "resolution": resolution,
        "center": center,
        "valid": valid_count,
        "status": status_values,
        "distance": distance_values,
        "raw": line,
    }


class SerialReader(threading.Thread):
    """后台串口读取线程，按行把原始文本放入队列。"""

    def __init__(self, port, baudrate, output_queue, stop_event):
        super().__init__(daemon=True)
        self.port = port
        self.baudrate = baudrate
        self.output_queue = output_queue
        self.stop_event = stop_event
        self.serial_port = None

    def run(self):
        try:
            self.serial_port = serial.Serial(self.port, self.baudrate, timeout=0.2)
            self.output_queue.put(("status", f"connected {self.port} @ {self.baudrate}"))
            while not self.stop_event.is_set():
                raw_line = self.serial_port.readline()
                if raw_line:
                    line = raw_line.decode("ascii", errors="ignore").strip()
                    self.output_queue.put(("line", line))
        except Exception as exc:  # 串口热拔插或端口占用时，交给主线程显示
            self.output_queue.put(("error", str(exc)))
        finally:
            if self.serial_port is not None and self.serial_port.is_open:
                self.serial_port.close()
            self.output_queue.put(("status", "disconnected"))


class TofViewer(tk.Tk):
    """VL53L8 串口上位机主窗口。"""

    def __init__(self):
        super().__init__()
        self.title(APP_TITLE)
        self.minsize(980, 640)

        self.serial_queue = queue.Queue()
        self.stop_event = threading.Event()
        self.reader = None
        self.paused = tk.BooleanVar(value=False)
        self.connected = False

        self.frame_count = 0
        self.checksum_error_count = 0
        self.parse_error_count = 0
        self.frame_times = deque(maxlen=200)
        self.last_resolution = 16
        self.last_frame = None

        self.port_var = tk.StringVar()
        self.baud_var = tk.StringVar(value=DEFAULT_BAUDRATES[0])
        self.connection_var = tk.StringVar(value="未连接")
        self.resolution_var = tk.StringVar(value="4x4")
        self.center_var = tk.StringVar(value="-- mm")
        self.valid_var = tk.StringVar(value="--")
        self.fps_var = tk.StringVar(value="0.0")
        self.frames_var = tk.StringVar(value="0")
        self.checksum_var = tk.StringVar(value="0")
        self.parse_var = tk.StringVar(value="0")
        self.seq_var = tk.StringVar(value="--")
        self.raw_var = tk.StringVar(value="")

        self._build_ui()
        self.refresh_ports()
        self.after(30, self._pump_serial_queue)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_ui(self):
        toolbar = ttk.Frame(self, padding=(10, 8))
        toolbar.pack(side=tk.TOP, fill=tk.X)

        ttk.Label(toolbar, text="串口").pack(side=tk.LEFT)
        self.port_combo = ttk.Combobox(toolbar, textvariable=self.port_var, width=18, state="readonly")
        self.port_combo.pack(side=tk.LEFT, padx=(6, 10))

        ttk.Button(toolbar, text="刷新", command=self.refresh_ports).pack(side=tk.LEFT, padx=(0, 10))

        ttk.Label(toolbar, text="波特率").pack(side=tk.LEFT)
        self.baud_combo = ttk.Combobox(toolbar, textvariable=self.baud_var, values=DEFAULT_BAUDRATES, width=10)
        self.baud_combo.pack(side=tk.LEFT, padx=(6, 10))

        self.connect_button = ttk.Button(toolbar, text="连接", command=self.toggle_connection)
        self.connect_button.pack(side=tk.LEFT, padx=(0, 10))

        ttk.Checkbutton(toolbar, text="暂停", variable=self.paused).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Button(toolbar, text="清屏", command=self.clear_data).pack(side=tk.LEFT)

        ttk.Label(toolbar, textvariable=self.connection_var).pack(side=tk.RIGHT)

        main = ttk.Frame(self, padding=(10, 0, 10, 10))
        main.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        self.canvas = tk.Canvas(main, bg="#f4f7fb", highlightthickness=1, highlightbackground="#cbd5e1")
        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.canvas.bind("<Configure>", lambda _event: self.redraw_grid())

        side = ttk.Frame(main, width=260)
        side.pack(side=tk.RIGHT, fill=tk.Y, padx=(12, 0))
        side.pack_propagate(False)

        self._add_stat(side, "分辨率", self.resolution_var)
        self._add_stat(side, "中心融合距离", self.center_var)
        self._add_stat(side, "有效中心点", self.valid_var)
        self._add_stat(side, "接收 FPS", self.fps_var)
        self._add_stat(side, "接收帧数", self.frames_var)
        self._add_stat(side, "校验错误", self.checksum_var)
        self._add_stat(side, "解析错误", self.parse_var)
        self._add_stat(side, "最近 seq", self.seq_var)

        ttk.Label(side, text="最近原始帧").pack(anchor=tk.W, pady=(14, 4))
        raw_label = ttk.Label(side, textvariable=self.raw_var, wraplength=238, justify=tk.LEFT)
        raw_label.pack(anchor=tk.W, fill=tk.X)

    def _add_stat(self, parent, label, variable):
        row = ttk.Frame(parent)
        row.pack(fill=tk.X, pady=4)
        ttk.Label(row, text=label).pack(side=tk.LEFT)
        ttk.Label(row, textvariable=variable, font=("Segoe UI", 11, "bold")).pack(side=tk.RIGHT)

    def refresh_ports(self):
        if serial is None:
            self.port_combo["values"] = ()
            self.connection_var.set("缺少 pyserial")
            return

        ports = [port.device for port in list_ports.comports()]
        self.port_combo["values"] = ports
        if ports and self.port_var.get() not in ports:
            self.port_var.set(ports[0])

    def toggle_connection(self):
        if self.connected:
            self.disconnect_serial()
        else:
            self.connect_serial()

    def connect_serial(self):
        if serial is None:
            messagebox.showerror(APP_TITLE, "缺少 pyserial，请先执行：pip install -r requirements.txt")
            return

        port = self.port_var.get().strip()
        if not port:
            messagebox.showwarning(APP_TITLE, "请先选择串口号")
            return

        try:
            baudrate = int(self.baud_var.get())
        except ValueError:
            messagebox.showwarning(APP_TITLE, "波特率必须是数字")
            return

        self.stop_event.clear()
        self.reader = SerialReader(port, baudrate, self.serial_queue, self.stop_event)
        self.reader.start()
        self.connected = True
        self.connect_button.configure(text="断开")
        self.connection_var.set("连接中...")

    def disconnect_serial(self):
        self.stop_event.set()
        self.connected = False
        self.connect_button.configure(text="连接")
        self.connection_var.set("断开中...")

    def clear_data(self):
        self.frame_count = 0
        self.checksum_error_count = 0
        self.parse_error_count = 0
        self.frame_times.clear()
        self.last_frame = None
        self.frames_var.set("0")
        self.checksum_var.set("0")
        self.parse_var.set("0")
        self.fps_var.set("0.0")
        self.seq_var.set("--")
        self.raw_var.set("")
        self.redraw_grid()

    def _pump_serial_queue(self):
        while True:
            try:
                kind, value = self.serial_queue.get_nowait()
            except queue.Empty:
                break

            if kind == "line":
                if not self.paused.get():
                    self.handle_line(value)
            elif kind == "error":
                self.connection_var.set(value)
                self.connected = False
                self.connect_button.configure(text="连接")
            elif kind == "status":
                self.connection_var.set(value)
                if value == "disconnected":
                    self.connected = False
                    self.connect_button.configure(text="连接")

        self.after(30, self._pump_serial_queue)

    def handle_line(self, line):
        if not line.startswith("$VL53L8,"):
            self.parse_error_count += 1
            self.parse_var.set(str(self.parse_error_count))
            return

        try:
            frame = parse_vl53l8_frame(line)
        except FrameParseError as exc:
            if "checksum" in str(exc):
                self.checksum_error_count += 1
                self.checksum_var.set(str(self.checksum_error_count))
            else:
                self.parse_error_count += 1
                self.parse_var.set(str(self.parse_error_count))
            self.raw_var.set(line[:260])
            return

        self.last_frame = frame
        self.last_resolution = frame["resolution"]
        self.frame_count += 1
        now = time.monotonic()
        self.frame_times.append(now)

        side_length = 4 if frame["resolution"] == 16 else 8
        self.resolution_var.set(f"{side_length}x{side_length}")
        self.center_var.set(f"{frame['center']} mm")
        self.valid_var.set(str(frame["valid"]))
        self.frames_var.set(str(self.frame_count))
        self.seq_var.set(str(frame["seq"]))
        self.raw_var.set(frame["raw"][:260])
        self.fps_var.set(f"{self._calculate_fps(now):.1f}")
        self.redraw_grid()

    def _calculate_fps(self, now):
        while self.frame_times and now - self.frame_times[0] > 2.0:
            self.frame_times.popleft()
        if len(self.frame_times) < 2:
            return 0.0
        elapsed = self.frame_times[-1] - self.frame_times[0]
        if elapsed <= 0:
            return 0.0
        return (len(self.frame_times) - 1) / elapsed

    def redraw_grid(self):
        self.canvas.delete("all")
        frame = self.last_frame
        resolution = frame["resolution"] if frame else self.last_resolution
        side_length = 4 if resolution == 16 else 8

        width = max(self.canvas.winfo_width(), 1)
        height = max(self.canvas.winfo_height(), 1)
        margin = 18
        available = min(width, height) - 2 * margin
        cell = max(24, available / side_length)
        grid_width = cell * side_length
        start_x = (width - grid_width) / 2
        start_y = (height - grid_width) / 2

        if frame is None:
            self.canvas.create_text(width / 2, height / 2, text="等待 VL53L8 串口帧", fill="#475569", font=("Segoe UI", 18, "bold"))
            return

        distances = frame["distance"]
        statuses = frame["status"]
        font_size = 10 if side_length == 4 else 8

        for index in range(resolution):
            row = index // side_length
            col = index % side_length
            x1 = start_x + col * cell
            y1 = start_y + row * cell
            x2 = x1 + cell - 2
            y2 = y1 + cell - 2
            distance = distances[index]
            status = statuses[index]
            fill = self._distance_to_color(distance, status)
            text_color = "#0f172a" if self._is_light(fill) else "#ffffff"

            self.canvas.create_rectangle(x1, y1, x2, y2, fill=fill, outline="#e2e8f0", width=1)
            cell_text = f"{index}\n{distance} mm\nS{status}"
            self.canvas.create_text((x1 + x2) / 2, (y1 + y2) / 2, text=cell_text, fill=text_color, font=("Segoe UI", font_size), justify=tk.CENTER)

    def _distance_to_color(self, distance, status):
        if status not in VALID_STATUS or distance <= 0 or distance >= INVALID_DISTANCE_MM:
            return "#94a3b8"

        distance = max(100, min(distance, 4000))
        ratio = (distance - 100) / 3900
        if ratio < 0.33:
            local = ratio / 0.33
            return self._mix_color((239, 68, 68), (245, 158, 11), local)
        if ratio < 0.66:
            local = (ratio - 0.33) / 0.33
            return self._mix_color((245, 158, 11), (34, 197, 94), local)
        local = (ratio - 0.66) / 0.34
        return self._mix_color((34, 197, 94), (37, 99, 235), local)

    def _mix_color(self, start, end, ratio):
        ratio = max(0.0, min(1.0, ratio))
        red = int(start[0] + (end[0] - start[0]) * ratio)
        green = int(start[1] + (end[1] - start[1]) * ratio)
        blue = int(start[2] + (end[2] - start[2]) * ratio)
        return f"#{red:02x}{green:02x}{blue:02x}"

    def _is_light(self, color):
        red = int(color[1:3], 16)
        green = int(color[3:5], 16)
        blue = int(color[5:7], 16)
        return (red * 299 + green * 587 + blue * 114) / 1000 > 150

    def _on_close(self):
        self.disconnect_serial()
        self.after(100, self.destroy)


def main():
    app = TofViewer()
    app.mainloop()


if __name__ == "__main__":
    main()
