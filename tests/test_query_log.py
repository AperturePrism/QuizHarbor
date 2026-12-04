"""查询日志与命中率统计的行为测试。"""

from __future__ import annotations

import pytest


@pytest.fixture()
def db_tmp(monkeypatch, tmp_path):
    """独立数据目录的 db 模块。"""
    monkeypatch.setenv("OCS_DATA_DIR", str(tmp_path))
    import importlib
    import utils.config as config
    importlib.reload(config)
    import utils.db as db
    importlib.reload(db)
    db.init_database()
    return db


def test_log_query_and_stats(db_tmp):
    db = db_tmp
    db.log_query("中国的首都是哪里", "cache", True, 5)
    db.log_query("HTTP 默认端口是多少", "ai", True, 3000)
    db.log_query("不存在的题目xyz", "none", False, 3500)

    s = db.query_log_stats(days=7)
    assert s["queries"] == 3
    assert s["hits"] == 2
    assert s["rate"] == round(2 / 3, 3)
    assert s["cache_hits"] == 1
    assert s["ai_calls"] == 1
    # 有答案的 2 条里 1 条没走 AI => 省 1 次
    assert s["ai_saved"] == 1
    assert s["distinct_questions"] == 3
    assert s["avg_ms"] > 0


def test_daily_series_padded(db_tmp):
    """没有数据的日子补零，rate 为 None。"""
    db = db_tmp
    s = db.query_log_stats(days=7)
    assert len(s["daily"]) == 7
    empty = s["daily"][0]
    assert empty["queries"] == 0
    assert empty["rate"] is None


def test_prune_old_logs(db_tmp):
    db = db_tmp
    db.log_query("老题", "cache", True, 1)
    # 手动把这条日志的 ts 拨回 40 天前
    with db.connect() as conn:
        conn.execute(
            "UPDATE query_log SET ts = datetime('now', 'localtime', '-40 days')")
        conn.commit()
    db.log_query("新题", "cache", True, 1)
    pruned = db.prune_query_log(30)
    assert pruned == 1
    s = db.query_log_stats(days=7)
    assert s["queries"] == 1


def test_log_failure_does_not_raise(db_tmp, monkeypatch):
    """日志写入失败只打印，不抛异常（观测不能拖垮主链路）。"""
    db = db_tmp

    def boom(*a, **kw):
        raise RuntimeError("disk full")

    monkeypatch.setattr(db, "connect", boom)
    # 不抛异常即通过
    db.log_query("题", "cache", True, 1)


def test_stats_endpoint_includes_query_stats(monkeypatch, tmp_path):
    """/api/stats 响应里带 query_stats。"""
    monkeypatch.setenv("OCS_DATA_DIR", str(tmp_path))
    import importlib
    import utils.config as config
    importlib.reload(config)
    # 开发机的 config.json 可能带 admin_token，会 401 —— 测试一律免鉴权
    monkeypatch.setattr(config, "_cache", {**config.DEFAULTS, "admin_token": ""},
                        raising=False)
    import utils.db as db
    importlib.reload(db)
    db.init_database()
    db.log_query("中国的首都是哪里", "cache", True, 3)

    import main
    client = main.create_app().test_client()
    resp = client.get("/api/stats")
    assert resp.status_code == 200
    data = resp.get_json()["data"]
    assert data["query_stats"]["queries"] == 1
    assert data["query_stats"]["rate"] == 1.0
