"""Python 모델 ↔ Excel 재계산 결과(tests/fixtures/excel_scenarios.json) 대조.

fixture 는 tools/build_excel_fixtures.ps1 로 원본 xlsx 사본을 Excel COM 으로 재계산해 만든 값이다.
허용 오차: 항목·기간별 |차이| <= 1원 또는 상대오차 <= 1e-9 (부동소수점 합산 순서 차이만 허용).
"""
import json
from datetime import date
from pathlib import Path

import pytest

from be1_agent.aidc_model import ModelInputError, ModelInputs, PERIOD_KEYS, compute

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "excel_scenarios.json").read_text(encoding="utf-8"))
SCENARIOS = FIXTURE["scenarios"]


def to_inputs(raw: dict) -> ModelInputs:
    return ModelInputs(
        commencement_date=date.fromisoformat(raw["commencement_date"]), usage_months=int(raw["usage_months"]),
        gpu_system_index=int(raw["gpu_system_index"]), gpu_count=int(raw["gpu_count"]),
        storage_tier=int(raw["storage_tier"]), dia_gbps=float(raw["dia_gbps"]),
        fx_krw_per_usd=float(raw["fx_krw_per_usd"]), utilization=float(raw["utilization"]),
    )


def close(a: float, b: float) -> bool:
    return abs(a - b) <= 1.0 or abs(a - b) <= 1e-9 * max(abs(a), abs(b))


@pytest.mark.parametrize("scenario", SCENARIOS, ids=[s["id"] for s in SCENARIOS])
def test_intermediate_values_match_excel(scenario):
    result = compute(to_inputs(scenario["inputs"]))
    for key, expected in scenario["intermediate"].items():
        assert close(result.intermediate[key], expected), (key, result.intermediate[key], expected)


@pytest.mark.parametrize("scenario", SCENARIOS, ids=[s["id"] for s in SCENARIOS])
def test_periods_match_excel(scenario):
    result = compute(to_inputs(scenario["inputs"]))
    for got, exp in zip(result.periods, scenario["periods"]):
        assert got["key"] == exp["key"]
        assert got["months"] == exp["months"], (got, exp)
        if exp["months"]:
            assert got["startDate"] == exp["startDate"] and got["endDate"] == exp["endDate"], (got, exp)


@pytest.mark.parametrize("scenario", SCENARIOS, ids=[s["id"] for s in SCENARIOS])
def test_25_items_by_period_match_excel(scenario):
    result = compute(to_inputs(scenario["inputs"]))
    mismatches = []
    for item in range(1, 26):
        for key in PERIOD_KEYS:
            got, exp = result.matrix[item][key], scenario["matrix"][str(item)][key]
            if not close(got, exp):
                mismatches.append(f"item {item} {key}: python={got:,.2f} excel={exp:,.2f}")
    assert not mismatches, "\n".join(mismatches)


def test_excel_default_is_not_used_when_inputs_differ():
    """다른 조건의 데이터센터에 Excel 의 표시 결과를 복사하지 않는다: 입력이 바뀌면 결과도 바뀐다."""
    base = to_inputs(SCENARIOS[0]["inputs"])
    other = ModelInputs(**{**base.__dict__, "gpu_count": 10})
    assert compute(base).matrix[1]["y0"] != compute(other).matrix[1]["y0"]


@pytest.mark.parametrize("change, message", [
    ({"commencement_date": date(2026, 9, 1)}, "2026-10-01"),
    ({"commencement_date": date(2027, 1, 15)}, "월 1일"),
    ({"usage_months": 61}, "1~60"),
    ({"gpu_system_index": 15}, "GPU System"),
    ({"gpu_count": 0}, "개수"),
    ({"storage_tier": 4}, "스토리지"),
])
def test_out_of_range_inputs_are_rejected(change, message):
    base = to_inputs(SCENARIOS[0]["inputs"])
    with pytest.raises(ModelInputError, match=message):
        compute(ModelInputs(**{**base.__dict__, **change}))
