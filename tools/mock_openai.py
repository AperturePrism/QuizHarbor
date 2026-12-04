"""本地 mock OpenAI 兼容端点，用于验证 base_url 自定义与 native_params 行为。

运行: python tools/mock_openai.py [port]
"""

from __future__ import annotations

import json
import sys

from flask import Flask, jsonify, request

app = Flask(__name__)

# OpenAI 官方风格端点会拒绝的厂商扩展字段
NON_STANDARD = {"top_k", "stop", "n", "response_format", "frequency_penalty"}
RECEIVED: list[dict] = []


@app.route("/v1/chat/completions", methods=["POST"])
def chat():
    payload = request.get_json(force=True)
    RECEIVED.append(payload)

    rejected = NON_STANDARD & set(payload)
    if rejected:
        return jsonify({
            "error": {
                "message": f"Unrecognized request argument supplied: {', '.join(sorted(rejected))}",
                "type": "invalid_request_error",
            }
        }), 400

    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer ") or len(auth) < 15:
        return jsonify({"error": {"message": "Incorrect API key provided"}}), 401

    user_content = payload["messages"][0]["content"]
    # 回显收到的题目标题，便于断言
    title = ""
    start = user_content.find('{"问题"')
    if start != -1:
        try:
            title = json.loads(user_content[start:])["问题"]
        except (json.JSONDecodeError, KeyError):
            pass

    return jsonify({
        "id": "chatcmpl-mock",
        "object": "chat.completion",
        "model": payload["model"],
        "choices": [{
            "index": 0,
            "message": {
                "role": "assistant",
                "content": json.dumps({"answer": f"MOCK答案:{title}"}, ensure_ascii=False),
            },
            "finish_reason": "stop",
        }],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    })


@app.route("/_received", methods=["GET"])
def received():
    """返回最近一次收到的请求体，供测试断言字段是否被剔除。"""
    return jsonify(RECEIVED[-1] if RECEIVED else {})


@app.route("/_reset", methods=["POST"])
def reset():
    RECEIVED.clear()
    return jsonify({"ok": True})


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 5099
    print(f"[mock] OpenAI 兼容端点监听 http://127.0.0.1:{port}/v1")
    app.run(host="127.0.0.1", port=port, debug=False, use_reloader=False)
