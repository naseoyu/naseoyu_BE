"""FE 프롬프트 사이드바용 채팅 (OpenAI, BE 서버에서만 호출).

POST /v1/chat  {message, history?, documents?, analysisRequest?, requestMemo?, aidcSpecs?, analysisResult?, currentPage?}
  → 200 {reply, model}
  → 503 OPENAI_NOT_CONFIGURED  (be1/.env 에 OPENAI_API_KEY·OPENAI_MODEL 이 없을 때. Mock 답변을 만들지 않는다)
  → 502 LLM_ERROR              (OpenAI 호출 실패)

- API 키는 BE 환경변수에서만 읽고 FE·응답·로그에 노출하지 않는다.
- 문서 원문(base64)은 받지 않는다. 비용 수치는 Python 분석 결과(analysisResult)에 있는 값만 인용하도록 지시한다.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, Callable

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from be1_agent.agent.llm_client import LLMClient, LLMError, OpenAILLMClient
from be1_agent.core.config import Settings

PATH = "/v1/chat"
MAX_CONTEXT_CHARS = 6000

SYSTEM_PROMPT = """당신은 AI 데이터센터 비용 분석 서비스의 한국어 어시스턴트입니다.
규칙:
1. 비용 금액·비율 등 숫자는 [분석 결과]에 있는 값만 인용합니다. 없는 숫자를 계산하거나 추정해 만들지 않습니다.
2. 분석 결과가 없거나 값이 없으면 "아직 분석된 값이 없습니다"라고 안내하고, 업로드 → 누락 항목 선택 → 분석 순서를 안내합니다.
3. 실제 입력값과 사용자가 승인한 추정값(기준 Excel 모델 계산값)을 구분해 설명하고, 추정값을 실제 결산 금액처럼 말하지 않습니다.
4. 예측값은 확정된 미래 비용이 아니라 모델 추정임을 밝힙니다. 근거 없는 절감액은 제시하지 않습니다.
5. 간결하게, 필요하면 항목 번호로 정리합니다."""


class ChatMessage(BaseModel):
    role: str
    content: str = Field(max_length=8000)


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    message: str = Field(min_length=1, max_length=4000)
    history: list[ChatMessage] = Field(default_factory=list, max_length=50)
    documents: list[dict[str, Any]] = Field(default_factory=list, max_length=50)
    analysisRequest: str = ""
    requestMemo: str = ""
    aidcSpecs: dict[str, Any] | None = None
    analysisResult: dict[str, Any] | None = None
    currentPage: str = ""


def _result_context(result: dict[str, Any] | None) -> str:
    if not result:
        return "분석 결과 없음"
    report = result.get("be1Report") or {}
    picked = {
        "summary": report.get("summary") or result.get("executiveSummary"),
        "metrics": report.get("metrics"),
        "estimates_applied": report.get("estimatesApplied"),
        "report": [b.get("text") for b in report.get("blocks", [])],
    }
    return json.dumps(picked, ensure_ascii=False)[:MAX_CONTEXT_CHARS]


def build_prompt(req: ChatRequest) -> str:
    docs = ", ".join(str(d.get("name") or d.get("originalFileName") or "문서") for d in req.documents) or "없음"
    specs = json.dumps({k: v for k, v in (req.aidcSpecs or {}).items() if v}, ensure_ascii=False) or "{}"
    history = "\n".join(f"{'사용자' if m.role == 'user' else '어시스턴트'}: {m.content[:1500]}"
                        for m in req.history[-8:] if m.role in ("user", "assistant"))
    return (f"[화면] {req.currentPage or '-'}\n[업로드 문서] {docs}\n[AIDC 조건] {specs}\n"
            f"[분석 요청] {req.analysisRequest or '-'} / 메모: {req.requestMemo or '-'}\n"
            f"[분석 결과]\n{_result_context(req.analysisResult)}\n"
            + (f"[이전 대화]\n{history}\n" if history else "")
            + f"[질문]\n{req.message.strip()}")


def default_client_factory() -> LLMClient | None:
    s = Settings.from_env()
    if not s.use_openai:
        return None
    return OpenAILLMClient(s.openai_api_key, s.openai_model, timeout=s.llm_timeout_seconds,  # type: ignore[arg-type]
                           max_retries=s.llm_max_retries)


def build_chat_router(client_factory: Callable[[], LLMClient | None] = default_client_factory) -> APIRouter:
    router = APIRouter(tags=["chat (BE1, OpenAI)"])

    @router.post(PATH)
    async def chat(body: dict):
        try:
            req = ChatRequest.model_validate(body)
        except ValidationError:
            return JSONResponse({"error": "프롬프트 내용을 입력해 주세요(최대 4,000자).", "code": "INVALID_CHAT_REQUEST"},
                                status_code=422)
        client = client_factory()
        if client is None:
            return JSONResponse({"error": "OpenAI API 키가 설정되지 않았습니다. BE 서버의 be1/.env 에 OPENAI_API_KEY 와 "
                                          "OPENAI_MODEL 을 입력한 뒤 서버를 다시 시작하세요.",
                                 "code": "OPENAI_NOT_CONFIGURED"}, status_code=503)
        try:
            reply = await asyncio.to_thread(client.complete, SYSTEM_PROMPT, build_prompt(req))
        except LLMError as exc:
            return JSONResponse({"error": f"OpenAI 응답을 받지 못했습니다. {exc}", "code": "LLM_ERROR"}, status_code=502)
        return {"reply": reply.strip(), "model": client.model}

    return router
