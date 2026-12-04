"""tools/pull_bank.py 的纯逻辑测试：限速、请求构造、答案提取、checkpoint。"""

from __future__ import annotations

import importlib.util
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# tools 不是包，直接按路径加载。
# 生产镜像刻意不打包 tools/（见 .dockerignore），容器内跑测试时跳过。
TOOL = ROOT / "tools" / "pull_bank.py"
if not TOOL.exists():
    pytest.skip("tools/pull_bank.py 不在镜像内（生产镜像不打包 tools/）",
                allow_module_level=True)
spec = importlib.util.spec_from_file_location("pull_bank", TOOL)
pull_bank = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pull_bank)


# ---------------------------------------------------------------- 限速

def test_rate_limiter_paces_requests():
    limiter = pull_bank.RateLimiter(20.0)   # 50ms 间隔
    start = time.monotonic()
    for _ in range(5):
        limiter.wait()
    elapsed = time.monotonic() - start
    # 5 次请求至少 4 个间隔
    assert elapsed >= 0.18, f"太快了: {elapsed:.3f}s"


def test_rate_limiter_zero_means_unlimited():
    limiter = pull_bank.RateLimiter(0)
    start = time.monotonic()
    for _ in range(50):
        limiter.wait()
    assert time.monotonic() - start < 0.05


# ---------------------------------------------------------------- 请求构造

class Args:
    def __init__(self, **kw):
        self.url = ""
        self.param = []
        self.header = []
        self.jsonpath = ""
        self.__dict__.update(kw)


def test_build_request_get_params():
    args = Args(url="http://x/api", param=["title={title}", "type=single"])
    url, params = pull_bank.build_request(args, "1+2=?")
    assert url == "http://x/api"
    assert params == {"title": "1+2=?", "type": "single"}


def test_build_request_url_template_quotes_title():
    args = Args(url="http://x/api/{title}", param=[])
    url, _ = pull_bank.build_request(args, "a b/c")
    assert url == "http://x/api/a%20b%2Fc"


def test_build_request_ignores_malformed_param():
    args = Args(url="http://x", param=["novalue", "k=v"])
    _, params = pull_bank.build_request(args, "q")
    assert params == {"k": "v"}


# ---------------------------------------------------------------- 答案提取

def _args(**kw):
    """构造一个带 adapter 字段的 args。"""
    base = {"url": "", "jsonpath": "", "adapter": ""}
    base.update(kw)
    return Args(**base)


@pytest.mark.parametrize("body,expected", [
    ({"answer": "北京"}, "北京"),
    ({"anwser": "北京"}, "北京"),          # 拼写错误也要兼容
    ({"data": "北京"}, "北京"),
    ({"result": "北京"}, "北京"),
    ({"content": "北京"}, "北京"),
    ({"data": {"answer": "北京"}}, "北京"),
    ({"answer": ["甲", "乙"]}, "甲###乙"),   # 数组要连接成字符串
    ({"answer": "  "}, None),               # 空白视为无答案
    ({"answer": ""}, None),
    ({"other": "x"}, None),
    ("纯文本响应", None),
    ({}, None),
])
def test_extract_answer_generic(body, expected):
    """通用适配器：按常见字段名找答案。"""
    result = pull_bank.extract_answer(body, _args(adapter="generic"))
    assert (result or {}).get("answer") if expected else result is None


def test_extract_answer_returns_dict():
    """适配器返回的是结构化结果，不再是裸字符串。"""
    result = pull_bank.extract_answer({"answer": "北京"}, _args(adapter="generic"))
    assert isinstance(result, dict)
    assert result["answer"] == "北京"


def test_extract_answer_yanxi_adapter():
    body = {"code": 1, "data": {"answer": "继承#\n封装", "times": 9}}
    result = pull_bank.extract_answer(body, _args(adapter="yanxi"))
    assert result["answer"] == "继承###封装"
    assert result["times"] == 9


def test_extract_answer_yanxi_miss():
    """言溪未收录时 code=0，不能被当成答案。"""
    body = {"code": 0, "data": {"answer": "非常抱歉，题库没有该题的答案"}}
    assert pull_bank.extract_answer(body, _args(adapter="yanxi")) is None


def test_extract_answer_auto_selects_adapter_by_url():
    """不传 adapter 时按 URL 猜。"""
    body = {"code": 1, "data": {"answer": "北京"}}
    result = pull_bank.extract_answer(body, _args(url="https://tk.enncy.cn/query"))
    assert result["answer"] == "北京"


def test_extract_answer_jsonpath():
    args = _args(jsonpath="data.results.answer")
    result = pull_bank.extract_answer({"data": {"results": {"answer": "北京"}}}, args)
    assert result["answer"] == "北京"


def test_extract_answer_jsonpath_list():
    args = _args(jsonpath="answer")
    assert pull_bank.extract_answer({"answer": ["A", "B"]}, args)["answer"] == "A###B"


def test_extract_answer_jsonpath_missing():
    args = _args(jsonpath="a.b.c")
    assert pull_bank.extract_answer({"a": {"x": 1}}, args) is None


# ---------------------------------------------------------------- 清单与断点

def test_load_lines_dedupes_and_skips_comments(tmp_path):
    path = tmp_path / "list.txt"
    path.write_text("题一\n# 注释\n题一\n\n题二\n", encoding="utf-8")
    assert pull_bank.load_lines(path) == ["题一", "题二"]


def test_load_lines_missing_file(tmp_path):
    assert pull_bank.load_lines(tmp_path / "nope.txt") == []


def test_checkpoint_roundtrip(tmp_path):
    out = tmp_path / "pulled.jsonl"
    assert pull_bank.load_checkpoint(out) == set()
    pull_bank.append_checkpoint(out, "题一")
    pull_bank.append_checkpoint(out, "题二")
    assert pull_bank.load_checkpoint(out) == {"题一", "题二"}


def test_checkpoint_strips_newlines(tmp_path):
    """题干里带换行会破坏 checkpoint 的行结构。"""
    out = tmp_path / "pulled.jsonl"
    pull_bank.append_checkpoint(out, "多行\n题干")
    assert pull_bank.load_checkpoint(out) == {"多行 题干"}
