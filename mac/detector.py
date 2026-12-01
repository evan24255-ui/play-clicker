"""播放图标检测：屏幕 ROI + 模板匹配，附带自动定位屏幕与自动找图标。"""
import os

import cv2
import numpy as np

TEMPLATE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "template.png")
# 第二图标位：暂停时控制条左下角的三角播放符号。它没有圆环结构，
# 只能用灰度模板匹配，和中央那个白圆环是两套完全独立的判据。
TEMPLATE2_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "template2.png")
# 匹配块的最小灰度标准差。TM_CCOEFF_NORMED 的分母就是块内标准差，
# 平坦区域（黑屏、纯白纸）分母趋近 0，噪声会被放大成虚高分：实测把标定点
# 挪到屏幕外暗区能拿到 0.63，比真三角旁边的数字区还高。先卡对比度再说。
SECOND_MIN_STD = 15.0


class Detector:
    def __init__(self, state):
        self.state = state
        self.template = None
        self.template2 = None
        self.load_template()

    # ---------- 模板持久化 ----------
    def load_template(self):
        for path, attr in ((TEMPLATE_PATH, "template"), (TEMPLATE2_PATH, "template2")):
            if os.path.exists(path):
                img = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
                if img is not None:
                    setattr(self, attr, img)
        return self.template is not None

    def save_template(self):
        if self.template is not None:
            cv2.imwrite(TEMPLATE_PATH, self.template)

    def clear_template(self):
        self.template = None
        self.template2 = None
        self.state.config["icon_center"] = None
        self.state.config["icon_center2"] = None
        for path in (TEMPLATE_PATH, TEMPLATE2_PATH):
            if os.path.exists(path):
                os.remove(path)

    # ---------- ROI ----------
    def roi_frame(self, frame):
        roi = self.state.config.get("roi")
        h, w = frame.shape[:2]
        if not roi:
            return frame, 0, 0
        x = max(0, min(w - 1, int(roi["x"])))
        y = max(0, min(h - 1, int(roi["y"])))
        rw = max(8, min(w - x, int(roi["w"])))
        rh = max(8, min(h - y, int(roi["h"])))
        return frame[y:y + rh, x:x + rw], x, y

    def set_roi(self, x, y, w, h):
        self.state.config["roi"] = {
            "x": int(x), "y": int(y), "w": int(w), "h": int(h)
        }

    def auto_roi(self, frame):
        """在整帧里找最大的疑似手机屏幕矩形（亮边界 + 长宽比过滤）。"""
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        blur = cv2.GaussianBlur(gray, (5, 5), 0)
        edges = cv2.Canny(blur, 45, 140)
        contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        fh, fw = gray.shape[:2]
        candidates = []
        for c in contours:
            x, y, w, h = cv2.boundingRect(c)
            area = w * h
            if area < 0.10 * fw * fh:
                continue
            ratio = w / float(h)
            if not (0.32 < ratio < 0.80 or 1.25 < ratio < 3.0):
                continue
            candidates.append((area, x, y, w, h))
        if not candidates:
            rw, rh = int(fw * 0.60), int(fh * 0.80)
            self.set_roi((fw - rw) // 2, (fh - rh) // 2, rw, rh)
            result = dict(self.state.config["roi"])
            result["fallback"] = True
            return result
        area, x, y, w, h = max(candidates)
        mx, my = int(w * 0.04), int(h * 0.04)
        x = max(0, x - mx)
        y = max(0, y - my)
        w = min(fw - x, w + 2 * mx)
        h = min(fh - y, h + 2 * my)
        self.set_roi(x, y, w, h)
        return dict(self.state.config["roi"])

    # ---------- 图标模板 ----------
    def auto_icon(self, frame):
        """用霍夫圆找白色圆环，返回全帧坐标下的圆心和半径。"""
        roi, ox, oy = self.roi_frame(frame)
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        blur = cv2.medianBlur(gray, 5)
        short = min(gray.shape[:2])
        min_r = max(12, int(short * 0.05))
        max_r = max(min_r + 10, int(short * 0.30))
        circles = cv2.HoughCircles(
            blur, cv2.HOUGH_GRADIENT, dp=1.2, minDist=60,
            param1=120, param2=25, minRadius=min_r, maxRadius=max_r,
        )
        if circles is None:
            return None
        best = None
        for cx, cy, r in np.round(circles[0]).astype(int):
            if r <= 0:
                continue
            outer = np.zeros_like(gray)
            inner = np.zeros_like(gray)
            cv2.circle(outer, (cx, cy), min(r + 4, short), 255, -1)
            cv2.circle(inner, (cx, cy), max(2, r - 6), 255, -1)
            ring = cv2.subtract(outer, inner) > 0
            ring_white = float((gray[ring] > 175).mean()) if ring.any() else 0.0
            inner_white = float((gray[inner > 0] > 175).mean()) if (inner > 0).any() else 0.0
            score = ring_white - 0.6 * inner_white
            if best is None or score > best[0]:
                best = (score, cx, cy, r)
        if best is None or best[0] < 0.30:
            return None
        _, cx, cy, r = best
        return {"x": int(ox + cx), "y": int(oy + cy), "r": int(r)}

    def _crop_template(self, frame, cx, cy, size, path, key, attr):
        """以全帧坐标裁一块灰度和存盘，同时写回配置里的标定坐标。"""
        roi, ox, oy = self.roi_frame(frame)
        size = int(size)
        if roi.shape[1] < size or roi.shape[0] < size:
            return False
        x0 = int(cx) - size // 2 - ox
        y0 = int(cy) - size // 2 - oy
        x0 = max(0, min(roi.shape[1] - size, x0))
        y0 = max(0, min(roi.shape[0] - size, y0))
        patch = roi[y0:y0 + size, x0:x0 + size]
        tpl = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
        setattr(self, attr, tpl)
        cv2.imwrite(path, tpl)
        self.state.config[key] = {"x": int(cx), "y": int(cy), "size": size}
        return True

    def set_template_at(self, frame, cx, cy, size=None):
        """以全帧坐标 (cx,cy) 为中心裁一块作为播放图标模板。"""
        if size is None:
            size = int(self.state.config["detection"].get("icon_size", 96))
        return self._crop_template(frame, cx, cy, size, TEMPLATE_PATH, "icon_center", "template")

    def set_template2_at(self, frame, cx, cy, size=None):
        """第二图标位：左下角的三角播放符号，尺寸小得多，单独存一份模板。"""
        if size is None:
            size = int(self.state.config["detection"].get("icon2_size", 28))
        # 太小（<16px）的模板在缩放和压缩下几乎没有辨识度，兜底放大一点
        return self._crop_template(frame, cx, cy, max(16, int(size)), TEMPLATE2_PATH, "icon_center2", "template2")

    # ---------- 白色圆环检测（亮度对比，兼容深/浅背景） ----------
    def detect_ring(self, frame):
        """在标定位置附近找白色圆环。

        判据：环带亮度同时高于其内侧和外侧（取两侧差异的较小值）。白色圆环无论
        视频背景是深是浅都满足这条；原判据「内圈更暗」在浅色视频背景上会失效。

        取两侧最小值而不是平均值，是为了排除「白色区域包围一个暗块」这种伪结构：
        那种情况外圈和环带一样亮，只有内圈暗，平均值会被拉高，最小值会归零。
        """
        icon = self.state.config.get("icon_center")
        if not icon:
            return None
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        h, w = gray.shape[:2]
        cx0, cy0 = int(icon["x"]), int(icon["y"])
        base = int(icon.get("size", 96)) / 2.0

        N = 60
        r_lo = max(20, int(base * 0.45))
        r_hi = min(100, int(base * 1.25))
        angles = np.linspace(0, 2 * np.pi, N, endpoint=False)
        radii = np.arange(max(4, r_lo - 16), r_hi + 17, dtype=np.int16)
        r_index = {int(r): i for i, r in enumerate(radii)}
        OFF_X = np.rint(np.outer(radii.astype(np.float64), np.cos(angles))).astype(np.int16)
        OFF_Y = np.rint(np.outer(radii.astype(np.float64), np.sin(angles))).astype(np.int16)

        def ring_brightness(cx, cy, r, offset=0):
            ri = r_index.get(int(r + offset))
            if ri is None:
                return None
            xs = cx + OFF_X[ri]
            ys = cy + OFF_Y[ri]
            valid = (xs >= 0) & (xs < w) & (ys >= 0) & (ys < h)
            if not valid.any():
                return None
            return float(gray[ys[valid], xs[valid]].mean())

        def search(cx_center, cy_center, span, step, r_step):
            best_score, best = -1.0, None
            for dcx in range(-span, span + 1, step):
                cx = cx_center + dcx
                if not (0 <= cx < w):
                    continue
                for dcy in range(-span, span + 1, step):
                    cy = cy_center + dcy
                    if not (0 <= cy < h):
                        continue
                    for r in range(r_lo, r_hi + 1, r_step):
                        ring = ring_brightness(cx, cy, r)
                        inner = ring_brightness(cx, cy, r, -12)
                        outer = ring_brightness(cx, cy, r, 12)
                        if ring is None or inner is None or outer is None:
                            continue
                        # 圆环的几何定义是「内外两侧都比环带暗」，所以取两侧较弱的
                        # 那个差异。用平均值会被一侧的同亮抵消掉：白屏上「大片白色
                        # 包围一个暗块」时，外圈和环带一样亮（差 0），但内圈很暗，
                        # 平均值仍显得很有对比，于是假阳性分数反而高于真圆环。
                        d_in = ring - inner
                        d_out = ring - outer
                        contrast = min(d_in, d_out)
                        # 归一化：除以 (255 - 背景亮度)，背景越亮分母越小，
                        # 保证浅色背景下的微弱对比也能得到合理分数。
                        #
                        # 下限 120（原来是 60，再早是 30）。这条线一路往上抬，是因为
                        # 它每次都在同一个地方出事：分母小 = 放大倍率高，而「内外两侧
                        # 都很亮」的画面上，几十级的微弱差异就能被放大成高分。
                        # 实测深色题牌 + 白色竖排汉字（内外侧都在 175 左右）：分母被压到
                        # 79，45 级差异算出 0.63，越过阈值误触；把下限抬到 120 后同一处
                        # 掉到 0.41。而真圆环内外只有 67~90，分母本来就有 176，不受影响。
                        denom = max(120.0, 255.0 - 0.5 * (inner + outer))
                        score = contrast / denom
                        if ring < 180:  # 环带本身必须足够亮
                            continue
                        if score > best_score:
                            best_score, best = score, (cx, cy, r)
            return best_score, best

        # 手机位置每次启动可能变化，搜索范围放宽到 ±35px（步长 5 仍很快）
        span = 35
        best_score, best = search(cx0, cy0, span, 5, 3)
        if best is not None:
            refine_score, refine = search(best[0], best[1], 3, 1, 1)
            if refine_score > best_score:
                best_score, best = refine_score, refine
        if best is None:
            return None
        cx, cy, r = best
        return {
            "score": float(max(0.0, min(1.0, best_score))),
            "loc": (cx - r, cy - r),
            "size": (r * 2, r * 2),
            "radius": r,
        }

    # ---------- 第二图标位：左下角三角 ----------
    def use_second(self):
        """是否启用第二图标位（暂停控制条左下角的三角）。"""
        return bool(self.state.config["detection"].get("use_second")) and bool(
            self.state.config.get("icon_center2")
        )

    def detect_second(self, frame):
        """在第二图标位附近做灰度模板匹配。

        三角是个实心小图案，没有圆环结构，圆环判据对它无效；改用
        TM_CCOEFF_NORMED（去均值归一化），对整块画面的亮度漂移不敏感，
        白底、深底都能用。

        只在标定点周围 ±span 的小窗口里找，而不是整帧搜索：三角旁边就是
        时间数字「09:59」，整帧搜索很容易被数字里的白色竖条骗到。
        """
        icon = self.state.config.get("icon_center2")
        if not icon or self.template2 is None:
            return None
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        h, w = gray.shape[:2]
        cfg = self.state.config["detection"]
        cx, cy = int(icon["x"]), int(icon["y"])
        span = max(8, int(cfg.get("second_search", 26)))
        x0, y0 = max(0, cx - span), max(0, cy - span)
        x1, y1 = min(w, cx + span), min(h, cy + span)
        win = gray[y0:y1, x0:x1]
        best_score, best_loc, best_size = -1.0, None, None
        # 手机可能被挪动几毫米，尺度也会跟着变，所以照样要多尺度
        for s in (0.85, 0.925, 1.0, 1.075, 1.15):
            tpl = cv2.resize(self.template2, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
            th, tw = tpl.shape[:2]
            if th >= win.shape[0] or tw >= win.shape[1]:
                continue
            res = cv2.matchTemplate(win, tpl, cv2.TM_CCOEFF_NORMED)
            _, mx, _, loc = cv2.minMaxLoc(res)
            if mx <= best_score:
                continue
            patch = win[loc[1]:loc[1] + th, loc[0]:loc[0] + tw]
            if patch.size == 0 or float(patch.std()) < SECOND_MIN_STD:
                continue
            best_score = float(mx)
            best_loc = (x0 + loc[0], y0 + loc[1])
            best_size = (tw, th)
        if best_loc is None:
            return None
        return {"score": best_score, "loc": best_loc, "size": best_size}

    # ---------- 画面变化（帧间差异） ----------
    def signature(self, frame):
        """缩到 160x90 灰度并轻度模糊，作为帧间比较用的指纹。

        缩小 + 模糊是为了忽略相机噪点：USB 摄像头静止画面也会有 1~3 的噪声，
        不处理的话“静止”永远判不出来。
        """
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        small = cv2.resize(gray, (160, 90), interpolation=cv2.INTER_AREA)
        return cv2.GaussianBlur(small, (5, 5), 0)

    @staticmethod
    def frame_diff(prev, cur):
        """两帧指纹的平均绝对差（0~255）。越小说明画面越静止。"""
        return float(np.mean(cv2.absdiff(prev, cur)))

    def icon_brightness(self, frame):
        """图标框内的平均亮度。

        用来挡掉“熄屏 / 黑屏”被误判成静止暂停：手机黑屏时画面同样完全不动，
        但那个场景下点击毫无意义。
        """
        icon = self.state.config.get("icon_center")
        if not icon:
            return None
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        h, w = gray.shape[:2]
        size = int(icon.get("size", 96))
        x0 = max(0, min(w - 1, int(icon["x"]) - size // 2))
        y0 = max(0, min(h - 1, int(icon["y"]) - size // 2))
        patch = gray[y0:min(h, y0 + size), x0:min(w, x0 + size)]
        if patch.size == 0:
            return None
        return float(patch.mean())

    # ---------- 就绪判断 ----------
    def use_template(self):
        """当前是否走模板匹配（否则为白色圆环判据）。"""
        mode = self.state.config["detection"].get("match_mode", "gray")
        return mode != "ring"

    def ready(self):
        """当前匹配方式是否具备检测条件。

        圆环判据只依赖图标圆心，不需要模板图；模板匹配才需要模板。
        之前统一用 template 判断，会出现「已标定但清过模板 → 自动检测静默不跑」。

        两个图标位是或的关系：只要有一个能跑，检测就该跑起来。
        """
        second_ok = self.use_second() and self.template2 is not None
        if self.use_template():
            return self.template is not None or second_ok
        return self.state.config.get("icon_center") is not None or second_ok

    def ready_hint(self):
        """未就绪时给用户看的提示。"""
        if self.use_second():
            if self.use_template():
                return "两个图标位都还没标定（中央图标模板 / 左下角三角）"
            return "尚未标定播放图标位置（中央圆环或左下角三角，任一即可）"
        if self.use_template():
            return "尚未采样图标模板"
        return "尚未标定播放图标位置"

    # ---------- 检测 ----------
    def detect(self, frame):
        mode = self.state.config["detection"].get("match_mode", "gray")
        if mode == "ring":
            return self.detect_ring(frame)
        if self.template is None:
            return None
        roi, _, _ = self.roi_frame(frame)
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        if mode == "edge":
            gray = cv2.Canny(cv2.GaussianBlur(gray, (3, 3), 0), 80, 180)
            base_template = cv2.Canny(
                cv2.GaussianBlur(self.template, (3, 3), 0), 80, 180
            )
        else:
            base_template = self.template
        if self.state.config["detection"].get("multiscale", True):
            scales = [0.85, 0.925, 1.0, 1.075, 1.15]
        else:
            scales = [1.0]
        best_score, best_loc, best_size = -1.0, None, None
        for s in scales:
            tpl = cv2.resize(base_template, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
            th, tw = tpl.shape[:2]
            if th > gray.shape[0] or tw > gray.shape[1]:
                continue
            res = cv2.matchTemplate(gray, tpl, cv2.TM_CCOEFF_NORMED)
            _, mx, _, loc = cv2.minMaxLoc(res)
            if mx > best_score:
                best_score, best_loc, best_size = float(mx), loc, (tw, th)
        if best_loc is None:
            return None
        return {"score": best_score, "loc": best_loc, "size": best_size}
