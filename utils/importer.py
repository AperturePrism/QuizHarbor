"""CSV / XLSX 解析与列映射。

设计要点：
- 编码探测是确定性的（BOM -> UTF-8 -> GB18030），不引入 chardet 之类的
  统计探测器。中文 Excel 导出的 CSV 绝大多数是 GBK/GB18030，确定性方案
  比统计猜测更可靠。
- 纯函数，不依赖 Flask，便于单测。
- 只做解析和规整，不碰数据库。
"""

from __future__ import annotations

import csv
import datetime as _dt
import io
import re
from dataclasses import dataclass, field
from typing import Any

from utils import ocs

# 预览最多返回多少行（避免大表塞爆响应）
MAX_PREVIEW_ROWS = 500

# 旧版 .xls（OLE2 复合文档）魔数，openpyxl 不支持
XLS_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ZIP_MAGIC = b"PK\x03\x04"


class ImportError_(Exception):
    """导入格式错误（面向用户，消息可直接展示）。"""


# ---------------------------------------------------------------- 列名别名

COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "question": (
        "question", "title", "q", "题目", "问题", "题干", "试题",
        "题目内容", "问题内容", "题目描述",
    ),
    "answer": (
        "answer", "anwser", "a", "正确答案", "答案", "参考答案",
        "答案内容", "正确选项",
    ),
    "options": (
        "options", "option", "choices", "choice", "选项", "备选",
        "可选项", "选项内容", "备选项",
    ),
    # 分列选项：一张表把选项拆成「选项A / 选项B / 选项C / 选项D」四列。
    # 中文题库导出很常见，必须识别，否则选项整列丢失、答案只剩字母。
    "option_a": ("选项a", "选项1", "optiona", "option1", "a选项", "选项一"),
    "option_b": ("选项b", "选项2", "optionb", "option2", "b选项", "选项二"),
    "option_c": ("选项c", "选项3", "optionc", "option3", "c选项", "选项三"),
    "option_d": ("选项d", "选项4", "optiond", "option4", "d选项", "选项四"),
    "option_e": ("选项e", "选项5", "optione", "option5", "e选项", "选项五"),
    "option_f": ("选项f", "选项6", "optionf", "option6", "f选项", "选项六"),
    "type": (
        "type", "questiontype", "question_type", "qtype", "类型",
        "题型", "题目类型",
    ),
    "source": ("source", "来源", "出处"),
    # 下面这些列导入时接受但忽略
    "id": ("id", "编号", "序号"),
    "created_at": ("created_at", "创建时间", "时间", "日期"),
}

CANONICAL_FIELDS = ("question", "answer", "options", "type", "source")

# 分列选项的字段名（映射里出现任意一个就按列拼选项）
SPLIT_OPTION_FIELDS = ("option_a", "option_b", "option_c",
                       "option_d", "option_e", "option_f")


def _normalize_header_cell(value: Any) -> str:
    """表头单元格归一化：小写、去空白与常见标点。"""
    text = _cell_to_text(value).lower()
    return re.sub(r"[\s　_\-\*\(\)（）:：?？]", "", text)


def _alias_lookup() -> dict[str, str]:
    table: dict[str, str] = {}
    for canonical, names in COLUMN_ALIASES.items():
        for name in names:
            table[_normalize_header_cell(name)] = canonical
    return table


# ---------------------------------------------------------------- 编码探测

def sniff_encoding(raw: bytes) -> tuple[str, bool]:
    """探测文本编码。

    返回 (编码名, 是否可信)。credible=False 表示是兜底结果，可能有乱码。
    """
    if raw.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig", True
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        return "utf-16", True

    try:
        raw.decode("utf-8")
        return "utf-8", True
    except UnicodeDecodeError:
        pass

    # GB18030 是 GBK / GB2312 的超集，能覆盖更多生僻字
    for candidate in ("gb18030", "big5"):
        try:
            raw.decode(candidate)
            return candidate, True
        except UnicodeDecodeError:
            continue

    return "utf-8", False


def decode_text(raw: bytes, encoding: str | None = None) -> tuple[str, str, bool]:
    """解码字节。返回 (文本, 实际编码, 是否可信)。

    显式传入 encoding 时以调用方为准。
    """
    if encoding:
        try:
            return raw.decode(encoding), encoding, True
        except (UnicodeDecodeError, LookupError):
            # 指定的编码解不开，退回自动探测
            pass
    enc, credible = sniff_encoding(raw)
    if credible:
        return raw.decode(enc), enc, True
    return raw.decode(enc, errors="replace"), enc, False


def sniff_delimiter(sample: str) -> str:
    """探测 CSV 分隔符，失败时回退逗号。"""
    if not sample.strip():
        return ","
    try:
        dialect = csv.Sniffer().sniff(sample[:8192], delimiters=",;\t|")
        return dialect.delimiter
    except csv.Error:
        pass
    # 手工兜底：统计首行各候选分隔符出现次数
    first_line = sample.splitlines()[0] if sample.splitlines() else ""
    best, best_count = ",", 0
    for candidate in (",", ";", "\t", "|"):
        count = first_line.count(candidate)
        if count > best_count:
            best, best_count = candidate, count
    return best


# ---------------------------------------------------------------- 单元格转换

def _cell_to_text(value: Any) -> str:
    """把单元格值转成规整字符串。

    关键处理：
    - None -> ""
    - datetime/date -> ISO 字符串（直接塞给 sqlite 会报 InterfaceError）
    - float 整数 -> 去掉 .0（Excel 会把 80 读成 80.0，会污染 "80###443" 这类答案）
    - 其他 float -> 原样但去掉多余尾零
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return "对" if value else "错"
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return value.isoformat(sep=" ") if isinstance(value, _dt.datetime) else value.isoformat()
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return repr(value).rstrip("0").rstrip(".")
    if isinstance(value, int):
        return str(value)
    return str(value).strip()


# 列名别名查找表：依赖 _cell_to_text，必须在它之后构建
_ALIAS_TABLE = _alias_lookup()


# ---------------------------------------------------------------- 解析结果

@dataclass
class ParsedSheet:
    headers: list[str] = field(default_factory=list)
    rows: list[list[str]] = field(default_factory=list)
    has_header: bool = False
    encoding: str = ""
    delimiter: str = ""
    sheets: list[str] = field(default_factory=list)
    truncated: bool = False
    encoding_credible: bool = True


# ---------------------------------------------------------------- 表头识别

def detect_header(rows: list[list[Any]]) -> bool:
    """判断首行是否为表头。

    条件：至少 2 个单元格命中列名别名，且没有明显的长文本单元格
    （表头通常都是短词）。
    """
    if not rows:
        return False
    first = rows[0]
    hits = sum(
        1 for cell in first
        if _cell_to_text(cell) and _normalize_header_cell(cell) in _ALIAS_TABLE
    )
    if hits < 2:
        # 单列文件（只有题目列）也允许识别
        if hits == 1 and len(first) <= 2:
            return True
        return False
    # 表头不应出现很长的自由文本
    long_cells = sum(1 for cell in first if len(_cell_to_text(cell)) > 40)
    return long_cells == 0


def suggest_mapping(headers: list[str] | None,
                    sample_rows: list[list[Any]] | None = None) -> dict[str, int]:
    """推断 字段 -> 列下标 的映射。

    有表头时按别名匹配；无表头时按内容特征猜测。
    """
    if headers:
        mapping: dict[str, int] = {}
        for index, header in enumerate(headers):
            canonical = _ALIAS_TABLE.get(_normalize_header_cell(header))
            if canonical and canonical not in mapping:
                mapping[canonical] = index
        if "question" in mapping and "answer" in mapping:
            return mapping
        # 表头不全，用位置补齐
        return _positional_mapping(len(headers), mapping)

    if sample_rows:
        return _infer_mapping_by_content(sample_rows)
    return {}


def _positional_mapping(column_count: int,
                        seed: dict[str, int] | None = None) -> dict[str, int]:
    """按常见列序补齐映射：题目、答案、选项、类型。"""
    mapping = dict(seed or {})
    order = ("question", "answer", "options", "type")
    used = set(mapping.values())
    next_slot = 0
    for canonical in order:
        if canonical in mapping:
            continue
        while next_slot in used and next_slot < column_count:
            next_slot += 1
        if next_slot < column_count:
            mapping[canonical] = next_slot
            used.add(next_slot)
            next_slot += 1
    return mapping


def _infer_mapping_by_content(rows: list[list[Any]]) -> dict[str, int]:
    """无表头时按内容特征猜列：最长的文本列是题目，次之是答案。"""
    if not rows:
        return {}
    column_count = max(len(r) for r in rows)
    stats: list[tuple[int, float, float]] = []
    for col in range(column_count):
        values = [_cell_to_text(r[col]) for r in rows if col < len(r)]
        values = [v for v in values if v]
        if not values:
            stats.append((col, 0.0, 0.0))
            continue
        avg_len = sum(len(v) for v in values) / len(values)
        # 含换行的列更可能是选项
        newline_ratio = sum(1 for v in values if "\n" in v) / len(values)
        stats.append((col, avg_len, newline_ratio))

    mapping: dict[str, int] = {}
    # 选项列：换行率高的
    option_cols = [c for c, _, nl in stats if nl > 0.3]
    if option_cols:
        mapping["options"] = option_cols[0]
    # 题目列：平均长度最长的非选项列
    remaining = [s for s in stats if s[0] not in mapping.values() and s[1] > 0]
    remaining.sort(key=lambda s: s[1], reverse=True)
    if remaining:
        mapping["question"] = remaining[0][0]
    if len(remaining) > 1:
        mapping["answer"] = remaining[1][0]
    return mapping


# ---------------------------------------------------------------- 解析

def parse_csv(raw: bytes, encoding: str | None = None,
              delimiter: str | None = None) -> ParsedSheet:
    text, enc_used, credible = decode_text(raw, encoding)
    sep = delimiter or sniff_delimiter(text)

    reader = csv.reader(io.StringIO(text, newline=""), delimiter=sep)
    all_rows: list[list[str]] = []
    for row in reader:
        if not row or all(not _cell_to_text(c) for c in row):
            continue  # 跳过空行
        all_rows.append([_cell_to_text(c) for c in row])

    if not all_rows:
        raise ImportError_("CSV 文件没有可解析的数据行")

    has_header = detect_header(all_rows)
    headers = all_rows[0] if has_header else []
    data_rows = all_rows[1:] if has_header else all_rows

    truncated = len(data_rows) > MAX_PREVIEW_ROWS
    return ParsedSheet(
        headers=headers,
        rows=data_rows[:MAX_PREVIEW_ROWS],
        has_header=has_header,
        encoding=enc_used,
        delimiter=sep,
        truncated=truncated,
        encoding_credible=credible,
    )


def parse_xlsx(raw: bytes, sheet: str | None = None) -> ParsedSheet:
    try:
        import openpyxl
    except ImportError as exc:  # pragma: no cover
        raise ImportError_("服务器缺少 openpyxl，无法解析 xlsx，请改用 CSV") from exc

    try:
        # read_only 避免大表吃内存；data_only 让公式返回缓存值
        book = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    except Exception as exc:
        raise ImportError_(f"xlsx 解析失败：{exc}") from exc

    try:
        sheet_names = list(book.sheetnames)
        if not sheet_names:
            raise ImportError_("xlsx 文件里没有工作表")
        target = sheet if sheet and sheet in sheet_names else sheet_names[0]
        worksheet = book[target]

        all_rows: list[list[str]] = []
        for row in worksheet.iter_rows(values_only=True):
            cells = [_cell_to_text(c) for c in row]
            if not any(cells):
                continue
            all_rows.append(cells)
    finally:
        book.close()

    if not all_rows:
        raise ImportError_(f"工作表「{target}」没有数据")

    has_header = detect_header(all_rows)
    headers = all_rows[0] if has_header else []
    data_rows = all_rows[1:] if has_header else all_rows

    truncated = len(data_rows) > MAX_PREVIEW_ROWS
    return ParsedSheet(
        headers=headers,
        rows=data_rows[:MAX_PREVIEW_ROWS],
        has_header=has_header,
        encoding="",
        delimiter="",
        sheets=sheet_names,
        truncated=truncated,
    )


def parse_upload(filename: str, raw: bytes,
                 encoding: str | None = None,
                 delimiter: str | None = None,
                 sheet: str | None = None) -> ParsedSheet:
    """按文件类型分派解析。"""
    if not raw:
        raise ImportError_("文件是空的")

    name = (filename or "").lower()

    if raw.startswith(XLS_MAGIC):
        raise ImportError_(
            "不支持旧版 .xls 格式，请用 Excel 另存为 .xlsx 或 .csv 后重新上传"
        )

    if name.endswith(".xlsx") or name.endswith(".xlsm") or raw.startswith(ZIP_MAGIC):
        return parse_xlsx(raw, sheet=sheet)

    if name.endswith(".csv") or name.endswith(".txt") or name.endswith(".tsv"):
        return parse_csv(raw, encoding=encoding, delimiter=delimiter)

    # 没有扩展名时按内容猜
    head = raw[:512]
    if b"," in head or b"\t" in head or b";" in head:
        return parse_csv(raw, encoding=encoding, delimiter=delimiter)

    raise ImportError_("无法识别的文件格式，支持 .csv / .tsv / .xlsx")


# ---------------------------------------------------------------- 行构建

def _join_split_options(cell) -> str:
    """把「选项A / 选项B / ...」这类分列选项拼成一个选项串。

    拼出来带 ``A. `` 前缀，与单列写法（``A. 甲``）一致，后续走同一条
    拆分/归一化路径。全空时返回空串。
    """
    parts: list[str] = []
    for index, field_name in enumerate(SPLIT_OPTION_FIELDS):
        value = cell(field_name).strip()
        if not value:
            continue
        letter = chr(ord("A") + index)
        # 单元格里已经自带「A.」前缀时不重复加
        if re.match(rf"^\s*{letter}\s*[、.．)）:：]", value, re.IGNORECASE):
            parts.append(value)
        else:
            parts.append(f"{letter}. {value}")
    return "\n".join(parts)


def build_rows(sheet: ParsedSheet, mapping: dict[str, Any],
               default_source: str = "import") -> list[dict[str, Any]]:
    """把解析结果按映射转成规范行，附带行号与校验状态。"""
    result: list[dict[str, Any]] = []
    seen: set[str] = set()

    for offset, row in enumerate(sheet.rows):
        line_no = offset + (2 if sheet.has_header else 1)

        def cell(field_name: str) -> str:
            index = mapping.get(field_name)
            if index is None:
                return ""
            try:
                index = int(index)
            except (TypeError, ValueError):
                return ""
            return row[index] if 0 <= index < len(row) else ""

        question = cell("question").strip()
        if not question:
            continue  # 完全空行或没有题目，直接跳过

        answer = ocs.to_internal_answer(cell("answer"), separator="#")
        # 选项有两种来源：单列（A.xx / 换行分隔）或分列（选项A/B/C/D）。
        # 分列时按字母顺序拼成换行分隔的选项串，并带上 A. 前缀，
        # 与单列写法保持一致。
        options = cell("options")
        if not options.strip():
            options = _join_split_options(cell)
        options = ocs.join_options(ocs.split_options(options))
        declared = cell("type")
        # 存储层用中文题型
        qtype = ocs.to_zh(declared) or ocs.to_zh(ocs.guess_type(question, options, declared))
        source = cell("source").strip() or default_source

        # 字母答案（C / A,C / ABCD）转成选项内容 —— OCS 只认选项内容，
        # 字母会被判「答案和选项不匹配」。转不了就保留原样，由校验标出来。
        letter_answer = answer
        if options.strip():
            converted = ocs.letters_to_options(answer, options)
            if converted is not None:
                answer = converted

        item = {
            "line": line_no,
            "question": question,
            "answer": answer,
            "options": options,
            "type": qtype,
            "source": source,
            "_status": "ok",
        }
        # 原始字母答案留在内部字段里，导入结果页能看到「A,C -> 选项内容」
        if letter_answer != answer:
            item["_raw_answer"] = letter_answer

        if not answer:
            item["_status"] = "missing-answer"
        elif question in seen:
            item["_status"] = "dup-in-file"
        seen.add(question)

        result.append(item)

    return result


def summarize(items: list[dict[str, Any]]) -> dict[str, int]:
    """统计各校验状态的行数。"""
    summary = {"ok": 0, "dup-in-file": 0, "missing-answer": 0}
    for item in items:
        status = item.get("_status", "ok")
        summary[status] = summary.get(status, 0) + 1
    return summary


def strip_internal(item: dict[str, Any]) -> dict[str, Any]:
    """去掉下划线开头的内部字段，用于落库。"""
    return {k: v for k, v in item.items() if not k.startswith("_")}


def csv_export_bytes(rows: list[dict[str, Any]]) -> bytes:
    """导出 CSV，带 UTF-8 BOM 以便 Excel 正确识别中文。"""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["id", "question", "answer", "options", "type", "source", "created_at"])
    for row in rows:
        writer.writerow([
            row.get("id", ""), row.get("question", ""), row.get("answer", ""),
            row.get("options", ""), row.get("type", ""), row.get("source", ""),
            row.get("created_at", ""),
        ])
    # Excel 在 Windows 上默认按 GBK 解析无 BOM 的 CSV，中文会乱码
    return ("﻿" + buffer.getvalue()).encode("utf-8")
