"""后台任务：大文件导入不阻塞管理台。

20MB 的 CSV/Excel 解析 + 写库会占住 waitress 的请求线程数秒到几十秒，
期间整个管理台无响应。把提交导入改成「立即返回 job_id + 后台执行，
前端轮询进度」，服务端不保存文件，只保存待写入的行（和现有的
预览/提交流程一致，只是 commit 变成异步）。

任务状态在进程内：单机部署的主形态，重启丢任务可接受（重新提交
即可，幂等 upsert 不会写脏数据）。
"""

from __future__ import annotations

import threading
import time
import traceback
import uuid
from typing import Any, Callable

_lock = threading.Lock()
_jobs: dict[str, dict[str, Any]] = {}
# 完成的任务最多保留 50 个，防止内存无界
_MAX_FINISHED = 50
# 超过这个行数的导入默认转后台（同步导入会占住请求线程数秒以上）
ASYNC_THRESHOLD = 2000


def submit(fn: Callable[[Callable[[int, int], None]], dict[str, Any]],
           total_hint: int = 0) -> str:
    """提交一个后台任务。

    fn 接收一个 progress(done, total) 回调，返回结果 dict。
    返回 job_id。任务在独立线程执行，fn 内的异常被捕获进任务状态。
    """
    job_id = uuid.uuid4().hex[:12]
    job = {
        "id": job_id,
        "status": "running",       # running / done / error
        "done": 0,
        "total": total_hint,
        "result": None,
        "error": None,
        "started_at": time.time(),
        "finished_at": None,
    }
    with _lock:
        _jobs[job_id] = job
        _gc_locked()

    def progress(done: int, total: int) -> None:
        with _lock:
            job["done"] = int(done)
            job["total"] = int(total)

    def worker() -> None:
        try:
            result = fn(progress)
            with _lock:
                job["status"] = "done"
                job["result"] = result
                job["finished_at"] = time.time()
        except Exception as exc:  # noqa: BLE001
            print(f"[JOB] {job_id} 失败: {exc}\n{traceback.format_exc()}")
            with _lock:
                job["status"] = "error"
                job["error"] = str(exc)
                job["finished_at"] = time.time()

    threading.Thread(target=worker, daemon=True, name=f"job-{job_id}").start()
    return job_id


def get(job_id: str) -> dict[str, Any] | None:
    with _lock:
        job = _jobs.get(job_id)
        if job is None:
            return None
        snapshot = dict(job)
        snapshot["elapsed"] = round(
            (job["finished_at"] or time.time()) - job["started_at"], 2)
        return snapshot


def _gc_locked() -> None:
    """清理最旧的已完成任务。调用方须持锁。"""
    finished = sorted(
        (j for j in _jobs.values() if j["status"] in ("done", "error")),
        key=lambda j: j["finished_at"] or 0,
    )
    while len(finished) > _MAX_FINISHED:
        old = finished.pop(0)
        _jobs.pop(old["id"], None)
