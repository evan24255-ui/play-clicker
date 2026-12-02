# play-clicker / mac 端

Mac mini 负责图像采集与匹配计算，树莓派只负责执行舵机动作。
Web 面板在 Mac 上：`http://localhost:8000`。

> 仓库总览见 [../README.md](../README.md)。

## 架构与效率

```
Mac mini (本项目)                  树莓派 3B (pi/servo_server.py)
┌──────────────────────┐          ┌────────────────────┐
│ 摄像头采集 (OpenCV)   │          │ 轻量 HTTP 服务      │
│ 圆环/模板匹配          │  HTTP   │ pigpio PWM -> SG90 │
│ Flask Web 面板        │ ──────> │ /api/servo/*       │
└──────────────────────┘          └────────────────────┘
```

**效率会明显提升，主要提升在树莓派一侧：**

- 之前 Pi 3B 同时跑摄像头取帧、OpenCV 圆环检测、MJPEG 推流和 Flask 面板，CPU 曾长期 90% 左右，并出现瞬时欠压降频（`0x50005`）。
- 现在 Pi 上只剩一个很小的 HTTP 服务 + pigpio PWM，空闲 CPU 接近 0，欠压和降频基本消失；接口调用只有几十字节的 JSON，局域网往返通常 5–20ms，相对 4 秒的检测间隔可以忽略。
- Mac 的 CPU/内存和 AVFoundation 摄像头通路都远强于 Pi 3B，检测可以跑得更稳、更快；视频回显也不再和识别抢 Pi 的算力。
- 注意：整体延迟不会“数量级”下降，因为瓶颈本来就是 3–5 秒一次的检测周期；真正的收益是 **Pi 不再被拖垮、系统稳定性大幅提升**，同时 Mac 侧可以更容易提高分辨率/帧率。

## 接线（舵机仍在树莓派上）

| SG90 线色 | 接到 | 说明 |
|---|---|---|
| 棕 / 黑 | GND | 与树莓派 GND、外部电源 GND 共地 |
| 红 | 外部 5V | 不要接树莓派的 3.3V / 5V 引脚 |
| 橙 / 黄 | GPIO18（BCM） | PWM 信号线，由 pigpio 输出 |

建议舵机电源两端并一个 1000µF 电容，减少点击瞬间的电流尖峰。

## 一、树莓派执行端（已部署）

执行端文件在本项目 `pi/` 目录，已部署到 Pi 的 `/home/evan/work/pi-play-clicker/`：

- `servo_server.py`：轻量 HTTP 服务，端口 **8001**，只做 pigpio PWM，不跑识别/视频。
- `pi-servo.service`：systemd 单元，开机自启。

当前状态：

- `play-clicker`（原来的完整识别+Web 服务）已 **stop + disable**，避免 Pi 再做识别。
- `pi-servo` 和 `pigpiod` 保持 active。
- 想恢复旧服务：`sudo systemctl enable --now play-clicker && sudo systemctl disable --now pi-servo`。

手动检查：

```bash
ssh pi3b 'curl -s "http://127.0.0.1:8001/api/status?token=change-me"'
# {"ok": true, "angle": 120.0, "pulse": 1833, "servo_connected": true, ...}
```

执行端接口（GET + `token` 参数）：

| 路径 | 作用 |
|---|---|
| `/api/status` | 连接状态、当前角度/脉宽、IP |
| `/api/servo/set?angle=&pmin=&pmax=` | 设置角度 |
| `/api/servo/click?idle=&press=&hold=&detach=` | 一次点击 |
| `/api/servo/home?angle=&detach=` | 回位 |
| `/api/servo/detach` | 松开 PWM |

`detach=1` 会在动作后停止 PWM，避免舵机持续受力抖动；下一次指令会自动重新输出。

点击时序：回位 → 等待 200ms 到位 → 到点击角 → 保持 `hold_ms`（至少 200ms）→ 回位 → 等待 200ms → 松开。一次点击约 0.65 秒；`hold_ms` 默认 250ms。之前只有 120ms 保持时间时，SG90 来不及完成 120°→85° 的行程，表现为“响应不正常”。

## 二、Mac 端

```bash
cd ~/work/play-clicker/mac
./start.sh
```

浏览器打开 `http://localhost:8000`。

`start.sh` 使用 `.venv-system`（基于 `/usr/bin/python3`）而不是 WorkBuddy 自带 Python。这一点很重要：命令行 Python 的摄像头权限会归属到启动它的 App，如果用 WorkBuddy 的 Python，macOS 可能把请求算成 WorkBuddy 的行为，导致即使“终端”已授权仍打不开摄像头。

### 摄像头权限（USB 摄像头打不开的原因）

系统能枚举到 `USB2.0 PC CAMERA`（AVFoundation 索引 0），但 OpenCV 报：

```
OpenCV: not authorized to capture video (status 0), requesting...
```

这是 **macOS 摄像头隐私权限** 问题，不是设备或代码问题。处理办法：

1. `系统设置 → 隐私与安全性 → 摄像头`，给 **运行 start.sh 的终端 / iTerm2** 勾选摄像头权限（列表里没有“+”按钮，App 首次请求后才会出现）。
2. 授权后**彻底退出终端再重新打开**，然后重新 `./start.sh`；权限经常要重启 App 才生效。
3. 若列表里没有终端，可在终端执行 `tccutil reset Camera com.apple.Terminal`（iTerm2 用 `com.googlecode.iterm2`），再启动服务触发重新弹窗。
4. 若仍打不开，确认摄像头没被 OBS / 其他 App 占用；`camera.source` 填 `0` 即 USB 摄像头。

### 配置

| 字段 | 说明 |
|---|---|
| `camera.source` | `0` = USB 摄像头；也支持 `1` 或 `http://...` / `rtsp://...` |
| `camera.exposure` | 曝光设置，`{mode: auto/manual/locked, bias, duration_ms, iso}`，由面板「画面曝光」写入 |
| `servo.base_url` | `http://192.168.5.19:8001` |
| `servo.token` | 与 `pi/servo_server.py` 的 `TOKEN` 一致（默认 `change-me`） |
| `servo.idle_angle` / `press_angle` | 起始角 / 点击角，默认沿用树莓派已校准的 120° / 85° |
| `detection.match_mode` | `ring`（白色圆环，默认）/ `gray` / `edge`；面板上的「使用图标模板」开关就是在 ring 与后两者之间切 |
| `detection.confirm_frames` | 连续命中几帧才触发，默认 2 |
| `detection.cooldown_s` | 两次触发最小间隔，默认 10s |
| `detection.threshold` | 圆环判据阈值，默认 0.75（深底真圆环 0.99，浅底半透明圆环 0.85，伪结构 ≤0.5） |
| `detection.use_second` | 是否启用第二图标位（左下角三角），默认开 |
| `detection.threshold2` | 三角位模板匹配阈值，默认 0.75（平坦区虚高、时间数字能到 0.62，别调太低） |
| `detection.icon2_size` | 三角位模板边长，默认 28px（三角本身约 16×22） |
| `icon_center2` | 三角位标定坐标，由面板「点选 ▶ 位」写入 |

网页缩略图会按原始帧的宽高比缩放（1280×720 → 320×180），画布也使用摄像头实际帧尺寸做坐标映射，因此正方形图标框在页面上仍是正方形，点选坐标不会错位。

## 三、Web 面板使用

1. 顶部确认 **摄像头** 和 **执行端在线** 两个徽章；不亮就点“测试连接”或检查摄像头权限。
2. “框选屏幕”圈住手机屏幕，或“自动定位屏幕”。
3. “点选图标”点击暂停画面中的白色圆环，或“自动找图标”。
4. 暂停画面里控制条左下角有个三角播放符号，点“点选 ▶ 位”在它上面点一下，作为第二个识别位。
5. “舵机校准”里扫掠并“记录为起始角度 / 点击角度”。
6. 先“立即点击一次”验证机械动作，再打开“自动检测”。

检测逻辑：中央圆环判据 **或** 左下角三角模板匹配 → 连续 2 帧命中 → 冷却 10 秒后调用树莓派点击。

补充：

- **「第二图标位（左下角 ▶）」**解决白底画面完全判不出圆环的问题：实测某帧环带 215 / 内圈 204 / 外圈 202，只剩 10 级灰度差，得分 0.179，调阈值救不回来。而暂停时控制条左下角的三角是纯形状，白底上照样清楚，用模板匹配能到 0.85 以上。它与中央位同时检测，任一位达标即触发。标定后留意“左下角三角匹配度”：暂停时 0.85+，播放时掉到 0.4 以下就算标对了。
- **「使用图标模板」开关**默认关闭。关闭时只按圆环亮度判断，不需要模板图；打开后走灰度/边缘模板匹配，需先采样图标。这个开关只管中央位，不影响左下角三角位。
- **「画面静止兜底」基本用不上了**：分母下限从 60 抬到 120 之后，浅色画面的圆环得分掉到 0.2 以下，够不到它 0.50 的门限；白底漏检现在由左下角三角位负责。这条通道原本是为「背景 230 以上、圆环最多只有 25 级对比（拿不到 0.60 分）」准备的，但只看「画面不动」会误判片头水墨、定格镜头、缓冲卡顿（实测 3 分钟误点 3 次），所以一直默认关闭，现在保持关闭即可。
- **「最近触发」**在预览下方，每次触发（自动或手动）都会留一张带绿圈的截图，横向滚动，点开可放大。只存内存最近 12 张。
- **「事件」**日志会记录自动触发、手动点击、摄像头/执行端异常；自动检测开着但没标定时会给红字提示，不会静默不动作。

## 四、Mac 端 API

| 路径 | 说明 |
|---|---|
| `GET /` | Web 面板 |
| `GET /video` | MJPEG 视频流 |
| `GET /api/state` | 配置、摄像头/执行端状态、匹配度、日志 |
| `POST /api/config` | 保存配置 |
| `POST /api/calibrate/*` | ROI / 图标标定 |
| `POST /api/detection/preview` | 测一次匹配度 |
| `POST /api/servo/click` / `home` / `detach` / `angle` / `sweep` | 转发到树莓派 |
| `POST /api/servo/ping` | 测试执行端连接 |

## 五、ESP8266 方案（已停用，仅留档）

`legacy/esp8266/` 下的 `esp8266_servo.ino` 和 `esp8266.py` 是上一版 ESP8266 直驱方案，现已不再使用。
结论仍然成立：ESP8266 **可以**用 GPIO 直接驱动舵机（软件 50Hz PWM，信号接 GPIO5/D1），但要独立 5V 供电 + 共地，避开 GPIO0/2/15；只是当前架构改用树莓派执行端，稳定性更好。

## 全局约定

仓库在 `~/work/play-clicker`，Mac 端代码在 `mac/`，启动 `cd ~/work/play-clicker/mac && ./start.sh`。
Pi 上执行端部署在 `/home/evan/work/pi-play-clicker`（对应仓库 `pi/`）。
Mac 项目统一放 `~/work/<项目名>`。
