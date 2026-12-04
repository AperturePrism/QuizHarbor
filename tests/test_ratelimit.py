"""查询限流（令牌桶）的行为测试。"""

from __future__ import annotations

import pytest


@pytest.fixture()
def app(monkeypatch, tmp_path):
    """免鉴权 + 独立数据目录的 app。"""
    monkeypatch.setenv("OCS_DATA_DIR", str(tmp_path))
    import importlib
    import utils.config as config
    importlib.reload(config)
    monkeypatch.setattr(config, "_cache", {**config.DEFAULTS, "admin_token": ""},
                        raising=False)
    import utils.db as db
    importlib.reload(db)
    import utils.ratelimit as ratelimit
    ratelimit._buckets.clear()

    import main
    app = main.create_app()
    app.config["TESTING"] = True
    yield app.test_client()
    ratelimit._buckets.clear()


def test_rate_limit_disabled_by_default(app):
    """默认 rate_limit=0，大量请求也不限。"""
    for _ in range(30):
        r = app.get("/api/query", query_string={"title": "__health__"})
        assert r.status_code == 200


def test_rate_limit_blocks_burst(monkeypatch, app):
    """超过桶容量立刻 429，带 Retry-After。"""
    import utils.config as config
    monkeypatch.setattr(config, "_cache",
                        {**config.DEFAULTS, "admin_token": "", "rate_limit": 5},
                        raising=False)
    # health 探针也走限流（它是真正的入口检查）
    codes = []
    for _ in range(20):
        r = app.get("/api/query", query_string={"title": "__health__"})
        codes.append(r.status_code)
    assert 429 in codes
    assert codes.count(200) >= 5      # 桶容量内能过
    r429 = app.get("/api/query", query_string={"title": "__health__"})
    assert r429.status_code == 429
    assert "Retry-After" in r429.headers


def test_rate_limit_refills(monkeypatch, app):
    """等待后令牌回补，恢复放行。"""
    import time as time_mod
    import utils.config as config
    import utils.ratelimit as ratelimit
    monkeypatch.setattr(config, "_cache",
                        {**config.DEFAULTS, "admin_token": "", "rate_limit": 600},
                        raising=False)  # 600/min = 10/s，回补快
    ratelimit._buckets["127.0.0.1"] = [0.0, time_mod.monotonic()]  # 清空令牌
    r = app.get("/api/query", query_string={"title": "__health__"})
    # 0.1 秒后回补 1 个令牌
    time_mod.sleep(0.15)
    r = app.get("/api/query", query_string={"title": "__health__"})
    assert r.status_code == 200


def test_rate_limit_per_ip(monkeypatch, app):
    """不同 IP 的桶互不影响。"""
    import utils.config as config
    import utils.ratelimit as ratelimit
    monkeypatch.setattr(config, "_cache",
                        {**config.DEFAULTS, "admin_token": "", "rate_limit": 5},
                        raising=False)
    ratelimit._buckets["ip-a"] = [0.0, __import__("time").monotonic()]
    ratelimit._buckets["ip-b"] = [5.0, __import__("time").monotonic()]
    # a 没令牌 -> 拒；b 满桶 -> 过
    from utils.ratelimit import check_rate_limit
    with app.application.test_request_context("/api/query", environ_base={"REMOTE_ADDR": "ip-a"}):
        assert check_rate_limit(dict(config._cache)) is not None
    with app.application.test_request_context("/api/query", environ_base={"REMOTE_ADDR": "ip-b"}):
        assert check_rate_limit(dict(config._cache)) is None


def test_rate_limit_429_shape(monkeypatch, app):
    """429 响应结构与 OCS handler 兼容（code=-1, msg 有原因）。"""
    import utils.config as config
    monkeypatch.setattr(config, "_cache",
                        {**config.DEFAULTS, "admin_token": "", "rate_limit": 1},
                        raising=False)
    app.get("/api/query", query_string={"title": "__health__"})
    r = app.get("/api/query", query_string={"title": "__health__"})
    body = r.get_json()
    assert r.status_code == 429
    assert body["code"] == -1
    assert "频繁" in body["msg"]
