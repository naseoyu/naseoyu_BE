"""CSV · DOCX · PDF 에서 비용 관측값 추출.

세 형식 모두 '표(행 목록)'로 바꾼 뒤 같은 해석 규칙을 쓴다.
  1) 기간이 행인 표   : 헤더 = [기간, 항목A, 항목B, ...]
  2) 항목이 행인 표   : 헤더 = [항목, 기간1, 기간2, ...]  (Excel ●PL 과 같은 배치)
  3) 세로형(long)     : 헤더 = [항목, 기간, 금액(, 단위)]
PDF 는 표 구조가 없으므로 '항목명 + 숫자들' 줄을 헤더 줄의 기간 순서에 맞춰 해석한다.
원본 파일은 디스크에 저장하지 않고 메모리에서만 읽는다.
"""
from __future__ import annotations

import csv
import io
import re
import zipfile
from dataclasses import dataclass, field

from .catalog import match_item, normalize
from .values import (
    KRW, PERIOD_HEADER_WORDS, Cell, Period, Unit, detect_unit, parse_cell, parse_period,
)

MAX_TABLE_ROWS, MAX_TABLE_COLS = 5000, 100
ITEM_HEADER_WORDS = {"항목", "비용항목", "계정", "계정명", "item", "costitem", "구분"}
AMOUNT_HEADER_WORDS = {"금액", "amount", "비용", "value", "값", "원가"}
UNIT_HEADER_WORDS = {"단위", "unit", "통화", "currency"}


class ExtractionError(Exception):
    def __init__(self, code: str, message: str, status: int = 422):
        super().__init__(message)
        self.code, self.status = code, status


@dataclass
class Observation:
    item: int
    period: Period | None
    cell: Cell
    unit: Unit
    location: str


@dataclass
class FileExtraction:
    file_name: str
    kind: str  # csv | docx | pdf
    present_items: dict[int, str] = field(default_factory=dict)  # 항목 → 위치(열/행)
    observations: list[Observation] = field(default_factory=list)
    periods: list[Period] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    tables_found: int = 0


# ------------------------------------------------------------- 공통 해석 ----
def _is_header_word(text: str, words: set[str]) -> bool:
    return normalize(text) in {normalize(w) for w in words}


def interpret_table(rows: list[list[str]], fx: FileExtraction, *, label: str, unit_hint: Unit | None) -> bool:
    rows = [[(c or "").strip() for c in r] for r in rows if any((c or "").strip() for c in r)]
    if len(rows) < 2:
        return False
    rows = rows[:MAX_TABLE_ROWS]
    width = max(len(r) for r in rows)
    if width > MAX_TABLE_COLS:
        raise ExtractionError("TOO_MANY_COLUMNS", f"{fx.file_name}: 열이 {MAX_TABLE_COLS}개를 초과합니다.")
    rows = [r + [""] * (width - len(r)) for r in rows]
    table_text = " ".join(" ".join(r) for r in rows[:3])
    unit = detect_unit(table_text) or unit_hint or KRW

    # 헤더 행: 위에서 5행 안에서 항목 또는 기간이 가장 많이 보이는 행
    def score(r: list[str]) -> int:
        return sum(1 for c in r if match_item(c, allow_contains=False) or parse_period(c))
    header_idx = max(range(min(5, len(rows))), key=lambda i: score(rows[i]))
    header, body = rows[header_idx], rows[header_idx + 1:]
    if not body:
        return False

    # 3) 세로형
    hnorm = [normalize(h) for h in header]
    item_col = next((i for i, h in enumerate(header) if _is_header_word(h, ITEM_HEADER_WORDS)), None)
    amount_col = next((i for i, h in enumerate(header) if _is_header_word(h, AMOUNT_HEADER_WORDS)), None)
    period_col = next((i for i, h in enumerate(header) if _is_header_word(h, PERIOD_HEADER_WORDS)), None)
    unit_col = next((i for i, h in enumerate(header) if _is_header_word(h, UNIT_HEADER_WORDS)), None)
    if item_col is not None and amount_col is not None and period_col is not None and item_col != period_col:
        found = False
        for r_i, r in enumerate(body, header_idx + 2):
            item = match_item(r[item_col])
            if item is None:
                continue
            period = parse_period(r[period_col])
            if period is None:
                fx.warnings.append(f"{label} {r_i}행: 기간 '{r[period_col]}' 을 해석할 수 없어 제외했습니다.")
                continue
            row_unit = (detect_unit(f"단위:{r[unit_col]}") if unit_col is not None and r[unit_col] else None) or unit
            fx.present_items.setdefault(item, f"{label} '{header[item_col]}' 열")
            fx.observations.append(Observation(item, period, parse_cell(r[amount_col]), row_unit, f"{label} {r_i}행"))
            found = True
        return found

    # 1) 기간이 행인 표: 헤더에 항목 열이 있고, 첫 열(또는 기간 열)이 기간
    item_cols = {i: match_item(h) for i, h in enumerate(header)}
    item_cols = {i: n for i, n in item_cols.items() if n is not None}
    pcol = period_col if period_col is not None else 0
    body_periods = [parse_period(r[pcol]) for r in body]
    if item_cols and sum(p is not None for p in body_periods) >= max(1, len(body) // 2):
        for i, n in item_cols.items():
            fx.present_items.setdefault(n, f"{label} '{header[i]}' 열")
        for r_i, (r, period) in enumerate(zip(body, body_periods), header_idx + 2):
            if period is None:
                if any(c for c in r):
                    fx.warnings.append(f"{label} {r_i}행: 기간 '{r[pcol]}' 을 해석할 수 없어 제외했습니다.")
                continue
            for i, n in item_cols.items():
                fx.observations.append(Observation(n, period, parse_cell(r[i]), unit, f"{label} {r_i}행 '{header[i]}' 열"))
        return True

    # 2) 항목이 행인 표: 헤더 셀이 기간, 첫 열(또는 항목 열)이 항목
    icol = item_col if item_col is not None else 0
    period_cols = {i: parse_period(h) for i, h in enumerate(header) if i != icol}
    period_cols = {i: p for i, p in period_cols.items() if p is not None}
    if period_cols:
        found = False
        for r_i, r in enumerate(body, header_idx + 2):
            n = match_item(r[icol])
            if n is None:
                continue
            found = True
            fx.present_items.setdefault(n, f"{label} {r_i}행 '{r[icol]}'")
            for i, p in period_cols.items():
                fx.observations.append(Observation(n, p, parse_cell(r[i]), unit, f"{label} {r_i}행 '{header[i]}' 열"))
        return found

    # 기간 정보 없이 '항목 | 금액' 만 있는 표
    if item_col is not None and amount_col is not None:
        found = False
        for r_i, r in enumerate(body, header_idx + 2):
            n = match_item(r[item_col])
            if n is not None:
                found = True
                fx.present_items.setdefault(n, f"{label} {r_i}행")
                fx.observations.append(Observation(n, None, parse_cell(r[amount_col]), unit, f"{label} {r_i}행"))
        if found:
            fx.warnings.append(f"{label}: 기간 열이 없어 금액을 기간에 연결할 수 없습니다(기간 미상).")
        return found
    return False


_NUM_TOKEN = re.compile(r"\d[\d,]*(?:\.\d+)?(?:백만원|천만원|십억원|억원|만원|천원|원|억)?|(?<!\w)[-–—](?!\w)|해당\s?없음|N/A", re.I)


def interpret_lines(lines: list[str], fx: FileExtraction, *, label: str, unit_hint: Unit | None) -> bool:
    """PDF/본문 텍스트: 기간 헤더 줄 + '항목명 숫자 숫자 …' 줄."""
    unit = detect_unit("\n".join(lines)) or unit_hint or KRW
    header: list[Period] = []
    found = False
    for ln_no, line in enumerate(lines, 1):
        tokens = line.split()
        periods = [p for p in (parse_period(t) for t in tokens) if p is not None]
        if len(periods) >= 2 and len(periods) >= len(tokens) - 2:
            header = periods
            continue
        m = re.search(r"\d|(?<!\w)[-–—](?!\w)|해당\s?없음|N/A", line, re.I)
        name_part = line[: m.start()] if m else line
        item = match_item(name_part) if name_part.strip() else None
        if item is None:
            continue
        values = _NUM_TOKEN.findall(line[len(name_part):]) if m else []
        fx.present_items.setdefault(item, f"{label} {ln_no}번째 줄")
        found = True
        if header and len(values) == len(header):
            for p, v in zip(header, values):
                fx.observations.append(Observation(item, p, parse_cell(v), unit, f"{label} {ln_no}번째 줄"))
        elif header and values:
            fx.warnings.append(f"{label} {ln_no}번째 줄 '{name_part.strip()}': 숫자 {len(values)}개가 기간 {len(header)}개와 맞지 않아 금액을 읽지 않았습니다.")
        elif values:
            fx.observations.append(Observation(item, None, parse_cell(values[0]), unit, f"{label} {ln_no}번째 줄"))
    return found


# --------------------------------------------------------------- 형식별 ----
def _decode_text(data: bytes, name: str) -> str:
    if b"\x00" in data:
        raise ExtractionError("INVALID_FORMAT", f"{name}: 텍스트(CSV) 파일이 아닙니다.")
    for enc in ("utf-8-sig", "cp949"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ExtractionError("INVALID_ENCODING", f"{name}: UTF-8 또는 CP949 로 읽을 수 없습니다.")


def extract_csv(data: bytes, name: str) -> FileExtraction:
    text = _decode_text(data, name)
    try:
        rows = list(csv.reader(io.StringIO(text)))
    except csv.Error as exc:
        raise ExtractionError("CSV_PARSE_ERROR", f"{name}: CSV 구조 오류 ({exc}).") from None
    fx = FileExtraction(name, "csv")
    if not rows:
        raise ExtractionError("EMPTY_FILE", f"{name}: 빈 파일입니다.")
    fx.tables_found = 1
    if not interpret_table(rows, fx, label="CSV", unit_hint=detect_unit(text[:500])):
        fx.warnings.append("CSV 에서 비용 항목 열/행을 찾지 못했습니다. 25개 표준 항목명 또는 영문 키를 사용하세요.")
    return fx


def extract_docx(data: bytes, name: str) -> FileExtraction:
    if not data.startswith(b"PK\x03\x04"):
        raise ExtractionError("INVALID_FORMAT", f"{name}: DOCX 형식이 아닙니다.")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if "word/document.xml" not in z.namelist():
                raise ExtractionError("INVALID_FORMAT", f"{name}: Word 문서 구조가 아닙니다.")
        import docx  # python-docx
        doc = docx.Document(io.BytesIO(data))
    except ExtractionError:
        raise
    except Exception:
        raise ExtractionError("FILE_UNREADABLE", f"{name}: 손상되었거나 읽을 수 없는 DOCX 입니다.") from None
    fx = FileExtraction(name, "docx")
    paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
    unit_hint = detect_unit("\n".join(paragraphs))
    for t_i, table in enumerate(doc.tables, 1):
        fx.tables_found += 1
        rows = [[cell.text for cell in row.cells] for row in table.rows]
        interpret_table(rows, fx, label=f"표{t_i}", unit_hint=unit_hint)
    if not fx.tables_found:
        fx.warnings.append("문서에 표가 없습니다. 본문 줄에서 항목명과 금액을 찾습니다.")
    interpret_lines(paragraphs, fx, label="본문", unit_hint=unit_hint)
    return fx


def extract_pdf(data: bytes, name: str) -> FileExtraction:
    if not data.startswith(b"%PDF-"):
        raise ExtractionError("INVALID_FORMAT", f"{name}: PDF 형식이 아닙니다.")
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ExtractionError("PDF_ENCRYPTED", f"{name}: 암호화된 PDF 는 읽을 수 없습니다.")
        text = "\n".join((page.extract_text() or "") for page in reader.pages[:200])
    except ExtractionError:
        raise
    except Exception:
        raise ExtractionError("FILE_UNREADABLE", f"{name}: 손상되었거나 읽을 수 없는 PDF 입니다.") from None
    fx = FileExtraction(name, "pdf")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        fx.warnings.append("PDF 에서 텍스트를 찾지 못했습니다(스캔본은 문자 인식이 필요합니다).")
        return fx
    interpret_lines(lines, fx, label="PDF", unit_hint=detect_unit(text))
    return fx


EXTRACTORS = {".csv": extract_csv, ".docx": extract_docx, ".pdf": extract_pdf}


def extract_file(data: bytes, name: str) -> FileExtraction:
    ext = "." + name.rsplit(".", 1)[-1].casefold() if "." in name else ""
    if ext not in EXTRACTORS:
        raise ExtractionError("UNSUPPORTED_TYPE", f"{name}: CSV, DOCX, PDF 만 지원합니다.", 415)
    if not data:
        raise ExtractionError("EMPTY_FILE", f"{name}: 빈 파일입니다.")
    fx = EXTRACTORS[ext](data, name)
    fx.periods = sorted({o.period for o in fx.observations if o.period is not None}, key=lambda p: p.sort_key)
    return fx
