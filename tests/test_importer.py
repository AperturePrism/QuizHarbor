"""utils.importer 单元测试：编码、分隔符、表头、映射、xlsx、行构建。

样本全部在内存里生成，不提交二进制文件到仓库。
"""

from __future__ import annotations

import datetime as _dt
import io
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from utils import importer  # noqa: E402


# ---------------------------------------------------------------- 编码探测

def test_sniff_utf8_plain():
    enc, credible = importer.sniff_encoding("题目,答案\n北京,中国".encode("utf-8"))
    assert enc == "utf-8" and credible


def test_sniff_utf8_bom():
    raw = "﻿题目,答案".encode("utf-8")
    enc, credible = importer.sniff_encoding(raw)
    assert enc == "utf-8-sig" and credible


def test_sniff_gb18030():
    """中文 Excel 导出的 CSV 通常是 GBK/GB18030。"""
    raw = "题目,答案\n中国的首都是哪里,北京".encode("gb18030")
    enc, credible = importer.sniff_encoding(raw)
    assert enc == "gb18030" and credible


def test_sniff_gb18030_with_rare_chars():
    raw = "题目,答案\n龘龗龖,𠮷".encode("gb18030")
    enc, _ = importer.sniff_encoding(raw)
    assert enc in ("gb18030", "utf-8")


def test_decode_roundtrip_gbk():
    original = "题目,答案\n中国的首都是__,北京"
    raw = original.encode("gb18030")
    text, enc, credible = importer.decode_text(raw)
    assert text == original
    assert enc == "gb18030"
    assert credible


def test_decode_explicit_encoding_wins():
    raw = "题目".encode("gb18030")
    text, enc, _ = importer.decode_text(raw, encoding="gb18030")
    assert text == "题目"
    assert enc == "gb18030"


def test_decode_bad_encoding_falls_back():
    """指定了错误编码时不能崩，应回退自动探测。"""
    raw = "题目,答案".encode("utf-8")
    text, enc, _ = importer.decode_text(raw, encoding="not-a-codec")
    assert text == "题目,答案"


# ---------------------------------------------------------------- 分隔符

@pytest.mark.parametrize("line,expected", [
    ("a,b,c\n1,2,3", ","),
    ("a;b;c\n1;2;3", ";"),
    ("a\tb\tc\n1\t2\t3", "\t"),
    ("a|b|c\n1|2|3", "|"),
])
def test_sniff_delimiter(line, expected):
    assert importer.sniff_delimiter(line) == expected


def test_sniff_delimiter_empty():
    assert importer.sniff_delimiter("") == ","


# ---------------------------------------------------------------- 单元格转换

def test_cell_to_text_float_integer():
    """Excel 把 80 读成 80.0，必须还原成 80，否则会污染答案。"""
    assert importer._cell_to_text(80.0) == "80"
    assert importer._cell_to_text(443.0) == "443"
    assert importer._cell_to_text(3.14) == "3.14"


def test_cell_to_text_datetime():
    """datetime 直接塞 sqlite 会 InterfaceError，必须转字符串。"""
    value = _dt.datetime(2025, 4, 1, 3, 34, 13)
    assert importer._cell_to_text(value) == "2025-04-01 03:34:13"
    assert importer._cell_to_text(_dt.date(2025, 4, 1)) == "2025-04-01"


def test_cell_to_text_none_and_bool():
    assert importer._cell_to_text(None) == ""
    assert importer._cell_to_text(True) == "对"
    assert importer._cell_to_text(False) == "错"


def test_cell_to_text_strips():
    assert importer._cell_to_text("  北京  ") == "北京"


# ---------------------------------------------------------------- 表头识别

def test_detect_header_chinese():
    assert importer.detect_header([["题目", "答案"], ["北京是__", "北京"]])


def test_detect_header_english():
    assert importer.detect_header([["question", "answer"], ["q", "a"]])


def test_detect_header_rejects_data_row():
    assert not importer.detect_header(
        [["中国的首都是哪里", "北京"], ["韩国首都在哪里", "首尔"]]
    )


def test_detect_header_tolerates_none_cells():
    """合并单元格会让后续表头单元格是 None。"""
    assert importer.detect_header([[None, "答案"], ["题目", "北京"]])


def test_detect_header_single_column():
    assert importer.detect_header([["题目"], ["北京是__"]])


# ---------------------------------------------------------------- 列映射

def test_suggest_mapping_chinese():
    m = importer.suggest_mapping(["题目", "答案", "选项", "类型"])
    assert m == {"question": 0, "answer": 1, "options": 2, "type": 3}


def test_suggest_mapping_english():
    m = importer.suggest_mapping(["question", "answer", "options"])
    assert m["question"] == 0 and m["answer"] == 1 and m["options"] == 2


def test_suggest_mapping_misspelled_answer():
    """历史数据里有 anwser 这种拼写，要兼容。"""
    m = importer.suggest_mapping(["题目", "anwser"])
    assert m["question"] == 0 and m["answer"] == 1


def test_suggest_mapping_reordered_columns():
    m = importer.suggest_mapping(["答案", "题目"])
    assert m["answer"] == 0 and m["question"] == 1


def test_suggest_mapping_ignores_id_column():
    m = importer.suggest_mapping(["id", "题目", "答案", "创建时间"])
    assert m["question"] == 1 and m["answer"] == 2


def test_suggest_mapping_extra_unknown_column_not_guessed():
    """表头认全了题目和答案后，额外未知列不应被瞎猜成选项/类型。

    宁可漏配让用户在向导里手动指定，也不要猜错把数据写进错误的字段。
    """
    m = importer.suggest_mapping(["题干", "答案", "第三列"])
    assert m["question"] == 0
    assert m["answer"] == 1
    assert "options" not in m
    assert "type" not in m


def test_suggest_mapping_fills_when_only_one_recognized():
    """只认出部分列时用位置补齐，保证至少能用。"""
    m = importer.suggest_mapping(["答案", "甲", "乙"])
    assert m["answer"] == 0
    assert m["question"] == 1


def test_suggest_mapping_no_header_by_content():
    rows = [
        ["中国的首都是哪里____", "北京", "A. 北京\nB. 上海"],
        ["韩国首都是哪里______", "首尔", "A. 首尔\nB. 釜山"],
    ]
    m = importer.suggest_mapping(None, rows)
    assert m.get("question") == 0
    assert m.get("answer") == 1


# ---------------------------------------------------------------- CSV 解析

def test_parse_csv_basic():
    raw = "题目,答案\n中国的首都是__,北京\n".encode("utf-8")
    sheet = importer.parse_csv(raw)
    assert sheet.has_header
    assert sheet.headers == ["题目", "答案"]
    assert len(sheet.rows) == 1
    assert sheet.rows[0] == ["中国的首都是__", "北京"]
    assert sheet.encoding == "utf-8"


def test_parse_csv_gbk():
    raw = "题目,答案\n中国的首都是__,北京\n".encode("gb18030")
    sheet = importer.parse_csv(raw)
    assert sheet.encoding == "gb18030"
    assert sheet.rows[0][1] == "北京"


def test_parse_csv_bom_is_stripped_from_header():
    raw = "﻿题目,答案\n中国的首都是__,北京\n".encode("utf-8")
    sheet = importer.parse_csv(raw)
    assert sheet.headers[0] == "题目"   # 不能带
    assert importer.suggest_mapping(sheet.headers)["question"] == 0


def test_parse_csv_semicolon():
    raw = "题目;答案\n首都是__;北京\n".encode("utf-8")
    sheet = importer.parse_csv(raw)
    assert sheet.delimiter == ";"
    assert sheet.rows[0] == ["首都是__", "北京"]


def test_parse_csv_tab():
    raw = "题目\t答案\n首都是__\t北京\n".encode("utf-8")
    sheet = importer.parse_csv(raw)
    assert sheet.delimiter == "\t"


def test_parse_csv_headerless():
    raw = "中国的首都是__,北京\n".encode("utf-8")
    sheet = importer.parse_csv(raw)
    assert not sheet.has_header
    assert sheet.headers == []
    assert len(sheet.rows) == 1


def test_parse_csv_skips_blank_rows():
    raw = "题目,答案\n\n首都是__,北京\n,\n".encode("utf-8")
    sheet = importer.parse_csv(raw)
    assert len(sheet.rows) == 1


def test_parse_csv_empty_raises():
    with pytest.raises(importer.ImportError_):
        importer.parse_csv("".encode("utf-8"))


def test_parse_csv_truncates_preview():
    lines = ["题目,答案"] + [f"题{i},答{i}" for i in range(importer.MAX_PREVIEW_ROWS + 50)]
    sheet = importer.parse_csv("\n".join(lines).encode("utf-8"))
    assert len(sheet.rows) == importer.MAX_PREVIEW_ROWS
    assert sheet.truncated


# ---------------------------------------------------------------- XLSX 解析

def _make_xlsx(rows, sheet_name="Sheet1", extra_sheet=None, extra_rows=None):
    import openpyxl

    book = openpyxl.Workbook()
    ws = book.active
    ws.title = sheet_name
    for row in rows:
        ws.append(row)
    if extra_sheet:
        ws2 = book.create_sheet(extra_sheet)
        # 注意 extra_rows=[] 是合法输入（空表），不能用 `or` 兜底
        rows_for_extra = extra_rows if extra_rows is not None else [["题目", "答案"], ["乙题", "乙答"]]
        for row in rows_for_extra:
            ws2.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def test_parse_xlsx_basic():
    raw = _make_xlsx([["题目", "答案"], ["中国的首都是__", "北京"]])
    sheet = importer.parse_xlsx(raw)
    assert sheet.has_header
    assert sheet.headers == ["题目", "答案"]
    assert sheet.rows[0] == ["中国的首都是__", "北京"]
    assert sheet.sheets == ["Sheet1"]


def test_parse_xlsx_float_integer_becomes_int_string():
    """Excel 数值单元格 80 会读成 80.0，必须是 "80"。"""
    raw = _make_xlsx([["题目", "答案"], ["端口是__", 80]])
    sheet = importer.parse_xlsx(raw)
    assert sheet.rows[0][1] == "80"


def test_parse_xlsx_datetime():
    raw = _make_xlsx([["题目", "答案"], ["日期", _dt.datetime(2025, 4, 1, 3, 34)]])
    sheet = importer.parse_xlsx(raw)
    assert sheet.rows[0][1] == "2025-04-01 03:34:00"


def test_parse_xlsx_multi_sheet_and_select():
    raw = _make_xlsx([["题目", "答案"], ["A", "1"]], sheet_name="第一张",
                     extra_sheet="第二张")
    sheet = importer.parse_xlsx(raw)
    assert sheet.sheets == ["第一张", "第二张"]
    assert sheet.headers == ["题目", "答案"]
    assert sheet.rows[0] == ["A", "1"]

    sheet2 = importer.parse_xlsx(raw, sheet="第二张")
    assert sheet2.sheets == ["第一张", "第二张"]
    assert sheet2.rows[0] == ["乙题", "乙答"]


def test_parse_xlsx_empty_sheet_raises():
    """选到空工作表要给出明确提示，而不是静默返回空结果。"""
    raw = _make_xlsx([["题目", "答案"], ["A", "1"]], extra_sheet="空表",
                     extra_rows=[])
    with pytest.raises(importer.ImportError_) as exc:
        importer.parse_xlsx(raw, sheet="空表")
    assert "没有数据" in str(exc.value)


def test_parse_xlsx_skips_blank_rows():
    raw = _make_xlsx([["题目", "答案"], [None, None], ["A", "1"]])
    sheet = importer.parse_xlsx(raw)
    assert len(sheet.rows) == 1


# ---------------------------------------------------------------- 分派与拦截

def test_parse_upload_xls_rejected_with_clear_message():
    """旧版 .xls 不支持，要给出可操作的提示而不是 openpyxl 的异常。"""
    raw = importer.XLS_MAGIC + b"\x00" * 100
    with pytest.raises(importer.ImportError_) as exc:
        importer.parse_upload("old.xls", raw)
    assert "另存为" in str(exc.value)


def test_parse_upload_by_extension():
    raw = "题目,答案\nA,1\n".encode("utf-8")
    assert importer.parse_upload("data.csv", raw).rows[0] == ["A", "1"]


def test_parse_upload_xlsx_by_content():
    raw = _make_xlsx([["题目", "答案"], ["A", "1"]])
    assert importer.parse_upload("noext", raw).rows[0] == ["A", "1"]


def test_parse_upload_empty_raises():
    with pytest.raises(importer.ImportError_):
        importer.parse_upload("empty.csv", b"")


def test_parse_upload_unknown_format():
    with pytest.raises(importer.ImportError_):
        importer.parse_upload("x.bin", b"\x01\x02\x03\x04\x05")


# ---------------------------------------------------------------- 行构建

def _sheet(rows, headers=None):
    has_header = headers is not None
    return importer.ParsedSheet(
        headers=headers or [],
        rows=rows,
        has_header=has_header,
        encoding="utf-8",
        delimiter=",",
    )


def test_build_rows_basic():
    sheet = _sheet([["中国的首都是__", "北京", "A. 北京\nB. 上海", "填空"]],
                   headers=["题目", "答案", "选项", "类型"])
    mapping = importer.suggest_mapping(sheet.headers)
    items = importer.build_rows(sheet, mapping)
    assert len(items) == 1
    item = items[0]
    assert item["question"] == "中国的首都是__"
    assert item["answer"] == "北京"
    assert item["options"] == "A. 北京\nB. 上海"
    assert item["type"] == "填空"        # 存储层用中文
    assert item["_status"] == "ok"


def test_build_rows_converts_ocs_type_to_chinese():
    """OCS 词汇进来要落成中文存储。"""
    sheet = _sheet([["1+1=?", "2", "", "completion"]], headers=["题目", "答案", "选项", "类型"])
    items = importer.build_rows(sheet, importer.suggest_mapping(sheet.headers))
    assert items[0]["type"] == "填空"


def test_build_rows_joins_multi_answer_with_internal_separator():
    """多选答案在存储层用 ### 连接。"""
    sheet = _sheet([["以下哪些正确", "甲#乙#丙", "", "multiple"]],
                   headers=["题目", "答案", "选项", "类型"])
    items = importer.build_rows(sheet, importer.suggest_mapping(sheet.headers))
    assert items[0]["answer"] == "甲###乙###丙"


def test_build_rows_flags_missing_answer():
    sheet = _sheet([["只有题目", "", "", ""]], headers=["题目", "答案", "选项", "类型"])
    items = importer.build_rows(sheet, importer.suggest_mapping(sheet.headers))
    assert items[0]["_status"] == "missing-answer"


def test_build_rows_flags_in_file_duplicate():
    sheet = _sheet([["同一题", "A", "", ""], ["同一题", "B", "", ""]],
                   headers=["题目", "答案", "选项", "类型"])
    items = importer.build_rows(sheet, importer.suggest_mapping(sheet.headers))
    assert items[0]["_status"] == "ok"
    assert items[1]["_status"] == "dup-in-file"


def test_build_rows_skips_rows_without_question():
    sheet = _sheet([["", "有答案但没题目", "", ""], ["有题目", "A", "", ""]],
                   headers=["题目", "答案", "选项", "类型"])
    items = importer.build_rows(sheet, importer.suggest_mapping(sheet.headers))
    assert len(items) == 1
    assert items[0]["question"] == "有题目"


def test_build_rows_line_numbers_with_header():
    sheet = _sheet([["甲", "1"], ["乙", "2"]], headers=["题目", "答案"])
    items = importer.build_rows(sheet, importer.suggest_mapping(sheet.headers))
    assert [i["line"] for i in items] == [2, 3]


def test_build_rows_line_numbers_without_header():
    sheet = _sheet([["甲", "1"]])
    items = importer.build_rows(sheet, {0: 0, 1: 1} and {"question": 0, "answer": 1})
    assert items[0]["line"] == 1


def test_build_rows_normalizes_options_separators():
    """选项统一成 \n 分隔（OCS 期望的格式）。"""
    sheet = _sheet([["题目", "答案", "A. 甲|B. 乙"]], headers=["题目", "答案", "选项"])
    items = importer.build_rows(sheet, importer.suggest_mapping(sheet.headers))
    assert items[0]["options"] == "A. 甲\nB. 乙"


def test_build_rows_source_default_and_override():
    sheet = _sheet([["题目", "答案", ""]], headers=["题目", "答案", "来源"])
    items = importer.build_rows(sheet, importer.suggest_mapping(sheet.headers))
    assert items[0]["source"] == "import"

    sheet2 = _sheet([["题目", "答案", "我的题库"]], headers=["题目", "答案", "来源"])
    items2 = importer.build_rows(sheet2, importer.suggest_mapping(sheet2.headers))
    assert items2[0]["source"] == "我的题库"


def test_build_rows_tolerates_out_of_range_mapping():
    sheet = _sheet([["只有一列"]], headers=["题目"])
    items = importer.build_rows(sheet, {"question": 0, "answer": 9})
    assert items[0]["question"] == "只有一列"
    assert items[0]["answer"] == ""
    assert items[0]["_status"] == "missing-answer"


# ---------------------------------------------------------------- 汇总与清理

def test_summarize():
    items = [
        {"_status": "ok"}, {"_status": "ok"},
        {"_status": "dup-in-file"}, {"_status": "missing-answer"},
    ]
    assert importer.summarize(items) == {"ok": 2, "dup-in-file": 1, "missing-answer": 1}


def test_strip_internal():
    item = {"question": "q", "answer": "a", "_status": "ok", "line": 2}
    assert importer.strip_internal(item) == {"question": "q", "answer": "a", "line": 2}


def test_csv_export_has_bom():
    """中文 CSV 必须有 BOM，否则 Excel 打开乱码。"""
    out = importer.csv_export_bytes([{"id": 1, "question": "北京", "answer": "中国"}])
    assert out.startswith(b"\xef\xbb\xbf")
    assert "北京" in out.decode("utf-8-sig")


# ---------------------------------------------------------------- 端到端

def test_gbk_multiselect_end_to_end():
    """GBK CSV + 多选答案 -> 规范行。"""
    text = "题目,答案,类型\n以下哪些是语言,Python#Java,multiple\n"
    sheet = importer.parse_csv(text.encode("gb18030"))
    items = importer.build_rows(sheet, importer.suggest_mapping(sheet.headers))
    assert sheet.encoding == "gb18030"
    assert items[0]["answer"] == "Python###Java"
    assert items[0]["type"] == "多选"


# ---------------------------------------------------------------- 分列选项 + 字母答案

def test_split_option_columns_are_joined():
    """「选项A/B/C/D」四列要拼成一个选项串（中文题库导出常见格式）。"""
    sheet = _sheet(
        [["中国的首都是__", "北京", "上海", "广州", "深圳", "B", "单选"]],
        headers=["题目", "选项A", "选项B", "选项C", "选项D", "答案", "题型"],
    )
    items = importer.build_rows(sheet, importer.suggest_mapping(sheet.headers))
    assert len(items) == 1
    assert items[0]["options"] == "A. 北京\nB. 上海\nC. 广州\nD. 深圳"


def test_split_option_columns_feed_letter_answer():
    """分列选项 + 字母答案要转成选项内容，而不是留一个裸字母。"""
    sheet = _sheet(
        [["中国的首都是__", "北京", "上海", "广州", "深圳", "B", "单选"]],
        headers=["题目", "选项A", "选项B", "选项C", "选项D", "答案", "题型"],
    )
    items = importer.build_rows(sheet, importer.suggest_mapping(sheet.headers))
    assert items[0]["answer"] == "上海"
    assert items[0]["_raw_answer"] == "B"


def test_split_option_columns_multi_letter_answer():
    sheet = _sheet(
        [["以下哪些正确", "甲", "乙", "丙", "丁", "A,C,D", "多选"]],
        headers=["题目", "选项A", "选项B", "选项C", "选项D", "答案", "题型"],
    )
    items = importer.build_rows(sheet, importer.suggest_mapping(sheet.headers))
    assert items[0]["answer"] == "甲###丙###丁"


def test_letter_answer_without_options_is_kept_as_is():
    """没有选项时转不了，保持原样 —— 不猜。"""
    sheet = _sheet([["题目", "C", "", "单选"]], headers=["题目", "答案", "选项", "类型"])
    items = importer.build_rows(sheet, importer.suggest_mapping(sheet.headers))
    assert items[0]["answer"] == "C"
    assert "_raw_answer" not in items[0]


def test_chapter_tag_does_not_break_import():
    """带章节标注的题干要能正常导入（归一化负责剥掉后缀）。"""
    sheet = _sheet([["题目A（第一章 中国国防）", "答案", ""]],
                   headers=["题目", "答案", "选项"])
    items = importer.build_rows(sheet, importer.suggest_mapping(sheet.headers))
    assert items[0]["_status"] == "ok"
    assert items[0]["question"] == "题目A（第一章 中国国防）"
