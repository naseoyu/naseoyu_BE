"""최종 GPU·FE 가정 모델 검증. 기존 Excel fixture는 변경 전 기록으로 보존한다.
금액 일치가 아닌 현재 시나리오의 기간 및 독립적인 계산식을 검증한다.
"""
import json
from datetime import date
from pathlib import Path

import pytest

from be1_agent.aidc_model import ModelInputError, ModelInputs, PERIOD_KEYS, compute, params as P
from be1_agent.intake.specs import parse_specs

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "excel_scenarios.json").read_text(encoding="utf-8"))
SCENARIOS = [s for s in FIXTURE["scenarios"] if s["inputs"]["gpu_system_index"] not in (7, 8)]


def to_inputs(raw: dict) -> ModelInputs:
    return ModelInputs(
        commencement_date=date.fromisoformat(raw["commencement_date"]), usage_months=int(raw["usage_months"]),
        gpu_system_index=int(raw["gpu_system_index"]) - (2 if int(raw["gpu_system_index"]) >= 9 else 0), gpu_count=int(raw["gpu_count"]),
        storage_tier=int(raw["storage_tier"]), dia_gbps=float(raw["dia_gbps"]),
        fx_krw_per_usd=float(raw["fx_krw_per_usd"]), utilization=float(raw["utilization"]),
    )


def close(a: float, b: float) -> bool:
    return abs(a - b) <= 1.0 or abs(a - b) <= 1e-9 * max(abs(a), abs(b))


@pytest.mark.parametrize("scenario", SCENARIOS, ids=[s["id"] for s in SCENARIOS])
def test_periods_and_25_costs(scenario):
    inputs = to_inputs(scenario["inputs"])
    result = compute(inputs)
    assert "land_krw" not in result.intermediate and "land_purchase" not in result.timeline
    assert set(result.monthly) == set(range(1, 26))
    for got, exp in zip(result.periods, scenario["periods"]):
        assert got["key"] == exp["key"] and got["months"] == exp["months"]
        if exp["months"]:
            assert got["startDate"] == exp["startDate"] and got["endDate"] == exp["endDate"]
        start = got["start_index"]
        for item in range(1, 26):
            assert close(result.matrix[item][got["key"]], sum(result.monthly[item][start:start+got["months"]]))
    # 고정 DIA 단가: 수치 기준이 바뀌지 않았으므로 과거 Excel 값에 대조.
    for key in PERIOD_KEYS:
        assert close(result.matrix[2][key], scenario["matrix"]["2"][key])
    at = result.month_index(inputs.commencement_date)
    assert result.monthly[6][at] == pytest.approx(sum(result.intermediate[k] for k in
        ("gpu_capex_krw", "storage_capex_krw", "ainw_capex_krw")) / (P.GPU_DEP_YEARS * 12))


# gpu_시스템 (최종).xlsx GPU_Main B3:AB14의 수치 기준.
FINAL_GPU = [
    ("1_NVIDIA DGX H100", 10.2, 400000, (16000, 50000, 140000)),
    ("2_NVIDIA DGX H200", 10.2, 500000, (16000, 50000, 140000)),
    ("3_NVIDIA DGX GB200", 6.7, 200000, (14000, 39000, 110000)),
    ("4_NVIDIA DGX GB300", 7.5, 280000, (14000, 39000, 110000)),
    ("5_NVIDIA DGX GB200 NVL72", 135, 3200000, (175000, 475000, 1300000)),
    ("6_NVIDIA DGX GB300 NVL72", 142, 4400000, (175000, 475000, 1300000)),
    ("7_OEM HGX H100", 10.2, 312500, (16000, 50000, 140000)),
    ("8_OEM HGX H200", 10.2, 461500, (16000, 50000, 140000)),
    ("9_OEM HGX GB200", 6.7, 177500, (14000, 39000, 110000)),
    ("10_OEM HGX GB300", 7.5, 245000, (14000, 39000, 110000)),
    ("11_OEM HGX GB200 NVL72", 135, 3200000, (175000, 475000, 1300000)),
    ("12_OEM HGX GB300 NVL72", 142, 4400000, (175000, 475000, 1300000)),
]


@pytest.mark.parametrize("expected", FINAL_GPU)
def test_final_gpu_catalog_and_exact_id(expected):
    name, power, price, storage = expected
    idx = int(name.split("_")[0])
    gpu = P.GPU_SYSTEMS[idx-1]
    assert len(P.GPU_SYSTEMS) == 12
    assert (gpu.name, gpu.it_kw, gpu.price_usd, gpu.storage_price_usd) == expected
    assert gpu.cooling == (P.AIR if idx in (1, 2, 7, 8) else P.DLC)
    assert parse_specs({"gpuSystemType": name}).values["gpu_system_index"] == idx
    assert "gpu_system_index" in parse_specs({"gpuSystemType": f"{idx}_wrong"}).problems
    result = compute(ModelInputs(date(2026, 10, 1), 12, idx, 12, 2, 10))
    assert result.inputs.fx_krw_per_usd == 1300
    assert result.intermediate["gpu_capex_krw"] == pytest.approx(((price * 12 * 1300 + 500000)//1000000)*1000000, abs=1e-6)


def test_removed_rubin_id_not_reinterpreted():
    assert "gpu_system_index" in parse_specs({"gpuSystemType": "8_NVIDIA DGX Vera Rubin NVL576"}).problems
    with pytest.raises(ModelInputError):
        compute(ModelInputs(date(2026,10,1), 12, 13, 12, 2, 10))


def test_dlc_pue_applied_every_operating_month(monkeypatch):
    inputs = ModelInputs(date(2026,10,1), 24, 5, 12, 2, 10)
    dlc = compute(inputs)
    monkeypatch.setattr(P, "DLC_PUE_REDUCTION", 0)
    air_pue = compute(inputs)
    start = dlc.month_index(inputs.commencement_date)
    for j in range(start, start+24):
        assert dlc.monthly[1][j] < air_pue.monthly[1][j]
    air = compute(ModelInputs(date(2026,10,1), 24, 1, 12, 2, 10))
    assert not any(air.monthly[19])


def test_dlc_maintenance_allocated_once_and_escalated():
    for count in (1, 12, 400):
        result = compute(ModelInputs(date(2026,10,1), 24, 5, count, 2, 10))
        start = result.month_index(date(2026,10,1))
        expected = result.intermediate["dlc_krw"] * (.25*.01 + .35*.02 + .4*.05) / 12
        assert result.monthly[19][start] == pytest.approx(expected)
        assert result.monthly[19][start+3] == pytest.approx(expected * 1.03)


def test_rates_and_nominal_insurance_tax_forecast():
    assert P.MODEL_ASSUMPTION_FX == 1300
    assert all(getattr(P, k) == .03 for k in ("ELEC_ANNUAL_ESCALATION","FUEL_ESC","DRINK_ESC","COOL_ESC",
        "LABOR_ESC","OUTSOURCE_ESC","MAINT_ESC","NW_EQUIP_ESC","MAKER_ESC","GENERIC_ESC"))
    assert all(getattr(P, k)["annual"] == .03 for k in ("DC_BUILD","FITOUT","DLC_BUILD"))
    result = compute(ModelInputs(date(2026,10,1),24,1,12,2,10))
    start = result.month_index(date(2026,10,1))
    for item in (24,25):
        assert result.monthly[item][start+12] == pytest.approx(result.monthly[item][start])
    assert P.ELEC_VAT == .1 and P.NW_EQUIP_RATE == .02


def test_excel_default_is_not_used_when_inputs_differ():
    """다른 조건의 데이터센터에 Excel 의 표시 결과를 복사하지 않는다: 입력이 바뀌면 결과도 바뀐다."""
    base = to_inputs(SCENARIOS[0]["inputs"])
    other = ModelInputs(**{**base.__dict__, "gpu_count": 10})
    assert compute(base).matrix[1]["y0"] != compute(other).matrix[1]["y0"]


@pytest.mark.parametrize("change, message", [
    ({"commencement_date": date(2026, 9, 1)}, "2026-10-01"),
    ({"commencement_date": date(2027, 1, 15)}, "월 1일"),
    ({"usage_months": 61}, "1~60"),
    ({"gpu_system_index": 13}, "GPU System"),
    ({"gpu_count": 0}, "개수"),
    ({"storage_tier": 4}, "스토리지"),
])
def test_out_of_range_inputs_are_rejected(change, message):
    base = to_inputs(SCENARIOS[0]["inputs"])
    with pytest.raises(ModelInputError, match=message):
        compute(ModelInputs(**{**base.__dict__, **change}))


@pytest.mark.parametrize("months", [12, 24, 36, 48, 60])
def test_fixed_five_year_gpu_depreciation_with_contract_period(months):
    result = compute(ModelInputs(date(2026,10,1), months, 1, 12, 2, 10))
    total = sum(result.intermediate[key] for key in ("gpu_capex_krw", "storage_capex_krw", "ainw_capex_krw"))
    start = result.month_index(date(2026,10,1))
    assert P.GPU_DEP_YEARS == 5
    assert result.monthly[6][start] == pytest.approx(total / 60)
    assert sum(result.monthly[6][start:start+60]) == pytest.approx(total)
    assert result.monthly[6][start+60] == 0
    assert sum(result.matrix[6].values()) == pytest.approx(total * months / 60)


@pytest.mark.parametrize("years,months,remaining", [(3,36,0),(4,36,12),(5,36,24),(3,60,0),(5,1,59)])
def test_operator_depreciation_summary(years,months,remaining):
    r = compute(ModelInputs(date(2026,10,1),months,1,12,2,10,gpu_depreciation_years=years))
    d = r.intermediate["gpu_depreciation"]
    assert d["remaining_months"] == remaining
    assert d["remaining_book_value_krw"] == pytest.approx(d["capex_krw"] * remaining/(years*12))
    assert d["accumulated_krw"] + d["remaining_book_value_krw"] == pytest.approx(d["capex_krw"])
    assert sum(r.matrix[6].values()) == pytest.approx(d["accumulated_krw"])
