"""Mac -> ESP8266 的网络舵机客户端。

把舵机动作全部下发给 ESP8266：Mac 只负责图像采集与匹配计算，
通过 HTTP 调用固件暴露的 /api/servo/* 接口执行动作。
"""
import threading
import time

import requests


class Esp8266Servo:
    def __init__(self, cfg, log):
        self.cfg = cfg
        self.log = log
        self.session = requests.Session()
        # ESP8266 在局域网内，绝不能走系统 HTTP 代理（代理会返回 403）
        self.session.trust_env = False
        self.connected = False
        self.error = "未连接"
        self.current_angle = None
        self.current_pulse = None
        self.sweeping = False
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.RLock()

    # ---------- 基础请求 ----------
    def _base_url(self):
        url = str(self.cfg.get("base_url") or "").strip().rstrip("/")
        if not url:
            raise RuntimeError("未配置 ESP8266 地址")
        if not url.startswith("http://"):
            url = "http://" + url
        return url

    def _pulse(self, angle):
        try:
            amin = float(self.cfg["angle_min"])
            amax = float(self.cfg["angle_max"])
            pmin = float(self.cfg["pulse_min_us"])
            pmax = float(self.cfg["pulse_max_us"])
            a = max(amin, min(amax, float(angle)))
            return int(round(pmin + (a - amin) / max(1.0, amax - amin) * (pmax - pmin)))
        except Exception:
            return None

    def _get(self, path, params=None, quiet=False):
        payload = {"token": self.cfg.get("token", "")}
        payload.update(params or {})
        timeout = float(self.cfg.get("timeout_s", 2.0))
        resp = self.session.get(
            self._base_url() + path, params=payload, timeout=timeout
        )
        try:
            data = resp.json()
        except ValueError:
            raise RuntimeError("ESP8266 返回了非 JSON 响应 (HTTP %d)" % resp.status_code)
        if resp.status_code != 200 or not data.get("ok"):
            raise RuntimeError(data.get("error") or ("HTTP %d" % resp.status_code))
        with self._lock:
            self.connected = True
            self.error = None
            if "angle" in data and data["angle"] is not None:
                self.current_angle = float(data["angle"])
                self.current_pulse = self._pulse(self.current_angle)
            elif "final_angle" in data and data["final_angle"] is not None:
                self.current_angle = float(data["final_angle"])
                self.current_pulse = self._pulse(self.current_angle)
        return data

    def _fail(self, exc, quiet=False):
        with self._lock:
            self.connected = False
            self.error = str(exc)
        if not quiet:
            self.log("ESP8266 请求失败：%s" % exc, "error")
        return False

    # ---------- 对外接口（与树莓派版 Servo 同名，Web 层无需改动） ----------
    def connect(self):
        try:
            data = self._get("/api/status")
            self.log(
                "ESP8266 已连接：%s（RSSI %s dBm）"
                % (data.get("ip", "?"), data.get("rssi", "?")),
                "ok",
            )
            return True
        except Exception as exc:
            self._fail(exc)
            return False

    def status(self):
        try:
            return self._get("/api/status", quiet=True)
        except Exception as exc:
            self._fail(exc, quiet=True)
            return None

    def set_angle(self, angle, quiet=False):
        try:
            angle = max(float(self.cfg["angle_min"]), min(float(self.cfg["angle_max"]), float(angle)))
            self._get(
                "/api/servo/set",
                {
                    "angle": round(angle, 1),
                    "pmin": self.cfg["pulse_min_us"],
                    "pmax": self.cfg["pulse_max_us"],
                },
                quiet=quiet,
            )
            return True
        except Exception as exc:
            return self._fail(exc, quiet=quiet)

    def click(self):
        try:
            self._get(
                "/api/servo/click",
                {
                    "idle": self.cfg["idle_angle"],
                    "press": self.cfg["press_angle"],
                    "hold": self.cfg["hold_ms"],
                    "pmin": self.cfg["pulse_min_us"],
                    "pmax": self.cfg["pulse_max_us"],
                    "detach": 1 if self.cfg.get("start_detached", True) else 0,
                },
            )
            self.log(
                "ESP8266 已执行点击：%s° -> %s°，保持 %sms"
                % (self.cfg["idle_angle"], self.cfg["press_angle"], self.cfg["hold_ms"]),
                "click",
            )
            return True
        except Exception as exc:
            return self._fail(exc)

    def idle(self):
        try:
            self._get(
                "/api/servo/home",
                {
                    "angle": self.cfg["idle_angle"],
                    "pmin": self.cfg["pulse_min_us"],
                    "pmax": self.cfg["pulse_max_us"],
                    "detach": 1 if self.cfg.get("start_detached", True) else 0,
                },
            )
            return True
        except Exception as exc:
            return self._fail(exc)

    def detach(self):
        try:
            self._get("/api/servo/detach")
            with self._lock:
                self.current_angle = None
                self.current_pulse = None
            return True
        except Exception as exc:
            return self._fail(exc)

    def reconfigure(self):
        # 配置变化不改变固件状态；若角度范围变了，终止正在进行的扫掠
        if self.sweeping:
            self.stop_sweep()

    def start_sweep(self, step=2, dwell=0.08):
        with self._lock:
            if self.sweeping:
                return False
            self.sweeping = True
            self._stop.clear()
        self._thread = threading.Thread(
            target=self._sweep_loop,
            args=(max(1, int(step)), max(0.03, float(dwell))),
            daemon=True,
            name="servo-sweep",
        )
        self._thread.start()
        return True

    def stop_sweep(self):
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2)
        self.sweeping = False
        return True

    def _sweep_loop(self, step, dwell):
        amin = float(self.cfg["angle_min"])
        amax = float(self.cfg["angle_max"])
        angle = self.current_angle if self.current_angle is not None else float(self.cfg["idle_angle"])
        angle = max(amin, min(amax, angle))
        direction = 1
        while not self._stop.is_set():
            angle += step * direction
            if angle >= amax:
                angle, direction = amax, -1
            elif angle <= amin:
                angle, direction = amin, 1
            self.set_angle(angle, quiet=True)
            self._stop.wait(dwell)
        with self._lock:
            self.sweeping = False
