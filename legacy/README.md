# legacy —— 已废弃方案

这里的东西**不再维护**，只为留档和追溯设计演进。

## `esp8266/`

Mac → ESP8266 网络舵机方案。ESP8266 通过软件 PWM 驱动 SG90，Mac 通过 HTTP 下发动作。

被弃用原因：ESP8266 的软件 PWM 在 WiFi 收发时会抖动，且需要额外一块板子 + 独立 5V 供电。
换成树莓派执行端后，PWM 由 pigpio 硬件定时器产生，稳定得多。

- `esp8266_servo.ino`：Arduino 固件，烧录前改 `WIFI_SSID` / `WIFI_PASSWORD` / `TOKEN`
- `esp8266.py`：Mac 端调用客户端的旧实现，已被 `mac/remote_servo.py` 取代

## `pi-full/`

最早的形态：树莓派一个人干完所有活 —— 摄像头采集、OpenCV 检测、MJPEG 推流、Flask 面板、pigpio 舵机。

被弃用原因：Pi 3B 上这套组合 CPU 跑到 90% 左右，还出现瞬时欠压降频（`0x50005`）。
把识别和面板挪到 Mac、Pi 只留执行端之后，Pi 空闲 CPU 接近 0。

> 注意：这里的 `servo.py` 与 `pi/servo.py` 内容相同。`pi/` 下那份才是当前在用的、
> 跟着 `servo_server.py` 一起部署的版本，改逻辑请改 `pi/`。

`quiet-desktop.sh` 是当时为降低负载临时关停桌面服务的脚本（pipewire / 屏保 / lxpanel / synergy），
现在用不上了。
