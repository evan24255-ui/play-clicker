# pi-play-clicker

树莓派 3B 上运行的播放图标检测 + 舵机自动点击项目。通过摄像头每 4 秒检测 iPhone 屏幕上是否出现"播放"图标（白色圆环 + 三角），命中时触发一次舵机点击。提供 Web 管理面板做实时回显、画面校准和手动控制。

- 面板地址：`http://192.168.5.19:8000`
- Pi 上的项目目录：`/home/evan/work/pi-play-clicker`
- systemd 服务：`play-clicker`（开机自启）、`pigpiod`

## 每次运行的生命周期（重要）

这个项目不是常驻需求，只在需要自动点击时运行。Pi 上还有其他桌面服务（音频、屏保、面板、Synergy），任务期间会临时停掉它们以降低负载，**任务结束后必须恢复**。

在 Pi 上执行（用户 `evan`）：

```bash
cd ~/work/pi-play-clicker

# 1. 任务开始前：停掉无关桌面服务
./quiet-desktop.sh stop

# 2. 启动/确认本项目服务（开机已自启，一般无需手动）
sudo systemctl start play-clicker

# 3. 打开面板，校准后开启自动检测
#    Mac 浏览器访问 http://192.168.5.19:8000

# 4. 任务结束后：恢复桌面服务
./quiet-desktop.sh restore
```

随时查看状态：`./quiet-desktop.sh status`

### quiet-desktop.sh 停用/恢复的服务

| 服务 | 启动方式 | stop 做法 | restore 做法 |
|---|---|---|---|
| pipewire / pipewire-pulse / filter-chain | systemd `--user` | `systemctl --user stop` | `systemctl --user start` |
| synergy-3 | systemd `--user` | `systemctl --user stop` | `systemctl --user start` |
| 屏保（fliqlo 等） | 桌面 autostart + `idle_watch.sh` 监视器 | 置位 `/tmp/wb-desktop-mode` 开关并杀掉当前屏保进程 | 删除开关，监视器检测到空闲后自动拉起 |
| lxpanel | lxsession 拉起 | `pkill -x lxpanel` | 用 `--profile LXDE-pi` 重新拉起 |

脚本是幂等的，重复执行 stop 或 restore 都安全。状态文件：`~/.config/play-clicker/quiet-mode.active`。

> 注意：`stop` 不会影响本项目（play-clicker、pigpiod）和系统关键进程。

## 目录结构

| 文件 | 作用 |
|---|---|
| `app.py` | Flask 后端：MJPEG 视频流、检测线程、Web API |
| `camera.py` | 摄像头采集：picamera2 优先、OpenCV 回退；后台线程生成全分辨率帧 + 320×240 缩略图 JPEG 缓存 |
| `detector.py` | 屏幕 ROI 定位、图标采样、白色圆环检测（`ring` 模式） |
| `servo.py` | pigpio 50Hz 舵机控制、角度设置、扫掠校准 |
| `config.json` | 全部配置（摄像头、舵机、检测参数、ROI、图标位置） |
| `templates/index.html` | 单页 Web 面板 |
| `static/app.js` / `style.css` | 前端交互与样式 |
| `play-clicker.service` | systemd 单元模板（已安装到 `/etc/systemd/system/`） |
| `quiet-desktop.sh` | 任务期间停用/恢复桌面服务的脚本 |
| `template.png` | 采样得到的播放图标模板（运行时生成） |

## 校准与使用流程

1. 浏览器打开面板，看到实时画面后点 **框选屏幕**（或"自动定位屏幕"）框住手机屏幕。
2. 让视频处于暂停状态、大播放图标出现，点 **点选图标** 后点击圆环中心（或"自动找图标"）。
3. 点 **测一次匹配度** 确认有图标时分数在 0.9 以上、无图标时低于 0.7。
4. 舵机区先点 **立即点击一次** 验证动作方向；角度反了就把"起始角度/点击角度"对调。
5. 勾选自动检测，间隔 4 秒、冷却 10 秒、**连续确认帧数 2**。必须连续 2 次检测都超过阈值才触发，任一帧低于阈值就清零——避免单帧波动误触发。面板上"连续命中 x/2"实时显示进度。

### 检测原理

`ring` 模式不依赖视频背景内容，只看标定位置附近的圆环几何特征：采样圆周像素亮度，与紧邻的内外圈对比——白色圆环无论背景深浅都满足"环带显著更亮"。分数归一化到 0~1：有图标约 0.96~0.99，无图标约 0.42~0.67，默认阈值 0.80。搜索范围 ±35px，可容忍手机位置轻微移动。

### 舵机校准

舵机是开环的，软件读不出真实角度，需人工标定：点 **开始扫掠**，舵机来回转动，看到合适位置点 **记录为起始角度** / **记录为点击角度**，也可用角度滑块微调。`start_detached` 默认开启，服务启动后舵机是松开的，接线不会自转。

### 点击头

棉签是绝缘体，无法触发电容屏。需换成 8–12mm 导电泡棉或导电橡胶头，引线接 Pi GND（物理 6 脚）或一块铝箔板作为对地参考。

## 硬件接线

- 舵机信号（橙/黄线）→ **BCM GPIO18（物理 12 脚）**
- 舵机地（棕/黑线）→ Pi GND（物理 6 脚），外接电源负极也要共地
- 舵机电源（红线）→ 外接 5V/2A；长期不要从 Pi 的 5V 脚取电

## 性能优化记录（2026-12-01）

优化前：`app.py` 占 90.8% CPU，`throttled=0x50005`（当前欠压 + 降频），ARM 掉到 600MHz。

改动：
1. `camera.py`：采集 5fps，后台线程直接编码 320×240 / quality 60 的 JPEG 缓存；`app.py` 的 `/video` 和 `/api/snapshot` 直接输出缓存，不再逐连接编码。
2. `app.js`：state 轮询改为 2 秒一次；模板预览图只在状态变化时刷新，不再每轮重新下载。
3. `/boot/firmware/config.txt`：注释掉残留的 `dtoverlay=mhs35:rotate=270`（屏幕已拆），需重启生效；备份在 `config.txt.bak-20261201`。
4. `quiet-desktop.sh`：任务期间停掉无关桌面服务。

优化后：`app.py` 空闲时约 10%（有 6 个视频流连接时约 30%，属正常 socket 写出开销），`throttled=0x50000`（仅历史记录位，当前欠压清零），ARM 恢复 1.2GHz，温度 55°C。

## 部署更新

从 Mac 同步代码到 Pi：

```bash
scp app.py camera.py detector.py servo.py pi3b:~/work/pi-play-clicker/
scp templates/index.html pi3b:~/work/pi-play-clicker/templates/
scp static/app.js static/style.css pi3b:~/work/pi-play-clicker/static/
ssh pi3b 'sudo systemctl restart play-clicker'
```
