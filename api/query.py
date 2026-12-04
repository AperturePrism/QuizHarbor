"""OCS 查询接口 /api/query。

这是油猴脚本唯一直接调用的接口，**必须保持无鉴权**。

响应同时提供两种形态：
- 顶层扁平字段 code / question / answer / msg —— 让 OCS 官方文档里的
  标准 handler ``res.code === 1 ? [res.question, res.answer] : [res.msg, undefined]``
  可以原样工作；
- 嵌套 data 块 —— 兼容旧的题库配置写法。
"""

from __future__ import annotations

import json
import time
import traceback
from typing import Any

from flask import Blueprint, Response, jsonify, request

from api.common import HEALTH_PROBE_TITLE
from utils import db, ocs
from utils.normalize import normalize_question as ocs_norm_key
from utils.aiAnwser import (
    is_error_answer, looks_like_echo, parse_images, query_large_model,
    query_large_model_multimodal,
)
from utils.config import get_config
from utils.inflight import coalesce as coalesce_inflight
from utils.ratelimit import check_rate_limit
from utils.upstream import query_upstream

bp = Blueprint("query", __name__, url_prefix="/api")

# OCS 的题库连通性检查只等几百毫秒（实测约 390ms），超时就标「连接失败(400)」。
# 而我们的外部依赖都慢：言溪 ~0.9-1.2s，AI ~3s，都装不进这个窗口。
#
# 分两种情况处理：
#
#   1) OCS 的探测请求 —— 带图 + 固定测试题。这类请求只查本地缓存，
#      未命中就立刻返回 code=0。连接检查能秒过，且不影响任何答题数据。
#
#   2) 正常答题 —— 走完整链路（本地 → 言溪 → AI），该慢就慢。
#      OCS 答题时用的是它自己的请求，不受连接检查窗口限制。
#
# 另外给「外部调用」加一层兜底预算：万一某个请求在探测窗口内进来了、
# 又不是可识别的探测，超预算就先返回、内容转后台补，不让 OCS 干等。
AI_BUDGET_SECONDS = 1.2

# OCS 连接检查用的固定题目（从日志实测得到）。
# 只用于「快速返回」，不做任何业务判断 —— 命中它就只查本地缓存。
PROBE_TITLES = (
    "中华人民共和国的首都是哪里",
)


def _background_ai_fill(title: str, options: str, internal_type: str,
                        image_urls: list[str], wire_sep: str) -> None:
    """后台把 AI 答案补进缓存。失败不影响任何东西，只是下次还得再算。"""
    import threading

    def worker() -> None:
        try:
            if image_urls:
                answer = query_large_model_multimodal(
                    title, options, internal_type, image_urls
                )
            else:
                answer = query_large_model(title, options, internal_type)
            if not answer or is_error_answer(answer) or looks_like_echo(answer, title):
                print(f"[QUERY][后台] AI 未给出有效答案: {answer!r}")
                return
            normalized = ocs.to_internal_answer(answer, separator=wire_sep)
            if not ocs.answer_matches_type(normalized, options, internal_type):
                print(f"[QUERY][后台] 答案格式与题型不匹配，不入库: {normalized!r}")
                return
            cfg = get_config()
            if cfg.get("cache_ai_answer", True):
                db.upsert(title, normalized, options, internal_type, source="ai")
            print(f"[QUERY][后台] 已补充缓存: {title[:40]!r} -> {normalized!r}")
        except Exception as exc:  # noqa: BLE001
            print(f"[QUERY][后台] 失败（不影响响应）: {exc}")

    threading.Thread(target=worker, daemon=True).start()


def _envelope(payload: dict[str, Any], http: int = 200) -> tuple[Response, int] | Response:
    """把内部 payload 包装成「扁平 + 嵌套」双形态响应。

    所有返回点都走这里，避免字段漂移。
    """
    code = int(payload.get("code", 0))
    answer = payload.get("data")
    msg = payload.get("msg", "")

    body: dict[str, Any] = {
        "success": http < 400,
        # 扁平字段：给 OCS handler 用
        "code": code,
        "question": None,          # 本服务不返回题目，OCS 会自己填
        "answer": answer,
        "msg": msg,
        "source": payload.get("source", "none"),
        # 嵌套：兼容旧配置
        "data": {
            "code": code,
            "data": answer,
            "msg": msg,
            "source": payload.get("source", "none"),
        },
    }
    for key in ("id", "cached", "options", "type", "created_at"):
        if key in payload:
            body[key] = payload[key]
            body["data"][key] = payload[key]

    if http >= 400:
        body["error"] = msg or "查询失败"
        body["code"] = -1
    return jsonify(body), http


def _resolve_uncached_impl(cfg: dict[str, Any], title: str, options: str,
                           declared_type: str, internal_type: str,
                           wire_sep: str, image_urls: list[str],
                           to_wire, started_at: float,
                           ) -> dict[str, Any] | None:
    """缓存未命中后的完整解析：外部题库竞速 -> AI 兜底。

    被 inflight.coalesce 调用：同题并发时只有 leader 进入这里，
    其余请求等它的结果。返回 payload dict（交给 _finish 包装），
    或在 AI 失败时返回 code=0 的 payload —— 合并层只搬运结果，
    不理解内容。
    """
    def to_internal(answer: str) -> str:
        # 模型/上游可能用别的分隔符，统一成存储层的 ###
        return ocs.to_internal_answer(answer, separator=wire_sep)

    print(f"[QUERY] 未命中缓存，尝试上游: title={title[:60]!r} type={declared_type!r}")

    # 第二层：外部题库（言溪等）。命中就落库，下次同题直接走缓存。
    # 图片题跳过这一步 —— 外部题库只认文字，带图去问纯属浪费一次请求。
    if cfg.get("upstream_enabled", True) and not image_urls:
        upstream = query_upstream(title, options, declared_type)
        if upstream and upstream.get("answer"):
            normalized = to_internal(upstream["answer"])
            item_id = -1
            if cfg.get("cache_ai_answer", True):
                item_id = db.upsert(
                    title, normalized, options, internal_type,
                    source=str(upstream.get("bank") or "upstream"),
                )
            return {
                "code": 1,
                "data": to_wire(normalized),
                "msg": f"来于{upstream.get('bank') or '外部题库'}",
                "source": "upstream",
                "bank": upstream.get("bank"),
                "id": item_id,
                "cached": bool(cfg.get("cache_ai_answer", True)),
            }

    # 第三层：AI 兜底。有图时走多模态。
    #
    # 注意超时预算：OCS 的连通性检查只等几百毫秒，如果这里同步调 AI
    # （要 2-4 秒），检查会超时并把题库标成「连接失败」。所以先看已经
    # 花了多久 —— 快超预算就立刻返回，AI 转后台补缓存。
    elapsed = time.monotonic() - started_at
    budget = float(cfg.get("ai_budget_seconds") or AI_BUDGET_SECONDS)
    if elapsed > budget and not image_urls:
        print(f"[QUERY] 已耗时 {elapsed:.2f}s 超过预算 {budget}s，"
              f"先返回未找到，AI 转后台补充")
        _background_ai_fill(title, options, internal_type, image_urls, wire_sep)
        return {
            "code": 0,
            "data": None,
            "msg": "题库未收录，正在后台查询，稍后再试",
            "source": "pending",
        }

    if image_urls:
        print(f"[QUERY] 调用多模态模型：{len(image_urls)} 张图")
        ai_answer = query_large_model_multimodal(
            title, options, internal_type, image_urls
        )
    else:
        print(f"[QUERY] 上游题库未命中，调用 AI")
        ai_answer = query_large_model(title, options, internal_type)
    print(f"[QUERY] AI 返回: {ai_answer!r}")

    # 入库前校验：错误、题干回显、答案格式与题型不匹配，都不缓存
    if (ai_answer and not is_error_answer(ai_answer)
            and not looks_like_echo(ai_answer, title)):
        normalized = to_internal(ai_answer)
        cacheable = ocs.answer_matches_type(normalized, options, declared_type)
        if not cacheable:
            print(f"[QUERY] AI 答案格式与题型不匹配，不入库: {normalized!r} "
                  f"type={declared_type!r}")
        item_id = -1
        if cfg.get("cache_ai_answer", True) and cacheable:
            item_id = db.upsert(
                title, normalized, options, internal_type, source="ai"
            )
        return {
            "code": 1,
            "data": to_wire(normalized),
            "msg": "AI回答",
            "source": "ai",
            "id": item_id,
            "cached": bool(cfg.get("cache_ai_answer", True)),
        }

    # 未找到：把原因放在 msg 里，OCS 的 handler 会展示给用户
    # 注意区分「模型拒绝作答」和「接口失败」——前者不是错误，只是没答上来
    is_refusal = bool(ai_answer) and not is_error_answer(ai_answer)
    return {
        "code": 0,
        "data": None,
        "msg": ai_answer if is_refusal else (ai_answer or "未找到答案"),
        "source": "none",
    }


def _read_params() -> dict[str, Any]:
    """从 GET 查询参数或 POST JSON 请求体里取参数。

    OCS 生成的配置默认用 POST（图片是 base64，GET 拼 URL 会超长），
    所以要同时支持两种方式。GET 的查询参数优先级更高，
    方便手动测试时覆盖。
    """
    params: dict[str, Any] = {}
    if request.method == "POST":
        body = request.get_json(silent=True)
        if isinstance(body, dict):
            params.update(body)
    for key, value in request.args.items():
        params[key] = value
    return params


@bp.route("/query", methods=["GET", "POST", "HEAD"])
def search_answer():
    # 限流（默认关闭，rate_limit>0 时启用）。公网部署防扫描/滥用。
    limited = check_rate_limit(get_config())
    if limited is not None:
        return limited

    raw_params = _read_params()

    def text(key: str) -> str:
        value = raw_params.get(key)
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        # images 等字段可能是数组/对象，原样保留给日志用
        return json.dumps(value, ensure_ascii=False)

    title = text("title").strip()
    options = text("options")
    declared_type = text("type")
    # raw=1 时原样返回存储层的 ### 分隔符，不做转换
    raw_mode = text("raw") in ("1", "true", "yes")
    verbose = text("verbose") == "1"

    # OCS 新版协议会带 images 参数（图片题）。
    # 有图时走多模态模型（前提是配置的模型支持图片输入）；无图时是纯文本路径。
    image_urls = parse_images(text("images"))

    # ---- 连通性探测 ----
    #
    # OCS 的题库列表会给每个题库发一次探测（见脚本源码 probeAnswerer）：
    #   HEAD <url>?t=<时间戳>
    # 不带 title、不带任何业务参数，只加一个破缓存的 t。
    # 如果这里因为「缺少题目参数」返回 400，OCS 就会把题库标成
    # 「连接失败（400）」—— 这正是之前一直踩的坑。
    #
    # 而且 HEAD 被拒（405/501）时 OCS 会退回 GET，同样不带 title，
    # 所以两种方法、不带 title 时都必须返回 200。
    #
    # 真正的查询缺 title 才报错（那说明调用方写错了）。
    if not title and not image_urls:
        return _envelope({
            "code": 0,
            "data": None,
            "msg": "ok",
            "source": "probe",
        })

    # 健康检查探针：不查库、不调 AI
    if title == HEALTH_PROBE_TITLE:
        return _envelope({"code": 0, "data": None, "msg": "ok", "source": "health"})

    cfg = get_config()
    # OCS 传英文题型，存储层用中文；两处转换都收敛在这里
    internal_type = ocs.to_zh(declared_type)
    wire_sep = str(cfg.get("import_separator") or "#")

    def to_wire(answer: str) -> str:
        """存储层答案 -> 送给 OCS 的答案。

        两步：
          1. 换分隔符（### -> 配置的分隔符）
          2. **对齐到实际选项原文** —— OCS 靠 Dice 相似度（阈值 0.6）把答案
             匹配到页面选项，简称匹配不上全称：
               答案「《兵役法》」vs 选项「《中华人民共和国兵役法》」相似度仅 0.364
             对齐后 OCS 才能精确命中。

        raw=1 时跳过两步，返回原始存储格式（排障用）。
        """
        if raw_mode:
            return answer
        # 顺序不能反：align_answer_to_options 按 ### 拆段，
        # 先把 ### 换成 # 再对齐，多段答案会被当成一整段，对齐直接失效。
        # 所以先按存储格式对齐，再转成发送格式。
        aligned = ocs.align_answer_to_options(answer, options)
        return ocs.to_wire_answer(aligned, wire_sep)

    started_at = time.monotonic()

    # OCS 的连通性检查：带图 + 固定测试题。只查缓存、秒回，
    # 不触发言溪/AI —— 否则必然超过 OCS 的 ~390ms 等待窗口而报连接失败。
    is_probe = bool(image_urls) and title in PROBE_TITLES
    if is_probe:
        print(f"[QUERY] 识别为 OCS 连接检查，仅查缓存快速返回")

    if image_urls and not is_probe:
        print(f"[QUERY] 图片题：{len(image_urls)} 张图，"
              f"title={title[:40]!r}")

    try:
        cached = db.get_by_question(title)
        if cached and cached.get("answer"):
            # 缓存校验：答案格式必须和题型匹配。
            #
            # 历史遗留的脏数据（比如言溪返回的『1、防护系统』被当成单选答案、
            # 或者只有字母没有选项）会导致 OCS 提示「答案和选项不匹配」。
            # 这种时候不能直接返回，要重新问 AI 拿正确答案。
            if ocs.answer_matches_type(
                cached["answer"], options or cached.get("options"), declared_type
            ):
                payload: dict[str, Any] = {
                    "code": 1,
                    "data": to_wire(cached["answer"]),
                    "msg": "来于本地数据库题库",
                    "source": cached.get("source") or "public",
                    "id": cached["id"],
                }
                if verbose:
                    payload["options"] = cached.get("options")
                    payload["type"] = cached.get("type")
                    payload["created_at"] = cached.get("created_at")
                db.log_query(
                    ocs_norm_key(title), "cache", True,
                    int((time.monotonic() - started_at) * 1000),
                )
                return _envelope(payload)

            print(f"[QUERY] 缓存答案与题型不匹配，重新提问: "
                  f"#{cached['id']} answer={cached['answer']!r} "
                  f"type={declared_type!r} options={str(options)[:40]!r}")

        if is_probe:
            # 探测请求不回落到外部依赖 —— 保证秒回
            return _envelope({
                "code": 0,
                "data": None,
                "msg": "ok",
                "source": "probe",
            })

        # 同题并发合并：OCS 刷题时同一道题经常同时来多个请求（多设备、
        # 页面并发、脚本重试）。走到这里说明缓存没接住，后面的外部题库
        # 竞速 + AI 兜底既慢又花钱 —— 用归一化题干做 key 合并成一次，
        # 其余请求等结果。缓存命中的路径在上面已经 return，不会进合并。
        #
        # 图片题不合并（key 为空直接透传）：图片 base64 不进归一化键，
        # 且多模态调用本来就更贵，错题之间不存在合并语义。
        def _resolve_uncached() -> dict[str, Any] | None:
            return _resolve_uncached_impl(
                cfg, title, options, declared_type, internal_type,
                wire_sep, image_urls, to_wire, started_at,
            )

        payload = coalesce_inflight(
            title if not image_urls else "",
            _resolve_uncached,
        )
        # 记录查询日志：命中率统计的数据源（health/probe 不经过这里）
        db.log_query(
            ocs_norm_key(title),
            str(payload.get("source") or "none"),
            int(payload.get("code") == 1),
            int((time.monotonic() - started_at) * 1000),
        )
        # payload 是 _envelope 要的形状；leader 抛异常时 coalesce 会原样
        # 向上抛，由下面的 except 统一兜底 —— 合并层不吞异常。
        return _envelope(payload)

    except Exception as exc:  # noqa: BLE001
        print(f"[QUERY] 失败: {exc}\n{traceback.format_exc()}")
        return _envelope({"code": -1, "data": None, "msg": f"查询失败: {exc}"}, 500)
