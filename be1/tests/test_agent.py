import copy
import json
from pathlib import Path

import pytest

from be1_agent.agent import run_agent, stream_agent
from be1_agent.agent.events import STAGES
from be1_agent.analysis.mock_data import generate_mock_data
from be1_agent.analysis.mock_tools import MockAnalysisToolkit
from be1_agent.core.config import Settings
from be1_agent.schemas.analysis import AnalysisResult
from helpers import flat_noisy_payload, make_payload, mock_settings, stub_ma_toolkit

SAMPLE = Path(__file__).resolve().parents[1] / "sample_data" / "sample_cost.json"


@pytest.fixture
def steady():
    return generate_mock_data("steady")


@pytest.fixture
def volatile():
    return generate_mock_data("volatile")


# 1 ------------------------------------------------------------------------
def test_normal_input_completes(steady):
    r = run_agent(steady, settings=mock_settings())
    assert r["status"] == "completed"
    assert r["error"] is None
    assert r["input_summary"]["n_observations"] == 30
    assert len(r["forecast"]["total"]) == 6
    assert r["selected_model"]["tool"] in {"naive", "moving_average", "seasonal_naive"}
    assert r["report"]["text"]
    assert len(r["decision_log"]) >= 4


def test_sample_file_runs():
    r = run_agent(json.loads(SAMPLE.read_text(encoding="utf-8")), settings=mock_settings())
    assert r["status"] == "completed"


# 2 ------------------------------------------------------------------------
@pytest.mark.parametrize("bad", [{}, {"datacenter_id": "X", "currency": "KRW", "records": []}, None, "text"])
def test_empty_or_malformed_input_returns_failed(bad):
    r = run_agent(bad, settings=mock_settings())
    assert r["status"] == "failed"
    assert r["error"]["code"] == "INVALID_INPUT"
    assert r["error"]["details"]


# 3 ------------------------------------------------------------------------
@pytest.mark.parametrize("bad_month", ["2025/01", "2025-13", "Jan 2025", "2025-1"])
def test_bad_date_format(steady, bad_month):
    steady["records"][3]["month"] = bad_month
    r = run_agent(steady, settings=mock_settings())
    assert r["status"] == "failed" and r["error"]["code"] == "INVALID_INPUT"
    assert any("YYYY-MM" in d for d in r["error"]["details"])


def test_negative_cost_and_duplicate_month_rejected(steady):
    neg = copy.deepcopy(steady)
    neg["records"][2]["network_cost"] = -1
    assert run_agent(neg, settings=mock_settings())["error"]["code"] == "INVALID_INPUT"
    dup = copy.deepcopy(steady)
    dup["records"][5]["month"] = dup["records"][4]["month"]
    r = run_agent(dup, settings=mock_settings())
    assert r["error"]["code"] == "INVALID_INPUT" and "중복" in " ".join(r["error"]["details"])


def test_records_are_sorted_by_time(steady):
    steady["records"].reverse()
    r = run_agent(steady, settings=mock_settings())
    assert r["status"] == "completed"
    assert r["input_summary"]["period_start"] == "2024-01"


# 4 ------------------------------------------------------------------------
def test_insufficient_data_is_unanalyzable():
    payload = make_payload({"a": [100.0 + i for i in range(8)]})
    r = run_agent(payload, settings=mock_settings())
    assert r["status"] == "unanalyzable"
    assert r["error"]["code"] == "INSUFFICIENT_OBSERVATIONS"
    assert r["forecast"] is None and r["selected_model"] is None


def test_annual_data_only_is_rejected():
    payload = {"datacenter_id": "X", "currency": "KRW", "records": [
        {"month": "2022", "a": 1.0}, {"month": "2023", "a": 2.0}, {"month": "2024", "a": 3.0}]}
    r = run_agent(payload, settings=mock_settings())
    assert r["status"] == "failed"
    assert any("연간" in d for d in r["error"]["details"])


def test_missing_values_not_imputed(steady):
    steady["records"][10]["electricity_cost"] = None
    r = run_agent(steady, settings=mock_settings())
    assert r["status"] == "unanalyzable" and r["error"]["code"] == "MISSING_VALUES"


def test_month_gap_is_unanalyzable(steady):
    del steady["records"][12]
    r = run_agent(steady, settings=mock_settings())
    assert r["status"] == "unanalyzable" and r["error"]["code"] == "MONTH_GAPS"


# 7 ------------------------------------------------------------------------
def test_selection_is_argmin_of_validation_mae(steady, volatile):
    for data in (steady, volatile):
        r = run_agent(data, settings=mock_settings())
        ok = [c for c in r["candidates"] if c["status"] == "ok"]
        best = min(ok, key=lambda c: (c["mae"], c["rmse"]))
        assert r["selected_model"]["tool"] == best["tool"]
        assert r["selected_model"]["params"] == best["params"]
        assert r["selected_model"]["mae"] == pytest.approx(best["mae"])


def test_flat_noisy_series_prefers_averaging_over_naive():
    # 평균 주변에서 흔들리는 데이터는 이론적으로 평균형이 Naive 보다 오차가 작다.
    # 검증 구간이 짧으면 우연의 영향이 크므로 충분히 긴 검증 구간(48개월)을 사용한다.
    r = run_agent(flat_noisy_payload(n=120), settings=mock_settings(validation_points=48))
    assert r["status"] == "completed"
    assert r["selected_model"]["tool"] == "moving_average"
    naive = next(c for c in r["candidates"] if c["tool"] == "naive")
    assert r["selected_model"]["mae"] < naive["mae"]


def test_dynamic_refinement_moves_to_better_parameter():
    # 초기 격자(3,6,12) 밖의 값(5)이 더 낫도록 설계된 스텁 -> 인접 파라미터 재분석으로 도달해야 한다
    r = run_agent(flat_noisy_payload(), toolkit=stub_ma_toolkit(), settings=mock_settings())
    assert r["status"] == "completed"
    assert r["selected_model"]["params"] == {"window_size": 5}
    assert max(c["round"] for c in r["candidates"]) >= 2
    assert any(d["step"] == "refinement" for d in r["decision_log"])


# 8 ------------------------------------------------------------------------
def test_partial_tool_failure_is_isolated():
    r = run_agent(flat_noisy_payload(), toolkit=stub_ma_toolkit(fail_for={6}), settings=mock_settings())
    assert r["status"] == "completed"
    errs = [c for c in r["candidates"] if c["status"] == "error"]
    assert errs and errs[0]["params"] == {"window_size": 6}
    assert r["selected_model"]["params"]["window_size"] != 6
    assert any("실패" in w for w in r["warnings"])


def test_all_tools_failing_returns_failed():
    r = run_agent(flat_noisy_payload(), toolkit=stub_ma_toolkit(fail_for=set(range(2, 13))), settings=mock_settings())
    assert r["status"] == "failed" and r["error"]["code"] == "TOOL_FAILURE"


def test_toolkit_returning_nan_is_rejected():
    r = run_agent(flat_noisy_payload(), toolkit=stub_ma_toolkit(mae_fn=lambda w: float("nan")), settings=mock_settings())
    assert r["status"] == "failed" and r["error"]["code"] == "TOOL_FAILURE"


def test_forecast_failure_returns_failed():
    tk = stub_ma_toolkit()

    def boom(data, params):
        raise RuntimeError("down")

    tk._analyze = boom
    r = run_agent(flat_noisy_payload(), toolkit=tk, settings=mock_settings())
    assert r["status"] == "failed" and r["error"]["code"] == "FORECAST_FAILED"


# 9 ------------------------------------------------------------------------
def test_max_rounds_limit_respected():
    s = mock_settings(max_analysis_rounds=1)
    r = run_agent(flat_noisy_payload(), toolkit=stub_ma_toolkit(), settings=s)
    assert {c["round"] for c in r["candidates"]} == {1}
    assert any(d["step"] == "stop" and "최대 라운드" in d["reason"] for d in r["decision_log"])


def test_max_total_evaluations_limit_respected():
    s = mock_settings(max_total_evaluations=2)
    r = run_agent(flat_noisy_payload(), toolkit=stub_ma_toolkit(), settings=s)
    assert len(r["candidates"]) == 2
    assert any(d["step"] == "budget" for d in r["decision_log"])


def test_refinement_terminates_without_new_candidates():
    s = mock_settings(max_analysis_rounds=50, max_total_evaluations=500)
    r = run_agent(flat_noisy_payload(), toolkit=stub_ma_toolkit(), settings=s)
    keys = [(c["tool"], tuple(c["params"].items())) for c in r["candidates"]]
    assert len(keys) == len(set(keys))  # 같은 후보를 두 번 평가하지 않는다


# 11 -----------------------------------------------------------------------
def test_no_api_key_runs_in_mock_mode(steady, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    r = run_agent(steady, settings=Settings(llm_mode="auto"))
    assert r["status"] == "completed"
    assert r["report"]["model"] == "mock"
    assert any("Mock LLM" in w for w in r["warnings"])


def test_openai_mode_without_key_degrades_not_crashes(steady):
    r = run_agent(steady, settings=Settings(llm_mode="openai"))
    assert r["status"] == "completed"
    assert any("LLM 설정 오류" in w for w in r["warnings"])


# 12 -----------------------------------------------------------------------
def test_output_matches_schema(steady, volatile):
    for data in (steady, volatile):
        r = run_agent(data, settings=mock_settings())
        parsed = AnalysisResult.model_validate(r)
        json.dumps(r, ensure_ascii=False, allow_nan=False)  # 모든 값이 JSON 직렬화 가능
        assert parsed.status == "completed"
        assert parsed.forecast and parsed.forecast.months[0] == "2026-07"


def test_failed_result_matches_schema():
    r = run_agent({}, settings=mock_settings())
    assert AnalysisResult.model_validate(r).status == "failed"


def test_reproducible(steady):
    def strip(r):
        return {k: v for k, v in r.items() if k not in {"analysis_id", "created_at"}}

    a = run_agent(steady, settings=mock_settings())
    b = run_agent(copy.deepcopy(steady), settings=mock_settings())
    assert strip(a) == strip(b)


def test_amount_unit_and_currency_in_summary(steady):
    steady["amount_unit"] = "thousand"
    steady["currency"] = "usd"
    r = run_agent(steady, settings=mock_settings())
    assert r["input_summary"]["currency"] == "USD" and r["input_summary"]["amount_unit"] == "thousand"


# 13 -----------------------------------------------------------------------
def test_events_in_order_for_success(steady):
    got = []
    r = run_agent(steady, settings=mock_settings(), on_event=got.append)
    assert [e.sequence for e in got] == list(range(1, len(got) + 1))
    stages = list(dict.fromkeys(e.stage for e in got))
    assert stages == list(STAGES)
    assert got[-1].final and got[-1].stage == "completed" and got[-1].result["analysis_id"] == r["analysis_id"]
    assert sum(e.final for e in got) == 1
    evals = [e for e in got if e.stage == "parameter_evaluation" and e.status == "running" and e.detail]
    assert [e.detail["evaluated_in_round"] for e in evals][:2] == [1, 2]
    # 임의의 퍼센트를 만들지 않는다
    assert not any("percent" in (e.detail or {}) or "progress" in (e.detail or {}) for e in got)


def test_failure_event_emitted():
    got = []
    run_agent({"records": []}, settings=mock_settings(), on_event=got.append)
    assert got[-1].status == "failed" and got[-1].final
    assert got[-1].stage == "input_validation"
    assert got[-1].result["status"] == "failed"


def test_broken_callback_does_not_break_analysis(steady):
    def bad(_e):
        raise RuntimeError("consumer bug")

    assert run_agent(steady, settings=mock_settings(), on_event=bad)["status"] == "completed"


def test_stream_agent_yields_events_then_result(steady):
    events = list(stream_agent(steady, settings=mock_settings()))
    assert events[0]["stage"] == "input_validation"
    assert events[-1]["final"] and events[-1]["result"]["status"] == "completed"


def test_events_do_not_contain_secrets_or_raw_data(steady):
    got = []
    run_agent(steady, settings=Settings(llm_mode="mock", openai_api_key="sk-secret-123456789"), on_event=got.append)
    blob = " ".join(e.message + json.dumps(e.detail or {}) for e in got)
    assert "sk-secret" not in blob and "electricity_cost" not in blob
