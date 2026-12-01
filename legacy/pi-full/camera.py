"""摄像头采集：优先 CSI(picamera2)，失败回退 USB(OpenCV)。后台线程持续取帧。"""
import threading
import time

import cv2


class Camera:
    def __init__(self, cfg):
        self.cfg = cfg
        self.width = int(cfg["width"])
        self.height = int(cfg["height"])
        self.backend = None
        self.error = None
        self._frame = None
        self._display = None
        self._jpeg = None
        self._lock = threading.Lock()
        self._running = False
        self._thread = None
        self._picam = None
        self._cap = None

    def start(self):
        source = self.cfg.get("source", "auto")
        if source in ("auto", "csi"):
            try:
                from picamera2 import Picamera2

                self._picam = Picamera2()
                conf = self._picam.create_preview_configuration(
                    main={"size": (self.width, self.height), "format": "RGB888"}
                )
                self._picam.configure(conf)
                self._picam.start()
                time.sleep(0.6)
                self.backend = "picamera2"
                self.error = None
            except Exception as exc:
                self.error = f"CSI 摄像头不可用：{exc}"
                if source == "csi":
                    raise RuntimeError(self.error)

        if self.backend is None:
            self._cap = cv2.VideoCapture(0)
            if not self._cap.isOpened():
                raise RuntimeError(self.error or "未找到 USB 摄像头 /dev/video0")
            self._cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
            self._cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
            self.backend = "opencv"
            self.error = None

        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True, name="camera")
        self._thread.start()
        return self.backend

    def _loop(self):
        interval = 1.0 / max(1, int(self.cfg.get("fps", 10)))
        while self._running:
            frame = None
            try:
                if self.backend == "picamera2":
                    arr = self._picam.capture_array()
                    if arr.ndim == 2:
                        frame = cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)
                    elif arr.shape[2] == 2:
                        frame = cv2.cvtColor(arr, cv2.COLOR_YUV2BGR_YUYV)
                    elif arr.shape[2] == 3:
                        frame = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
                else:
                    ok, img = self._cap.read()
                    if ok:
                        frame = img
                if frame is not None:
                    # 缩略图只给网页回显用，检测始终用全分辨率帧
                    display = cv2.resize(frame, (320, 240), interpolation=cv2.INTER_LINEAR)
                    ok, buf = cv2.imencode(".jpg", display, [cv2.IMWRITE_JPEG_QUALITY, 60])
                    jpeg = buf.tobytes() if ok else None
                    with self._lock:
                        self._frame = frame
                        self._display = display
                        self._jpeg = jpeg
            except Exception as exc:
                self.error = str(exc)
            time.sleep(interval)

    def get_frame(self):
        with self._lock:
            if self._frame is None:
                return None
            return self._frame.copy()

    def get_display_frame(self):
        with self._lock:
            return self._display.copy() if self._display is not None else None

    def get_jpeg(self):
        with self._lock:
            return self._jpeg

    def stop(self):
        self._running = False
        if self._thread is not None:
            self._thread.join(timeout=2)
        if self._picam is not None:
            try:
                self._picam.stop()
            except Exception:
                pass
        if self._cap is not None:
            self._cap.release()
        self._frame = None
