"""utils.bank_adapters 单元测试：各家题库响应的适配。

样本全部取自真实响应的结构（去掉敏感 token），确保适配逻辑贴合实际。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from utils import bank_adapters as A  # noqa: E402


# ---------------------------------------------------------------- 答案清洗

@pytest.mark.parametrize("raw,expected", [
    # 言溪多选的真实格式：分隔符后跟换行
    ("继承#\n封装#\n多态", "继承###封装###多态"),
    ("A#\nB", "A###B"),
    # 单答案
    ("北京", "北京"),
    # 全角井号
    ("甲＃乙", "甲###乙"),
    # 重复分隔符要收敛
    ("甲##乙", "甲###乙"),
    ("甲####乙", "甲###乙"),
    # 空白
    ("  北京  ", "北京"),
    ("北 京", "北京"),
    # 空值
    ("", ""),
    (None, ""),
    ("   ", ""),
])
def test_clean_answer(raw, expected):
    assert A.clean_answer(raw) == expected


def test_clean_answer_strips_html():
    """未收录的文案里带 <a> 标签，清洗后不应残留。"""
    raw = '非常抱歉<a href="https://x" target="_blank">AI搜题</a>'
    result = A.clean_answer(raw)
    assert "<a" not in result
    assert "href" not in result
    assert "非常抱歉" in result


def test_clean_answer_custom_separator():
    assert A.clean_answer("甲#乙#丙", separator="@@") == "甲@@乙@@丙"


def test_clean_answer_multiline_without_separator():
    """没有分隔符时，多行内容拼成一行（不能凭空造分隔符）。"""
    assert A.clean_answer("第一行\n第二行") == "第一行第二行"


# ---------------------------------------------------------------- 未收录识别

@pytest.mark.parametrize("text", [
    "非常抱歉，题库没有该题的答案（ 每日持续更新中 ）",
    "搜不到答案",
    "未找到答案",
    "没有找到",
    "",
    None,
])
def test_looks_like_miss(text):
    assert A.looks_like_miss(text) is True


@pytest.mark.parametrize("text", [
    "北京",
    "对",
    "继承###封装###多态",
    "抱歉，正确答案是北京",   # 含「抱歉」但是真答案
])
def test_looks_like_answer(text):
    assert A.looks_like_miss(text) is False


# ---------------------------------------------------------------- 言溪适配

def test_yanxi_success():
    body = {"code": 1, "data": {"question": "首都是哪里？", "answer": "北京",
                                "times": 92, "ai": False}, "message": "请求成功"}
    result = A.adapt_yanxi(body)
    assert result["answer"] == "北京"
    assert result["times"] == 92
    assert result["from_ai"] is False


def test_yanxi_miss_returns_none():
    """关键：未收录时 HTTP 是 200，只能靠 code 判断。"""
    body = {
        "code": 0,
        "data": {"question": "不存在的题",
                 "answer": "非常抱歉，题库没有该题的答案（ 每日持续更新中 ）",
                 "tags": [{"text": "搜不到答案"}]},
    }
    assert A.adapt_yanxi(body) is None


def test_yanxi_miss_even_if_code_is_1():
    """万一上游用 code=1 但 answer 是道歉文案，也不能当答案。"""
    body = {"code": 1, "data": {"answer": "非常抱歉，题库没有该题的答案"}}
    assert A.adapt_yanxi(body) is None


def test_yanxi_multiselect_cleaned():
    body = {"code": 1, "data": {"question": "以下哪些正确",
                                "answer": "继承#\n封装#\n多态", "times": 90}}
    assert A.adapt_yanxi(body)["answer"] == "继承###封装###多态"


def test_yanxi_ai_flag_preserved():
    body = {"code": 1, "data": {"answer": "北京", "ai": True}}
    assert A.adapt_yanxi(body)["from_ai"] is True


def test_yanxi_malformed_inputs():
    assert A.adapt_yanxi(None) is None
    assert A.adapt_yanxi("text") is None
    assert A.adapt_yanxi({}) is None
    assert A.adapt_yanxi({"code": 1}) is None
    assert A.adapt_yanxi({"code": 1, "data": "not a dict"}) is None
    assert A.adapt_yanxi({"code": 1, "data": {}}) is None
    assert A.adapt_yanxi({"code": 1, "data": {"answer": ""}}) is None


# ---------------------------------------------------------------- OCS 适配

def test_ocs_success():
    body = {"success": True, "code": 1, "answer": "北京", "msg": "缓存"}
    assert A.adapt_ocs(body)["answer"] == "北京"


def test_ocs_miss():
    assert A.adapt_ocs({"code": 0, "answer": None, "msg": "未找到"}) is None


def test_ocs_error():
    assert A.adapt_ocs({"success": False, "code": -1, "msg": "查询失败"}) is None


# ---------------------------------------------------------------- 通用适配

def test_generic_common_fields():
    for body in [{"answer": "北京"}, {"data": "北京"}, {"result": "北京"},
                 {"content": "北京"}, {"data": {"answer": "北京"}}]:
        assert A.adapt_generic(body)["answer"] == "北京"


def test_generic_array_answer():
    assert A.adapt_generic({"answer": ["甲", "乙"]})["answer"] == "甲###乙"


def test_generic_respects_success_flag():
    assert A.adapt_generic({"success": False, "answer": "不该被采纳"}) is None
    assert A.adapt_generic({"status": 0, "answer": "不该被采纳"}) is None


def test_generic_rejects_miss_text():
    assert A.adapt_generic({"answer": "非常抱歉，题库没有该题的答案"}) is None


def test_generic_no_answer():
    assert A.adapt_generic({}) is None
    assert A.adapt_generic(None) is None
    assert A.adapt_generic("text") is None


# ---------------------------------------------------------------- 注册表

def test_get_by_name():
    assert A.get("yanxi") is A.adapt_yanxi
    assert A.get("ocs") is A.adapt_ocs
    assert A.get("generic") is A.adapt_generic
    assert A.get("unknown") is A.adapt_generic
    assert A.get("") is A.adapt_generic


def test_guess_by_url():
    assert A.guess("https://tk.enncy.cn/query") == "yanxi"
    assert A.guess("http://10.0.0.1:5000/api/query") == "ocs"
    assert A.guess("https://other.com/search") == "generic"
    assert A.guess("") == "generic"
