"""舵机控制：通过 pigpio 输出 50Hz 舵机脉冲，并提供角度标定用的扫掠。"""
import threading
import time

try:
    import pigpio
except ImportError:
    pigpio = None


class Servo:
    def __init__(self, cfg, log):
        self.cfg = cfg
        self.log = log
        self.pi = None
        self.lock = threading.RLock()
        self.connected = False
        self.error = None
        self.current_angle = None  # 软件记录的最近一次命令角度；None 表示松开
        self.current_pulse = 0
        self.sweeping = False
        self._sweep_stop = threading.Event()
        self._sweep_thread = None

    def connect(self):
        if pigpio is None:
            self.error = "未安装 pigpio，请执行 sudo apt install python3-pigpio"
            self.log(self.error, "error")
            return False
        try:
            self.pi = pigpio.pi()
            if not self.pi.connected:
                raise RuntimeError("pigpiod 未运行，请执行 sudo systemctl enable --now pigpiod")
            gpio = int(self.cfg["gpio"])
            self.pi.set_mode(gpio, pigpio.OUTPUT)
            self.connected = True
            self.error = None
            if self.cfg.get("start_detached", True):
                self.detach()
                self.log(f"舵机已连接 GPIO{gpio}（默认松开，接线不会自转）", "ok")
            else:
                self.idle()
                self.log(f"舵机已连接 GPIO{gpio}（上电回位 {self.cfg['idle_angle']}°）", "ok")
            return True
        except Exception as exc:
            self.error = str(exc)
            self.log(f"舵机连接失败：{exc}", "error")
            return False

    def pulse_for_angle(self, angle):
        a_min = float(self.cfg["angle_min"])
        a_max = float(self.cfg["angle_max"])
        p_min = float(self.cfg["pulse_min_us"])
        p_max = float(self.cfg["pulse_max_us"])
        if a_max <= a_min:
            a_max = a_min + 1
        a = max(a_min, min(a_max, float(angle)))
        return int(round(p_min + (a - a_min) / (a_max - a_min) * (p_max - p_min)))

    def pulse_to_angle(self, pulse):
        a_min = float(self.cfg["angle_min"])
        a_max = float(self.cfg["angle_max"])
        p_min = float(self.cfg["pulse_min_us"])
        p_max = float(self.cfg["pulse_max_us"])
        if p_max <= p_min:
            p_max = p_min + 1
        return a_min + (int(pulse) - p_min) / (p_max - p_min) * (a_max - a_min)

    def _write(self, pulse, angle=None):
        if not self.connected or self.pi is None:
            return False
        self.pi.set_servo_pulsewidth(int(self.cfg["gpio"]), int(pulse))
        self.current_pulse = int(pulse)
        self.current_angle = angle
        return True

    def idle(self):
        with self.lock:
            a = float(self.cfg["idle_angle"])
            return self._write(self.pulse_for_angle(a), a)

    def detach(self):
        with self.lock:
            return self._write(0, None)

    def set_angle(self, angle):
        """手动驱动到指定角度并记录；用于校准时观察舵机臂位置。"""
        if not self.connected:
            self.log("设定角度失败：舵机未连接", "error")
            return False
        with self.lock:
            try:
                a = float(angle)
                a = max(float(self.cfg["angle_min"]), min(float(self.cfg["angle_max"]), a))
                return self._write(self.pulse_for_angle(a), a)
            except Exception as exc:
                self.log(f"设定角度失败：{exc}", "error")
                return False

    def click(self):
        """按下 -> 保持 -> 回位，保证同一次检测只产生一次点击。"""
        if not self.connected:
            self.log("点击失败：舵机未连接", "error")
            return False
        with self.lock:
            try:
                press = float(self.cfg["press_angle"])
                idle = float(self.cfg["idle_angle"])
                self._write(self.pulse_for_angle(press), press)
                time.sleep(max(0.02, float(self.cfg["hold_ms"]) / 1000.0))
                self._write(self.pulse_for_angle(idle), idle)
                self.log(
                    "点击：%s° -> %s°，保持 %sms"
                    % (self.cfg["idle_angle"], self.cfg["press_angle"], self.cfg["hold_ms"]),
                    "click",
                )
                return True
            except Exception as exc:
                self.log(f"点击失败：{exc}", "error")
                return False

    def start_sweep(self, step=2, dwell=0.06):
        """在角度区间内来回扫掠，供肉眼标定起始/点击角度。"""
        if not self.connected:
            self.log("扫掠失败：舵机未连接", "error")
            return False
        if self._sweep_thread is not None and self._sweep_thread.is_alive():
            self._sweep_thread.join(timeout=1.0)
        self._sweep_stop.clear()
        self.sweeping = True
        lo = float(self.cfg["angle_min"])
        hi = float(self.cfg["angle_max"])
        step = max(1, min(20, int(step)))
        dwell = max(0.02, min(1.0, float(dwell)))
        self._sweep_thread = threading.Thread(
            target=self._sweep_loop,
            args=(lo, hi, step, dwell),
            daemon=True,
            name="servo-sweep",
        )
        self._sweep_thread.start()
        self.log(f"开始扫掠 {lo:g}°~{hi:g}°，步长 {step}°", "info")
        return True

    def _sweep_loop(self, lo, hi, step, dwell):
        if hi <= lo:
            hi = lo + 1
        angle = lo
        direction = 1
        try:
            while not self._sweep_stop.is_set():
                with self.lock:
                    self._write(self.pulse_for_angle(angle), angle)
                time.sleep(dwell)
                angle += direction * step
                if angle > hi:
                    angle = hi
                    direction = -1
                elif angle < lo:
                    angle = lo
                    direction = 1
        finally:
            with self.lock:
                self._write(0, None)
            self.sweeping = False

    def stop_sweep(self):
        self._sweep_stop.set()
        self.sweeping = False
        self.log("扫掠已停止，舵机松开", "info")
        return True

    def reconfigure(self):
        """配置改变后重新应用 GPIO 模式与角度状态。"""
        if not self.connected or self.pi is None:
            return
        try:
            gpio = int(self.cfg["gpio"])
            self.pi.set_mode(gpio, pigpio.OUTPUT)
            with self.lock:
                if self.current_angle is None:
                    self._write(0, None)
                else:
                    a = float(self.cfg["idle_angle"])
                    self._write(self.pulse_for_angle(a), a)
        except Exception as exc:
            self.error = str(exc)
            self.log(f"舵机配置更新失败：{exc}", "error")

    def close(self):
        self.stop_sweep()
        self.detach()
        if self.pi is not None:
            self.pi.stop()
        self.connected = False
