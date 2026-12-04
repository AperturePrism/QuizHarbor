"""配置加载 / 保存 / 热更新。

配置来源优先级：环境变量 > config.json > 内置默认值。
所有路径基于项目根目录锚定，保证从任意工作目录启动都能正确读写。
"""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# 数据目录：容器化部署时指向挂载卷（/data），本地开发时就是项目根目录。
# 通过 OCS_DATA_DIR 覆盖，保证配置与数据库在重建容器后不丢失。
_data_dir_env = os.environ.get("OCS_DATA_DIR", "").strip()
DATA_DIR = Path(_data_dir_env) if _data_dir_env else PROJECT_ROOT

DATA_DIR.mkdir(parents=True, exist_ok=True)

CONFIG_PATH = DATA_DIR / "config.json"
DB_PATH = DATA_DIR / "question_bank.db"

# 容器首次启动时用镜像内的默认配置初始化 /data/config.json
if not CONFIG_PATH.exists():
    _seed = PROJECT_ROOT / "config.json"
    if _seed.exists() and _seed.resolve() != CONFIG_PATH.resolve():
        try:
            CONFIG_PATH.write_text(_seed.read_text(encoding="utf-8"), encoding="utf-8")
            print(f"[config] 已用默认配置初始化 {CONFIG_PATH}")
        except OSError as exc:
            print(f"[config] 初始化 {CONFIG_PATH} 失败: {exc}")

DEFAULTS: dict[str, Any] = {
    "host": "0.0.0.0",
    "port": 5000,
    "base_url": "https://api.siliconflow.cn/v1",
    "api_key": "",
    "model": "Qwen/QwQ-32B",
    # native_params=True 时原样发送 top_k/stop 等厂商专有字段。
    # 默认 False：多发一个上游不认识的字段会被拒（400），
    # 少发一个字段只是少个微调项，失败方向是安全的。
    "native_params": False,
    "temperature": 0.1,
    "max_tokens": 512,
    "timeout": 30,
    "max_retries": 3,
    # 非空时所有 /api 管理接口与 WebUI 需要携带该 token
    "admin_token": "",
    "cache_ai_answer": True,
    "webui_enabled": True,

    # ---- 外部题库兜底 ----
    # 本地缓存未命中时，按顺序问这些题库，拿到的答案会落库。
    # 空列表 = 关闭，直接走 AI。填法见 upstream.py 或 WebUI 配置页。
    "upstream_enabled": True,
    "upstream_timeout": 15,
    "upstream_banks": [],
    # 言溪的 token，属于凭据，单独放便于轮换
    "yanxi_token": "",
    # 送到 OCS 的多选答案分隔符（存储层固定用 ###）
    "import_separator": "#",
    # 单次导入的文件大小上限
    "import_max_bytes": 20 * 1024 * 1024,
    # OCS 配置生成器用的信息
    "ocs_bank_name": "OCS 题库（自建）",
    "ocs_homepage": "",
    # 留空时按浏览器访问的地址自动推断
    "ocs_public_url": "",
    # 是否给 /api/query 也加 token 校验（默认关闭，保持脚本可直接调用）
    "ocs_protect_query": False,
    "ui_theme": "dark",
}

# 环境变量名 -> 配置键
ENV_MAP = {
    "OCS_HOST": "host",
    "OCS_PORT": "port",
    "OCS_BASE_URL": "base_url",
    "OCS_API_KEY": "api_key",
    "OCS_MODEL": "model",
    "OCS_NATIVE_PARAMS": "native_params",
    "OCS_TEMPERATURE": "temperature",
    "OCS_MAX_TOKENS": "max_tokens",
    "OCS_TIMEOUT": "timeout",
    "OCS_MAX_RETRIES": "max_retries",
    "OCS_ADMIN_TOKEN": "admin_token",
    "OCS_CACHE_AI_ANSWER": "cache_ai_answer",
    "OCS_WEBUI_ENABLED": "webui_enabled",
    "OCS_IMPORT_SEPARATOR": "import_separator",
    "OCS_IMPORT_MAX_BYTES": "import_max_bytes",
    "OCS_BANK_NAME": "ocs_bank_name",
    "OCS_HOMEPAGE": "ocs_homepage",
    "OCS_PUBLIC_URL": "ocs_public_url",
    "OCS_PROTECT_QUERY": "ocs_protect_query",
    "OCS_UPSTREAM_ENABLED": "upstream_enabled",
    "OCS_UPSTREAM_TIMEOUT": "upstream_timeout",
    "OCS_YANXI_TOKEN": "yanxi_token",
}

_BOOL_KEYS = {
    "native_params", "cache_ai_answer", "webui_enabled", "ocs_protect_query",
    "upstream_enabled",
}
_INT_KEYS = {"port", "max_tokens", "timeout", "max_retries", "import_max_bytes",
             "upstream_timeout"}
_FLOAT_KEYS = {"temperature"}
# 结构化字段：必须保持原类型，不能走 str() 转换（否则列表会变成字符串）
_JSON_KEYS = {"upstream_banks"}

_lock = threading.RLock()
_cache: dict[str, Any] | None = None


def _coerce(key: str, value: Any) -> Any:
    """把来自 JSON 或环境变量的值转换成配置期望的类型。"""
    if value is None:
        return DEFAULTS.get(key)
    # 列表/字典类字段原样保留；也允许从 JSON 字符串解析（环境变量场景）
    if key in _JSON_KEYS:
        if isinstance(value, (list, dict)):
            return value
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
                if isinstance(parsed, (list, dict)):
                    return parsed
            except json.JSONDecodeError:
                pass
        return DEFAULTS.get(key)
    try:
        if key in _BOOL_KEYS:
            if isinstance(value, bool):
                return value
            return str(value).strip().lower() in {"1", "true", "yes", "on"}
        if key in _INT_KEYS:
            return int(value)
        if key in _FLOAT_KEYS:
            return float(value)
        if key == "port":
            return int(value)
        return str(value)
    except (TypeError, ValueError):
        return DEFAULTS.get(key)


def _load_from_disk() -> dict[str, Any]:
    config = dict(DEFAULTS)
    if CONFIG_PATH.exists():
        try:
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for key in DEFAULTS:
                    if key in raw:
                        config[key] = _coerce(key, raw[key])
                # 保留用户写入的未知字段，便于将来扩展不丢配置
                for key, value in raw.items():
                    if key not in DEFAULTS:
                        config[key] = value
        except (json.JSONDecodeError, OSError) as exc:
            print(f"[config] 读取 {CONFIG_PATH} 失败，使用默认值: {exc}")
    for env_key, config_key in ENV_MAP.items():
        # 空值不覆盖：`OCS_ADMIN_TOKEN=` 这种「变量存在但没填」很常见
        # （docker-compose 里写 `${OCS_ADMIN_TOKEN:-}` 就会出现），
        # 如果让它覆盖，config.json 里配好的 token 会被抹成空，管理接口直接裸奔。
        value = os.environ.get(env_key)
        if value is not None and value.strip() != "":
            config[config_key] = _coerce(config_key, value)
    return config


def get_config(refresh: bool = False) -> dict[str, Any]:
    """返回当前生效配置的副本。"""
    global _cache
    with _lock:
        if _cache is None or refresh:
            _cache = _load_from_disk()
        return dict(_cache)


def update_config(patch: dict[str, Any], persist: bool = True) -> dict[str, Any]:
    """合并配置补丁并落盘。空字符串的 api_key/admin_token 表示“显式清空”。"""
    global _cache
    with _lock:
        current = dict(_cache) if _cache is not None else _load_from_disk()
        for key, value in patch.items():
            if key in DEFAULTS:
                current[key] = _coerce(key, value)
            elif key.startswith("_"):
                continue  # 忽略内部字段
            else:
                current[key] = value
        _cache = current
        if persist:
            payload = {k: v for k, v in current.items() if not k.startswith("_")}
            tmp = CONFIG_PATH.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps(payload, ensure_ascii=False, indent=4) + "\n",
                encoding="utf-8",
            )
            tmp.replace(CONFIG_PATH)
        return dict(current)


def asset_version() -> str:
    """前端静态资源版本号，按文件 mtime 计算。

    浏览器会缓存 /static/*.js|css；改了前端就必须换版本号，
    否则用户拿到的还是旧文件（症状是「按钮点了没反应」这类
    看起来像 bug 的现象，实际是缓存）。

    放在 utils 里而不是 main.py：main 和 api 都要用，
    下沉一层可以避免循环导入。
    """
    import hashlib

    static_dir = PROJECT_ROOT / "webui" / "static"
    if not static_dir.exists():
        return "dev"
    digest = hashlib.md5()
    for path in sorted(static_dir.rglob("*")):
        if path.is_file() and path.suffix in (".js", ".css"):
            digest.update(path.name.encode())
            digest.update(str(int(path.stat().st_mtime)).encode())
    return digest.hexdigest()[:10]


def api_endpoint(config: dict[str, Any] | None = None) -> str:
    """把 base_url 归一化成 chat/completions 完整地址。

    容忍用户填 base、带 /v1、带 /v4（智谱）、或者直接填了完整 endpoint。
    """
    cfg = config or get_config()
    base = str(cfg.get("base_url") or "").strip().rstrip("/")
    if not base:
        base = str(DEFAULTS["base_url"]).rstrip("/")

    if base.endswith("/chat/completions"):
        return base

    # 已经带了版本段（/v1、/v4、/v1beta ...）就不要重复追加
    last_segment = base.rsplit("/", 1)[-1].lower()
    if re.fullmatch(r"v\d+[a-z0-9._-]*", last_segment):
        return f"{base}/chat/completions"

    return f"{base}/v1/chat/completions"
