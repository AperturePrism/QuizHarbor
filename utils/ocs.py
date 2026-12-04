"""OCS 词汇层。

OCS（https://docs.ocsjs.com/docs/other/api）通过题库配置 AnswererWrapper 拉题，
请求参数是 title / options / type，其中：

  type    : single | multiple | judgement | completion
  options : 单个字符串，选项之间用换行符 \\n 分隔
  答案    : 多选题必须返回**一个用分隔符连接的字符串**，不能返回数组

本项目的存储层沿用中文题型与 ``###`` 分隔符（历史数据如此，不做迁移），
所有 OCS 相关的词汇转换都收敛在这里，接口层调用本模块做双向翻译。

纯函数，无外部依赖，便于单测。
"""

from __future__ import annotations

import re
from typing import Any, Iterable

# OCS 官方题型取值
OCS_TYPES = ("single", "multiple", "judgement", "completion")

# 中文题型（本项目存储格式）-> OCS 词汇
ZH_TO_OCS: dict[str, str] = {
    "单选": "single",
    "单项选择": "single",
    "单项选择题": "single",
    "单选题": "single",
    "多选": "multiple",
    "多项选择": "multiple",
    "多项选择题": "multiple",
    "多选题": "multiple",
    "判断": "judgement",
    "判断题": "judgement",
    "填空": "completion",
    "填空题": "completion",
}

# OCS 词汇 -> 中文题型（存储格式）
OCS_TO_ZH: dict[str, str] = {
    "single": "单选",
    "multiple": "多选",
    "judgement": "判断",
    "completion": "填空",
}

# 题目里常见的题型前缀，用于从题干推断题型
_TITLE_TYPE_HINTS: tuple[tuple[str, str], ...] = (
    ("【单选", "single"), ("【多选", "multiple"),
    ("【判断", "judgement"), ("【填空", "completion"),
    ("[单选", "single"), ("[多选", "multiple"),
    ("[判断", "judgement"), ("[填空", "completion"),
    ("（单选", "single"), ("（多选", "multiple"),
    ("(单选", "single"), ("(多选", "multiple"),
)

# 选项分隔符候选，按优先级
_OPTION_SEPARATORS = ("\n", "\r\n", "\r", "|", "；", ";", "　")

# 题干里的空位标记（填空/多空题的判定依据）
# 两个及以上的下划线是中文题库最常见的写法，全角下划线同理
_BLANK_PATTERNS = (
    r"_{2,}",           # __ 或 ___
    r"＿{2,}",          # 全角下划线
    r"（\s*）",          # 全角空括号
    r"\(\s*\)",         # 半角空括号
    r"\[[^\]]{0,4}\]",  # [ ] 占位
    r"【\s*】",
)


def _has_blank_marker(text: str) -> bool:
    """判断题干是否含填空空位标记。"""
    return any(re.search(pattern, text) for pattern in _BLANK_PATTERNS)

# 多选答案在存储层的连接符
INTERNAL_SEPARATOR = "###"

# 送到 OCS 的默认连接符（官方文档示例用 #）
DEFAULT_WIRE_SEPARATOR = "#"


def _text(value: Any) -> str:
    """把任意值规整成去首尾空白的字符串。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def to_ocs(value: Any) -> str:
    """转成 OCS 题型词汇。无法识别时返回空字符串。"""
    text = _text(value)
    if not text:
        return ""
    lowered = text.lower()
    if lowered in OCS_TYPES:
        return lowered
    if text in ZH_TO_OCS:
        return ZH_TO_OCS[text]
    # 兜底：英文近义词
    if lowered in ("judge", "truefalse", "true/false", "tf"):
        return "judgement"
    if lowered in ("fill", "blank", "fillblank", "fill_blank"):
        return "completion"
    if lowered in ("multi", "multichoice", "multi-choice"):
        return "multiple"
    if lowered in ("choice", "radio"):
        return "single"
    return ""


def to_zh(value: Any) -> str:
    """转成本项目存储用的中文题型。无法识别时返回空字符串。

    已经是中文的取值原样返回（存储层不做迁移）。
    """
    text = _text(value)
    if not text:
        return ""
    if text in ZH_TO_OCS:
        return text
    ocs = to_ocs(text)
    return OCS_TO_ZH.get(ocs, "")


def guess_type(title: str = "", options: str = "", declared: Any = "") -> str:
    """推断题型，返回 OCS 词汇。

    优先级：显式声明的 type > 题干里的题型前缀 > 选项特征。
    """
    explicit = to_ocs(declared)
    if explicit:
        return explicit

    text = _text(title)
    for prefix, ocs_type in _TITLE_TYPE_HINTS:
        if prefix in text:
            return ocs_type

    opts = split_options(options)
    # 选项正好是「对/错」两项 -> 判断题
    if len(opts) == 2:
        joined = "".join(opts).replace(".", "").replace("、", "").replace(" ", "")
        if joined in ("对错", "正确错误", "TF", "truefalse"):
            return "judgement"
    if len(opts) > 1:
        return ""  # 有选项但不明确，交给模型判断
    if not opts and title:
        # 无选项且题干含空位标记 -> 填空
        if _has_blank_marker(text):
            return "completion"
    return ""


def split_options(options: Any) -> list[str]:
    """把 OCS 传来的选项字符串拆成列表。

    OCS 用 ``\\n`` 分隔；同时兼容竖线、分号等常见写法。
    空行会被丢弃。
    """
    text = _text(options)
    if not text:
        return []
    for separator in _OPTION_SEPARATORS:
        if separator in text:
            parts = [p.strip() for p in text.split(separator)]
            return [p for p in parts if p]
    return [text]


def join_options(items: Iterable[Any]) -> str:
    """把选项列表统一按换行符拼接（OCS 期望的格式）。"""
    parts = [_text(item) for item in items]
    return "\n".join(p for p in parts if p)


def to_wire_answer(internal: Any, separator: str = DEFAULT_WIRE_SEPARATOR) -> str:
    """存储层答案 -> 送给 OCS 的答案。

    把内部的 ``###`` 换成配置的分隔符。单个答案原样返回。
    """
    text = _text(internal)
    if not text:
        return ""
    sep = separator if separator else DEFAULT_WIRE_SEPARATOR
    if INTERNAL_SEPARATOR not in text:
        return text
    parts = [p.strip() for p in text.split(INTERNAL_SEPARATOR)]
    return sep.join(p for p in parts if p)


# ---------------------------------------------------------------- 字母答案 -> 选项内容

# 「A」「A,C」「A、C」「ABCD」「A###C」这类纯字母答案
_LETTER_ANSWER = re.compile(
    r"^[A-Za-z](?:\s*(?:[,，、;；#/|\s]|###)\s*[A-Za-z])*$"
)


def split_letter_answer(answer: Any) -> list[str] | None:
    """把纯字母答案拆成字母列表；不是纯字母答案时返回 None。

    认这些写法：``A`` / ``A,C`` / ``A、C`` / ``ABCD`` / ``A###C`` / ``a b``。
    含任何非字母内容（汉字、单词）都返回 None —— 那已经是选项内容了。
    """
    text = _text(answer)
    if not text or not _LETTER_ANSWER.match(text):
        return None
    letters = [ch.upper() for ch in text if ch.isalpha()]
    if not letters or len(letters) > 8:
        return None
    return letters


def letters_to_options(answer: Any, options: Any) -> str | None:
    """把字母答案换成对应选项的内容，多段用 ``###`` 连接。

    题库普遍只存字母（``C`` / ``A,C``），而 OCS 要求答案必须是**选项内容**，
    返回字母会提示「给出的答案和选项不匹配」。导入时转一次，比每次查询
    都绕一圈更省事。

    任何一个字母超出选项范围、或选项无法拆分时返回 None —— 转不了就
    保持原样，由调用方决定怎么处理（宁可不写，也不写错）。
    """
    letters = split_letter_answer(answer)
    if not letters:
        return None
    opts = split_options_smart(options)
    if len(opts) < 2:
        return None
    contents: list[str] = []
    for letter in letters:
        index = ord(letter) - ord("A")
        if index < 0 or index >= len(opts):
            return None
        content = _strip_option_prefix(opts[index])
        if not content:
            return None
        contents.append(content)
    # 去重但保序（"A,A" 这种手误）
    seen: set[str] = set()
    unique = [c for c in contents if not (c in seen or seen.add(c))]
    return INTERNAL_SEPARATOR.join(unique)


def to_internal_answer(answer: Any,
                       separator: Any = DEFAULT_WIRE_SEPARATOR) -> str:
    """模型返回的答案 -> 存储层格式。

    数组用 ``###`` 连接；如果模型用了别的分隔符（比如 ``#``），
    只在「看起来是多答案」时才转换，避免误伤含 ``#`` 的单个答案。
    """
    if answer is None:
        return ""
    if isinstance(answer, (list, tuple)):
        parts = [_text(a) for a in answer]
        return INTERNAL_SEPARATOR.join(p for p in parts if p)
    if isinstance(answer, (int, float)):
        return _text(answer)

    text = _text(answer)
    if not text:
        return ""
    if INTERNAL_SEPARATOR in text:
        return text

    sep = _text(separator)
    if sep and sep != INTERNAL_SEPARATOR and sep in text:
        parts = [p.strip() for p in text.split(sep) if p.strip()]
        # 只有两段以上才认为是多答案
        if len(parts) > 1:
            return INTERNAL_SEPARATOR.join(parts)
    return text


def build_answerer_wrapper(
    name: str,
    url: str,
    *,
    homepage: str = "",
    token: str = "",
    method: str = "post",
    transport: str = "GM_xmlhttpRequest",
    variant: str = "simple",
) -> dict[str, Any]:
    """构造 OCS 的 AnswererWrapper 配置对象。

    variant:
      - ``simple``  : 官方文档的标准写法，推荐默认
      - ``verbose`` : 带上错误信息回显，方便排障

    默认用 **POST**：OCS 会把图片以 base64 塞进 ``images`` 字段，
    GET 拼到 URL 上会超出长度限制（言溪等官方题库也都是 POST）。
    """
    if variant == "verbose":
        handler = (
            "return (res) => {"
            " if (res.code === 1) return [res.question, res.answer];"
            " return [res.msg || res.error || '题库未返回答案', undefined];"
            " }"
        )
    else:
        # 注意：本服务的响应顶层带 code / answer / msg 扁平字段，
        # 所以官方文档这条标准 handler 可以原样工作。
        handler = (
            "return (res) => res.code === 1"
            " ? [res.question, res.answer]"
            " : [res.msg, undefined]"
        )

    wrapper: dict[str, Any] = {
        "name": name,
        "url": url,
        "method": method,
        "contentType": "json",
        "type": transport,
        "data": {
            "title": "${title}",
            "options": "${options}",
            "type": "${type}",
            # 下面三个是 OCS 新版协议要求的字段。
            # 缺 images 时 OCS 会在题库列表里显示
            # 「当前题库配置暂不支持图片、公式等题目处理」并标记该题库不可用
            # （连接失败 400），所以必须带上。
            "images": {"handler": "return (env) => env.images"},
            "suggestion_title": "${suggestion_title}",
            "suggestion_options": "${suggestion_options}",
            # 协议版本号，言溪等官方题库用的都是 "2"
            "v": "2",
        },
        "handler": handler,
    }
    # POST 必须声明 JSON，否则服务端解析不了请求体
    if method.lower() == "post":
        wrapper["headers"] = {"Content-Type": "application/json"}
    if homepage:
        wrapper["homepage"] = homepage
    if token:
        wrapper.setdefault("headers", {})["X-Admin-Token"] = token
    return wrapper


def connect_directive(url: str) -> str:
    """从 URL 生成油猴的 @connect 元信息。

    官方文档【重要】提示：题库配置里的域名必须加进脚本的 @connect，
    否则请求会被拦。
    """
    from urllib.parse import urlparse

    host = urlparse(url).hostname or ""
    if not host:
        return ""
    return f"// @connect {host}"


def hostname_of(url: str) -> str:
    from urllib.parse import urlparse

    return urlparse(url).hostname or ""


# ---------------------------------------------------------------- 答案校验

# 选项字母
_LETTER_ONLY = re.compile(r"^[A-Za-z]$")
# 答案开头的编号前缀：'1、xxx' '1.xxx' '2) xxx' —— 言溪等题库的格式，
# 对选择题来说是脏数据（用户要的是选项内容，不是编号）
_NUMBERED_PREFIX = re.compile(r"^\s*[（(]?\d{1,2}\s*[、.．)）]\s*")


# 归一化时丢弃的装饰字符（标点、书名号、空白）
_MATCH_DROP = re.compile(r"[\s　《》〈〉「」『』\"'“”‘’、，,。.；;：:!！?？()（）\[\]【】{}<>《》]+")


def _for_match(text: Any) -> str:
    """归一化用于比对：去标点/书名号/空白，转小写。

    题库之间标点和书名号经常不一致（``宪法`` vs ``《中华人民共和国宪法》``），
    逐字比对会误判成「答案不匹配」。
    """
    return _MATCH_DROP.sub("", _text(text)).lower()


# 判断题答案的等价写法。题库里存「正确/错误」，页面选项却是「对/错」，
# 逐字比对（以及 OCS 的 Dice 相似度）都会判成不匹配，答案点不上去。
JUDGEMENT_SYNONYMS: dict[str, tuple[str, ...]] = {
    "对": ("对", "正确", "是", "√", "✓", "T", "true", "对（正确）"),
    "错": ("错", "错误", "否", "×", "✗", "F", "false", "错（错误）"),
}


def normalize_judgement(answer: Any) -> str:
    """把判断题答案归一到「对」或「错」。无法识别时原样返回。"""
    text = _for_match(answer)
    if not text:
        return _text(answer)
    for canonical, variants in JUDGEMENT_SYNONYMS.items():
        if text in {_for_match(v) for v in variants}:
            return canonical
    return _text(answer)


def _judgement_options(options: Any) -> tuple[str, str] | None:
    """选项正好是「对/错」两项时，返回 (对选项原文, 错选项原文)。

    不满足条件（不是两项、或两项不是对/错）时返回 None。
    """
    opts = split_options_smart(options)
    if len(opts) != 2:
        return None
    plain = [_strip_option_prefix(o) for o in opts]
    if {normalize_judgement(p) for p in plain} != {"对", "错"}:
        return None
    yes = next(p for p in plain if normalize_judgement(p) == "对")
    no = next(p for p in plain if normalize_judgement(p) == "错")
    return yes, no


def align_judgement(answer: Any, options: Any) -> str:
    """判断题答案对齐成页面选项的原文（「正确」->「对」）。

    只在选项确实是对/错两项、且答案能被识别成对/错时才替换；
    其余情况原样返回，避免误伤普通选择题。
    """
    text = _text(answer)
    if not text:
        return text
    pair = _judgement_options(options)
    if pair is None:
        return text
    canonical = normalize_judgement(text)
    if canonical == "对":
        return pair[0]
    if canonical == "错":
        return pair[1]
    return text


def _segments(text: Any) -> list[str]:
    """把答案拆成多段（多选/多空用 ### # 换行分隔）。"""
    parts = re.split(r"###|[#\n]", _text(text))
    return [_for_match(p) for p in parts if _for_match(p)]


def _strip_option_prefix(option: str) -> str:
    """去掉选项的『A.』『A、』『A)』前缀。"""
    return re.sub(r"^\s*[A-Za-z]\s*[、.．)）:：]\s*", "", _text(option))


def looks_like_option_content(answer: Any, options: Any) -> bool:
    """判断答案是否是「选项内容」。

    选择题（单选/多选）在 OCS 里必须返回**选项内容**，返回字母或不带选项的
    编号文本都会导致 OCS 提示「给出的答案和选项不匹配」。

    比对分三档，命中任一即视为合格：
      1. 精确匹配（去除选项的 A. 前缀后）
      2. 归一化后整串互相包含（容忍标点/书名号/前后缀差异）
      3. 多段匹配（多选/多空，每段都能在选项里找到）
    """
    text = _text(answer)
    if not text:
        return False
    # 单个字母：OCS 里选项没有『A.』前缀时无法映射，视为不合格
    if _LETTER_ONLY.match(text):
        return False
    if _NUMBERED_PREFIX.match(text):
        return False

    opts = split_options_smart(options)
    if len(opts) <= 1:
        # 没有选项信息时无法判断，放行（由调用方决定）
        return True

    # 档 1：精确匹配
    stripped = [_strip_option_prefix(o) for o in opts]
    if text in opts or text in stripped:
        return True

    # 档 2：归一化后互相包含
    target = _for_match(text)
    if target:
        for option in stripped:
            normalized = _for_match(option)
            if normalized and (normalized == target
                               or normalized.startswith(target)
                               or target in normalized):
                return True

    # 档 3：多段匹配
    segments = _segments(text)
    if len(segments) > 1:
        normalized_opts = [_for_match(o) for o in stripped]
        return all(
            any(seg == opt or seg in opt or opt in seg for opt in normalized_opts)
            for seg in segments
        )

    return False


def answer_matches_type(answer: Any, options: Any, question_type: Any) -> bool:
    """答案格式是否与题型匹配。

    只对**有选项的选择题**做严格校验；填空/判断以及无选项的情况放行，
    避免误伤（填空题答案本来就长得像普通文本）。
    """
    ocs_type = to_ocs(question_type)
    if ocs_type not in ("single", "multiple"):
        return True
    opts = split_options_smart(options)
    if len(opts) <= 1:
        # 没有可识别的选项列表 —— 无法校验，但纯字母答案仍然不合格
        return not _LETTER_ONLY.match(_text(answer))
    return looks_like_option_content(answer, options)


# 用字母前缀切分选项：A.xxx B.xxx C.xxx
# 注意不能用空格拆 —— 「A. New York B. Los Angeles」会被拆碎。
# 只在选项串里出现「连续递增的字母前缀」时才认为可以切。
_LETTER_PREFIX_SPLIT = re.compile(r"(?:(?<=[\s\u3000])|^)([A-Za-z])\s*[、.．)）:：]\s*")


def split_options_smart(options: Any) -> list[str]:
    """更聪明的选项拆分。

    先按常规分隔符（换行等）拆；拆不开时，尝试按字母前缀拆 ——
    有些题库把选项挤在一行用空格分隔：``A.tuple B.list C.str D.frozenset``。

    判断依据是**字母前缀必须从 A 开始连续递增**，避免把英文正文误切。
    """
    text = _text(options)
    if not text:
        return []

    # 先按常规分隔符
    parts = split_options(text)
    if len(parts) > 1:
        return parts

    # 再试字母前缀
    matches = list(_LETTER_PREFIX_SPLIT.finditer(text))
    if len(matches) < 2:
        return parts

    # 前缀必须是 A、B、C… 连续
    letters = [m.group(1).upper() for m in matches]
    expected = [chr(ord("A") + i) for i in range(len(letters))]
    if letters != expected:
        return parts

    result: list[str] = []
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        piece = text[start:end].strip()
        if piece:
            result.append(piece)
    return result if len(result) > 1 else parts


# ---------------------------------------------------------------- 答案对齐选项

def align_answer_to_options(answer: Any, options: Any) -> str:
    """把答案对齐成**实际选项的原文**。

    为什么要做这个：OCS 拿到答案后要用它去匹配页面上的选项文本，
    匹配靠 Dice 相似度（阈值 0.6）。而题库返回的常是简称：

        答案：  《兵役法》
        选项：  《中华人民共和国兵役法》     相似度 0.364 -> 点不了

    所以返回前要把简称还原成选项原文，OCS 才能精确命中。

    只做「能唯一确定」的替换；匹配不到或有多义时原样返回，
    不做猜测（猜错比不猜更糟）。
    """
    text = _text(answer)
    if not text:
        return text

    # 判断题先归一：「正确」/「错误」要变成页面选项里的「对」/「错」。
    # 必须在拆选项之前做 —— 判断题也可能带「A. 对 / B. 错」前缀。
    judgement = align_judgement(text, options)
    if judgement != text:
        return judgement

    opts = split_options_smart(options)
    if len(opts) <= 1:
        return text

    stripped = [_strip_option_prefix(o) for o in opts]

    # 多段答案（多选/多空）必须**先**走多段分支。
    # 否则单段的唯一命中会提前返回，把 `甲###不存在` 截成 `甲` —— 丢答案。
    parts = [p.strip() for p in re.split(r"###", text) if p.strip()]
    if len(parts) > 1:
        aligned: list[str] = []
        for part in parts:
            key = _for_match(part)
            hit: str | None = None
            for original, plain in zip(opts, stripped):
                if part == plain or part == original or _for_match(plain) == key:
                    hit = plain
                    break
            if hit is None:
                # 退一步：归一化后的包含匹配（但要唯一，避免多义）
                candidates = [
                    plain for plain in stripped
                    if (lambda n: n and (key in n or n in key))(_for_match(plain))
                ]
                if len(candidates) == 1:
                    hit = candidates[0]
            if hit is None:
                return text          # 有一段对不上，整体不做替换
            aligned.append(hit)
        return INTERNAL_SEPARATOR.join(aligned)

    # 1) 已经是选项原文（或去掉 A. 前缀后相同）-> 直接用
    for original, plain in zip(opts, stripped):
        if text == plain or text == original:
            return plain

    # 2) 归一化后唯一命中一个选项 -> 用该选项原文
    target = _for_match(text)
    if target:
        hits = [plain for plain in stripped
                if (lambda n: n and (n == target or target in n or n in target))(_for_match(plain))]
        if len(hits) == 1:
            return hits[0]

    return text
