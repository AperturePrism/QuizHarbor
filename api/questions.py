"""题库管理接口 /api/questions/*（需要 admin_token）。"""

from __future__ import annotations

import traceback
from typing import Any

from flask import Blueprint, Response, request

from api.common import check_token, fail, json_body, ok
from utils import db, importer
from utils.aiAnwser import is_error_answer, query_large_model
from utils.config import get_config
from utils.normalize import normalize_question
from utils.ocs import to_zh

bp = Blueprint("questions", __name__, url_prefix="/api/questions")


@bp.before_request
def _guard():
    """整组管理接口统一鉴权。/api/query 不在本蓝图内，保持开放。"""
    return check_token()


# ---------------------------------------------------------------- 列表 / 单条

@bp.route("", methods=["GET"])
def questions_list():
    return ok(db.list_questions(
        keyword=request.args.get("keyword", "").strip(),
        source=request.args.get("source", "").strip(),
        qtype=request.args.get("type", "").strip(),
        page=request.args.get("page", 1),
        page_size=request.args.get("page_size", 20),
        order=request.args.get("order", db.DEFAULT_ORDER),
    ))


@bp.route("/filters", methods=["GET"])
def questions_filters():
    """筛选下拉用的选项：已有的题型与来源及各自数量。"""
    return ok({
        "types": db.distinct_types(),
        "sources": db.distinct_sources(),
    })


@bp.route("/lookup", methods=["GET"])
def questions_lookup():
    """按归一化题干查一条，并附带相似题目供人工核对。

    用于：导入前查重、批量拉题前确认某题是否已有。
    注意相似匹配只做提示，不参与自动作答 ——
    中文题干的前后缀高度雷同，模糊匹配可能给出错误答案。
    """
    question = request.args.get("question", "").strip()
    if not question:
        return fail("缺少 question 参数")

    exact = db.get_by_question(question)
    similar = db.find_similar(
        question,
        limit=int(request.args.get("limit", 5) or 5),
        threshold=float(request.args.get("threshold", 0.7) or 0.7),
    )
    # 精确命中的那条不用再在相似列表里重复出现
    if exact:
        similar = [s for s in similar if s["id"] != exact["id"]]

    return ok({
        "normalized": normalize_question(question),
        "exact": exact,
        "similar": similar,
    })


@bp.route("/dedupe", methods=["POST"])
def questions_dedupe():
    """题库内自检：找出归一化题干重复的记录。

    默认只报告不删除；传 keep=newest|oldest 才会真的合并。
    """
    body = json_body()
    keep = str(body.get("keep") or "")
    result = db.find_duplicates()
    if keep in ("newest", "oldest") and not body.get("dry_run", True):
        result["deleted"] = db.merge_duplicates(keep=keep)
    return ok(result)


@bp.route("/<int:item_id>", methods=["GET"])
def questions_get(item_id: int):
    row = db.get_by_id(item_id)
    if not row:
        return fail("记录不存在", 404)
    return ok(row)


# ---------------------------------------------------------------- 增删改

@bp.route("", methods=["POST"])
def questions_create():
    body = json_body()
    question = str(body.get("question") or "").strip()
    answer = str(body.get("answer") or "").strip()
    if not question or not answer:
        return fail("question 和 answer 不能为空")

    # 手工录入时允许传 OCS 词汇，统一落成中文存储
    raw_type = str(body.get("type") or "")
    qtype = to_zh(raw_type) or raw_type

    item_id = db.upsert(
        question, answer,
        str(body.get("options") or ""),
        qtype,
        str(body.get("source") or "manual"),
    )
    return ok({"id": item_id}, item=db.get_by_id(item_id))


@bp.route("/<int:item_id>", methods=["PUT", "PATCH"])
def questions_update(item_id: int):
    body = json_body()
    qtype = body.get("type")
    if qtype is not None:
        qtype = to_zh(str(qtype)) or str(qtype)
    updated = db.update(
        item_id,
        question=body.get("question"),
        answer=body.get("answer"),
        options=body.get("options"),
        question_type=qtype,
    )
    if not updated:
        return fail("记录不存在或无可更新字段", 404)
    return ok(db.get_by_id(item_id))


@bp.route("/<int:item_id>", methods=["DELETE"])
def questions_delete(item_id: int):
    if not db.delete(item_id):
        return fail("记录不存在", 404)
    return ok({"deleted": 1})


@bp.route("/batch-delete", methods=["POST"])
def questions_batch_delete():
    body = json_body()
    ids = body.get("ids") or []
    if not isinstance(ids, list):
        return fail("ids 必须是数组")
    try:
        ids = [int(i) for i in ids]
    except (TypeError, ValueError):
        return fail("ids 含非法值")
    return ok({"deleted": db.delete_many(ids)})


@bp.route("/clear", methods=["POST"])
def questions_clear():
    if json_body().get("confirm") != "DELETE_ALL":
        return fail('需确认：请求体传 {"confirm": "DELETE_ALL"}')
    return ok({"deleted": db.clear_all()})


@bp.route("/<int:item_id>/reanswer", methods=["POST"])
def questions_reanswer(item_id: int):
    """对某条记录重新调用 AI 覆盖答案。"""
    row = db.get_by_id(item_id)
    if not row:
        return fail("记录不存在", 404)

    answer = query_large_model(
        row["question"], row.get("options") or "", row.get("type") or ""
    )
    if is_error_answer(answer):
        return fail(answer or "AI 未返回有效答案", 502)

    db.update(item_id, answer=answer)
    return ok({"id": item_id, "answer": answer})


# ---------------------------------------------------------------- 导出

@bp.route("/export", methods=["GET"])
def questions_export():
    fmt = (request.args.get("format") or "json").lower()
    filters = dict(
        keyword=request.args.get("keyword", "").strip(),
        source=request.args.get("source", "").strip(),
        qtype=request.args.get("type", "").strip(),
    )

    if fmt == "csv":
        # 流式：分批查询 + 分块发送，几万条导出内存占用是常数
        return Response(
            db.iter_csv_bytes(**filters),
            mimetype="text/csv; charset=utf-8",
            headers={"Content-Disposition": "attachment; filename=question_bank.csv"},
        )

    if fmt == "xlsx":
        # xlsx 是 zip 容器，openpyxl 必须 seek 完整文件，无法真流式；
        # 用 write_only 模式省行级内存，数据仍要整体落一个临时缓冲
        try:
            payload = _rows_to_xlsx(db.iter_export_rows(**filters))
        except Exception as exc:  # noqa: BLE001
            return fail(f"xlsx 导出失败: {exc}", 500)
        return Response(
            payload,
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": "attachment; filename=question_bank.xlsx"},
        )

    import json as _json
    return Response(
        _json.dumps({"success": True, "data": db.export_rows(**filters)},
                    ensure_ascii=False, indent=2).encode("utf-8"),
        mimetype="application/json; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=question_bank.json"},
    )


def _rows_to_xlsx(rows) -> bytes:
    """write_only 模式：行写入后即释放，行级内存 O(1)（容器本身仍整体保存）。"""
    import io as _io

    import openpyxl

    book = openpyxl.Workbook(write_only=True)
    sheet = book.create_sheet("题库")
    sheet.append(["id", "题目", "答案", "选项", "题型", "来源", "创建时间"])
    for row in rows:
        sheet.append([
            row.get("id"), row.get("question"), row.get("answer"),
            row.get("options"), row.get("type"), row.get("source"),
            row.get("created_at"),
        ])
    # 列宽调一下，导出的表直接能看
    for column, width in zip("ABCDEFG", (8, 52, 30, 26, 10, 12, 20)):
        sheet.column_dimensions[column].width = width
    buffer = _io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


# ---------------------------------------------------------------- 导入

@bp.route("/import", methods=["POST"])
def questions_import():
    """旧的 JSON 导入入口，保持原样以兼容既有调用方。"""
    body = json_body()
    rows = body.get("items")
    if rows is None and isinstance(body, list):
        rows = body
    if not isinstance(rows, list):
        return fail("items 必须是数组")
    return ok(db.import_rows(rows, str(body.get("source") or "import")))


@bp.route("/import/preview", methods=["POST"])
def questions_import_preview():
    """上传 CSV/XLSX，解析并返回预览 + 建议映射。

    服务端不保存上传内容：解析结果回传给前端，用户在向导里确认后再
    调 /import/commit 提交，避免容器内存里堆积会话状态。
    """
    upload = request.files.get("file")
    if upload is None:
        return fail("缺少上传文件（字段名 file）")

    raw = upload.read()
    max_bytes = int(get_config().get("import_max_bytes") or 20 * 1024 * 1024)
    if len(raw) > max_bytes:
        return fail(f"文件超过上限 {max_bytes // 1024 // 1024}MB")

    form = request.form
    encoding = form.get("encoding") or None
    delimiter = form.get("delimiter") or None
    sheet = form.get("sheet") or None

    try:
        parsed = importer.parse_upload(
            upload.filename or "", raw,
            encoding=encoding, delimiter=delimiter, sheet=sheet,
        )
    except importer.ImportError_ as exc:
        return fail(str(exc))

    # 前端可以传自定义映射（JSON 字符串）
    mapping_raw = form.get("mapping")
    mapping: dict[str, Any] | None = None
    if mapping_raw:
        import json as _json
        try:
            loaded = _json.loads(mapping_raw)
            if isinstance(loaded, dict):
                mapping = loaded
        except (ValueError, TypeError):
            return fail("mapping 不是合法 JSON")

    if mapping is None:
        mapping = importer.suggest_mapping(parsed.headers, parsed.rows)

    items = importer.build_rows(parsed, mapping)

    return ok({
        "file": upload.filename,
        "size": len(raw),
        "encoding": parsed.encoding,
        "encoding_credible": parsed.encoding_credible,
        "delimiter": parsed.delimiter,
        "sheets": parsed.sheets,
        "sheet": sheet or (parsed.sheets[0] if parsed.sheets else ""),
        "has_header": parsed.has_header,
        "headers": parsed.headers,
        "column_count": max((len(r) for r in parsed.rows), default=len(parsed.headers)),
        "mapping": mapping,
        "rows": items,
        "stats": importer.summarize(items),
        "truncated": parsed.truncated,
        "max_preview_rows": importer.MAX_PREVIEW_ROWS,
    })


@bp.route("/import/commit", methods=["POST"])
def questions_import_commit():
    """提交导入。overwrite=False 时已存在的题目会被跳过。

    大文件走后台：?async=1 或 items 超过阈值时返回 job_id，
    前端轮询 /api/jobs/<id>。小文件保持同步返回（省一次轮询）。
    """
    body = json_body()
    items = body.get("items")
    if not isinstance(items, list):
        return fail("items 必须是数组")
    if not items:
        return fail("没有可导入的数据")

    cleaned = [importer.strip_internal(i) for i in items if isinstance(i, dict)]
    source = str(body.get("source") or "import")
    overwrite = bool(body.get("overwrite", True))
    dry_run = bool(body.get("dry_run"))

    # dry_run 与小批量保持同步（快、且前端旧逻辑直接可用）；
    # 大批量或显式 async=1 走后台任务
    from utils import jobs
    want_async = bool(body.get("async")) or (
        len(cleaned) >= jobs.ASYNC_THRESHOLD and not dry_run
    )
    if want_async:
        job_id = jobs.submit(
            lambda progress: db.bulk_upsert(
                cleaned, source=source, overwrite=overwrite, progress=progress),
            total_hint=len(cleaned),
        )
        return ok({"job_id": job_id, "async": True, "total": len(cleaned)})

    try:
        result = db.bulk_upsert(cleaned, source=source, overwrite=overwrite)
    except Exception as exc:  # noqa: BLE001
        print(f"[IMPORT] 失败: {exc}\n{traceback.format_exc()}")
        return fail(f"导入失败: {exc}", 500)

    if dry_run:
        return ok({**result, "dry_run": True})
    return ok(result)


@bp.route("/jobs/<job_id>", methods=["GET"])
def job_status(job_id: str):
    """后台任务进度查询（导入等）。"""
    from utils import jobs
    job = jobs.get(job_id)
    if job is None:
        return fail("任务不存在或已过期", 404)
    return ok(job)


@bp.route("/normalize-types", methods=["POST"])
def questions_normalize_types():
    """把库里旧的中文题型批量转成 OCS 词汇（可选操作）。"""
    dry_run = bool(json_body().get("dry_run", True))
    return ok(db.normalize_types(dry_run=dry_run))
