"""여러 파일의 추출 결과를 25개 항목 × 기간 표로 합치고, 칸마다 상태를 판정한다.

칸 상태 (cell status)
- actual            : 파일에서 읽은 실제 금액 (> 0)
- reported_zero     : 파일에 명시된 0원 → 누락 아님, 실제 값 0
- blank_value       : 항목(열/행)은 있으나 해당 기간 값이 비어 있음 ('-' 포함, 0 으로 간주하지 않음)
- column_missing    : CSV 에 해당 항목 열/행 자체가 없음
- not_found_in_document : DOCX/PDF 에서 항목을 찾지 못함
- not_applicable    : 파일에 '해당없음/N/A' 로 표시됨
- invalid_value     : 숫자로 해석할 수 없거나 음수, 또는 USD 인데 환율 미입력
- conflict          : 여러 파일에서 같은 항목·기간 값이 서로 다름 (어느 쪽도 임의 선택하지 않음)
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .catalog import BY_NUMBER, ITEMS
from .extract import FileExtraction, Observation
from .values import Period

MISSING_STATUSES = {"blank_value", "column_missing", "not_found_in_document", "invalid_value"}
ACTUAL_STATUSES = {"actual", "reported_zero"}


@dataclass
class GridCell:
    status: str
    value_krw: float | None = None
    source: str | None = None  # "파일명 · 위치"
    raw: str | None = None
    note: str | None = None


@dataclass
class Grid:
    periods: list[Period]
    granularity: str | None
    cells: dict[int, dict[str, GridCell]] = field(default_factory=dict)  # item → period key → cell
    warnings: list[str] = field(default_factory=list)
    unspecified: dict[int, GridCell] = field(default_factory=dict)  # 기간 미상 값(분석 제외)


class GridError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _to_krw(o: Observation, fx: float | None) -> tuple[float | None, str | None]:
    unit = o.cell.unit or o.unit
    if o.cell.amount is None:
        return None, None
    if unit.code == "USD":
        if fx is None:
            return None, "USD 금액이지만 사용자 환율이 입력되지 않아 원화로 환산하지 않았습니다."
        return o.cell.amount * unit.multiplier * fx, f"USD × 환율 {fx:,.2f}"
    return o.cell.amount * unit.multiplier, (None if unit.multiplier == 1 else f"단위 {unit.label} 환산")


def build_grid(files: list[FileExtraction], user_fx: float | None) -> Grid:
    unique = {p for f in files for p in f.periods}
    grans = {p.granularity for p in unique}
    if len(grans) > 1:
        raise GridError("MIXED_PERIODS", "파일마다 기간 단위가 다릅니다(월별/연차/연도 혼합). 한 가지 단위로 맞춰 업로드하세요.")
    periods = sorted(unique, key=lambda p: p.sort_key)
    grid = Grid(periods=periods, granularity=next(iter(grans)) if grans else None)
    present: dict[int, list[str]] = {}
    for f in files:
        for item, loc in f.present_items.items():
            present.setdefault(item, []).append(f"{f.file_name} · {loc}")
    kinds = {f.kind for f in files}

    for item in ITEMS:
        row: dict[str, GridCell] = {}
        if item.number not in present:
            status = "column_missing" if kinds == {"csv"} else "not_found_in_document"
            for p in periods:
                row[p.key] = GridCell(status, note="업로드한 파일에서 항목을 찾지 못했습니다.")
            grid.cells[item.number] = row
            continue
        obs_by_period: dict[str, list[tuple[Observation, str]]] = {}
        for f in files:
            for o in f.observations:
                if o.item != item.number:
                    continue
                if o.period is None:
                    v, note = _to_krw(o, user_fx)
                    grid.unspecified[item.number] = GridCell("unspecified_period", v, f"{f.file_name} · {o.location}", o.cell.raw, note)
                    continue
                obs_by_period.setdefault(o.period.key, []).append((o, f.file_name))
        for p in periods:
            entries = obs_by_period.get(p.key, [])
            cells = []
            for o, fname in entries:
                src = f"{fname} · {o.location}"
                k = o.cell.kind
                if k in ("value", "zero"):
                    v, note = _to_krw(o, user_fx)
                    if v is None:
                        cells.append(GridCell("invalid_value", None, src, o.cell.raw, note))
                    else:
                        cells.append(GridCell("actual" if v > 0 else "reported_zero", v, src, o.cell.raw, note))
                elif k == "not_applicable":
                    cells.append(GridCell("not_applicable", None, src, o.cell.raw, "파일에 해당없음으로 표시"))
                elif k == "invalid":
                    cells.append(GridCell("invalid_value", None, src, o.cell.raw, "숫자로 해석할 수 없거나 음수입니다."))
                else:
                    note = "'-' 표기는 0원으로 간주하지 않고 비어 있는 값으로 처리했습니다." if k == "dash" else None
                    cells.append(GridCell("blank_value", None, src, o.cell.raw, note))
            row[p.key] = _merge(cells, item.number, p.key, grid)
        grid.cells[item.number] = row
    return grid


def _merge(cells: list[GridCell], item: int, period: str, grid: Grid) -> GridCell:
    if not cells:
        return GridCell("blank_value", note="항목은 있으나 이 기간 값이 없습니다.")
    valued = [c for c in cells if c.status in ACTUAL_STATUSES]
    if valued:
        distinct = {round(c.value_krw or 0, 2) for c in valued}
        if len(distinct) > 1:
            grid.warnings.append(f"{BY_NUMBER[item].label} {period}: 파일 간 금액이 달라 값을 사용하지 않았습니다.")
            return GridCell("conflict", None, " / ".join(c.source or "" for c in valued),
                            note="여러 파일의 값이 서로 다릅니다. 하나로 정리해 다시 업로드하세요.")
        if len(valued) > 1:
            grid.warnings.append(f"{BY_NUMBER[item].label} {period}: 같은 값이 여러 파일에 있어 한 번만 반영했습니다.")
        return valued[0]
    for status in ("not_applicable", "invalid_value", "blank_value"):
        for c in cells:
            if c.status == status:
                return c
    return cells[0]
