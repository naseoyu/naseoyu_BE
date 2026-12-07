"""BE2 Agent 연결 규약(be2/docs/BE1_HANDOFF.md) 구현.

BE2 설정:
    BE2_AGENT_FACTORY=be1_agent.integrations.be2_adapter:TeamAgent
    BE2_AGENT_REVISION=be1-confirmed-v1

- 지원 입력: be1.confirmed_costs.v1 (사용자가 추정값 적용/제외를 확정한 데이터, /v1/intake/{id}/confirm 이 생성)
- 원시 CSV(be2.csv.raw.v1)는 지원 선언하지 않는다 → BE2 가 실행 전에 거부한다(매핑·누락 선택 없이 분석하지 않음).
- 동기 분석은 asyncio.to_thread 로 실행하고, 진행 이벤트는 run_coroutine_threadsafe 로 BE2 emit 을 기다려 전달한다.
- OpenAI 키는 BE1 이 환경변수로만 읽고 입력·결과·이벤트에 담지 않는다.
"""
from __future__ import annotations

import asyncio
import logging

from be1_agent.agent.confirmed_flow import CONFIRMED_SCHEMA, analyze_confirmed
from be1_agent.core.config import Settings

log = logging.getLogger("be1.adapter")
EMIT_TIMEOUT_SECONDS = 30


class UnsupportedInput(ValueError):
    pass


class TeamAgent:
    supported_input_schemas = (CONFIRMED_SCHEMA,)

    def __init__(self, settings: Settings | None = None):
        self._settings = settings

    async def analyze(self, scenario, emit):
        inputs = dict(scenario.inputs)
        schema = inputs.get("input_schema")
        if schema != CONFIRMED_SCHEMA:
            raise UnsupportedInput(f"BE1 Agent 는 {CONFIRMED_SCHEMA} 입력만 분석합니다 (받은 값: {schema!r}).")
        loop = asyncio.get_running_loop()
        settings = self._settings or Settings.from_env()

        def emit_sync(kind: str, payload: dict) -> None:
            fut = asyncio.run_coroutine_threadsafe(emit(kind, payload), loop)
            fut.result(timeout=EMIT_TIMEOUT_SECONDS)  # 실패(취소·임대 상실)는 예외로 분석을 중단시킨다

        return await asyncio.to_thread(analyze_confirmed, inputs, emit_sync, settings)
