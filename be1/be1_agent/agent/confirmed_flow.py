"""사용자 선택이 확정된 비용 데이터(be1.confirmed_costs.v1) 분석 흐름.

순서: 수신 → 입력 검증 → 완전성·추정 비중 → 비용 구조 분석 → 시계열 가능 여부 판단
      → (가능하면) 기존 Agent 오케스트레이터로 후보 비교·MAE 검증·재분석·예측 → 개선 제안 → 리포트 → 결과 JSON

- 숫자는 모두 Python 이 계산한다. 리포트 문장은 템플릿(LLM 미사용)이며, 시계열 구간 설명은
  기존 오케스트레이터의 generate_report(LLM 또는 템플릿, 숫자 검증 포함)를 사용한다.
- 실제 값(actual)과 사용자가 승인한 추정값(approved_estimate)을 끝까지 구분한다.
- 사용자가 제외했거나 추정할 수 없는 칸은 합계에 넣지 않는다(0 으로 채우지 않음).
- 절감액은 근거가 없으므로 산출하지 않는다.
"""
from __future__ import annotations

from calendar import monthrange
from datetime import date, datetime, timezone
from typing import Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from be1_agent.agent.orchestrator import run_agent
from be1_agent.core.config import Settings

Emit = Callable[[str, dict], None]
CONFIRMED_SCHEMA = "be1.confirmed_costs.v1"
Origin = Literal["actual", "approved_estimate", "excluded_estimate", "missing_unavailable", "not_applicable"]
PERIOD_NAMES = {"yMinus1": "Y-1년차", "y0": "Y년", "yPlus1": "Y+1년", "yPlus2": "Y+2년", "yPlus3": "Y+3년", "yPlus4": "Y+4년"}
TS_STAGE_PREFIX = "ts_"


class AgentInputError(ValueError):
    pass


# ------------------------------------------------------------- 입력 모델 ----
class ConfirmedCell(BaseModel):
    model_config = ConfigDict(extra="ignore")
    period: str
    value: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    origin: Origin
    status: str
    source: str | None = None

    @model_validator(mode="after")
    def _value_matches_origin(self):
        included = self.origin in ("actual", "approved_estimate")
        if included != (self.value is not None):
            raise ValueError(f"{self.period}: origin={self.origin} 와 value 존재 여부가 맞지 않습니다.")
        return self


class ConfirmedItem(BaseModel):
    model_config = ConfigDict(extra="ignore")
    item_number: int = Field(ge=1, le=25)
    field: str
    label: str
    standard_name: str
    category: Literal["core", "conditional"]
    cells: list[ConfirmedCell]


class ConfirmedDataset(BaseModel):
    model_config = ConfigDict(extra="ignore")
    input_schema: Literal["be1.confirmed_costs.v1"]
    intake_id: str
    simulation: bool = False
    datacenter_name: str | None = None
    currency: Literal["KRW"]
    period_granularity: Literal["monthly", "model_period", "calendar_year"] | None
    periods: list[str]
    files: list[dict] = Field(default_factory=list)
    specs: dict = Field(default_factory=dict)
    gpu_depreciation: dict | None = None
    assumptions: list[str] = Field(default_factory=list)
    items: list[ConfirmedItem] = Field(min_length=25, max_length=25)
    estimates_applied: list[dict] = Field(default_factory=list)
    estimates_excluded: list[dict] = Field(default_factory=list)
    missing_without_estimate: list[dict] = Field(default_factory=list)

    @model_validator(mode="after")
    def _consistent(self):
        if sorted(i.item_number for i in self.items) != list(range(1, 26)):
            raise ValueError("items 는 1~25번 항목을 하나씩 포함해야 합니다.")
        for it in self.items:
            if [c.period for c in it.cells] != self.periods:
                raise ValueError(f"{it.label}: 기간 목록이 데이터셋 기간과 다릅니다.")
        return self


# ----------------------------------------------------------------- 유틸 ----
def won(v: float | None) -> str:
    if v is None:
        return "-"
    s = f"{round(v):,}원"
    if abs(v) >= 100_000_000:
        s += f"(약 {v / 100_000_000:,.1f}억원)"
    return s


def pct(v: float | None, digits: int = 1) -> str:
    return "-" if v is None else f"{v:.{digits}f}%"


def pname(key: str) -> str:
    return PERIOD_NAMES.get(key, key)


# ---------------------------------------------------------------- 분석 ----
def quality(ds: ConfirmedDataset) -> dict:
    counts = {o: 0 for o in ("actual", "approved_estimate", "excluded_estimate", "missing_unavailable", "not_applicable")}
    amount = {"actual": 0.0, "approved_estimate": 0.0}
    for it in ds.items:
        for c in it.cells:
            counts[c.origin] += 1
            if c.value is not None:
                amount[c.origin] += c.value
    applicable = sum(counts.values()) - counts["not_applicable"]
    included = counts["actual"] + counts["approved_estimate"]
    total = amount["actual"] + amount["approved_estimate"]
    return {
        "cell_counts": counts,
        "applicable_cells": applicable,
        "completeness_pct": (included / applicable * 100) if applicable else 0.0,
        "actual_amount": amount["actual"],
        "estimate_amount": amount["approved_estimate"],
        "included_amount": total,
        "estimate_share_pct": (amount["approved_estimate"] / total * 100) if total else 0.0,
        "items_with_actual": sorted(it.item_number for it in ds.items if any(c.origin == "actual" for c in it.cells)),
        "items_missing_entirely": sorted(it.item_number for it in ds.items
                                         if all(c.origin in ("missing_unavailable", "excluded_estimate") for c in it.cells)),
    }


def cost_structure(ds: ConfirmedDataset) -> dict:
    per_period = []
    for idx, p in enumerate(ds.periods):
        a = sum(it.cells[idx].value or 0 for it in ds.items if it.cells[idx].origin == "actual")
        e = sum(it.cells[idx].value or 0 for it in ds.items if it.cells[idx].origin == "approved_estimate")
        per_period.append({"period": p, "actual": a, "approved_estimate": e, "total": a + e,
                           "included_items": sum(it.cells[idx].value is not None for it in ds.items)})
    per_item = []
    grand = sum(x["total"] for x in per_period)
    for it in ds.items:
        a = sum(c.value or 0 for c in it.cells if c.origin == "actual")
        e = sum(c.value or 0 for c in it.cells if c.origin == "approved_estimate")
        if a + e == 0 and not any(c.value is not None for c in it.cells):
            continue
        per_item.append({"item_number": it.item_number, "label": it.label, "standard_name": it.standard_name,
                         "category": it.category, "actual": a, "approved_estimate": e, "total": a + e,
                         "share_pct": ((a + e) / grand * 100) if grand else 0.0,
                         "periods_included": sum(c.value is not None for c in it.cells)})
    per_item.sort(key=lambda x: x["total"], reverse=True)

    # 추세: 연속 두 기간 모두 값이 있는 항목만 비교 (누락 때문에 생기는 가짜 증감을 피함)
    trends = []
    for i in range(1, len(ds.periods)):
        both = [it for it in ds.items if it.cells[i - 1].value is not None and it.cells[i].value is not None]
        prev = sum(it.cells[i - 1].value for it in both)
        cur = sum(it.cells[i].value for it in both)
        trends.append({"from": ds.periods[i - 1], "to": ds.periods[i], "comparable_items": len(both),
                       "previous": prev, "current": cur,
                       "change_pct": ((cur - prev) / prev * 100) if prev else None})
    result = {"per_period": per_period, "per_item": per_item, "grand_total": grand, "trends": trends}
    if any(file.get("kind") == "xlsx" for file in ds.files):
        # 전체 센터 월 금액을 GPU 배분액으로 잘못 표시하거나 비중을 두 번 곱하지 않는다.
        scopes = {"센터 운영·시설": 0, "선택 GPU·회선": 0, "모델 배분 추정": 0}
        center_estimates = {e["item_number"] for e in ds.estimates_applied
                            if e.get("source", {}).get("scope") == "center"}
        for item in ds.items:
            for cell in item.cells:
                if cell.value is None:
                    continue
                if item.item_number in (2, 6, 18):
                    key = "선택 GPU·회선"
                elif cell.origin == "actual" or item.item_number in center_estimates:
                    key = "센터 운영·시설"
                else:
                    key = "모델 배분 추정"
                scopes[key] += cell.value
        result["scope_totals"] = scopes
    return result


def annual_forecast(ds: ConfirmedDataset) -> dict | None:
    """Aggregate confirmed monthly model/actual values by operating year; no extrapolation."""
    if ds.period_granularity != "monthly" or not ds.periods:
        return None
    spec = ds.specs.get("commencement_date", {})
    try:
        anchor = date.fromisoformat(spec["value"])
        dates = [date.fromisoformat(p + "-01") for p in ds.periods]
    except (KeyError, TypeError, ValueError):
        return None
    buckets: dict[str, list[int]] = {}
    for idx, month in enumerate(dates):
        delta = (month.year - anchor.year) * 12 + month.month - anchor.month
        year = delta // 12
        key = "yMinus1" if delta < 0 else "y0" if year == 0 else f"yPlus{year}"
        if key not in PERIOD_NAMES:
            return None  # Do not discard data outside the supported 5-year model.
        buckets.setdefault(key, []).append(idx)
    periods = []
    for key, indices in buckets.items():
        first, last = min(dates[i] for i in indices), max(dates[i] for i in indices)
        periods.append({"key": key, "label": pname(key), "startDate": first.isoformat(),
                        "endDate": last.replace(day=monthrange(last.year, last.month)[1]).isoformat(),
                        "months": len(indices), "source_periods": [ds.periods[i] for i in indices]})
    items = []
    for it in sorted(ds.items, key=lambda it: it.item_number):
        cells = []
        for key, indices in buckets.items():
            selected = [it.cells[i] for i in indices]
            actual = sum(c.value for c in selected if c.origin == "actual")
            estimate = sum(c.value for c in selected if c.origin == "approved_estimate")
            count = sum(c.value is not None for c in selected)
            cells.append({"period": key, "actual": actual, "approved_estimate": estimate,
                          "total": actual + estimate if count else None,
                          "included_months": count, "missing_months": len(indices) - count})
        items.append({"item_number": it.item_number, "label": it.label, "cells": cells})
    return {"periods": periods, "items": items}


def _ts_candidates(ds: ConfirmedDataset, settings: Settings) -> tuple[dict | None, dict]:
    """시계열 분석 가능 여부와 입력. (입력 또는 None, 판단 근거)"""
    if ds.period_granularity != "monthly":
        unit = {"model_period": "연차(Y-1~Y+4) 구간", "calendar_year": "연도"}.get(ds.period_granularity or "", "기간 미상")
        return None, {"feasible": False,
                      "reason": f"데이터가 {unit} 단위({len(ds.periods)}개)라 월별 시계열 예측 조건(최소 {settings.min_observations}개월)을 만족하지 않습니다. "
                                "구간 합계 기반 비용 구조 분석만 수행했습니다."}
    complete = [it for it in ds.items if all(c.value is not None for c in it.cells)]
    partial = [it for it in ds.items if any(c.value is not None for c in it.cells) and it not in complete]
    if len(ds.periods) < settings.min_observations:
        return None, {"feasible": False,
                      "reason": f"월별 관측치가 {len(ds.periods)}개로 최소 {settings.min_observations}개보다 적어 시계열 예측을 하지 않았습니다."}
    if not complete:
        return None, {"feasible": False,
                      "reason": "모든 월에 값이 있는 비용 항목이 없어 일관된 시계열을 만들 수 없습니다(누락 월을 임의로 채우지 않음)."}
    records = [{"month": p, **{it.field: it.cells[i].value for it in complete}} for i, p in enumerate(ds.periods)]
    est_cells = sum(c.origin == "approved_estimate" for it in complete for c in it.cells)
    return ({"datacenter_id": ds.datacenter_name or ds.intake_id, "currency": "KRW", "amount_unit": "unit",
             "frequency": "monthly", "records": records},
            {"feasible": True, "items_used": [it.label for it in complete], "items_excluded_partial": [it.label for it in partial],
             "estimate_cells_in_series": est_cells,
             "reason": f"모든 월({len(ds.periods)}개)에 값이 있는 {len(complete)}개 항목의 합계로 시계열 분석을 수행했습니다."
                       + (f" 일부 월이 비어 있는 {len(partial)}개 항목은 시계열에서 제외했습니다." if partial else "")})


def recommendations(ds: ConfirmedDataset, q: dict, cs: dict, ts: dict | None) -> list[dict]:
    recs = []
    for x in cs["per_item"][:3]:
        basis = "실제 값" if x["approved_estimate"] == 0 else ("승인 추정값 포함" if x["actual"] else "승인 추정값만")
        recs.append({"id": f"review-{x['item_number']}", "title": f"{x['label']} 우선 검토",
                     "details": {"reason": f"포함 합계의 {x['share_pct']:.1f}%를 차지하는 주요 지출 항목입니다({basis}).",
                                 "action": "계약 단가·사용량·발생 주기를 실제 청구서와 대조해 절감 여지를 확인하세요.",
                                 "quantified_saving": None}})
    if q["estimate_share_pct"] >= 30:
        recs.append({"id": "data-estimate-share", "title": "실측 데이터 보완 필요",
                     "details": {"reason": f"분석 합계의 {q['estimate_share_pct']:.1f}%가 기준 모델 추정값입니다.",
                                 "action": "추정값으로 채운 항목의 실제 청구·결산 자료를 확보해 다시 분석하세요.", "quantified_saving": None}})
    missing_core = [it.label for it in ds.items if it.item_number in q["items_missing_entirely"] and it.category == "core"]
    if missing_core:
        recs.append({"id": "data-missing-core", "title": "기본 분석 항목 누락",
                     "details": {"reason": "다음 기본 분석 항목은 분석에 포함되지 않았습니다: " + ", ".join(missing_core),
                                 "action": "해당 항목의 실제 값 또는 추정 조건(GPU 개수 등)을 보완하세요.", "quantified_saving": None}})
    if ts and ts.get("savings_suggestions"):
        for i, s in enumerate(ts["savings_suggestions"][:3], 1):
            recs.append({"id": f"ts-{i}", "title": s["area"], "details": {"reason": s["basis"], "action": s["suggestion"],
                                                                         "quantified_saving": None}})
    return recs


# ---------------------------------------------------------------- 리포트 ----
def build_report(ds: ConfirmedDataset, q: dict, cs: dict, ts_meta: dict, ts: dict | None, recs: list[dict]) -> list[dict]:
    blocks = []
    name = ds.datacenter_name or "업로드 데이터센터"
    period_range = f"{pname(ds.periods[0])} ~ {pname(ds.periods[-1])}" if ds.periods else "-"
    files = ", ".join(f"{f.get('name')}({f.get('kind')})" for f in ds.files) or "-"
    blocks.append({"id": "s1-overview", "text": "\n".join([
        "## 1. 분석 개요",
        f"- 분석 대상: {name}",
        f"- 분석 기간: {period_range} ({len(ds.periods)}개 {'월' if ds.period_granularity == 'monthly' else '구간'})",
        f"- 분석 유형: 가상 센터 모델 추정 (실측값 없음)" if ds.simulation else f"- 업로드 파일: {files}",
        f"- 분석에 사용한 데이터 범위: 25개 표준 비용 항목 중 값이 포함된 {len(cs['per_item'])}개 항목, "
        f"적용 대상 칸 {q['applicable_cells']}개 중 {q['cell_counts']['actual'] + q['cell_counts']['approved_estimate']}개(완전성 {pct(q['completeness_pct'])})",
    ]), "evidence_refs": ["metadata.files", "metadata.quality"]})

    lines = ["## 2. 데이터 품질 및 추정값 적용 내역",
             f"- 실제 입력값: {q['cell_counts']['actual']}칸, 합계 {won(q['actual_amount'])}",
             f"- 사용자가 승인한 추정값: {q['cell_counts']['approved_estimate']}칸, 합계 {won(q['estimate_amount'])} "
             f"(분석 합계의 {pct(q['estimate_share_pct'])})",
             f"- 제외한 추정값: {q['cell_counts']['excluded_estimate']}칸 (합계에 포함하지 않음)",
             f"- 추정 불가·미입력으로 비어 있는 칸: {q['cell_counts']['missing_unavailable']}칸, 해당 없음: {q['cell_counts']['not_applicable']}칸"]
    if ds.estimates_applied:
        lines.append("- 승인된 추정값 (실제 결산 금액이 아닌 기준 모델 계산값):")
        for e in ds.estimates_applied:
            lines.append(f"  - {e['label']}: {won(e['estimated_total'])} — 출처 {e['source']['file']} {e['source']['reference']}")
    if ds.estimates_excluded:
        lines.append("- 사용자가 제외한 추정 항목: " + ", ".join(e["label"] for e in ds.estimates_excluded))
    if ds.missing_without_estimate:
        lines.append("- 추정값을 제공하지 않은 누락 항목: " + "; ".join(f"{m['label']}({m['reason']})" for m in ds.missing_without_estimate[:10]))
    if ds.assumptions and ds.estimates_applied:
        lines.append("- 추정 가정: " + " ".join(ds.assumptions))
    lines.append("- 한계: 추정값은 사용자 입력 조건으로 기준 Excel 모델 수식을 다시 계산한 값이며, 실제 청구 금액과 다를 수 있습니다."
                 + (" 추정값이 포함되지 않은 항목이 있어 일부 데이터 기반 분석입니다." if q["cell_counts"]["missing_unavailable"] + q["cell_counts"]["excluded_estimate"] else ""))
    blocks.append({"id": "s2-data-quality", "text": "\n".join(lines), "evidence_refs": ["metadata.quality", "metadata.estimates_applied"]})

    lines = ["## 3. 비용 분석 결과",
             f"- 총비용(포함된 값 기준): {won(cs['grand_total'])} = 실제 {won(q['actual_amount'])} + 승인 추정 {won(q['estimate_amount'])}",
             "- 기간별 합계:"]
    if "scope_totals" in cs:
        lines.append("- 비용 범위별 합계 " + " / ".join(f"{key} {won(value)}" for key, value in cs["scope_totals"].items()))
    for x in cs["per_period"]:
        lines.append(f"  - {pname(x['period'])}: {won(x['total'])} (실제 {won(x['actual'])}, 추정 {won(x['approved_estimate'])}, 항목 {x['included_items']}개)")
    lines.append("- 주요 지출 항목(비중):")
    for x in cs["per_item"][:5]:
        tag = "" if x["approved_estimate"] == 0 else (" [추정 포함]" if x["actual"] else " [추정값]")
        lines.append(f"  - {x['label']}: {won(x['total'])} ({pct(x['share_pct'])}){tag}")
    comparable = [t for t in cs["trends"] if t["change_pct"] is not None]
    if comparable:
        lines.append("- 증감 추세(두 기간 모두 값이 있는 항목만 비교):")
        for t in comparable[-5:]:
            lines.append(f"  - {pname(t['from'])} → {pname(t['to'])}: {pct(t['change_pct'])} (비교 항목 {t['comparable_items']}개)")
    blocks.append({"id": "s3-cost-analysis", "text": "\n".join(lines), "evidence_refs": ["metadata.cost_structure"]})

    lines = ["## 4. 시계열 분석 결과"]
    if ts and ts.get("status") == "completed":
        sel = ts["selected_model"]
        lines += [f"- 분석 대상 시계열: {ts_meta['reason']}",
                  f"- 비교한 알고리즘: {', '.join(ts.get('algorithms_used') or [])}",
                  f"- 선택된 모델: {sel['display_name']} (파라미터 {sel['params']}), MAE {won(sel['mae'])}, RMSE {won(sel['rmse'])}",
                  f"- 선정 근거: {sel['reason']}",
                  "- 후보별 MAE:"]
        for c in ts["candidates"][:12]:
            lines.append(f"  - {c['tool']} {c['params']} (라운드 {c['round']}): " + (won(c['mae']) if c['status'] == 'ok' else f"오류 {c.get('error_message')}"))
        fc = ts.get("forecast")
        if fc:
            lines.append(f"- 향후 {fc['horizon']}개월 예측(확정 비용 아님, 모델 추정): "
                         + ", ".join(f"{m} {won(v)}" for m, v in zip(fc["months"], fc["total"])))
        if ts_meta.get("estimate_cells_in_series"):
            lines.append(f"- 주의: 시계열 입력에 승인 추정값 {ts_meta['estimate_cells_in_series']}칸이 포함되어 있습니다.")
    elif ts:
        err = ts.get("error") or {}
        lines.append(f"- 예측 제한 사유: {err.get('message', '')} " + " ".join(err.get("details", [])[:3]))
    else:
        lines.append(f"- 예측 제한 사유: {ts_meta['reason']}")
    blocks.append({"id": "s4-timeseries", "text": "\n".join(lines), "evidence_refs": ["metadata.timeseries"]})

    lines = ["## 5. Agent 분석 및 개선 제안"]
    if ts and ts.get("decision_log"):
        reruns = [d for d in ts["decision_log"] if d["step"] in ("refinement", "stop")]
        lines.append(f"- 분석 도구 실행 기록: 후보 평가 {len(ts.get('candidates', []))}회, 재분석·종료 판단 {len(reruns)}건")
        for d in reruns[:3]:
            lines.append(f"  - {d['decision']}: {d['reason']}")
    for r in recs:
        lines.append(f"- {r['title']}: {r['details']['reason']} → {r['details']['action']}")
    lines.append("- 절감 금액은 근거 데이터(단가 협상안, 대체 설비 견적 등)가 없어 산출하지 않았습니다.")
    blocks.append({"id": "s5-recommendations", "text": "\n".join(lines), "evidence_refs": ["recommendations"]})

    top = cs["per_item"][0] if cs["per_item"] else None
    need = [it.label for it in ds.items if it.item_number in q["items_missing_entirely"]][:8]
    lines = ["## 6. 최종 요약",
             f"- 핵심 결과: 포함된 비용 합계 {won(cs['grand_total'])}" + (f", 최대 지출 항목은 {top['label']}({pct(top['share_pct'])})" if top else ""),
             "- 우선 검토 항목: " + (", ".join(x["label"] for x in cs["per_item"][:3]) or "-"),
             f"- 데이터 신뢰성: 실제 값 비중 {pct(100 - q['estimate_share_pct'])}, 완전성 {pct(q['completeness_pct'])}"
             + (" — 추정값 비중이 높아 결과 해석에 주의가 필요합니다." if q["estimate_share_pct"] >= 30 else ""),
             "- 추가로 필요한 데이터: " + (", ".join(need) if need else "없음")]
    blocks.append({"id": "s6-summary", "text": "\n".join(lines), "evidence_refs": ["metadata.quality", "metadata.cost_structure"]})
    if ds.gpu_depreciation:
        d = ds.gpu_depreciation
        blocks.append({"id": "gpu-depreciation", "text": "\n".join([
            "## GPU 관련 투자비 및 잔여 감가상각 (모델 추정)",
            f"- GPU·스토리지·AI NW 투자비: {won(d['capex_krw'])}",
            f"- 감가상각 {d['years']}년 / 분석 {d['analysis_months']}개월 / 월 {won(d['monthly_krw'])}",
            f"- 분석 기간 상각액: {won(d['accumulated_krw'])}",
            f"- 잔여 {d['remaining_months']}개월, 미상각 장부가액: {won(d['remaining_book_value_krw'])}",
            "- 부채 또는 추가 청구액이 아니며 비용 합계에 다시 더하지 않습니다. 실제 업로드 자산 장부와는 다를 수 있습니다.",
        ]), "evidence_refs": []})
    return blocks


# forecast25Data(FE 25×6 표)는 제공하지 않는다: BE2 계약상 '완전한 표'만 허용되고 빈 칸을 0 으로 채울 수 없으며,
# 기간 메타(기초·기말·개월수)를 업로드 파일에서 확정할 수 없기 때문. 대신 metadata.items 에 칸별 값·출처를 제공한다.


# --------------------------------------------------------------- 진입점 ----
def analyze_confirmed(data: dict, emit: Emit, settings: Settings | None = None) -> dict:
    settings = settings or Settings.from_env()
    emit("progress", {"stage": "input_received", "message": "사용자가 확정한 분석 데이터를 받았습니다."})
    emit("progress", {"stage": "input_validation", "message": "입력 데이터의 형식과 값을 확인하고 있습니다."})
    try:
        ds = ConfirmedDataset.model_validate(data)
    except Exception as exc:  # pydantic ValidationError
        raise AgentInputError(f"확정 데이터 형식 오류: {exc}") from None
    decisions: list[dict] = []

    def decide(step: str, decision: str, reason: str, **evidence: Any) -> None:
        decisions.append({"step": step, "decision": decision, "reason": reason, "evidence": evidence})

    emit("progress", {"stage": "data_quality", "message": "데이터 완전성과 추정값 비중을 계산하고 있습니다."})
    q = quality(ds)
    if q["cell_counts"]["actual"] == 0 and not (ds.simulation and not ds.files and q["estimate_amount"] > 0):
        raise AgentInputError("실제 비용 값이 없어 분석할 수 없습니다.")
    decide("data_quality", f"완전성 {q['completeness_pct']:.1f}%, 추정 비중 {q['estimate_share_pct']:.1f}%",
           "실제 값과 승인 추정값을 구분해 집계", **{k: q[k] for k in ("cell_counts", "completeness_pct", "estimate_share_pct")})
    emit("agent_message", {"text": f"실제 값 {q['cell_counts']['actual']}칸, 승인 추정값 {q['cell_counts']['approved_estimate']}칸을 분석에 사용합니다. "
                                   f"제외·누락 칸은 합계에 넣지 않습니다."})

    emit("progress", {"stage": "cost_analysis", "message": "기간별·항목별 비용 구조를 분석하고 있습니다."})
    cs = cost_structure(ds)
    decide("cost_analysis", f"주요 항목 {', '.join(x['label'] for x in cs['per_item'][:3])}",
           "포함 합계 대비 비중 상위 항목", grand_total=cs["grand_total"])

    emit("progress", {"stage": "timeseries_check", "message": "시계열 예측이 가능한 데이터인지 판단하고 있습니다."})
    ts_input, ts_meta = _ts_candidates(ds, settings)
    decide("timeseries_feasibility", "시계열 분석 수행" if ts_input else "시계열 예측 생략", ts_meta["reason"])
    ts_result = None
    if ts_input:
        def forward(ev) -> None:
            stage = (TS_STAGE_PREFIX + ev.stage)[:24]
            emit("progress", {"stage": stage, "message": f"[시계열] {ev.message}"[:2000]})
        ts_result = run_agent(ts_input, on_event=forward, settings=settings)
        decide("timeseries_result", f"상태={ts_result['status']}",
               (ts_result.get("selected_model") or {}).get("reason") or (ts_result.get("error") or {}).get("message", ""))
    else:
        emit("agent_message", {"text": ts_meta["reason"]})

    emit("progress", {"stage": "recommendation", "message": "개선 제안을 정리하고 있습니다."})
    recs = recommendations(ds, q, cs, ts_result if ts_result and ts_result.get("status") == "completed" else None)

    emit("progress", {"stage": "report_generation", "message": "자연어 리포트를 작성하고 있습니다."})
    blocks = build_report(ds, q, cs, ts_meta, ts_result, recs)
    top = cs["per_item"][0]["label"] if cs["per_item"] else "-"
    summary = (f"포함된 비용 합계 {won(cs['grand_total'])} (실제 {won(q['actual_amount'])}, 승인 추정 {won(q['estimate_amount'])}). "
               f"최대 지출 항목: {top}. 추정값 비중 {pct(q['estimate_share_pct'])}, 데이터 완전성 {pct(q['completeness_pct'])}. "
               + ("시계열 예측 완료." if ts_result and ts_result.get("status") == "completed" else "시계열 예측은 데이터 조건 미충족으로 생략."))
    sel = (ts_result or {}).get("selected_model") or {}
    llm_info = (ts_result or {}).get("report") or {}
    result = {
        "schema_version": "be2.v1",
        "provider": "be1-agent",
        "is_mock": False,
        "summary": summary[:8000],
        "metrics": {
            "total_included_krw": str(round(cs["grand_total"])),
            "total_actual_krw": str(round(q["actual_amount"])),
            "total_approved_estimate_krw": str(round(q["estimate_amount"])),
            "estimate_share_pct": f"{q['estimate_share_pct']:.2f}",
            "completeness_pct": f"{q['completeness_pct']:.2f}",
            "selected_model": sel.get("display_name"),
            "selected_model_mae_krw": str(round(sel["mae"])) if sel.get("mae") is not None else None,
            "saving_krw": None,
        },
        "recommendations": recs,
        "report": {"title": f"{ds.datacenter_name or '업로드 데이터센터'} 비용 분석 리포트", "blocks": blocks},
        "metadata": {
            "input_schema": CONFIRMED_SCHEMA, "intake_id": ds.intake_id, "period_granularity": ds.period_granularity,
            "periods": ds.periods, "files": ds.files, "quality": q, "cost_structure": cs,
            "annual_forecast": annual_forecast(ds),
            "estimates_applied": ds.estimates_applied, "estimates_excluded": ds.estimates_excluded,
            "missing_without_estimate": ds.missing_without_estimate,
            "items": [it.model_dump() for it in ds.items],
            "timeseries": {"meta": ts_meta, "result": ts_result},
            "decision_log": decisions,
            "llm": {"report_source": llm_info.get("source"), "model": llm_info.get("model"),
                    "note": "자연어 리포트 본문은 템플릿으로 생성. 시계열 구간 설명만 LLM(키 미설정 시 Mock/템플릿) 사용."},
            "generated_at": datetime.now(timezone.utc).isoformat(),
        },
    }
    return result
