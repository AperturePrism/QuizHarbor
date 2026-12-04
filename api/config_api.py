"""配置、统计与 OCS 对接配置接口。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from flask import Blueprint, request

from api.common import (
    check_token, fail, is_masked, json_body, mask_secret, ok, public_config,
    require_token,
)
from utils import db, ocs
from utils.aiAnwser import test_connection
from utils.upstream import (
    add_bank, delete_bank, list_banks, preview_bank, reorder_banks, test_upstream,
    update_bank,
)
from utils.config import api_endpoint, asset_version, get_config, update_config

APP_VERSION = asset_version()

bp = Blueprint("config_api", __name__, url_prefix="/api")


# 无需鉴权的路由：用 before_request 里判断，避免整组被 check_token 拦住
PUBLIC_ENDPOINTS = {"config_api.auth_status"}


@bp.before_request
def _guard():
    if request.endpoint in PUBLIC_ENDPOINTS:
        return None
    return check_token()


@bp.route("/auth", methods=["GET"])
def auth_status():
    """无需鉴权：告诉前端是否需要 token。

    前端首屏用它判断该显示登录门还是直接进管理台，
    避免用受保护接口去试探而留下一堆 401 报错。
    """
    cfg = get_config()
    return ok({
        "auth_required": bool(str(cfg.get("admin_token") or "")),
        "webui_enabled": bool(cfg.get("webui_enabled", True)),
        "version": APP_VERSION,
    })


# ---------------------------------------------------------------- 配置

@bp.route("/config", methods=["GET"])
def config_get():
    return ok(public_config())


@bp.route("/config", methods=["POST"])
def config_update():
    body = json_body()
    if not body:
        return fail("请求体必须是 JSON 对象")

    patch = {k: v for k, v in body.items() if k not in {"token", "endpoint"}}
    # 打码值原样回传表示「不修改」，直接丢弃
    for key in ("api_key", "admin_token", "yanxi_token"):
        if key in patch and is_masked(patch[key]):
            patch.pop(key)

    try:
        update_config(patch)
    except OSError as exc:
        return fail(f"配置写入失败: {exc}", 500)
    return ok(public_config(), msg="已保存并热更新")


@bp.route("/config/test", methods=["POST"])
def config_test():
    """诊断上游接口。无论成败都返回 200 + ok 标志，方便前端统一渲染。"""
    body = json_body()
    result = test_connection(
        title=body.get("title") or "1+1等于几",
        options=body.get("options") or "",
        question_type=body.get("type") or "填空",
    )
    return ok(result, ok=result["ok"])


# ---------------------------------------------------------------- 统计

@bp.route("/stats", methods=["GET"])
def stats():
    data = db.stats(days=request.args.get("range", 14))
    cfg = get_config()
    data["endpoint"] = api_endpoint(cfg)
    data["model"] = cfg["model"]
    data["native_params"] = bool(cfg.get("native_params"))
    # 查询命中率（近 7 天）：本地/上游/AI 各占多少、省了多少次 AI 调用
    data["query_stats"] = db.query_log_stats(days=7)
    return ok(data)


# ---------------------------------------------------------------- OCS 对接

def _lan_base_url() -> str:
    """推断浏览器可达的服务地址。

    直接用请求里的 Host —— 用户既然能用这个地址打开管理台，油猴脚本
    也就能访问同一个地址。比在服务端枚举网卡可靠得多（容器里枚举到
    的会是 docker 网桥地址）。
    """
    return f"{request.scheme}://{request.host}"


@bp.route("/ocs/config", methods=["GET"])
def ocs_config():
    """生成 OCS 题库配置（AnswererWrapper）。

    支持三种入口模式（用 ?mode= 或配置项 ocs_url_mode 指定）：
      lan    —— 只用局域网地址（推荐：OCS 与 NAS 同网段时最快）
      public —— 只用对外域名
      both   —— 两个都填，用 ### 连起来（局域网优先，域名兜底）
    """
    cfg = get_config()
    lan_base = _lan_base_url()
    public_base = str(cfg.get("ocs_public_url") or "").strip().rstrip("/")

    # 显式指定模式时完全按用户选择来 —— 不要自作主张降级，
    # 否则点了「域名」却没反应，很像按钮坏了。
    explicit = request.args.get("mode")
    configured = cfg.get("ocs_url_mode")
    mode = str(explicit or configured or "auto").lower()
    if explicit is None and mode not in ("lan", "public", "both"):
        # auto：只填了域名就用域名，否则用当前访问地址
        mode = "public" if public_base else "lan"

    lan_url = f"{lan_base}/api/query"
    public_url = f"{public_base}/api/query" if public_base else ""

    def wrapper_for(url: str, tag: str) -> dict[str, Any]:
        token = str(cfg.get("admin_token") or "")
        include = bool(cfg.get("ocs_protect_query")) and bool(token)
        w = ocs.build_answerer_wrapper(
            name=str(cfg.get("ocs_bank_name") or "OCS 题库（自建）"),
            url=url,
            homepage=str(cfg.get("ocs_homepage") or ""),
            token=token if include else "",
            transport="GM_xmlhttpRequest",
        )
        if tag:
            # 标出入口，OCS 题库列表里一眼能分清
            w["name"] = f"{w['name']}（{tag}）"
        return w

    if mode == "lan":
        urls = [(lan_url, "")]
    elif mode == "public":
        # 没配公网地址时退回局域网，但要说明，别让用户以为点了没反应
        urls = [(public_url or lan_url, "")]
    else:  # both
        # 两个地址相同时不重复填（重复会把同一个题库查两次）
        urls = [(lan_url, "局域网")]
        if public_url and public_url != lan_url:
            urls.append((public_url, "域名"))

    wrappers = [wrapper_for(u, t) for u, t in urls]

    host = ocs.hostname_of(urls[0][0])
    hosts = [ocs.hostname_of(u) for u, _ in urls]
    connect_lines = "\n".join(
        f"// @connect {h}" for h in dict.fromkeys(h for h in hosts if h)
    )

    return ok({
        "mode": mode,
        "requested_mode": str(explicit or configured or "auto").lower(),
        "fell_back": bool(explicit) and mode != str(explicit).lower(),
        "public_configured": bool(public_base),
        "url": urls[0][0],
        "base_url": lan_base if mode == "lan" else (public_base or lan_base),
        "host": host,
        "connect_directive": ocs.connect_directive(urls[0][0]),
        "userscript_meta": (
            f"{connect_lines}\n// @grant GM_xmlhttpRequest" if connect_lines else ""
        ),
        "admin_token_set": bool(str(cfg.get("admin_token") or "")),
        "token_included": bool(cfg.get("ocs_protect_query")),
        "variants": {
            "simple": wrappers[0],
            "verbose": ocs.build_answerer_wrapper(
                name=str(cfg.get("ocs_bank_name") or "OCS 题库（自建）"),
                url=urls[0][0],
                homepage=str(cfg.get("ocs_homepage") or ""),
                transport="GM_xmlhttpRequest",
                variant="verbose",
            ),
        },
        # 多个入口时给出拼接好的完整配置（### 分隔）
        "combined": "###".join(
            __import__("json").dumps([w], ensure_ascii=False, separators=(",", ":"))
            for w in wrappers
        ),
        "entries": [
            {"tag": t, "url": u, "host": ocs.hostname_of(u)} for u, t in urls
        ],
        "lan_url": lan_url,
        "public_url": public_url,
        "lan_base": lan_base,
        "separator": str(cfg.get("import_separator") or "#"),
        "type_language": "zh",
    })


@bp.route("/upstream/test", methods=["POST"])
def upstream_test():
    """逐个测试配置的外部题库，返回诊断信息。"""
    body = json_body()
    result = test_upstream(
        title=body.get("title") or "中华人民共和国的首都是哪里",
        options=body.get("options") or "",
        question_type=body.get("type") or "single",
    )
    any_ok = any(r["ok"] for r in result["results"])
    return ok(result, ok=any_ok)


@bp.route("/upstream/banks", methods=["GET"])
def upstream_banks():
    """列出所有外部题库定义与内置模板。"""
    data = list_banks()
    # token 以打码形式下发
    data["yanxi_token"] = mask_secret(data.get("yanxi_token"))
    return ok(data)


@bp.route("/upstream/banks", methods=["POST"])
def upstream_bank_add():
    """新增一个外部题库。

    可以只传内置题库的 id（如 {"id": "yanxi"}），也可以给完整的自定义定义。
    """
    body = json_body()
    if not body:
        return fail("请求体不能为空")
    try:
        created = add_bank(body)
    except ValueError as exc:
        return fail(str(exc))
    return ok(created, msg="已添加")


@bp.route("/upstream/banks/<bank_id>", methods=["PUT", "PATCH"])
def upstream_bank_update(bank_id: str):
    """修改一个外部题库。允许改 url / method / headers / body / adapter / enabled / name。"""
    body = json_body()
    if not body:
        return fail("请求体不能为空")
    try:
        updated = update_bank(bank_id, body)
    except KeyError:
        return fail(f"题库 {bank_id} 不存在", 404)
    except ValueError as exc:
        return fail(str(exc))
    return ok(updated, msg="已保存")


@bp.route("/upstream/banks/<bank_id>", methods=["DELETE"])
def upstream_bank_delete(bank_id: str):
    """删除一个外部题库。"""
    if not delete_bank(bank_id):
        return fail(f"题库 {bank_id} 不存在", 404)
    return ok({"deleted": bank_id}, msg="已删除")


@bp.route("/upstream/banks/order", methods=["POST"])
def upstream_bank_order():
    """按 id 列表重排查询顺序。"""
    order = json_body().get("order")
    if not isinstance(order, list):
        return fail("order 必须是 id 数组")
    reorder_banks([str(i) for i in order])
    return ok({"order": order}, msg="顺序已更新")


@bp.route("/upstream/preview", methods=["POST"])
def upstream_preview():
    """用尚未保存的配置试查一次，便于边改边测。"""
    body = json_body()
    bank = body.get("bank")
    if not isinstance(bank, dict):
        return fail("缺少 bank 定义")
    result = preview_bank(
        bank,
        title=body.get("title") or "中华人民共和国的首都是哪里",
        options=body.get("options") or "",
        question_type=body.get("type") or "single",
    )
    return ok(result, ok=result["ok"])


@bp.route("/ocs/self-test", methods=["GET", "POST"])
def ocs_self_test():
    """从服务端视角跑一次完整查询链路，用于排障。"""
    body = json_body() if request.method == "POST" else {}
    title = body.get("title") or request.args.get("title") or "1+1等于几"
    options = body.get("options") or request.args.get("options") or ""
    qtype = body.get("type") or request.args.get("type") or "completion"

    cached = db.get_by_question(title)
    cfg = get_config()
    wire_sep = str(cfg.get("import_separator") or "#")

    steps: list[dict[str, Any]] = [
        {"step": "接收请求", "ok": True,
         "detail": f"title={title!r} type={qtype!r}"},
        {"step": "题型转换", "ok": True,
         "detail": f"{qtype!r} -> {ocs.to_zh(qtype)!r}（存储层用中文）"},
    ]

    if cached:
        steps.append({"step": "缓存查询", "ok": True,
                      "detail": f"命中 #{cached['id']}，来源 {cached.get('source')}"})
        answer = ocs.to_wire_answer(cached["answer"], wire_sep)
        source = "cache"
    else:
        steps.append({"step": "缓存查询", "ok": True, "detail": "未命中，回落到 AI"})
        answer = None
        source = "ai"

    return ok({
        "title": title,
        "type": qtype,
        "internal_type": ocs.to_zh(qtype),
        "steps": steps,
        "cached": bool(cached),
        "answer": answer,
        "source": source,
        "wire_separator": wire_sep,
        "expected_handler_result": [None, answer] if answer else None,
    })


# ---------------------------------------------------------------- 备份管理

@bp.route("/backups", methods=["GET"])
def backups_list():
    from utils import backup
    return ok({"backups": backup.list_backups()})


@bp.route("/backups", methods=["POST"])
def backups_create():
    """手动触发一次备份。"""
    from utils import backup
    path = backup.create_backup(label="manual")
    if path is None:
        return fail("备份失败，详见服务端日志", 500)
    return ok({"name": path.name, "size": path.stat().st_size})


@bp.route("/backups/<path:name>", methods=["GET"])
def backups_download(name: str):
    from flask import send_from_directory
    from utils import backup
    safe = Path(name).name
    if not safe.startswith("question_bank.") or not safe.endswith(".db"):
        return fail("非法的备份文件名")
    return send_from_directory(backup.BACKUP_DIR, safe, as_attachment=True)


@bp.route("/backups/<path:name>/restore", methods=["POST"])
def backups_restore(name: str):
    """用备份覆盖当前库。需要下一次启动生效（SQLite 打开状态下覆盖，
    WAL 会重新对齐；运行中的连接仍指向旧 inode，重启后读到新库）。"""
    from utils import backup
    if not backup.restore_backup(name):
        return fail("备份不存在或文件名非法", 404)
    return ok({"restored": True, "note": "已恢复，重启服务后生效"})
