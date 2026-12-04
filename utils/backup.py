"""数据库自动备份。

SQLite 的 backup API 在线快照：不阻塞业务读写，拷出来的是一致性副本
（比直接 cp .db 文件安全 —— WAL 模式下 cp 可能拷到半截事务）。

策略：
- 启动时 + 每 24h 一次，备份到 <data>/backups/question_bank.YYYYmmdd-HHMMSS.db
- 保留最近 KEEP_BACKUPS 份，超出删最旧的
- 备份失败只打印，绝不影响主服务
"""

from __future__ import annotations

import shutil
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

from utils.config import DATA_DIR

BACKUP_DIR = Path(DATA_DIR) / "backups"
KEEP_BACKUPS = 10
INTERVAL_SECONDS = 24 * 3600

_daemon_started = False
_daemon_lock = threading.Lock()


def create_backup(label: str = "") -> Path | None:
    """做一次备份，返回备份文件路径；失败返回 None（不抛异常）。

    用 sqlite3 的 connect + backup：源库可以有并发读写。
    """
    src_path = Path(DATA_DIR) / "question_bank.db"
    if not src_path.exists():
        return None
    try:
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        suffix = f"-{label}" if label else ""
        dst = BACKUP_DIR / f"question_bank.{stamp}{suffix}.db"
        src = sqlite3.connect(src_path, timeout=15)
        try:
            dst_tmp = dst.with_suffix(".tmp")
            dst_conn = sqlite3.connect(dst_tmp, timeout=15)
            try:
                with dst_conn:
                    src.backup(dst_conn)
            finally:
                dst_conn.close()
            dst_tmp.rename(dst)   # 原子落名，避免半截文件被当备份
        finally:
            src.close()
        _prune_old_backups()
        print(f"[BACKUP] 已备份: {dst.name}")
        return dst
    except Exception as exc:  # noqa: BLE001
        print(f"[BACKUP] 备份失败（忽略）: {exc}")
        return None


def _prune_old_backups() -> int:
    """只保留最近 KEEP_BACKUPS 份。返回删除数。"""
    try:
        files = sorted(
            BACKUP_DIR.glob("question_bank.*.db"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        removed = 0
        for old in files[KEEP_BACKUPS:]:
            old.unlink(missing_ok=True)
            removed += 1
        return removed
    except Exception as exc:  # noqa: BLE001
        print(f"[BACKUP] 清理旧备份失败（忽略）: {exc}")
        return 0


def list_backups() -> list[dict]:
    """列出备份（给 WebUI 用），最新在前。"""
    try:
        files = sorted(
            BACKUP_DIR.glob("question_bank.*.db"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        return [
            {
                "name": f.name,
                "size": f.stat().st_size,
                "created_at": datetime.fromtimestamp(f.stat().st_mtime).isoformat(
                    timespec="seconds"),
            }
            for f in files
        ]
    except OSError:
        return []


def start_backup_daemon() -> None:
    """启动每日备份线程（幂等，create_app 可重复调用）。"""
    global _daemon_started
    with _daemon_lock:
        if _daemon_started:
            return
        _daemon_started = True

    def worker() -> None:
        # 启动先做一次 —— 多数用户从不手动备份，启动时兜一份最实际
        create_backup("startup")
        while True:
            time.sleep(INTERVAL_SECONDS)
            create_backup("daily")

    threading.Thread(target=worker, daemon=True, name="db-backup").start()


def restore_backup(name: str) -> bool:
    """用指定备份覆盖当前库（WebUI 一键恢复用）。

    仅接受 backups 目录里形如 question_bank.*.db 的文件名，防路径穿越。
    恢复前先把当前库再备份一份（restore 前的安全网）。
    """
    safe = Path(name).name
    if not safe.startswith("question_bank.") or not safe.endswith(".db"):
        return False
    src = BACKUP_DIR / safe
    if not src.is_file():
        return False
    dst = Path(DATA_DIR) / "question_bank.db"
    # 先备份当前库
    create_backup("before-restore")
    shutil.copy2(src, dst)
    # WAL 文件是旧库的，必须清掉，否则读到旧 -wal 里的脏页
    for suffix in ("-wal", "-shm"):
        Path(str(dst) + suffix).unlink(missing_ok=True)
    print(f"[BACKUP] 已从 {safe} 恢复")
    return True
