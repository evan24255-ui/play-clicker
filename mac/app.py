"""Mac 端播放图标检测 + 树莓派远程舵机 Web 管理面板。

Mac 负责：摄像头采集、图像匹配、Web 面板。
树莓派负责：接收 HTTP 指令并通过 pigpio 驱动舵机。
"""
import argparse
import collections
import copy
import json
import os
import threading
import time

from flask import Flask, Response, jsonify, render_template, request, send_file

from camera import Camera
from detector import Detector, TEMPLATE_PATH
from remote_servo import RemoteServo

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE, "config.json")


def load_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
        return json.load(fh)


def save_config(cfg):
    with open(CONFIG_PATH, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=2)


def deep_update(dst, src):
    for key, value in src.items():
        if isinstance(value, dict) and isinstance(dst.get(key), dict):
            deep_update(dst[key], value)
        else:
            dst[key] = value
    return dst


class State:
    def __init__(self):
        self.config = load_config()
        self._log_lock = threading.Lock()
        self.logs = collections.deque(maxlen=80)
        self.last_score = None
        self.last_trigger = 0.0
        self.hit_streak = 0
        self.camera_error = None
        self.camera = None
        self.detector = None
        self.servo = RemoteServo(self.config["servo"], self.log)
        self.running = True

    def log(self, msg, kind="info"):
        ts = time.strftime("%H:%M:%S")
        with self._log_lock:
            self.logs.appendleft({"time": ts, "msg": str(msg), "kind": kind})
        print(f"[{ts}] {msg}", flush=True)

    def start(self):
        self.detector = Detector(self)
        self.start_camera()
        self.servo.connect()
        threading.Thread(target=detection_loop, args=(self,), daemon=True, name="detect").start()

    def start_camera(self):
        old = self.camera
        if old is not None:
            old.stop()
        self.camera = None
        try:
            cam = Camera(self.config["camera"])
            backend = cam.start()
            self.camera = cam
            self.camera_error = None
            c = self.config["camera"]
            self.log(f"摄像头就绪：{backend} {c['width']}x{c['height']} @{c['fps']}fps", "ok")
        except Exception as exc:
            self.camera_error = str(exc)
            self.log(f"摄像头启动失败：{exc}", "error")

    def latest_frame(self):
        cam = self.camera
        return cam.get_frame() if cam is not None else None

    def display_frame(self):
        cam = self.camera
        return cam.get_display_frame() if cam is not None else None


def detection_loop(state):
    while state.running:
        try:
            cfg = state.config["detection"]
            if cfg.get("auto") and state.detector.template is not None:
                frame = state.latest_frame()
                if frame is not None:
                    result = state.detector.detect(frame)
                    state.last_score = result["score"] if result else 0.0
                    threshold = float(cfg["threshold"])
                    cooldown = float(cfg["cooldown_s"])
                    need = max(1, int(cfg.get("confirm_frames", 2)))
                    now = time.time()
                    if result and state.last_score >= threshold:
                        state.hit_streak += 1
                    else:
                        state.hit_streak = 0
                    if (
                        state.hit_streak >= need
                        and not state.servo.sweeping
                        and now - state.last_trigger >= cooldown
                    ):
                        state.last_trigger = now
                        state.hit_streak = 0
                        state.log(
                            "连续 %d 帧命中播放图标（匹配度 %.3f），触发点击"
                            % (need, state.last_score),
                            "click",
                        )
                        state.servo.click()
            else:
                state.last_score = None
                state.hit_streak = 0
        except Exception as exc:
            state.log(f"检测循环异常：{exc}", "error")
        time.sleep(max(0.5, float(state.config["detection"]["interval_s"])))


app = Flask(__name__, template_folder="templates", static_folder="static")
state = State()


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/video")
def video():
    def generate():
        while True:
            cam = state.camera
            jpeg = cam.get_jpeg() if cam is not None else None
            if jpeg is None:
                time.sleep(0.5)
                continue
            yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + jpeg + b"\r\n"
            time.sleep(0.2)

    return Response(generate(), mimetype="multipart/x-mixed-replace; boundary=frame")


@app.route("/api/state")
def api_state():
    cam_cfg = state.config["camera"]
    return jsonify(
        {
            "config": state.config,
            "camera": {
                "backend": state.camera.backend if state.camera else None,
                "width": state.camera.frame_size[0] if state.camera and state.camera.frame_size else cam_cfg["width"],
                "height": state.camera.frame_size[1] if state.camera and state.camera.frame_size else cam_cfg["height"],
                "error": state.camera_error or (state.camera.error if state.camera else None),
            },
            "servo": {
                "connected": state.servo.connected,
                "error": state.servo.error,
                "angle": state.servo.current_angle,
                "pulse": state.servo.current_pulse,
                "sweeping": state.servo.sweeping,
            },
            "template_ready": state.detector.template is not None if state.detector else False,
            "last_score": state.last_score,
            "hit_streak": state.hit_streak,
            "last_trigger": state.last_trigger,
            "logs": list(state.logs)[:30],
            "server_time": time.time(),
        }
    )


@app.route("/api/config", methods=["POST"])
def api_config():
    data = request.get_json(force=True)
    old_camera = copy.deepcopy(state.config["camera"])
    old_servo = copy.deepcopy(state.config["servo"])
    deep_update(state.config, data)
    save_config(state.config)
    if state.config["camera"] != old_camera:
        state.start_camera()
    if state.config["servo"] != old_servo:
        state.servo.reconfigure()
        state.servo.connect()
    state.log("配置已保存", "ok")
    return jsonify(ok=True, config=state.config)


@app.route("/api/snapshot")
def api_snapshot():
    cam = state.camera
    jpeg = cam.get_jpeg() if cam is not None else None
    if jpeg is None:
        return jsonify(ok=False, error="摄像头无画面"), 503
    return Response(jpeg, mimetype="image/jpeg")


@app.route("/api/template")
def api_template():
    if not os.path.exists(TEMPLATE_PATH):
        return jsonify(ok=False, error="尚无模板"), 404
    return send_file(TEMPLATE_PATH, mimetype="image/png")


@app.route("/api/calibrate/roi", methods=["POST"])
def api_set_roi():
    data = request.get_json(force=True)
    state.detector.set_roi(data["x"], data["y"], data["w"], data["h"])
    save_config(state.config)
    state.log(f"手动设定屏幕区域：{state.config['roi']}", "ok")
    return jsonify(ok=True, roi=state.config["roi"])


@app.route("/api/calibrate/auto_roi", methods=["POST"])
def api_auto_roi():
    frame = state.latest_frame()
    if frame is None:
        return jsonify(ok=False, error="摄像头无画面"), 503
    roi = state.detector.auto_roi(frame)
    if roi is None:
        return jsonify(ok=False, error="未识别到屏幕区域，请手动框选")
    save_config(state.config)
    state.log(f"自动定位屏幕区域：{roi}", "ok")
    return jsonify(ok=True, roi=roi)


@app.route("/api/calibrate/icon", methods=["POST"])
def api_set_icon():
    data = request.get_json(force=True)
    frame = state.latest_frame()
    if frame is None:
        return jsonify(ok=False, error="摄像头无画面"), 503
    ok = state.detector.set_template_at(frame, data["x"], data["y"], data.get("size"))
    if not ok:
        return jsonify(ok=False, error="图标区域超出屏幕范围")
    save_config(state.config)
    state.log(f"已采样播放图标模板：{state.config['icon_center']}", "ok")
    return jsonify(ok=True, icon=state.config["icon_center"])


@app.route("/api/calibrate/auto_icon", methods=["POST"])
def api_auto_icon():
    frame = state.latest_frame()
    if frame is None:
        return jsonify(ok=False, error="摄像头无画面"), 503
    found = state.detector.auto_icon(frame)
    if found is None:
        return jsonify(ok=False, error="未找到白色圆形播放图标，请手动点选")
    size = max(48, int(found["r"] * 2.6))
    state.detector.set_template_at(frame, found["x"], found["y"], size)
    save_config(state.config)
    state.log(f"自动找到播放图标：{found}", "ok")
    return jsonify(ok=True, icon=found)


@app.route("/api/calibrate/clear_template", methods=["POST"])
def api_clear_template():
    state.detector.clear_template()
    save_config(state.config)
    state.log("已清除播放图标模板", "info")
    return jsonify(ok=True)


@app.route("/api/detection/preview", methods=["POST"])
def api_preview():
    frame = state.latest_frame()
    if frame is None:
        return jsonify(ok=False, error="摄像头无画面"), 503
    result = state.detector.detect(frame)
    if result is None:
        return jsonify(ok=False, error="请先采样播放图标模板")
    return jsonify(
        ok=True,
        score=result["score"],
        loc=list(result["loc"]),
        size=list(result["size"]),
    )


@app.route("/api/servo/click", methods=["POST"])
def api_click():
    return jsonify(ok=state.servo.click())


@app.route("/api/servo/home", methods=["POST"])
def api_home():
    return jsonify(ok=state.servo.idle())


@app.route("/api/servo/detach", methods=["POST"])
def api_detach():
    return jsonify(ok=state.servo.detach())


@app.route("/api/servo/angle", methods=["POST"])
def api_set_angle():
    data = request.get_json(force=True)
    ok = state.servo.set_angle(data["angle"])
    return jsonify(ok=ok, angle=state.servo.current_angle, pulse=state.servo.current_pulse)


@app.route("/api/servo/sweep", methods=["POST"])
def api_sweep():
    data = request.get_json(force=True)
    if data.get("action") == "stop":
        return jsonify(ok=state.servo.stop_sweep(), sweeping=False)
    ok = state.servo.start_sweep(step=data.get("step", 2), dwell=data.get("dwell", 0.08))
    return jsonify(ok=ok, sweeping=state.servo.sweeping)


@app.route("/api/servo/ping", methods=["POST"])
def api_esp_ping():
    ok = state.servo.connect()
    return jsonify(ok=ok, error=state.servo.error)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    state.start()
    app.run(host="0.0.0.0", port=args.port, threaded=True, use_reloader=False)
