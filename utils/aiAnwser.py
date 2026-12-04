"""调用 OpenAI 兼容接口获取题目答案。

支持任意实现了 /v1/chat/completions 的服务（硅基流动、DeepSeek、Kimi、
通义、智谱、OneAPI/NewAPI 中转、本地 vLLM / Ollama 等）。
"""

from __future__ import annotations

import json
import re
import time
import traceback
from typing import Any

import requests

from utils.config import api_endpoint, get_config

PROMPT = (
    "你是一个题库接口函数，请根据问题和选项提供答案。\n"
    "题型（type 字段）取值与对应要求：\n"
    "  single     —— 单选题：返回正确选项的**内容**（不是字母）\n"
    "  multiple   —— 多选题：返回全部正确选项的内容，用 ### 连接\n"
    "  judgement  —— 判断题：只返回“对”或“错”两个字\n"
    "  completion —— 填空题：返回填空内容，多个空用 ### 连接\n"
    "如果 type 为空或无法判断，按下面的规则处理：\n"
    "  - 选项只有“对/错”或“正确/错误”两项时，按判断题返回“对”或“错”；\n"
    "  - 题干含多个空位且无选项时，按填空题返回，多个空用 ### 连接；\n"
    "  - 有选项时按选择题返回选项内容。\n"
    "若选项中同时包含多个正确项，按多选题返回，不要只给第一个。\n"
    '回答格式为：{"answer":"你的答案"}，严格使用此格式。\n'
    '例如答案是“是”，则回答：{"answer":"是"}。\n'
    "不要输出嗯、好的、我知道了之类的话，你的回答只能是 JSON，绝对不要使用自然语言。"
)

# 错误答案的特征，用于判断是否要把结果写进缓存
_ERROR_MARKERS = (
    "API调用失败",
    "无法从API获取答案",
    "API请求异常",
    "API调用超时",
    "API响应解析失败",
    "多次尝试后仍无法获取答案",
)

# 模型的「拒绝作答」。这类回复不是答案，入库会把这道题永久污染：
# 之后每次查询都命中这条无用的缓存，再也不会去问 AI。
#
# 判定非常保守，因为误判的代价不对称：
#   - 漏判：把一条拒答缓存进去，那题以后一直返回无用的「无法作答」
#   - 误判：把一条正确答案丢掉，用户看到「未找到」
# 后者更糟，所以宁可漏判也不误伤。做法是：
#   1. 回复必须很短（拒绝通常就几个字）
#   2. 去掉礼貌前缀后，必须**整体等于**某个拒绝短语，
#      而不是「以它开头」——「无法作答并不是答案…」这种正常句子不能被误伤
_REFUSAL_PHRASES = (
    "无法作答", "无法回答", "无法确定", "无法判断", "无法提供", "无法识别",
    "无法给出答案", "不能回答", "不便回答", "不知道", "不清楚",
    "信息不足", "题目不完整", "题目有误", "没有找到", "找不到答案",
    "unable to answer", "cannot answer", "i don't know", "i cannot answer",
)
_REFUSAL_MAX_LEN = 18
# 前缀匹配（而非整体相等）时允许的最大长度。
# 调这个值的约束：要能覆盖「无法确定答案是什么」(8)，
# 又不能让「不知道这个词在本文中表示疑惑」(14) 被误伤。
_PREFIX_MATCH_MAX_LEN = 10

# 判「题干回显」的最短长度。太短时答案和题干相同是正常的
# （例如题干「对」答案「对」），不能判成回显。
_ECHO_MIN_LEN = 6

# 拒绝回复常见的礼貌前缀，去掉后再比对
_POLITE_PREFIXES = (
    "抱歉，", "抱歉,", "抱歉", "对不起，", "对不起,", "对不起",
    "sorry,", "sorry", "很抱歉，", "很抱歉",
)


def looks_like_echo(answer: str, question: str) -> bool:
    """判断答案是不是把题干原样回显了。

    模型遇到不认识或本身无意义的题（例如测试用的随机字符串）时，
    经常直接把题干当答案返回。这类结果入库会让这道题永远返回无用缓存。

    长度下限是必要的：题干短到「对」「A」这种程度时，
    答案和题干相同是完全正常的，不能判成回显。
    """
    a = str(answer or "").strip()
    q = str(question or "").strip()
    if not a or not q:
        return False

    # 去掉标点空白再比
    strip = lambda t: re.sub(r"[\s　，,。.！!？?：:；;、]", "", t)
    a_clean, q_clean = strip(a), strip(q)
    if len(a_clean) < _ECHO_MIN_LEN or len(q_clean) < _ECHO_MIN_LEN:
        return False
    return a_clean == q_clean


def is_error_answer(answer: str | None) -> bool:
    """判断模型返回的是不是「无效结果」（错误或拒绝作答）。

    拒绝作答也算无效：它不该被当成答案写进缓存。
    """
    if not answer or not str(answer).strip():
        return True
    text = str(answer).strip()
    if any(marker in text for marker in _ERROR_MARKERS):
        return True

    if len(text) > _REFUSAL_MAX_LEN:
        return False

    head = text
    lowered_head = head.lower()
    for prefix in _POLITE_PREFIXES:
        if lowered_head.startswith(prefix):
            head = head[len(prefix):].strip()
            break

    # 尾部标点不影响判断
    head = head.strip("，,。.！!？?：: 　")
    lowered = head.lower()

    # 整体等于某个拒绝短语才算；「以它开头」的正常句子不算
    if lowered in _REFUSAL_PHRASES:
        return True
    # 去掉主语「我」再比一次：「抱歉，我无法回答」这类很常见
    if lowered.startswith("我") and lowered[1:] in _REFUSAL_PHRASES:
        return True
    # 前缀匹配只对很短的回复生效，例如「无法回答本题」「无法确定答案是什么」。
    # 这个长度限制是必要的：「无法作答并不是答案」「不知道这个词在本文中…」
    # 都是正常内容，只是恰好以拒绝词开头。
    if len(lowered) <= _PREFIX_MATCH_MAX_LEN and any(
        lowered.startswith(p) for p in _REFUSAL_PHRASES
    ):
        return True
    return False


def build_payload(title: str, options: str, question_type: str,
                  config: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = config or get_config()
    # 题型用中文提示（存储层与人力可读），但把 OCS 的英文取值一并给出，
    # 让模型能对上 single/multiple/judgement/completion 的含义。
    type_hint = question_type or ""
    ocs_type = ""
    if type_hint:
        try:
            from utils.ocs import to_ocs

            ocs_type = to_ocs(type_hint)
        except Exception:  # noqa: BLE001 - 循环依赖兜底，不影响主流程
            ocs_type = ""
    if ocs_type and ocs_type != type_hint.lower() and ocs_type != type_hint:
        type_hint = f"{question_type}({ocs_type})"

    content = PROMPT + json.dumps(
        {"问题": title, "选项": options, "类型": type_hint},
        ensure_ascii=False,
    )
    payload: dict[str, Any] = {
        "model": cfg["model"],
        "messages": [{"role": "user", "content": content}],
        "stream": False,
        "max_tokens": cfg["max_tokens"],
        "temperature": cfg["temperature"],
    }
    if cfg.get("native_params", False):
        # 硅基流动等厂商支持的扩展字段。
        # 注意默认关闭：OpenAI 官方 / DeepSeek / 多数中转会拒绝这些字段。
        payload.update({
            "top_p": 0.9,
            "top_k": 50,
            "frequency_penalty": 0.5,
            "stop": None,
            "n": 1,
            "response_format": {"type": "text"},
        })
    return payload


def _extract_content(body: dict[str, Any]) -> str | None:
    """从各种可能的响应结构里取出正文（兼容推理模型的 reasoning 字段）。"""
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        return None
    message = choices[0].get("message") or {}
    content = message.get("content")
    if not content and message.get("reasoning_content"):
        content = message["reasoning_content"]
    if not content:
        text = choices[0].get("text")
        if text:
            content = text
    return content


def parse_answer(raw: str, separator: str = "###") -> str:
    """把模型返回的内容规整成纯答案字符串。

    依次尝试：标准 JSON 解析 -> 正则提取 -> 去代码块 -> 原样返回。
    separator 用于把数组形式的答案拼成字符串（存储层约定用 ###）。
    """
    if not raw:
        return raw
    text = raw.strip()

    # 去掉 ```json ... ``` 包裹
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.S)
    if fence:
        text = fence.group(1).strip()

    def _pick(obj: Any) -> str | None:
        if isinstance(obj, dict):
            for key in ("answer", "anwser", "答案"):
                if key in obj and obj[key] is not None:
                    value = obj[key]
                    if isinstance(value, (list, tuple)):
                        return separator.join(str(v) for v in value)
                    if isinstance(value, str):
                        return value
                    return json.dumps(value, ensure_ascii=False)
        return None

    try:
        picked = _pick(json.loads(text))
        if picked is not None:
            return picked.strip()
    except (json.JSONDecodeError, ValueError):
        pass

    # 从混杂文本中截出第一个 JSON 对象
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidate = text[start:end + 1]
        normalized = re.sub(r"'\s*:\s*", '": "', candidate.replace('"', "'"))
        for attempt in (candidate, candidate.replace("'", '"'), normalized):
            try:
                picked = _pick(json.loads(attempt))
                if picked is not None:
                    return picked.strip()
            except (json.JSONDecodeError, ValueError):
                continue

    # 正则兜底
    match = re.search(r'"(?:answer|anwser)"\s*[:：]\s*"([^"]*)"', text)
    if match:
        return match.group(1).strip()

    return text


def query_large_model(title: str, options: str = "", question_type: str = "") -> str:
    """调用大模型接口，返回答案字符串。失败时返回以中文描述的占位结果。"""
    cfg = get_config()
    url = api_endpoint(cfg)
    payload = build_payload(title, options, question_type, cfg)
    headers = {
        "Authorization": f"Bearer {cfg['api_key']}",
        "Content-Type": "application/json",
    }

    max_retries = max(1, int(cfg["max_retries"]))
    retry_delay = 2.0
    last_error = ""

    for attempt in range(max_retries):
        try:
            print(f"[AI] 尝试 {attempt + 1}/{max_retries} -> {url} (model={cfg['model']})")
            response = requests.post(
                url,
                json=payload,
                headers=headers,
                timeout=cfg["timeout"],
            )
            print(f"[AI] HTTP {response.status_code}")

            if response.status_code >= 500 or response.status_code == 429:
                last_error = f"HTTP {response.status_code}: {response.text[:200]}"
                if attempt < max_retries - 1:
                    print(f"[AI] 服务端错误/限流，{retry_delay:.0f}s 后重试")
                    time.sleep(retry_delay)
                    retry_delay *= 2
                    continue
                return f"API调用失败: {last_error}"

            if response.status_code >= 400:
                # 4xx 一般是配置问题，重试无意义
                detail = response.text[:300]
                print(f"[AI] 请求被拒绝: {detail}")
                return f"API调用失败: HTTP {response.status_code} - {detail}"

            try:
                body = response.json()
            except ValueError:
                return f"API响应解析失败: {response.text[:200]}"

            content = _extract_content(body)
            if content is None:
                print(f"[AI] 响应缺少 choices: {json.dumps(body, ensure_ascii=False)[:300]}")
                return "无法从API获取答案"

            return parse_answer(content)

        except requests.exceptions.Timeout:
            last_error = "请求超时"
            print(f"[AI] {last_error}")
            if attempt < max_retries - 1:
                time.sleep(retry_delay)
                retry_delay *= 2
                continue
            return "API调用超时，请稍后再试"

        except requests.exceptions.RequestException as exc:
            last_error = str(exc)
            print(f"[AI] 请求异常: {last_error}")
            if attempt < max_retries - 1:
                time.sleep(retry_delay)
                retry_delay *= 2
                continue
            return f"API请求异常: {last_error}"

        except Exception as exc:  # noqa: BLE001 - 兜底，避免拖垮 Flask 请求
            print(f"[AI] 未预期错误: {exc}\n{traceback.format_exc()}")
            return f"API调用失败: {exc}"

    return "多次尝试后仍无法获取答案，请稍后再试"


def test_connection(config: dict[str, Any] | None = None,
                    title: str = "1+1等于几",
                    options: str = "",
                    question_type: str = "填空") -> dict[str, Any]:
    """带诊断信息的连通性测试，供 WebUI 使用。"""
    cfg = config or get_config()
    started = time.time()
    answer = query_large_model(title, options, question_type)
    elapsed = round(time.time() - started, 2)
    return {
        "endpoint": api_endpoint(cfg),
        "model": cfg["model"],
        "native_params": cfg.get("native_params", True),
        "elapsed": elapsed,
        "ok": not is_error_answer(answer),
        "answer": answer,
    }


if __name__ == "__main__":
    print(test_connection())


# ---------------------------------------------------------------- 图片题

# 单张图片的大小上限（base64 后）。超过就不塞进请求了 ——
# 多数多模态 API 有请求体上限，图太大反而整个请求失败。
MAX_IMAGE_BYTES = 4 * 1024 * 1024

# 一次最多带几张图
MAX_IMAGES = 4


def parse_images(raw: Any) -> list[str]:
    """把 OCS 传来的 images 参数规整成 data URI 或 URL 列表。

    OCS 的参数形态没有公开文档，实测可能是：
      - JSON 字符串数组：'["data:image/png;base64,..."]'
      - 已经是列表：["data:image/png;base64,..."]
      - 对象数组：[{"url": "..."}] 或 {"src": "..."}
    全部兼容，取不出来就返回空列表（不影响纯文本链路）。
    """
    if not raw:
        return []

    data = raw
    if isinstance(raw, str):
        text = raw.strip()
        if not text or text in ("[]", "null", "{}"):
            return []
        try:
            data = json.loads(text)
        except (json.JSONDecodeError, ValueError):
            # 不是 JSON，可能直接就是单个 URL 或 data URI
            return [text] if _looks_like_image(text) else []

    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return []

    urls: list[str] = []
    for item in data:
        if isinstance(item, str):
            if _looks_like_image(item):
                urls.append(item)
        elif isinstance(item, dict):
            for key in ("url", "src", "data", "image", "base64", "content"):
                value = item.get(key)
                if isinstance(value, str) and value:
                    urls.append(_to_data_uri(value, item))
                    break
    return urls[:MAX_IMAGES]


def _looks_like_image(text: str) -> bool:
    if not text:
        return False
    if text.startswith("data:image/"):
        return True
    return text.startswith(("http://", "https://"))


def _to_data_uri(value: str, meta: dict[str, Any] | None = None) -> str:
    """裸 base64 补上 data URI 头，已经是 URI/URL 的原样返回。"""
    if value.startswith(("data:", "http://", "https://")):
        return value
    mime = str((meta or {}).get("type") or (meta or {}).get("mimeType") or "image/png")
    if not mime.startswith("image/"):
        mime = "image/png"
    return f"data:{mime};base64,{value}"


def estimate_image_bytes(url: str) -> int:
    """粗估一张图的大小（用于决定要不要带进请求）。"""
    if url.startswith("data:"):
        _, _, payload = url.partition(",")
        # base64 长度 * 3/4
        return len(payload) * 3 // 4
    return 0


def build_multimodal_content(title: str, options: str, question_type: str,
                             images: list[str]) -> list[dict[str, Any]]:
    """构造多模态消息内容：文字提示 + 图片。"""
    type_hint = question_type or ""
    ocs_type = ""
    if type_hint:
        try:
            from utils.ocs import to_ocs

            ocs_type = to_ocs(type_hint)
        except Exception:  # noqa: BLE001
            ocs_type = ""
    if ocs_type and ocs_type not in (type_hint, type_hint.lower()):
        type_hint = f"{question_type}({ocs_type})"

    text_part = PROMPT + json.dumps(
        {
            "问题": title or "（题目内容在图片中）",
            "选项": options,
            "类型": type_hint,
        },
        ensure_ascii=False,
    )
    text_part += "\n图片里的文字和题目信息也要一并参考。"

    content: list[dict[str, Any]] = [{"type": "text", "text": text_part}]
    for url in images:
        content.append({
            "type": "image_url",
            "image_url": {"url": url},
        })
    return content


def query_large_model_multimodal(title: str, options: str = "",
                                 question_type: str = "",
                                 images: list[str] | None = None) -> str:
    """带图片的查询。图片为空时退回纯文本路径。"""
    images = images or []
    if not images:
        return query_large_model(title, options, question_type)

    cfg = get_config()
    url = api_endpoint(cfg)

    # 太大的图直接剔除，避免整个请求被上游拒掉
    usable = [u for u in images if estimate_image_bytes(u) <= MAX_IMAGE_BYTES]
    dropped = len(images) - len(usable)
    if dropped:
        print(f"[AI] 丢弃 {dropped} 张过大的图片（上限 {MAX_IMAGE_BYTES // 1024 // 1024}MB）")
    if not usable:
        print("[AI] 没有可用的图片，退回纯文本查询")
        return query_large_model(title, options, question_type)

    payload: dict[str, Any] = {
        "model": cfg["model"],
        "messages": [{
            "role": "user",
            "content": build_multimodal_content(title, options, question_type, usable),
        }],
        "stream": False,
        "max_tokens": cfg["max_tokens"],
        "temperature": cfg["temperature"],
    }
    if cfg.get("native_params", False):
        payload.update({"n": 1})

    headers = {
        "Authorization": f"Bearer {cfg['api_key']}",
        "Content-Type": "application/json",
    }

    print(f"[AI] 多模态请求：{len(usable)} 张图片，model={cfg['model']}")
    try:
        response = requests.post(
            url, json=payload, headers=headers, timeout=cfg["timeout"]
        )
    except requests.exceptions.Timeout:
        return "API调用超时，请稍后再试"
    except requests.exceptions.RequestException as exc:
        return f"API请求异常: {exc}"

    if response.status_code >= 400:
        # 上游不支持图片时给出明确提示，而不是静默失败
        detail = response.text[:300]
        print(f"[AI] 多模态请求被拒: HTTP {response.status_code} {detail}")
        if response.status_code in (400, 422):
            return f"API调用失败: 该模型可能不支持图片输入（HTTP {response.status_code}）"
        return f"API调用失败: HTTP {response.status_code} - {detail}"

    try:
        body = response.json()
    except ValueError:
        return f"API响应解析失败: {response.text[:200]}"

    content_text = _extract_content(body)
    if content_text is None:
        return "无法从API获取答案"
    return parse_answer(content_text)
