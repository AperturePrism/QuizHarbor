"""答案有效性判定测试：区分「接口/模型失败」「模型拒绝作答」与「正常答案」。

误判代价不对称：
  漏判 —— 把拒答缓存进去，那题以后一直返回无用的「无法作答」
  误判 —— 把正确答案丢掉，用户看到「未找到」
后者更糟，所以测试重点在「不能误伤正常答案」。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from utils.aiAnwser import is_error_answer  # noqa: E402


# ---------------------------------------------------------------- 接口/模型失败

@pytest.mark.parametrize("answer", [
    None,
    "",
    "   ",
    "API调用失败: HTTP 401 - invalid token",
    "API请求异常: Connection timeout",
    "API调用超时，请稍后再试",
    "API响应解析失败: Expecting value",
    "无法从API获取答案",
    "多次尝试后仍无法获取答案，请稍后再试",
])
def test_errors_are_invalid(answer):
    assert is_error_answer(answer) is True


# ---------------------------------------------------------------- 拒绝作答

@pytest.mark.parametrize("answer", [
    "无法作答",
    "无法回答",
    "我无法回答",
    "无法确定",
    "无法判断",
    "无法提供",
    "不知道",
    "信息不足",
    "题目不完整",
    "题目有误",
    "抱歉，我无法回答",
    "抱歉，无法作答",
    "对不起，我不能回答",
    "unable to answer",
    "cannot answer",
    "I don't know",
])
def test_refusals_are_invalid(answer):
    """拒绝作答不能被当成答案写进缓存。"""
    assert is_error_answer(answer) is True


# ---------------------------------------------------------------- 正常答案

@pytest.mark.parametrize("answer", [
    "北京",
    "对",
    "错",
    "2",
    "list",
    "80###443",
    "封装###继承###多态",
    "H2O###氧",
    "实现中华民族伟大复兴",
])
def test_short_answers_are_valid(answer):
    assert is_error_answer(answer) is False


@pytest.mark.parametrize("answer", [
    # 含拒绝词但其实是正常长答案
    "这句话表达了作者无法确定的心情，属于文学手法",
    "无法作答并不是答案，而是模型的推脱",
    "抱歉，这个问题的正确答案是北京",
    "不知道这个词在本文中表示疑惑",
    "信息不足时应当查阅资料",
    "无法确定性是量子力学的基本特征之一",
    # 最终给出了答案，不该被丢掉
    "我无法回答这个问题，但从原文看答案是B",
    "难以确定，不过按教材说法应选 A",
])
def test_normal_answers_not_falsely_rejected(answer):
    """关键回归：正常答案里出现「无法」「抱歉」等词时不能被误判。"""
    assert is_error_answer(answer) is False


def test_long_text_with_refusal_word_is_valid():
    """长回复不做拒绝判定 —— 长文本里出现这些词太常见了。"""
    text = "抱歉打扰了。" + "这是一段很长的解析内容。" * 5
    assert is_error_answer(text) is False


# ---------------------------------------------------------------- 边界

def test_exactly_at_length_boundary():
    """恰好等于长度上限的拒答要被识别。"""
    assert is_error_answer("无法确定答案是什么") is True


def test_slightly_over_length_boundary():
    """超过上限就不再按拒绝处理，避免误伤。"""
    long_refusal = "无法作答" + "补" * 20
    assert is_error_answer(long_refusal) is False


# ---------------------------------------------------------------- 图片解析

from utils.aiAnwser import parse_images  # noqa: E402


def test_parse_images_data_uri_string():
    """OCS 传的可能是 JSON 字符串。"""
    raw = '["data:image/png;base64,iVBORw0KGgo="]'
    assert parse_images(raw) == ["data:image/png;base64,iVBORw0KGgo="]


def test_parse_images_list():
    raw = ["data:image/png;base64,AAA", "https://cdn.example.com/a.png"]
    assert parse_images(raw) == raw


def test_parse_images_empty_variants():
    for raw in (None, "", "[]", "null", "{}", [], {}):
        assert parse_images(raw) == []


def test_parse_images_object_form():
    """有些实现传对象数组。"""
    raw = '[{"url": "https://x.com/a.png"}]'
    assert parse_images(raw) == ["https://x.com/a.png"]


def test_parse_images_bare_base64_gets_data_uri():
    """裸 base64 要补上 data URI 头，否则模型收不了。"""
    raw = '[{"base64": "iVBORw0KGgo=", "type": "image/jpeg"}]'
    result = parse_images(raw)
    assert result and result[0].startswith("data:image/jpeg;base64,")


def test_parse_images_invalid_base64_mime_falls_back_to_png():
    raw = '[{"base64": "AAAA", "type": "text/plain"}]'
    assert parse_images(raw)[0].startswith("data:image/png;base64,")


def test_parse_images_plain_url_string():
    """直接传一个 URL（不是 JSON 数组）也要认。"""
    assert parse_images("https://x.com/a.png") == ["https://x.com/a.png"]


def test_parse_images_ignores_non_image_strings():
    assert parse_images('["随便一段文字"]') == []


def test_parse_images_caps_count():
    from utils.aiAnwser import MAX_IMAGES
    raw = [f"data:image/png;base64,IMG{i}" for i in range(10)]
    assert len(parse_images(raw)) == MAX_IMAGES


def test_estimate_image_bytes():
    from utils.aiAnwser import estimate_image_bytes
    # base64 长度 * 3/4
    assert estimate_image_bytes("data:image/png;base64," + "A" * 400) == 300
    # 远程 URL 不做估算
    assert estimate_image_bytes("https://x.com/a.png") == 0


def test_build_multimodal_content_shape():
    from utils.aiAnwser import build_multimodal_content
    content = build_multimodal_content("题目", "A/B", "single",
                                       ["data:image/png;base64,AAA"])
    assert content[0]["type"] == "text"
    assert "题目" in content[0]["text"]
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"] == "data:image/png;base64,AAA"


def test_build_multimodal_content_handles_empty_title():
    """纯图片题没有文字题干，也要能构造出请求。"""
    from utils.aiAnwser import build_multimodal_content
    content = build_multimodal_content("", "", "", ["data:image/png;base64,AAA"])
    assert content[0]["type"] == "text"
    assert "图片" in content[0]["text"]


# ---------------------------------------------------------------- 题干回显

from utils.aiAnwser import looks_like_echo  # noqa: E402


def test_echo_exact_match_detected():
    """模型把题干原样当答案返回 —— 这类不能入库。"""
    assert looks_like_echo("__测试题__xyzzy", "__测试题__xyzzy") is True
    assert looks_like_echo("ABC-123", "ABC-123") is True


def test_echo_ignores_punctuation_and_space():
    assert looks_like_echo("这是一道测试题", "这是一道测试题。") is True
    assert looks_like_echo("这是 一道 测试题", "这是一道测试题") is True


def test_echo_not_triggered_for_real_answers():
    assert looks_like_echo("北京", "中国的首都是哪里") is False
    assert looks_like_echo("对", "地球是圆的") is False
    assert looks_like_echo("list", "Python中哪个是可变类型") is False
    assert looks_like_echo("封装###继承", "以下哪些是面向对象特性") is False


def test_echo_short_answer_not_flagged():
    """短答案即使和题干相同也不判回显，避免误伤。"""
    # 「对」既是题干也可能真是答案
    assert looks_like_echo("对", "对") is False
    assert looks_like_echo("A", "A") is False


def test_echo_empty_inputs():
    assert looks_like_echo("", "题") is False
    assert looks_like_echo("答案", "") is False
    assert looks_like_echo(None, "题") is False
    assert looks_like_echo("答案", None) is False


def test_echo_long_question_containing_answer_not_flagged():
    """答案只是题干的一部分，不算回显。"""
    assert looks_like_echo("北京", "中国的首都是哪里，请从以下选项中选择") is False


def test_probe_titles_do_not_get_deleted_by_tests():
    """回归：测试代码不该删除真实题目。

    这条测试守护的是「测试的副作用边界」—— 之前测试为了造「未命中」
    场景删掉了库里的真实记录，属于测试污染用户数据。
    """
    import pathlib
    import re as _re

    src = pathlib.Path(__file__).resolve().parent.parent / "test_api.py"
    text = src.read_text(encoding="utf-8")

    # 只看真正的 request 调用行，不匹配 check() 的说明文字
    dangerous = []
    for line in text.splitlines():
        stripped = line.strip()
        if "request(" not in stripped:
            continue
        if '"DELETE"' not in stripped and "'DELETE'" not in stripped:
            continue
        if "questions/" not in stripped:
            continue
        dangerous.append(stripped)

    assert dangerous, "没找到任何删除调用，测试可能失效了"
    for line in dangerous:
        assert (
            "item['id']" in line          # 循环删除当前筛选结果
            or "probe_id" in line          # 删除本用例自己创建的探针
            or "__" in line                # 探针前缀
            or "probe" in line.lower()
        ), f"可疑的删除操作，可能误删真实数据: {line}"


# ---------------------------------------------------------------- 环境变量覆盖

def test_empty_env_var_does_not_override_config(tmp_path, monkeypatch):
    """空环境变量不能覆盖 config.json。

    docker-compose 里写 `OCS_ADMIN_TOKEN: "${OCS_ADMIN_TOKEN:-}"` 时，
    没设 .env 就会传入空字符串。如果让它覆盖，config.json 里的 token
    会被抹掉，管理接口失去鉴权。
    """
    import importlib
    import json

    (tmp_path / "config.json").write_text(
        json.dumps({"admin_token": "from-file", "port": 5000}), encoding="utf-8"
    )
    monkeypatch.setenv("OCS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OCS_ADMIN_TOKEN", "")
    import utils.config as config
    importlib.reload(config)
    try:
        assert config.get_config()["admin_token"] == "from-file"
    finally:
        monkeypatch.delenv("OCS_ADMIN_TOKEN", raising=False)
        importlib.reload(config)


def test_nonempty_env_var_overrides_config(tmp_path, monkeypatch):
    import importlib
    import json

    (tmp_path / "config.json").write_text(
        json.dumps({"admin_token": "from-file"}), encoding="utf-8"
    )
    monkeypatch.setenv("OCS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OCS_ADMIN_TOKEN", "from-env")
    import utils.config as config
    importlib.reload(config)
    try:
        assert config.get_config()["admin_token"] == "from-env"
    finally:
        monkeypatch.delenv("OCS_ADMIN_TOKEN", raising=False)
        importlib.reload(config)
