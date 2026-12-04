"""查询接口限流（令牌桶，进程内）。

/api/query 是唯一无鉴权端点，公网部署时会被扫描器/滥用者盯上。
用最简单的令牌桶：每个 IP 一个桶，按固定速率补充令牌，桶满即弃。

设计取舍：
- 进程内 dict 而不是 Redis —— 单机部署是本项目的主形态，不值得为
  限流引入外部依赖。多 worker 部署时每个进程各有一份桶，限流上限
  会放宽 worker 倍数；waitress 默认单进程，够用。
- 只限 /api/query。管理接口有 token 鉴权，且低频。
- 默认关闭（rate_limit 为 0），公网部署的用户在配置里显式打开。
"""

from __future__ import annotations

import threading
import time
from typing import Any

from flask import jsonify, request, Response

_lock = threading.Lock()
# ip -> [tokens, last_refill_monotonic]
_buckets: dict[str, list[float]] = {}
# 上限清理：桶数超过这个值时把过期的清掉，防止内存无界增长
_MAX_BUCKETS = 10_000


def _client_ip() -> str:
    """取客户端 IP。只信直连 peer —— X-Forwarded-For 可伪造，
    反代场景下限流会被人用假头绕过，宁可按反代 IP 限（保守但诚实）。"""
    return request.remote_addr or "unknown"


def check_rate_limit(cfg: dict[str, Any]) -> Response | None:
    """令牌桶限流检查。返回 429 响应表示拒绝，None 表示放行。

    cfg 里的 rate_limit 为每分钟允许的请求数，0 表示不限。
    """
    limit = int(cfg.get("rate_limit") or 0)
    if limit <= 0:
        return None

    rate = limit / 60.0          # 每秒补充
    # 桶容量：允许的突发量。小速率（<10/min）时容量=limit，否则限流形同虚设；
    # 大速率时给 10% 突发余量，至少 10。
    burst = limit if limit < 10 else max(10, int(limit * 1.1))
    now = time.monotonic()
    ip = _client_ip()

    with _lock:
        if len(_buckets) > _MAX_BUCKETS:
            # 清理 1 小时没动过的桶
            stale = [k for k, (_, last) in _buckets.items() if now - last > 3600]
            for k in stale:
                _buckets.pop(k, None)
        bucket = _buckets.get(ip)
        if bucket is None:
            bucket = [float(burst), now]
            _buckets[ip] = bucket
        tokens, last = bucket
        tokens = min(burst, tokens + (now - last) * rate)
        if tokens < 1.0:
            retry_after = int((1.0 - tokens) / rate) + 1
            bucket[0], bucket[1] = tokens, now
            resp = jsonify({
                "success": False,
                "code": -1,
                "msg": f"请求过于频繁，请 {retry_after} 秒后再试",
            })
            resp.status_code = 429
            resp.headers["Retry-After"] = str(retry_after)
            return resp
        bucket[0], bucket[1] = tokens - 1.0, now
    return None
