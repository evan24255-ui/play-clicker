# play-clicker

用摄像头识别 iPhone App 界面里的「播放/暂停」图标，并驱动舵机物理点击屏幕。

识别和 Web 面板跑在 Mac 上（算力强），树莓派只当一个很轻的舵机执行端（只做 pigpio PWM）。
两端通过局域网 HTTP 通信，**不依赖系统媒体事件**，纯图像识别驱动。

## 架构

```
Mac mini                              Raspberry Pi 3B
┌───────────────────────────┐         ┌──────────────────────┐
│ 摄像头采集 (OpenCV/AVF)    │         │ servo_server.py      │
│ 圆环亮度判据 + 连续帧确认   │ ──HTTP─>│ 只做 pigpio PWM       │
│ Flask Web 面板 :8000      │  :8001  │ SG90 点击            │
└───────────────────────────┘         └──────────────────────┘
```

早期版本是「树莓派自己采集 + 识别 + 推流 + 执行」一体的，Pi 3B 上 CPU 曾跑到 90%、偶发欠压降频。
现在把重活挪到 Mac，Pi 空闲 CPU 接近 0，稳定性提升明显。

## 目录结构

```
play-clicker/
├── mac/                    Mac 端：采集 + 识别 + Web 面板
│   ├── app.py              Flask 服务与自动检测循环
│   ├── camera.py           AVFoundation 摄像头采集
│   ├── detector.py         圆环亮度判据 + 模板匹配
│   ├── remote_servo.py     调用执行端的 HTTP 客户端
│   ├── templates/ static/  Web 面板
│   ├── config.example.json 配置模板
│   └── start.sh            一键启动
├── pi/                     树莓派执行端（可独立部署）
│   ├── servo_server.py     轻量 HTTP 舵机服务（:8001）
│   ├── servo.py            pigpio PWM 封装
│   ├── config.example.json 执行端配置模板
│   └── pi-servo.service    systemd 单元
├── docs/images/            GPIO 引脚图等文档配图
└── legacy/                 已废弃方案，仅留档
    ├── esp8266/            ESP8266 固件 + 客户端
    └── pi-full/            旧的树莓派一体版（已被 pi/servo_server.py 取代）
```

## 快速开始

### 1. 树莓派执行端

执行端目录需要这几个文件：`servo_server.py`、`servo.py`、`config.json`。

```bash
ssh pi@<pi-ip> 'mkdir -p /home/evan/work/pi-play-clicker'
scp pi/servo_server.py pi/servo.py pi@<pi-ip>:/home/evan/work/pi-play-clicker/
scp pi/config.example.json pi@<pi-ip>:/home/evan/work/pi-play-clicker/config.json
scp pi/pi-servo.service  pi@<pi-ip>:/tmp/
ssh pi@<pi-ip> 'sudo cp /tmp/pi-servo.service /etc/systemd/system/ && \
  sudo systemctl daemon-reload && \
  sudo systemctl enable --now pi-servo'
```

依赖：`sudo apt install pigpio python3`，并 `sudo systemctl enable --now pigpiod`。
单元里的 `WorkingDirectory` / `ExecStart` 按你的实际部署路径改。

部署后到 `config.json` 里把 `token` 改掉（默认 `change-me`），并填好 `gpio` / 起始角 / 点击角。

自检：

```bash
curl "http://<pi-ip>:8001/api/status?token=change-me"
```

### 2. Mac 端

```bash
cd mac
./start.sh          # 首次会自动建 venv、装依赖、复制 config.json
```

浏览器打开 `http://localhost:8000`。

> **macOS 摄像头权限**：必须用系统自带 `/usr/bin/python3` 建 venv（`start.sh` 默认如此）。
> 用其他发行版 Python（如 pyenv / 打包的 Python）会被 TCC 归到父 App 名下，导致
> `not authorized to capture video`。授权入口：`系统设置 → 隐私与安全性 → 摄像头`，
> 列表里不会出现「+」按钮，应用只在首次请求摄像头时自动出现。

### 3. 标定

1. **框选屏幕**：拖拽画出手机屏幕区域，或点「自动定位屏幕」
2. **点选图标**：在暂停画面上点那个白圈播放键，或「自动找图标」
3. **舵机校准**：设起始角 / 点击角，可扫掠观察后再记录
4. 打开 **自动检测**

## 硬件接线

![树莓派 3B/3B+/4B GPIO 引脚定义](docs/images/gpio-pinout.png)

本项目舵机信号接 **GPIO18**，对应**物理针脚 12**（上图右侧第 12 号）。

| SG90 线 | 颜色（常见） | 接到 |
|---|---|---|
| 信号 PWM | 橙 / 黄 | **GPIO18 → 物理针脚 12** |
| 电源 VCC | 红 | **外部 5V/2A 电源正极**（不建议用板载 5V，见下） |
| 地 GND | 棕 / 黑 | **物理针脚 6 / 9 / 14 / 20 / 25 / 30 / 34 / 39 任选一个**，并与外部电源负极共地 |

要点：

- **必须共地**。外部 5V 电源的负极要接到树莓派的任一 GND 针脚，否则 PWM 没有参考电平，舵机乱抖或不响应。
- **不要用板载 5V 给舵机供电**。上图 2、4 号针脚确实是 5V，但走的是板子供电通路，舵机堵转瞬间的电流会把整机电压拉低，树莓派直接重启。临时测试可以，长期运行一定要独立 5V。
- **信号是 3.3V 电平**，SG90 能识别，不用电平转换。
- 别用 GPIO0/2/15 之类影响启动模式的引脚；GPIO18 是硬件 PWM 通道，pigpio 用它最稳。
- 引脚图来源 raspigeek.com，3B / 3B+ / 4B 通用。

## 检测方式

两种判据，面板上可切换：

**圆环判据（默认，不用模板）** —— 只判断「有没有一个亮度明显高于内外圈的圆环」：

```
score = (圆周平均亮度 - 背景平均亮度) / (255 - 背景平均亮度)
```

归一化后深浅色背景都能用；不依赖模板图，换 App 主题、换手机都不用重新采样。

**模板匹配（可选）** —— 用采样得到的图标小块做 `matchTemplate`，可选灰度或边缘模式。
适合播放图标形状特殊、圆环判据不稳的场景。

两种方式都要求先标定播放图标位置：连续 `confirm_frames`（默认 2）帧超过
`threshold`（默认 0.80）才触发，再加 `cooldown_s` 去抖。

面板上「使用图标模板」开关就是在这两种方式之间切换，默认关闭（走圆环判据）。

### 画面静止兜底（可选，解决浅色画面漏检）

圆环判据有个物理上限：背景亮度到 248 以上时，环带最多只能比背景亮 7 级，
按归一化公式算出来不到 0.17 分，**再怎么调阈值也判不出来**。

```
bg=230 → 拿到 0.80 分需要 24 级对比度
bg=248 → 需要 24 级，但上限只有 7 级 → 不可能
```

这时改用与亮度无关的信号：**暂停时画面不动，播放时画面在变**。
打开「画面静止兜底」后，若相邻两次检测的整帧平均差异小于「静止判定阈值」，
且图标区域不是黑屏（排除手机熄屏），也算一次命中。

| 场景 | 实测「画面变化」值 |
|---|---|
| 暂停（白底 + 相机噪声） | 0.2 ~ 1.5 |
| 播放（正常速度） | 8 以上 |
| 播放（慢速运动） | 3 ~ 4 |

默认阈值 **1.5**，卡在暂停和慢速运动之间。首次使用请先看面板上「画面变化」的实时读数：
调到暂停时读数的一半左右最稳。开得太松（比如 5）会把慢速运动的视频误判成暂停。

「连续命中」要求连续 2 次都静止，也就是 8 秒内画面没有任何变化，进一步压掉误判。

## 面板功能

| 区域 | 作用 |
|---|---|
| 实时画面 | MJPEG 预览；「框选屏幕」「点选图标」直接在画面上操作 |
| 模板开关 | 关闭 = 白色圆环判据；打开 = 模板匹配（可再选灰度 / 边缘） |
| 画面静止兜底 | 白底判不出圆环时，靠「画面有没有在变」补漏检；旁边有实时读数可对阈值 |
| 最近触发 | 每次触发自动留一张截图，横向滚动排列，点缩略图放大 |
| 事件 | 滚动日志，自动触发、手动点击、摄像头/执行端异常都会记一条 |

「最近触发」的截图只存在内存里（最近 12 张），进程重启即清空，不落盘也不进仓库。
截图会在检测到的圆环上画一个绿圈，方便回看当时到底认到了哪里。

如果自动检测开着却没标定图标，日志会红字提示「自动检测已开启，但尚未标定播放图标位置」，
而不是静默不动作。

## 执行端 HTTP 接口

所有接口都要带 `token` 参数。`detach=1` 表示动作完成后停 PWM，避免舵机持续受力抖动。

| 接口 | 参数 | 说明 |
|---|---|---|
| `GET /api/status` | — | 返回角度、脉宽、IP、RSSI |
| `GET /api/servo/set` | `angle` `detach` | 转到指定角度 |
| `GET /api/servo/click` | `detach` | 回位 → 到位等待 → 点击角 → 保持 `hold_ms` → 回位 |
| `GET /api/servo/home` | `angle` `detach` | 回起始角 |
| `GET /api/servo/detach` | — | 停止 PWM 输出 |

`hold_ms` 太短会导致舵机还没走完行程就被拉回，看起来像「没反应」。默认 250ms，
配合端内的到位等待，一次点击约 0.65s。

## License

MIT
