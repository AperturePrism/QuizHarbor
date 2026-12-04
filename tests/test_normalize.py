"""utils.normalize 单元测试：题干归一化与匹配。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from utils import normalize  # noqa: E402


# ---------------------------------------------------------------- 前缀剥离

@pytest.mark.parametrize("raw,expected", [
    ("【单选题】中国的首都是哪里", "中国的首都是哪里"),
    ("【多选】以下哪些正确", "以下哪些正确"),
    ("【判断题】地球是圆的", "地球是圆的"),
    ("【填空题】水的化学式是____", "水的化学式是____"),   # 下划线归 strip_trailing_marker 管
    ("[单选题]测试", "测试"),
    ("（单选题）测试", "测试"),
    ("1. 测试题", "测试题"),
    ("12、测试题", "测试题"),
    ("(3) 测试题", "测试题"),
    ("第1题 测试题", "测试题"),
    ("第 12 题 测试题", "测试题"),
    ("【1】测试题", "测试题"),
])
def test_strip_prefix(raw, expected):
    assert normalize.strip_question_prefix(raw) == expected


def test_strip_stacked_prefix():
    """题号 + 题型前缀叠加时要都剥掉。"""
    assert normalize.strip_question_prefix("1.【单选题】测试") == "测试"
    assert normalize.strip_question_prefix("第1题【多选】测试") == "测试"


def test_prefix_not_stripped_mid_text():
    """前缀只在开头生效，题干中间的不能动。"""
    assert normalize.strip_question_prefix("关于1.5的计算") == "关于1.5的计算"
    assert normalize.strip_question_prefix("以下第3题的答案") == "以下第3题的答案"


# ---------------------------------------------------------------- 尾部占位

@pytest.mark.parametrize("raw,expected", [
    ("中国的首都是哪里（）", "中国的首都是哪里"),
    ("中国的首都是哪里（  ）", "中国的首都是哪里"),
    ("中国的首都是哪里( )", "中国的首都是哪里"),
    ("中国的首都是哪里（A）", "中国的首都是哪里"),
    ("水的化学式是___", "水的化学式是"),
    ("水的化学式是__", "水的化学式是"),
])
def test_strip_trailing(raw, expected):
    assert normalize.strip_trailing_marker(raw) == expected


# ---------------------------------------------------------------- 全角/大小写

def test_fullwidth_to_halfwidth():
    assert normalize.normalize_question("１＋２＝？") == "1+2="


def test_uppercase_preserved_not_dropped():
    """回归：大写字母曾被过滤掉，导致 HTTP 整段消失。"""
    result = normalize.normalize_question("HTTP默认端口")
    assert "http" in result
    assert result == "http默认端口"


def test_case_insensitive():
    assert (normalize.normalize_question("Which Is Right")
            == normalize.normalize_question("which is right"))


# ---------------------------------------------------------------- 合并行为

@pytest.mark.parametrize("variants", [
    ["【单选题】1+2 = ?", "1+2=?", "1. 1+2 = ?", "(1) 1+2 = ?",
     "第1题 1+2 = ?", "1＋2＝？", "1+2 = ?（  ）", "【单选】1 + 2 = ?"],
    ["中国的首都是哪里", "中国的首都是哪里？", "【单选题】中国的首都是哪里（  ）",
     "2、中国的首都是哪里", "第3题 中国的首都是哪里"],
    ["Which is a programming language?", "which is a programming language",
     "【单选题】Which is a programming language?", "WHICH IS A PROGRAMMING LANGUAGE"],
    ["HTTP默认端口是__，HTTPS是__", "【填空题】HTTP默认端口是__，HTTPS是__",
     "HTTP 默认端口是__, HTTPS 是 ___", "http默认端口是__，https是__"],
    ["水的化学式是__", "水的化学式是___", "水的化学式是（ ）"],
])
def test_variants_merge(variants):
    """同一道题的不同写法必须归一化成同一个键。"""
    keys = {normalize.normalize_question(v) for v in variants}
    assert len(keys) == 1, f"未合并: {keys}"


# ---------------------------------------------------------------- 必须区分

@pytest.mark.parametrize("a,b", [
    ("下列哪个正确", "下列哪个不正确"),        # 否定词
    ("答案是A", "答案是B"),                    # 内容不同
    ("1+2=?", "1+3=?"),                        # 数字不同
    ("中国的首都", "美国的首都"),              # 主体不同
    ("HTTP端口", "HTTPS端口"),                 # 一个字符之差
    ("第一题", "第二题"),                      # 序号在正文里
])
def test_distinct_questions_stay_distinct(a, b):
    """语义不同的题不能被合并，否则会返回错误答案。"""
    assert normalize.normalize_question(a) != normalize.normalize_question(b)


# ---------------------------------------------------------------- 边界

def test_empty_inputs():
    assert normalize.normalize_question("") == ""
    assert normalize.normalize_question(None) == ""
    assert normalize.normalize_question("   ") == ""
    assert normalize.normalize_question("【单选题】") == ""


def test_only_punctuation():
    assert normalize.normalize_question("？。！") == ""


def test_long_text_stable():
    text = "关于计算机网络中OSI七层模型的说法，下列哪一项是正确的？"
    result = normalize.normalize_question(text)
    assert result
    assert normalize.normalize_question(text) == result   # 幂等
    assert normalize.normalize_question(result) == result  # 归一化结果再归一化不变


def test_idempotent():
    """归一化两次结果必须一致（会存进数据库，必须稳定）。"""
    for raw in ["【单选题】1+2 = ?", "中国的首都是哪里？", "HTTP默认端口是__，HTTPS是__"]:
        once = normalize.normalize_question(raw)
        assert normalize.normalize_question(once) == once


# ---------------------------------------------------------------- 相似度

def test_similarity_identical():
    assert normalize.similarity("abc", "abc") == 1.0


def test_similarity_disjoint():
    assert normalize.similarity("abc", "xyz") == 0.0


def test_similarity_partial():
    score = normalize.similarity("中国的首都是哪里", "中国的首都在哪里")
    assert 0.5 < score < 1.0


def test_similarity_empty():
    assert normalize.similarity("", "abc") == 0.0
    assert normalize.similarity("", "") == 0.0
    assert normalize.similarity("a", "abc") == 0.0


# ---------------------------------------------------------------- 键

def test_normalized_key_ignores_type():
    """查询键不含题型：同一题被不同平台标成不同题型时仍应命中。"""
    a = normalize.normalized_key("1+2=?", "单选")
    b = normalize.normalized_key("1+2=?", "多选")
    assert a == b


# ---------------------------------------------------------------- 章节标注

@pytest.mark.parametrize("raw,expected", [
    ("题干（第一章 中国国防）", "题干"),
    ("题干(第一章 中国国防)", "题干"),
    ("题干（第1章 中国国防）", "题干"),
    ("题干（第十二章 信息化战争）", "题干"),
    ("题干（第一章）", "题干"),
    ("题干 ", "题干"),
])
def test_strip_chapter_tag(raw, expected):
    assert normalize.strip_chapter_tag(raw) == expected


def test_chapter_tag_only_at_end():
    """题干中间的「第一章」是正文，不能动。"""
    text = "《第一章 总则》规定了什么"
    assert normalize.strip_chapter_tag(text) == text


def test_chapter_tag_makes_bank_match_page():
    """题库带章节后缀、页面不带 —— 归一化后必须是同一个键。

    这是「307 道导入题一条都没命中」的直接成因。
    """
    bank = "___是指国防法规体系。（第一章 中国国防）"
    page = "___是指国防法规体系。"
    assert normalize.normalize_question(bank) == normalize.normalize_question(page)
