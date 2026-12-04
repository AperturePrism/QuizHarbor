"""SQLite 数据访问层。所有连接按请求创建/关闭，配合 WAL 提高并发读性能。"""

from __future__ import annotations

import csv
import io
import sqlite3
import threading
from contextlib import contextmanager
from typing import Any, Iterator

from utils.config import DB_PATH
from utils.normalize import normalize_question, similarity

_init_lock = threading.Lock()
_initialized = False

SCHEMA = """
CREATE TABLE IF NOT EXISTS question_answer (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    options TEXT,
    type TEXT,
    source TEXT DEFAULT 'manual',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_question_unique ON question_answer(question);
CREATE INDEX IF NOT EXISTS idx_created_at ON question_answer(created_at DESC);
CREATE TABLE IF NOT EXISTS app_meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS query_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    question_norm TEXT,
    source TEXT,              -- cache(本地命中) / upstream / ai / none / pending
    hit INTEGER,              -- 1 = 有答案, 0 = 没答上
    latency_ms INTEGER        -- 本次查询总耗时
);
CREATE INDEX IF NOT EXISTS idx_query_log_ts ON query_log(ts DESC);
"""

# question_norm 是归一化后的题干，用作跨平台匹配的查询键。
# 它单独建索引而不做唯一约束：同一道题可能因来源不同被存多次，
# 命中哪条由查询时的排序决定，而不是插入时被拦掉。
NORM_INDEX = (
    "CREATE INDEX IF NOT EXISTS idx_question_norm ON question_answer(question_norm)"
)

# 来源可信度。数字越大越可信，用于解决「AI 答案盖掉人工/导入的验证答案」。
# 这不是排序偏好，而是正确性约束：验证过的题库答案是确定的，
# 让一次模型调用把它覆盖掉，等于主动把正确率往下拽。
SOURCE_RANK = {"manual": 100, "import": 90}
SOURCE_RANK_DEFAULT = 10

_SOURCE_RANK_SQL = (
    "CASE source WHEN 'manual' THEN 100 WHEN 'import' THEN 90 ELSE 10 END"
)
_OLD_SOURCE_RANK_SQL = _SOURCE_RANK_SQL.replace("source", "question_answer.source", 1)
_NEW_SOURCE_RANK_SQL = _SOURCE_RANK_SQL.replace("source", "excluded.source", 1)


def source_rank(source: Any) -> int:
    """来源可信度（Python 侧版本，供测试与工具使用）。"""
    return SOURCE_RANK.get(str(source or "").strip(), SOURCE_RANK_DEFAULT)


# question_norm 的算法版本。归一化规则一改，旧库里的键就是老算法算出来的，
# 和新写入的记录对不上 —— 必须整体重算。用 meta 表记版本，避免每次启动
# 都全表重刷（几万条时那会拖慢启动）。
NORM_ALGO_VERSION = "2"


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=15000")
        yield conn
    finally:
        conn.close()


def init_database() -> None:
    """建表 + 补列（兼容旧库，旧库没有 source/updated_at 字段）。"""
    global _initialized
    with _init_lock:
        if _initialized:
            return
        with connect() as conn:
            conn.executescript(SCHEMA)
            existing = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(question_answer)")
            }
            if "source" not in existing:
                conn.execute(
                    "ALTER TABLE question_answer ADD COLUMN source TEXT DEFAULT 'manual'"
                )
            if "updated_at" not in existing:
                conn.execute(
                    "ALTER TABLE question_answer ADD COLUMN updated_at TIMESTAMP"
                )
                conn.execute(
                    "UPDATE question_answer SET updated_at = created_at "
                    "WHERE updated_at IS NULL"
                )

            # 归一化列：新增列要回填历史数据，否则老记录永远匹配不上
            added_norm = "question_norm" not in existing
            if added_norm:
                conn.execute(
                    "ALTER TABLE question_answer ADD COLUMN question_norm TEXT"
                )
            conn.commit()

            if added_norm:
                backfilled = backfill_norms(conn)
                if backfilled:
                    print(f"[DB] 已回填 {backfilled} 条记录的归一化题干")
                # 新库也要记版本号，否则下次启动会再全表重算一遍
                _meta_set(conn, "norm_algo_version", NORM_ALGO_VERSION)
                conn.commit()
            else:
                # 算法版本变了要整体重算，否则旧键和新键永远对不上
                refreshed = refresh_norms_if_stale(conn)
                if refreshed:
                    print(f"[DB] 归一化算法已更新，重算了 {refreshed} 条记录的题干键")

            conn.execute(NORM_INDEX)
            conn.commit()

            # FTS 全文索引：老库升级首次建表时，rebuild 对齐历史数据
            fts_existed = bool(
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' "
                    "AND name='question_fts'"
                ).fetchone()
            )
            _ensure_fts(conn)
            if not fts_existed:
                rebuild_fts(conn)
            conn.commit()
        _initialized = True
        print(f"[DB] 就绪: {DB_PATH}")


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {key: row[key] for key in row.keys()}


def _meta_get(conn: sqlite3.Connection, key: str) -> str:
    row = conn.execute("SELECT value FROM app_meta WHERE key = ?", (key,)).fetchone()
    return str(row["value"]) if row and row["value"] is not None else ""


def _meta_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO app_meta(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def refresh_norms_if_stale(conn: sqlite3.Connection) -> int:
    """归一化算法升级后，把全表的 question_norm 重算一遍。

    只在版本号不一致时执行一次。返回重算的行数。
    分批提交，避免大表一次性锁住数据库。
    """
    if _meta_get(conn, "norm_algo_version") == NORM_ALGO_VERSION:
        return 0

    total = 0
    last_id = 0
    batch = 500
    while True:
        rows = conn.execute(
            "SELECT id, question FROM question_answer WHERE id > ? "
            "ORDER BY id LIMIT ?",
            (last_id, batch),
        ).fetchall()
        if not rows:
            break
        conn.executemany(
            "UPDATE question_answer SET question_norm = ? WHERE id = ?",
            [(normalize_question(r["question"]), r["id"]) for r in rows],
        )
        conn.commit()
        last_id = int(rows[-1]["id"])
        total += len(rows)

    _meta_set(conn, "norm_algo_version", NORM_ALGO_VERSION)
    conn.commit()
    return total


def backfill_norms(conn: sqlite3.Connection, batch: int = 500) -> int:
    """为缺少 question_norm 的行补上归一化值。返回处理行数。

    分批处理，避免大题库一次性载入内存。
    """
    total = 0
    while True:
        rows = conn.execute(
            "SELECT id, question FROM question_answer "
            "WHERE question_norm IS NULL OR question_norm = '' LIMIT ?",
            (batch,),
        ).fetchall()
        if not rows:
            break
        conn.executemany(
            "UPDATE question_answer SET question_norm = ? WHERE id = ?",
            [(normalize_question(r["question"]), r["id"]) for r in rows],
        )
        conn.commit()
        total += len(rows)
        if len(rows) < batch:
            break
    return total


def find_duplicates(limit: int = 200) -> dict[str, Any]:
    """找出归一化题干相同的记录组。

    归一化会合并「【单选题】X」「1、X」「X？」这类写法，
    所以拉题或导入后可能出现多条实质上重复的记录，用这个查出来。
    """
    from utils.normalize import normalize_question

    with connect() as conn:
        rows = conn.execute(
            "SELECT id, question, answer, type, source, question_norm, created_at "
            "FROM question_answer ORDER BY id"
        ).fetchall()

    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        key = row["question_norm"] or normalize_question(row["question"])
        if not key:
            continue
        groups.setdefault(key, []).append(_row_to_dict(row))

    dupes = [
        {
            "normalized": key,
            "count": len(items),
            "items": items,
        }
        for key, items in groups.items()
        if len(items) > 1
    ]
    # 重复条数多的排前面
    dupes.sort(key=lambda g: g["count"], reverse=True)

    total_extra = sum(g["count"] - 1 for g in dupes)
    return {
        "groups": dupes[:limit],
        "group_count": len(dupes),
        "redundant_rows": total_extra,
    }


def merge_duplicates(keep: str = "newest") -> int:
    """合并归一化重复的记录，每组只保留一条。返回删除的行数。

    keep 决定保留哪条：
      newest —— 保留 id 最大的（通常是最近写入的，答案更新）
      oldest —— 保留 id 最小的（通常是人工录入的，质量更可信）
    """
    result = find_duplicates(limit=100000)
    to_delete: list[int] = []
    for group in result["groups"]:
        items = sorted(group["items"], key=lambda r: r["id"])
        keep_row = items[-1] if keep == "newest" else items[0]
        to_delete.extend(r["id"] for r in items if r["id"] != keep_row["id"])
    return delete_many(to_delete) if to_delete else 0


def get_by_question(question: str) -> dict[str, Any] | None:
    """按归一化题干查找。

    先精确匹配原始文本（最快且语义最准），未命中再用归一化键匹配，
    这样既保留原有行为，又能跨写法命中。
    """
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM question_answer WHERE question = ? ORDER BY id LIMIT 1",
            (question,),
        ).fetchone()
        if row:
            return _row_to_dict(row)

        key = normalize_question(question)
        if not key:
            return None
        row = conn.execute(
            "SELECT * FROM question_answer WHERE question_norm = ? "
            "ORDER BY id LIMIT 1",
            (key,),
        ).fetchone()
    return _row_to_dict(row) if row else None


def find_similar(question: str, limit: int = 10, threshold: float = 0.75
                 ) -> list[dict[str, Any]]:
    """模糊匹配：返回归一化题干相似度达标的记录。

    用于人工核对「这题是不是已经有了」，不参与自动答题主链路 ——
    模糊匹配有可能给出错误答案，不能拿来做自动作答。
    """
    key = normalize_question(question)
    if not key:
        return []

    hits: list[tuple[float, dict[str, Any]]] = []
    with connect() as conn:
        # 先用前缀粗筛，避免全表扫；再算精确相似度
        prefix = key[:4]
        rows = conn.execute(
            "SELECT * FROM question_answer WHERE question_norm LIKE ? LIMIT 2000",
            (prefix + "%",),
        ).fetchall()
        if not rows:
            rows = conn.execute(
                "SELECT * FROM question_answer LIMIT 2000"
            ).fetchall()

    for row in rows:
        score = similarity(key, row["question_norm"] or normalize_question(row["question"]))
        if score >= threshold:
            hits.append((score, _row_to_dict(row)))

    hits.sort(key=lambda pair: pair[0], reverse=True)
    return [{**item, "_similarity": round(score, 3)} for score, item in hits[:limit]]


def upsert(question: str, answer: str, options: str = "",
           question_type: str = "", source: str = "ai") -> int:
    """按 question 唯一键写入，存在则更新答案。返回记录 id。

    同时维护 question_norm，保证新写入的记录也能被归一化查询命中。

    **来源优先级**：低可信来源（AI）不覆盖高可信来源（manual / import）
    的答案。题库里验证过的答案是确定的，一次模型调用不该把它改掉 ——
    这正是「导入的 307 道标准答案被 AI 答案盖掉」的成因。
    高可信来源之间仍按后写覆盖（导入新数据、手工修正都应生效）。
    """
    norm = normalize_question(question)
    with connect() as conn:
        conn.execute(
            f"""
            INSERT INTO question_answer
                (question, answer, options, type, source, question_norm)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(question) DO UPDATE SET
                -- 低可信来源不覆盖高可信来源的答案（AI 不能改掉导入的验证答案）
                answer = CASE
                    WHEN ({_NEW_SOURCE_RANK_SQL}) >= ({_OLD_SOURCE_RANK_SQL})
                    THEN excluded.answer
                    ELSE question_answer.answer END,
                options = CASE
                    WHEN excluded.options != ''
                     AND ({_NEW_SOURCE_RANK_SQL}) >= ({_OLD_SOURCE_RANK_SQL})
                    THEN excluded.options
                    -- 高可信来源补上原本为空的选项（老库选项列是空的）
                    WHEN excluded.options != ''
                     AND COALESCE(question_answer.options, '') = ''
                    THEN excluded.options
                    ELSE question_answer.options END,
                type = CASE WHEN excluded.type != '' THEN excluded.type
                            ELSE question_answer.type END,
                source = CASE
                    WHEN ({_NEW_SOURCE_RANK_SQL}) >= ({_OLD_SOURCE_RANK_SQL})
                    THEN excluded.source
                    ELSE question_answer.source END,
                question_norm = excluded.question_norm,
                updated_at = CURRENT_TIMESTAMP
            """,
            (question, answer, options, question_type, source, norm),
        )
        conn.commit()
        row = conn.execute(
            "SELECT id FROM question_answer WHERE question = ?", (question,)
        ).fetchone()
    return int(row["id"]) if row else -1


def _to_int(value: Any, default: int, lo: int, hi: int) -> int:
    """把查询参数安全地转成范围内的整数。

    直接 int() 会让 page=abc 这类输入抛 ValueError 并变成 500。
    """
    try:
        return max(lo, min(hi, int(value)))
    except (TypeError, ValueError):
        return default


# 允许的排序字段 -> ORDER BY 子句。
# 用映射表而不是字符串白名单，既防注入又能处理 NULL 排序。
_ORDER_MAP: dict[str, str] = {
    "created_at DESC": "created_at DESC, id DESC",
    "created_at ASC": "created_at ASC, id ASC",
    "updated_at DESC": "COALESCE(updated_at, created_at) DESC, id DESC",
    "updated_at ASC": "COALESCE(updated_at, created_at) ASC, id ASC",
    "id DESC": "id DESC",
    "id ASC": "id ASC",
    "question ASC": "question ASC",
    "question DESC": "question DESC",
    "answer ASC": "answer ASC",
    "answer DESC": "answer DESC",
    "type ASC": "type ASC",
    "type DESC": "type DESC",
}

DEFAULT_ORDER = "created_at DESC"


# ---------------------------------------------------------------- FTS 全文搜索
#
# LIKE '%kw%' 无法用索引，题库上到几万条后搜索会明显变慢。
# FTS5 + trigram tokenizer 支持 >=3 字符的子串匹配（中文/英文都行）；
# <3 字符时回退 LIKE。FTS 表用触发器和主表保持同步，业务代码无感。

FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS question_fts USING fts5(
    question, answer,
    content='question_answer', content_rowid='id',
    tokenize='trigram'
);
CREATE TRIGGER IF NOT EXISTS fts_ai AFTER INSERT ON question_answer BEGIN
    INSERT INTO question_fts(rowid, question, answer)
    VALUES (new.id, new.question, new.answer);
END;
CREATE TRIGGER IF NOT EXISTS fts_ad AFTER DELETE ON question_answer BEGIN
    INSERT INTO question_fts(question_fts, rowid, question, answer)
    VALUES ('delete', old.id, old.question, old.answer);
END;
CREATE TRIGGER IF NOT EXISTS fts_au AFTER UPDATE OF question, answer
ON question_answer BEGIN
    INSERT INTO question_fts(question_fts, rowid, question, answer)
    VALUES ('delete', old.id, old.question, old.answer);
    INSERT INTO question_fts(rowid, question, answer)
    VALUES (new.id, new.question, new.answer);
END;
"""


def _ensure_fts(conn: sqlite3.Connection) -> None:
    """建 FTS 表与触发器（幂等，启动时和搜索前都可安全调用）。"""
    conn.executescript(FTS_SCHEMA)


def rebuild_fts(conn: sqlite3.Connection) -> None:
    """按主表现状重建 FTS 索引。

    用于两种场景：老库升级首次启用 FTS；索引与主表不一致时手工修复。
    content 表模式下 rebuild 是官方推荐的对齐方式，幂等。
    """
    conn.execute("INSERT INTO question_fts(question_fts) VALUES('rebuild')")


def _fts_match_query(keyword: str) -> str | None:
    """把用户关键词转成 FTS MATCH 表达式。

    trigram 要求连续 >=3 字符；含引号/通配符的关键词直接按短语处理。
    空串 / 全空白返回 None（调用方回退 LIKE 或跳过）。
    """
    text = str(keyword or "").strip()
    if len(text) < 3:
        return None
    # 转义双引号，按完整短语匹配（避免用户输入被当成 FTS 语法）
    return f'"{text.replace(chr(34), chr(34) * 2)}"'


def list_questions(keyword: str = "", source: str = "", qtype: str = "",
                   page: Any = 1, page_size: Any = 20,
                   order: str = DEFAULT_ORDER) -> dict[str, Any]:
    where, params = [], []
    if keyword:
        # >=3 字符走 FTS（rank 排序：越相关越靠前），否则 LIKE
        match = _fts_match_query(keyword)
        if match:
            where.append(
                "id IN (SELECT rowid FROM question_fts WHERE question_fts MATCH ?)"
            )
            params.append(match)
        else:
            where.append("(question LIKE ? OR answer LIKE ?)")
            params.extend([f"%{keyword}%", f"%{keyword}%"])
    if source:
        where.append("source = ?")
        params.append(source)
    if qtype:
        where.append("type = ?")
        params.append(qtype)
    clause = f"WHERE {' AND '.join(where)}" if where else ""

    order_by = _ORDER_MAP.get(order, _ORDER_MAP[DEFAULT_ORDER])

    page = _to_int(page, 1, 1, 10 ** 9)
    page_size = _to_int(page_size, 20, 1, 500)
    offset = (page - 1) * page_size

    with connect() as conn:
        _ensure_fts(conn)
        total = conn.execute(
            f"SELECT COUNT(*) AS c FROM question_answer {clause}", params
        ).fetchone()["c"]
        rows = conn.execute(
            f"SELECT * FROM question_answer {clause} ORDER BY {order_by} "
            f"LIMIT ? OFFSET ?",
            params + [page_size, offset],
        ).fetchall()
    return {
        "total": int(total),
        "page": page,
        "page_size": page_size,
        "pages": max(1, (int(total) + page_size - 1) // page_size),
        "items": [_row_to_dict(r) for r in rows],
    }


def count() -> int:
    with connect() as conn:
        return int(conn.execute("SELECT COUNT(*) AS c FROM question_answer").fetchone()["c"])


def distinct_types() -> list[dict[str, Any]]:
    """题库里出现过的题型及数量（给筛选下拉用）。"""
    with connect() as conn:
        rows = conn.execute(
            "SELECT COALESCE(type, '') AS type, COUNT(*) AS c "
            "FROM question_answer GROUP BY COALESCE(type, '') ORDER BY c DESC"
        ).fetchall()
    return [{"type": r["type"], "count": int(r["c"])} for r in rows]


def distinct_sources() -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT COALESCE(source, '') AS source, COUNT(*) AS c "
            "FROM question_answer GROUP BY COALESCE(source, '') ORDER BY c DESC"
        ).fetchall()
    return [{"source": r["source"], "count": int(r["c"])} for r in rows]


def iter_all(batch: int = 1000) -> Iterator[list[dict[str, Any]]]:
    """流式遍历全表，避免一次性把大题库读进内存。"""
    batch = max(1, min(10000, batch))
    last_id = 0
    while True:
        with connect() as conn:
            rows = conn.execute(
                "SELECT id, question, answer, options, type, source, created_at "
                "FROM question_answer WHERE id > ? ORDER BY id ASC LIMIT ?",
                (last_id, batch),
            ).fetchall()
        if not rows:
            return
        last_id = int(rows[-1]["id"])
        yield [_row_to_dict(r) for r in rows]
        if len(rows) < batch:
            return


def get_by_id(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM question_answer WHERE id = ?", (item_id,)
        ).fetchone()
    return _row_to_dict(row) if row else None


def update(item_id: int, question: str | None = None, answer: str | None = None,
           options: str | None = None, question_type: str | None = None) -> bool:
    fields, params = [], []
    for column, value in (
        ("question", question),
        ("answer", answer),
        ("options", options),
        ("type", question_type),
    ):
        if value is not None:
            fields.append(f"{column} = ?")
            params.append(value)
    if not fields:
        return False
    fields.append("updated_at = CURRENT_TIMESTAMP")
    params.append(item_id)
    with connect() as conn:
        cur = conn.execute(
            f"UPDATE question_answer SET {', '.join(fields)} WHERE id = ?", params
        )
        conn.commit()
        return cur.rowcount > 0


def delete(item_id: int) -> bool:
    with connect() as conn:
        cur = conn.execute("DELETE FROM question_answer WHERE id = ?", (item_id,))
        conn.commit()
        return cur.rowcount > 0


def delete_many(ids: list[int]) -> int:
    if not ids:
        return 0
    placeholders = ",".join("?" * len(ids))
    with connect() as conn:
        cur = conn.execute(
            f"DELETE FROM question_answer WHERE id IN ({placeholders})", ids
        )
        conn.commit()
        return cur.rowcount


def clear_all() -> int:
    with connect() as conn:
        cur = conn.execute("DELETE FROM question_answer")
        conn.execute("DELETE FROM sqlite_sequence WHERE name='question_answer'")
        conn.commit()
        return cur.rowcount


def stats(days: int = 14) -> dict[str, Any]:
    """题库统计。days 控制趋势图的天数。"""
    days = _to_int(days, 14, 1, 365)
    with connect() as conn:
        total = conn.execute("SELECT COUNT(*) AS c FROM question_answer").fetchone()["c"]
        by_source = {
            row["source"] or "unknown": int(row["c"])
            for row in conn.execute(
                "SELECT source, COUNT(*) AS c FROM question_answer GROUP BY source"
            )
        }
        by_type = {
            row["type"] or "未标注": int(row["c"])
            for row in conn.execute(
                "SELECT type, COUNT(*) AS c FROM question_answer GROUP BY type"
            )
        }
        today = conn.execute(
            "SELECT COUNT(*) AS c FROM question_answer "
            "WHERE date(created_at) = date('now', 'localtime')"
        ).fetchone()["c"]
        week = conn.execute(
            "SELECT COUNT(*) AS c FROM question_answer "
            "WHERE date(created_at) >= date('now', 'localtime', '-6 days')"
        ).fetchone()["c"]
        latest = conn.execute(
            "SELECT created_at FROM question_answer ORDER BY id DESC LIMIT 1"
        ).fetchone()

        # 近 N 天每日入库量，补齐没有数据的日期
        counted = {
            row["d"]: int(row["c"])
            for row in conn.execute(
                "SELECT date(created_at) AS d, COUNT(*) AS c FROM question_answer "
                "WHERE date(created_at) >= date('now', 'localtime', ?) "
                "GROUP BY date(created_at)",
                (f"-{days - 1} days",),
            )
        }
        from datetime import date, timedelta
        today_date = date.today()
        daily = []
        for offset in range(days - 1, -1, -1):
            day = today_date - timedelta(days=offset)
            key = day.isoformat()
            daily.append({"date": key, "count": counted.get(key, 0)})

    return {
        "total": int(total),
        "by_source": by_source,
        "by_type": by_type,
        "today": int(today),
        "week": int(week),
        "latest": latest["created_at"] if latest else None,
        "daily": daily,
        "db_path": str(DB_PATH),
    }


# ---------------------------------------------------------------- 查询日志

def log_query(question_norm: str, source: str, hit: bool,
              latency_ms: int) -> None:
    """记录一次真实查询（命中/未命中、来源、耗时）。

    失败静默 —— 日志是观测工具，不能因为记日志把查询搞挂。
    """
    try:
        with connect() as conn:
            conn.execute(
                "INSERT INTO query_log (question_norm, source, hit, latency_ms) "
                "VALUES (?, ?, ?, ?)",
                (question_norm, source, 1 if hit else 0, int(latency_ms)),
            )
            conn.commit()
    except Exception as exc:  # noqa: BLE001
        print(f"[QUERY-LOG] 记录失败（忽略）: {exc}")


def query_log_stats(days: int = 7) -> dict[str, Any]:
    """近 N 天查询命中率统计。

    返回逐日命中率曲线 + 汇总。health/probe 探测不记日志，
    所以这里的每一条都是真实答题请求。
    """
    from datetime import date, timedelta

    days = _to_int(days, 7, 1, 90)
    with connect() as conn:
        # 逐日：查询数、命中数、AI 调用数
        rows = conn.execute(
            "SELECT date(ts) AS d, COUNT(*) AS q, "
            "SUM(hit) AS hits, "
            "SUM(CASE WHEN source='ai' THEN 1 ELSE 0 END) AS ai_calls, "
            "AVG(latency_ms) AS avg_ms "
            "FROM query_log "
            "WHERE date(ts) >= date('now', 'localtime', ?) "
            "GROUP BY date(ts)",
            (f"-{days - 1} days",),
        ).fetchall()
        by_day = {r["d"]: r for r in rows}

        totals = conn.execute(
            "SELECT COUNT(*) AS q, SUM(hit) AS hits, "
            "SUM(CASE WHEN source='ai' THEN 1 ELSE 0 END) AS ai_calls, "
            "SUM(CASE WHEN source='cache' THEN 1 ELSE 0 END) AS cache_hits, "
            "SUM(CASE WHEN source='upstream' THEN 1 ELSE 0 END) AS upstream_hits, "
            "AVG(latency_ms) AS avg_ms "
            "FROM query_log WHERE date(ts) >= date('now', 'localtime', ?)",
            (f"-{days - 1} days",),
        ).fetchone()

        # 独立题目数：同一道题答过多遍只算一道
        distinct = conn.execute(
            "SELECT COUNT(DISTINCT question_norm) AS c FROM query_log "
            "WHERE date(ts) >= date('now', 'localtime', ?) AND question_norm != ''",
            (f"-{days - 1} days",),
        ).fetchone()["c"]

    today_date = date.today()
    daily = []
    for offset in range(days - 1, -1, -1):
        day = today_date - timedelta(days=offset)
        key = day.isoformat()
        row = by_day.get(key)
        q = int(row["q"]) if row else 0
        hits = int(row["hits"] or 0) if row else 0
        daily.append({
            "date": key,
            "queries": q,
            "hits": hits,
            "ai_calls": int(row["ai_calls"] or 0) if row else 0,
            # 命中率 = 有答案的比例（本地 + 上游 + AI 都算答上了）
            "rate": round(hits / q, 3) if q else None,
            "avg_ms": round(float(row["avg_ms"] or 0)) if row else None,
        })

    total_q = int(totals["q"] or 0)
    total_hits = int(totals["hits"] or 0)
    ai_calls = int(totals["ai_calls"] or 0)
    cache_hits = int(totals["cache_hits"] or 0)
    return {
        "daily": daily,
        "queries": total_q,
        "hits": total_hits,
        "rate": round(total_hits / total_q, 3) if total_q else None,
        "cache_hits": cache_hits,
        "cache_rate": round(cache_hits / total_q, 3) if total_q else None,
        "ai_calls": ai_calls,
        # 省下的 AI 调用 = 有答案的请求里没走 AI 的（本地/上游直接命中）
        "ai_saved": max(0, total_hits - ai_calls),
        "distinct_questions": int(distinct),
        "avg_ms": round(float(totals["avg_ms"] or 0)),
    }


def prune_query_log(keep_days: int = 30) -> int:
    """清理 N 天前的查询日志。返回删除行数。供启动时和定期调用。"""
    try:
        with connect() as conn:
            cur = conn.execute(
                "DELETE FROM query_log "
                "WHERE date(ts) < date('now', 'localtime', ?)",
                (f"-{keep_days} days",),
            )
            conn.commit()
            return cur.rowcount
    except Exception as exc:  # noqa: BLE001
        print(f"[QUERY-LOG] 清理失败（忽略）: {exc}")
        return 0


def export_rows(keyword: str = "", source: str = "", qtype: str = "") -> list[dict[str, Any]]:
    where, params = [], []
    if keyword:
        match = _fts_match_query(keyword)
        if match:
            where.append(
                "id IN (SELECT rowid FROM question_fts WHERE question_fts MATCH ?)"
            )
            params.append(match)
        else:
            where.append("(question LIKE ? OR answer LIKE ?)")
            params.extend([f"%{keyword}%", f"%{keyword}%"])
    if source:
        where.append("source = ?")
        params.append(source)
    if qtype:
        where.append("type = ?")
        params.append(qtype)
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    with connect() as conn:
        _ensure_fts(conn)
        rows = conn.execute(
            f"SELECT id, question, answer, options, type, source, created_at "
            f"FROM question_answer {clause} ORDER BY id ASC",
            params,
        ).fetchall()
    return [_row_to_dict(r) for r in rows]


def iter_export_rows(keyword: str = "", source: str = "", qtype: str = "",
                     batch: int = 500):
    """流式导出行。和 export_rows 同样的过滤逻辑，但 fetchmany 分批，
    全程内存里只有一批（几百行）—— 几万条导出内存占用是常数。

    注意：生成器持有连接，调用方必须消费完（或关闭生成器），
    连接才会释放。Flask 流式响应天然满足这一点。
    """
    where, params = [], []
    if keyword:
        match = _fts_match_query(keyword)
        if match:
            where.append(
                "id IN (SELECT rowid FROM question_fts WHERE question_fts MATCH ?)"
            )
            params.append(match)
        else:
            where.append("(question LIKE ? OR answer LIKE ?)")
            params.extend([f"%{keyword}%", f"%{keyword}%"])
    if source:
        where.append("source = ?")
        params.append(source)
    if qtype:
        where.append("type = ?")
        params.append(qtype)
    clause = f"WHERE {' AND '.join(where)}" if where else ""

    with connect() as conn:
        _ensure_fts(conn)
        cursor = conn.execute(
            f"SELECT id, question, answer, options, type, source, created_at "
            f"FROM question_answer {clause} ORDER BY id ASC",
            params,
        )
        while True:
            rows = cursor.fetchmany(batch)
            if not rows:
                break
            for r in rows:
                yield _row_to_dict(r)


_CSV_HEADER = ["id", "question", "answer", "options", "type", "source", "created_at"]


def iter_csv_bytes(keyword: str = "", source: str = "", qtype: str = "",
                   batch: int = 500):
    """流式导出 CSV 字节块（带 UTF-8 BOM，Excel 直开不乱码）。

    每凑够一批才编码一个 chunk，而不是把整个文件攒在内存里。
    """
    # BOM 必须是第一个字节
    yield "﻿".encode("utf-8")
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(_CSV_HEADER)
    written = 0
    for row in iter_export_rows(keyword, source, qtype, batch):
        writer.writerow([
            row.get("id", ""), row.get("question", ""), row.get("answer", ""),
            row.get("options", ""), row.get("type", ""), row.get("source", ""),
            row.get("created_at", ""),
        ])
        written += 1
        if written % batch == 0:
            yield buffer.getvalue().encode("utf-8")
            # StringIO 重新利用：truncate(0) 清内容但保留缓冲区容量
            buffer.seek(0)
            buffer.truncate(0)
    if written % batch:
        yield buffer.getvalue().encode("utf-8")


def upsert_many(rows: list[dict[str, Any]]) -> int:
    """按 id 批量更新（供导入向导的「确认写入」用）。返回影响行数。"""
    if not rows:
        return 0
    payload = [
        (
            str(r.get("question") or ""),
            str(r.get("answer") or ""),
            str(r.get("options") or ""),
            str(r.get("type") or ""),
            str(r.get("source") or "import"),
            int(r["id"]),
        )
        for r in rows
        if r.get("id") is not None
    ]
    if not payload:
        return 0
    with connect() as conn:
        conn.executemany(
            "UPDATE question_answer SET question=?, answer=?, options=?, type=?, "
            "source=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
            payload,
        )
        conn.commit()
    return len(payload)


def normalize_types(dry_run: bool = True) -> dict[str, Any]:
    """把旧的中文题型批量转换成 OCS 词汇。

    返回 {"pending": {旧值: 条数}, "changed": {旧值: 条数}}。
    dry_run=True 时只统计不写入。
    """
    from utils.ocs import ZH_TO_OCS

    with connect() as conn:
        rows = conn.execute(
            "SELECT type, COUNT(*) AS c FROM question_answer "
            "WHERE type IS NOT NULL AND type != '' GROUP BY type"
        ).fetchall()
        pending: dict[str, int] = {}
        for row in rows:
            old = row["type"]
            if old in ZH_TO_OCS:
                pending[old] = int(row["c"])

        changed: dict[str, int] = {}
        if not dry_run and pending:
            for old, new in ((o, ZH_TO_OCS[o]) for o in pending):
                cur = conn.execute(
                    "UPDATE question_answer SET type = ?, "
                    "updated_at = CURRENT_TIMESTAMP WHERE type = ?",
                    (new, old),
                )
                changed[old] = cur.rowcount
            conn.commit()
    return {"pending": pending, "changed": changed, "dry_run": dry_run}


def to_csv(rows: list[dict[str, Any]]) -> str:
    """导出 CSV 文本。

    注意：不加 BOM。需要给 Excel 用时请走 to_csv_bytes()，那个版本带 BOM。
    保留本函数是为了兼容既有调用方。
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["id", "question", "answer", "options", "type", "source", "created_at"])
    for row in rows:
        writer.writerow([
            row.get("id", ""), row.get("question", ""), row.get("answer", ""),
            row.get("options", ""), row.get("type", ""), row.get("source", ""),
            row.get("created_at", ""),
        ])
    return buffer.getvalue()


def to_csv_bytes(rows: list[dict[str, Any]]) -> bytes:
    """导出 CSV 字节流，带 UTF-8 BOM。

    Excel 在中文 Windows 上会按 GBK 解析没有 BOM 的 CSV，导致中文乱码，
    所以对外导出必须带 BOM。
    """
    return ("﻿" + to_csv(rows)).encode("utf-8")


def bulk_upsert(rows: list[dict[str, Any]], source: str = "import",
                overwrite: bool = True,
                progress: Any = None) -> dict[str, Any]:
    """批量导入。

    相比逐行 get_by_question + upsert（每行 2 个连接 + 2 次 commit），
    这里只开一个连接。分批处理（每批 CHUNK 行）：
    - IN 子句占位符不超 SQLite 变量上限（几万行导入不炸）；
    - 单批出错只回滚该批，前面的批次已落库；
    - progress 回调（已完成行数, 总行数）供后台任务上报进度。

    overwrite=False 时，已存在的题目会被跳过而不覆盖答案。
    """
    added = updated = skipped = 0
    errors: list[dict[str, Any]] = []

    # 先规整数据，同时抓出文件内的重复
    prepared: list[tuple[str, str, str, str]] = []
    seen: set[str] = set()
    for row in rows:
        question = str(row.get("question") or "").strip()
        answer = str(row.get("answer") or row.get("anwser") or "").strip()
        if not question or not answer:
            skipped += 1
            errors.append({
                "line": row.get("line"),
                "question": question[:80],
                "reason": "缺少题目或答案",
            })
            continue
        if question in seen:
            skipped += 1
            errors.append({
                "line": row.get("line"),
                "question": question[:80],
                "reason": "文件内重复",
            })
            continue
        seen.add(question)
        prepared.append((
            question, answer,
            str(row.get("options") or ""),
            str(row.get("type") or ""),
        ))

    if not prepared:
        return {"added": 0, "updated": 0, "skipped": skipped, "errors": errors}

    total = len(prepared)
    done = 0
    CHUNK = 500  # IN 子句 500 个占位符，远低于 SQLite 变量上限
    with connect() as conn:
        for start in range(0, total, CHUNK):
            chunk = prepared[start:start + CHUNK]
            existing = {
                r["question"]
                for r in conn.execute(
                    f"SELECT question FROM question_answer WHERE question IN "
                    f"({','.join('?' * len(chunk))})",
                    [p[0] for p in chunk],
                )
            }

            to_write = []
            for question, answer, options, qtype in chunk:
                is_existing = question in existing
                if is_existing and not overwrite:
                    skipped += 1
                    errors.append({
                        "question": question[:80], "reason": "已存在，按设置跳过",
                    })
                    continue
                if is_existing:
                    updated += 1
                else:
                    added += 1
                to_write.append((question, answer, options, qtype, source))

            if to_write:
                conn.executemany(
                    """
                    INSERT INTO question_answer
                        (question, answer, options, type, source, question_norm)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(question) DO UPDATE SET
                        answer = excluded.answer,
                        options = CASE WHEN excluded.options != '' THEN excluded.options
                                       ELSE question_answer.options END,
                        type = CASE WHEN excluded.type != '' THEN excluded.type
                                    ELSE question_answer.type END,
                        source = excluded.source,
                        question_norm = excluded.question_norm,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    [(q, a, o, t, s, normalize_question(q))
                     for q, a, o, t, s in to_write],
                )
                conn.commit()
            done += len(chunk)
            if progress:
                try:
                    progress(done, total)
                except Exception:  # noqa: BLE001
                    pass

    return {"added": added, "updated": updated, "skipped": skipped, "errors": errors}


def import_rows(rows: list[dict[str, Any]], source: str = "import") -> dict[str, int]:
    """兼容旧调用方的批量导入，返回结构保持 {added, updated, skipped}。"""
    result = bulk_upsert(rows, source=source, overwrite=True)
    return {
        "added": result["added"],
        "updated": result["updated"],
        "skipped": result["skipped"],
    }
