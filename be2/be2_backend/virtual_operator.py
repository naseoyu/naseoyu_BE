"""서류 없는 구축자 가상 센터 분석: 모든 금액은 서버 모델 추정값이다."""
from dataclasses import replace
from typing import Literal

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from be1_agent.aidc_model import compute, ITEM_SOURCES
from be1_agent.aidc_model.centers import CENTERS
from be1_agent.aidc_model.excel_funcs import excel_round
from be1_agent.intake.catalog import ITEMS
from be1_agent.intake.specs import parse_specs
from .usage import OperatorConditions


class VirtualOperatorConditions(OperatorConditions):
    dataCenterId: Literal["A", "B"]


def virtual_preview(body: VirtualOperatorConditions, store):
    inputs = replace(body.model_inputs(), center_id=body.dataCenterId)
    model = compute(inputs)
    center = CENTERS[body.dataCenterId]
    specs = parse_specs(body.model_dump(exclude_none=True))
    # Use the same model month indices as the PL totals, including pre-operation.
    spans = [range(p["start_index"], p["start_index"] + p["months"])
             for p in model.periods if p["months"] > 0]
    indices = [i for span in spans for i in span]
    if any(i < 0 or i >= len(model.month_starts) for i in indices):
        raise ValueError("분석 가능 기간을 초과했습니다.")
    periods = [model.month_starts[i].strftime("%Y-%m") for i in indices]
    if not periods:
        raise ValueError("분석 기간을 확인하세요.")
    public = center.public()
    note = ("가상 센터 시뮬레이션: 실제 업로드·결산 금액은 없습니다. "
            "사용 전 비용(Y-1)부터 사용 종료까지 기준 모델이 계산한 GPU 구성의 배분 원가이며, 센터 전체 원가나 이용 요금이 아닙니다.")
    assumptions = [note, *specs.assumptions,
                   f"{center.name}: 수전 {center.utility_mw}MW, IT {center.it_mw}MW, "
                   f"예상 운영 PUE {public['estimatedOperatingPue']['annual']:.4f}, IT 부하율 {public['itLoadRatio']:.0%}. "
                   f"선택 구성 IT {model.intermediate['it_kw_total']:,.0f}kW, 배분율 {model.intermediate['share_a']:.2%}."]
    items, estimates = [], []
    for item in ITEMS:
        n = item.number
        # Cumulative rounding in each PL span preserves the original rounded
        # annual totals without spreading periodic costs across months.
        vals = []
        for span in spans:
            cumulative = 0.0
            previous = 0
            for i in span:
                cumulative += model.monthly[n][i]
                rounded = int(excel_round(cumulative, 0))
                vals.append(rounded - previous)
                previous = rounded
        if any(v < 0 for v in vals):
            raise ValueError("비용 모델 결과를 확인하세요.")
        items.append(dict(item_number=n, field=item.field, label=item.label, standard_name=item.name,
                          category=item.category, present_in_files=False,
                          cells=[dict(period=p, status="blank_value", status_label="모델 추정 대상",
                                      value=None, raw=None, source=None, note=None) for p in periods]))
        estimates.append(dict(estimate_id=item.field, item_number=n, field=item.field, label=item.label,
                              standard_name=item.name, category=item.category, original_value=None, currency="KRW",
                              period_granularity="monthly", missing_period_label=" ~ ".join((periods[0], periods[-1])),
                              missing_periods=[dict(period=p, missing_status="blank_value", estimated_value=v, note=None)
                                               for p, v in zip(periods, vals)],
                              estimated_total=sum(vals), calculation_status="estimated", reason=None,
                              source=dict(file="가상 센터 기준 Excel 모델", sheet="●DC_Cost / ●PL",
                                          block=ITEM_SOURCES[n][0], reference=(f"●Depreciation!593행 (선택 내용연수 {inputs.gpu_depreciation_years * 12}개월 정액상각)" if n == 6 else ITEM_SOURCES[n][1]), verification=note),
                              basis=dict(summary=(f"GPU·스토리지·AI NW 구매가 기준, {inputs.gpu_depreciation_years}년 정액상각" if n == 6 else public["costAssumptions"][n-1]["summary"]),
                                         inputs_used={"가상 센터": center.name, "IT 전력": str(model.intermediate["it_kw_total"])+" kW",
                                                      "배분율": f"{model.intermediate['share_a']:.2%}"}),
                              assumptions=[], user_decision="pending"))
    if sum(e["estimated_total"] for e in estimates) >= 2**53:
        raise ValueError("예측 금액이 표시 가능한 범위를 초과합니다.")
    return store.create(dict(simulation=True, files=[], datacenter_name=center.name+" (가상 시뮬레이션)",
                             period_granularity="monthly", periods=periods, specs=specs.public(),
                             gpu_depreciation=model.intermediate["gpu_depreciation"], assumptions=assumptions,
                             items=items, missing_summary={"모델 추정 대상": len(periods)*25}, estimates=estimates,
                             estimate_summary=dict(estimated=25, unavailable=0, not_applicable=0, policy_excluded=0, model_error=None),
                             analysis_readiness=dict(actual_value_count=0, blocking_reasons=[], can_analyze=True),
                             warnings=[note], selection_rule="25개 가상 모델 추정값을 확인하고 적용 후 분석하세요."))


def virtual_operator_router(store):
    router = APIRouter()

    @router.post("/v1/intake/virtual-preview", status_code=201)
    def virtual(body: VirtualOperatorConditions):
        try:
            return virtual_preview(body, store)
        except ValueError as exc:
            return JSONResponse({"error": str(exc), "code": "INVALID_VIRTUAL_SPECS", "details": []}, status_code=422)

    return router
