"""utils.upstream 测试：外部题库兜底链路。

不依赖真实网络 —— 用 monkeypatch 替换 requests，保证测试可离线跑。
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from utils import upstream  # noqa: E402


class FakeResponse:
    def __init__(self, payload: Any, status: int = 200) -> None:
        self._payload = payload
        self.status_code = status
        self.text = str(payload)

    def json(self) -> Any:
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


@pytest.fixture()
def configured(monkeypatch):
    """配置一个言溪题库，并重置配置缓存。"""
    import utils.config as config
    monkeypatch.setattr(config, "_cache", {
        **config.DEFAULTS,
        "upstream_banks": [{"name": "yanxi", "enabled": True}],
        "yanxi_token": "test-token",
        "upstream_timeout": 5,
    }, raising=False)
    return config._cache


# ---------------------------------------------------------------- 模板替换

def test_fill_template_string():
    result = upstream._fill_template("题目：{title}", {"title": "1+2"})
    assert result == "题目：1+2"


def test_fill_template_nested():
    result = upstream._fill_template(
        {"a": "{title}", "b": {"c": ["{type}", "x"]}},
        {"title": "T", "type": "single"},
    )
    assert result == {"a": "T", "b": {"c": ["single", "x"]}}


def test_fill_template_leaves_unknown_braces():
    """JSON 里的花括号不能被误伤。"""
    result = upstream._fill_template('{"handler":"return (env) => env.x"}',
                                     {"title": "T"})
    assert "handler" in result


# ---------------------------------------------------------------- 题库解析

def test_resolve_banks_from_name(configured):
    banks = upstream._resolve_banks()
    assert len(banks) == 1
    assert banks[0]["url"] == "https://tk.enncy.cn/query"
    # token 应被注入请求体
    assert banks[0]["body"]["token"] == "test-token"


def test_resolve_banks_disabled_skipped(monkeypatch):
    import utils.config as config
    monkeypatch.setattr(config, "_cache", {
        **config.DEFAULTS,
        "upstream_banks": [{"name": "yanxi", "enabled": False}],
    }, raising=False)
    assert upstream._resolve_banks() == []


def test_resolve_banks_empty(monkeypatch):
    import utils.config as config
    monkeypatch.setattr(config, "_cache", {
        **config.DEFAULTS, "upstream_banks": [],
    }, raising=False)
    assert upstream._resolve_banks() == []


def test_resolve_banks_accepts_string(monkeypatch):
    """配置里只写 'yanxi' 这种简写也要能用。"""
    import utils.config as config
    monkeypatch.setattr(config, "_cache", {
        **config.DEFAULTS, "upstream_banks": ["yanxi"],
        "yanxi_token": "t",
    }, raising=False)
    banks = upstream._resolve_banks()
    assert len(banks) == 1
    assert banks[0]["name"] == "言溪题库"


# ---------------------------------------------------------------- 单题库查询

def test_query_one_success(configured, monkeypatch):
    payload = {"code": 1, "data": {"question": "Q?", "answer": "北京", "times": 5}}
    monkeypatch.setattr(upstream.requests, "post",
                        lambda *a, **kw: FakeResponse(payload))
    bank = upstream._resolve_banks()[0]
    result = upstream._query_one(bank, "Q", "", "single", 5)
    assert result["answer"] == "北京"
    assert result["bank"] == "言溪题库"


def test_query_one_miss(configured, monkeypatch):
    """未收录时 code=0，适配器应返回 None。"""
    payload = {"code": 0, "data": {"answer": "非常抱歉，题库没有该题的答案"}}
    monkeypatch.setattr(upstream.requests, "post",
                        lambda *a, **kw: FakeResponse(payload))
    bank = upstream._resolve_banks()[0]
    assert upstream._query_one(bank, "Q", "", "single", 5) is None


def test_query_one_http_error(configured, monkeypatch):
    monkeypatch.setattr(upstream.requests, "post",
                        lambda *a, **kw: FakeResponse({}, status=500))
    bank = upstream._resolve_banks()[0]
    assert upstream._query_one(bank, "Q", "", "single", 5) is None


def test_query_one_network_error(configured, monkeypatch):
    def boom(*a, **kw):
        raise upstream.requests.exceptions.ConnectionError("network down")
    monkeypatch.setattr(upstream.requests, "post", boom)
    bank = upstream._resolve_banks()[0]
    # 网络异常必须被吞掉，不能影响主链路
    assert upstream._query_one(bank, "Q", "", "single", 5) is None


def test_query_one_non_json(configured, monkeypatch):
    monkeypatch.setattr(upstream.requests, "post",
                        lambda *a, **kw: FakeResponse(ValueError("not json")))
    bank = upstream._resolve_banks()[0]
    assert upstream._query_one(bank, "Q", "", "single", 5) is None


def test_query_one_cleans_multiline_answer(configured, monkeypatch):
    """言溪多选答案带换行，必须清洗成 ### 连接。"""
    payload = {"code": 1, "data": {"answer": "继承#\n封装#\n多态"}}
    monkeypatch.setattr(upstream.requests, "post",
                        lambda *a, **kw: FakeResponse(payload))
    bank = upstream._resolve_banks()[0]
    assert upstream._query_one(bank, "Q", "", "multiple", 5)["answer"] == "继承###封装###多态"


# ---------------------------------------------------------------- 链路

def test_query_upstream_disabled(monkeypatch):
    import utils.config as config
    monkeypatch.setattr(config, "_cache", {
        **config.DEFAULTS, "upstream_banks": [],
    }, raising=False)
    assert upstream.query_upstream("任意题") is None


def test_query_upstream_falls_through_on_failure(monkeypatch):
    """第一个题库失败时不该中断，应返回 None 让上层走 AI。"""
    import utils.config as config
    monkeypatch.setattr(config, "_cache", {
        **config.DEFAULTS,
        "upstream_banks": [{"name": "yanxi", "enabled": True}],
        "yanxi_token": "t",
    }, raising=False)

    def boom(*a, **kw):
        raise upstream.requests.exceptions.Timeout("timeout")
    monkeypatch.setattr(upstream.requests, "post", boom)
    assert upstream.query_upstream("题") is None


def test_test_upstream_reports_results(configured, monkeypatch):
    payload = {"code": 1, "data": {"answer": "北京"}}
    monkeypatch.setattr(upstream.requests, "post",
                        lambda *a, **kw: FakeResponse(payload))
    result = upstream.test_upstream("题")
    assert result["configured"] == 1
    assert result["results"][0]["ok"] is True
    assert result["results"][0]["answer"] == "北京"


def test_test_upstream_handles_no_banks(monkeypatch):
    import utils.config as config
    monkeypatch.setattr(config, "_cache", {
        **config.DEFAULTS, "upstream_banks": [],
    }, raising=False)
    result = upstream.test_upstream("题")
    assert result["configured"] == 0
    assert result["results"] == []


# ---------------------------------------------------------------- 配置类型

def test_upstream_banks_survives_config_coercion(tmp_path, monkeypatch):
    """回归：配置系统曾把列表字段 str() 成字符串，导致题库配置失效。"""
    monkeypatch.setenv("OCS_DATA_DIR", str(tmp_path))
    import utils.config as config
    importlib.reload(config)

    config.update_config({
        "upstream_banks": [{"name": "yanxi", "enabled": True}],
    })
    fresh = config.get_config(refresh=True)
    assert isinstance(fresh["upstream_banks"], list)
    assert fresh["upstream_banks"][0]["name"] == "yanxi"


def test_upstream_banks_accepts_json_string(tmp_path, monkeypatch):
    """环境变量传 JSON 字符串也应能解析。"""
    monkeypatch.setenv("OCS_DATA_DIR", str(tmp_path))
    import utils.config as config
    importlib.reload(config)

    config.update_config({"upstream_banks": '[{"name": "yanxi"}]'})
    fresh = config.get_config(refresh=True)
    assert isinstance(fresh["upstream_banks"], list)
    assert fresh["upstream_banks"][0]["name"] == "yanxi"

# ---------------------------------------------------------------- 答案长度

@pytest.mark.parametrize("answer,qtype,expected", [
    ("对", "judgement", False),
    ("北京", "single", False),
    ("list", "single", False),
    ("封装###继承###多态", "multiple", False),
    ("H2O###氧", "completion", False),
    # 短答案在宽松题型下也放行
    ("封装###继承###多态", "completion", False),
])
def test_normal_answers_pass_length_check(answer, qtype, expected):
    assert upstream.answer_too_long(answer, qtype) is expected


def test_essay_answer_rejected_for_multiple_choice():
    """回归：言溪对选择题返回 153 字论述文，必须被拦下。"""
    essay = ("（1）封装性：封装是面向对象的核心思想，将对象的属性和行为封装起来，"
             "不需要让外界知道具体实现细节，这就是封装思想。") * 3
    assert upstream.answer_too_long(essay, "multiple") is True
    assert upstream.answer_too_long(essay, "多选") is True
    assert upstream.answer_too_long(essay, "judgement") is True


def test_unknown_type_is_lenient():
    """题型未知时放宽，避免误杀简答题的答案。"""
    middle = "这是一段中等长度的答案" * 8
    assert upstream.answer_too_long(middle, "") is False


def test_empty_answer_not_flagged():
    assert upstream.answer_too_long("", "single") is False


def test_query_one_drops_essay(configured, monkeypatch):
    """端到端：论述文答案不该被当成选择题答案返回。"""
    essay = "（1）封装性：将对象的属性和行为封装起来。" * 10
    payload = {"code": 1, "data": {"answer": essay}}
    monkeypatch.setattr(upstream.requests, "post",
                        lambda *a, **kw: FakeResponse(payload))
    bank = upstream._resolve_banks()[0]
    assert upstream._query_one(bank, "Q", "", "multiple", 5) is None


# ---------------------------------------------------------------- 增删改查

@pytest.fixture()
def empty_banks(tmp_path, monkeypatch):
    """清空题库配置，用独立的配置目录避免污染。"""
    monkeypatch.setenv("OCS_DATA_DIR", str(tmp_path))
    import utils.config as config
    importlib.reload(config)
    import utils.upstream as up
    importlib.reload(up)
    config.update_config({"upstream_banks": []})
    return up


def test_add_builtin_bank(empty_banks):
    bank = empty_banks.add_bank({"id": "yanxi"})
    assert bank["id"] == "yanxi"
    assert bank["url"] == "https://tk.enncy.cn/query"
    assert bank["adapter"] == "yanxi"


def test_add_custom_bank_fills_defaults(empty_banks):
    bank = empty_banks.add_bank({
        "id": "mybank", "name": "我的题库",
        "url": "https://example.com/api",
    })
    assert bank["id"] == "mybank"
    assert bank["display_name"] == "我的题库"
    assert bank["method"] == "post"
    assert bank["adapter"] == "generic"
    assert bank["body"] == {"title": "{title}", "options": "{options}", "type": "{type}"}


def test_add_bank_requires_url(empty_banks):
    with pytest.raises(ValueError, match="url"):
        empty_banks.add_bank({"name": "没有url"})


def test_add_bank_rejects_duplicate_id(empty_banks):
    empty_banks.add_bank({"id": "yanxi"})
    with pytest.raises(ValueError, match="已存在"):
        empty_banks.add_bank({"id": "yanxi"})


def test_add_bank_generates_id_from_url(empty_banks):
    bank = empty_banks.add_bank({"url": "https://example.com/api/search"})
    assert bank["id"]
    assert "example" in bank["id"]


def test_list_banks_excludes_used_templates(empty_banks):
    empty_banks.add_bank({"id": "yanxi"})
    data = empty_banks.list_banks()
    assert len(data["banks"]) == 1
    # 已添加的内置题库不再出现在模板里，避免重复添加
    assert all(t["id"] != "yanxi" for t in data["templates"])


def test_update_bank(empty_banks):
    empty_banks.add_bank({"id": "mybank", "url": "https://old.example.com"})
    updated = empty_banks.update_bank("mybank", {
        "url": "https://new.example.com", "method": "get",
    })
    assert updated["url"] == "https://new.example.com"
    assert updated["method"] == "get"
    # 未提到的字段保持不变
    assert updated["adapter"] == "generic"


def test_update_bank_cannot_change_id(empty_banks):
    empty_banks.add_bank({"id": "mybank", "url": "https://x.example.com"})
    updated = empty_banks.update_bank("mybank", {"id": "other"})
    assert updated["id"] == "mybank"


def test_update_missing_bank_raises(empty_banks):
    with pytest.raises(KeyError):
        empty_banks.update_bank("nope", {"url": "https://x.com"})


def test_delete_bank(empty_banks):
    empty_banks.add_bank({"id": "yanxi"})
    assert empty_banks.delete_bank("yanxi") is True
    assert empty_banks.list_banks()["banks"] == []
    # 再删一次返回 False，不报错
    assert empty_banks.delete_bank("yanxi") is False


def test_toggle_enabled(empty_banks):
    empty_banks.add_bank({"id": "yanxi"})
    empty_banks.update_bank("yanxi", {"enabled": False})
    # 禁用的题库不参与查询
    assert empty_banks._resolve_banks() == []
    empty_banks.update_bank("yanxi", {"enabled": True})
    assert len(empty_banks._resolve_banks()) == 1


def test_reorder_banks(empty_banks):
    empty_banks.add_bank({"id": "yanxi"})
    empty_banks.add_bank({"id": "other", "url": "https://other.example.com"})
    empty_banks.reorder_banks(["other", "yanxi"])
    assert [b["id"] for b in empty_banks.list_banks()["banks"]] == ["other", "yanxi"]


def test_reorder_keeps_unlisted_banks(empty_banks):
    """order 里没提到的题库不能被丢掉。"""
    empty_banks.add_bank({"id": "yanxi"})
    empty_banks.add_bank({"id": "other", "url": "https://other.example.com"})
    empty_banks.reorder_banks(["other"])
    ids = [b["id"] for b in empty_banks.list_banks()["banks"]]
    assert set(ids) == {"yanxi", "other"}
    assert ids[0] == "other"


def test_custom_bank_end_to_end(empty_banks, monkeypatch):
    """自定义题库能真正走通完整链路。"""
    empty_banks.add_bank({
        "id": "custom", "url": "https://custom.example.com/api",
        "adapter": "generic",
        "body": {"q": "{title}"},
    })
    monkeypatch.setattr(empty_banks.requests, "post",
                        lambda *a, **kw: FakeResponse({"answer": "自定义答案"}))
    result = empty_banks.query_upstream("任意题")
    assert result["answer"] == "自定义答案"
    assert result["bank"] == "custom"


def test_preview_bank_does_not_save(empty_banks, monkeypatch):
    """预览用未保存的配置试查，不应写进配置。"""
    monkeypatch.setattr(empty_banks.requests, "post",
                        lambda *a, **kw: FakeResponse({"answer": "预览答案"}))
    result = empty_banks.preview_bank({
        "id": "temp", "url": "https://temp.example.com/api",
    })
    assert result["ok"] is True
    assert result["answer"] == "预览答案"
    assert empty_banks.list_banks()["banks"] == []


def test_preview_bank_reports_failure(empty_banks, monkeypatch):
    monkeypatch.setattr(empty_banks.requests, "post",
                        lambda *a, **kw: FakeResponse({}, status=500))
    result = empty_banks.preview_bank({"url": "https://x.example.com"})
    assert result["ok"] is False


def test_preview_bank_requires_url(empty_banks):
    result = empty_banks.preview_bank({"id": "x"})
    assert result["ok"] is False
    assert "url" in result["error"]


def test_unknown_adapter_falls_back_to_generic(empty_banks, monkeypatch):
    """adapter 名写错时不该直接放弃，回退到通用解析。"""
    monkeypatch.setattr(empty_banks.requests, "post",
                        lambda *a, **kw: FakeResponse({"answer": "北京"}))
    result = empty_banks.preview_bank({
        "url": "https://x.example.com", "adapter": "typo-adapter",
    })
    assert result["ok"] is True
    assert result["answer"] == "北京"


# ---------------------------------------------------------------- 错峰竞速

def test_hedge_first_hit_wins(configured, monkeypatch):
    """两个库都命中时，先返回的胜出。"""
    calls = []

    def fake_query_one(bank, title, options, qtype, timeout):
        calls.append(bank["name"])
        # slow 先启动但 2s 才命中；fast 在 stagger 之后启动、0.1s 命中
        # —— fast（~0.7s）先到队列，胜出
        import time as _t
        _t.sleep(0.1 if bank["name"] == "fast" else 2.0)
        return {"answer": f"ans-{bank['name']}", "bank": bank["name"],
                "matched_question": title, "from_ai": False}

    monkeypatch.setattr(upstream, "_query_one", fake_query_one)
    banks = [{"name": "slow", "enabled": True},
             {"name": "fast", "enabled": True}]
    result = upstream._hedge_query(banks, "t", "", "single", 5.0)
    assert result["answer"] == "ans-fast"


def test_hedge_slow_first_still_hit(configured, monkeypatch):
    """第一个库慢（> stagger），第二个快 —— 依然能拿到结果。"""
    def fake_query_one(bank, title, options, qtype, timeout):
        import time as _t
        _t.sleep(1.2 if bank["name"] == "slow" else 0.1)
        if bank["name"] == "slow":
            return None
        return {"answer": "quick", "bank": bank["name"],
                "matched_question": title, "from_ai": False}

    monkeypatch.setattr(upstream, "_query_one", fake_query_one)
    monkeypatch.setattr(upstream, "HEDGE_STAGGER", 0.2)
    banks = [{"name": "slow", "enabled": True},
             {"name": "quick", "enabled": True}]
    result = upstream._hedge_query(banks, "t", "", "single", 5.0)
    assert result["answer"] == "quick"


def test_hedge_all_miss(configured, monkeypatch):
    """全部未命中返回 None。"""
    monkeypatch.setattr(upstream, "_query_one",
                        lambda *a: None)
    monkeypatch.setattr(upstream, "HEDGE_STAGGER", 0.05)
    banks = [{"name": "a", "enabled": True}, {"name": "b", "enabled": True}]
    assert upstream._hedge_query(banks, "t", "", "single", 2.0) is None


def test_hedge_worker_exception_ignored(configured, monkeypatch):
    """worker 抛异常不炸整条链路，记为未命中。"""
    def fake_query_one(bank, title, options, qtype, timeout):
        if bank["name"] == "boom":
            raise RuntimeError("boom")
        return {"answer": "ok", "bank": bank["name"],
                "matched_question": title, "from_ai": False}

    monkeypatch.setattr(upstream, "_query_one", fake_query_one)
    monkeypatch.setattr(upstream, "HEDGE_STAGGER", 0.05)
    banks = [{"name": "boom", "enabled": True},
             {"name": "good", "enabled": True}]
    result = upstream._hedge_query(banks, "t", "", "single", 3.0)
    assert result["answer"] == "ok"


def test_query_upstream_single_bank_direct(configured, monkeypatch):
    """单库走直连路径，不起线程。"""
    import utils.config as config
    called = []
    monkeypatch.setattr(upstream, "_query_one",
                        lambda *a: called.append(a) or None)
    monkeypatch.setattr(config, "_cache", {
        "upstream_enabled": True,
        "upstream_banks": ["yanxi"],
    }, raising=False)
    assert upstream.query_upstream("t") is None
    assert len(called) == 1
