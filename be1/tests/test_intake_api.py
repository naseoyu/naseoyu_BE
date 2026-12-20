"""BE2 앱에 연결한 상태의 HTTP 통합 테스트: 업로드 → 누락 추정 → 선택 확정 → 분석(SSE) → 리포트.

BE2 패키지(be2_backend)가 설치된 환경에서만 실행한다. OpenAI 는 호출하지 않는다(LLM_MODE=mock).
"""
import json
import time

import pytest

be2_api = pytest.importorskip("be2_backend.api")
from be2_backend.config import Settings as BE2Settings  # noqa: E402
from be2_backend.db import Database  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from tests.intake_helpers import FULL_SPECS, wide_csv  # noqa: E402


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_MODE", "mock")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("BE1_INTAKE_DIR", str(tmp_path / "intake"))
    db = Database("sqlite:///" + str(tmp_path / "be2.db"))
    db.migrate()
    settings = BE2Settings(database_url=db.url, inline_worker=True, poll_seconds=0.02, lease_seconds=5,
                           agent_factory="be1_agent.integrations.be2_adapter:TeamAgent",
                           agent_revision="be1-confirmed-v1", _env_file=None)
    with TestClient(be2_api.create_app(settings, db)) as c:
        yield c


def upload(client, files, specs=FULL_SPECS):
    return client.post("/v1/intake/preview", files=[("files", (n, d)) for n, d in files],
                       data={"specs": json.dumps(specs, ensure_ascii=False)})


def wait_done(client, run_id, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        r = client.get(f"/v1/analyses/{run_id}").json()
        if r["state"] in ("completed", "failed", "cancelled"):
            return r
        time.sleep(0.1)
    raise AssertionError("analysis did not finish")


def test_full_flow_upload_select_analyze_report(client):
    r = upload(client, [("costs.csv", wide_csv())])
    assert r.status_code == 201, r.text
    preview = r.json()
    assert client.get("/v1/analyses").json() == []  # 업로드만으로 분석을 시작하지 않는다
    ids = [e["estimate_id"] for e in preview["estimates"] if e["calculation_status"] == "estimated"]
    assert ids

    # 사용자 선택 전(일부만 선택) 분석 요청 → 거부
    r = client.post(f"/v1/intake/{preview['intake_id']}/confirm", json={"selections": {ids[0]: True}})
    assert r.status_code == 422 and r.json()["code"] == "SELECTION_INCOMPLETE"
    # 클라이언트 금액 주입 → 거부
    r = client.post(f"/v1/intake/{preview['intake_id']}/confirm",
                    json={"selections": {i: True for i in ids}, "amounts": {ids[0]: 1}})
    assert r.status_code == 422 and r.json()["code"] == "INVALID_SELECTION"
    assert client.get("/v1/analyses").json() == []

    selections = {i: i == "cooling_industrial_water" for i in ids}
    r = client.post(f"/v1/intake/{preview['intake_id']}/confirm", json={"selections": selections})
    assert r.status_code == 202, r.text
    run = r.json()["analysis"]
    done = wait_done(client, run["id"])
    assert done["state"] == "completed", done
    result = done["result"]
    assert result["provider"] == "be1-agent"
    applied = [e["label"] for e in result["metadata"]["estimates_applied"]]
    assert applied == ["공업용수(냉각)"]

    report = client.get(f"/v1/analyses/{run['id']}/report").json()
    assert len(report["blocks"]) == 7
    assert "미상각 장부가액" in report["blocks"][-1]["text"]
    with client.stream("GET", run["events_url"]) as s:
        body = "".join(s.iter_text())
    assert "event: progress" in body and "event: report_block" in body and "event: completed" in body

    # 같은 선택 재전송 → 같은 분석 (중복 분석 방지), 다른 선택 → 409
    again = client.post(f"/v1/intake/{preview['intake_id']}/confirm", json={"selections": selections})
    assert again.status_code == 202 and again.json()["analysis"]["id"] == run["id"] and again.json()["reused"]
    other = client.post(f"/v1/intake/{preview['intake_id']}/confirm", json={"selections": {i: True for i in ids}})
    assert other.status_code == 409
    assert len(client.get("/v1/analyses").json()) == 1


def test_upload_errors(client):
    r = upload(client, [("costs.xlsx", b"PK\x03\x04")])
    assert r.status_code == 415 and r.json()["code"] == "UNSUPPORTED_TYPE"
    r = upload(client, [("fake.pdf", b"hello")])
    assert r.status_code == 422 and r.json()["details"]
    r = client.post("/v1/intake/preview", files=[("files", ("c.csv", wide_csv()))], data={"specs": "not json"})
    assert r.status_code == 422 and r.json()["code"] == "INVALID_SPECS"
    assert client.get("/v1/intake/" + "0" * 32).status_code == 404


def test_preview_path_accepts_bodies_over_default_2mib(client):
    assert be2_api.PATH_BODY_LIMITS["/v1/intake/preview"] > 2 * 1024 * 1024
    pad = b"#" + b"x" * (3 * 1024 * 1024) + b"\n"  # 3MiB (CSV 주석 줄로 해석되지 않으면 경고만)
    r = upload(client, [("costs.csv", wide_csv()), ("pad.csv", pad)])
    assert r.status_code != 413
