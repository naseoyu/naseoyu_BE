"""BE 1 Agent 실행 흐름.

입력 검증 -> 데이터 특징 분석 -> 전략 선택 -> 후보 평가(+재분석) -> 최종 선택/예측 -> 리포트 -> 완료

- 외부 진입점: run_agent(data) -> dict,  stream_agent(data) -> Iterator[dict]
- 분석 도구(AnalysisToolkit), LLM(LLMClient), 전략(Strategist)은 모두 주입 가능하다.
- 어떤 경우에도 예외를 밖으로 던지지 않고 status 가 failed/unanalyzable 인 결과를 반환한다.
- 종료 조건: 최대 라운드, 최대 평가 횟수, 더 이상 평가할 새 후보가 없음.
"""
from __future__ import annotations

import logging
import queue
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterator

from be1_agent.agent import events as ev
from be1_agent.agent.events import EventCallback, EventEmitter
from be1_agent.agent.llm_client import LLMClient, create_llm_client
from be1_agent.agent.report import (
    build_limitations,
    build_savings_suggestions,
    generate_report,
)
from be1_agent.agent.strategy import Candidate, DeterministicStrategist, Strategist, StrategyPlan, candidate_key
from be1_agent.analysis.features import compute_features, series_payload
from be1_agent.analysis.mock_tools import MockAnalysisToolkit
from be1_agent.analysis.tools import (
    AnalysisToolkit,
    ToolOutputError,
    ToolSpec,
    check_evaluation_output,
    check_forecast_output,
)
from be1_agent.analysis.validation import InputValidationError, assess_quality, parse_input
from be1_agent.core.config import Settings
from be1_agent.schemas.analysis import (
    AnalysisResult,
    AnalysisStatus,
    CandidateEvaluation,
    CostInput,
    DataFeatures,
    DecisionRecord,
    ErrorInfo,
    ForecastResult,
    InputSummary,
    SelectedModel,
)

logger = logging.getLogger("be1.agent")


def _next_months(last: str, n: int) -> list[str]:
    y, m = (int(p) for p in last.split("-"))
    out = []
    for i in range(1, n + 1):
        idx = (m - 1) + i
        out.append(f"{y + idx // 12:04d}-{idx % 12 + 1:02d}")
    return out


@dataclass
class _Run:
    """한 번의 분석 실행 상태 (오케스트레이터 인스턴스는 상태가 없어 재사용/동시 호출 가능)."""

    analysis_id: str
    emitter: EventEmitter
    stage: str = ev.STAGE_INPUT
    decisions: list[DecisionRecord] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    candidates: list[CandidateEvaluation] = field(default_factory=list)
    input_summary: InputSummary | None = None
    features: DataFeatures | None = None

    def decide(self, step: str, decision: str, reason: str, **evidence: Any) -> None:
        self.decisions.append(DecisionRecord(step=step, decision=decision, reason=reason, evidence=evidence))


class _Abort(Exception):
    def __init__(self, status: AnalysisStatus, code: str, message: str, details: list[str] | None = None):
        super().__init__(message)
        self.status, self.code, self.message, self.details = status, code, message, details or []


class AgentOrchestrator:
    def __init__(
        self,
        toolkit: AnalysisToolkit | None = None,
        llm_client: LLMClient | None = None,
        strategist: Strategist | None = None,
        settings: Settings | None = None,
    ):
        self.settings = settings or Settings.from_env()
        self.toolkit: AnalysisToolkit = toolkit or MockAnalysisToolkit()
        self.strategist: Strategist = strategist or DeterministicStrategist()
        self._llm = llm_client
        self._llm_note: str | None = None

    # ------------------------------------------------------------ public ----
    def run(
        self,
        data: Any,
        on_event: EventCallback | None = None,
        analysis_id: str | None = None,
    ) -> AnalysisResult:
        aid = analysis_id or f"an_{uuid.uuid4().hex[:12]}"
        run = _Run(aid, EventEmitter(aid, on_event))
        try:
            result = self._execute(data, run)
            run.emitter.emit(
                ev.STAGE_COMPLETED, "completed", "분석이 완료되었습니다.",
                final=True, result=result.model_dump(mode="json"),
            )
            return result
        except _Abort as ab:
            return self._finish_failed(run, ab.status, ab.code, ab.message, ab.details)
        except Exception as exc:  # 최후의 방어선: 예상 못한 오류도 실패 결과로 변환
            logger.exception("unexpected error in analysis %s", aid)
            return self._finish_failed(
                run, "failed", "UNEXPECTED_ERROR",
                "분석 중 예상하지 못한 오류가 발생했습니다.", [type(exc).__name__],
            )

    # ---------------------------------------------------------- pipeline ----
    def _execute(self, data: Any, run: _Run) -> AnalysisResult:
        s = self.settings
        em = run.emitter

        # 1. 입력 확인
        em.emit(ev.STAGE_INPUT, "running", "입력 데이터를 확인하고 있습니다.")
        try:
            ci = parse_input(data)
        except InputValidationError as exc:
            raise _Abort("failed", "INVALID_INPUT", "입력 데이터 형식이 올바르지 않습니다.", exc.errors) from None
        run.input_summary = InputSummary(
            datacenter_id=ci.datacenter_id, currency=ci.currency, amount_unit=ci.amount_unit,
            period_start=ci.records[0].month, period_end=ci.records[-1].month,
            n_observations=len(ci.records), components=ci.components,
        )
        issues = assess_quality(ci, s)
        if issues:
            raise _Abort(
                "unanalyzable", issues[0].code,
                "시계열 예측을 진행할 수 없는 데이터입니다.", [f"[{i.code}] {i.message}" for i in issues],
            )
        em.emit(ev.STAGE_INPUT, "completed", "입력 데이터 확인을 마쳤습니다.", {"n_observations": len(ci.records)})

        # 2. 데이터 특징 분석
        run.stage = ev.STAGE_FEATURES
        em.emit(ev.STAGE_FEATURES, "running", "데이터 특징(추세·변동성·이상치)을 분석하고 있습니다.")
        features = compute_features(ci, s)
        run.features = features
        run.decide(
            "data_features", f"추세={features.trend_direction}, 변동성={features.volatility_level}",
            "Python 계산 결과를 분석 전략의 근거로 사용",
            n_observations=features.n_observations, monthly_trend_pct=round(features.monthly_trend_pct, 3),
            volatility=round(features.volatility, 4), outlier_months=features.outlier_months,
            seasonality_reviewable=features.seasonality_reviewable,
        )
        em.emit(ev.STAGE_FEATURES, "completed", "데이터 특징 분석을 마쳤습니다.")

        # 3. 전략 선택
        run.stage = ev.STAGE_STRATEGY
        em.emit(ev.STAGE_STRATEGY, "running", "분석 전략을 선택하고 있습니다.")
        specs = {sp.name: sp for sp in self.toolkit.list_tools()}
        plan = self.strategist.plan_initial(features, list(specs.values()), s)
        plan = self._enforce_allowed(plan, specs, run)
        run.decide(
            "strategy", f"초기 후보 {len(plan.candidates)}개 선정",
            " ".join(plan.rationale) or "규칙 기반 선정",
            candidates=[c.key for c in plan.candidates], excluded=plan.excluded,
        )
        if not plan.candidates:
            raise _Abort("unanalyzable", "NO_FEASIBLE_CANDIDATE", "현재 데이터 길이로 적용 가능한 분석 후보가 없습니다.",
                         [f"{x['tool']} {x['params']}: {x['reason']}" for x in plan.excluded])
        em.emit(ev.STAGE_STRATEGY, "completed", "분석 전략을 선택했습니다.", {"planned_candidates": len(plan.candidates)})

        # 4. 후보 평가 + 재분석
        run.stage = ev.STAGE_EVALUATION
        em.emit(ev.STAGE_EVALUATION, "running", "예측 파라미터를 검증하고 있습니다.")
        total_series = series_payload(ci)
        best = self._evaluate_rounds(plan, specs, features, total_series, run)
        em.emit(ev.STAGE_EVALUATION, "completed", "파라미터 후보 평가를 마쳤습니다.",
                {"evaluated": len(run.candidates)})

        # 5. 최종 선택 + 예측
        run.stage = ev.STAGE_SELECTION
        em.emit(ev.STAGE_SELECTION, "running", "최종 파라미터를 선택하고 예측을 생성하고 있습니다.")
        selected = self._select(best, specs, run)
        forecast = self._forecast(ci, selected, specs, total_series, run)
        self._validate_selection(selected, features, run)
        em.emit(ev.STAGE_SELECTION, "completed", "최종 파라미터를 선택했습니다.")

        result = AnalysisResult(
            analysis_id=run.analysis_id, status="completed", created_at=_now(),
            input_summary=run.input_summary, data_features=features,
            algorithms_used=list(dict.fromkeys(specs[c.tool].display_name for c in run.candidates)),
            candidates=run.candidates, selected_model=selected, forecast=forecast,
            decision_log=run.decisions, savings_suggestions=build_savings_suggestions(features),
            warnings=run.warnings, limitations=build_limitations(),
        )

        # 6. 리포트 (실패해도 템플릿으로 대체되어 분석은 계속 완료 처리)
        run.stage = ev.STAGE_REPORT
        em.emit(ev.STAGE_REPORT, "running", "자연어 리포트를 생성하고 있습니다.")
        llm = self._get_llm(run)
        result.report = generate_report(result, specs, llm, s)
        if result.report.fallback_reason:
            run.warnings.append(result.report.fallback_reason)
        run.decide("report", f"리포트 출처={result.report.source}", result.report.fallback_reason or "LLM 응답이 수치 검증을 통과함")
        # AnalysisResult 는 리스트를 복사해 보관하므로 리포트 단계에서 추가된 항목을 다시 반영한다
        result.warnings = list(run.warnings)
        result.decision_log = list(run.decisions)
        em.emit(ev.STAGE_REPORT, "completed", "리포트 생성을 마쳤습니다.")
        return result

    # --------------------------------------------------------- evaluation ----
    def _enforce_allowed(self, plan: StrategyPlan, specs: dict[str, ToolSpec], run: _Run) -> StrategyPlan:
        """Strategist 가 허용 범위 밖의 도구/파라미터를 제안해도 실행하지 않는다."""
        ok: list[Candidate] = []
        for c in plan.candidates:
            spec = specs.get(c.tool)
            if spec is None or not spec.is_allowed(c.params):
                run.warnings.append(f"허용되지 않은 후보를 제외했습니다: {c.key}")
                continue
            ok.append(c)
        plan.candidates = ok
        return plan

    def _evaluate_one(self, c: Candidate, data: dict, round_no: int) -> CandidateEvaluation:
        params = {"model": c.tool, **c.params, "validation_points": self.settings.validation_points}
        try:
            mae, rmse, n = check_evaluation_output(self.toolkit.evaluate_model(data, params))
        except (ToolOutputError, Exception) as exc:  # 도구 실패는 후보 단위로 격리
            logger.warning("evaluate failed: %s %s", c.key, type(exc).__name__)
            return CandidateEvaluation(
                tool=c.tool, params=c.params, round=round_no, status="error",
                error_message=f"{type(exc).__name__}: {str(exc)[:200]}",
            )
        return CandidateEvaluation(
            tool=c.tool, params=c.params, round=round_no, status="ok",
            mae=mae, rmse=rmse, n_validation_points=n,
        )

    def _evaluate_rounds(
        self, plan: StrategyPlan, specs: dict[str, ToolSpec], features: DataFeatures, data: dict, run: _Run
    ) -> CandidateEvaluation:
        s = self.settings
        seen: set[str] = set()
        round_no = 1
        while True:
            planned = plan.candidates
            budget_left = s.max_total_evaluations - len(run.candidates)
            if len(planned) > budget_left:
                run.decide("budget", "평가 횟수 상한으로 일부 후보 생략",
                           f"max_total_evaluations={s.max_total_evaluations}",
                           skipped=[c.key for c in planned[budget_left:]])
                planned = planned[: max(budget_left, 0)]
            for i, cand in enumerate(planned, 1):
                seen.add(cand.key)
                evaluation = self._evaluate_one(cand, data, round_no)
                run.candidates.append(evaluation)
                run.emitter.emit(
                    ev.STAGE_EVALUATION, "running", f"후보를 검증했습니다 ({i}/{len(planned)}).",
                    {"round": round_no, "evaluated_in_round": i, "planned_in_round": len(planned)},
                )
            ok = [c for c in run.candidates if c.status == "ok"]
            failed = [c for c in run.candidates if c.status == "error" and c.round == round_no]
            if failed:
                run.warnings.append(f"{round_no}라운드에서 {len(failed)}개 후보 평가가 실패해 제외했습니다.")
            if not ok:
                raise _Abort("failed", "TOOL_FAILURE", "모든 분석 후보의 평가가 실패했습니다.",
                             [f"{c.tool} {c.params}: {c.error_message}" for c in run.candidates][:10])
            best = _pick_best(ok)
            run.decide(
                f"evaluation_round_{round_no}", f"라운드 {round_no}: 최적 후보 {candidate_key(best.tool, best.params)}",
                "검증 MAE 최소(동률이면 RMSE, 이후 평가 순서)",
                best_mae=round(best.mae, 2),  # type: ignore[arg-type]
                results={candidate_key(c.tool, c.params): round(c.mae, 2) for c in ok if c.round == round_no},  # type: ignore[arg-type]
            )
            # ---- 종료 조건 ----
            if round_no >= s.max_analysis_rounds:
                run.decide("stop", "재분석 중단", f"최대 라운드({s.max_analysis_rounds}) 도달")
                return best
            if len(run.candidates) >= s.max_total_evaluations:
                run.decide("stop", "재분석 중단", f"최대 평가 횟수({s.max_total_evaluations}) 도달")
                return best
            plan = self.strategist.plan_refinement(features, list(specs.values()), best, seen, s)
            plan = self._enforce_allowed(plan, specs, run)
            plan.candidates = [c for c in plan.candidates if c.key not in seen]
            if not plan.candidates:
                run.decide("stop", "재분석 중단", "추가로 검증할 새 후보가 없음")
                return best
            round_no += 1
            run.decide("refinement", f"라운드 {round_no} 재분석: 후보 {len(plan.candidates)}개 추가",
                       " ".join(plan.rationale), candidates=[c.key for c in plan.candidates])

    # ---------------------------------------------------- selection/forecast ----
    def _select(self, best: CandidateEvaluation, specs: dict[str, ToolSpec], run: _Run) -> SelectedModel:
        ok = [c for c in run.candidates if c.status == "ok"]
        naive = next((c for c in ok if c.tool == "naive"), None)
        improvement = None
        if naive and naive.mae:
            improvement = (naive.mae - best.mae) / naive.mae * 100  # type: ignore[operator]
        n_ok = len(ok)
        reason = (
            f"{n_ok}개 유효 후보 중 시간 순서 검증 구간의 MAE 가 가장 낮았습니다."
        )
        if best.tool == "naive":
            reason += " 단순 기준선이 가장 낮아 더 복잡한 모델의 이점은 확인되지 않았습니다."
        selected = SelectedModel(
            tool=best.tool, display_name=specs[best.tool].display_name, params=best.params,
            mae=best.mae, rmse=best.rmse,  # type: ignore[arg-type]
            naive_mae=naive.mae if naive else None, improvement_vs_naive_pct=improvement, reason=reason,
        )
        run.decide("final_selection", f"{candidate_key(best.tool, best.params)} 선택", reason,
                   mae=round(best.mae, 2), rmse=round(best.rmse, 2))  # type: ignore[arg-type]
        return selected

    def _forecast(
        self, ci: CostInput, sel: SelectedModel, specs: dict[str, ToolSpec], total: dict, run: _Run
    ) -> ForecastResult:
        h = self.settings.forecast_horizon
        params = {"model": sel.tool, **sel.params, "horizon": h}
        try:
            fc = check_forecast_output(self.toolkit.analyze_timeseries(total, params), h)
        except Exception as exc:
            raise _Abort("failed", "FORECAST_FAILED", "선택한 모델로 예측을 생성하지 못했습니다.",
                         [f"{type(exc).__name__}: {str(exc)[:200]}"]) from None
        comps: dict[str, list[float]] = {}
        for name in ci.components:  # 항목별 예측은 보조 정보: 실패해도 전체 분석은 유지
            try:
                comps[name] = check_forecast_output(
                    self.toolkit.analyze_timeseries(series_payload(ci, name), params), h
                )
            except Exception as exc:
                run.warnings.append(f"항목 '{name}' 예측에 실패해 제외했습니다 ({type(exc).__name__}).")
        if any(v < 0 for v in fc):
            run.warnings.append("예측값 중 음수가 있습니다. 모델 결과를 그대로 신뢰하기 어렵습니다.")
        return ForecastResult(
            horizon=h, months=_next_months(ci.records[-1].month, h), total=fc, components=comps,
            basis=f"{sel.display_name} {sel.params} 로 마지막 관측월 이후 {h}개월을 반복 예측한 점 예측",
        )

    def _validate_selection(self, sel: SelectedModel, features: DataFeatures, run: _Run) -> None:
        """결과 검증: 오차 수준/기준선 대비/데이터 특성에 따른 경고."""
        s = self.settings
        if features.total_mean > 0 and sel.mae / features.total_mean > s.relative_error_warn:
            run.warnings.append(
                f"검증 MAE 가 평균 총비용의 {sel.mae / features.total_mean * 100:.1f}% 로 비교적 큽니다. 예측을 참고용으로만 사용하세요."
            )
        if sel.improvement_vs_naive_pct is not None and sel.tool != "naive" and sel.improvement_vs_naive_pct <= 0:
            run.warnings.append("선택 모델이 Naive 기준선보다 나은 점이 확인되지 않았습니다.")
        if features.outlier_months:
            run.warnings.append(
                f"총비용에 이상치 후보 월이 있습니다({', '.join(features.outlier_months)}). 평균형 모델은 영향을 받을 수 있습니다."
            )
        if not features.seasonality_reviewable:
            run.warnings.append("관측치가 24개월 미만이라 계절성은 검토하지 못했습니다.")
        run.decide("validation_check", "선택 결과 검증 완료", "오차 수준·기준선 대비·이상치 영향 점검", warnings=len(run.warnings))

    # ------------------------------------------------------------ helpers ----
    def _get_llm(self, run: _Run) -> LLMClient:
        if self._llm is None:
            try:
                self._llm, note = create_llm_client(self.settings)
                if note:
                    run.warnings.append(note)
            except Exception as exc:  # 설정 오류도 분석 전체를 실패시키지 않는다
                from be1_agent.agent.llm_client import MockLLMClient

                run.warnings.append(f"LLM 설정 오류로 Mock LLM 을 사용했습니다: {exc}")
                return MockLLMClient()
        return self._llm

    def _finish_failed(
        self, run: _Run, status: AnalysisStatus, code: str, message: str, details: list[str]
    ) -> AnalysisResult:
        result = AnalysisResult(
            analysis_id=run.analysis_id, status=status, created_at=_now(),
            input_summary=run.input_summary, data_features=run.features, candidates=run.candidates,
            decision_log=run.decisions, warnings=run.warnings,
            error=ErrorInfo(code=code, message=message, details=details),
        )
        user_msg = "분석할 수 없는 데이터입니다." if status == "unanalyzable" else "분석 중 오류가 발생했습니다."
        run.emitter.emit(run.stage, "failed", f"{user_msg} {message}", {"code": code},
                         final=True, result=result.model_dump(mode="json"))
        return result


def _pick_best(ok: list[CandidateEvaluation]) -> CandidateEvaluation:
    # 동률 처리: MAE -> RMSE -> 평가 순서(list 순서). 결정론적.
    return min(enumerate(ok), key=lambda p: (p[1].mae, p[1].rmse, p[0]))[1]  # type: ignore[type-var]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# -------------------------------------------------------------- 진입점 ----
def run_agent(
    data: dict,
    *,
    on_event: EventCallback | None = None,
    toolkit: AnalysisToolkit | None = None,
    llm_client: LLMClient | None = None,
    strategist: Strategist | None = None,
    settings: Settings | None = None,
) -> dict:
    """BE 2 가 호출하는 단일 진입점. 항상 AnalysisResult 를 JSON dict 로 반환한다(예외 없음)."""
    orch = AgentOrchestrator(toolkit, llm_client, strategist, settings)
    return orch.run(data, on_event=on_event).model_dump(mode="json")


def stream_agent(data: dict, **kwargs: Any) -> Iterator[dict]:
    """진행 이벤트를 발생 즉시 yield 하는 iterator (SSE 연결용). 마지막 이벤트(final=True)에 result 포함."""
    q: queue.Queue = queue.Queue()
    done = object()

    def worker() -> None:
        try:
            run_agent(data, on_event=lambda e: q.put(e.model_dump(mode="json")), **kwargs)
        finally:
            q.put(done)

    threading.Thread(target=worker, daemon=True).start()
    while True:
        item = q.get()
        if item is done:
            return
        yield item
