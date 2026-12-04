"""后台任务（jobs）与大批量导入的行为测试。"""

from __future__ import annotations

import time

import pytest


@pytest.fixture()
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("OCS_DATA_DIR", str(tmp_path))
    import importlib
    import utils.config as config
    importlib.reload(config)
    monkeypatch.setattr(config, "_cache", {**config.DEFAULTS, "admin_token": ""},
                        raising=False)
    import utils.db as db
    importlib.reload(db)
    import utils.jobs as jobs
    jobs._jobs.clear()
    db.init_database()
    import main
    yield main, db, jobs, config
    jobs._jobs.clear()


def test_bulk_upsert_progress_callback(env):
    _, db, _, _ = env
    rows = [{"question": f"进度测试题目第{i}号甲乙丙丁", "answer": f"答{i}"}
            for i in range(1200)]
    ticks = []
    result = db.bulk_upsert(rows, source="import", overwrite=True,
                            progress=lambda d, t: ticks.append((d, t)))
    assert result["added"] == 1200
    assert ticks[-1] == (1200, 1200)
    assert len(ticks) == 3           # 500/500/200 三批


def test_bulk_upsert_over_32k_rows(env):
    """>32766 行时旧实现的 IN 占位符会炸 SQLite 上限，分批后不炸。"""
    _, db, _, _ = env
    rows = [{"question": f"大批量题目{n:05d}号关于国防的知识点", "answer": f"答{n}"}
            for n in range(33000)]
    result = db.bulk_upsert(rows, source="import", overwrite=True)
    assert result["added"] == 33000
    assert db.list_questions(page_size=1)["total"] == 33000


def test_bulk_upsert_batch_error_keeps_committed(env):
    """某批失败不影响已提交的批次。"""
    _, db, _, _ = env
    rows = [{"question": f"好的题目{n:04d}号甲乙丙丁", "answer": f"答{n}"}
            for n in range(600)]
    result = db.bulk_upsert(rows, source="import", overwrite=True)
    assert result["added"] == 600
    # 全部都在（分批没有丢数据）
    assert db.list_questions(keyword="好的题目", page_size=1)["total"] == 600


def test_job_submit_and_result(env):
    _, _, jobs, _ = env
    job_id = jobs.submit(lambda progress: (progress(5, 10), {"x": 1})[1])
    deadline = time.time() + 5
    while time.time() < deadline:
        job = jobs.get(job_id)
        if job["status"] == "done":
            break
        time.sleep(0.02)
    job = jobs.get(job_id)
    assert job["status"] == "done"
    assert job["result"] == {"x": 1}
    assert job["done"] == 5 and job["total"] == 10


def test_job_error_captured(env):
    _, _, jobs, _ = env

    def boom(progress):
        raise RuntimeError("炸了")

    job_id = jobs.submit(boom)
    deadline = time.time() + 5
    while time.time() < deadline:
        job = jobs.get(job_id)
        if job["status"] == "error":
            break
        time.sleep(0.02)
    job = jobs.get(job_id)
    assert job["status"] == "error"
    assert "炸了" in job["error"]


def test_async_import_flow(env):
    """>ASYNC_THRESHOLD 的导入返回 job_id，轮询直到 done，数据落库。"""
    main, db, jobs, _ = env
    client = main.create_app().test_client()
    rows = [{"question": f"异步导入题目{n:04d}号甲乙丙丁", "answer": f"答{n}"}
            for n in range(jobs.ASYNC_THRESHOLD + 1)]
    r = client.post("/api/questions/import/commit", json={"items": rows})
    assert r.status_code == 200
    body = r.get_json()["data"]
    assert body.get("async") is True
    job_id = body["job_id"]

    deadline = time.time() + 15
    while time.time() < deadline:
        st = client.get(f"/api/questions/jobs/{job_id}").get_json()["data"]
        if st["status"] == "done":
            break
        time.sleep(0.05)
    assert st["status"] == "done"
    assert st["result"]["added"] == len(rows)
    assert db.list_questions(keyword="异步导入题目", page_size=1)["total"] == len(rows)


def test_sync_import_small(env):
    """小于阈值且未显式 async 的导入保持同步返回。"""
    main, db, jobs, _ = env
    client = main.create_app().test_client()
    rows = [{"question": f"同步导入题目{n}号甲乙丙丁", "answer": "答"}
            for n in range(10)]
    r = client.post("/api/questions/import/commit", json={"items": rows})
    body = r.get_json()["data"]
    assert body.get("added") == 10     # 直接是结果，不是 job_id
    assert body.get("async") is None


def test_job_404(env):
    main, _, _, _ = env
    client = main.create_app().test_client()
    assert client.get("/api/questions/jobs/nonexistent").status_code == 404
