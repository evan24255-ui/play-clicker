#!/usr/bin/env python3
"""树莓派轻量舵机执行服务：只做 pigpio PWM + HTTP，不跑摄像头/识别/Web 面板。

接口与 Mac 端 remote_servo.py 对应，全部为 GET + token 参数：
  /api/status
  /api/servo/set?angle=&pmin=&pmax=
  /api/servo/click?idle=&press=&hold=&pmin=&pmax=&detach=
  /api/servo/home?angle=&detach=
  /api/servo/detach
"""
import copy
import json
import os
import signal
import socket
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from servo import Servo

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE, "config.json")
TOKEN = "change-me"
PORT = 8001

with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
    CONFIG = json.load(fh)

logs = deque(maxlen=80)
config_lock = threading.RLock()


def log(msg, kind="info"):
    line = "[%s] %s" % (kind, msg)
    logs.appendleft(line)
    print(line, flush=True)


servo = Servo(CONFIG["servo"], log)


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.168.5.1", 1))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return socket.gethostbyname(socket.gethostname())


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _params(self):
        return parse_qs(urlparse(self.path).query)

    @staticmethod
    def _q(params, name, default=None):
        values = params.get(name)
        return values[0] if values else default

    def _token_ok(self, params):
        if self._q(params, "token") != TOKEN:
            self._send({"ok": False, "error": "令牌不匹配"}, 401)
            return False
        return True

    def _apply_overrides(self, params, action):
        """把 Mac 端发来的角度/脉宽临时写入 servo.cfg，动作结束恢复。"""
        mapping = {
            "idle": "idle_angle",
            "press": "press_angle",
            "hold": "hold_ms",
            "pmin": "pulse_min_us",
            "pmax": "pulse_max_us",
            "amin": "angle_min",
            "amax": "angle_max",
        }
        overrides = {}
        for query, key in mapping.items():
            raw = self._q(params, query)
            if raw is None:
                continue
            try:
                overrides[key] = float(raw)
            except ValueError:
                self._send({"ok": False, "error": "参数 %s 不是数字" % query}, 400)
                return None
        with config_lock:
            old = copy.deepcopy(CONFIG["servo"])
            CONFIG["servo"].update(overrides)
            try:
                return action()
            finally:
                CONFIG["servo"].clear()
                CONFIG["servo"].update(old)

    def _angle_json(self):
        return {"angle": servo.current_angle, "pulse": servo.current_pulse}

    def do_GET(self):
        path = urlparse(self.path).path
        params = self._params()

        if path == "/":
            html = (
                "<!doctype html><meta charset='utf-8'><title>舵机执行端</title>"
                "<h2>树莓派舵机执行端</h2>"
                "<p>IP: %s</p><p>当前角度: %s°</p>"
                "<p>本服务只执行舵机动作，识别与 Web 面板在 Mac mini 上。</p>"
                % (lan_ip(), servo.current_angle)
            )
            body = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if not self._token_ok(params):
            return

        if path == "/api/status":
            data = {
                "ok": True,
                "msg": "ok",
                "angle": servo.current_angle,
                "pulse": servo.current_pulse,
                "connected": servo.connected,
                "servo_connected": servo.connected,
                "error": servo.error,
                "ip": lan_ip(),
                "gpio": CONFIG["servo"]["gpio"],
            }
            self._send(data)
            return

        if path == "/api/servo/set":
            raw = self._q(params, "angle")
            if raw is None:
                self._send({"ok": False, "error": "缺少 angle"}, 400)
                return
            try:
                angle = float(raw)
            except ValueError:
                self._send({"ok": False, "error": "angle 不是数字"}, 400)
                return

            def act():
                ok = servo.set_angle(angle)
                return {"ok": ok, "error": servo.error, **self._angle_json()}

            self._send(self._apply_overrides(params, act) or {"ok": False, "error": "执行失败"})
            return

        if path == "/api/servo/click":
            def act():
                if not servo.connected:
                    return {"ok": False, "error": servo.error or "舵机未连接", **self._angle_json()}
                cfg = CONFIG["servo"]
                idle = float(cfg["idle_angle"])
                press = float(cfg["press_angle"])
                hold = max(0.20, float(cfg["hold_ms"]) / 1000.0)
                settle = 0.20  # SG90 转 35° 大约需要 200ms，留到位时间
                servo.set_angle(idle)
                time.sleep(settle)
                servo.set_angle(press)
                time.sleep(hold)
                servo.set_angle(idle)
                time.sleep(settle)
                if self._q(params, "detach", "1") == "1":
                    servo.detach()
                log(
                    "点击：%g° -> %g°，保持 %.0fms（含到位等待）"
                    % (idle, press, hold * 1000),
                    "click",
                )
                return {
                    "ok": True,
                    "error": servo.error,
                    **self._angle_json(),
                    "final_angle": idle,
                }

            self._send(self._apply_overrides(params, act) or {"ok": False, "error": "执行失败"})
            return

        if path == "/api/servo/home":
            angle = self._q(params, "angle")
            if angle is not None:
                params = dict(params)
                params["idle"] = [angle]

            def act():
                if not servo.connected:
                    return {"ok": False, "error": servo.error or "舵机未连接", **self._angle_json()}
                idle = float(CONFIG["servo"]["idle_angle"])
                servo.set_angle(idle)
                time.sleep(0.20)
                if self._q(params, "detach", "1") == "1":
                    servo.detach()
                return {
                    "ok": True,
                    "error": servo.error,
                    **self._angle_json(),
                    "final_angle": idle,
                }

            self._send(self._apply_overrides(params, act) or {"ok": False, "error": "执行失败"})
            return

        if path == "/api/servo/detach":
            ok = servo.detach()
            self._send({"ok": ok, "error": servo.error, **self._angle_json()})
            return

        self._send({"ok": False, "error": "未找到接口"}, 404)


def _terminate(signum, frame):
    try:
        servo.detach()
    finally:
        os._exit(0)


signal.signal(signal.SIGTERM, _terminate)
signal.signal(signal.SIGINT, _terminate)

if __name__ == "__main__":
    log("启动轻量舵机执行端，端口 %d" % PORT, "ok")
    if not servo.connect():
        log("pigpio 连接失败，请确认 pigpiod 已运行", "error")
    httpd = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        servo.detach()
        httpd.server_close()
