"""리포트 생성: facts 구성 -> LLM 호출 -> 응답/수치 검증 -> 실패 시 템플릿 대체.

수치 안전장치: LLM 리포트에 등장하는 숫자는 모두 facts 에 존재해야 한다.
facts 에 없는 숫자가 있으면 (환각 가능성) 그 리포트를 버리고 템플릿 리포트를 사용한다.
정성적 절감 제안/한계 문구는 LLM 이 아니라 여기서 규칙으로 만든다.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from pydantic import BaseModel, ValidationError

from be1_agent.agent.llm_client import LLMClient, LLMError
from be1_agent.agent.prompts import SYSTEM_PROMPT, build_user_prompt
from be1_agent.agent.report_template import SECTION_TITLES, render_template_report
from be1_agent.analysis.tools import ToolSpec
from be1_agent.core.config import Settings
from be1_agent.schemas.analysis import (
    AnalysisResult,
    DataFeatures,
    ReportInfo,
    SavingsSuggestion,
    SelectedModel,
)

logger = logging.getLogger("be1.agent")

_DIR_KO = {"increasing": "증가", "decreasing": "감소", "flat": "유지(큰 변화 없음)"}
_LEVEL_KO = {"low": "낮음", "medium": "보통", "high": "높음"}
_UNIT_NOTE = {"unit": "", "thousand": ", 천 단위", "million": ", 백만 단위"}

ADDITIONAL_DATA = [
    "전력 사용량(kWh)과 전력 단가/요금제 이력",
    "서버·GPU 가동률 및 워크로드 계획 (증설·교체 일정 포함)",
    "냉각 효율 지표(PUE)와 외기 온도 등 환경 데이터",
    "장비 구매·리스·유지보수 계약 조건과 갱신 일정",
    "네트워크 회선 계약 조건 및 트래픽 사용량",
]


# ------------------------------------------------------------ 규칙 기반 ----
def build_savings_suggestions(features: DataFeatures) -> list[SavingsSuggestion]:
    """데이터에서 확인되는 사실에 근거한 정성적 제안. 금액/절감률은 만들지 않는다."""
    out: list[SavingsSuggestion] = []
    top = max(features.components, key=lambda c: c.mean)
    out.append(
        SavingsSuggestion(
            area=top.name,
            suggestion="비용 비중이 가장 큰 항목이므로 단가·계약 조건·사용 효율을 우선 점검하는 것이 효과적일 수 있습니다.",
            basis=f"총비용 대비 비중 {top.share_of_total_pct:.1f}%",
        )
    )
    growing = sorted(
        (c for c in features.components if c.trend_direction == "increasing" and c.name != top.name),
        key=lambda c: c.monthly_trend_pct,
        reverse=True,
    )[:2]
    if top.trend_direction == "increasing":
        growing.insert(0, top)
    for c in growing[:2]:
        out.append(
            SavingsSuggestion(
                area=c.name,
                suggestion="꾸준히 증가하는 항목입니다. 증가 원인(사용량 증가 vs 단가 상승)을 구분해 관리 목표를 세울 필요가 있습니다.",
                basis=f"월평균 변화율 {c.monthly_trend_pct:.2f}%",
            )
        )
    for c in features.components:
        if c.outlier_months:
            out.append(
                SavingsSuggestion(
                    area=c.name,
                    suggestion="일시적으로 크게 증가한 달의 원인(장비 교체, 긴급 수리, 요금 정산 등)을 확인하고 재발 방지 여부를 검토하세요.",
                    basis=f"이상치 후보 월: {', '.join(c.outlier_months)}",
                )
            )
    return out


def build_limitations() -> list[str]:
    return [
        "예측은 과거 비용 패턴만 사용합니다. 전력 단가 변경, GPU 증설, 계약 변경 같은 외부 요인은 반영되지 않습니다.",
        "모델 선택과 오차 보고에 같은 검증 구간을 사용하므로 보고된 오차는 실제 미래 오차보다 낙관적일 수 있습니다.",
        "예측 구간(신뢰구간)은 제공하지 않으며, 절감 가능 금액은 근거 데이터가 없어 산출하지 않았습니다.",
    ]


# ------------------------------------------------------------- facts ----
def _money(v: float, currency: str) -> str:
    return f"{v:,.0f} {currency}"


def _pct(v: float | None) -> str:
    return "산출 불가" if v is None else f"{v:+.1f}%" if abs(v) >= 0.05 else "0.0%"


def _params_text(params: dict[str, Any]) -> str:
    return ", ".join(f"{k}={v}" for k, v in params.items()) or "파라미터 없음"


def build_report_facts(result: AnalysisResult, specs: dict[str, ToolSpec]) -> dict[str, Any]:
    assert result.input_summary and result.data_features and result.selected_model and result.forecast
    s, f, sel, fc = result.input_summary, result.data_features, result.selected_model, result.forecast
    cur = s.currency

    def label(tool: str, params: dict[str, Any]) -> str:
        name = specs[tool].display_name if tool in specs else tool
        return f"{name} ({_params_text(params)})"

    top = next(c for c in f.components if c.name == f.top_component)
    seasonality = (
        f"관측치 {f.n_observations}개월로 계절성을 검토할 수 있으며 12개월 주기 자기상관은 "
        + (f"{f.seasonal_lag12_autocorr:.2f} 입니다." if f.seasonal_lag12_autocorr is not None else "계산되지 않았습니다.")
        if f.seasonality_reviewable
        else "관측치가 24개월 미만이라 계절성은 검토하지 않았습니다."
    )
    if sel.naive_mae is None:
        baseline = "Naive 기준선과의 비교 결과는 이번 분석에 포함되지 않았습니다."
    elif sel.tool == "naive":
        baseline = "Naive 기준선이 가장 낮은 오차를 보여, 이번 데이터에서는 더 복잡한 모델의 이점이 확인되지 않았습니다."
    else:
        baseline = f"Naive 기준선의 MAE {_money(sel.naive_mae, cur)} 대비 선택 모델의 MAE 는 {_pct(-sel.improvement_vs_naive_pct if sel.improvement_vs_naive_pct is not None else None)} 변화했습니다 (음수는 오차 감소)."

    return {
        "datacenter_id": s.datacenter_id,
        "currency_note": f"{cur}{_UNIT_NOTE.get(s.amount_unit, '')}",
        "period": f"{s.period_start} ~ {s.period_end}",
        "n_observations": s.n_observations,
        "latest_total": _money(f.total_latest, cur),
        "mean_total": _money(f.total_mean, cur),
        "top_component": {"name": top.name, "mean": _money(top.mean, cur), "share": f"{top.share_of_total_pct:.1f}%"},
        "components": [
            {
                "name": c.name,
                "mean": _money(c.mean, cur),
                "share": f"{c.share_of_total_pct:.1f}%",
                "trend": _DIR_KO[c.trend_direction],
                "change": _pct(c.first_last_change_pct),
            }
            for c in sorted(f.components, key=lambda c: -c.mean)
        ],
        "trend": {
            "direction_ko": _DIR_KO[f.trend_direction],
            "monthly_pct": f"{f.monthly_trend_pct:+.2f}%",
            "first_last_pct": _pct(f.first_last_change_pct),
        },
        "volatility": {"level_ko": _LEVEL_KO[f.volatility_level], "value": f"{f.volatility * 100:.1f}%"},
        "outliers": f.outlier_months,
        "seasonality": seasonality,
        "algorithm": sel.display_name,
        "algorithms_compared": result.algorithms_used,
        "n_candidates": len(result.candidates),
        "selected_params": _params_text(sel.params),
        "selection_reason": sel.reason,
        "candidates": [
            {
                "label": label(c.tool, c.params),
                "mae": _money(c.mae, cur) if c.mae is not None else "-",
                "rmse": _money(c.rmse, cur) if c.rmse is not None else "-",
                "status": c.status,
            }
            for c in result.candidates
        ],
        "baseline_comparison": baseline,
        "horizon": fc.horizon,
        "forecast": [{"month": m, "value": _money(v, cur)} for m, v in zip(fc.months, fc.total)],
        "suggestions": [
            {"area": x.area, "suggestion": x.suggestion, "basis": x.basis} for x in result.savings_suggestions
        ],
        "warnings": result.warnings,
        "limitations": result.limitations,
        "additional_data": ADDITIONAL_DATA,
    }


# ----------------------------------------------------------- 응답 검증 ----
class ReportResponse(BaseModel):
    report: str


_NUM_RE = re.compile(r"\d+(?:\.\d+)?")
_LIST_MARKER_RE = re.compile(r"^\s*(?:#+\s*)?\d+[.)]\s", re.MULTILINE)


def _numbers(text: str) -> set[float]:
    text = re.sub(r"(?<=\d),(?=\d{3})", "", text)
    return {float(x) for x in _NUM_RE.findall(text)}


def parse_llm_report(raw: str) -> str:
    """LLM 원문 -> report 문자열. 형식 오류는 ValueError."""
    text = raw.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        lo, hi = text.find("{"), text.rfind("}")
        if lo == -1 or hi <= lo:
            raise ValueError("JSON 형식이 아닙니다.") from None
        try:
            obj = json.loads(text[lo : hi + 1])
        except json.JSONDecodeError:
            raise ValueError("JSON 형식이 아닙니다.") from None
    try:
        return ReportResponse.model_validate(obj).report
    except ValidationError:
        raise ValueError("응답에 'report' 문자열이 없습니다.") from None


def validate_report_text(report: str, facts: dict[str, Any]) -> None:
    if len(report.strip()) < 100:
        raise ValueError("리포트가 너무 짧습니다.")
    missing = [t for t in SECTION_TITLES if t not in report]
    if missing:
        raise ValueError(f"필수 섹션 누락: {', '.join(missing)}")
    allowed = _numbers(json.dumps(facts, ensure_ascii=False))
    unknown = sorted(_numbers(_LIST_MARKER_RE.sub("", report)) - allowed)
    if unknown:
        shown = ", ".join(f"{x:g}" for x in unknown[:5])
        raise ValueError(f"facts 에 없는 숫자가 포함되어 있습니다: {shown}")


def generate_report(
    result: AnalysisResult, specs: dict[str, ToolSpec], llm: LLMClient, settings: Settings
) -> ReportInfo:
    """실패해도 예외를 던지지 않고 템플릿 리포트(source='template')를 반환한다."""
    facts = build_report_facts(result, specs)
    try:
        raw = llm.complete(SYSTEM_PROMPT, build_user_prompt(facts))
        report = parse_llm_report(raw)
        validate_report_text(report, facts)
        return ReportInfo(text=report, source="llm", model=getattr(llm, "model", None))
    except (LLMError, ValueError) as exc:
        logger.warning("report fallback: %s", type(exc).__name__)
        return ReportInfo(
            text=render_template_report(facts),
            source="template",
            model=None,
            fallback_reason=f"LLM 리포트를 사용하지 못해 템플릿 리포트로 대체했습니다: {exc}",
        )
