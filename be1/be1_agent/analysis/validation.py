"""입력 검증 인터페이스 (전처리 최종 책임은 BE 2 / Data 담당).

- parse_input: 형식 오류(날짜, 음수, 중복 월, 빈 데이터 등)를 InputValidationError 로 변환
- assess_quality: 형식은 맞지만 '시계열 예측을 진행할 수 없는' 사유(누락, 월 간격, 관측치 부족)를 반환
  누락값은 0 이나 추정값으로 채우지 않는다.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from be1_agent.core.config import Settings
from be1_agent.schemas.analysis import CostInput, month_ordinal


class InputValidationError(Exception):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


@dataclass(frozen=True)
class QualityIssue:
    code: str
    message: str


def _format_pydantic_errors(exc: ValidationError) -> list[str]:
    out: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(p) for p in err.get("loc", ()))
        msg = str(err.get("msg", "")).removeprefix("Value error, ")
        out.append(f"{loc}: {msg}" if loc else msg)
    return out


def parse_input(data: Any) -> CostInput:
    if not isinstance(data, dict):
        raise InputValidationError(["입력은 JSON 객체(dict)여야 합니다."])
    try:
        return CostInput.model_validate(data)
    except ValidationError as exc:
        raise InputValidationError(_format_pydantic_errors(exc)) from None


def assess_quality(ci: CostInput, settings: Settings) -> list[QualityIssue]:
    issues: list[QualityIssue] = []
    components = ci.components

    missing_months = [
        r.month for r in ci.records if any(r.costs.get(c) is None for c in components)
    ]
    if missing_months:
        shown = ", ".join(missing_months[:5]) + (" 등" if len(missing_months) > 5 else "")
        issues.append(
            QualityIssue(
                "MISSING_VALUES",
                f"비용 값이 누락된 월이 {len(missing_months)}개 있습니다({shown}). "
                "누락값을 0 이나 추정값으로 대체하지 않으므로 BE 2/Data 담당의 보완이 필요합니다.",
            )
        )

    ordinals = [month_ordinal(r.month) for r in ci.records]
    gaps = [
        f"{ci.records[i - 1].month} 다음 {ci.records[i].month}"
        for i in range(1, len(ordinals))
        if ordinals[i] - ordinals[i - 1] != 1
    ]
    if gaps:
        issues.append(
            QualityIssue(
                "MONTH_GAPS",
                f"월 간격이 연속적이지 않습니다({'; '.join(gaps[:3])}"
                f"{' 등' if len(gaps) > 3 else ''}). 빠진 월을 임의로 보간하지 않습니다.",
            )
        )

    if len(ci.records) < settings.min_observations:
        issues.append(
            QualityIssue(
                "INSUFFICIENT_OBSERVATIONS",
                f"월별 관측치가 {len(ci.records)}개로 최소 {settings.min_observations}개보다 적어 "
                "시계열 예측을 진행하지 않습니다.",
            )
        )
    return issues
