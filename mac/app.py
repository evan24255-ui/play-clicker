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

import cv2
from flask import Flask, Response, jsonify, render_template, request, send_file

import avctl
from camera import Camera
from detector import Detector, TEMPLATE_PATH
from remote_servo import RemoteServo

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE, "config.json")
EVENT_KEEP = 12  # 面板上保留的触发截图张数
MOTION_MIN_BRIGHTNESS = 90  # 图标框平均亮度下限，挡掉熄屏/黑屏被当成“静止暂停”
MOTION_MIN_SCORE = 0.50  # 兜底通道要求圆环得分接近阈值：画面里确实有圆环结构，只是没到线

# 触发日志里的命中来源，和 judge_hit 返回的 kind 对应
REASONS = {
    "ring": "中央圆环命中",
    "corner": "左下角三角命中",
    "static": "圆环接近阈值且画面静止",
}


def frame_stats(frame):
    """整帧亮度与高光截断比例，用来判断曝光是不是过了头。

    clip 是“亮度已经顶到 255”的像素占比。这个值一旦偏高就说明画面真的
    过曝了，丢掉的高光用任何软件调色都补不回来，只能改硬件曝光或环境光。
    """
    if frame is None:
        return None
    try:
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        return {
            "brightness": round(float(gray.mean()), 1),
            "clip": round(float((gray >= 253).mean()) * 100, 1),
        }
    except Exception:
        return None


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
        self.last_score2 = None  # 第二图标位（左下角三角）的匹配度
        self.last_trigger = 0.0
        self.hit_streak = 0
        self.camera_error = None
        self.camera = None
        self.detector = None
        self.servo = RemoteServo(self.config["servo"], self.log)
        self.running = True
        # 最近几次触发时的画面，只在内存里留最近 EVENT_KEEP 张
        self.events = collections.deque(maxlen=EVENT_KEEP)
        self._event_seq = 0
        self._ready_warned = None
        # 帧间差异：上一帧指纹与最近一次差异值
        self.last_sig = None
        self.last_diff = None
        self.last_kind = None

    def log(self, msg, kind="info"):
        ts = time.strftime("%H:%M:%S")
        with self._log_lock:
            self.logs.appendleft({"time": ts, "msg": str(msg), "kind": kind})
        print(f"[{ts}] {msg}", flush=True)

    def snapshot_event(self, frame, score, kind, result=None):
        """把触发瞬间的画面压成 JPEG 存进环形缓冲，供面板回看。

        只存内存不落盘：重启即清空，也不会把仓库目录搞脏。
        """
        if frame is None:
            return None
        try:
            img = frame.copy()
            if result and result.get("loc") and result.get("size"):
                x, y = result["loc"]
                w, h = result["size"]
                cx, cy = int(x + w / 2), int(y + h / 2)
                r = max(8, int(min(w, h) / 2))
                cv2.circle(img, (cx, cy), r, (80, 200, 90), 2)
                cv2.line(img, (cx - 8, cy), (cx + 8, cy), (80, 200, 90), 1)
                cv2.line(img, (cx, cy - 8), (cx, cy + 8), (80, 200, 90), 1)
            if img.shape[1] > 640:
                scale = 640.0 / img.shape[1]
                img = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
            ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
            if not ok:
                return None
            self._event_seq += 1
            event = {
                "id": self._event_seq,
                "time": time.strftime("%H:%M:%S"),
                "score": None if score is None else round(float(score), 3),
                "kind": kind,
                "jpeg": buf.tobytes(),
            }
            self.events.appendleft(event)
            return event
        except Exception as exc:
            self.log(f"保存触发截图失败：{exc}", "error")
            return None

    def event_meta(self):
        return [
            {"id": e["id"], "time": e["time"], "score": e["score"], "kind": e["kind"]}
            for e in self.events
        ]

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
            self.last_sig = None  # 换了摄像头，帧间差异的基准要重来
            self.last_diff = None
            c = self.config["camera"]
            self.log(f"摄像头就绪：{backend} {c['width']}x{c['height']} @{c['fps']}fps", "ok")
            # 曝光只能在相机开始出帧之后设置：没出帧时驱动读回的都是 0/nan
            self.apply_exposure(log=True)
        except Exception as exc:
            self.camera_error = str(exc)
            self.log(f"摄像头启动失败：{exc}", "error")

    def camera_index(self):
        """摄像头序号（网络流返回 0，曝光设置对它没有意义）。"""
        raw = self.config["camera"].get("source", 0)
        if isinstance(raw, int):
            return raw
        text = str(raw).strip()
        return int(text) if text.lstrip("-").isdigit() else 0

    def apply_exposure(self, log=False):
        """把配置里的曝光参数写到摄像头。"""
        conf = self.config["camera"].get("exposure") or {}
        mode = conf.get("mode") or "auto"
        bias = conf.get("bias")
        duration_ms = conf.get("duration_ms")
        iso = conf.get("iso")
        if mode == "auto" and not bias and not duration_ms and not iso:
            # 全默认值，不去碰相机，免得覆盖上一次手动调好的状态
            return None
        if mode == "manual" and not (duration_ms and iso):
            # 手动模式还没填齐，静默跳过（面板上点“应用曝光”时会明确报错）
            return None
        result = avctl.apply(self.camera_index(), mode=mode, bias=bias,
                             duration_ms=duration_ms, iso=iso)
        if log:
            if result.get("ok"):
                after = result.get("after") or {}
                dur = after.get("duration_s")
                self.log(
                    "已应用曝光：%s，快门 %s ms，ISO %s，补偿 %s EV"
                    % (after.get("mode_label") or mode,
                       "--" if dur is None else round(dur * 1000, 1),
                       after.get("iso") if after.get("iso") is not None else "--",
                       after.get("bias")),
                    "ok",
                )
            else:
                self.log("曝光设置未生效：%s" % result.get("error"), "error")
        return result

    def latest_frame(self):
        cam = self.camera
        return cam.get_frame() if cam is not None else None

    def display_frame(self):
        cam = self.camera
        return cam.get_display_frame() if cam is not None else None


def judge_hit(state, cfg, frame, result, result2=None):
    """判定本次检测是否算“画面是暂停的”。返回 (是否命中, 命中来源)。

    三条通道（或的关系，任一成立即命中）：
      ring   —— 中央白色圆环判据达标（或该模式下是模板匹配）
      corner —— 左下角三角播放符号的模板匹配达标
      static —— 圆环接近达标 + 整帧没变化 + 图标区不是黑屏（浅色画面兜底）

    corner 通道是给「白底上看不见圆环、但暂停控制条一定会出现」的场景准备的：
    控制条左下角那个实心三角是纯形状，不吃亮度对比，白背景上照样看得见。
    """
    threshold = float(cfg.get("threshold", 0.6))
    score = state.last_score or 0.0
    if result and score >= threshold:
        return True, "ring"
    if result2 and (state.last_score2 or 0.0) >= float(cfg.get("threshold2", 0.55)):
        return True, "corner"

    # static 通道存在的原因：背景很亮时圆环的对比度物理上不够，只能改看“画面有没有在动”。
    #
    # 但它不能只看 diff：视频内容本身静止时（片头水墨、定格镜头、慢镜头、缓冲卡顿），
    # 画面同样一点都不动，光凭 diff 会把它们全判成暂停。实测水墨片头这类画面
    # 圆环得分只有 0.22，却因为 diff 一直低于阈值而反复误点。
    # 所以要求圆环得分已经接近阈值（确实有圆环结构，只是没到线），把纯静止画面挡在外面。
    if not cfg.get("motion_fallback"):
        return False, None
    if max(score, state.last_score2 or 0.0) < MOTION_MIN_SCORE:
        # 画面里没有圆环结构，只是没动——片头、定格、卡顿都属于这种情况
        return False, None
    # 用 or 而不是 get 的默认值：面板保存过的配置里该字段可能是 null，
    # key 存在时 get 的默认值不生效，float(None) 会直接抛异常
    if state.last_diff is None or state.last_diff > float(cfg.get("static_diff") or 1.5):
        return False, None
    bright = state.detector.icon_brightness(frame)
    if bright is None or bright < MOTION_MIN_BRIGHTNESS:
        # 屏幕黑着的时候画面同样完全静止，但点它没有意义
        return False, None
    return True, "static"


def detection_loop(state):
    while state.running:
        try:
            cfg = state.config["detection"]
            auto = bool(cfg.get("auto"))
            ready = state.detector.ready()

            if auto and not ready:
                # 别静默失败：只在第一次进入“开着但没标定”状态时提示一次
                if state._ready_warned != "not-ready":
                    state._ready_warned = "not-ready"
                    state.log(
                        "自动检测已开启，但%s，不会触发" % state.detector.ready_hint(),
                        "warn",
                    )
                state.last_score = None
                state.last_score2 = None
                state.hit_streak = 0
            elif auto and ready:
                state._ready_warned = None
                frame = state.latest_frame()
                if frame is not None:
                    # 先算帧间差异：浅色背景下圆环判据会失效，改用“画面是否静止”兜底
                    sig = state.detector.signature(frame)
                    if state.last_sig is not None:
                        state.last_diff = state.detector.frame_diff(state.last_sig, sig)
                    else:
                        state.last_diff = None
                    state.last_sig = sig

                    result = state.detector.detect(frame)
                    state.last_score = result["score"] if result else 0.0
                    # 第二图标位（左下角三角）只在标定过且开关打开时才跑，省算力
                    result2 = (
                        state.detector.detect_second(frame)
                        if state.detector.use_second() and state.detector.template2 is not None
                        else None
                    )
                    state.last_score2 = result2["score"] if result2 else 0.0
                    cooldown = float(cfg.get("cooldown_s"))
                    need = max(1, int(cfg.get("confirm_frames", 2)))
                    now = time.time()

                    hit, kind = judge_hit(state, cfg, frame, result, result2)
                    if hit:
                        state.hit_streak += 1
                        state.last_kind = kind
                    else:
                        state.hit_streak = 0
                        state.last_kind = None

                    if (
                        state.hit_streak >= need
                        and not state.servo.sweeping
                        and now - state.last_trigger >= cooldown
                    ):
                        state.last_trigger = now
                        state.hit_streak = 0
                        reason = REASONS.get(state.last_kind, "画面静止")
                        diff_text = "n/a" if state.last_diff is None else "%.1f" % state.last_diff
                        best_result = result2 if state.last_kind == "corner" else result
                        best_score = (
                            state.last_score2 if state.last_kind == "corner" else state.last_score
                        )
                        state.log(
                            "连续 %d 帧判定为暂停（%s，匹配度 %.3f / 画面变化 %s），自动触发点击"
                            % (need, reason, best_score or 0.0, diff_text),
                            "click",
                        )
                        state.snapshot_event(frame, best_score, "auto", best_result)
                        state.servo.click()
                        state.last_kind = None
            else:
                state._ready_warned = None
                state.last_score = None
                state.last_score2 = None
                state.hit_streak = 0
                state.last_kind = None
                # 关掉自动检测时丢掉帧间基准，重新开启时第一帧只做基准不判差异
                state.last_sig = None
                state.last_diff = None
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
                "stats": frame_stats(state.latest_frame()),
                "exposure": avctl.status(state.camera_index()) if state.camera else None,
                "avctl_ready": avctl.AVAILABLE,
            },
            "servo": {
                "connected": state.servo.connected,
                "error": state.servo.error,
                "angle": state.servo.current_angle,
                "pulse": state.servo.current_pulse,
                "sweeping": state.servo.sweeping,
            },
            "template_ready": state.detector.template is not None if state.detector else False,
            "calibrated": bool(state.config.get("icon_center")),
            "detection_ready": state.detector.ready() if state.detector else False,
            "use_template": state.detector.use_template() if state.detector else False,
            "last_score": state.last_score,
            "last_score2": state.last_score2,
            "second_template_ready": bool(state.detector and state.detector.template2 is not None),
            "hit_streak": state.hit_streak,
            "last_trigger": state.last_trigger,
            "last_diff": state.last_diff,
            "last_kind": state.last_kind,
            "motion_static": (
                state.last_diff is not None
                and state.last_diff <= float(state.config["detection"].get("static_diff") or 1.5)
            ),
            "events": state.event_meta(),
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
    # 曝光参数单独走 /api/camera/exposure，改它不应该重启摄像头
    new_camera = {k: v for k, v in state.config["camera"].items() if k != "exposure"}
    old_camera_cmp = {k: v for k, v in old_camera.items() if k != "exposure"}
    if new_camera != old_camera_cmp:
        state.start_camera()
    elif state.config["camera"].get("exposure") != old_camera.get("exposure"):
        state.apply_exposure(log=True)
    if state.config["servo"] != old_servo:
        state.servo.reconfigure()
        state.servo.connect()
    state.log("配置已保存", "ok")
    return jsonify(ok=True, config=state.config)


@app.route("/api/camera/exposure", methods=["GET", "POST"])
def api_camera_exposure():
    """摄像头曝光控制。

    OpenCV 的 AVFoundation 后端不支持曝光，这里直接走 AVFoundation 的设备对象。
    返回里带 before / after 读回值：读回没变就是这台相机不认这个参数。
    """
    if request.method == "GET":
        return jsonify(
            ok=True,
            available=avctl.AVAILABLE,
            exposure=avctl.status(state.camera_index()),
            stats=frame_stats(state.latest_frame()),
        )

    data = request.get_json(force=True) or {}
    mode = (data.get("mode") or "auto").strip()
    if mode not in ("auto", "manual", "locked"):
        return jsonify(ok=False, error="模式只能是 auto / manual / locked")

    def num(key):
        value = data.get(key)
        if value in (None, ""):
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    conf = {"mode": mode, "bias": num("bias"),
            "duration_ms": num("duration_ms"), "iso": num("iso")}
    if mode == "manual" and not (conf["duration_ms"] and conf["iso"]):
        return jsonify(ok=False, error="手动曝光要同时填快门时间（ms）和 ISO")

    result = avctl.apply(state.camera_index(), mode=mode, bias=conf["bias"],
                         duration_ms=conf["duration_ms"], iso=conf["iso"])
    # 只有真的生效了才记进配置，避免把不支持的值持久化
    if result.get("ok"):
        state.config["camera"]["exposure"] = conf
        save_config(state.config)
        after = result.get("after") or {}
        dur = after.get("duration_s")
        state.log(
            "曝光已改为 %s：快门 %s ms，ISO %s，补偿 %s EV"
            % (after.get("mode_label") or mode,
               "--" if dur is None else round(dur * 1000, 1),
               after.get("iso") if after.get("iso") is not None else "--",
               after.get("bias")),
            "ok",
        )
    else:
        state.log("曝光调整失败：%s" % result.get("error"), "error")

    return jsonify(
        ok=bool(result.get("ok")),
        error=result.get("error"),
        warnings=result.get("warnings"),
        before=result.get("before"),
        exposure=result.get("after") or avctl.status(state.camera_index()),
        stats=frame_stats(state.latest_frame()),
    )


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


@app.route("/api/events/<int:eid>.jpg")
def api_event_image(eid):
    for event in state.events:
        if event["id"] == eid:
            return Response(event["jpeg"], mimetype="image/jpeg")
    return jsonify(ok=False, error="截图已过期"), 404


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
    state.log(f"已标定播放图标位置：{state.config['icon_center']}", "ok")
    return jsonify(ok=True, icon=state.config["icon_center"])


@app.route("/api/calibrate/icon2", methods=["POST"])
def api_set_icon2():
    """标定第二图标位：暂停时控制条左下角的三角播放符号。"""
    data = request.get_json(force=True)
    frame = state.latest_frame()
    if frame is None:
        return jsonify(ok=False, error="摄像头无画面"), 503
    ok = state.detector.set_template2_at(frame, data["x"], data["y"], data.get("size"))
    if not ok:
        return jsonify(ok=False, error="图标区域超出屏幕范围")
    save_config(state.config)
    state.log(f"已标定第二图标位（左下角三角）：{state.config['icon_center2']}", "ok")
    return jsonify(ok=True, icon=state.config["icon_center2"])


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
    state.log("已清除图标标定与模板（需重新点选图标）", "info")
    return jsonify(ok=True)


@app.route("/api/detection/preview", methods=["POST"])
def api_preview():
    frame = state.latest_frame()
    if frame is None:
        return jsonify(ok=False, error="摄像头无画面"), 503
    result = state.detector.detect(frame)
    result2 = (
        state.detector.detect_second(frame)
        if state.detector.use_second() and state.detector.template2 is not None
        else None
    )
    if result is None and result2 is None:
        msg = "本次未检测到播放图标"
        if not state.detector.ready():
            msg = "检测条件不足：" + state.detector.ready_hint()
        return jsonify(ok=False, error=msg)
    payload = jsonify(
        ok=True,
        score=result["score"] if result else None,
        score2=result2["score"] if result2 else None,
        loc=list(result["loc"]) if result else None,
        size=list(result["size"]) if result else None,
    )
    return payload


@app.route("/api/servo/click", methods=["POST"])
def api_click():
    # 先抓帧再动作：舵机要动 0.65s，抓完再截时间点更贴近“按下那一刻”
    frame = state.latest_frame()
    ok = state.servo.click()
    if frame is not None:
        state.snapshot_event(frame, state.last_score, "manual")
    state.log("手动触发一次点击：%s" % ("成功" if ok else "失败"), "click" if ok else "error")
    return jsonify(ok=ok, error=None if ok else state.servo.error)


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
