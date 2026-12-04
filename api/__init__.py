"""蓝图注册。

注意：/api/query 所在蓝图**不挂鉴权**，其余管理蓝图各自挂。
不要把 check_token 提到这里统一挂，否则会把 OCS 查询接口一起锁死。
"""

from __future__ import annotations

from flask import Flask

from api.config_api import bp as config_bp
from api.questions import bp as questions_bp
from api.query import bp as query_bp

__all__ = ["register_blueprints"]


def register_blueprints(app: Flask) -> None:
    app.register_blueprint(query_bp)       # /api/query      —— 无鉴权
    app.register_blueprint(questions_bp)   # /api/questions  —— 有鉴权
    app.register_blueprint(config_bp)      # /api/config 等  —— 有鉴权
