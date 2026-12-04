"""API 蓝图共享工具：鉴权、响应构造、请求体解析。"""

from __future__ import annotations

import functools
import hmac
from typing import Any, Callable

from flask import Response, jsonify, request

from utils.config import api_endpoint, get_config

# 健康检查用的探针题目：命中后立即返回，不落库、不调用 AI
HEALTH_PROBE_TITLE = "__health__"

# 对外暴露给前端时打码的敏感字段
SECRET_KEYS = {"api_key", "admin_token", "yanxi_token"}

_MASK = "*" * 8


def mask_secret(value: Any) -> str:
    """打码密钥，保留首尾各 4 位便于辨认。"""
    text = str(value or "")
    if not text:
        return ""
    if len(text) <= 8:
        return "*" * len(text)
    return f"{text[:4]}{_MASK}{text[-4:]}"


def is_masked(value: Any) -> bool:
    """判断前端回传的是否是打码后的值（表示「不修改」）。"""
    return isinstance(value, str) and _MASK in value


def public_config() -> dict[str, Any]:
    """返回可安全下发给浏览器的配置。"""
    cfg = get_config()
    safe = {k: v for k, v in cfg.items() if not k.startswith("_")}
    for key in SECRET_KEYS:
        if key in safe:
            raw = str(safe.get(key) or "")
            safe[key] = mask_secret(raw)
            safe[f"{key}_set"] = bool(raw)
    safe["endpoint"] = api_endpoint(cfg)
    return safe


def check_token() -> Response | None:
    """校验管理 token。

    返回 401 响应表示拒绝，返回 None 表示放行。
    配置里 admin_token 为空时一律放行（未启用鉴权）。
    """
    expected = str(get_config().get("admin_token") or "")
    if not expected:
        return None

    supplied = (
        request.headers.get("X-Admin-Token")
        or request.headers.get("X-Auth-Token")
        or ""
    )
    if not supplied:
        auth = request.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            supplied = auth[7:].strip()
    if not supplied:
        supplied = request.args.get("token", "")
    if not supplied and request.is_json:
        body = request.get_json(silent=True) or {}
        if isinstance(body, dict):
            supplied = str(body.get("token") or "")

    if not supplied or not hmac.compare_digest(str(supplied), expected):
        return jsonify({"success": False, "error": "未授权：token 无效"}), 401
    return None


def require_token(view: Callable[..., Any]) -> Callable[..., Any]:
    """装饰器形式的管理接口鉴权。"""

    @functools.wraps(view)
    def wrapper(*args: Any, **kwargs: Any):
        denial = check_token()
        return denial if denial is not None else view(*args, **kwargs)

    return wrapper


def json_body() -> dict[str, Any]:
    """取 JSON 请求体，保证返回 dict（除非是列表，调用方自行处理）。"""
    body = request.get_json(silent=True)
    if body is None:
        return {}
    if isinstance(body, list):
        return {"items": body}
    if not isinstance(body, dict):
        return {}
    return body


def ok(data: Any = None, **extra: Any) -> Response:
    payload: dict[str, Any] = {"success": True}
    if data is not None:
        payload["data"] = data
    payload.update(extra)
    return jsonify(payload)


def fail(message: str, status: int = 400, **extra: Any) -> tuple[Response, int]:
    payload: dict[str, Any] = {"success": False, "error": message}
    payload.update(extra)
    return jsonify(payload), status
