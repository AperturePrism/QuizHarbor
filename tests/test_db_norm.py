"""归一化集成测试：写入 / 查询 / 查重。

用独立的临时数据库，不碰项目里的 question_bank.db。
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture()
def fresh_db(tmp_path, monkeypatch):
    """把 db 模块指向一个全新的临时库。"""
    monkeypatch.setenv("OCS_DATA_DIR", str(tmp_path))
    # config 在导入时读取环境变量，必须重载
    import utils.config as config
    importlib.reload(config)

    import utils.db as db
    importlib.reload(db)
    db.init_database()
    yield db
    db._initialized = False


# ---------------------------------------------------------------- 写入与查询

def test_norm_written_on_upsert(fresh_db):
    fresh_db.upsert("【单选题】1+2 = ?", "3", source="manual")
    with fresh_db.connect() as conn:
        row = conn.execute(
            "SELECT question_norm FROM question_answer WHERE question = ?",
            ("【单选题】1+2 = ?",),
        ).fetchone()
    assert row["question_norm"] == "1+2="


def test_lookup_matches_variant(fresh_db):
    """写入一种写法，用另一种写法能查到。"""
    fresh_db.upsert("中国的首都是哪里", "北京", source="manual")
    for variant in ["【单选题】中国的首都是哪里？", "1、中国的首都是哪里",
                    "中国的首都是哪里（ ）", "  中国的首都是哪里  "]:
        hit = fresh_db.get_by_question(variant)
        assert hit is not None, f"未命中: {variant!r}"
        assert hit["answer"] == "北京"


def test_exact_match_takes_priority(fresh_db):
    """同时存在精确与归一化匹配时，优先返回精确那条。"""
    fresh_db.upsert("1+2=?", "精确答案", source="manual")
    fresh_db.upsert("【单选题】1+2 = ?", "归一化答案", source="manual")
    hit = fresh_db.get_by_question("1+2=?")
    assert hit["answer"] == "精确答案"


def test_missing_returns_none(fresh_db):
    fresh_db.upsert("存在的题", "答案")
    assert fresh_db.get_by_question("完全不存在的题") is None


def test_norm_updated_on_overwrite(fresh_db):
    """同一 question 被重新 upsert 时，norm 也要跟着更新。"""
    fresh_db.upsert("题目A", "答案1")
    fresh_db.upsert("题目A", "答案2")
    with fresh_db.connect() as conn:
        rows = conn.execute("SELECT * FROM question_answer").fetchall()
    assert len(rows) == 1
    assert rows[0]["answer"] == "答案2"
    assert rows[0]["question_norm"] == "题目a"


def test_bulk_upsert_fills_norm(fresh_db):
    fresh_db.bulk_upsert([
        {"question": "【多选】以下哪些正确", "answer": "A###B"},
        {"question": "第2题 水的化学式是__", "answer": "H2O"},
    ], source="import")
    assert fresh_db.get_by_question("以下哪些正确")["answer"] == "A###B"
    assert fresh_db.get_by_question("水的化学式是")["answer"] == "H2O"


# ---------------------------------------------------------------- 相似匹配

def test_find_similar_returns_score(fresh_db):
    fresh_db.upsert("中国的首都是哪里", "北京")
    hits = fresh_db.find_similar("中国的首都是哪里呢", threshold=0.5)
    assert hits
    assert hits[0]["_similarity"] > 0.5


def test_find_similar_respects_threshold(fresh_db):
    fresh_db.upsert("中国的首都是哪里", "北京")
    assert fresh_db.find_similar("毫不相关的另一个问题", threshold=0.9) == []


def test_find_similar_empty_question(fresh_db):
    assert fresh_db.find_similar("", threshold=0.5) == []


# ---------------------------------------------------------------- 查重

def test_find_duplicates_detects_variants(fresh_db):
    fresh_db.upsert("中国的首都是哪里", "北京")
    fresh_db.upsert("【单选题】中国的首都是哪里？", "北京")
    fresh_db.upsert("1、中国的首都是哪里", "北京")
    fresh_db.upsert("毫不相干的问题", "X")

    result = fresh_db.find_duplicates()
    assert result["group_count"] == 1
    assert result["redundant_rows"] == 2
    assert result["groups"][0]["count"] == 3


def test_find_duplicates_none_when_clean(fresh_db):
    fresh_db.upsert("题一", "1")
    fresh_db.upsert("题二", "2")
    result = fresh_db.find_duplicates()
    assert result["group_count"] == 0
    assert result["redundant_rows"] == 0


def test_merge_duplicates_keep_newest(fresh_db):
    first = fresh_db.upsert("中国的首都是哪里", "旧答案")
    fresh_db.upsert("【单选题】中国的首都是哪里？", "新答案")
    deleted = fresh_db.merge_duplicates(keep="newest")
    assert deleted == 1

    remaining = fresh_db.get_by_question("中国的首都是哪里")
    assert remaining["answer"] == "新答案"
    assert remaining["id"] != first


def test_merge_duplicates_keep_oldest(fresh_db):
    first = fresh_db.upsert("中国的首都是哪里", "旧答案")
    fresh_db.upsert("【单选题】中国的首都是哪里？", "新答案")
    fresh_db.merge_duplicates(keep="oldest")

    remaining = fresh_db.get_by_question("中国的首都是哪里")
    assert remaining["id"] == first
    assert remaining["answer"] == "旧答案"


def test_merge_duplicates_noop_when_clean(fresh_db):
    fresh_db.upsert("题一", "1")
    assert fresh_db.merge_duplicates() == 0


# ---------------------------------------------------------------- 迁移回填

def test_backfill_fills_null_norms(fresh_db):
    """模拟历史库：列存在但值为空，回填应补齐。"""
    with fresh_db.connect() as conn:
        conn.execute(
            "INSERT INTO question_answer (question, answer, question_norm) "
            "VALUES (?, ?, NULL)", ("【单选题】回填测试？", "X"),
        )
        conn.commit()
        assert fresh_db.backfill_norms(conn) == 1

    assert fresh_db.get_by_question("回填测试")["answer"] == "X"


# ---------------------------------------------------------------- 来源优先级

def test_ai_does_not_overwrite_imported_answer(fresh_db):
    """AI 不能覆盖导入的验证答案 —— 这是 307 道题被盖掉的原因。"""
    fresh_db.upsert("1+1=?", "2", "A.1\nB.2", "单选", source="import")
    fresh_db.upsert("1+1=?", "3", "A.1\nB.2", "单选", source="ai")
    row = fresh_db.get_by_question("1+1=?")
    assert row["answer"] == "2"
    assert row["source"] == "import"


def test_manual_outranks_import(fresh_db):
    fresh_db.upsert("题目A", "导入答案", source="import")
    fresh_db.upsert("题目A", "手工答案", source="manual")
    row = fresh_db.get_by_question("题目A")
    assert row["answer"] == "手工答案"
    assert row["source"] == "manual"


def test_import_does_not_overwrite_manual(fresh_db):
    fresh_db.upsert("题目A", "手工答案", source="manual")
    fresh_db.upsert("题目A", "导入答案", source="import")
    row = fresh_db.get_by_question("题目A")
    assert row["answer"] == "手工答案"
    assert row["source"] == "manual"


def test_ai_can_overwrite_ai(fresh_db):
    fresh_db.upsert("题目A", "旧AI答案", source="ai")
    fresh_db.upsert("题目A", "新AI答案", source="ai")
    assert fresh_db.get_by_question("题目A")["answer"] == "新AI答案"


def test_import_can_fill_missing_options(fresh_db):
    """高可信来源补上原本为空的选项列。"""
    fresh_db.upsert("题目A", "答案", "", "单选", source="ai")
    fresh_db.upsert("题目A", "答案", "A. 甲\nB. 乙", "单选", source="import")
    assert fresh_db.get_by_question("题目A")["options"] == "A. 甲\nB. 乙"


def test_source_rank_order(fresh_db):
    assert fresh_db.source_rank("manual") > fresh_db.source_rank("import")
    assert fresh_db.source_rank("import") > fresh_db.source_rank("ai")
    assert fresh_db.source_rank(None) == fresh_db.source_rank("言溪题库")


# ---------------------------------------------------------------- 归一化算法版本

def test_norm_algo_version_recorded(fresh_db):
    import sqlite3
    conn = sqlite3.connect(fresh_db.DB_PATH)
    rows = dict(conn.execute("SELECT key, value FROM app_meta").fetchall())
    conn.close()
    assert rows.get("norm_algo_version") == fresh_db.NORM_ALGO_VERSION


def test_stale_norms_are_refreshed(fresh_db):
    """算法升级后，旧键要被重算成新键。"""
    import sqlite3
    with fresh_db.connect() as conn:
        conn.execute(
            "INSERT INTO question_answer(question, answer, source, question_norm) "
            "VALUES (?, ?, 'import', ?)",
            ("题目A（第一章 中国国防）", "答案", "题目a(第一章中国国防)"),
        )
        conn.execute("DELETE FROM app_meta WHERE key = 'norm_algo_version'")
        conn.commit()
        refreshed = fresh_db.refresh_norms_if_stale(conn)
        norm = conn.execute(
            "SELECT question_norm FROM question_answer WHERE question LIKE '题目A%'"
        ).fetchone()[0]
    assert refreshed == 1
    assert norm == "题目a"


def test_refresh_is_noop_when_version_matches(fresh_db):
    with fresh_db.connect() as conn:
        assert fresh_db.refresh_norms_if_stale(conn) == 0
