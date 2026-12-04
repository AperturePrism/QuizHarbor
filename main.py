"""OCS 题库服务入口。

Flask 应用装配 + 启动打印。各接口实现在 api/ 包下：
  api/query.py        /api/query      —— OCS 脚本调用（无鉴权）
  api/questions.py    /api/questions  —— 题库 CRUD / 导入导出（有鉴权）
  api/config_api.py   /api/config 等  —— 配置、统计、OCS 对接（有鉴权）

本地运行: python main.py
生产部署: waitress-serve --call --host 0.0.0.0 --port 5000 main:create_app
"""

from __future__ import annotations

import json
from typing import Any

from flask import Flask, Response, jsonify, render_template, send_from_directory

from api import register_blueprints
from api.common import HEALTH_PROBE_TITLE  # noqa: F401  供 healthcheck 引用
from utils import backup, db, ocs
from utils.config import PROJECT_ROOT, api_endpoint, asset_version, get_config

WEBUI_DIR = PROJECT_ROOT / "webui"

# 前端静态资源版本号：按前端文件 mtime 自动计算（见 utils.config.asset_version）。
# 手改版本号太容易忘，忘了的症状是「改了前端但浏览器还用旧文件」。
APP_VERSION = asset_version()


def register_webui(app: Flask) -> None:
    @app.route("/")
    def index():
        if not get_config().get("webui_enabled", True):
            return jsonify({"success": False, "error": "WebUI 已禁用"}), 404
        return render_template("index.html", version=APP_VERSION)

    @app.route("/favicon.ico")
    def favicon():
        return send_from_directory(
            WEBUI_DIR / "static", "favicon.svg", mimetype="image/svg+xml"
        )

    @app.after_request
    def _headers(response: Response):
        # HTML 不缓存，静态资源按版本号缓存
        if response.mimetype == "text/html":
            response.headers["Cache-Control"] = "no-store"
        return response


def create_app() -> Flask:
    app = Flask(
        __name__,
        template_folder=str(WEBUI_DIR / "templates"),
        static_folder=str(WEBUI_DIR / "static"),
        static_url_path="/static",
    )
    app.config["JSON_AS_ASCII"] = False
    app.json.ensure_ascii = False
    # 上传上限，超出时 Flask 返回 413
    app.config["MAX_CONTENT_LENGTH"] = int(
        get_config().get("import_max_bytes") or 20 * 1024 * 1024
    ) + 1024 * 1024

    db.init_database()
    # 查询日志保留 30 天，启动时顺手清一次（查询量大时靠这个兜底）
    pruned = db.prune_query_log(30)
    if pruned:
        print(f"[DB] 清理了 {pruned} 条过期查询日志")
    # 自动备份：启动时先兜一份，此后每 24h 一次（守护线程，失败不影响服务）
    backup.start_backup_daemon()
    register_blueprints(app)
    register_webui(app)
    return app


def build_ocs_config(url: str, name: str = "", homepage: str = "",
                     include_token: bool = False) -> dict[str, Any]:
    """组装 OCS 的 AnswererWrapper（数组）。"""
    cfg = get_config()
    token = str(cfg.get("admin_token") or "") if include_token else ""
    return ocs.build_answerer_wrapper(
        name=name or str(cfg.get("ocs_bank_name") or "OCS 题库（自建）"),
        url=url,
        homepage=homepage or str(cfg.get("ocs_homepage") or ""),
        token=token,
        transport="GM_xmlhttpRequest",
    )


def print_api_config(host: str, port: int) -> None:
    """打印启动信息与可直接复制的 OCS 题库配置。"""
    cfg = get_config()
    display_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host

    public = str(cfg.get("ocs_public_url") or "").strip()
    lan_url = f"http://{display_host}:{port}/api/query"
    url = f"{public.rstrip('/')}/api/query" if public else lan_url

    wrapper = build_ocs_config(
        url=url, include_token=bool(cfg.get("ocs_protect_query"))
    )

    print("\n" + "=" * 62)
    print("  OCS 题库配置（复制下面整段到 OCS 的「题库配置」里）")
    print("=" * 62)
    print(json.dumps([wrapper], ensure_ascii=False, indent=2))

    hostname = ocs.hostname_of(url)
    if hostname:
        print("\n  如脚本请求被拦截，请在脚本头部元信息里加上：")
        print(f"      // @connect {hostname}")

    print("\n" + "=" * 62)
    print("  服务信息")
    print("=" * 62)
    print(f"  查询接口 : http://{display_host}:{port}/api/query")
    print(f"  WebUI    : http://{display_host}:{port}/")
    print(f"  上游接口 : {api_endpoint(cfg)}")
    print(f"  模型     : {cfg['model']}  (native_params={cfg.get('native_params')})")
    print(f"  分隔符   : {cfg.get('import_separator')}  (存储层固定用 ###)")

    if not public and host in ("0.0.0.0", "::"):
        print()
        print("  ⚠ 注意：上面的 URL 是 127.0.0.1，对 OCS 脚本无效！")
        print("    脚本运行在你自己浏览器的机器上，请改用本机在局域网的地址，")
        print("    或在「配置」页把 ocs_public_url 设成 http://<本机IP>:%d" % port)

    if str(cfg.get("admin_token") or ""):
        print("\n  管理面板 : 需要 token（WebUI 首屏输入）")
    else:
        print("\n  管理面板 : ⚠ 未设置 admin_token，管理接口无鉴权！")
    print()


if __name__ == "__main__":
    app = create_app()
    cfg = get_config()
    host = cfg["host"]
    port = int(cfg["port"])
    print_api_config(host, port)
    # use_reloader 关闭，避免启动信息打印两次
    app.run(host=host, port=port, debug=True, use_reloader=False)
