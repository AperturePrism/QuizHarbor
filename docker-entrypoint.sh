#!/bin/sh
# 容器入口：以 root 修正挂载卷属主后，降权到 ocs 用户启动服务。
# 这样宿主机上的 ./data 无论是什么属主，容器都能正常读写。
set -e

DATA_DIR="${OCS_DATA_DIR:-/data}"
APP_UID="${OCS_UID:-1000}"
APP_GID="${OCS_GID:-$APP_UID}"

if [ "$(id -u)" = "0" ]; then
    mkdir -p "$DATA_DIR"
    chown -R "$APP_UID:$APP_GID" "$DATA_DIR" 2>/dev/null || true

    # 首次启动时用镜像内的模板初始化，之后 WebUI 的改动都落在数据卷
    # （镜像里只放 config.example.json，真实 config.json 含密钥不进仓库）
    if [ ! -f "$DATA_DIR/config.json" ] && [ -f /app/config.example.json ]; then
        cp /app/config.example.json "$DATA_DIR/config.json"
        chown "$APP_UID:$APP_GID" "$DATA_DIR/config.json" 2>/dev/null || true
        echo "[entrypoint] 已初始化 $DATA_DIR/config.json"
    fi

    echo "[entrypoint] 降权到 uid=$APP_UID gid=$APP_GID 启动"
    exec setpriv --reuid="$APP_UID" --regid="$APP_GID" --clear-groups "$@"
fi

exec "$@"
