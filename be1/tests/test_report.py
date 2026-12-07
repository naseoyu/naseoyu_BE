import json

import openai
import pytest

from be1_agent.agent import run_agent
from be1_agent.agent.llm_client import (
    LLMError,
    MockLLMClient,
    OpenAILLMClient,
    create_llm_client,
    redact,
)
from be1_agent.agent.report import ADDITIONAL_DATA, parse_llm_report, validate_report_text
from be1_agent.agent.report_template import SECTION_TITLES
from be1_agent.analysis.mock_data import generate_mock_data
from be1_agent.core.config import ConfigError, Settings
from helpers import mock_settings

DATA = generate_mock_data("steady")


class FakeLLM:
    model = "fake"

    def __init__(self, text=None, exc=None):
        self.text, self.exc = text, exc

    def complete(self, system_prompt, user_prompt):
        if self.exc:
            raise self.exc
        return self.text


def run_with(llm):
    return run_agent(DATA, llm_client=llm, settings=mock_settings())


# 7 / 리포트 내용 ------------------------------------------------------------
def test_mock_report_has_all_ten_sections_in_korean():
    r = run_with(MockLLMClient())
    text = r["report"]["text"]
    assert r["report"]["source"] == "llm" and r["report"]["model"] == "mock"
    for i, title in enumerate(SECTION_TITLES, 1):
        assert f"## {i}. {title}" in text
    assert "electricity_cost" in text  # 최대 비용 항목
    assert r["selected_model"]["display_name"] in text


def test_report_numbers_come_from_tool_results():
    r = run_with(MockLLMClient())
    mae = f"{r['selected_model']['mae']:,.0f}"
    first_fc = f"{r['forecast']['total'][0]:,.0f}"
    assert mae in r["report"]["text"] and first_fc in r["report"]["text"]


def test_savings_suggestions_are_qualitative_only():
    r = run_with(MockLLMClient())
    assert r["savings_suggestions"]
    assert all(s["quantified"] is False for s in r["savings_suggestions"])
    text = r["report"]["text"]
    assert "정량적인 절감액은 제시하지 않고" in text
    assert all(item in text for item in ADDITIONAL_DATA)


# 10 -----------------------------------------------------------------------
def test_llm_error_falls_back_to_template():
    r = run_with(FakeLLM(exc=LLMError("boom")))
    assert r["status"] == "completed"
    assert r["report"]["source"] == "template" and "boom" in r["report"]["fallback_reason"]
    assert all(t in r["report"]["text"] for t in SECTION_TITLES)
    assert r["report"]["fallback_reason"] in r["warnings"]


def test_unexpected_llm_exception_type_is_not_swallowed_silently_by_openai_wrapper():
    class Boom:
        class responses:
            @staticmethod
            def create(**kw):
                raise openai.OpenAIError("auth failed for key sk-test-abcdefghij")

    client = OpenAILLMClient("sk-test-abcdefghij", "some-model", client=Boom())
    with pytest.raises(LLMError) as ei:
        client.complete("s", "u")
    assert "sk-test-abcdefghij" not in str(ei.value)
    r = run_with(client)
    assert r["status"] == "completed" and r["report"]["source"] == "template"


def test_openai_empty_response_is_llm_error():
    class Empty:
        class responses:
            @staticmethod
            def create(**kw):
                return type("R", (), {"output_text": ""})()

    with pytest.raises(LLMError):
        OpenAILLMClient("k", "m", client=Empty()).complete("s", "u")


def test_openai_client_uses_responses_api_with_configured_model():
    seen = {}

    class Spy:
        class responses:
            @staticmethod
            def create(**kw):
                seen.update(kw)
                return type("R", (), {"output_text": "ok"})()

    assert OpenAILLMClient("k", "my-model", client=Spy()).complete("SYS", "USR") == "ok"
    assert seen == {"model": "my-model", "instructions": "SYS", "input": "USR"}


@pytest.mark.parametrize(
    "raw",
    ["not json at all", json.dumps({"wrong": 1}), json.dumps({"report": "짧음"})],
)
def test_malformed_llm_responses_fall_back(raw):
    r = run_with(FakeLLM(text=raw))
    assert r["report"]["source"] == "template"


def test_hallucinated_numbers_are_rejected():
    good = run_with(MockLLMClient())["report"]["text"]
    tampered = good + "\n\n이 조치를 하면 약 37.5% 절감이 가능합니다."
    r = run_with(FakeLLM(text=json.dumps({"report": tampered})))
    assert r["report"]["source"] == "template"
    assert "37.5" in r["report"]["fallback_reason"]


def test_report_missing_section_is_rejected():
    good = run_with(MockLLMClient())["report"]["text"]
    cut = good.replace(SECTION_TITLES[-1], "기타")
    r = run_with(FakeLLM(text=json.dumps({"report": cut})))
    assert r["report"]["source"] == "template"


def test_parse_llm_report_accepts_code_fence():
    assert parse_llm_report('```json\n{"report": "abc"}\n```') == "abc"


def test_validate_report_text_direct():
    facts = {"x": "12,345 KRW 3.2%"}
    body = "".join(f"## {i}. {t}\n내용 12,345 KRW 와 3.2% 입니다.\n" for i, t in enumerate(SECTION_TITLES, 1))
    validate_report_text(body, facts)
    with pytest.raises(ValueError):
        validate_report_text(body + " 99 ", facts)


# 11 / 설정 ------------------------------------------------------------------
def test_client_factory_modes():
    assert isinstance(create_llm_client(Settings(llm_mode="mock"))[0], MockLLMClient)
    client, note = create_llm_client(Settings(llm_mode="auto"))
    assert isinstance(client, MockLLMClient) and note
    with pytest.raises(ConfigError):
        create_llm_client(Settings(llm_mode="openai"))
    real, note = create_llm_client(Settings(llm_mode="auto", openai_api_key="sk-x", openai_model="m"))
    assert isinstance(real, OpenAILLMClient) and real.model == "m" and note is None


def test_settings_repr_hides_api_key():
    assert "sk-secret" not in repr(Settings(openai_api_key="sk-secret-123456789"))


def test_from_env_reads_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env-123456789")
    monkeypatch.setenv("OPENAI_MODEL", "env-model")
    monkeypatch.setenv("BE1_MAX_ANALYSIS_ROUNDS", "2")
    s = Settings.from_env(tmp_path / "none.env")
    assert s.openai_model == "env-model" and s.max_analysis_rounds == 2 and s.use_openai
    monkeypatch.setenv("LLM_MODE", "bogus")
    with pytest.raises(ConfigError):
        Settings.from_env(tmp_path / "none.env")


def test_redact():
    assert "sk-abcdefghijkl" not in redact("key sk-abcdefghijkl failed", None)
    assert "mysecret" not in redact("x mysecret y", "mysecret")
