"""업로드 추출 · 누락 분류 · 추정값 · 사용자 선택 검증 (서비스 계층)."""
from datetime import date

import pytest

from be1_agent.aidc_model import ModelInputs, compute
from be1_agent.intake.service import IntakeError, UploadedFile, build_confirmed_dataset, confirm, preview
from be1_agent.intake.store import IntakeStore
from tests.intake_helpers import FULL_SPECS, MONTHS_12, item_rows_docx, lines_pdf, text_only_docx, wide_csv


@pytest.fixture()
def store(tmp_path):
    return IntakeStore(tmp_path / "intake", ttl_seconds=600)


def run_preview(store, files, specs=FULL_SPECS):
    return preview([UploadedFile(n, d) for n, d in files], specs, store)


def item(view, number):
    return next(i for i in view["items"] if i["item_number"] == number)


def est(view, number):
    return next((e for e in view["estimates"] if e["item_number"] == number), None)


MODEL = compute(ModelInputs(date(2026, 10, 1), 60, 5, 100, 2, dia_gbps=2))


# ---------------------------------------------------------------- 업로드 ----
def test_csv_statuses_distinguish_blank_zero_and_missing_column(store):
    v = run_preview(store, [("costs.csv", wide_csv())])
    assert v["period_granularity"] == "monthly" and v["periods"] == MONTHS_12
    statuses = {c["status"] for c in item(v, 1)["cells"]}
    assert statuses == {"actual"}
    cooling = [c["status"] for c in item(v, 5)["cells"]]
    assert "blank_value" in cooling and "actual" in cooling  # 일부 기간만 공란
    assert {c["status"] for c in item(v, 24)["cells"]} == {"reported_zero"}  # 명시적 0원 → 누락 아님
    assert {c["status"] for c in item(v, 6)["cells"]} == {"column_missing"}  # 열 자체가 없음
    assert est(v, 1) is None and est(v, 24) is None  # 값이 있는 항목은 추정하지 않음
    assert v["analysis_readiness"]["can_analyze"] is True
    assert v["status"] == "awaiting_selection"


def test_estimate_values_reproduce_model_not_excel_display(store):
    v = run_preview(store, [("costs.csv", wide_csv())])
    cooling = est(v, 5)
    assert cooling["calculation_status"] == "estimated" and cooling["user_decision"] == "pending"
    assert [mp["period"] for mp in cooling["missing_periods"]] == [m for i, m in enumerate(MONTHS_12) if i % 3 == 0]
    for mp in cooling["missing_periods"]:
        y, m = map(int, mp["period"].split("-"))
        assert mp["estimated_value"] == round(MODEL.monthly[5][(y - 2025) * 12 + m - 1])
    assert cooling["source"]["file"].endswith(".xlsx") and "●DC_Cost!124행" in cooling["source"]["reference"]
    gpu = est(v, 6)
    assert gpu["calculation_status"] == "estimated" and len(gpu["missing_periods"]) == 12
    # 다른 조건이면 다른 값 (Excel 표시값 복사 금지)
    v2 = run_preview(store, [("costs.csv", wide_csv())], {**FULL_SPECS, "gpuCount": 10})
    assert est(v2, 6)["estimated_total"] != gpu["estimated_total"]


def test_missing_conditions_return_unavailable_without_numbers(store):
    specs = {k: v for k, v in FULL_SPECS.items() if k != "gpuCount"}
    v = run_preview(store, [("costs.csv", wide_csv())], specs)
    e = est(v, 6)
    assert e["calculation_status"] == "unavailable" and e["estimated_total"] is None
    assert "GPU System 개수" in e["reason"]
    assert all(mp["estimated_value"] is None for mp in e["missing_periods"])
    # 인터넷전용회선은 DIA 가 있어도 모델 기간 구간 계산에 기본 조건이 필요하다
    assert est(v, 2)["calculation_status"] == "unavailable"
    v = run_preview(store, [("costs.csv", wide_csv())], {k: v for k, v in FULL_SPECS.items() if k != "diaBandwidth"})
    assert "Bandwidth" in est(v, 2)["reason"] and est(v, 6)["calculation_status"] == "estimated"


def test_conditional_items_are_not_estimated_by_default(store):
    v = run_preview(store, [("costs.csv", wide_csv())])
    labor = est(v, 10)  # 정규직 인건비 = 입력이 있을 때만 반영
    assert labor["calculation_status"] == "policy_excluded" and labor["estimated_total"] is None


def test_air_cooled_gpu_marks_liquid_cooling_items_not_applicable(store):
    v = run_preview(store, [("costs.csv", wide_csv())], {**FULL_SPECS, "gpuSystemType": "1_NVIDIA DGX H100"})
    assert est(v, 9)["calculation_status"] == "not_applicable"
    assert est(v, 19)["calculation_status"] == "not_applicable"


def test_docx_item_rows_table_uses_model_periods(store):
    doc = item_rows_docx({"전력료": ["1,200,000,000", "25,000,000,000", "", "", "", ""],
                          "감가상각비_GPU_System": ["0", "", "", "", "", ""]})
    v = run_preview(store, [("plan.docx", doc)])
    assert v["period_granularity"] == "model_period"
    assert v["periods"] == ["yMinus1", "y0", "yPlus1", "yPlus2", "yPlus3", "yPlus4"]
    elec = est(v, 1)
    by_period = {mp["period"]: mp["estimated_value"] for mp in elec["missing_periods"]}
    assert set(by_period) == {"yPlus1", "yPlus2", "yPlus3", "yPlus4"}
    assert by_period["yPlus1"] == round(MODEL.matrix[1]["yPlus1"])
    assert item(v, 6)["cells"][0]["status"] == "reported_zero"
    assert item(v, 3)["cells"][0]["status"] == "not_found_in_document"


def test_docx_without_table_blocks_analysis(store):
    v = run_preview(store, [("memo.docx", text_only_docx())])
    assert v["analysis_readiness"]["can_analyze"] is False
    assert v["analysis_readiness"]["blocking_reasons"]
    assert {c["status"] for i in v["items"] for c in i["cells"]} <= {"not_found_in_document"}


def test_pdf_lines_are_extracted(store):
    pdf = lines_pdf(["데이터센터 비용 보고 (단위: 원)", "항목 Y-1년차 Y년 Y+1년 Y+2년 Y+3년 Y+4년",
                     "전력료 1,000 2,000 3,000 4,000 5,000 6,000", "보험료 0 0 0 0 0 0",
                     "공업용수_냉각 100 - 300 400 500 600"])
    v = run_preview(store, [("report.pdf", pdf)])
    assert v["period_granularity"] == "model_period"
    assert item(v, 1)["cells"][1]["value"] == 2000.0
    assert item(v, 24)["cells"][0]["status"] == "reported_zero"
    cell = item(v, 5)["cells"][1]
    assert cell["status"] == "blank_value" and "0원으로 간주하지 않고" in cell["note"]


@pytest.mark.parametrize("name, data, code, status", [
    ("costs.xlsx", b"PK\x03\x04xx", "UNSUPPORTED_TYPE", 415),
    ("fake.pdf", b"this is not a pdf", "INVALID_FORMAT", 422),
    ("broken.pdf", b"%PDF-1.7\n garbage", "FILE_UNREADABLE", 422),
    ("broken.docx", b"PK\x03\x04garbage", "FILE_UNREADABLE", 422),
    ("binary.csv", b"\x00\x01\x02", "INVALID_FORMAT", 422),
    ("empty.csv", b"", "EMPTY_FILE", 422),
])
def test_invalid_files_are_rejected(store, name, data, code, status):
    with pytest.raises(IntakeError) as ei:
        run_preview(store, [(name, data)])
    assert ei.value.code == code and ei.value.status == status


def test_mixed_period_units_are_rejected(store):
    doc = item_rows_docx({"전력료": ["1", "2", "3", "4", "5", "6"]})
    with pytest.raises(IntakeError) as ei:
        run_preview(store, [("a.csv", wide_csv()), ("b.docx", doc)])
    assert ei.value.code == "MIXED_PERIODS"


def test_conflicting_values_across_files_are_not_picked(store):
    a = wide_csv(columns={"전력료": ["100"] * 12})
    b = wide_csv(columns={"전력료": ["100"] * 11 + ["999"]})
    v = run_preview(store, [("a.csv", a), ("b.csv", b)])
    cells = item(v, 1)["cells"]
    assert cells[0]["status"] == "actual" and cells[-1]["status"] == "conflict"
    assert any("한 번만 반영" in w for w in v["warnings"])


def test_usd_requires_user_fx(store):
    csv = "기간,전력료\n2026-10,$1000\n2026-11,$1000\n".encode()
    v = run_preview(store, [("usd.csv", csv)])
    assert item(v, 1)["cells"][0]["status"] == "invalid_value"
    v = run_preview(store, [("usd.csv", csv)], {**FULL_SPECS, "fxKrwPerUsd": 1400})
    assert item(v, 1)["cells"][0]["value"] == 1_400_000.0


def test_unit_scaling_from_header(store):
    csv = "(단위: 백만원)\n기간,전력료\n2026-10,1500\n".encode()
    v = run_preview(store, [("m.csv", csv)])
    assert item(v, 1)["cells"][0]["value"] == 1_500_000_000.0


# ---------------------------------------------------------------- 선택 ----
def _selectable_ids(view):
    return [e["estimate_id"] for e in view["estimates"] if e["calculation_status"] in ("estimated", "partially_estimated")]


def test_selection_must_cover_every_estimate(store):
    v = run_preview(store, [("costs.csv", wide_csv())])
    with pytest.raises(IntakeError) as ei:
        confirm(v["intake_id"], {}, store)
    assert ei.value.code == "SELECTION_INCOMPLETE"


def test_manipulated_selection_is_rejected(store):
    v = run_preview(store, [("costs.csv", wide_csv())])
    ids = {i: False for i in _selectable_ids(v)}
    with pytest.raises(IntakeError) as ei:
        confirm(v["intake_id"], {**ids, "made_up_item": True}, store)
    assert ei.value.code == "UNKNOWN_ESTIMATE"
    with pytest.raises(IntakeError) as ei:
        confirm(v["intake_id"], {**ids, "labor_regular": True}, store)  # policy_excluded 항목 적용 시도
    assert ei.value.code == "ESTIMATE_NOT_SELECTABLE"


@pytest.mark.parametrize("mode", ["all", "none", "partial"])
def test_selected_estimates_only_enter_dataset(store, mode):
    v = run_preview(store, [("costs.csv", wide_csv())])
    ids = _selectable_ids(v)
    sel = {i: (mode == "all" or (mode == "partial" and i == "cooling_industrial_water")) for i in ids}
    session, ds = confirm(v["intake_id"], sel, store)
    applied = {e["item_number"] for e in ds["estimates_applied"]}
    if mode == "all":
        assert applied == {e["item_number"] for e in v["estimates"] if e["estimate_id"] in ids}
    elif mode == "none":
        assert applied == set()
    else:
        assert applied == {5}
    cooling = next(i for i in ds["items"] if i["item_number"] == 5)
    origins = {c["origin"] for c in cooling["cells"]}
    assert "actual" in origins  # 실제 값은 추정값으로 덮어쓰지 않음
    assert ("approved_estimate" in origins) == (mode != "none")
    assert ("excluded_estimate" in origins) == (mode == "none")
    elec = next(i for i in ds["items"] if i["item_number"] == 1)
    assert {c["origin"] for c in elec["cells"]} == {"actual"}


def test_total_changes_with_selection(store):
    v = run_preview(store, [("costs.csv", wide_csv())])
    ids = _selectable_ids(v)
    _, on = confirm(v["intake_id"], {i: True for i in ids}, store)
    session = store.get(v["intake_id"])
    off = build_confirmed_dataset(session, {i: False for i in ids})
    total = lambda ds: sum(c["value"] or 0 for i in ds["items"] for c in i["cells"])
    expected_extra = sum(e["estimated_total"] for e in v["estimates"] if e["estimate_id"] in ids)
    assert total(on) - total(off) == pytest.approx(expected_extra)


def test_blocked_preview_cannot_be_confirmed(store):
    v = run_preview(store, [("memo.docx", text_only_docx())])
    with pytest.raises(IntakeError) as ei:
        confirm(v["intake_id"], {}, store)
    assert ei.value.code == "ANALYSIS_BLOCKED"


def test_expired_session(store, monkeypatch):
    v = run_preview(store, [("costs.csv", wide_csv())])
    import be1_agent.intake.store as st
    monkeypatch.setattr(st.time, "time", lambda: 10**12)
    from be1_agent.intake.store import SessionExpired
    with pytest.raises(SessionExpired):
        store.get(v["intake_id"])
