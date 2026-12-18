"""LLM 클라이언트 (OpenAI / Mock).

- OpenAI 공식 Python SDK 의 Responses API(client.responses.create)를 사용한다.
- 모델명은 환경변수 OPENAI_MODEL 에서만 읽는다 (하드코딩 금지).
- temperature 같은 모델별 지원이 갈리는 옵션은 보내지 않는다 (모델 호환성 우선).
- 어떤 실패도 LLMError 로 변환한다. 호출한 쪽(report.py)이 템플릿 리포트로 안전하게 대체한다.
- API 키는 로그/예외 메시지에 노출하지 않는다.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Protocol

from be1_agent.agent.report_template import render_template_report
from be1_agent.core.config import ConfigError, Settings

logger = logging.getLogger("be1.agent")


class LLMError(Exception):
    """LLM 호출/응답 처리 실패."""


class LLMClient(Protocol):
    model: str | None

    def complete(self, system_prompt: str, user_prompt: str) -> str: ...


def redact(text: str, secret: str | None) -> str:
    if secret:
        text = text.replace(secret, "***")
    return re.sub(r"sk-[A-Za-z0-9_\-]{8,}", "sk-***", text)


class MockLLMClient:
    """API 키 없이 동작하는 결정론적 Mock. 프롬프트의 <facts> 만으로 한국어 리포트 JSON 을 만든다."""

    model: str | None = "mock"

    def complete(self, system_prompt: str, user_prompt: str) -> str:
        m = re.search(r"<facts>(.*?)</facts>", user_prompt, re.DOTALL)
        if not m:
            raise LLMError("Mock LLM: 프롬프트에서 facts 를 찾을 수 없습니다.")
        facts = json.loads(m.group(1))
        return json.dumps({"report": render_template_report(facts)}, ensure_ascii=False)


class OpenAILLMClient:
    def __init__(
        self,
        api_key: str,
        model: str,
        timeout: float = 60.0,
        max_retries: int = 2,
        client: Any | None = None,  # 테스트용 주입
    ):
        self.model = model
        self._api_key = api_key
        if client is not None:
            self._client = client
            return
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise ConfigError("openai 패키지가 설치되어 있지 않습니다. pip install -r requirements.txt") from exc
        self._client = OpenAI(api_key=api_key, timeout=timeout, max_retries=max_retries)

    def complete(self, system_prompt: str, user_prompt: str) -> str:
        try:
            resp = self._client.responses.create(
                model=self.model,
                instructions=system_prompt,
                input=user_prompt,
            )
            text = getattr(resp, "output_text", None)
        except Exception as exc:  # openai.APIError 계열 + 네트워크 오류 전부
            logger.warning("OpenAI call failed: %s", type(exc).__name__)
            raise LLMError(f"OpenAI 호출 실패({type(exc).__name__}): {redact(str(exc), self._api_key)[:200]}") from None
        if not isinstance(text, str) or not text.strip():
            raise LLMError("OpenAI 응답에 텍스트가 없습니다.")
        return text


def create_llm_client(settings: Settings) -> tuple[LLMClient, str | None]:
    """(client, 안내 메시지). auto 모드에서 키/모델이 없으면 Mock 으로 대체하고 사유를 반환한다."""
    mode = settings.llm_mode
    if mode == "mock":
        return MockLLMClient(), None
    if settings.use_openai:
        return (
            OpenAILLMClient(
                settings.openai_api_key,  # type: ignore[arg-type]
                settings.openai_model,  # type: ignore[arg-type]
                timeout=settings.llm_timeout_seconds,
                max_retries=settings.llm_max_retries,
            ),
            None,
        )
    if mode == "openai":
        raise ConfigError("LLM_MODE=openai 이지만 OPENAI_API_KEY 또는 OPENAI_MODEL 이 설정되지 않았습니다.")
    return MockLLMClient(), "OPENAI_API_KEY/OPENAI_MODEL 이 없어 Mock LLM 으로 리포트를 생성했습니다."
