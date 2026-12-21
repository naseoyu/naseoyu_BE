"""확정 데이터 → Agent 분석 흐름 / BE2 어댑터 (OpenAI 호출 없음: llm_mode=mock)."""
import asyncio
import re
from types import SimpleNamespace

import pytest

from be1_agent.agent.confirmed_flow import AgentInputError, analyze_confirmed
from be1_agent.core.config import Settings
from be1_agent.integrations.be2_adapter import TeamAgent, UnsupportedInput
from be1_agent.intake.service import UploadedFile, confirm, preview
from be1_agent.intake.store import IntakeStore
from tests.intake_helpers import FULL_SPECS, item_rows_docx, wide_csv

MOCK = Settings(llm_mode="mock")
MONTHS_24 = [f"{2026 + (9 + i) // 12}-{(9 + i) % 12 + 1:02d}" for i in range(24)]


def dataset(tmp_path, files, select=True, specs=FULL_SPECS):
    store = IntakeStore(tmp_path / "s")
    v = preview([UploadedFile(n, d) for n, d in files], specs, store)
    ids = [e["estimate_id"] for e in v["estimates"] if e["calculation_status"] in ("estimated", "partially_estimated")]
    _, ds = confirm(v["intake_id"], {i: (select if isinstance(select, bool) else i in select) for i in ids}, store)
    return ds


def monthly_csv(n=24):
    months = MONTHS_24[:n]
    return wide_csv(months, columns={
        "전력료": [str(2_000_000_000 + i * 15_000_000 + (i % 3) * 4_000_000) for i in range(n)],
        "외주용역비_시설운영": [str(80_000_000 + i * 200_000) for i in range(n)],
        "공업용수_냉각": ["" if i in (2, 7) else str(17_000_000 + i * 50_000) for i in range(n)],
        "보험료": ["0"] * n,
    })


def collect():
    events = []
    return events, (lambda kind, payload: events.append((kind, payload)))


def test_actual_only_monthly_runs_timeseries(tmp_path):
    ds = dataset(tmp_path, [("m.csv", monthly_csv())], select=False)
    events, emit = collect()
    r = analyze_confirmed(ds, emit, MOCK)
    ts = r["metadata"]["timeseries"]
    assert ts["meta"]["feasible"] is True
    assert ts["result"]["status"] == "completed"
    assert ts["result"]["selected_model"]["mae"] is not None
    assert len(ts["result"]["candidates"]) >= 2  # 파라미터 후보 비교
    assert r["metrics"]["total_approved_estimate_krw"] == "0"
    assert "공업용수(냉각)" in ts["meta"]["items_excluded_partial"]  # 일부 월 누락 항목은 시계열 제외
    assert [b["id"] for b in r["report"]["blocks"]] == ["s1-overview", "s2-data-quality", "s3-cost-analysis",
                                                         "s4-timeseries", "s5-recommendations", "s6-summary", "gpu-depreciation"]
    stages = [p["stage"] for k, p in events if k == "progress"]
    assert all(re.fullmatch(r"[a-z_]{1,24}", s) for s in stages)
    assert stages[0] == "input_received" and "ts_parameter_evaluation" in stages and stages[-1] == "report_generation"
    assert len(events) < 1000


def test_approved_estimates_are_labelled_and_counted(tmp_path):
    ds = dataset(tmp_path, [("m.csv", monthly_csv())], select=True)
    r = analyze_confirmed(ds, collect()[1], MOCK)
    q = r["metadata"]["quality"]
    assert q["cell_counts"]["approved_estimate"] > 0 and float(r["metrics"]["estimate_share_pct"]) > 0
    s2 = next(b["text"] for b in r["report"]["blocks"] if b["id"] == "s2-data-quality")
    assert "실제 결산 금액이 아닌 기준 모델 계산값" in s2
    total = sum(c["value"] or 0 for i in ds["items"] for c in i["cells"])
    assert int(r["metrics"]["total_included_krw"]) == round(total)


def test_excluded_estimates_do_not_enter_totals(tmp_path):
    on = analyze_confirmed(dataset(tmp_path / "a", [("m.csv", monthly_csv())], select=True), collect()[1], MOCK)
    off = analyze_confirmed(dataset(tmp_path / "b", [("m.csv", monthly_csv())], select=False), collect()[1], MOCK)
    assert int(on["metrics"]["total_included_krw"]) > int(off["metrics"]["total_included_krw"])
    assert off["metrics"]["total_included_krw"] == off["metrics"]["total_actual_krw"]
    assert "부분 데이터" in next(b["text"] for b in off["report"]["blocks"] if b["id"] == "s2-data-quality") or \
        "일부 데이터" in next(b["text"] for b in off["report"]["blocks"] if b["id"] == "s2-data-quality")


def test_annual_periods_skip_forecast_with_reason(tmp_path):
    doc = item_rows_docx({"전력료": ["1200000000", "25000000000", "26000000000", "27000000000", "", ""]})
    r = analyze_confirmed(dataset(tmp_path, [("p.docx", doc)], select=False), collect()[1], MOCK)
    assert r["metadata"]["timeseries"]["result"] is None
    s4 = next(b["text"] for b in r["report"]["blocks"] if b["id"] == "s4-timeseries")
    assert "예측 제한 사유" in s4 and "연차" in s4


def test_short_monthly_series_is_not_forecast(tmp_path):
    r = analyze_confirmed(dataset(tmp_path, [("m.csv", monthly_csv(6))], select=False), collect()[1], MOCK)
    assert r["metadata"]["timeseries"]["meta"]["feasible"] is False
    assert "최소 12개" in r["metadata"]["timeseries"]["meta"]["reason"]


def test_no_quantified_savings(tmp_path):
    r = analyze_confirmed(dataset(tmp_path, [("m.csv", monthly_csv())]), collect()[1], MOCK)
    assert r["metrics"]["saving_krw"] is None
    assert all(rec["details"]["quantified_saving"] is None for rec in r["recommendations"])


def test_invalid_dataset_is_rejected():
    with pytest.raises(AgentInputError):
        analyze_confirmed({"input_schema": "be1.confirmed_costs.v1"}, collect()[1], MOCK)


def test_adapter_bridges_async_emit_and_matches_be2_contract(tmp_path):
    ds = dataset(tmp_path, [("m.csv", monthly_csv())], select=["cooling_industrial_water"])
    events = []

    async def emit(kind, payload):
        await asyncio.sleep(0)
        events.append((kind, payload))

    result = asyncio.run(TeamAgent(MOCK).analyze(SimpleNamespace(name="t", inputs=ds), emit))
    assert events and result["provider"] == "be1-agent" and result["is_mock"] is False
    be2_domain = pytest.importorskip("be2_backend.domain")
    be2_domain.AgentResult.model_validate(result)  # BE2 결과 스키마 통과
    for kind, payload in events:
        {"progress": be2_domain.Progress, "agent_message": be2_domain.AgentMessage}[kind].model_validate(payload)


def test_adapter_rejects_other_inputs():
    async def emit(kind, payload):
        pass
    with pytest.raises(UnsupportedInput):
        asyncio.run(TeamAgent(MOCK).analyze(SimpleNamespace(name="x", inputs={"input_schema": "be2.csv.raw.v1"}), emit))


def test_annual_forecast_preserves_actual_zero_and_unconfirmed_cells(tmp_path):
    from be1_agent.agent.confirmed_flow import annual_forecast, ConfirmedDataset, cost_structure
    ds = ConfirmedDataset.model_validate(dataset(tmp_path, [("m.csv", monthly_csv())], select=False))
    result = annual_forecast(ds)
    assert result is not None
    assert [p["key"] for p in result["periods"]] == ["y0", "yPlus1"]
    assert [p["months"] for p in result["periods"]] == [12, 12]
    cells = [c for i in result["items"] for c in i["cells"]]
    assert any(c["total"] == 0 and c["included_months"] > 0 for c in cells)
    assert any(c["total"] is None and c["included_months"] == 0 for c in cells)
    assert any(c["included_months"] and c["missing_months"] for c in cells)
    assert sum(c["total"] or 0 for c in cells) == cost_structure(ds)["grand_total"]
