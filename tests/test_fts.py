"""FTS5 全文搜索的行为测试。

trigram tokenizer：>=3 字符子串走 FTS，<3 字符回退 LIKE；
触发器保证 FTS 与主表同步（插入/更新/删除）。
"""

from __future__ import annotations

import pytest


@pytest.fixture()
def db_tmp(monkeypatch, tmp_path):
    monkeypatch.setenv("OCS_DATA_DIR", str(tmp_path))
    import importlib
    import utils.config as config
    importlib.reload(config)
    import utils.db as db
    importlib.reload(db)
    db.init_database()
    return db


def test_fts_substring_search(db_tmp):
    """>=3 字符的子串能通过 FTS 搜到。"""
    db = db_tmp
    db.upsert("中华人民共和国兵役法规定", "兵役", "A. 兵役 B. 纳税", "single", "import")
    r = db.list_questions(keyword="兵役法")
    assert r["total"] == 1
    r = db.list_questions(keyword="人民共和国")
    assert r["total"] == 1


def test_fts_short_keyword_falls_back(db_tmp):
    """<3 字符回退 LIKE，也能搜到。"""
    db = db_tmp
    db.upsert("中华人民共和国兵役法", "兵役", "", "single", "import")
    r = db.list_questions(keyword="兵役")
    assert r["total"] == 1


def test_fts_searches_answer(db_tmp):
    """FTS 同时覆盖题干与答案列。"""
    db = db_tmp
    db.upsert("潜艇的主要作战区域", "深海", "", "completion", "ai")
    r = db.list_questions(keyword="深海")
    assert r["total"] == 1


def test_fts_sync_on_update_and_delete(db_tmp):
    """更新/删除后 FTS 结果同步变化。"""
    db = db_tmp
    item_id = db.upsert("目标管理的内容", "旧答案", "", "completion", "ai")
    assert db.list_questions(keyword="旧答案")["total"] == 1

    db.update(item_id, answer="新答案内容")
    assert db.list_questions(keyword="旧答案")["total"] == 0
    assert db.list_questions(keyword="新答案内容")["total"] == 1

    db.delete(item_id)
    assert db.list_questions(keyword="新答案内容")["total"] == 0


def test_fts_rebuild_on_existing_data(monkeypatch, tmp_path):
    """先有数据后启用 FTS（老库升级）→ rebuild 后搜索能命中历史数据。"""
    monkeypatch.setenv("OCS_DATA_DIR", str(tmp_path))
    import importlib
    import utils.config as config
    importlib.reload(config)
    import utils.db as db
    importlib.reload(db)
    db.init_database()
    db.upsert("历史遗留的题目甲乙丙", "答案", "", "completion", "import")

    # 模拟索引损坏/落后：delete-all 清空外部内容索引
    with db.connect() as conn:
        conn.execute("INSERT INTO question_fts(question_fts) VALUES('delete-all')")
        conn.commit()

    # rebuild 按 main 表重建
    with db.connect() as conn:
        db.rebuild_fts(conn)
        conn.commit()
    assert db.list_questions(keyword="甲乙丙")["total"] == 1


def test_fts_handles_special_chars(db_tmp):
    """含引号/FTS 语法字符的关键词不炸，按字面短语处理。"""
    db = db_tmp
    db.upsert('什么是"C语言"', "编程语言", "", "single", "ai")
    r = db.list_questions(keyword='"C语言"')
    assert r["total"] == 1
    r = db.list_questions(keyword="C语言")
    assert r["total"] == 1


def test_fts_combined_filters(db_tmp):
    """FTS 关键词 + 来源筛选叠加。"""
    db = db_tmp
    db.upsert("国防类型题目ABC", "扩张型", "", "single", "import")
    db.upsert("国防类型题目ABC", "扩张型", "", "single", "ai")  # 同题 upsert 只留一条
    r = db.list_questions(keyword="国防类型", source="import")
    assert r["total"] == 1
    r = db.list_questions(keyword="国防类型", source="manual")
    assert r["total"] == 0
