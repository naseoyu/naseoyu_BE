"""분석 도구 인터페이스 (Data 담당 코드와 BE 1 사이의 계약).

Agent 는 `AnalysisToolkit` 프로토콜에만 의존한다. 실제 Data 담당 함수가 완성되면
`FunctionToolkit` 으로 감싸거나 프로토콜을 구현한 클래스를 `run_agent(toolkit=...)` 에 주입하면 된다.

Agent 는 `ToolSpec.param_space` 안의 값만 실행한다 (임의 코드/파라미터 실행 금지).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol


@dataclass(frozen=True)
class ToolSpec:
    name: str
    display_name: str
    description: str
    # 파라미터별 허용 값(정렬된 순서). 이 범위 밖은 실행되지 않는다.
    param_space: dict[str, tuple] = field(default_factory=dict)
    # 첫 라운드에 평가할 후보 (param_space 의 부분집합)
    initial_params: tuple[dict[str, Any], ...] = ({},)
    # 필요한 최소 과거 관측치 = max(params[min_history_param], min_history_const)
    min_history_param: str | None = None
    min_history_const: int = 1
    requires_seasonality_review: bool = False

    def is_allowed(self, params: dict[str, Any]) -> bool:
        if set(params) != set(self.param_space):
            return False
        return all(params[k] in self.param_space[k] for k in params)

    def min_history(self, params: dict[str, Any]) -> int:
        base = int(params[self.min_history_param]) if self.min_history_param else 1
        return max(base, self.min_history_const)


class AnalysisToolkit(Protocol):
    """Data 담당이 구현해야 하는 규격.

    data  = {"name": str, "currency": str, "months": ["2025-01", ...], "values": [float, ...]}
    params 는 항상 {"model": <ToolSpec.name>, <모델 파라미터...>, ...} 형태다.
    """

    def list_tools(self) -> list[ToolSpec]: ...

    def analyze_timeseries(self, data: dict, params: dict) -> dict:
        """params 에 'horizon' 포함. 반환: {"forecast": [float * horizon], ...}"""
        ...

    def evaluate_model(self, data: dict, params: dict) -> dict:
        """params 에 'validation_points' 포함.
        마지막 N개월을 시간 순서대로(각 시점은 그 이전 데이터만 사용) 1-step 예측해 오차 계산.
        반환: {"mae": float, "rmse": float, "n_validation_points": int}
        """
        ...


class FunctionToolkit:
    """Data 담당의 독립 함수 두 개를 AnalysisToolkit 으로 감싸는 어댑터."""

    def __init__(
        self,
        specs: list[ToolSpec],
        analyze_fn: Callable[[dict, dict], dict],
        evaluate_fn: Callable[[dict, dict], dict],
    ):
        self._specs = list(specs)
        self._analyze = analyze_fn
        self._evaluate = evaluate_fn

    def list_tools(self) -> list[ToolSpec]:
        return list(self._specs)

    def analyze_timeseries(self, data: dict, params: dict) -> dict:
        return self._analyze(data, params)

    def evaluate_model(self, data: dict, params: dict) -> dict:
        return self._evaluate(data, params)


class ToolOutputError(Exception):
    """도구가 계약에 맞지 않는 결과를 반환한 경우."""


def _finite(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def check_evaluation_output(out: Any) -> tuple[float, float, int]:
    if not isinstance(out, dict):
        raise ToolOutputError("evaluate_model 결과가 dict 가 아닙니다.")
    mae, rmse, n = out.get("mae"), out.get("rmse"), out.get("n_validation_points")
    if not _finite(mae) or mae < 0:
        raise ToolOutputError("mae 가 유효한(유한, 0 이상) 숫자가 아닙니다.")
    if not _finite(rmse) or rmse < 0:
        raise ToolOutputError("rmse 가 유효한(유한, 0 이상) 숫자가 아닙니다.")
    if not isinstance(n, int) or n < 1:
        raise ToolOutputError("n_validation_points 가 1 이상의 정수가 아닙니다.")
    return float(mae), float(rmse), n


def check_forecast_output(out: Any, horizon: int) -> list[float]:
    if not isinstance(out, dict) or not isinstance(out.get("forecast"), list):
        raise ToolOutputError("analyze_timeseries 결과에 'forecast' 리스트가 없습니다.")
    fc = out["forecast"]
    if len(fc) != horizon:
        raise ToolOutputError(f"forecast 길이가 {len(fc)} 입니다 (기대값 {horizon}).")
    if not all(_finite(v) for v in fc):
        raise ToolOutputError("forecast 에 유한하지 않은 값이 있습니다.")
    return [float(v) for v in fc]
