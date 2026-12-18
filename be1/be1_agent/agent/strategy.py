

"""분석 전략 선택.

Strategist 는 '무엇을 평가할지'를 정한다 (후보 도구/파라미터 선정, 재분석 후보 제안).
- 기본 구현(DeterministicStrategist)은 규칙 기반이며 결과는 같은 입력에 대해 항상 동일하다.
- 추후 LLM 이 '추가 분석이 필요한지' 판단하도록 확장하려면 같은 프로토콜을 구현하되,
  반드시 ToolSpec.param_space 안의 후보만 반환해야 한다 (오케스트레이터가 다시 검사한다).

특정 window_size 를 미리 지정하지 않는다. 최종 선택은 오직 검증 오차로 결정된다.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from be1_agent.analysis.tools import ToolSpec
from be1_agent.core.config import Settings
from be1_agent.schemas.analysis import CandidateEvaluation, DataFeatures


@dataclass(frozen=True)
class Candidate:
    tool: str
    params: dict[str, Any]

    @property
    def key(self) -> str:
        return candidate_key(self.tool, self.params)


def candidate_key(tool: str, params: dict[str, Any]) -> str:
    suffix = ",".join(f"{k}={params[k]}" for k in sorted(params))
    return f"{tool}:{suffix}" if suffix else tool


@dataclass
class StrategyPlan:
    candidates: list[Candidate] = field(default_factory=list)
    excluded: list[dict[str, Any]] = field(default_factory=list)  # {tool, params, reason}
    rationale: list[str] = field(default_factory=list)


class Strategist(Protocol):
    def plan_initial(
        self, features: DataFeatures, specs: list[ToolSpec], settings: Settings
    ) -> StrategyPlan: ...

    def plan_refinement(
        self,
        features: DataFeatures,
        specs: list[ToolSpec],
        best: CandidateEvaluation,
        evaluated_keys: set[str],
        settings: Settings,
    ) -> StrategyPlan: ...


def _feasible(spec: ToolSpec, params: dict[str, Any], features: DataFeatures, settings: Settings) -> str | None:
    """적용 불가 사유를 반환 (가능하면 None). 학습 구간 = 전체 - 검증 구간."""
    train_len = features.n_observations - settings.validation_points
    need = spec.min_history(params)
    if train_len < need:
        return f"검증 구간을 제외한 학습 데이터 {train_len}개월 < 필요 {need}개월"
    return None


class DeterministicStrategist:
    def plan_initial(
        self, features: DataFeatures, specs: list[ToolSpec], settings: Settings
    ) -> StrategyPlan:
        plan = StrategyPlan()
        for spec in specs:
            for params in spec.initial_params:
                if spec.requires_seasonality_review and not features.seasonality_reviewable:
                    plan.excluded.append(
                        {
                            "tool": spec.name,
                            "params": params,
                            "reason": f"관측치 {features.n_observations}개 < 계절성 검토 최소 {settings.seasonality_min_obs}개",
                        }
                    )
                    continue
                reason = _feasible(spec, params, features, settings)
                if reason:
                    plan.excluded.append({"tool": spec.name, "params": params, "reason": reason})
                    continue
                plan.candidates.append(Candidate(spec.name, dict(params)))

        plan.rationale.append(
            f"데이터 {features.n_observations}개월, 추세={features.trend_direction}, "
            f"변동성={features.volatility_level}, 이상치 후보 {len(features.outlier_months)}개월."
        )
        if features.volatility_level == "high":
            plan.rationale.append("변동성이 높아 짧은 창과 긴 창을 모두 비교해 노이즈 민감도를 확인한다.")
        if features.trend_direction != "flat":
            plan.rationale.append("뚜렷한 추세가 있어 평균형 모델이 뒤처질 수 있으므로 Naive 기준선과 함께 비교한다.")
        if features.seasonality_reviewable:
            plan.rationale.append("2주기 이상의 데이터가 있어 계절 모델도 후보에 포함한다.")
        else:
            plan.rationale.append("데이터가 24개월 미만이라 계절성은 검토하지 않는다.")
        plan.rationale.append("모든 후보를 동일한 시간 순서 검증 구간에서 평가하고 MAE 로 비교한다.")
        return plan

    def plan_refinement(
        self,
        features: DataFeatures,
        specs: list[ToolSpec],
        best: CandidateEvaluation,
        evaluated_keys: set[str],
        settings: Settings,
    ) -> StrategyPlan:
        """현재 최적 후보의 파라미터 '인접 값'(허용 범위 내)을 추가 검증한다."""
        plan = StrategyPlan()
        spec = next((s for s in specs if s.name == best.tool), None)
        if spec is None or not spec.param_space:
            return plan
        for pname, space in spec.param_space.items():
            if best.params.get(pname) not in space:
                continue
            idx = space.index(best.params[pname])
            for j in (idx - 1, idx + 1):
                if not 0 <= j < len(space):
                    continue
                params = {**best.params, pname: space[j]}
                key = candidate_key(spec.name, params)
                if key in evaluated_keys or any(c.key == key for c in plan.candidates):
                    continue
                reason = _feasible(spec, params, features, settings)
                if reason:
                    plan.excluded.append({"tool": spec.name, "params": params, "reason": reason})
                else:
                    plan.candidates.append(Candidate(spec.name, params))
        if plan.candidates:
            plan.rationale.append(
                f"현재 최적 후보({best.tool} {best.params})의 인접 파라미터가 아직 검증되지 않아 추가로 평가한다."
            )
        return plan
