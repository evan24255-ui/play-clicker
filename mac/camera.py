"""Mac 摄像头采集：OpenCV + AVFoundation，后台线程持续取帧。

source 支持：
- 0 / 1 / 2 ...   本地摄像头序号（Mac 内置通常是 0）
- "http://..."   网络 MJPEG 流
- "rtsp://..."   RTSP 流
"""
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
        self.frame_size = None   # 实际取到的帧尺寸，供 Web 画布坐标映射使用
        self._frame = None
        self._display = None
        self._jpeg = None
        self._lock = threading.Lock()
        self._running = False
        self._thread = None
        self._cap = None

    def _source(self):
        raw = self.cfg.get("source", "0")
        if isinstance(raw, int):
            return raw
        text = str(raw).strip()
        if text.lower() in ("auto", "csi", "usb", ""):
            return 0
        return int(text) if text.lstrip("-").isdigit() else text

    def start(self):
        source = self._source()
        if isinstance(source, str) and "://" in source:
            self._cap = cv2.VideoCapture(source)
            self.backend = "network"
        else:
            # macOS 上显式指定 AVFoundation，避免选到不存在的其他后端
            self._cap = cv2.VideoCapture(source, cv2.CAP_AVFOUNDATION)
            self.backend = "AVFoundation#%s" % source

        if not self._cap.isOpened():
            self.error = (
                "无法打开摄像头 %s。请到 系统设置 → 隐私与安全性 → 摄像头 "
                "给运行服务的终端/Python 授权，或检查设备是否被占用。" % source
            )
            self._cap.release()
            self._cap = None
            self.backend = None
            raise RuntimeError(self.error)

        self._cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
        self._cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
        self.error = None
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True, name="camera")
        self._thread.start()
        return self.backend

    def _loop(self):
        interval = 1.0 / max(1, int(self.cfg.get("fps", 10)))
        while self._running:
            try:
                ok, frame = self._cap.read() if self._cap is not None else (False, None)
                if ok and frame is not None:
                    fh, fw = frame.shape[:2]
                    if self.frame_size != (fw, fh):
                        self.frame_size = (fw, fh)
                    # 缩略图必须保持与原始帧相同的宽高比，否则 Web 画布里
                    # 正方形图标框会被拉成长方形，点击坐标也会错位。
                    disp_w = 320
                    disp_h = max(1, int(round(disp_w * fh / float(fw))))
                    display = cv2.resize(frame, (disp_w, disp_h), interpolation=cv2.INTER_LINEAR)
                    ok_enc, buf = cv2.imencode(
                        ".jpg", display, [cv2.IMWRITE_JPEG_QUALITY, 60]
                    )
                    jpeg = buf.tobytes() if ok_enc else None
                    with self._lock:
                        self._frame = frame
                        self._display = display
                        self._jpeg = jpeg
            except Exception as exc:
                self.error = str(exc)
            time.sleep(interval)

    def get_frame(self):
        with self._lock:
            return self._frame.copy() if self._frame is not None else None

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
        if self._cap is not None:
            self._cap.release()
            self._cap = None
        with self._lock:
            self._frame = None
            self._display = None
            self._jpeg = None
