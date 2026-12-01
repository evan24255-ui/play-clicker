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
│   ├── detector.py         圆环亮度判据检测
│   ├── remote_servo.py     调用执行端的 HTTP 客户端
│   ├── templates/ static/  Web 面板
│   ├── config.example.json 配置模板
│   └── start.sh            一键启动
├── pi/                     树莓派执行端（可独立部署）
│   ├── servo_server.py     轻量 HTTP 舵机服务（:8001）
│   ├── servo.py            pigpio PWM 封装
│   ├── config.example.json 执行端配置模板
│   └── pi-servo.service    systemd 单元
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

## 检测逻辑

不做模板匹配，只判断「有没有一个亮度明显高于内外圈的圆环」：

```
score = (圆周平均亮度 - 背景平均亮度) / (255 - 背景平均亮度)
```

归一化后深浅色背景都能用。连续 `confirm_frames`（默认 2）帧超过 `threshold`（默认 0.80）
才触发，再加 `cooldown_s` 去抖。单帧误判基本不会点下去。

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

## 硬件

SG90 三线：**信号 → GPIO18（BCM）**、**VCC → 外部 5V/2A**、**GND → 与树莓派共地**。

- 不要用树莓派 5V 针脚直接给舵机供电，堵转会拉垮整机
- 必须共地，否则 PWM 没有参考电平

## License

MIT
