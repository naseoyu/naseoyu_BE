"""/v1/chat — OpenAI 클라이언트는 가짜로 주입 (실제 OpenAI 호출 없음)."""
from fastapi import FastAPI
from fastapi.testclient import TestClient

from be1_agent.agent.llm_client import LLMError
from be1_agent.chat.api import build_chat_router, build_prompt, ChatRequest


class FakeClient:
    model = "fake-openai"

    def __init__(self, reply="답변", fail=False):
        self.reply, self.fail, self.calls = reply, fail, []

    def complete(self, system_prompt, user_prompt):
        self.calls.append((system_prompt, user_prompt))
        if self.fail:
            raise LLMError("timeout")
        return self.reply


def client_with(factory):
    app = FastAPI()
    app.include_router(build_chat_router(factory))
    return TestClient(app)


def test_no_key_returns_503_without_fake_reply():
    r = client_with(lambda: None).post("/v1/chat", json={"message": "전력료는?"})
    assert r.status_code == 503 and r.json()["code"] == "OPENAI_NOT_CONFIGURED" and "reply" not in r.json()


def test_reply_uses_analysis_context_and_number_rule():
    fake = FakeClient(" 전력료가 가장 큽니다. ")
    body = {"message": "가장 큰 비용은?", "history": [{"role": "user", "content": "안녕"}],
            "documents": [{"name": "costs.csv", "base64Data": "AAAA"}],
            "analysisResult": {"be1Report": {"summary": "포함 비용 합계 100원", "metrics": {"total_included_krw": "100"},
                                             "blocks": [{"id": "s1", "text": "## 1. 분석 개요"}]}}}
    r = client_with(lambda: fake).post("/v1/chat", json=body)
    assert r.status_code == 200 and r.json() == {"reply": "전력료가 가장 큽니다.", "model": "fake-openai"}
    system, user = fake.calls[0]
    assert "없는 숫자를 계산하거나 추정해 만들지 않습니다" in system
    assert "포함 비용 합계 100원" in user and "costs.csv" in user and "AAAA" not in user  # 원문 미전송


def test_llm_failure_and_invalid_request():
    c = client_with(lambda: FakeClient(fail=True))
    assert c.post("/v1/chat", json={"message": "x"}).json()["code"] == "LLM_ERROR"
    assert c.post("/v1/chat", json={"message": ""}).status_code == 422


def test_prompt_without_result():
    assert "분석 결과 없음" in build_prompt(ChatRequest(message="안녕"))
