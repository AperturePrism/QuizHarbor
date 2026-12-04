#!/usr/bin/env python3
"""验证自定义 base_url 与 native_params 开关。

需要一个 mock 端点在 --mock-port 上运行（tools/mock_openai.py）。
直接调用 utils.aiAnwser，不经过 Flask，聚焦配置->请求体构造这条链路。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests

from utils.aiAnwser import build_payload, parse_answer, test_connection
from utils.config import api_endpoint, update_config

PASS, FAIL = "\033[32m PASS \033[0m", "\033[31m FAIL \033[0m"
failures = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global failures
    if condition:
        print(f"[{PASS}] {name}")
    else:
        failures += 1
        print(f"[{FAIL}] {name}  {detail}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mock-port", type=int, default=5099)
    args = parser.parse_args()
    base = f"http://127.0.0.1:{args.mock_port}"

    try:
        requests.get(f"{base}/_received", timeout=3)
    except requests.exceptions.ConnectionError:
        print(f"mock 端点未启动，请先运行: python tools/mock_openai.py {args.mock_port}")
        return 2

    print("=" * 60)
    print("自定义 AI 接口 / native_params 行为测试")
    print("=" * 60)

    # --- 1. base_url 归一化 ---
    for given, expected in [
        (f"{base}/v1", f"{base}/v1/chat/completions"),
        (base, f"{base}/v1/chat/completions"),
        (f"{base}/v1/chat/completions", f"{base}/v1/chat/completions"),
        (f"{base}/v1/", f"{base}/v1/chat/completions"),
    ]:
        got = api_endpoint({"base_url": given})
        check(f"endpoint 归一化 {given} -> .../chat/completions", got == expected, got)

    # --- 2. 硅基流动模式：保留厂商扩展字段 ---
    cfg_native = {"model": "m", "max_tokens": 64, "temperature": 0.1,
                  "native_params": True}
    payload = build_payload("题目", "A/B", "单选", cfg_native)
    check("native_params=True 保留 top_k", "top_k" in payload, str(sorted(payload)))
    check("native_params=True 保留 response_format", "response_format" in payload)

    # --- 3. 标准 OpenAI 模式：剔除厂商扩展字段 ---
    cfg_clean = dict(cfg_native, native_params=False)
    payload = build_payload("题目", "A/B", "单选", cfg_clean)
    for field in ("top_k", "stop", "n", "response_format", "frequency_penalty"):
        check(f"native_params=False 剔除 {field}", field not in payload, str(sorted(payload)))
    check("native_params=False 仍保留 model/temperature",
          payload.get("model") == "m" and payload.get("temperature") == 0.1)
    check("消息体是标准 messages 结构",
          payload["messages"][0]["role"] == "user")

    # --- 4. 实际打请求：native 模式应被 mock 拒绝（证明字段真发出去了）---
    update_config({
        "base_url": f"{base}/v1", "api_key": "sk-test-1234567890",
        "model": "mock-model", "native_params": True, "max_retries": 1,
    }, persist=False)
    result = test_connection(title="native模式测试")
    check("native 模式请求确实带上了 top_k（mock 返回 400）",
          not result["ok"] and "400" in result["answer"], str(result["answer"])[:160])

    # --- 5. 切到标准模式，同一端点应成功 ---
    update_config({"native_params": False}, persist=False)
    result = test_connection(title="标准模式测试")
    check("native_params=False 后请求成功", result["ok"], str(result["answer"])[:160])
    check("返回答案被正确解析", "MOCK答案" in str(result["answer"]), str(result["answer"])[:160])
    check("endpoint 指向自定义 base_url",
          result["endpoint"] == f"{base}/v1/chat/completions", result["endpoint"])

    # --- 6. 确认 mock 侧收到的字段确实被剥掉了 ---
    received = requests.get(f"{base}/_received", timeout=3).json()
    leaked = {"top_k", "stop", "n", "response_format", "frequency_penalty"} & set(received)
    check("上游收到的请求体无厂商专有字段", not leaked, str(leaked))
    check("上游收到的 model 来自配置",
          received.get("model") == "mock-model", str(received.get("model")))

    # --- 7. 鉴权失败路径 ---
    update_config({"api_key": ""}, persist=False)
    result = test_connection(title="无key测试")
    check("空 api_key 时返回明确错误", not result["ok"] and "401" in result["answer"],
          str(result["answer"])[:160])

    # --- 8. 错误答案识别 ---
    check("parse_answer 处理纯 JSON", parse_answer('{"answer":"北京"}') == "北京")
    check("parse_answer 处理代码块包裹",
          parse_answer('```json\n{"answer":"北京"}\n```') == "北京")
    check("parse_answer 兼容拼写错误 anwser",
          parse_answer('{"anwser":"上海"}') == "上海")
    check("parse_answer 处理数组答案",
          parse_answer('{"answer":["A","B"]}') == "A###B")
    check("parse_answer 从混杂文本中提取",
          parse_answer('好的，答案是 {"answer":"对"} 以上') == "对")

    print("=" * 60)
    print("失败数:", failures)
    print("=" * 60)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
