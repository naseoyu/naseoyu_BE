"""BE1 intake API (BE2 FastAPI 앱에 include 되는 라우터).

POST /v1/intake/preview            파일 업로드 → 추출·누락·추정 미리보기 (분석 시작 안 함)
GET  /v1/intake/{intake_id}         미리보기 다시 조회 (만료 시 410)
POST /v1/intake/{intake_id}/confirm 추정값 적용/제외 선택 확정 → BE2 분석 등록 (202)
이후 상태·SSE·리포트는 BE2 기존 API(/v1/analyses/{id}, /events, /report)를 그대로 사용한다.
"""
from __future__ import annotations

import asyncio
import json
from typing import Callable

from fastapi import APIRouter, File, Form, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .service import IntakeError, UploadedFile, confirm, mark_confirmed, preview, public_view
from .store import IntakeStore, SessionExpired, SessionNotFound

PREFIX = "/v1/intake"
PREVIEW_PATH = f"{PREFIX}/preview"
PREVIEW_BODY_BYTES = 32 * 1024 * 1024  # BE2 BodyLimit 에 등록할 경로별 한도

# submit(name, scenario_inputs, idempotency_key) -> {'id','state','events_url',...}
SubmitFn = Callable[[str, dict, str], dict]


class ConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")  # 금액 등 다른 필드를 보내면 거부 (클라이언트 금액 불신)
    selections: dict[str, bool] = Field(default_factory=dict, max_length=25)
    name: str | None = Field(default=None, max_length=100)


def _error(exc: Exception) -> JSONResponse:
    if isinstance(exc, IntakeError):
        return JSONResponse({"error": str(exc), "code": exc.code, "details": exc.details}, status_code=exc.status)
    if isinstance(exc, SessionExpired):
        return JSONResponse({"error": "미리보기 유효 시간이 지났습니다. 파일을 다시 업로드하세요.", "code": "INTAKE_EXPIRED", "details": []},
                            status_code=410)
    if isinstance(exc, SessionNotFound):
        return JSONResponse({"error": "업로드 미리보기를 찾을 수 없습니다.", "code": "INTAKE_NOT_FOUND", "details": []},
                            status_code=404)
    raise exc


def build_intake_router(submit: SubmitFn, store: IntakeStore | None = None) -> APIRouter:
    store = store or IntakeStore()
    router = APIRouter(prefix=PREFIX, tags=["intake (BE1)"])

    @router.post("/preview", status_code=201)
    async def preview_upload(files: list[UploadFile] = File(...), specs: str | None = Form(None)):
        try:
            specs_raw = json.loads(specs) if specs else {}
            if not isinstance(specs_raw, dict):
                raise ValueError
        except ValueError:
            return JSONResponse({"error": "specs 는 JSON 객체 문자열이어야 합니다.", "code": "INVALID_SPECS", "details": []},
                                status_code=422)
        uploaded = [UploadedFile(f.filename or "unnamed", await f.read()) for f in files]
        try:
            return await asyncio.to_thread(preview, uploaded, specs_raw, store)
        except IntakeError as exc:
            return _error(exc)

    @router.get("/{intake_id}")
    def get_preview(intake_id: str):
        try:
            return public_view(store.get(intake_id))
        except (SessionExpired, SessionNotFound) as exc:
            return _error(exc)

    @router.post("/{intake_id}/confirm", status_code=202)
    async def confirm_selection(intake_id: str, body: dict):
        try:
            req = ConfirmRequest.model_validate(body)
        except ValidationError as exc:
            return JSONResponse({"error": "선택 결과는 {selections: {추정항목ID: true|false}} 형식만 받습니다.",
                                 "code": "INVALID_SELECTION", "details": [e["msg"] for e in exc.errors()]}, status_code=422)

        def run() -> dict:
            with store.lock():
                session, dataset = confirm(intake_id, req.selections, store)
                if session["status"] == "confirmed":
                    return {"intake_id": intake_id, "analysis": session["analysis"], "reused": True}
                name = (req.name or session.get("datacenter_name") or "업로드 비용 분석").strip()[:100]
                run_created = submit(name, dataset, f"intake-{intake_id}")
                mark_confirmed(session, dataset, run_created, store)
                return {"intake_id": intake_id, "analysis": run_created, "reused": False,
                        "estimates_applied": len(dataset["estimates_applied"]),
                        "estimates_excluded": len(dataset["estimates_excluded"])}
        try:
            return await asyncio.to_thread(run)
        except (IntakeError, SessionExpired, SessionNotFound) as exc:
            return _error(exc)

    return router
