"""题库适配器：把各家题库 API 的响应规整成统一的 {question, answer, ...}。

各家的差异集中在几个地方，适配器就是把这些差异关在一处：

  言溪题库（tk.enncy.cn）
    - 未收录时 **HTTP 仍是 200**，靠 `code: 0` 区分，且 answer 字段里塞的是
      一段带 HTML 链接的道歉文案，直接当答案存进去就废了
    - 多选题答案用 `#` 连接，但每个答案后面跟着换行：`"继承#\n封装#\n多态"`
    - 题干可能和问的不完全一样（题库里存的是原题，带 `( )` 之类的作答区）

新增题库时在这里加一个适配器即可，pull_bank.py 不用改。
"""

from __future__ import annotations

import re
from typing import Any

# 未收录时 answer 字段里出现的特征文案，命中即判为「没答上来」
_MISS_MARKERS = (
    "题库没有该题的答案",
    "搜不到答案",
    "非常抱歉",
    "每日持续更新",
    "未找到",
    "没有找到",
)

# 答案里的残留标记：换行、制表、多余分隔符、HTML 标签
_WHITESPACE = re.compile(r"[\s　]+")
_HTML_TAG = re.compile(r"<[^>]+>")
_REPEATED_SEP = re.compile(r"[#＃]\s*[#＃]+")


def clean_answer(text: Any, separator: str = "###") -> str:
    """清洗答案：去 HTML、去换行、规范分隔符。

    言溪的多选答案形如 ``"继承#\\n封装#\\n多态"``：
    按 ``#`` 拆开后每段都带换行，直接入库会变成 ``继承#\n封装#\n多态``，
    既不好看也可能影响 OCS 侧的比对。这里统一成 ``继承###封装###多态``。
    """
    if text is None:
        return ""
    value = str(text).strip()
    if not value:
        return ""

    # 去掉 HTML 标签（未收录时 answer 里带 <a href=...>）
    value = _HTML_TAG.sub("", value)
    # 换行/全角空格统一成占位，稍后按分隔符重排
    value = value.replace("\r\n", "\n").replace("\r", "\n")

    # 先用 # 或 ＃ 作为候选分隔符拆开（这是各家题库最常用的连接符）
    if "#" in value or "＃" in value:
        parts = re.split(r"[#＃]", value)
        parts = [_WHITESPACE.sub("", p) for p in parts]
        parts = [p for p in parts if p]
        if len(parts) > 1:
            return separator.join(parts)

    # 没有分隔符：只把内部换行去掉，避免把多行答案误拼
    value = _WHITESPACE.sub("", value)
    return value


def looks_like_miss(answer: Any) -> bool:
    """判断一段文本是不是「未收录」的提示文案。"""
    if not answer:
        return True
    text = str(answer)
    return any(marker in text for marker in _MISS_MARKERS)


def adapt_yanxi(body: Any) -> dict[str, Any] | None:
    """言溪题库（tk.enncy.cn）响应适配。

    响应形如::

        {"code":1,"data":{"question":"...","answer":"北京","times":92,"ai":false},
         "message":"请求成功"}

    未收录时 code=0，answer 是一段道歉文案。
    """
    if not isinstance(body, dict):
        return None

    # 靠 code 判断成败，不能只看 answer 是否存在
    if body.get("code") != 1:
        return None

    data = body.get("data")
    if not isinstance(data, dict):
        return None

    raw_answer = data.get("answer")
    if looks_like_miss(raw_answer):
        return None

    answer = clean_answer(raw_answer)
    if not answer:
        return None

    result: dict[str, Any] = {
        "answer": answer,
        # 题库返回的规范题干，比我们提问的写法更适合入库
        "matched_question": data.get("question") or "",
    }
    if data.get("times") is not None:
        result["times"] = data["times"]
    if data.get("ai") is not None:
        result["from_ai"] = bool(data["ai"])
    return result


def adapt_ocs(body: Any) -> dict[str, Any] | None:
    """本项目的 /api/query 响应适配（用于自测与回环验证）。"""
    if not isinstance(body, dict):
        return None
    if body.get("code") != 1:
        return None
    answer = body.get("answer")
    if not answer or looks_like_miss(answer):
        return None
    return {"answer": clean_answer(answer), "matched_question": body.get("question") or ""}


def adapt_generic(body: Any) -> dict[str, Any] | None:
    """通用兜底：按常见字段名找答案。"""
    if not isinstance(body, dict):
        return None

    # 有些接口用 success/status 标记成败
    for flag in ("success", "status", "ok"):
        if flag in body and not body[flag]:
            return None

    candidates: list[Any] = []
    for key in ("answer", "anwser", "data", "result", "content", "answerText"):
        if key in body:
            value = body[key]
            if isinstance(value, dict):
                for inner in ("answer", "data", "result", "content"):
                    if inner in value:
                        candidates.append(value[inner])
            else:
                candidates.append(value)

    for candidate in candidates:
        if isinstance(candidate, list) and candidate:
            candidate = "###".join(str(c) for c in candidate)
        if isinstance(candidate, str) and candidate.strip() and not looks_like_miss(candidate):
            return {"answer": clean_answer(candidate), "matched_question": ""}
    return None


# 适配器注册表：pull_bank.py 按 --adapter 选择
ADAPTERS = {
    "yanxi": adapt_yanxi,
    "ocs": adapt_ocs,
    "generic": adapt_generic,
}


def get(name: str):
    return ADAPTERS.get(name or "generic", adapt_generic)


def guess(url: str) -> str:
    """按 URL 猜适配器，省得每次都手填。"""
    lowered = (url or "").lower()
    if "enncy.cn" in lowered:
        return "yanxi"
    if "/api/query" in lowered:
        return "ocs"
    return "generic"
