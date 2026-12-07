"""진행 상태 이벤트.

- 이벤트는 Agent 가 실제로 해당 단계를 시작/완료/실패했을 때만 생성된다.
- 실제 진행률을 알 수 없으므로 임의의 퍼센트는 만들지 않는다. 필요한 경우 detail 에 실제 카운트
  (예: evaluated=3, planned=7)만 담는다.
- message 는 사용자(FE)에게 보여줄 문장이다. 디버그 정보는 logging('be1.agent')로만 남긴다.
- SSE 서버는 BE 2 담당. `ProgressEvent.to_sse()` 로 SSE 포맷 문자열을 얻을 수 있다.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any, Callable, Literal

from pydantic import BaseModel

logger = logging.getLogger("be1.agent")

STAGE_INPUT = "input_validation"
STAGE_FEATURES = "feature_analysis"
STAGE_STRATEGY = "strategy_selection"
STAGE_EVALUATION = "parameter_evaluation"
STAGE_SELECTION = "final_selection"
STAGE_REPORT = "report_generation"
STAGE_COMPLETED = "completed"

STAGES = (
    STAGE_INPUT,
    STAGE_FEATURES,
    STAGE_STRATEGY,
    STAGE_EVALUATION,
    STAGE_SELECTION,
    STAGE_REPORT,
    STAGE_COMPLETED,
)

EventStatus = Literal["running", "completed", "failed"]


class ProgressEvent(BaseModel):
    sequence: int
    analysis_id: str
    stage: str
    status: EventStatus
    message: str
    detail: dict[str, Any] | None = None
    timestamp: str
    final: bool = False  # 마지막 이벤트(완료 또는 실패)
    result: dict[str, Any] | None = None  # final=True 일 때만 최종 결과(JSON)

    def to_sse(self) -> str:
        return f"event: progress\ndata: {self.model_dump_json()}\n\n"


EventCallback = Callable[[ProgressEvent], None]


class EventEmitter:
    def __init__(self, analysis_id: str, callback: EventCallback | None = None):
        self.analysis_id = analysis_id
        self._callback = callback
        self._seq = 0
        self.history: list[ProgressEvent] = []

    def emit(
        self,
        stage: str,
        status: EventStatus,
        message: str,
        detail: dict[str, Any] | None = None,
        *,
        final: bool = False,
        result: dict[str, Any] | None = None,
    ) -> ProgressEvent:
        self._seq += 1
        event = ProgressEvent(
            sequence=self._seq,
            analysis_id=self.analysis_id,
            stage=stage,
            status=status,
            message=message,
            detail=detail,
            timestamp=datetime.now(timezone.utc).isoformat(),
            final=final,
            result=result,
        )
        self.history.append(event)
        logger.debug("event #%d %s/%s", event.sequence, stage, status)
        if self._callback is not None:
            try:
                self._callback(event)
            except Exception:  # 소비자(BE 2) 쪽 오류가 분석을 중단시키면 안 된다
                logger.exception("event callback failed")
        return event


def event_to_json(event: ProgressEvent) -> str:
    return json.dumps(event.model_dump(), ensure_ascii=False)
