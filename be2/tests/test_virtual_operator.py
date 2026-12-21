from dataclasses import replace

import pytest

from be1_agent.aidc_model import compute
from be1_agent.aidc_model.excel_funcs import excel_round
from be1_agent.intake.service import confirm, IntakeError
from be1_agent.intake.store import IntakeStore
from be1_agent.agent.confirmed_flow import ConfirmedDataset, quality
from be2_backend.virtual_operator import VirtualOperatorConditions, virtual_preview


def body(center, names, count="12"):
    return VirtualOperatorConditions(dataCenterId=center, commencementDate="2027-01-01",
        usageDuration="36개월", storageCapacity="표준형 권장 스토리지 필요량", diaBandwidth="5 Gbps",
        gpuSystemType=names[0], gpuCount=count,
        gpuSystems=[{"gpuSystemType": name, "gpuCount": count} for name in names])


@pytest.mark.parametrize("center,names", [
    ("A", ["1_NVIDIA DGX H100", "2_NVIDIA DGX H200"]),
    ("B", ["3_NVIDIA DGX GB200", "4_NVIDIA DGX GB300"]),
])
def test_virtual_preview_matches_shared_model(tmp_path, center, names):
    store = IntakeStore(tmp_path)
    b = body(center, names)
    preview = virtual_preview(b, store)
    expected = compute(replace(b.model_inputs(), center_id=center))
    assert preview["simulation"] is True and preview["files"] == []
    assert preview["analysis_readiness"]["actual_value_count"] == 0
    assert len(preview["estimates"]) == 25
    spans = [p for p in expected.periods if p["months"] > 0]
    indices = [i for p in spans for i in range(p["start_index"], p["start_index"] + p["months"])]
    assert preview["period_granularity"] == "monthly"
    assert preview["periods"] == [expected.month_starts[i].strftime("%Y-%m") for i in indices]
    assert len(preview["periods"]) >= 36
    for est in preview["estimates"]:
        n = est["item_number"]
        assert est["estimated_total"] == sum(int(excel_round(expected.matrix[n][p["key"]], 0)) for p in spans)
        for cell, i in zip(est["missing_periods"], indices):
            assert abs(cell["estimated_value"] - expected.monthly[n][i]) < 1.01
    assert len({c["estimated_value"] for c in preview["estimates"][0]["missing_periods"]}) > 1
    _, dataset = confirm(preview["intake_id"], {e["estimate_id"]: True for e in preview["estimates"]}, store)
    q = quality(ConfirmedDataset.model_validate(dataset))
    assert q["actual_amount"] == 0 and q["estimate_share_pct"] == 100
    assert q["estimate_amount"] == sum(e["estimated_total"] for e in preview["estimates"])
    with pytest.raises(IntakeError):
        confirm(preview["intake_id"], {e["estimate_id"]: False for e in preview["estimates"]}, store)


def test_virtual_rejects_incompatible_and_capacity(tmp_path):
    store = IntakeStore(tmp_path)
    with pytest.raises(ValueError):
        virtual_preview(body("A", ["3_NVIDIA DGX GB200"]), store)
    with pytest.raises(ValueError):
        virtual_preview(body("A", ["1_NVIDIA DGX H100"], "100000"), store)


@pytest.mark.parametrize("center,names", [
    ("A", ["1_NVIDIA DGX H100", "2_NVIDIA DGX H200"]),
    ("B", ["3_NVIDIA DGX GB200", "4_NVIDIA DGX GB300"]),
])
@pytest.mark.parametrize("months", [30, 48])
def test_annual_forecast_reconciles_to_virtual_model(tmp_path, center, names, months):
    from be1_agent.agent.confirmed_flow import annual_forecast, cost_structure
    store = IntakeStore(tmp_path)
    b = body(center, names).model_copy(update={"usageDuration": f"{months}개월"})
    preview = virtual_preview(b, store)
    _, data = confirm(preview["intake_id"], {e["estimate_id"]: True for e in preview["estimates"]}, store)
    ds = ConfirmedDataset.model_validate(data)
    forecast = annual_forecast(ds)
    periods = [p for p in forecast["periods"] if p["key"] != "yMinus1"]
    assert [p["key"] for p in periods] == (["y0", "yPlus1", "yPlus2", "yPlus3"] if months == 48 else ["y0", "yPlus1", "yPlus2"])
    assert [p["months"] for p in periods] == ([12, 12, 12, 12] if months == 48 else [12, 12, 6])
    expected = compute(replace(b.model_inputs(), center_id=center))
    for item in forecast["items"]:
        for cell in item["cells"]:
            assert cell["total"] == int(excel_round(expected.matrix[item["item_number"]][cell["period"]], 0))
            assert cell["actual"] == 0
            assert cell["missing_months"] == 0
    assert sum(c["total"] for i in forecast["items"] for c in i["cells"]) == cost_structure(ds)["grand_total"]
