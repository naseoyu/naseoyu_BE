"""업로드 미리보기(추출·누락·추정) 와 사용자 선택 확정(→ Agent 입력 데이터) 서비스.

흐름
  preview(files, specs)  → 세션 저장, 화면용 JSON 반환 (Agent 분석은 시작하지 않음)
  confirm(id, selections) → 서버에 저장된 추정값과 대조·검증 → 확정 데이터셋(be1.confirmed_costs.v1)
클라이언트가 보낸 금액은 받지 않는다(선택 여부 true/false 만 받음).
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass

from be1_agent.aidc_model import compute, ModelInputError

from .assess import ACTUAL_STATUSES, MISSING_STATUSES, GridError, build_grid
from .catalog import BY_NUMBER, ITEMS
from .estimate import build_estimates, selectable
from .extract import ExtractionError, extract_file
from .specs import parse_specs
from .store import IntakeStore

CONFIRMED_SCHEMA = "be1.confirmed_costs.v1"
MAX_FILES = int(os.getenv("BE1_INTAKE_MAX_FILES", "10"))
MAX_FILE_BYTES = int(os.getenv("BE1_INTAKE_MAX_FILE_BYTES", str(10 * 1024 * 1024)))
MAX_TOTAL_BYTES = int(os.getenv("BE1_INTAKE_MAX_TOTAL_BYTES", str(30 * 1024 * 1024)))
STATUS_LABELS = {
    "actual": "실제 값", "reported_zero": "명시적 0원", "blank_value": "값 비어 있음",
    "column_missing": "항목 열 없음", "not_found_in_document": "문서에서 찾지 못함",
    "not_applicable": "해당 없음", "invalid_value": "값 해석 불가", "conflict": "파일 간 값 충돌",
}


class IntakeError(Exception):
    def __init__(self, code: str, message: str, status: int = 422, details: list[str] | None = None):
        super().__init__(message)
        self.code, self.status, self.details = code, status, details or []


@dataclass
class UploadedFile:
    name: str
    data: bytes


def _offer_conditional() -> bool:
    return (os.getenv("BE1_OFFER_CONDITIONAL_ESTIMATES") or "false").strip().lower() in ("1", "true", "yes")


def preview(files: list[UploadedFile], specs_raw: dict | None, store: IntakeStore) -> dict:
    if not files:
        raise IntakeError("NO_FILES", "업로드할 CSV, DOCX, PDF 파일을 1개 이상 선택하세요.")
    if len(files) > MAX_FILES:
        raise IntakeError("TOO_MANY_FILES", f"한 번에 최대 {MAX_FILES}개 파일까지 업로드할 수 있습니다.")
    total = sum(len(f.data) for f in files)
    big = [f.name for f in files if len(f.data) > MAX_FILE_BYTES]
    if big or total > MAX_TOTAL_BYTES:
        raise IntakeError("FILE_TOO_LARGE", f"파일당 {MAX_FILE_BYTES // 1048576}MiB, 전체 {MAX_TOTAL_BYTES // 1048576}MiB 이하로 업로드하세요.",
                          413, big)
    extractions, errors = [], []
    for f in files:
        name = os.path.basename(f.name.replace("\\", "/"))[:255] or "unnamed"
        try:
            extractions.append(extract_file(f.data, name))
        except ExtractionError as exc:
            errors.append((exc.code, exc.status, str(exc)))
    if errors:
        status = 415 if all(e[1] == 415 for e in errors) else 422
        raise IntakeError(errors[0][0], "읽을 수 없는 파일이 있어 미리보기를 만들지 않았습니다. 파일을 확인한 뒤 다시 업로드하세요.",
                          status, [e[2] for e in errors])
    specs = parse_specs(specs_raw)
    if "gpu_depreciation_years" in specs.problems:
        raise IntakeError("INVALID_DEPRECIATION", specs.problems["gpu_depreciation_years"])
    depreciation = None
    try:
        if all(k in specs.values for k in ("commencement_date", "usage_months", "gpu_system_index", "gpu_count", "storage_tier")):
            depreciation = compute(specs.model_inputs(include_dia=False)).intermediate["gpu_depreciation"]
    except ModelInputError:
        pass
    try:
        grid = build_grid(extractions, specs.values.get("fx_krw_per_usd") if specs.fx_from_user else None)
    except GridError as exc:
        raise IntakeError(exc.code, str(exc)) from None
    estimates, est_summary = build_estimates(grid, specs, offer_conditional=_offer_conditional())

    items_view, counts = [], {}
    actual_nonzero = 0
    for item in ITEMS:
        row = grid.cells[item.number]
        cells = []
        for p in grid.periods:
            c = row[p.key]
            counts[c.status] = counts.get(c.status, 0) + 1
            actual_nonzero += c.status == "actual"
            cells.append({"period": p.key, "status": c.status, "status_label": STATUS_LABELS.get(c.status, c.status),
                          "value": c.value_krw, "raw": c.raw, "source": c.source, "note": c.note})
        items_view.append({"item_number": item.number, "field": item.field, "label": item.label,
                           "standard_name": item.name, "category": item.category,
                           "present_in_files": any(f.present_items.get(item.number) for f in extractions),
                           "cells": cells})
    blocking = []
    if not grid.periods:
        blocking.append("업로드한 파일에서 기간(월/연차/연도)과 연결된 비용 값을 찾지 못했습니다.")
    if actual_nonzero == 0:
        blocking.append("업로드한 파일에서 확인된 실제 비용 금액이 없습니다. 추정값만으로는 분석하지 않습니다.")
    warnings = [w for f in extractions for w in (f"{f.file_name}: {x}" for x in f.warnings)] + grid.warnings
    if grid.unspecified:
        warnings.append("기간 정보가 없는 금액은 분석에 사용하지 않습니다: "
                        + ", ".join(BY_NUMBER[i].label for i in grid.unspecified))

    session = store.create({
        "files": [{"name": f.file_name, "kind": f.kind, "size_bytes": len(src.data),
                   "sha256": hashlib.sha256(src.data).hexdigest(), "tables_found": f.tables_found,
                   "items_found": sorted(f.present_items), "periods_found": [p.key for p in f.periods],
                   "warnings": f.warnings}
                  for f, src in zip(extractions, files)],
        "period_granularity": grid.granularity,
        "periods": [p.key for p in grid.periods],
        "datacenter_name": specs.datacenter_name,
        "specs": specs.public(),
        "gpu_depreciation": depreciation,
        "assumptions": specs.assumptions,
        "items": items_view,
        "missing_summary": {STATUS_LABELS.get(k, k): v for k, v in sorted(counts.items())},
        "estimates": estimates,
        "estimate_summary": est_summary,
        "analysis_readiness": {"actual_value_count": actual_nonzero, "blocking_reasons": blocking,
                               "can_analyze": not blocking},
        "warnings": warnings,
        "selection_rule": ("추정값은 자동으로 적용되지 않습니다. 추정 가능한 항목마다 '적용' 또는 '제외'를 선택해야 분석을 시작할 수 있으며, "
                           "체크하지 않은 추정값은 분석과 합계에서 제외됩니다."),
    })
    return public_view(session)


def public_view(session: dict) -> dict:
    return {k: v for k, v in session.items() if k not in ("confirmed_dataset",)}


# -------------------------------------------------------------- confirm ----
def selection_hash(selections: dict[str, bool]) -> str:
    return hashlib.sha256(json.dumps(selections, sort_keys=True).encode()).hexdigest()


def validate_selections(session: dict, selections: dict[str, bool]) -> None:
    offered = {e["estimate_id"]: e for e in session["estimates"]}
    unknown = sorted(set(selections) - set(offered))
    if unknown:
        raise IntakeError("UNKNOWN_ESTIMATE", "서버가 제안하지 않은 추정 항목이 포함되어 있습니다.", 422, unknown)
    not_selectable = sorted(k for k, v in selections.items() if v and not selectable(offered[k]))
    if not_selectable:
        raise IntakeError("ESTIMATE_NOT_SELECTABLE", "추정값이 없는 항목(추정 불가·해당 없음·정책 제외)은 적용할 수 없습니다.",
                          422, not_selectable)
    undecided = sorted(k for k, e in offered.items() if selectable(e) and k not in selections)
    if undecided:
        raise IntakeError("SELECTION_INCOMPLETE", "모든 추정 가능 항목에 대해 적용 또는 제외를 선택한 뒤 분석을 시작하세요.",
                          422, [offered[k]["label"] for k in undecided])


def build_confirmed_dataset(session: dict, selections: dict[str, bool]) -> dict:
    estimates = {e["item_number"]: e for e in session["estimates"]}
    items, applied, excluded, unavailable = [], [], [], []
    for row in session["items"]:
        n = row["item_number"]
        est = estimates.get(n)
        approved = bool(est and selectable(est) and selections.get(est["estimate_id"]))
        est_values = {mp["period"]: mp["estimated_value"] for mp in (est["missing_periods"] if est else [])}
        cells = []
        for c in row["cells"]:
            out = {"period": c["period"], "value": None, "origin": None, "status": c["status"], "source": c["source"]}
            if c["status"] in ACTUAL_STATUSES:
                out.update(value=c["value"], origin="actual")  # 실제 값이 있으면 추정값을 쓰지 않는다
            elif c["status"] in MISSING_STATUSES:
                ev = est_values.get(c["period"])
                if approved and ev is not None:
                    out.update(value=float(ev), origin="approved_estimate", source=f"{est['source']['file']} · {est['source']['reference']}")
                elif est and selectable(est) and ev is not None:
                    out.update(origin="excluded_estimate")
                else:
                    out.update(origin="missing_unavailable")
            elif c["status"] == "not_applicable":
                out.update(origin="not_applicable")
            else:
                out.update(origin="missing_unavailable")
            cells.append(out)
        items.append({"item_number": n, "field": row["field"], "label": row["label"], "standard_name": row["standard_name"],
                      "category": row["category"], "cells": cells})
        if est:
            brief = {"item_number": n, "label": est["label"], "periods": [mp["period"] for mp in est["missing_periods"]
                                                                          if mp["estimated_value"] is not None],
                     "estimated_total": est["estimated_total"], "source": est["source"], "basis": est["basis"],
                     "assumptions": est["assumptions"]}
            if approved:
                applied.append(brief)
            elif selectable(est):
                excluded.append(brief)
            else:
                unavailable.append({"item_number": n, "label": est["label"], "status": est["calculation_status"],
                                    "reason": est["reason"]})
    return {
        "input_schema": CONFIRMED_SCHEMA,
        "intake_id": session["intake_id"],
        "datacenter_name": session.get("datacenter_name"),
        **({"simulation": True} if session.get("simulation") else {}),
        "currency": "KRW",
        "period_granularity": session["period_granularity"],
        "periods": session["periods"],
        "files": [{k: f[k] for k in ("name", "kind", "size_bytes", "sha256")} for f in session["files"]],
        "specs": session["specs"],
        "gpu_depreciation": session.get("gpu_depreciation"),
        "assumptions": session["assumptions"],
        "items": items,
        "estimates_applied": applied,
        "estimates_excluded": excluded,
        "missing_without_estimate": unavailable,
        # BE2 대시보드 이력 계약(missingCostChoices)과 같은 의미의 요약
        "missingCostChoices": {str(e["item_number"]): ("recommended" if selectable(e) and selections.get(e["estimate_id"]) else "blank")
                               for e in session["estimates"]},
        "selection_hash": selection_hash(selections),
    }


def confirm(intake_id: str, selections: dict[str, bool], store: IntakeStore) -> tuple[dict, dict]:
    """(세션, 확정 데이터셋). 이미 같은 선택으로 확정된 세션이면 그대로 돌려준다(중복 분석 방지)."""
    session = store.get(intake_id)
    if session["status"] == "confirmed":
        if session["selection_hash"] != selection_hash(selections):
            raise IntakeError("ALREADY_CONFIRMED", "이미 다른 선택으로 분석을 시작했습니다. 새로 업로드해 다시 선택하세요.", 409)
        return session, session["confirmed_dataset"]
    if not session["analysis_readiness"]["can_analyze"]:
        raise IntakeError("ANALYSIS_BLOCKED", "분석에 필요한 최소 정보가 없습니다.", 422,
                          session["analysis_readiness"]["blocking_reasons"])
    validate_selections(session, selections)
    dataset = build_confirmed_dataset(session, selections)
    if session.get("simulation") and not any(c["origin"] == "approved_estimate" and c["value"] > 0 for row in dataset["items"] for c in row["cells"]):
        raise IntakeError("NO_SIMULATION_COST", "분석할 가상 비용 추정값을 하나 이상 적용하세요.")
    return session, dataset


def mark_confirmed(session: dict, dataset: dict, run: dict, store: IntakeStore) -> None:
    session.update(status="confirmed", selection_hash=dataset["selection_hash"], confirmed_dataset=dataset, analysis=run)
    store.save(session)
