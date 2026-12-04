"""同题并发合并（in-flight coalescing）的行为测试。"""

from __future__ import annotations

import threading
import time

import pytest

from utils import inflight
from utils.inflight import coalesce


@pytest.fixture(autouse=True)
def _clean_state():
    """每个测试拿到干净的合并状态。"""
    inflight._inflight.clear()
    inflight._recent.clear()
    yield
    inflight._inflight.clear()
    inflight._recent.clear()


def test_first_call_fetches():
    calls = []
    result = coalesce("中国的首都是哪里",
                      lambda: calls.append(1) or {"answer": "北京"})
    assert result["answer"] == "北京"
    assert len(calls) == 1


def test_concurrent_same_question_fetches_once():
    """N 个并发同题请求只触发一次 fetch，且都拿到结果。"""
    calls = []
    release = threading.Event()

    def slow_fetch():
        calls.append(1)
        release.wait(timeout=5)
        return {"answer": "北京", "source": "ai"}

    results: list = []
    errors: list = []

    def requester():
        try:
            results.append(coalesce("中国的首都是哪里", slow_fetch))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=requester) for _ in range(8)]
    for t in threads[:1]:
        t.start()
    time.sleep(0.2)          # 确保 leader 已占位
    for t in threads[1:]:
        t.start()
    time.sleep(0.3)
    assert len(calls) == 1   # 只有 leader 在 fetch
    release.set()
    for t in threads:
        t.join(timeout=5)
    assert not errors
    assert len(results) == 8
    assert all(r["answer"] == "北京" for r in results)


def test_different_questions_do_not_merge():
    calls = []
    coalesce("题目甲", lambda: calls.append("甲") or None)
    coalesce("题目乙", lambda: calls.append("乙") or None)
    assert sorted(calls) == ["乙", "甲"]


def test_variant_writings_merge():
    """不同写法的同一道题（前缀/题号差异）走同一个合并键。"""
    calls = []
    release = threading.Event()

    def slow_fetch():
        calls.append(1)
        release.wait(timeout=5)
        return {"answer": "对"}

    t1 = threading.Thread(
        target=lambda: coalesce("【单选题】1+2=?", slow_fetch) and None)
    t1.start()
    time.sleep(0.2)
    # 第二种写法：不带前缀、全角标点
    t2 = threading.Thread(
        target=lambda: coalesce("１. １＋２＝？",
                                lambda: calls.append("second!") or None))
    t2.start()
    time.sleep(0.2)
    assert len(calls) == 1   # 变体被合并，没有第二次 fetch
    release.set()
    t1.join(timeout=5)
    t2.join(timeout=5)


def test_recent_result_reused_within_ttl():
    """TTL 内的同题请求直接复用结果，不再 fetch。"""
    calls = []
    coalesce("题", lambda: calls.append(1) or {"answer": "x"})
    coalesce("题", lambda: calls.append(2) or {"answer": "y"})
    assert len(calls) == 1
    assert coalesce("题", lambda: {"answer": "z"})["answer"] == "x"


def test_recent_result_expires():
    """TTL 过期后重新 fetch。"""
    calls = []
    coalesce("题", lambda: calls.append(1) or {"answer": "x"})
    # 人为把过期时间拨回过去
    key = inflight.normalize_question("题")
    deadline, result = inflight._recent[key]
    inflight._recent[key] = (time.monotonic() - 0.01, result)
    coalesce("题", lambda: calls.append(2) or {"answer": "fresh"})
    assert len(calls) == 2


def test_leader_exception_propagates_and_unblocks():
    """leader 抛异常：异常向上传，等待者不挂死（各自重试）。"""
    def bad_fetch():
        raise RuntimeError("upstream down")

    leader_err = []

    def leader():
        try:
            coalesce("题", bad_fetch)
        except RuntimeError as exc:
            leader_err.append(exc)

    t = threading.Thread(target=leader)
    t.start()
    time.sleep(0.2)

    follower_result = []

    def follower():
        # 等待者拿到 None（leader 失败）后按返回值处理；实现里 leader
        # 失败会 pop 槽位并 set event（result=None），等待者拿到 None
        follower_result.append(coalesce("题", lambda: {"answer": "retry-ok"}))

    t2 = threading.Thread(target=follower)
    t2.start()
    t.join(timeout=5)
    t2.join(timeout=5)
    assert leader_err and isinstance(leader_err[0], RuntimeError)
    assert follower_result[0] == {"answer": "retry-ok"}


def test_empty_title_bypasses_merge():
    calls = []
    coalesce("", lambda: calls.append(1) or None)
    coalesce("", lambda: calls.append(2) or None)
    assert len(calls) == 2   # 空题干不合并


def test_recent_cache_capped():
    """_recent 超过上限时清理过期项，不会无限增长。"""
    for i in range(inflight._RECENT_MAX + 50):
        coalesce(f"题{i}", lambda: None)
    assert len(inflight._recent) <= inflight._RECENT_MAX
