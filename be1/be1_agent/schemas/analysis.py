"""BE 1 입력/출력 Pydantic 모델.

- 입력(CostInput): BE 2 가 전처리해 넘기는 공통 구조. 여기서는 '검증 인터페이스'만 담당한다.
- 출력(AnalysisResult): BE 2 / FE 가 그대로 사용하는 최종 JSON 구조.
"""
from __future__ import annotations

import math
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def month_ordinal(month: str) -> int:
    """'YYYY-MM' -> 연속 정수 (간격 계산용)."""
    year, mon = month.split("-")
    return int(year) * 12 + int(mon) - 1


# ---------------------------------------------------------------- 입력 ----
class CostRecord(BaseModel):
    """월별 비용 한 행. 'month' 외의 모든 키는 비용 항목(숫자 또는 null)이다."""

    model_config = ConfigDict(extra="allow")

    month: str

    @field_validator("month", mode="before")
    @classmethod
    def _check_month(cls, v: Any) -> str:
        if not isinstance(v, str):
            raise ValueError("month 는 'YYYY-MM' 형식의 문자열이어야 합니다.")
        v = v.strip()
        if re.fullmatch(r"\d{4}", v):
            raise ValueError(
                f"month '{v}' 는 연간 값입니다. 월별 시계열 분석에는 'YYYY-MM' 형식의 월별 데이터가 필요합니다."
            )
        if not MONTH_RE.fullmatch(v):
            raise ValueError(f"month '{v}' 가 'YYYY-MM' 형식이 아닙니다.")
        return v

    @model_validator(mode="after")
    def _check_costs(self) -> "CostRecord":
        for name, value in (self.model_extra or {}).items():
            if value is None:  # 누락값: 0 으로 바꾸지 않고 그대로 보존 -> 품질 검사에서 보고
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{self.month}: 비용 항목 '{name}' 값이 숫자가 아닙니다.")
            if not math.isfinite(value):
                raise ValueError(f"{self.month}: 비용 항목 '{name}' 값이 유한한 숫자가 아닙니다.")
            if value < 0:
                raise ValueError(f"{self.month}: 비용 항목 '{name}' 값이 음수입니다.")
        return self

    @property
    def costs(self) -> dict[str, float | None]:
        return dict(self.model_extra or {})


class CostInput(BaseModel):
    datacenter_id: str = Field(min_length=1)
    currency: str
    amount_unit: Literal["unit", "thousand", "million"] = "unit"  # 금액 단위(원 / 천원 / 백만원 등)
    frequency: Literal["monthly"] = "monthly"
    description: str | None = None
    records: list[CostRecord]

    @field_validator("currency", mode="before")
    @classmethod
    def _check_currency(cls, v: Any) -> str:
        if not isinstance(v, str) or not re.fullmatch(r"[A-Za-z]{3}", v.strip()):
            raise ValueError("currency 는 'KRW', 'USD' 같은 3자리 통화 코드여야 합니다.")
        return v.strip().upper()

    @field_validator("records")
    @classmethod
    def _check_records(cls, v: list[CostRecord]) -> list[CostRecord]:
        if not v:
            raise ValueError("records 가 비어 있습니다. 월별 비용 데이터가 필요합니다.")
        return v

    @model_validator(mode="after")
    def _sort_and_dedupe(self) -> "CostInput":
        months = [r.month for r in self.records]
        dupes = sorted({m for m in months if months.count(m) > 1})
        if dupes:  # 중복 월 기준: 임의 병합/덮어쓰기 없이 거부한다
            raise ValueError(f"중복된 월이 있습니다: {', '.join(dupes)}. 월별 1행이어야 합니다.")
        self.records = sorted(self.records, key=lambda r: r.month)
        if not self.components:
            raise ValueError("비용 항목(month 외의 숫자 필드)이 없습니다.")
        return self

    @property
    def components(self) -> list[str]:
        seen: dict[str, None] = {}
        for rec in self.records:
            for key in rec.costs:
                seen.setdefault(key, None)
        return list(seen)


# ---------------------------------------------------------------- 출력 ----
AnalysisStatus = Literal["completed", "failed", "unanalyzable"]
TrendDirection = Literal["increasing", "decreasing", "flat"]
VolatilityLevel = Literal["low", "medium", "high"]


class ErrorInfo(BaseModel):
    code: str
    message: str
    details: list[str] = Field(default_factory=list)


class InputSummary(BaseModel):
    datacenter_id: str
    currency: str
    amount_unit: str
    period_start: str
    period_end: str
    n_observations: int
    components: list[str]


class ComponentFeature(BaseModel):
    name: str
    mean: float
    share_of_total_pct: float
    trend_direction: TrendDirection
    monthly_trend_pct: float
    first_last_change_pct: float | None
    volatility: float
    volatility_level: VolatilityLevel
    outlier_months: list[str]


class DataFeatures(BaseModel):
    period_start: str
    period_end: str
    n_observations: int
    has_missing: bool
    total_mean: float
    total_latest: float
    trend_direction: TrendDirection
    monthly_trend_pct: float
    first_last_change_pct: float | None
    volatility: float  # 전월 대비 변화율의 표준편차(0.05 = 5%)
    volatility_level: VolatilityLevel
    outlier_months: list[str]
    seasonality_reviewable: bool
    seasonal_lag12_autocorr: float | None
    top_component: str
    components: list[ComponentFeature]


class CandidateEvaluation(BaseModel):
    tool: str
    params: dict[str, Any]
    round: int
    status: Literal["ok", "error"]
    mae: float | None = None
    rmse: float | None = None
    n_validation_points: int | None = None
    error_message: str | None = None


class SelectedModel(BaseModel):
    tool: str
    display_name: str
    params: dict[str, Any]
    mae: float
    rmse: float
    naive_mae: float | None = None
    improvement_vs_naive_pct: float | None = None
    reason: str


class ForecastResult(BaseModel):
    horizon: int
    months: list[str]
    total: list[float]
    components: dict[str, list[float]] = Field(default_factory=dict)
    basis: str


class DecisionRecord(BaseModel):
    step: str
    decision: str
    reason: str
    evidence: dict[str, Any] = Field(default_factory=dict)


class SavingsSuggestion(BaseModel):
    area: str
    suggestion: str
    basis: str
    quantified: bool = False  # 절감액을 산출할 근거가 없으므로 항상 False (정성적 제안)


class ReportInfo(BaseModel):
    text: str
    source: Literal["llm", "template"]
    model: str | None = None
    fallback_reason: str | None = None


class AnalysisResult(BaseModel):
    analysis_id: str
    status: AnalysisStatus
    created_at: str
    input_summary: InputSummary | None = None
    data_features: DataFeatures | None = None
    algorithms_used: list[str] = Field(default_factory=list)
    candidates: list[CandidateEvaluation] = Field(default_factory=list)
    selected_model: SelectedModel | None = None
    forecast: ForecastResult | None = None
    decision_log: list[DecisionRecord] = Field(default_factory=list)
    savings_suggestions: list[SavingsSuggestion] = Field(default_factory=list)
    report: ReportInfo | None = None
    warnings: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    error: ErrorInfo | None = None
