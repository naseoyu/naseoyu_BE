"""Mock 분석 도구 — Data 담당 코드가 완성되기 전까지 BE 1 을 독립 테스트하기 위한 구현.

규격(AnalysisToolkit)을 동일하게 지키므로 실제 도구로 교체해도 Agent 코드는 바뀌지 않는다.
알고리즘 자체(이동평균, Naive, 계절 Naive)는 실제로 계산한다.
결과를 특정 파라미터가 선택되도록 조작하지 않는다.
"""
from __future__ import annotations

from typing import Any

import numpy as np

from be1_agent.analysis.tools import ToolSpec

MOCK_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="naive",
        display_name="단순 기준선(Naive)",
        description="직전 월 비용을 그대로 다음 월 예측값으로 사용하는 기준선 모델",
    ),
    ToolSpec(
        name="moving_average",
        display_name="이동평균",
        description="최근 window_size 개월 비용의 평균을 예측값으로 사용",
        param_space={"window_size": (2, 3, 4, 5, 6, 8, 10, 12)},
        initial_params=({"window_size": 3}, {"window_size": 6}, {"window_size": 12}),
        min_history_param="window_size",
    ),
    ToolSpec(
        name="seasonal_naive",
        display_name="계절 Naive(12개월 전 값)",
        description="12개월 전 같은 달의 비용을 예측값으로 사용 (계절성 검토가 가능한 길이에서만)",
        param_space={"season_length": (12,)},
        initial_params=({"season_length": 12},),
        min_history_const=12,
        requires_seasonality_review=True,
    ),
)

_META_KEYS = {"model", "horizon", "validation_points"}


class InsufficientHistory(ValueError):
    pass


def _predict_next(model: str, mp: dict[str, Any], history: np.ndarray) -> float:
    if model == "naive":
        if len(history) < 1:
            raise InsufficientHistory("history 가 비어 있습니다.")
        return float(history[-1])
    if model == "moving_average":
        w = int(mp["window_size"])
        if len(history) < w:
            raise InsufficientHistory(f"window_size={w} 에 필요한 과거 데이터가 부족합니다.")
        return float(history[-w:].mean())
    if model == "seasonal_naive":
        s = int(mp["season_length"])
        if len(history) < s:
            raise InsufficientHistory(f"season_length={s} 에 필요한 과거 데이터가 부족합니다.")
        return float(history[-s])
    raise ValueError(f"알 수 없는 모델: {model}")


class MockAnalysisToolkit:
    def __init__(self) -> None:
        self._specs = {s.name: s for s in MOCK_SPECS}

    def list_tools(self) -> list[ToolSpec]:
        return list(MOCK_SPECS)

    def _split(self, params: dict) -> tuple[str, dict[str, Any]]:
        model = params.get("model")
        spec = self._specs.get(model)
        if spec is None:
            raise ValueError(f"허용되지 않은 모델입니다: {model!r}")
        mp = {k: v for k, v in params.items() if k not in _META_KEYS}
        if not spec.is_allowed(mp):
            raise ValueError(f"허용되지 않은 파라미터입니다: {model} {mp}")
        return model, mp

    def analyze_timeseries(self, data: dict, params: dict) -> dict:
        model, mp = self._split(params)
        horizon = int(params["horizon"])
        history = list(map(float, data["values"]))
        forecast: list[float] = []
        for _ in range(horizon):  # 다단계 예측: 이전 예측값을 이어 붙여 반복
            nxt = _predict_next(model, mp, np.asarray(history))
            forecast.append(nxt)
            history.append(nxt)
        return {"forecast": forecast, "model": model, "params": mp}

    def evaluate_model(self, data: dict, params: dict) -> dict:
        """rolling-origin(시간 순서) 1-step 검증. 시점 t 의 예측은 values[:t] 만 사용한다."""
        model, mp = self._split(params)
        values = np.asarray(data["values"], dtype=float)
        n_val = int(params["validation_points"])
        errors: list[float] = []
        for t in range(len(values) - n_val, len(values)):
            if t < 1:
                continue
            try:
                pred = _predict_next(model, mp, values[:t])
            except InsufficientHistory:
                continue
            errors.append(float(values[t] - pred))
        if not errors:
            raise ValueError("검증 가능한 시점이 없습니다 (데이터 부족).")
        err = np.asarray(errors)
        return {
            "mae": float(np.abs(err).mean()),
            "rmse": float(np.sqrt((err**2).mean())),
            "n_validation_points": len(errors),
        }
