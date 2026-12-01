#!/usr/bin/env bash
# Mac 端一键启动：cd mac && ./start.sh
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
PY="$DIR/.venv-system/bin/python"

if [ ! -f "$DIR/config.json" ] && [ -f "$DIR/config.example.json" ]; then
  echo "未找到 config.json，已从 config.example.json 复制一份。"
  cp "$DIR/config.example.json" "$DIR/config.json"
  echo "→ 请在面板里把“执行端地址”改成树莓派的 http://<ip>:8001，并完成标定。"
fi

if [ ! -x "$PY" ]; then
  echo "创建虚拟环境（使用系统 Python，便于 macOS 摄像头授权）..."
  /usr/bin/python3 -m venv "$DIR/.venv-system"
fi

if ! "$PY" -c "import cv2, flask, requests" 2>/dev/null; then
  echo "安装依赖..."
  "$DIR/.venv-system/bin/pip" install -r "$DIR/requirements.txt"
fi

echo "打开 http://localhost:8000 （局域网内其他设备可用 http://<Mac-IP>:8000）"
exec "$PY" "$DIR/app.py" "$@"
