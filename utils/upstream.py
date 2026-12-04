"""外部题库兜底：本地缓存未命中时，先问别的题库，再问 AI。

为什么这么做
------------
OCS 的题库配置是个数组，按顺序查，谁先答上来就停。如果直接把言溪配成
第二个题库，会有两个问题：

1. 走言溪拿到的答案**不会回写本地库** —— 下次遇到同一题还得再问一次，
   本地库永远长不大。
2. 顺序上「本地未命中 → 言溪命中」，AI 兜底就几乎用不上了。

所以改成：言溪作为**本地服务自己的一个上游来源**。本地命中就直接返回，
未命中则依次问各个上游题库，把拿到的答案落库。OCS 那边只需要配一个
本地服务的地址，不用管言溪，也不用为它单独加 @connect。

查询顺序（可用配置调整）：
    本地缓存 → 外部题库（按配置顺序）→ AI → 放弃
"""

from __future__ import annotations

import time
from typing import Any

import requests

from utils.bank_adapters import adapt_generic, adapt_ocs, adapt_yanxi, clean_answer
from utils.config import get_config

# 已知题库的默认接入方式。用户配置里写同名字段即可覆盖，
# 不在这个表里的题库也可以完全自定义（走 generic 适配器）。
BUILTIN_BANKS: dict[str, dict[str, Any]] = {
    "yanxi": {
        "name": "言溪题库",
        "url": "https://tk.enncy.cn/query",
        "method": "post",
        # 请求体模板，{title} / {options} / {type} 会被替换
        "body": {
            "from": "connect-page",
            "images": {"handler": "return (env) => env.images"},
            "options": "{options}",
            "suggestion_options": "{suggestion_options}",
            "suggestion_title": "{suggestion_title}",
            "title": "{title}",
            "type": "{type}",
            "v": "2",
        },
        "headers": {"Content-Type": "application/json"},
        "adapter": "yanxi",
    },
}

# 自定义题库的默认请求体：绝大多数题库接口都认这三个字段
DEFAULT_BODY: dict[str, str] = {
    "title": "{title}",
    "options": "{options}",
    "type": "{type}",
}

# 适配器名 -> 函数
_ADAPTER_FUNCS = {
    "yanxi": adapt_yanxi,
    "ocs": adapt_ocs,
    "generic": adapt_generic,
}


def _fill_template(value: Any, variables: dict[str, str]) -> Any:
    """把 {title} 之类的占位符替换掉，保持原有类型。"""
    if isinstance(value, str):
        # 只替换已知占位符，避免把 JSON 里的花括号误伤
        for key, replacement in variables.items():
            value = value.replace("{" + key + "}", replacement)
        return value
    if isinstance(value, dict):
        return {k: _fill_template(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [_fill_template(v, variables) for v in value]
    return value


# 客观题答案的长度上限。超过这个长度基本可以断定不是「选项内容」，
# 而是题库里存的简答/论述原文。
#
# 实测：判断题答案固定 2 字（对/错），单选 1-4 字，填空 2-8 字，
# 多选题通常 5 字左右。而言溪对「面向对象的三大特性」返回的是 153 字的
# 论述文 —— 那道原题在它题库里是简答题，填进选择题就废了。
_MAX_ANSWER_LEN = {
    "judgement": 12,
    "single": 40,
    "completion": 120,
    "multiple": 60,
    "判断": 12,
    "单选": 40,
    "填空": 120,
    "多选": 60,
    "": 200,          # 题型未知时放宽
}


def answer_too_long(answer: str, question_type: str = "") -> bool:
    """判断题库返回的答案是否长得不像客观题答案。"""
    if not answer:
        return False
    limit = _MAX_ANSWER_LEN.get(question_type, _MAX_ANSWER_LEN[""])
    return len(answer) > limit


def normalize_bank(entry: Any, cfg: dict[str, Any] | None = None
                   ) -> dict[str, Any] | None:
    """把一条配置规整成完整的题库定义。

    支持两种写法：
      - 字符串简写 "yanxi"       -> 用内置定义
      - 完整字典                  -> 自定义题库

    内置定义只作为**默认值**：用户配置里的同名字段会覆盖它，
    这样既能一键启用言溪，也能完全自定义别的题库。
    """
    if isinstance(entry, str):
        template = BUILTIN_BANKS.get(entry)
        if not template:
            return None
        return {**template, "id": entry, "enabled": True,
                "display_name": template.get("name") or entry}

    if not isinstance(entry, dict):
        return None

    key = str(entry.get("id") or entry.get("name") or "").strip()
    base = dict(BUILTIN_BANKS.get(key, {}))
    merged: dict[str, Any] = {**base, **entry}

    if not merged.get("url"):
        return None

    merged["id"] = key or _slugify(merged["url"])
    merged["enabled"] = entry.get("enabled", True) is not False
    merged.setdefault("method", "post")
    merged.setdefault("adapter", "generic")
    merged.setdefault("headers", {"Content-Type": "application/json"})
    merged.setdefault("body", dict(DEFAULT_BODY))
    if not merged.get("display_name"):
        merged["display_name"] = (
            base.get("name") or entry.get("name") or merged["id"]
        )

    # token 从独立配置项注入（便于轮换，不写进题库定义里）
    token = entry.get("token")
    if not token and merged.get("adapter") == "yanxi" and cfg:
        token = cfg.get("yanxi_token")
    if token:
        body = dict(merged.get("body") or {})
        body["token"] = token
        merged["body"] = body

    return merged


def _slugify(text: str) -> str:
    """从 URL 生成一个可读的 id。"""
    import re as _re

    cleaned = _re.sub(r"^https?://", "", str(text))
    cleaned = _re.sub(r"[^a-zA-Z0-9]+", "-", cleaned).strip("-").lower()
    return cleaned[:40] or "bank"


def _resolve_banks() -> list[dict[str, Any]]:
    """取出要查询的外部题库列表（按配置顺序，跳过禁用的）。"""
    cfg = get_config()
    configured = cfg.get("upstream_banks")

    if not configured:
        return []
    if isinstance(configured, dict):
        configured = [configured]

    banks: list[dict[str, Any]] = []
    for entry in configured:
        bank = normalize_bank(entry, cfg)
        if bank and bank.get("enabled"):
            banks.append(bank)
    return banks



def _query_one(bank: dict[str, Any], title: str, options: str,
               question_type: str, timeout: float) -> dict[str, Any] | None:
    """问一个题库。返回适配后的结果，或 None。"""
    variables = {
        "title": title,
        "options": options,
        "type": question_type,
        "suggestion_title": "",
        "suggestion_options": "",
    }
    # 官方配置里的 images 占位（OCS 用不到图片时传空数组）
    variables["images"] = "[]"

    method = str(bank.get("method") or "post").lower()
    url = str(bank["url"])
    headers = dict(bank.get("headers") or {})
    label = bank.get("display_name") or bank.get("name") or "upstream"

    try:
        if method == "post":
            body = _fill_template(bank.get("body") or variables, variables)
            response = requests.post(url, json=body, headers=headers, timeout=timeout)
        else:
            params = _fill_template(bank.get("body") or variables, variables)
            response = requests.get(url, params=params, headers=headers, timeout=timeout)
    except requests.exceptions.RequestException as exc:
        print(f"[UPSTREAM] {label} 请求失败: {exc}")
        return None

    if response.status_code != 200:
        print(f"[UPSTREAM] {label} HTTP {response.status_code}")
        return None

    try:
        payload = response.json()
    except ValueError:
        print(f"[UPSTREAM] {label} 返回的不是 JSON")
        return None

    # 未知的 adapter 名回退到 generic，而不是直接放弃
    adapter = _ADAPTER_FUNCS.get(str(bank.get("adapter")), adapt_generic)
    result = adapter(payload)
    if result and result.get("answer"):
        answer = clean_answer(result["answer"])
        if answer and answer_too_long(answer, question_type):
            # 宁可不用，也不要把论述文塞进选择题答案里
            print(f"[UPSTREAM] {label} 答案过长（{len(answer)} 字，"
                  f"{question_type or '未知题型'} 上限 "
                  f"{_MAX_ANSWER_LEN.get(question_type, _MAX_ANSWER_LEN[''])}），已丢弃")
            return None
        if answer:
            return {"answer": answer,
                    "bank": bank.get("display_name") or bank.get("name") or "upstream",
                    "matched_question": result.get("matched_question", ""),
                    "from_ai": result.get("from_ai")}
    return None


def query_upstream(title: str, options: str = "", question_type: str = ""
                   ) -> dict[str, Any] | None:
    """问配置里的外部题库，返回第一个答上来的结果。

    错峰竞速而不是串行：第 1 个题库发出 HEDGE_STAGGER 秒后还没回，
    就把第 2 个也发出去（再过 HEDGE_STAGGER 秒发第 3 个……），
    谁先命中用谁。串行的问题是慢库会拖住后面所有库 —— 单库超时 15s、
    配 3 个库时最坏要等 45s，竞速后约等于最快那个命中库的耗时。

    任何异常都吞掉并继续 —— 外部服务不可用不该影响主链路。
    """
    cfg = get_config()
    timeout = float(cfg.get("upstream_timeout") or 15)
    banks = _resolve_banks()
    if not banks:
        return None
    if len(banks) == 1:
        # 单库不必起线程，保持原来的直连路径（也方便测试断言调用）
        started = time.time()
        result = _query_one(banks[0], title, options, question_type, timeout)
        elapsed = time.time() - started
        name = banks[0].get("display_name") or banks[0].get("name") or "upstream"
        if result:
            print(f"[UPSTREAM] {name} 命中（{elapsed:.2f}s）: {result['answer']!r}")
        else:
            print(f"[UPSTREAM] {name} 未命中（{elapsed:.2f}s）")
        return result
    return _hedge_query(banks, title, options, question_type, timeout)


# 第一个题库发出后等这么久还没结果，就把下一个题库也发出去。
# 取 0.6s：言溪正常 ~1s，两轮错峰后第二个库在 1.2s 左右出结果，
# 仍然远快于串行的 2s+；再小会让慢库的请求白白打出去。
HEDGE_STAGGER = 0.6


def _hedge_query(banks: list[dict[str, Any]], title: str, options: str,
                 question_type: str, timeout: float) -> dict[str, Any] | None:
    """错峰并发问多个题库，第一个命中的结果胜出。

    用单个 worker 线程按 stagger 间隔逐个发起请求（每个请求自己阻塞至
    超时），主线程带总超时等待。任一请求命中后通过队列通知主线程立刻返回，
    未命中的请求让它自然结束（requests 无法真正取消，线程量小、生命周期
    等于单次查询，不值得为此引入连接池管理）。
    """
    import queue
    import threading

    result_q: queue.Queue[tuple[str, dict[str, Any] | None]] = queue.Queue()

    def worker(bank: dict[str, Any]) -> None:
        name = bank.get("display_name") or bank.get("name") or "upstream"
        try:
            result = _query_one(bank, title, options, question_type, timeout)
        except Exception as exc:  # noqa: BLE001
            print(f"[UPSTREAM] {name} 异常: {exc}")
            result = None
        result_q.put((name, result))

    launcher = threading.Thread(
        target=_launch_staggered, args=(banks, worker), daemon=True)
    launcher.start()

    # 总预算：全部错峰发完 + 单库超时 + 一点余量
    deadline = HEDGE_STAGGER * (len(banks) - 1) + timeout + 1.0
    started = time.time()
    pending = len(banks)
    while pending > 0:
        remaining = deadline - (time.time() - started)
        if remaining <= 0:
            break
        try:
            name, result = result_q.get(timeout=min(remaining, 0.5))
        except queue.Empty:
            continue
        pending -= 1
        if result:
            print(f"[UPSTREAM] {name} 命中: {result['answer']!r}")
            return result
        print(f"[UPSTREAM] {name} 未命中")
    return None


def _launch_staggered(banks: list[dict[str, Any]],
                      worker) -> None:
    """按 HEDGE_STAGGER 间隔逐个启动 worker 线程。"""
    import threading

    for i, bank in enumerate(banks):
        if i:
            time.sleep(HEDGE_STAGGER)
        threading.Thread(target=worker, args=(bank,), daemon=True).start()


def test_upstream(title: str = "中华人民共和国的首都是哪里",
                  options: str = "", question_type: str = "single"
                  ) -> dict[str, Any]:
    """逐个测试外部题库，返回诊断信息（给 WebUI 用）。"""
    cfg = get_config()
    timeout = float(cfg.get("upstream_timeout") or 15)
    banks = _resolve_banks()

    results = []
    for bank in banks:
        started = time.time()
        try:
            result = _query_one(bank, title, options, question_type, timeout)
            error = None
        except Exception as exc:  # noqa: BLE001
            result = None
            error = str(exc)
        results.append({
            "name": bank.get("display_name") or bank.get("name") or "upstream",
            "url": bank.get("url"),
            "ok": bool(result),
            "answer": (result or {}).get("answer"),
            "error": error,
            "elapsed": round(time.time() - started, 2),
        })
    return {"configured": len(banks), "results": results}


# ---------------------------------------------------------------- 增删改查

# 这些字段是内部用的，不接受用户直接设置
_READONLY_FIELDS = {"display_name", "token_field"}


def list_banks() -> dict[str, Any]:
    """列出所有题库定义（含未启用的），以及内置模板。

    配置里存的是**用户实际定义的**条目；内置模板单独返回，
    供 UI 提供「一键添加言溪」这类快捷入口。
    """
    cfg = get_config()
    raw = cfg.get("upstream_banks") or []
    if isinstance(raw, dict):
        raw = [raw]

    configured: list[dict[str, Any]] = []
    for entry in raw:
        # 保留用户原始写法（可能只是 "yanxi" 简写）
        normalized = normalize_bank(entry, cfg)
        if normalized:
            normalized["_raw"] = entry
            configured.append(normalized)

    templates = []
    for key, value in BUILTIN_BANKS.items():
        if any(b.get("id") == key for b in configured):
            continue
        templates.append({
            "id": key,
            "name": value.get("name"),
            "url": value.get("url"),
            "method": value.get("method"),
            "adapter": value.get("adapter"),
            "needs_token": value.get("adapter") == "yanxi",
        })

    return {
        "banks": configured,
        "templates": templates,
        "enabled": bool(cfg.get("upstream_enabled", True)),
        "timeout": cfg.get("upstream_timeout"),
        "yanxi_token_set": bool(str(cfg.get("yanxi_token") or "")),
        "yanxi_token": cfg.get("yanxi_token") or "",
        "adapters": sorted(_ADAPTER_FUNCS.keys()),
        "placeholders": ["title", "options", "type",
                         "images", "suggestion_title", "suggestion_options"],
    }


def _write_banks(banks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把题库列表写回配置。"""
    from utils.config import update_config

    update_config({"upstream_banks": banks})
    return banks


def _strip_readonly(entry: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in entry.items()
            if k not in _READONLY_FIELDS and not k.startswith("_")}


def add_bank(entry: dict[str, Any]) -> dict[str, Any]:
    """新增一个题库。返回规整后的定义。

    id 冲突时抛 ValueError，由调用方转成 400。
    """
    cfg = get_config()
    candidate = normalize_bank(entry, cfg)
    if candidate is None:
        raise ValueError("缺少 url，无法添加题库")

    raw = cfg.get("upstream_banks") or []
    if isinstance(raw, dict):
        raw = [raw]
    raw = list(raw)

    existing_ids = set()
    for item in raw:
        normalized = normalize_bank(item, cfg)
        if normalized:
            existing_ids.add(normalized["id"])

    if candidate["id"] in existing_ids:
        raise ValueError(f"id '{candidate['id']}' 已存在")

    raw.append(_strip_readonly(candidate))
    _write_banks(raw)
    return candidate


def update_bank(bank_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    """按 id 修改一个题库。"""
    cfg = get_config()
    raw = cfg.get("upstream_banks") or []
    if isinstance(raw, dict):
        raw = [raw]
    raw = list(raw)

    target_index = None
    for index, item in enumerate(raw):
        normalized = normalize_bank(item, cfg)
        if normalized and normalized["id"] == bank_id:
            target_index = index
            break

    if target_index is None:
        raise KeyError(bank_id)

    # 以规整后的完整定义为基础打补丁，避免简写条目丢掉字段
    current = normalize_bank(raw[target_index], cfg) or {}
    merged = {**_strip_readonly(current), **patch}
    merged.pop("id", None)          # id 不可改

    candidate = normalize_bank({**merged, "id": bank_id}, cfg)
    if candidate is None:
        raise ValueError("缺少 url")

    raw[target_index] = _strip_readonly(candidate)
    _write_banks(raw)
    return candidate


def delete_bank(bank_id: str) -> bool:
    """删除一个题库。返回是否删掉了。"""
    cfg = get_config()
    raw = cfg.get("upstream_banks") or []
    if isinstance(raw, dict):
        raw = [raw]
    raw = list(raw)

    kept = []
    removed = False
    for item in raw:
        normalized = normalize_bank(item, cfg)
        if normalized and normalized["id"] == bank_id:
            removed = True
            continue
        kept.append(item)

    if removed:
        _write_banks(kept)
    return removed


def reorder_banks(order: list[str]) -> list[dict[str, Any]]:
    """按给定 id 顺序重排题库（查询顺序即数组顺序）。"""
    cfg = get_config()
    raw = cfg.get("upstream_banks") or []
    if isinstance(raw, dict):
        raw = [raw]
    raw = list(raw)

    by_id: dict[str, Any] = {}
    for item in raw:
        normalized = normalize_bank(item, cfg)
        if normalized:
            by_id[normalized["id"]] = item

    reordered = [by_id[i] for i in order if i in by_id]
    # 没在 order 里提到的保持原顺序追加在后面，避免丢配置
    for item in raw:
        normalized = normalize_bank(item, cfg)
        if normalized and normalized["id"] not in order:
            reordered.append(item)

    _write_banks(reordered)
    return reordered


def preview_bank(entry: dict[str, Any], title: str = "中华人民共和国的首都是哪里",
                 options: str = "", question_type: str = "single",
                 timeout: float | None = None) -> dict[str, Any]:
    """用一条**尚未保存**的配置试查一次，便于在编辑时验证。

    这是配置题库时最有用的功能：不用先保存再测、测错再改。
    """
    cfg = get_config()
    bank = normalize_bank(entry, cfg)
    if bank is None:
        return {"ok": False, "error": "缺少 url"}

    timeout = float(timeout or cfg.get("upstream_timeout") or 15)
    started = time.time()
    try:
        result = _query_one(bank, title, options, question_type, timeout)
        error = None
    except Exception as exc:  # noqa: BLE001
        result = None
        error = str(exc)

    return {
        "ok": bool(result),
        "answer": (result or {}).get("answer"),
        "matched_question": (result or {}).get("matched_question") or "",
        "error": error,
        "elapsed": round(time.time() - started, 2),
        "bank": bank.get("display_name"),
        "url": bank.get("url"),
    }
