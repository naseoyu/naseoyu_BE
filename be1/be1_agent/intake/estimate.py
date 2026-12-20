"""누락 칸에 대한 Excel 모델 기반 추정값 제안.

- 조건(사용자 데이터센터 사양)이 부족하면 숫자를 만들지 않고 unavailable + 사유.
- 조건부 항목(입력이 있을 때만 반영)은 팀 정책이 확정될 때까지 기본적으로 추정값을 제안하지 않는다(policy_excluded).
- Air Cooling GPU 를 선택했는데 액체냉각 항목이 비어 있으면 모델상 발생하지 않는 비용 → not_applicable.
- 추정값은 원 단위 정수(반올림)로 제공하고, 출처 셀·입력 조건·가정값을 함께 기록한다.
"""
from __future__ import annotations

from be1_agent.aidc_model import ITEM_SOURCES, ModelInputError, compute
from be1_agent.aidc_model import params as P
from be1_agent.aidc_model.excel_funcs import excel_round

from .assess import MISSING_STATUSES, Grid
from .catalog import ITEMS
from .specs import SPEC_LABELS, ParsedSpecs

VERIFICATION_NOTE = "Python 재현 수식을 Excel 재계산 결과(6개 입력 시나리오 × 25개 항목 × 6개 기간)와 대조해 1원 이내 일치를 확인했습니다."
LIQUID_COOLING_ITEMS = {9, 19}


def _period_label(keys: list[str], granularity: str | None) -> str:
    if not keys:
        return "-"
    names = {"yMinus1": "Y-1년차", "y0": "Y년", "yPlus1": "Y+1년", "yPlus2": "Y+2년", "yPlus3": "Y+3년", "yPlus4": "Y+4년"}
    shown = [names.get(k, k) for k in keys]
    return shown[0] if len(shown) == 1 else f"{shown[0]} ~ {shown[-1]} ({len(shown)}개 기간)" if granularity == "monthly" else ", ".join(shown)


def _model_value(result, item: int, period_key: str, granularity: str) -> tuple[float | None, str | None]:
    """(값, 사유). 모델 기간 밖이면 값 None."""
    if granularity == "model_period":
        meta = next(p for p in result.periods if p["key"] == period_key)
        if meta["months"] == 0:
            return None, "사용 기간이 이 구간까지 이어지지 않아 모델 값이 없습니다."
        return result.matrix[item][period_key], None
    first = result.periods[0]["start_index"]
    last_period = [p for p in result.periods if p["months"] > 0][-1]
    last = last_period["start_index"] + last_period["months"] - 1
    if granularity == "monthly":
        y, m = map(int, period_key.split("-"))
        idx = (y - 2025) * 12 + m - 1
        if not (first <= idx <= last):
            return None, "모델 계산 범위(Y-1년차 시작 ~ 사용 종료) 밖의 월입니다."
        return result.monthly[item][idx], None
    if granularity == "calendar_year":
        y = int(period_key)
        idxs = [(y - 2025) * 12 + m for m in range(12)]
        if idxs[0] < first or idxs[-1] > last:
            return None, "연도 전체가 모델 계산 범위 안에 있지 않아 연간 합계를 만들 수 없습니다."
        return sum(result.monthly[item][i] for i in idxs), None
    return None, "기간 단위를 알 수 없습니다."


def build_estimates(grid: Grid, specs: ParsedSpecs, *, offer_conditional: bool) -> tuple[list[dict], dict]:
    model_cache: dict[bool, object] = {}
    model_errors: dict[bool, str] = {}

    def model(with_dia: bool):
        if with_dia not in model_cache and with_dia not in model_errors:
            try:
                model_cache[with_dia] = compute(specs.model_inputs(include_dia=with_dia))
            except ModelInputError as exc:
                model_errors[with_dia] = str(exc)
        return model_cache.get(with_dia), model_errors.get(with_dia)

    estimates: list[dict] = []
    for item in ITEMS:
        row = grid.cells.get(item.number, {})
        missing = [(k, c) for k, c in row.items() if c.status in MISSING_STATUSES]
        if not missing:
            continue
        entry = {
            "estimate_id": item.field,
            "item_number": item.number, "field": item.field, "label": item.label, "standard_name": item.name,
            "category": item.category, "original_value": None, "currency": "KRW",
            "period_granularity": grid.granularity,
            "missing_periods": [{"period": k, "missing_status": c.status, "estimated_value": None, "note": c.note}
                                for k, c in missing],
            "missing_period_label": _period_label([k for k, _ in missing], grid.granularity),
            "estimated_total": None,
            "source": {"file": P.SOURCE_FILE, "sheet": "●DC_Cost / ●PL", "block": ITEM_SOURCES[item.number][0],
                       "reference": ITEM_SOURCES[item.number][1], "verification": VERIFICATION_NOTE},
            "basis": None, "assumptions": [], "user_decision": "pending",
        }
        estimates.append(entry)

        if item.category == "conditional" and not offer_conditional:
            entry.update(calculation_status="policy_excluded",
                         reason="입력이 있을 때만 반영하는 조건부 항목입니다. 추정값 적용 정책이 팀에서 확정되지 않아 추정값을 제안하지 않습니다.")
            continue
        lacking = specs.missing_for(item.requires)
        if lacking:
            entry.update(calculation_status="unavailable",
                         reason="추정에 필요한 조건이 부족합니다: " + ", ".join(lacking))
            continue
        result, err = model(item.number == 2)
        if result is None:
            entry.update(calculation_status="unavailable", reason=f"기준 모델 계산 조건을 벗어났습니다: {err}")
            continue
        if item.number in LIQUID_COOLING_ITEMS and P.DLC != result.intermediate["cooling"]:
            entry.update(calculation_status="not_applicable",
                         reason=f"선택한 GPU System({result.intermediate['gpu_name']})은 Air Cooling 이므로 기준 모델에서 액체냉각 비용이 발생하지 않습니다.")
            continue
        if grid.granularity is None:
            entry.update(calculation_status="unavailable", reason="업로드한 파일에서 기간 정보를 찾지 못해 기간별 추정값을 만들 수 없습니다.")
            continue
        estimable = 0
        total = 0
        for mp in entry["missing_periods"]:
            value, why = _model_value(result, item.number, mp["period"], grid.granularity)
            if value is None:
                mp["note"] = why
                continue
            mp["estimated_value"] = int(excel_round(value, 0))
            total += mp["estimated_value"]
            estimable += 1
        if not estimable:
            entry.update(calculation_status="unavailable", reason="누락된 기간이 모두 기준 모델 계산 범위 밖입니다.")
            continue
        v = specs.values
        fleet = specs.model_inputs().systems
        inputs_used = {
            SPEC_LABELS["commencement_date"]: v["commencement_date"].isoformat(),
            SPEC_LABELS["usage_months"]: f"{v['usage_months']}개월",
        }
        if item.number == 2:
            inputs_used[SPEC_LABELS["dia_gbps"]] = f"{v['dia_gbps']:g} Gbps"
        else:
            inputs_used.update({
                SPEC_LABELS["gpu_system_index"]: " + ".join(P.GPU_SYSTEMS[i-1].name for i, _ in fleet),
                SPEC_LABELS["gpu_count"]: " / ".join(f"{n:,}대" for _, n in fleet),
                SPEC_LABELS["storage_tier"]: P.STORAGE_TIERS[v["storage_tier"] - 1][0],
            })
        entry.update(
            calculation_status="estimated" if estimable == len(entry["missing_periods"]) else "partially_estimated",
            estimated_total=total,
            reason=None if estimable == len(entry["missing_periods"]) else "일부 기간은 기준 모델 계산 범위 밖이라 추정하지 않았습니다.",
            basis={
                "summary": (f"기준 모델 {ITEM_SOURCES[item.number][0]} 수식을 입력 조건으로 다시 계산한 값입니다. "
                            f"IT 전력 {result.intermediate['it_kw_total']:,.0f}kW, 센터 IT 용량 {result.intermediate['center_it_mw']:g}MW 중 "
                            f"사용 비중 {result.intermediate['share_a'] * 100:.2f}%를 적용했습니다." if item.number != 2 else
                            "기준 모델 C024 인터넷전용회선서비스: 1Gbps 당 월 3,500,000원 × Bandwidth (공유 비중 미적용)."),
                "inputs_used": inputs_used,
            },
            assumptions=list(specs.assumptions) if item.number != 2 else [],
        )
    summary = {
        "estimated": sum(e["calculation_status"] in ("estimated", "partially_estimated") for e in estimates),
        "unavailable": sum(e["calculation_status"] == "unavailable" for e in estimates),
        "not_applicable": sum(e["calculation_status"] == "not_applicable" for e in estimates),
        "policy_excluded": sum(e["calculation_status"] == "policy_excluded" for e in estimates),
        "model_error": next(iter(model_errors.values()), None),
    }
    return estimates, summary


def selectable(entry: dict) -> bool:
    return entry["calculation_status"] in ("estimated", "partially_estimated")
