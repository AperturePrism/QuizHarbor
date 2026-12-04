"""从其他题库 API 批量拉题。

支持两种用法：

1. **你有 key 的题库**（OCS 里配的其他题库服务）
   用它的接口逐条或批量查询，把结果灌进本地库。
   需要你自己确认对该服务的调用权限与对方的使用条款。

2. **本地服务自测**
   拿自己的 /api/query 跑一遍已知题目清单，验证链路。

设计要点：
- 强制速率限制，默认保守值，避免把对方服务打挂
- 断点续跑：已处理的题记录在 checkpoint 里
- 全量结果落盘 JSONL，失败项单独记录，便于重跑
- 不并发（默认 1 个 worker），要并发得显式开

用法：
    # 从本地题库导出待查题目清单
    python tools/pull_bank.py export-list --out questions.txt

    # 拉取（指定上游题库）
    python tools/pull_bank.py pull --list questions.txt \
        --url https://example.com/api/search --method get \
        --param title={title} --header "Authorization: Bearer xxx" \
        --rps 1.0 --out pulled.jsonl

    # 把拉到的结果导入本地库
    python tools/pull_bank.py push --file pulled.jsonl \
        --base http://127.0.0.1:5000 --token 你的token
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from utils import bank_adapters  # noqa: E402

CHECKPOINT_SUFFIX = ".checkpoint"


class RateLimiter:
    """简单的令牌桶限速，保证平均速率不超过 rps。"""

    def __init__(self, rps: float) -> None:
        self.interval = 0.0 if rps <= 0 else 1.0 / rps
        self._next = 0.0

    def wait(self) -> None:
        if self.interval <= 0:
            return
        now = time.monotonic()
        if now < self._next:
            time.sleep(self._next - now)
        self._next = max(now, self._next) + self.interval


def load_lines(path: Path) -> list[str]:
    if not path.exists():
        return []
    seen: set[str] = set()
    items: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if text and not text.startswith("#") and text not in seen:
            seen.add(text)
            items.append(text)
    return items


def load_checkpoint(path: Path) -> set[str]:
    cp = path.with_suffix(path.suffix + CHECKPOINT_SUFFIX)
    return set(load_lines(cp))


def append_checkpoint(path: Path, item: str) -> None:
    cp = path.with_suffix(path.suffix + CHECKPOINT_SUFFIX)
    with cp.open("a", encoding="utf-8") as handle:
        handle.write(item.replace("\n", " ") + "\n")


def cmd_export_list(args: argparse.Namespace) -> int:
    """从本地题库导出题目清单。"""
    from utils import db

    db.init_database()
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT question FROM question_answer ORDER BY id"
        ).fetchall()

    out = Path(args.out)
    out.write_text(
        "\n".join(r["question"] for r in rows) + ("\n" if rows else ""),
        encoding="utf-8",
    )
    print(f"已导出 {len(rows)} 条题目 -> {out}")
    return 0


def build_request(args: argparse.Namespace, title: str) -> tuple[str, dict[str, Any]]:
    """按模板拼出实际请求的 URL 与参数。"""
    url = args.url.replace("{title}", quote(title, safe=""))
    params: dict[str, Any] = {}
    for pair in args.param or []:
        if "=" not in pair:
            continue
        key, value = pair.split("=", 1)
        params[key] = value.replace("{title}", title)
    return url, params


def extract_answer(body: Any, args: argparse.Namespace) -> dict[str, Any] | None:
    """用适配器从响应里提取答案。

    返回 {"answer":..., "matched_question":..., ...} 或 None（没答上来）。
    各家的差异（未收录时的假答案、多选答案里的换行等）都在适配器里处理。
    """
    if args.jsonpath:
        node: Any = body
        for part in args.jsonpath.split("."):
            if isinstance(node, dict) and part in node:
                node = node[part]
            elif isinstance(node, list) and part.isdigit() and int(node) < len(node):
                node = node[int(part)]
            else:
                return None
        if isinstance(node, list):
            node = "###".join(str(x) for x in node)
        if node in (None, ""):
            return None
        answer = bank_adapters.clean_answer(node)
        return {"answer": answer, "matched_question": ""} if answer else None

    adapter = bank_adapters.get(args.adapter or bank_adapters.guess(args.url))
    return adapter(body)


def cmd_pull(args: argparse.Namespace) -> int:
    """向上游题库批量查询。"""
    titles = load_lines(Path(args.list))
    if not titles:
        print(f"题目清单为空或不存在: {args.list}")
        return 2

    done = load_checkpoint(Path(args.out)) if args.resume else set()
    if done:
        print(f"断点续跑：跳过已处理的 {len(done)} 条")

    headers = {}
    for pair in args.header or []:
        if ":" in pair:
            key, value = pair.split(":", 1)
            headers[key.strip()] = value.strip()

    limiter = RateLimiter(args.rps)
    out_path = Path(args.out)
    stats = {"ok": 0, "miss": 0, "fail": 0, "skip": 0}
    started = time.time()

    print(f"开始拉取 {len(titles)} 条题目")
    print(f"  上游: {args.url}")
    print(f"  速率: {args.rps} req/s（每个请求间隔 {1/args.rps:.2f}s）" if args.rps > 0
          else "  速率: 不限速")
    print(f"  输出: {out_path}")
    print()

    with out_path.open("a", encoding="utf-8") as sink:
        for index, title in enumerate(titles, 1):
            if title in done:
                stats["skip"] += 1
                continue

            limiter.wait()
            url, params = build_request(args, title)
            record: dict[str, Any] = {"question": title}

            try:
                kwargs: dict[str, Any] = {"headers": headers, "timeout": args.timeout}
                if args.method.lower() == "post":
                    kwargs["json"] = params
                else:
                    kwargs["params"] = params

                response = requests.request(args.method.upper(), url, **kwargs)

                if response.status_code == 429:
                    retry_after = float(response.headers.get("Retry-After", 5))
                    print(f"  [{index}/{len(titles)}] 被限流，等待 {retry_after}s")
                    time.sleep(retry_after)
                    record.update({"error": "rate-limited", "status": 429})
                    stats["fail"] += 1
                elif response.status_code >= 400:
                    record.update({
                        "error": f"HTTP {response.status_code}",
                        "status": response.status_code,
                        "body": response.text[:500],
                    })
                    stats["fail"] += 1
                else:
                    try:
                        body = response.json()
                    except ValueError:
                        body = response.text

                    extracted = extract_answer(body, args)
                    if extracted and extracted.get("answer"):
                        record["answer"] = extracted["answer"]
                        record["source"] = args.source
                        # 题库返回的规范题干，比我们提问的写法更适合入库
                        matched = extracted.get("matched_question")
                        if matched and matched != title:
                            record["matched_question"] = matched
                        for key in ("times", "from_ai"):
                            if key in extracted:
                                record[key] = extracted[key]
                        stats["ok"] += 1
                    else:
                        record["error"] = "题库未收录"
                        stats["miss"] += 1

            except requests.exceptions.RequestException as exc:
                record["error"] = str(exc)[:300]
                stats["fail"] += 1

            sink.write(json.dumps(record, ensure_ascii=False) + "\n")
            sink.flush()
            append_checkpoint(out_path, title)

            if args.verbose or index % args.log_every == 0:
                mark = "✓" if record.get("answer") else "✗"
                detail = record.get("answer") or record.get("error", "")
                print(f"  [{index}/{len(titles)}] {mark} {title[:34]!r} -> {str(detail)[:44]}")

            if args.limit and index >= args.limit:
                print(f"\n已达 --limit {args.limit}，停止")
                break

    elapsed = time.time() - started
    rate = len(titles) / elapsed if elapsed > 0 else 0
    print()
    print("=" * 56)
    print(f"完成：成功 {stats['ok']} | 未找到 {stats['miss']} | "
          f"失败 {stats['fail']} | 跳过 {stats['skip']}")
    print(f"耗时 {elapsed:.1f}s（平均 {rate:.2f} 题/秒）")
    print(f"结果已写入 {out_path}")
    print("=" * 56)
    return 0


def cmd_push(args: argparse.Namespace) -> int:
    """把拉取结果导入本地题库。"""
    path = Path(args.file)
    if not path.exists():
        print(f"文件不存在: {path}")
        return 2

    items: list[dict[str, Any]] = []
    skipped = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            skipped += 1
            continue
        if record.get("answer"):
            items.append({
                "question": record["question"],
                "answer": record["answer"],
                "options": record.get("options", ""),
                "type": record.get("type", ""),
                "source": record.get("source", args.source),
            })
        else:
            skipped += 1

    if not items:
        print(f"没有可导入的有效记录（跳过 {skipped} 条）")
        return 2

    headers = {"X-Admin-Token": args.token} if args.token else {}
    base = args.base.rstrip("/")

    print(f"准备导入 {len(items)} 条（跳过 {skipped} 条无答案的）")
    # 分批，避免单个请求过大
    total = {"added": 0, "updated": 0, "skipped": 0}
    for start in range(0, len(items), args.batch):
        chunk = items[start:start + args.batch]
        try:
            response = requests.post(
                f"{base}/api/questions/import/commit",
                json={"items": chunk, "source": args.source,
                      "overwrite": not args.no_overwrite},
                headers=headers,
                timeout=120,
            )
        except requests.exceptions.RequestException as exc:
            print(f"  第 {start // args.batch + 1} 批失败: {exc}")
            continue

        if response.status_code != 200:
            print(f"  第 {start // args.batch + 1} 批失败: HTTP {response.status_code} "
                  f"{response.text[:200]}")
            continue

        data = response.json().get("data", {})
        for key in total:
            total[key] += data.get(key, 0)
        print(f"  第 {start // args.batch + 1} 批: 新增 {data.get('added', 0)} "
              f"更新 {data.get('updated', 0)} 跳过 {data.get('skipped', 0)}")

    print()
    print(f"导入完成：新增 {total['added']} | 更新 {total['updated']} | "
          f"跳过 {total['skipped']}")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    """对本地服务跑一遍题目清单，统计命中率。"""
    titles = load_lines(Path(args.list))
    if not titles:
        print("题目清单为空")
        return 2

    base = args.base.rstrip("/")
    limiter = RateLimiter(args.rps)
    hit = miss = fail = 0
    cache_used = 0

    print(f"验证 {len(titles)} 条题目 -> {base}/api/query")
    print()
    started = time.time()

    for index, title in enumerate(titles, 1):
        limiter.wait()
        try:
            response = requests.get(
                f"{base}/api/query",
                params={"title": title, "type": args.type},
                timeout=args.timeout,
            )
            body = response.json()
            if body.get("code") == 1:
                hit += 1
                if body.get("source") not in ("ai", None):
                    cache_used += 1
                if args.verbose:
                    print(f"  [{index}] ✓ {title[:34]!r} -> {body.get('answer')!r}")
            else:
                miss += 1
                if args.verbose:
                    print(f"  [{index}] ✗ {title[:34]!r} -> {body.get('msg')}")
        except Exception as exc:  # noqa: BLE001
            fail += 1
            if args.verbose:
                print(f"  [{index}] ! {title[:34]!r} -> {exc}")

        if index % args.log_every == 0:
            print(f"  [{index}/{len(titles)}] 命中 {hit} 未中 {miss} 失败 {fail}")

    elapsed = time.time() - started
    print()
    print("=" * 56)
    total = hit + miss
    print(f"命中 {hit} / {total} = {hit / total * 100:.1f}%" if total else "无数据")
    print(f"  其中本地缓存命中 {cache_used}（未触发 AI）")
    print(f"  未命中 {miss}  失败 {fail}")
    print(f"耗时 {elapsed:.1f}s")
    print("=" * 56)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="从其他题库批量拉题 / 导入 / 验证",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_export = sub.add_parser("export-list", help="导出本地题库的题目清单")
    p_export.add_argument("--out", default="questions.txt")

    p_pull = sub.add_parser("pull", help="向上游题库批量查询")
    p_pull.add_argument("--list", required=True, help="题目清单文件")
    p_pull.add_argument("--out", default="pulled.jsonl", help="结果输出（JSONL，可续跑）")
    p_pull.add_argument("--url", required=True, help="上游接口地址，可含 {title} 占位")
    p_pull.add_argument("--method", default="get", choices=["get", "post"])
    p_pull.add_argument("--param", action="append",
                        help="请求参数 key=value，值可含 {title}，可重复")
    p_pull.add_argument("--header", action="append",
                        help='请求头 "Key: Value"，可重复')
    p_pull.add_argument("--jsonpath", default="",
                        help="答案字段路径，如 data.answer；留空则用适配器自动解析")
    p_pull.add_argument("--adapter", default="", choices=["", "yanxi", "ocs", "generic"],
                        help="题库适配器；留空则按 URL 自动判断")
    p_pull.add_argument("--source", default="pulled", help="写入本地库时的来源标记")
    p_pull.add_argument("--rps", type=float, default=1.0,
                        help="每秒请求数上限，默认 1.0；0 表示不限速")
    p_pull.add_argument("--timeout", type=float, default=20)
    p_pull.add_argument("--limit", type=int, default=0, help="最多处理多少条，0 为不限")
    p_pull.add_argument("--resume", action="store_true", default=True)
    p_pull.add_argument("--no-resume", dest="resume", action="store_false")
    p_pull.add_argument("--verbose", action="store_true")
    p_pull.add_argument("--log-every", type=int, default=20)

    p_push = sub.add_parser("push", help="把拉取结果导入本地题库")
    p_push.add_argument("--file", required=True, help="pull 产生的 JSONL")
    p_push.add_argument("--base", default="http://127.0.0.1:5000")
    p_push.add_argument("--token", default="", help="admin_token")
    p_push.add_argument("--source", default="pulled")
    p_push.add_argument("--batch", type=int, default=500)
    p_push.add_argument("--no-overwrite", action="store_true",
                        help="已存在的题目跳过而不覆盖")

    p_verify = sub.add_parser("verify", help="对本地服务验证命中率")
    p_verify.add_argument("--list", required=True)
    p_verify.add_argument("--base", default="http://127.0.0.1:5000")
    p_verify.add_argument("--type", default="")
    p_verify.add_argument("--rps", type=float, default=5.0)
    p_verify.add_argument("--timeout", type=float, default=60)
    p_verify.add_argument("--verbose", action="store_true")
    p_verify.add_argument("--log-every", type=int, default=25)

    args = parser.parse_args()
    handlers = {
        "export-list": cmd_export_list,
        "pull": cmd_pull,
        "push": cmd_push,
        "verify": cmd_verify,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
