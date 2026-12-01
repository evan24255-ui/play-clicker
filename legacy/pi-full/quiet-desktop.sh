#!/bin/bash
# 运行 play-clicker 任务期间，临时停掉与任务无关的桌面服务以降低负载。
# 任务结束后用 restore 恢复，不留永久改动。
#
# 用法（在 Pi 上，用户 evan 执行）：
#   ./quiet-desktop.sh stop      # 进入任务模式：停 pipewire/synergy/屏保/lxpanel
#   ./quiet-desktop.sh restore   # 退出任务模式：恢复全部服务
#   ./quiet-desktop.sh status    # 查看当前状态
#
# 设计要点：
# - pipewire、synergy 是 systemd --user 服务，用 systemctl --user 停/起。
# - 屏保由 idle_watch.sh 监视，脚本原生支持 /tmp/wb-desktop-mode 开关；
#   stop 时置位该开关并杀掉当前屏保进程，restore 时删除开关让 watcher 自动恢复。
# - lxpanel 由 lxsession 拉起，stop 时 kill，restore 时用同样环境重新拉起。
# - 所有操作幂等，重复执行安全。

set -u
DESKTOP_MODE=/tmp/wb-desktop-mode
MARK=/tmp/wb-screensaver-active
STATE_DIR="$HOME/.config/play-clicker"
mkdir -p "$STATE_DIR"

export DISPLAY="${DISPLAY:-:0}"
export XAUTHORITY="${XAUTHORITY:-$HOME/.Xauthority}"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=$XDG_RUNTIME_DIR/bus}"

USER_UNITS=(pipewire.service pipewire-pulse.service filter-chain.service synergy-3.service)

stop_pipewire_synergy() {
  for u in "${USER_UNITS[@]}"; do
    systemctl --user stop "$u" >/dev/null 2>&1 || true
  done
}

start_pipewire_synergy() {
  for u in "${USER_UNITS[@]}"; do
    systemctl --user start "$u" >/dev/null 2>&1 || true
  done
}

stop_screensaver() {
  # 置位桌面模式开关，watcher 会停止自动启动屏保
  touch "$DESKTOP_MODE"
  # 停掉当前正在跑的屏保及其 saver-run.sh 包装（标记文件里是真正的 python PID）
  if [ -f "$MARK" ]; then
    pid=""
    read -r pid < "$MARK" 2>/dev/null || true
    case "$pid" in
      ''|*[!0-9]*) : ;;
      *) kill -9 "$pid" >/dev/null 2>&1 || true ;;
    esac
  fi
  pkill -9 -f 'wb-screensaver/saver-run.sh' >/dev/null 2>&1 || true
  pkill -9 -f 'wb-screensaver/(fliqlo|matrix|stars)\.py' >/dev/null 2>&1 || true
  rm -f "$MARK"
}

restore_screensaver() {
  rm -f "$DESKTOP_MODE"
  # watcher (idle_watch.sh) 仍在运行，检测到空闲会自行拉起屏保
}

stop_lxpanel() {
  pkill -x lxpanel >/dev/null 2>&1 || true
}

start_lxpanel() {
  if pgrep -x lxpanel >/dev/null 2>&1; then return 0; fi
  nohup lxpanel --profile LXDE-pi >/dev/null 2>&1 &
  sleep 1
}

status() {
  echo "== 任务模式状态 =="
  if [ -f "$DESKTOP_MODE" ]; then echo "屏保开关: 关闭中 (desktop-mode)"; else echo "屏保开关: 正常"; fi
  echo "-----"
  for u in "${USER_UNITS[@]}"; do
    printf "%-28s %s\n" "$u" "$(systemctl --user is-active "$u" 2>/dev/null)"
  done
  echo "-----"
  printf "lxpanel     %s\n" "$(pgrep -x lxpanel >/dev/null && echo running || echo stopped)"
  printf "screensaver %s\n" "$(pgrep -f 'wb-screensaver/(fliqlo|matrix|stars)\.py' >/dev/null && echo running || echo stopped)"
}

case "${1:-}" in
  stop)
    echo "停止桌面服务..."
    touch "$STATE_DIR/quiet-mode.active"
    stop_pipewire_synergy
    stop_screensaver
    stop_lxpanel
    echo "已停止。任务结束后运行: $0 restore"
    status
    ;;
  restore)
    echo "恢复桌面服务..."
    start_pipewire_synergy
    restore_screensaver
    start_lxpanel
    rm -f "$STATE_DIR/quiet-mode.active"
    echo "已恢复。"
    status
    ;;
  status)
    status
    ;;
  *)
    echo "用法: $0 {stop|restore|status}"
    exit 1
    ;;
esac
