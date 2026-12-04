"""题干归一化 —— 让跨平台的同一道题能匹配上。

同一道题在不同平台上的写法差别很大：

    【单选题】1+2 = ?
    1+2=?
    1＋2＝？
    1. 1+2 = ?
    1+2 = ?（  ）

精确匹配会把它们当成四道不同的题。归一化后都变成 `1+2=?`，
查询时用归一化后的文本做键，命中率会显著提高。

归一化是**单向的**（原始题干保留用于展示），只在查询与去重时使用。
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

# 题干开头的题号/题型前缀。OCS 官方文档的示例就是 "【单选题】1+2 = ?"
_PREFIX_PATTERNS: tuple[str, ...] = (
    # 【单选题】【多选】… 全角/半角括号都能套
    r"^[【\[（(]\s*(?:单选|多选|判断|填空|不定项|简答|论述|案例|计算|名词解释)"
    r"[题]?\s*[】\]）)]\s*",
    # "第1题" / "第 12 题" —— 题号后可能没有标点，直接接题干
    r"^第\s*\d{1,4}\s*题\s*[.、．)）:：]?\s*",
    # "1." "12、" "(3)"
    r"^\d{1,4}\s*[.、．)）:：]\s*",
    r"^\(\s*\d{1,4}\s*\)\s*",
    r"^[【\[]\s*\d{1,4}\s*[】\]]\s*",
)

# 题干末尾的括号占位（选择题的作答区）
_TRAILING_PATTERNS: tuple[str, ...] = (
    r"[（(]\s*[）)]\s*$",
    r"[（(]\s*[A-Da-d,，\s]{0,12}[）)]\s*$",
    r"[_＿]{2,}\s*$",
)

# 题干末尾的章节标注：题库文件常带「（第一章 中国国防）」，答题页面从不显示。
# 不剥掉的话，同一道题在库里和页面上是两个不同的归一化键，永远匹配不上。
# 只在末尾生效，题干中间的「第一章」是正文，不能动。
_CHAPTER_TAG = re.compile(
    r"\s*[（(]\s*第\s*[一二三四五六七八九十百零〇\d]{1,4}\s*章"
    r"[^）)]{0,40}[）)]\s*$"
)

# 归一化后可以安全去掉的**结尾**标点。
# 只在题干末尾生效：`1+2=?` 里的 ? 是有意义的（表示这是个问句/求值），
# 但 `中国的首都是哪里？` 结尾的问号只是排版习惯，不该影响匹配。
_TRAILING_JUNK = re.compile(r"[?!;,.:]+$")

# 需要整体丢弃的标点（中英文标点差异不该影响匹配）
_PUNCT_DROP = re.compile(
    r"[\s　"            # 空白（含全角空格）
    r"·・"                   # 间隔号
    r"\"'“”‘’"        # 引号
    r"《》〈〉"              # 书名号
    r"…"                    # 省略号
    r"]+"
)

# 标点归一：不同写法统一成 ASCII 等价物
_PUNCT_MAP = {
    "（": "(", "）": ")", "【": "[", "】": "]",
    "，": ",", "。": ".", "：": ":", "；": ";",
    "？": "?", "！": "!", "－": "-", "—": "-",
    "～": "~", "＋": "+", "＝": "=", "／": "/",
    "＼": "\\", "＊": "*", "＃": "#", "％": "%",
    "＜": "<", "＞": ">", "＆": "&", "＠": "@",
    "｜": "|", "＄": "$", "＾": "^", "＿": "_",
}

_PUNCT_TRANS = str.maketrans(_PUNCT_MAP)

# 归一化后允许保留的字符（其余一律丢弃，避免标点残留造成差异）
# 注意：输入已先转小写，所以这里只需覆盖小写字母
_KEEP = re.compile(r"[0-9a-z一-鿿()\[\]{}<>+\-=*/\\|;:,.?!@#$%^&~_]")


def _fullwidth_to_halfwidth(text: str) -> str:
    """全角字母数字转半角（保留全角标点，后面单独映射）。"""
    chars = []
    for ch in text:
        code = ord(ch)
        if 0xFF01 <= code <= 0xFF5E:
            chars.append(chr(code - 0xFEE0))
        elif code == 0x3000:
            chars.append(" ")
        else:
            chars.append(ch)
    return "".join(chars)


def strip_question_prefix(text: str) -> str:
    """去掉题干开头的题号与题型前缀。"""
    result = text.strip()
    # 最多剥三轮，应对 "1.【单选题】..." 这种叠加
    for _ in range(3):
        before = result
        for pattern in _PREFIX_PATTERNS:
            result = re.sub(pattern, "", result).strip()
        if result == before:
            break
    return result


def strip_chapter_tag(text: str) -> str:
    """去掉题干末尾的「（第一章 中国国防）」这类章节标注。

    只剥末尾。题库文件里的章节标注是给编辑看的，答题页面上没有；
    留着会让归一化键多出一段，和页面题干对不上。
    """
    result = text.strip()
    # 叠两个的情况很少，但剥干净比漏剥安全
    for _ in range(3):
        before = result
        result = _CHAPTER_TAG.sub("", result).strip()
        if result == before:
            break
    return result


def strip_trailing_marker(text: str) -> str:
    """去掉题干末尾的作答区占位。"""
    result = text.strip()
    for _ in range(2):
        before = result
        for pattern in _TRAILING_PATTERNS:
            result = re.sub(pattern, "", result).strip()
        if result == before:
            break
    return result


def normalize_question(text: Any) -> str:
    """把题干归一化成可用于匹配的键。

    步骤：Unicode 归一 -> 去前缀 -> 去尾占位 -> 全角转半角
         -> 转小写 -> 去装饰性标点 -> 只保留字母数字汉字与结构符号

    注意结果**不保证可读**，只用于比较与建索引；
    展示一律用原始题干。
    """
    if text is None:
        return ""
    raw = str(text)
    if not raw.strip():
        return ""

    # Unicode 兼容分解：不同字体下的同一个汉字/符号归一
    text = unicodedata.normalize("NFKC", raw)

    text = strip_question_prefix(text)
    text = strip_chapter_tag(text)
    text = strip_trailing_marker(text)
    text = text.translate(_PUNCT_TRANS)
    text = _PUNCT_DROP.sub("", text)
    # 必须先转小写再过滤：_KEEP 只覆盖小写字母，
    # 否则 "HTTP" 这类大写会被整段丢掉
    text = text.lower()
    text = "".join(ch for ch in text if _KEEP.match(ch))
    # 去掉结尾装饰性标点，但保留 = _ （ ）这些承载语义的符号
    text = _TRAILING_JUNK.sub("", text)
    return text.strip()


def normalized_key(question: Any, question_type: Any = "") -> str:
    """查询键 = 归一化题干。

    刻意**不**把题型并入键：同一道题在不同平台可能被标成不同题型
    （有的站把「下列哪个正确」标单选，有的标多选），
    并入会让本可命中的记录查不到。
    """
    return normalize_question(question)


def similarity(a: str, b: str) -> float:
    """两个归一化题干之间的相似度（0~1），用字符级 Dice 系数。"""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if len(a) < 2 or len(b) < 2:
        return 0.0
    from collections import Counter

    a_pairs = Counter(a[i:i + 2] for i in range(len(a) - 1))
    b_pairs = Counter(b[i:i + 2] for i in range(len(b) - 1))
    if not a_pairs or not b_pairs:
        return 0.0
    overlap = sum((a_pairs & b_pairs).values())
    return 2.0 * overlap / (sum(a_pairs.values()) + sum(b_pairs.values()))
