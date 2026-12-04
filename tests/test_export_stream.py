"""流式导出的行为测试：CSV 分块输出与全量导出结果一致。"""

from __future__ import annotations

import csv
import io

import pytest


@pytest.fixture()
def app(monkeypatch, tmp_path):
    monkeypatch.setenv("OCS_DATA_DIR", str(tmp_path))
    import importlib
    import utils.config as config
    importlib.reload(config)
    monkeypatch.setattr(config, "_cache", {**config.DEFAULTS, "admin_token": ""},
                        raising=False)
    import utils.db as db
    importlib.reload(db)
    db.init_database()
    for i in range(120):
        db.upsert(f"测试题目第{i}号关于国防的知识", f"答案{i}", "A. 甲\nB. 乙",
                  "single", "import")
    import main
    app = main.create_app()
    app.config["TESTING"] = True
    yield app.test_client()


def test_stream_csv_matches_full_export(app):
    """流式 CSV 的行集与 export_rows 全量一致。"""
    r = app.get("/api/questions/export?format=csv")
    assert r.status_code == 200
    body = r.data.decode("utf-8-sig")     # sig：剥掉 BOM
    rows = list(csv.reader(io.StringIO(body)))
    assert rows[0] == ["id", "question", "answer", "options", "type", "source", "created_at"]
    assert len(rows) == 121               # 表头 + 120 行
    assert rows[5][1] == "测试题目第4号关于国防的知识"


def test_stream_csv_chunks(app):
    """流式响应确实是分块产出（生成器行为），且首块是 BOM。"""
    from utils import db
    chunks = list(db.iter_csv_bytes(batch=30))
    assert len(chunks) > 1                     # 多个 chunk
    assert chunks[0] == "\ufeff".encode("utf-8")  # BOM 单独一个 chunk
    joined = b"".join(chunks).decode("utf-8")
    rows = list(csv.reader(io.StringIO(joined)))
    assert len(rows) == 121


def test_xlsx_export_works(app):
    """write_only 模式的 xlsx 导出可正常打开。"""
    r = app.get("/api/questions/export?format=xlsx")
    assert r.status_code == 200
    import openpyxl
    book = openpyxl.load_workbook(io.BytesIO(r.data))
    sheet = book["题库"]
    assert sheet.max_row == 121
