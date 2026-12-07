"""셀 값·기간·금액 단위 해석.

원칙
- 빈칸과 0 을 구분한다. '0' 은 명시적 0원(실제 값), 빈칸은 누락.
- '-' 같은 대시는 회계 관행상 0 일 수도 있지만 판단 근거가 없으므로 0 으로 바꾸지 않고 누락(blank)으로 둔다.
- '해당없음', 'N/A' 는 '적용되지 않음'(not_applicable) 으로 분리한다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

CellKind = Literal["value", "zero", "blank", "dash", "not_applicable", "invalid"]

NOT_APPLICABLE = {"해당없음", "해당사항없음", "na", "n/a", "notapplicable", "미적용", "적용안함"}
DASHES = {"-", "–", "—", "−", "--"}

# 단위 → 원 환산 배수. USD 는 환율이 필요하므로 별도 처리.
UNIT_WORDS = [("백만원", 1_000_000), ("천만원", 10_000_000), ("십억원", 1_000_000_000), ("억원", 100_000_000),
              ("만원", 10_000), ("천원", 1_000), ("원", 1), ("krw", 1)]
UNIT_HINT_RE = re.compile(r"(?:단위|unit)\s*[:：]?\s*\(?\s*(백만원|천만원|십억원|억원|만원|천원|원|krw|usd|달러|\$)", re.I)


@dataclass(frozen=True)
class Unit:
    code: str  # KRW | USD
    multiplier: float  # KRW 환산 배수 (USD 는 달러 배수)
    label: str


KRW = Unit("KRW", 1, "원")


def detect_unit(text: str) -> Unit | None:
    m = UNIT_HINT_RE.search(text or "")
    if not m:
        return None
    word = m.group(1).casefold()
    if word in ("usd", "달러", "$"):
        return Unit("USD", 1, "USD")
    for w, mult in UNIT_WORDS:
        if word == w:
            return Unit("KRW", mult, w)
    return None


@dataclass(frozen=True)
class Cell:
    kind: CellKind
    amount: float | None  # 단위 환산 전 숫자
    raw: str
    unit: Unit | None = None  # 셀 자체에 붙은 단위(예: '1.2억원', '$300')


_NUM_RE = re.compile(r"^[+]?\d+(?:\.\d+)?$")


def parse_cell(raw: object) -> Cell:
    text = "" if raw is None else str(raw).strip()
    if text == "":
        return Cell("blank", None, text)
    if text in DASHES:
        return Cell("dash", None, text)
    if re.sub(r"[\s_]", "", text.casefold()) in NOT_APPLICABLE:
        return Cell("not_applicable", None, text)
    t = text.replace(",", "").replace(" ", "").replace("₩", "")
    unit = None
    if t.startswith("$") or t.casefold().endswith("usd"):
        unit = Unit("USD", 1, "USD")
        t = t.lstrip("$")
        t = re.sub(r"usd$", "", t, flags=re.I)
    else:
        for w, mult in UNIT_WORDS:
            if t.casefold().endswith(w):
                unit = Unit("KRW", mult, w)
                t = t[: -len(w)]
                break
        else:
            if t.endswith("억"):
                unit, t = Unit("KRW", 100_000_000, "억원"), t[:-1]
    if t.startswith("(") and t.endswith(")") or t.startswith("-"):
        return Cell("invalid", None, text)  # 음수 비용은 받지 않는다
    if not _NUM_RE.match(t):
        return Cell("invalid", None, text)
    value = float(t)
    return Cell("zero" if value == 0 else "value", value, text, unit)


# ------------------------------------------------------------------ 기간 ----
FORECAST_LABELS = {
    "y-1": "yMinus1", "y-1년차": "yMinus1", "y-1년": "yMinus1", "yminus1": "yMinus1",
    "y": "y0", "y년": "y0", "y0": "y0", "y년차": "y0",
    "y+1": "yPlus1", "y+1년": "yPlus1", "y+1년차": "yPlus1", "yplus1": "yPlus1",
    "y+2": "yPlus2", "y+2년": "yPlus2", "y+2년차": "yPlus2", "yplus2": "yPlus2",
    "y+3": "yPlus3", "y+3년": "yPlus3", "y+3년차": "yPlus3", "yplus3": "yPlus3",
    "y+4": "yPlus4", "y+4년": "yPlus4", "y+4년차": "yPlus4", "yplus4": "yPlus4",
}
FORECAST_ORDER = ("yMinus1", "y0", "yPlus1", "yPlus2", "yPlus3", "yPlus4")
_MONTH_RES = [
    re.compile(r"^(\d{4})[-./](\d{1,2})$"),
    re.compile(r"^(\d{4})년(\d{1,2})월$"),
    re.compile(r"^(\d{4})(\d{2})$"),
]
_YEAR_RE = re.compile(r"^(\d{4})년?$")

Granularity = Literal["monthly", "model_period", "calendar_year"]


@dataclass(frozen=True)
class Period:
    key: str  # 2026-10 | yMinus1 | 2027
    granularity: Granularity

    @property
    def sort_key(self) -> tuple:
        if self.granularity == "model_period":
            return (0, FORECAST_ORDER.index(self.key))
        return (0, self.key)


def parse_period(raw: object) -> Period | None:
    text = re.sub(r"\s", "", "" if raw is None else str(raw)).casefold()
    if not text:
        return None
    if text in FORECAST_LABELS:
        return Period(FORECAST_LABELS[text], "model_period")
    for rx in _MONTH_RES:
        m = rx.match(text)
        if m:
            y, mo = int(m.group(1)), int(m.group(2))
            if 2000 <= y <= 2100 and 1 <= mo <= 12:
                return Period(f"{y:04d}-{mo:02d}", "monthly")
    m = _YEAR_RE.match(text)
    if m and 2000 <= int(m.group(1)) <= 2100:
        return Period(m.group(1), "calendar_year")
    return None


PERIOD_HEADER_WORDS = {"기간", "period", "월", "month", "연월", "년월", "구분", "date", "일자", "년도", "연도", "year"}
