"""查询接口的集成测试：并发合并端到端行为。

用 Flask test client + monkeypatch 掉外部依赖（db/AI/上游），
验证：同题并发请求只触发一次外部解析，所有请求拿到相同答案。
"""

from __future__ import annotations

import threading
import time

import pytest

from utils import inflight


@pytest.fixture()
def app(monkeypatch, tmp_path):
    """干净的 app：独立数据目录 + 隔离合并状态。"""
    monkeypatch.setenv("OCS_DATA_DIR", str(tmp_path))
    import importlib
    import utils.config as config
    importlib.reload(config)
    import utils.db as db
    importlib.reload(db)
    import utils.inflight as inflight_mod
    inflight_mod._inflight.clear()
    inflight_mod._recent.clear()

    import main
    app = main.create_app()
    app.config["TESTING"] = True
    yield app.test_client()

    inflight_mod._inflight.clear()
    inflight_mod._recent.clear()


def test_query_miss_calls_upstream(app, monkeypatch):
    """未命中时走上游并落库，响应 code=1。"""
    import api.query as query_mod
    monkeypatch.setattr(query_mod, "query_upstream",
                        lambda t, o, ty: {"answer": "北京", "bank": "测试库",
                                          "matched_question": t, "from_ai": False})
    r = app.get("/api/query", query_string={
        "title": "中国的首都是哪里", "options": "A. 上海\nB. 北京", "type": "single"})
    body = r.get_json()
    assert body["code"] == 1
    assert body["answer"] == "北京"
    assert body["source"] == "upstream"


def test_concurrent_queries_coalesce(app, monkeypatch):
    """同题并发 8 个请求，上游只被调用 1 次，全部拿到同一答案。"""
    import api.query as query_mod

    calls = []
    release = threading.Event()

    def slow_upstream(t, o, ty):
        calls.append(t)
        release.wait(timeout=10)
        return {"answer": "北京", "bank": "测试库",
                "matched_question": t, "from_ai": False}

    monkeypatch.setattr(query_mod, "query_upstream", slow_upstream)

    results: list = []
    errors: list = []

    def hit():
        try:
            r = app.get("/api/query", query_string={
                "title": "中国的首都是哪里",
                "options": "A. 上海\nB. 北京", "type": "single"})
            results.append(r.get_json())
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=hit) for _ in range(8)]
    threads[0].start()
    time.sleep(0.3)  # leader 进入上游等待
    for t in threads[1:]:
        t.start()
    time.sleep(0.5)
    assert len(calls) == 1, f"上游被调用了 {len(calls)} 次"
    release.set()
    for t in threads:
        t.join(timeout=10)

    assert not errors
    assert len(results) == 8
    assert all(r["code"] == 1 and r["answer"] == "北京" for r in results)


def test_cache_hit_skips_coalesce(app, monkeypatch):
    """第二次查询命中缓存（毫秒级），不再触发上游调用。"""
    import api.query as query_mod
    calls = []
    monkeypatch.setattr(query_mod, "query_upstream",
                        lambda t, o, ty: calls.append(1) or
                        {"answer": "北京", "bank": "x", "matched_question": t,
                         "from_ai": False})
    app.get("/api/query", query_string={
        "title": "中国的首都是哪里", "options": "A. 上海\nB. 北京",
        "type": "single"})
    assert len(calls) == 1
    # 第二次：缓存命中
    r = app.get("/api/query", query_string={
        "title": "中国的首都是哪里", "options": "A. 上海\nB. 北京",
        "type": "single"})
    body = r.get_json()
    assert body["code"] == 1 and body["answer"] == "北京"
    assert body["msg"] == "来于本地数据库题库"   # 缓存命中路径
    assert len(calls) == 1  # 上游没有被再调
