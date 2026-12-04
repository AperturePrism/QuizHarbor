"""自动备份的行为测试。"""

from __future__ import annotations

import sqlite3

import pytest


@pytest.fixture()
def bk(monkeypatch, tmp_path):
    monkeypatch.setenv("OCS_DATA_DIR", str(tmp_path))
    import importlib
    import utils.config as config
    importlib.reload(config)
    import utils.db as db
    importlib.reload(db)
    db.init_database()
    db.upsert("备份测试题目甲乙丙丁", "答案", "", "completion", "ai")
    import utils.backup as backup
    importlib.reload(backup)
    return backup, db


def test_create_backup_and_list(bk):
    backup, db = bk
    path = backup.create_backup()
    assert path is not None and path.exists()
    items = backup.list_backups()
    assert len(items) == 1
    assert items[0]["name"].startswith("question_bank.")
    assert items[0]["size"] > 0


def test_backup_content_matches(bk):
    """备份文件是完整的库（能打开且数据在）。"""
    backup, db = bk
    path = backup.create_backup()
    conn = sqlite3.connect(path)
    n = conn.execute("SELECT COUNT(*) FROM question_answer WHERE question LIKE '%备份测试题目%'").fetchone()[0]
    conn.close()
    assert n == 1


def test_prune_keeps_recent(bk):
    backup, _ = bk
    for i in range(backup.KEEP_BACKUPS + 3):
        backup.create_backup(label=f"n{i}")
    assert len(backup.list_backups()) == backup.KEEP_BACKUPS


def test_restore_roundtrip(bk):
    """备份 -> 删数据 -> 恢复 -> 数据回来。"""
    backup, db = bk
    path = backup.create_backup(label="snap")
    # 破坏现场
    with db.connect() as conn:
        conn.execute("DELETE FROM question_answer")
        conn.commit()
    assert db.list_questions(keyword="备份测试")["total"] == 0
    # 恢复
    assert backup.restore_backup(path.name) is True
    # db 模块的连接是每次 connect() 新开的，直接能读到恢复后的数据
    assert db.list_questions(keyword="备份测试")["total"] == 1


def test_restore_rejects_bad_names(bk):
    backup, _ = bk
    assert backup.restore_backup("../etc/passwd") is False
    assert backup.restore_backup("question_bank../../x.db") is False
    assert backup.restore_backup("not-a-backup.db") is False


def test_backup_api_endpoints(bk, monkeypatch):
    backup, db = bk
    # 免鉴权（开发机 config.json 可能带 token）
    import utils.config as config
    monkeypatch.setattr(config, "_cache", {**config.DEFAULTS, "admin_token": ""},
                        raising=False)
    import main
    client = main.create_app().test_client()
    # 列表
    r = client.get("/api/backups")
    assert r.status_code == 200
    # 创建
    r = client.post("/api/backups")
    assert r.status_code == 200
    name = r.get_json()["data"]["name"]
    # 下载
    r = client.get(f"/api/backups/{name}")
    assert r.status_code == 200
    assert len(r.data) > 0
    # 恢复
    r = client.post(f"/api/backups/{name}/restore")
    assert r.status_code == 200
    # 非法名拒绝
    r = client.get("/api/backups/..%2Fetc%2Fpasswd")
    assert r.status_code == 400
