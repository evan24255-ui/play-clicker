"""macOS 摄像头硬件曝光控制（AVFoundation + PyObjC）。

为什么要单独一个模块：
OpenCV 的 AVFoundation 采集后端只实现了分辨率与帧率三个属性
（cap_avfoundation_mac.mm 的 setProperty 只有 FRAME_WIDTH / FRAME_HEIGHT / FPS
三个分支），CAP_PROP_EXPOSURE / BRIGHTNESS / GAIN 全部落进 default 分支，
set 返回 False、get 返回 0，等于完全不支持。所以曝光只能绕开 OpenCV，
直接拿 AVCaptureDevice 改——它和 OpenCV 用的是同一台设备、同一个进程，
改完对采集流立刻生效。

注意：不是所有 UVC 相机都吃这套。相机没开始采集时 ISO 读 0、曝光时间是
nan，各种 isXxxSupported 也一律 False，因此这里不依赖那些能力查询，
而是「先设、再读回、比对前后值」，读回没变就说明这台相机不支持。
"""
import time

AVAILABLE = True
IMPORT_ERROR = ""
try:
    import AVFoundation as _AVF
    from CoreMedia import CMTimeGetSeconds, CMTimeMakeWithSeconds
except Exception as exc:  # PyObjC 没装（或用的是不支持的系统 Python）
    _AVF = None
    AVAILABLE = False
    IMPORT_ERROR = str(exc)

MODE_LABELS = {0: "锁定", 1: "单次自动", 2: "连续自动", 3: "手动"}
MODE_LOCKED = 0
MODE_AUTO = 1
MODE_CONTINUOUS = 2
MODE_CUSTOM = 3


def _devices():
    if not AVAILABLE:
        return []
    try:
        return list(_AVF.AVCaptureDevice.devicesWithMediaType_(_AVF.AVMediaTypeVideo))
    except Exception:
        return []


def _device(index=0):
    """按 OpenCV 的序号取设备：两者枚举顺序一致，source=0 就是第一台。"""
    devs = _devices()
    if not devs:
        return None
    try:
        idx = int(index)
    except (TypeError, ValueError):
        idx = 0
    if 0 <= idx < len(devs):
        return devs[idx]
    return devs[0]


def _seconds(cmtime):
    try:
        value = float(CMTimeGetSeconds(cmtime))
        if value != value:  # nan
            return None
        return round(value, 6)
    except Exception:
        return None


def status(index=0):
    """读回当前曝光参数。相机没在采集时大部分字段会是 None。"""
    if not AVAILABLE:
        return {"ok": False, "error": "未安装 PyObjC，无法控制曝光（%s）" % IMPORT_ERROR}
    dev = _device(index)
    if dev is None:
        return {"ok": False, "error": "没有找到视频设备"}
    info = {"ok": True, "index": index}
    try:
        info["name"] = str(dev.localizedName())
        info["uid"] = str(dev.uniqueID())
        mode = int(dev.exposureMode())
        info["mode"] = mode
        info["mode_label"] = MODE_LABELS.get(mode, str(mode))
        info["duration_s"] = _seconds(dev.exposureDuration())
        iso = float(dev.ISO())
        info["iso"] = round(iso, 1) if iso else None
        info["bias"] = round(float(dev.exposureTargetBias()), 2)
        info["bias_min"] = round(float(dev.minExposureTargetBias()), 2)
        info["bias_max"] = round(float(dev.maxExposureTargetBias()), 2)
    except Exception as exc:
        info["error"] = "读取出错：%s" % exc
    return info


def _lock(dev, tries=6):
    """锁设备配置。相机刚启动或正在切格式时会短暂失败，重试几次。"""
    last = None
    for _ in range(tries):
        try:
            ok, err = dev.lockForConfiguration_(None)
        except Exception as exc:
            return False, str(exc)
        if ok:
            return True, None
        last = err
        time.sleep(0.08)
    return False, str(last) if last else "lockForConfiguration 失败"


def apply(index=0, mode="auto", bias=None, duration_ms=None, iso=None):
    """设置曝光并返回前后读回值。

    mode="auto"   自动曝光，可选 bias（-3 ~ +3 EV）
    mode="manual" 手动，需要 duration_ms 与 iso
    mode="locked" 锁定当前曝光（画面彻底不动，适合作业时抗闪烁）
    """
    if not AVAILABLE:
        return {"ok": False, "error": "未安装 PyObjC，无法控制曝光（%s）" % IMPORT_ERROR}
    dev = _device(index)
    if dev is None:
        return {"ok": False, "error": "没有找到视频设备"}

    before = status(index)
    result = {"ok": False, "before": before, "request": {
        "mode": mode, "bias": bias, "duration_ms": duration_ms, "iso": iso}}
    warnings = []
    locked = False
    try:
        locked, lerr = _lock(dev)
        if not locked:
            result["error"] = "无法锁定摄像头配置：%s" % lerr
            return result

        if mode == "manual":
            if not duration_ms or not iso:
                result["error"] = "手动曝光需要同时给出快门时间与 ISO"
                return result
            duration = CMTimeMakeWithSeconds(float(duration_ms) / 1000.0, 1000000)
            dev.setExposureModeCustomWithDuration_ISO_completionHandler_(
                duration, float(iso), None)
        elif mode == "locked":
            try:
                dev.setExposureMode_(MODE_LOCKED)
            except Exception as exc:
                warnings.append("锁定曝光失败：%s" % exc)
        else:
            target = MODE_CONTINUOUS
            try:
                if not dev.isExposureModeSupported_(target):
                    target = MODE_AUTO
                dev.setExposureMode_(target)
            except Exception as exc:
                warnings.append("切自动曝光失败：%s" % exc)
            if bias is not None:
                try:
                    dev.setExposureTargetBias_completionHandler_(float(bias), None)
                except Exception as exc:
                    warnings.append("设置曝光补偿失败：%s" % exc)
    except Exception as exc:
        warnings.append("设置出错：%s" % exc)
    finally:
        if locked:
            try:
                dev.unlockForConfiguration()
            except Exception:
                pass

    time.sleep(0.35)  # 等驱动把新参数应用上去再读回
    after = status(index)
    result["after"] = after
    if warnings:
        result["warnings"] = warnings
    changed = any(before.get(k) != after.get(k)
                  for k in ("mode", "duration_s", "iso", "bias"))
    result["ok"] = bool(changed)
    if not changed:
        result["error"] = "参数已提交，但读回没有变化——这台相机很可能不支持该项"
    return result
