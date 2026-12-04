"""批量修复脏答案。

处理两类历史遗留数据：

1. **字母答案但没有选项** —— 早期导入只带了题干和字母，选项信息已丢失，
   无法映射，只能重新问 AI。

2. **答案格式与题型不匹配** —— 比如言溪返回的 `1、防护系统` 被当成单选答案。
   同样重新问。

默认 **dry-run**，只列出待修复项，确认后加 `--apply` 才真正写入。

用法:
    python tools/fix_answers.py --list                 # 只列出问题记录
    python tools/fix_answers.py --apply --limit 10     # 先修 10 条试试
    python tools/fix_answers.py --apply                # 全部修复
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from utils import db, ocs  # noqa: E402
from utils.aiAnwser import (  # noqa: E402
    is_error_answer, looks_like_echo, query_large_model,
)


def fetch_all(remote: str = "", token: str = "") -> list[dict[str, Any]]:
    """取出全部记录。remote 为空时读本地库，否则走远程 API。"""
    if not remote:
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT id, question, answer, options, type, source "
                "FROM question_answer ORDER BY id"
            ).fetchall()
        return [{k: row[k] for k in row.keys()} for row in rows]

    import requests

    headers = {"X-Admin-Token": token} if token else {}
    items: list[dict[str, Any]] = []
    page = 1
    while True:
        resp = requests.get(
            f"{remote.rstrip('/')}/api/questions",
            params={"page": page, "page_size": 200},
            headers=headers, timeout=60,
        )
        resp.raise_for_status()
        data = resp.json()["data"]
        items.extend(data["items"])
        if page >= data["pages"] or not data["items"]:
            break
        page += 1
    return items


def write_back(remote: str, token: str, item_id: int, answer: str,
               source: str) -> None:
    """把修复后的答案写回（本地库或远程 API）。"""
    if not remote:
        row = db.get_by_id(item_id)
        if row:
            db.update(item_id, answer=answer)
        return

    import requests

    headers = {"X-Admin-Token": token} if token else {}
    requests.put(
        f"{remote.rstrip('/')}/api/questions/{item_id}",
        json={"answer": answer},
        headers=headers, timeout=60,
    ).raise_for_status()


def find_bad(limit: int = 0, remote: str = "", token: str = "") -> list[dict[str, Any]]:
    """找出答案格式与题型不匹配的记录。"""
    bad: list[dict[str, Any]] = []
    for item in fetch_all(remote, token):
        if not ocs.answer_matches_type(
            item["answer"], item["options"], item["type"]
        ):
            bad.append(item)
        if limit and len(bad) >= limit:
            break
    return bad


def classify(item: dict[str, Any]) -> str:
    """给问题分个类，方便判断能不能自动修。"""
    options = ocs.split_options(item.get("options"))
    answer = str(item.get("answer") or "").strip()
    if not options:
        return "无选项（信息已丢失，需 AI 重答）"
    if len(answer) <= 2 and answer.isascii():
        return "答案是字母"
    return "答案与选项不匹配"


def fix_one(item: dict[str, Any], delay: float = 0.0) -> dict[str, Any]:
    """重新问 AI 并校验。返回结果描述，不写库。"""
    title = item["question"]
    options = item.get("options") or ""
    qtype = item.get("type") or ""

    answer = query_large_model(title, options, ocs.to_ocs(qtype) or qtype)
    if is_error_answer(answer) or looks_like_echo(answer, title):
        return {"ok": False, "reason": f"AI 未给出有效答案: {answer!r}"}

    normalized = ocs.to_internal_answer(answer)
    if not ocs.answer_matches_type(normalized, options, qtype):
        # 没选项信息时无法校验收选项，但仍要求不是纯字母
        if not options and not ocs.looks_like_option_content(normalized, options):
            return {"ok": False, "reason": f"新答案仍不合格: {normalized!r}"}

    if delay:
        time.sleep(delay)
    return {"ok": True, "answer": normalized}


def main() -> int:
    parser = argparse.ArgumentParser(description="批量修复格式不合格的答案")
    parser.add_argument("--apply", action="store_true", help="真正写入（默认只预览）")
    parser.add_argument("--limit", type=int, default=0, help="最多处理多少条")
    parser.add_argument("--delay", type=float, default=0.5, help="每次 AI 调用的间隔秒数")
    parser.add_argument("--source", default="ai-fix", help="修复后的来源标记")
    parser.add_argument("--base", default="", help="远程服务地址，留空则操作本地库")
    parser.add_argument("--token", default="", help="远程服务的 admin_token")
    args = parser.parse_args()

    if not args.base:
        db.init_database()
    bad = find_bad(limit=args.limit, remote=args.base, token=args.token)
    if not bad:
        print("没有发现格式不合格的答案。")
        return 0

    print(f"发现 {len(bad)} 条格式不合格的记录")
    print("=" * 70)
    for item in bad:
        print(f"  #{item['id']:<5} [{classify(item)}]")
        print(f"    题: {item['question'][:64]}")
        print(f"    答: {str(item['answer'])[:48]!r}  选项: {str(item['options'])[:40]!r}")
    print("=" * 70)

    if not args.apply:
        print("\n这是预览。确认无误后加 --apply 真正修复。")
        return 0

    print(f"\n开始修复（共 {len(bad)} 条）…\n")
    fixed = failed = 0
    for index, item in enumerate(bad, 1):
        try:
            result = fix_one(item, delay=args.delay)
        except Exception as exc:  # noqa: BLE001
            result = {"ok": False, "reason": str(exc)[:120]}

        if result["ok"]:
            write_back(args.base, args.token, item["id"],
                       result["answer"], args.source)
            fixed += 1
            print(f"  [{index}/{len(bad)}] ✓ #{item['id']} "
                  f"{item['answer']!r} -> {result['answer']!r}")
        else:
            failed += 1
            print(f"  [{index}/{len(bad)}] ✗ #{item['id']} {result['reason']}")

    print()
    print("=" * 70)
    print(f"完成：修复 {fixed} 条，失败 {failed} 条")
    print("=" * 70)

    # 复核
    remaining = find_bad(remote=args.base, token=args.token)
    print(f"复核：仍有 {len(remaining)} 条格式不合格")
    return 0


if __name__ == "__main__":
    sys.exit(main())
