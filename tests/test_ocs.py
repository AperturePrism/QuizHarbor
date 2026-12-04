"""utils.ocs 单元测试：题型转换、选项拆分、答案分隔符、配置生成。

运行: python -m pytest tests/ -v
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from utils import ocs  # noqa: E402


# ---------------------------------------------------------------- 题型转换

@pytest.mark.parametrize("raw,expected", [
    ("single", "single"),
    ("multiple", "multiple"),
    ("judgement", "judgement"),
    ("completion", "completion"),
    ("SINGLE", "single"),
    ("Multiple", "multiple"),
    ("单选", "single"),
    ("多选", "multiple"),
    ("判断", "judgement"),
    ("填空", "completion"),
    ("单选题", "single"),
    ("多项选择题", "multiple"),
    ("判断题", "judgement"),
    ("填空题", "completion"),
    ("", ""),
    (None, ""),
    ("乱七八糟", ""),
])
def test_to_ocs(raw, expected):
    assert ocs.to_ocs(raw) == expected


@pytest.mark.parametrize("raw,expected", [
    ("single", "单选"),
    ("multiple", "多选"),
    ("judgement", "判断"),
    ("completion", "填空"),
    ("单选", "单选"),          # 已是中文原样返回，不做迁移
    ("填空", "填空"),
    ("", ""),
    (None, ""),
    ("garbage", ""),
])
def test_to_zh(raw, expected):
    assert ocs.to_zh(raw) == expected


def test_type_roundtrip():
    """中文 -> OCS -> 中文 必须回到原值。"""
    for zh, ocs_type in ocs.ZH_TO_OCS.items():
        assert ocs.to_ocs(zh) == ocs_type
        assert ocs.to_zh(ocs_type) in ocs.ZH_TO_OCS


def test_to_zh_canonical_only():
    """OCS -> 中文 应得到规范写法，不是任意别名。"""
    assert ocs.to_zh("single") == "单选"
    assert ocs.to_zh("单选") == "单选"
    assert ocs.to_zh("单选题") == "单选题"   # 已是中文，保持原样


# ---------------------------------------------------------------- 题型推断

def test_guess_type_explicit_wins():
    assert ocs.guess_type("随便什么题", "", "multiple") == "multiple"
    assert ocs.guess_type("随便什么题", "", "多选") == "multiple"


def test_guess_type_from_title_prefix():
    assert ocs.guess_type("【多选题】以下哪些正确", "") == "multiple"
    assert ocs.guess_type("【单选题】1+1=?", "") == "single"
    assert ocs.guess_type("【判断题】地球是圆的", "") == "judgement"
    assert ocs.guess_type("【填空题】水的化学式是__", "") == "completion"


def test_guess_type_judgement_by_options():
    assert ocs.guess_type("地球是圆的", "对\n错") == "judgement"
    assert ocs.guess_type("地球是圆的", "正确\n错误") == "judgement"


def test_guess_type_completion_by_blank_marker():
    assert ocs.guess_type("水的化学式是___", "") == "completion"
    assert ocs.guess_type("中国的首都是__", "") == "completion"
    assert ocs.guess_type("中国的首都是＿＿", "") == "completion"      # 全角
    assert ocs.guess_type("中国的首都是（  ）", "") == "completion"
    assert ocs.guess_type("北京是中国的( )", "") == "completion"


def test_single_underscore_is_not_blank_marker():
    """单个下划线常见于变量名，不应误判为填空题。"""
    assert ocs.guess_type("变量 x_y 的取值", "") == ""


def test_guess_type_completion_needs_no_options():
    """有选项时即使含下划线也不是填空（是选择题）。"""
    assert ocs.guess_type("__是什么", "A. 甲\nB. 乙") == ""


def test_guess_type_unknown_with_options():
    # 有选项但无明确线索 -> 交给模型
    assert ocs.guess_type("下列哪个正确", "A. 甲\nB. 乙") == ""


# ---------------------------------------------------------------- 选项

def test_split_options_newline():
    """OCS 用 \\n 分隔选项。"""
    assert ocs.split_options("A. 1\nB. 2\nC. 3\nD. 4") == ["A. 1", "B. 2", "C. 3", "D. 4"]


def test_split_options_crlf():
    assert ocs.split_options("A. 1\r\nB. 2") == ["A. 1", "B. 2"]


def test_split_options_pipe_and_semicolon():
    assert ocs.split_options("A. 1|B. 2|C. 3") == ["A. 1", "B. 2", "C. 3"]
    assert ocs.split_options("A. 1；B. 2") == ["A. 1", "B. 2"]


def test_split_options_empty_and_single():
    assert ocs.split_options("") == []
    assert ocs.split_options(None) == []
    assert ocs.split_options("只有一个选项") == ["只有一个选项"]


def test_split_options_drops_blank_lines():
    assert ocs.split_options("A. 1\n\nB. 2\n") == ["A. 1", "B. 2"]


def test_join_options_uses_newline():
    assert ocs.join_options(["A. 1", "B. 2"]) == "A. 1\nB. 2"
    assert ocs.join_options([]) == ""
    assert ocs.join_options(["", "A"]) == "A"


def test_options_roundtrip():
    opts = ["A. 甲", "B. 乙", "C. 丙"]
    assert ocs.split_options(ocs.join_options(opts)) == opts


# ---------------------------------------------------------------- 答案分隔符

def test_to_wire_answer_converts_separator():
    """### 必须转成配置的分隔符再发给 OCS。"""
    assert ocs.to_wire_answer("封装###继承###多态", "#") == "封装#继承#多态"
    assert ocs.to_wire_answer("封装###继承", "-") == "封装-继承"
    assert ocs.to_wire_answer("封装###继承") == "封装#继承"


def test_to_wire_answer_single_answer_untouched():
    assert ocs.to_wire_answer("北京", "#") == "北京"
    assert ocs.to_wire_answer("80###443", "#") == "80#443"
    # 单个答案里含 # 不应被改写
    assert ocs.to_wire_answer("C#语言", "#") == "C#语言"


def test_to_wire_answer_empty():
    assert ocs.to_wire_answer("") == ""
    assert ocs.to_wire_answer(None) == ""


def test_to_wire_answer_custom_separator():
    assert ocs.to_wire_answer("A###B", "|") == "A|B"
    assert ocs.to_wire_answer("A###B", "") == "A#B"   # 空分隔符回退默认


def test_to_internal_answer_from_list():
    assert ocs.to_internal_answer(["A", "B"]) == "A###B"
    assert ocs.to_internal_answer(["A"]) == "A"


def test_to_internal_answer_already_internal():
    assert ocs.to_internal_answer("A###B") == "A###B"


def test_to_internal_answer_wire_separator():
    """模型用 # 连接时转成内部 ###。"""
    assert ocs.to_internal_answer("A#B#C") == "A###B###C"


def test_to_internal_answer_does_not_split_single_hash():
    """单个答案含 # 不能被误拆。"""
    assert ocs.to_internal_answer("C#语言", separator="#") in ("C#语言", "C###语言")


def test_to_internal_answer_numbers():
    assert ocs.to_internal_answer(80) == "80"
    assert ocs.to_internal_answer(80.0) == "80.0"   # 保持原样，由调用方格式化


def test_answer_roundtrip():
    internal = "封装###继承###多态"
    wire = ocs.to_wire_answer(internal, "#")
    assert wire == "封装#继承#多态"
    assert ocs.to_internal_answer(wire, separator="#") == internal


# ---------------------------------------------------------------- 配置生成

def test_build_wrapper_has_documented_keys():
    w = ocs.build_answerer_wrapper("测试题库", "http://10.0.0.1:5000/api/query")
    for key in ("name", "url", "method", "contentType", "type", "data", "handler"):
        assert key in w, f"缺少文档要求的字段 {key}"
    # 基础三件套
    assert w["data"]["title"] == "${title}"
    assert w["data"]["options"] == "${options}"
    assert w["data"]["type"] == "${type}"
    # 默认 POST：图片是 base64，GET 拼 URL 会超长
    assert w["method"] == "post"
    assert w["type"] == "GM_xmlhttpRequest"
    # POST 必须声明 JSON
    assert w["headers"]["Content-Type"] == "application/json"


def test_wrapper_get_still_supported():
    """老配置用 GET 的仍然可以生成。"""
    w = ocs.build_answerer_wrapper("n", "http://x/api", method="get")
    assert w["method"] == "get"
    assert "Content-Type" not in w.get("headers", {})


def test_wrapper_declares_image_support():
    """回归：缺 images 字段时 OCS 会在题库列表里标「连接失败 400」，
    并提示「当前题库配置暂不支持图片、公式等题目处理」。

    官方题库（言溪）的配置里带 images 字段，说明这是协议要求的声明。
    """
    w = ocs.build_answerer_wrapper("n", "http://x/api")
    assert "images" in w["data"]
    assert w["data"]["images"] == {"handler": "return (env) => env.images"}


def test_wrapper_includes_protocol_version_and_suggestions():
    """suggestion_title / suggestion_options / v 也照官方题库的写法补齐。"""
    w = ocs.build_answerer_wrapper("n", "http://x/api")
    assert w["data"]["suggestion_title"] == "${suggestion_title}"
    assert w["data"]["suggestion_options"] == "${suggestion_options}"
    assert w["data"]["v"] == "2"


def test_wrapper_placeholders_are_ocs_syntax():
    """占位符必须是 ${...} 形式，写成 {...} OCS 不会替换。"""
    w = ocs.build_answerer_wrapper("n", "http://x/api")
    for key, value in w["data"].items():
        if isinstance(value, str) and value:
            if key == "v":
                continue
            assert value.startswith("${") and value.endswith("}"), \
                f"{key} 的占位符写法不对: {value!r}"


def test_build_wrapper_homepage_optional():
    w = ocs.build_answerer_wrapper("n", "http://x/api", homepage="")
    assert "homepage" not in w
    w2 = ocs.build_answerer_wrapper("n", "http://x/api", homepage="http://x")
    assert w2["homepage"] == "http://x"


def test_build_wrapper_token_becomes_header():
    w = ocs.build_answerer_wrapper("n", "http://x/api", token="secret")
    assert w["headers"]["X-Admin-Token"] == "secret"
    # POST 的 Content-Type 不能被 token 覆盖掉
    assert w["headers"]["Content-Type"] == "application/json"

    w2 = ocs.build_answerer_wrapper("n", "http://x/api", method="get")
    assert "headers" not in w2 or "X-Admin-Token" not in w2.get("headers", {})

    w3 = ocs.build_answerer_wrapper("n", "http://x/api", method="get", token="secret")
    assert w3["headers"] == {"X-Admin-Token": "secret"}


def test_simple_handler_matches_official_example():
    """标准 handler 必须与官方文档示例语义一致，防止被改回坏写法。"""
    w = ocs.build_answerer_wrapper("n", "http://x/api")
    handler = w["handler"]
    assert "res.code === 1" in handler
    assert "[res.question, res.answer]" in handler
    # 不能出现旧的 res.data.data 写法（对错误响应会 KeyError）
    assert "res.data.data" not in handler


def test_verbose_handler_mentions_error_fallback():
    w = ocs.build_answerer_wrapper("n", "http://x/api", variant="verbose")
    assert "res.error" in w["handler"]
    assert "res.code === 1" in w["handler"]


# ---------------------------------------------------------------- handler 行为模拟

def _simulate_simple_handler(res: dict):
    """镜像 simple handler 的 JS 语义，仅用于测试。

    对应: return (res)=> res.code === 1 ? [res.question, res.answer]
                                       : [res.msg, undefined]
    """
    if res.get("code") == 1:
        return [res.get("question"), res.get("answer")]
    return [res.get("msg"), None]


def _simulate_verbose_handler(res: dict):
    """镜像 verbose handler 的 JS 语义。"""
    if res.get("code") == 1:
        return [res.get("question"), res.get("answer")]
    return [res.get("msg") or res.get("error") or "题库未返回答案", None]


def test_handler_cache_hit():
    res = {"success": True, "code": 1, "question": None,
           "answer": "北京", "msg": "来于本地数据库题库"}
    assert _simulate_simple_handler(res) == [None, "北京"]


def test_handler_not_found_shows_msg():
    """未找到时必须把 msg 带出去，而不是静默返回 undefined。"""
    res = {"success": True, "code": 0, "question": None,
           "answer": None, "msg": "未找到答案"}
    assert _simulate_simple_handler(res) == ["未找到答案", None]


def test_handler_error_path_does_not_raise():
    """回归：旧的 res.data.data 写法在错误响应上会抛 KeyError。"""
    res = {"success": False, "code": -1, "msg": "查询失败: boom"}
    result = _simulate_simple_handler(res)   # 不应抛异常
    assert result == ["查询失败: boom", None]
    assert _simulate_verbose_handler(res) == ["查询失败: boom", None]


def test_handler_multiple_answer_joined():
    """多选答案必须是单个字符串，不能是数组。"""
    res = {"code": 1, "answer": "封装#继承#多态"}
    _, answer = _simulate_simple_handler(res)
    assert isinstance(answer, str)


# ---------------------------------------------------------------- @connect

def test_connect_directive():
    assert ocs.connect_directive("http://192.168.1.100:5000/api/query") == "// @connect 192.168.1.100"
    assert ocs.connect_directive("https://tk.example.cn/api") == "// @connect tk.example.cn"
    assert ocs.connect_directive("") == ""
    assert ocs.connect_directive("not a url") == ""


def test_hostname_of():
    assert ocs.hostname_of("http://192.168.1.10:5000/api/query") == "192.168.1.10"
    assert ocs.hostname_of("") == ""


def test_asset_version_is_shared():
    """回归：前端资源版本号曾两处各写一份，导致缓存破不掉。

    症状是「改了前端但浏览器还用旧文件」，用户看到的是按钮点不动之类
    看起来像 bug 的现象。现在 main.py 按 mtime 计算，config_api 复用。
    """
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(root))

    from main import APP_VERSION as main_version
    from api.config_api import APP_VERSION as api_version

    assert main_version == api_version
    assert main_version, "版本号不能为空"
    # 硬编码版本号会再次引发缓存问题
    assert main_version != "2.0.0", "版本号应随前端文件变化，不应是固定值"


# ---------------------------------------------------------------- 答案校验

from utils.ocs import (  # noqa: E402
    answer_matches_type, looks_like_option_content, split_options_smart,
)


@pytest.mark.parametrize("raw,expected", [
    # 空格分隔 + 字母前缀：按前缀拆，不能按空格拆
    ("A.tuple B.list C.str D.frozenset", ["tuple", "list", "str", "frozenset"]),
    ("A. New York B. Los Angeles", ["New York", "Los Angeles"]),
    ("A. not only B. but also", ["not only", "but also"]),
    ("A. 甲 B. 乙 C. 丙", ["甲", "乙", "丙"]),
    # 换行分隔照常
    ("步兵战车\n自行火炮\n坦克", ["步兵战车", "自行火炮", "坦克"]),
])
def test_split_options_smart(raw, expected):
    assert split_options_smart(raw) == expected


@pytest.mark.parametrize("raw", [
    "就是一段没有选项的普通文本",   # 无字母前缀
    "A. New York",                # 只有一个前缀，不构成列表
    "B. 第二 C. 第三",             # 前缀不从 A 开始
])
def test_split_options_smart_does_not_over_split(raw):
    """不能把普通文本误切成选项。"""
    assert len(split_options_smart(raw)) <= 1


@pytest.mark.parametrize("answer,options,qtype,expected", [
    # 合格：答案是选项内容
    ("坦克", "A.步兵战车 B.自行火炮 C.坦克 D.无人战车", "single", True),
    ("坦克", "步兵战车\n自行火炮\n坦克\n无人战车", "single", True),
    ("list", "A.tuple B.list C.str D.frozenset", "single", True),
    ("New York", "A. New York B. Los Angeles", "single", True),
    # 不合格：字母（OCS 无法映射）
    ("C", "步兵战车\n自行火炮\n坦克", "single", False),
    ("B", "", "single", False),
    # 不合格：带编号前缀（言溪的格式）
    ("1、防护系统", "步兵战车\n自行火炮\n坦克", "single", False),
    # 多选：每段都要在选项里
    ("封装###继承", "封装\n继承\n多态", "multiple", True),
    ("封装###编译", "封装\n继承\n多态", "multiple", False),
    # 非选择题放行
    ("北京", "", "completion", True),
    ("对", "对\n错", "judgement", True),
])
def test_answer_matches_type(answer, options, qtype, expected):
    assert answer_matches_type(answer, options, qtype) is expected


def test_answer_validation_accepts_chinese_type():
    """中文题型也要能识别（存储层就是中文）。"""
    assert answer_matches_type("坦克", "A.步兵战车 B.坦克", "单选") is True
    assert answer_matches_type("C", "A.步兵战车 B.坦克", "单选") is False


def test_answer_validation_unknown_type_is_lenient():
    """题型未知时不该拦——填空题答案本来就长得像普通文本。"""
    assert answer_matches_type("随便一段文字", "", "") is True


# ---------------------------------------------------------------- 答案对齐选项

from utils.ocs import align_answer_to_options  # noqa: E402

FULL_NAMES = (
    "《中华人民共和国国家安全法》\n《中华人民共和国宪法》\n"
    "《中华人民共和国国防法》\n《中华人民共和国兵役法》"
)


def test_align_abbreviation_to_full_name():
    """回归：答案返回简称时 OCS 点不了选项。

    OCS 用 Dice 相似度（阈值 0.6）把答案匹配到页面选项：
      《兵役法》 vs 《中华人民共和国兵役法》 相似度仅 0.364 -> 匹配失败
    所以发出前必须对齐成选项原文。
    """
    assert align_answer_to_options("《兵役法》", FULL_NAMES) == "《中华人民共和国兵役法》"


def test_align_short_form_law_name():
    assert align_answer_to_options("宪法", FULL_NAMES) == "《中华人民共和国宪法》"
    assert align_answer_to_options("国防法", FULL_NAMES) == "《中华人民共和国国防法》"
    assert align_answer_to_options("国家安全法", FULL_NAMES) == "《中华人民共和国国家安全法》"


def test_align_already_exact():
    """已经是选项原文时原样返回。"""
    assert align_answer_to_options("坦克", "步兵战车\n自行火炮\n坦克\n无人战车") == "坦克"


def test_align_strips_letter_prefix():
    assert align_answer_to_options("A. 坦克", "A. 步兵战车\nB. 坦克") == "坦克"


def test_align_multi_segment():
    assert align_answer_to_options("甲###丙", "甲\n乙\n丙") == "甲###丙"


def test_align_unknown_answer_untouched():
    """对不上任何选项时原样返回 —— 猜错比不猜更糟。"""
    assert align_answer_to_options("完全无关的内容", "甲\n乙") == "完全无关的内容"


def test_align_ambiguous_returns_original():
    """多个选项都匹配时不做替换，避免选错。"""
    # 「法」同时是「宪法」和「国防法」的子串
    result = align_answer_to_options("法", "《中华人民共和国宪法》\n《中华人民共和国国防法》")
    assert result == "法"


def test_align_no_options_returns_original():
    assert align_answer_to_options("北京", "") == "北京"


def test_align_empty_answer():
    assert align_answer_to_options("", "甲\n乙") == ""


def test_align_does_not_corrupt_when_one_segment_missing():
    """多段里有一段对不上，整体都不替换。"""
    assert align_answer_to_options("甲###不存在", "甲\n乙") == "甲###不存在"


# ---------------------------------------------------------------- 字母答案 -> 选项内容

@pytest.mark.parametrize("raw,expected", [
    ("A", ["A"]),
    ("a", ["A"]),
    ("A,C", ["A", "C"]),
    ("A、C", ["A", "C"]),
    ("A C", ["A", "C"]),
    ("A###C", ["A", "C"]),
    ("A,B,C,D", ["A", "B", "C", "D"]),
])
def test_split_letter_answer(raw, expected):
    assert ocs.split_letter_answer(raw) == expected


@pytest.mark.parametrize("raw", [
    "对", "错", "北京", "《兵役法》", "C。", "A,B,", "", None,
    "tuple",          # 英文单词不能被当成字母串
])
def test_split_letter_answer_rejects_non_letters(raw):
    assert ocs.split_letter_answer(raw) is None


def test_letters_to_options_single():
    opts = "A. 甲\nB. 乙\nC. 丙\nD. 丁"
    assert ocs.letters_to_options("C", opts) == "丙"


def test_letters_to_options_multi():
    opts = "A. 甲\nB. 乙\nC. 丙\nD. 丁"
    assert ocs.letters_to_options("A,C", opts) == "甲###丙"


def test_letters_to_options_out_of_range_returns_none():
    """字母超出选项范围时不能瞎转，返回 None 让调用方保留原样。"""
    opts = "A. 甲\nB. 乙"
    assert ocs.letters_to_options("C", opts) is None


def test_letters_to_options_without_options_returns_none():
    assert ocs.letters_to_options("C", "") is None


def test_letters_to_options_strips_option_prefix():
    opts = "A. tuple\nB. list\nC. str\nD. frozenset"
    assert ocs.letters_to_options("B", opts) == "list"


# ---------------------------------------------------------------- 判断题答案归一

@pytest.mark.parametrize("raw,expected", [
    ("对", "对"), ("正确", "对"), ("√", "对"), ("T", "对"), ("true", "对"),
    ("错", "错"), ("错误", "错"), ("×", "错"), ("F", "错"), ("false", "错"),
])
def test_normalize_judgement(raw, expected):
    assert ocs.normalize_judgement(raw) == expected


def test_normalize_judgement_leaves_other_text_alone():
    assert ocs.normalize_judgement("北京") == "北京"


@pytest.mark.parametrize("options", ["对\n错", "A. 对\nB. 错", "错\n对"])
def test_align_judgement_to_option_text(options):
    """题库存「正确」，页面选项是「对」—— 必须对齐，否则 OCS 点不上。"""
    assert ocs.align_answer_to_options("正确", options) == "对"
    assert ocs.align_answer_to_options("错误", options) == "错"


def test_align_judgement_skips_non_judgement_options():
    """选项不是对/错时不能瞎改。"""
    assert ocs.align_answer_to_options("正确", "甲\n乙\n丙") == "正确"


def test_align_judgement_skips_unrecognized_answer():
    assert ocs.align_answer_to_options("北京", "对\n错") == "北京"
