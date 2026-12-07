"""테스트 공용 헬퍼."""
from __future__ import annotations

from typing import Any

import numpy as np

from be1_agent.analysis.tools import FunctionToolkit, ToolSpec
from be1_agent.core.config import Settings


def month_list(n: int, start: str = "2024-01") -> list[str]:
    y, m = (int(p) for p in start.split("-"))
    return [f"{y + (m - 1 + i) // 12:04d}-{(m - 1 + i) % 12 + 1:02d}" for i in range(n)]


def make_payload(series: dict[str, list[float]], start: str = "2024-01", **extra: Any) -> dict:
    n = len(next(iter(series.values())))
    return {
        "datacenter_id": "TEST",
        "currency": "KRW",
        "records": [
            {"month": mo, **{k: v[i] for k, v in series.items()}} for i, mo in enumerate(month_list(n, start))
        ],
        **extra,
    }


def flat_noisy_payload(n: int = 30, seed: int = 0) -> dict:
    rng = np.random.default_rng(seed)
    return make_payload(
        {"a": list(100 + rng.normal(0, 5, n)), "b": list(50 + rng.normal(0, 2, n))}
    )


def mock_settings(**overrides: Any) -> Settings:
    return Settings(llm_mode="mock", **overrides)


def stub_ma_toolkit(mae_fn=lambda w: abs(w - 5) + 1.0, fail_for: set[int] | None = None) -> FunctionToolkit:
    """window_size 에 대해 결정된 MAE 를 돌려주는 스텁 (재분석/종료 조건 테스트용)."""
    spec = ToolSpec(
        name="moving_average",
        display_name="이동평균(스텁)",
        description="stub",
        param_space={"window_size": (2, 3, 4, 5, 6, 8, 10, 12)},
        initial_params=({"window_size": 3}, {"window_size": 6}, {"window_size": 12}),
        min_history_param="window_size",
    )

    def evaluate(data: dict, params: dict) -> dict:
        w = params["window_size"]
        if fail_for and w in fail_for:
            raise RuntimeError("stub failure")
        return {"mae": mae_fn(w), "rmse": mae_fn(w) * 1.1, "n_validation_points": params["validation_points"]}

    def analyze(data: dict, params: dict) -> dict:
        return {"forecast": [float(data["values"][-1])] * params["horizon"]}

    return FunctionToolkit([spec], analyze, evaluate)
