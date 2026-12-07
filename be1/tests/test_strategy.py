import numpy as np
import pytest

from be1_agent.agent.strategy import Candidate, DeterministicStrategist, StrategyPlan
from be1_agent.analysis.features import compute_features, series_payload
from be1_agent.analysis.mock_data import generate_mock_data
from be1_agent.analysis.mock_tools import MOCK_SPECS, MockAnalysisToolkit
from be1_agent.analysis.validation import parse_input
from be1_agent.agent import run_agent
from be1_agent.core.config import Settings
from helpers import make_payload, mock_settings

S = Settings()


def features_for(payload, settings=S):
    return compute_features(parse_input(payload), settings)


# 5 ------------------------------------------------------------------------
def test_validation_error_computed_per_candidate():
    ci = parse_input(generate_mock_data("steady"))
    data = series_payload(ci)
    tk = MockAnalysisToolkit()
    maes = {}
    for w in (3, 6, 12):
        out = tk.evaluate_model(data, {"model": "moving_average", "window_size": w, "validation_points": 6})
        assert out["n_validation_points"] == 6 and out["mae"] > 0 and out["rmse"] >= out["mae"]
        maes[w] = out["mae"]
    assert len(set(maes.values())) == 3


def test_mae_matches_manual_calculation():
    values = [10.0, 12.0, 11.0, 15.0, 14.0, 18.0, 17.0, 20.0]
    data = {"values": values, "months": [], "currency": "KRW", "name": "t"}
    out = MockAnalysisToolkit().evaluate_model(
        data, {"model": "moving_average", "window_size": 2, "validation_points": 3}
    )
    errs = [abs(values[t] - np.mean(values[t - 2 : t])) for t in (5, 6, 7)]
    assert out["mae"] == pytest.approx(np.mean(errs))
    assert out["rmse"] == pytest.approx(np.sqrt(np.mean(np.square(errs))))


# 6 ------------------------------------------------------------------------
def test_no_future_leakage_in_validation():
    base = list(np.linspace(100, 130, 24))
    changed = base[:-1] + [base[-1] + 1000.0]
    tk = MockAnalysisToolkit()
    p = {"model": "moving_average", "window_size": 4, "validation_points": 1}
    a = tk.evaluate_model({"values": base}, p)
    b = tk.evaluate_model({"values": changed}, p)
    pred = np.mean(base[-5:-1])  # 마지막 시점의 예측은 그 이전 데이터만 사용
    assert a["mae"] == pytest.approx(abs(base[-1] - pred))
    assert b["mae"] == pytest.approx(abs(changed[-1] - pred))


def test_changing_future_does_not_alter_earlier_errors():
    rng = np.random.default_rng(1)
    vals = list(100 + rng.normal(0, 3, 24))
    tk = MockAnalysisToolkit()
    p = {"model": "naive", "validation_points": 6}
    full = tk.evaluate_model({"values": vals}, p)
    # 마지막 1개만 바꾸면 5개 시점의 오차는 동일 -> 합 차이는 마지막 시점 오차 변화와 정확히 일치
    vals2 = vals[:-1] + [vals[-1] + 50]
    alt = tk.evaluate_model({"values": vals2}, p)
    delta = (abs(vals2[-1] - vals2[-2]) - abs(vals[-1] - vals[-2])) / 6
    assert alt["mae"] - full["mae"] == pytest.approx(delta)


def test_forecast_uses_only_given_history():
    tk = MockAnalysisToolkit()
    out = tk.analyze_timeseries({"values": [1.0, 2.0, 3.0, 4.0]}, {"model": "moving_average", "window_size": 2, "horizon": 3})
    assert out["forecast"] == pytest.approx([3.5, 3.75, 3.625])


# 허용 범위 ----------------------------------------------------------------
def test_toolkit_rejects_unallowed_params_and_models():
    tk = MockAnalysisToolkit()
    d = {"values": list(range(1, 30))}
    with pytest.raises(ValueError):
        tk.evaluate_model(d, {"model": "moving_average", "window_size": 7, "validation_points": 3})
    with pytest.raises(ValueError):
        tk.evaluate_model(d, {"model": "exec_code", "validation_points": 3})


class _RogueStrategist(DeterministicStrategist):
    def plan_initial(self, features, specs, settings):
        plan = super().plan_initial(features, specs, settings)
        plan.candidates.append(Candidate("moving_average", {"window_size": 7}))  # 허용 범위 밖
        plan.candidates.append(Candidate("shell", {}))
        return plan


def test_orchestrator_skips_disallowed_candidates():
    r = run_agent(generate_mock_data("steady"), strategist=_RogueStrategist(), settings=mock_settings())
    assert r["status"] == "completed"
    assert all(c["params"].get("window_size") != 7 for c in r["candidates"])
    assert all(c["tool"] != "shell" for c in r["candidates"])
    assert sum("허용되지 않은 후보" in w for w in r["warnings"]) == 2


# 4/전략 -------------------------------------------------------------------
def test_short_data_excludes_infeasible_candidates():
    f = features_for(make_payload({"a": [100.0 + i for i in range(14)]}))
    plan = DeterministicStrategist().plan_initial(f, list(MOCK_SPECS), S)
    keys = {c.key for c in plan.candidates}
    assert "moving_average:window_size=12" not in keys  # 학습 8개월 < 12
    assert not any(k.startswith("seasonal_naive") for k in keys)
    assert {"naive", "moving_average:window_size=3", "moving_average:window_size=6"} <= keys
    assert any("window_size" in str(x["params"]) and x["reason"] for x in plan.excluded)


def test_long_data_includes_seasonal_candidate():
    f = features_for(generate_mock_data("steady"))
    assert f.seasonality_reviewable
    keys = {c.key for c in DeterministicStrategist().plan_initial(f, list(MOCK_SPECS), S).candidates}
    assert any(k.startswith("seasonal_naive") for k in keys)


def test_refinement_proposes_only_unseen_neighbors():
    f = features_for(generate_mock_data("steady"))
    from be1_agent.schemas.analysis import CandidateEvaluation

    best = CandidateEvaluation(tool="moving_average", params={"window_size": 6}, round=1, status="ok", mae=1, rmse=1, n_validation_points=6)
    plan = DeterministicStrategist().plan_refinement(
        f, list(MOCK_SPECS), best, {"moving_average:window_size=5"}, S
    )
    assert [c.params["window_size"] for c in plan.candidates] == [8]
    naive = CandidateEvaluation(tool="naive", params={}, round=1, status="ok", mae=1, rmse=1, n_validation_points=6)
    assert DeterministicStrategist().plan_refinement(f, list(MOCK_SPECS), naive, set(), S).candidates == []


# 데이터 특징 ----------------------------------------------------------------
def test_features_trend_volatility_outliers():
    n = 30
    up = features_for(make_payload({"a": [100.0 * (1 + 0.02 * i) for i in range(n)]}))
    assert up.trend_direction == "increasing" and up.volatility_level == "low"
    down = features_for(make_payload({"a": [200.0 - 2 * i for i in range(n)]}))
    assert down.trend_direction == "decreasing"
    flat = features_for(make_payload({"a": [100.0] * n}))
    assert flat.trend_direction == "flat" and flat.outlier_months == []
    vals = [100.0 + (i % 3) for i in range(n)]
    vals[17] = 400.0
    spiky = features_for(make_payload({"a": vals}))
    assert spiky.outlier_months == ["2025-06"]
    assert not features_for(make_payload({"a": [100.0 + i for i in range(14)]})).seasonality_reviewable


def test_scenarios_differ_in_volatility_without_forcing_models():
    st = features_for(generate_mock_data("steady"))
    vo = features_for(generate_mock_data("volatile"))
    assert vo.volatility > st.volatility
    assert st.top_component == "electricity_cost"
