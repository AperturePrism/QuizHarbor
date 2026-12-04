"""同题并发合并（in-flight coalescing）。

OCS 刷题时同一道题可能同时来多个请求（多设备、重试、页面并发加载）。
没有合并的话，N 个并发 = N 次外部题库请求 + N 次 AI 调用 —— 全是白花的
钱和时间。这里以归一化题干为 key 合并：第一个请求真正去查，其余的等
它的结果，等价于把 N 次外部调用压成 1 次。

设计要点：

- key 用 ``normalize_question(title)``（和数据库的匹配键一致），不同写法
  的同一道题（带题型前缀/题号差异）也能合并；
- 结果只共享 ``result`` / ``source`` / ``bank`` 三项 —— 后续的题型校验、
  分隔符转换、落库语义随各自请求走（调用方在拿到结果后照常处理），
  避免把某个请求特有的上下文（options、raw 模式）泄漏给其他等待者；
- 结果在 ``RESULT_TTL`` 内允许新请求直接复用（二次防抖），超时后过期，
  下一个请求重新触发真实查询；
- 只合并「可能触发外部调用」的查询。缓存命中的路径本来就便宜（毫秒级
  SQLite 查询），不值得为它引入锁开销，所以合并窗口由调用方决定是否进入。
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable

from utils.normalize import normalize_question

# 短期结果缓存：同题在这么短的时间内再来，直接复用上次结果，
# 不再等锁、也不再触发查询。刷题场景里前后端经常一秒内重试两三次。
RESULT_TTL = 3.0

# _recent 的容量上限：超过就清理过期项。防止极端情况下（海量不同题）
# 内存无界增长。
_RECENT_MAX = 512

# 等待第一个请求完成的最长时间。真实链路最坏 = 上游竞速预算 + AI 超时，
# 远大于这个值；等待超时的请求自己再去查（避免第一个请求挂死拖住所有人）。
WAIT_TIMEOUT = 30.0

_lock = threading.Lock()
# key -> {"event": Event, "result": ..., "done": bool}
_inflight: dict[str, dict[str, Any]] = {}
# key -> (monotonic 截止时间, result)
_recent: dict[str, tuple[float, dict[str, Any] | None]] = {}


def coalesce(title: str, fetch: Callable[[], dict[str, Any] | None]
             ) -> dict[str, Any] | None:
    """同一道题的并发查询合并成一次 fetch。

    fetch 是「缓存未命中之后」的完整解析（外部题库竞速 + AI 兜底），
    返回和 query_upstream 相同形状的结果（或 None）。

    - 第一个到达的请求执行 fetch；
    - 它执行期间到达的同题请求阻塞等待，直接拿到它的结果；
    - RESULT_TTL 内的新请求复用最近一次结果，不触发 fetch；
    - 等待超过 WAIT_TIMEOUT 或第一个请求抛异常时，等待者降级为自己
      再查一次（保证最坏情况退化为没有合并的行为，不会更差）。
    """
    key = normalize_question(title)
    if not key:
        # 空题干（图片题等）不值得合并，也不会命中键
        return fetch()

    now = time.monotonic()

    with _lock:
        recent = _recent.get(key)
        if recent and recent[0] > now:
            return recent[1]

        slot = _inflight.get(key)
        if slot is None:
            # 我是第一个：占位，别人会等我
            _inflight[key] = {"event": threading.Event(), "result": None}
            leader = True
        else:
            leader = False

    if leader:
        try:
            result = fetch()
        except Exception:
            # fetch 失败时唤醒所有等待者（值为 None，它们会各自重试）
            with _lock:
                slot = _inflight.pop(key, None)
                if slot:
                    slot["event"].set()
            raise
        with _lock:
            slot = _inflight.pop(key, None)
            if slot:
                slot["result"] = result
                slot["event"].set()
            _recent[key] = (time.monotonic() + RESULT_TTL, result)
            # 防积压：超限时先清过期项，还超就淘汰最早过期的
            # （近似 LRU：最早过期 = 最早写入）。_recent 用普通 dict，
            # Python 3.7+ 保证插入序。
            if len(_recent) > _RECENT_MAX:
                now_mono = time.monotonic()
                expired = [k for k, (deadline, _) in _recent.items()
                           if deadline <= now_mono]
                for k in expired:
                    _recent.pop(k, None)
            if len(_recent) > _RECENT_MAX:
                overflow = len(_recent) - _RECENT_MAX
                for k in sorted(_recent, key=lambda k: _recent[k][0])[:overflow]:
                    _recent.pop(k, None)
        return result

    # 等待者：等第一个请求的结果
    if slot["event"].wait(timeout=WAIT_TIMEOUT):
        return slot["result"]

    # 等待超时（leader 挂了或极慢）：降级为自己查，不再等
    with _lock:
        # 若 leader 恰好在此刻完成并 pop 了，_inflight 里没有新槽；
        # 否则把死槽挤掉，防止后续请求继续等它
        _inflight.pop(key, None)
    return fetch()
