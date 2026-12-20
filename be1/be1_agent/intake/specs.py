"""사용자 데이터센터 조건(FE aidcSpecs) → Excel 모델 입력.

- 값이 없거나 해석할 수 없으면 기본값으로 채우지 않고 '미입력/해석 불가'로 남긴다.
- 환율·가동률은 사용자가 주지 않으면 FE 모델 가정값(1,300원/USD, 100%)을 쓰되,
  결과에 '모델 가정값'임을 명시한다(시장 환율이 아님).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from be1_agent.aidc_model import params as P
from be1_agent.aidc_model.engine import ModelInputs

SPEC_LABELS = {
    "commencement_date": "AIDC 사용(가동) 시점",
    "usage_months": "AIDC 사용 기간",
    "gpu_system_index": "GPU System 종류",
    "gpu_count": "GPU System 개수",
    "storage_tier": "Storage 구축 용량",
    "dia_gbps": "인터넷전용회선(DIA) Bandwidth",
}


@dataclass
class ParsedSpecs:
    values: dict[str, Any] = field(default_factory=dict)
    problems: dict[str, str] = field(default_factory=dict)  # 필드 → 사유 (미입력/해석 불가)
    assumptions: list[str] = field(default_factory=list)
    datacenter_name: str | None = None
    fx_from_user: bool = False

    def missing_for(self, required: tuple[str, ...]) -> list[str]:
        return [f"{SPEC_LABELS[k]} {self.problems.get(k, '미입력')}" for k in required if k not in self.values]

    def model_inputs(self, include_dia: bool = True) -> ModelInputs:
        v = self.values
        if "gpu_depreciation_years" in self.problems:
            from be1_agent.aidc_model.engine import ModelInputError
            raise ModelInputError("GPU 감가상각 기간은 3~5년 중 하나여야 합니다.")
        return ModelInputs(
            commencement_date=v["commencement_date"], usage_months=v["usage_months"],
            gpu_system_index=v["gpu_system_index"], gpu_count=v["gpu_count"], storage_tier=v["storage_tier"],
            additional_systems=v.get("additional_systems", ()),
            gpu_depreciation_years=v.get("gpu_depreciation_years", P.GPU_DEP_YEARS),
            dia_gbps=v.get("dia_gbps") if include_dia else None,
            fx_krw_per_usd=v.get("fx_krw_per_usd", P.MODEL_ASSUMPTION_FX),
            utilization=v.get("utilization", P.MODEL_ASSUMPTION_UTILIZATION),
        )

    def public(self) -> dict:
        out = {}
        for k, label in SPEC_LABELS.items():
            val = self.values.get(k)
            out[k] = {"label": label, "value": val.isoformat() if isinstance(val, date) else val,
                      "status": "ok" if k in self.values else ("invalid" if k in self.problems else "missing"),
                      "message": self.problems.get(k)}
        if self.values.get("additional_systems"):
            fleet = ((self.values["gpu_system_index"], self.values["gpu_count"]), *self.values["additional_systems"])
            out["gpu_system_index"]["value"] = " + ".join(P.GPU_SYSTEMS[i-1].name for i, _ in fleet)
            out["gpu_count"]["value"] = " / ".join(str(n) for _, n in fleet)
        out["fx_krw_per_usd"] = {"label": "원/달러 환율", "value": self.values.get("fx_krw_per_usd", P.MODEL_ASSUMPTION_FX),
                                 "status": "ok" if self.fx_from_user else "model_assumption", "message": None}
        out["gpu_depreciation_years"] = {"label": "GPU 관련 감가상각 기간", "value": self.values.get("gpu_depreciation_years", P.GPU_DEP_YEARS), "status": "invalid" if "gpu_depreciation_years" in self.problems else "ok", "message": self.problems.get("gpu_depreciation_years")}
        return out


def _pick(raw: dict, *keys: str) -> Any:
    for k in keys:
        if k in raw and raw[k] not in (None, ""):
            return raw[k]
    return None


def parse_specs(raw: dict | None) -> ParsedSpecs:
    raw = raw or {}
    ps = ParsedSpecs()
    ps.datacenter_name = (str(_pick(raw, "datacenterName", "datacenter_name") or "").strip()[:100]) or None

    v = _pick(raw, "commencementDate", "commencement_date")
    if v is not None:
        m = re.match(r"^\s*(\d{4})-(\d{1,2})(?:-(\d{1,2}))?\s*$", str(v))
        if not m:
            ps.problems["commencement_date"] = "형식 오류(YYYY-MM-DD)"
        else:
            day = int(m.group(3) or 1)
            if day != 1:
                ps.problems["commencement_date"] = "월 1일이 아님(모델은 월 단위 가동 시점만 계산)"
            else:
                try:
                    ps.values["commencement_date"] = date(int(m.group(1)), int(m.group(2)), 1)
                except ValueError:
                    ps.problems["commencement_date"] = "존재하지 않는 날짜"

    v = _pick(raw, "usageMonths", "usage_months", "usageDuration")
    if v is not None:
        text = str(v)
        m = re.search(r"(\d+)\s*개월", text) or (re.fullmatch(r"\s*(\d+)\s*", text))
        months = int(m.group(1)) if m else None
        if months is None:
            y = re.search(r"(\d+)\s*년", text)
            months = int(y.group(1)) * 12 if y else None
        if months is None:
            ps.problems["usage_months"] = "해석 불가"
        else:
            ps.values["usage_months"] = months

    v = _pick(raw, "gpuSystemIndex", "gpu_system_index", "gpuSystemType", "gpu_system")
    if v is not None:
        text = str(v).strip()
        names = {g.name: g.index for g in P.GPU_SYSTEMS}
        idx = names.get(text)
        if idx is None and re.fullmatch(r"\d{1,2}", text):
            idx = int(text)
        if idx is None or not (1 <= idx <= len(P.GPU_SYSTEMS)):
            ps.problems["gpu_system_index"] = "기준 모델 목록에 없음"
        else:
            ps.values["gpu_system_index"] = idx

    v = _pick(raw, "gpuCount", "gpu_count", "gpuSystemCount")
    if v is not None:
        try:
            n = int(str(v).replace(",", "").strip())
            if n <= 0:
                raise ValueError
            ps.values["gpu_count"] = n
        except ValueError:
            ps.problems["gpu_count"] = "1 이상의 정수가 아님"

    rows = raw.get("gpuSystems")
    if rows and isinstance(rows, list) and len(rows) > 1:
        names = {g.name: i for i, g in enumerate(P.GPU_SYSTEMS, 1)}
        try:
            systems = tuple((names[r["gpuSystemType"]], int(str(r["gpuCount"]))) for r in rows)
            if (systems[0] != (ps.values.get("gpu_system_index"), ps.values.get("gpu_count"))
                    or len(set(i for i, _ in systems)) != len(systems) or any(n < 1 for _, n in systems)):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            ps.values.pop("gpu_system_index", None)
            ps.problems["gpu_system_index"] = "GPU System 목록 또는 수량 오류"
        else:
            ps.values["additional_systems"] = systems[1:]

    v = _pick(raw, "storageTier", "storage_tier", "storageCapacity")
    if v is not None:
        text = str(v)
        tier = int(text) if text.strip() in ("1", "2", "3") else \
            1 if "최소형" in text else 2 if "표준형" in text else 3 if "대규모" in text else None
        if tier is None:
            ps.problems["storage_tier"] = "해석 불가"
        else:
            ps.values["storage_tier"] = tier

    v = _pick(raw, "diaGbps", "dia_gbps", "diaBandwidth")
    if v is not None:
        text = str(v).replace(",", "")
        m = re.search(r"(\d+(?:\.\d+)?)\s*(t|g|m)?\s*(?:bps|b)?", text, re.I)
        if not m:
            ps.problems["dia_gbps"] = "해석 불가"
        else:
            scale = {"t": 1000, "g": 1, "m": 0.001, None: 1}[(m.group(2) or "").lower() or None]
            gbps = float(m.group(1)) * scale
            if gbps <= 0:
                ps.problems["dia_gbps"] = "0 이하"
            else:
                ps.values["dia_gbps"] = gbps

    v = _pick(raw, "fxKrwPerUsd", "fx_krw_per_usd", "exchangeRate")
    if v is not None:
        try:
            fx = float(str(v).replace(",", ""))
            if fx <= 0:
                raise ValueError
            ps.values["fx_krw_per_usd"], ps.fx_from_user = fx, True
        except ValueError:
            ps.problems["fx_krw_per_usd"] = "해석 불가"
    if not ps.fx_from_user:
        ps.assumptions.append(f"원/달러 환율은 기준 모델 가정값 {P.MODEL_ASSUMPTION_FX:,.0f}원(●Input_Output!C6)을 사용했습니다. 현재 시장 환율이 아닙니다.")
    v = _pick(raw, "utilization", "utilizationRate")
    if v is not None:
        try:
            u = float(str(v).rstrip("%"))
            u = u / 100 if u > 1 else u
            if not (0 < u <= 1):
                raise ValueError
            ps.values["utilization"] = u
        except ValueError:
            ps.problems["utilization"] = "해석 불가"
    else:
        ps.assumptions.append("데이터센터 가동률은 기준 모델 가정값 100%(●Input_Output!C7)를 사용했습니다.")
    v = _pick(raw, "gpuDepreciationYears", "gpu_depreciation_years")
    if v is not None:
        if str(v) not in ("3", "4", "5"):
            ps.problems["gpu_depreciation_years"] = "3~5년 중 하나여야 합니다."
        else:
            ps.values["gpu_depreciation_years"] = int(v)
    ps.assumptions.append(f"GPU·스토리지·AI NW 감가상각 {ps.values.get('gpu_depreciation_years', P.GPU_DEP_YEARS)}년 정액법(잔존가치 0원). 보험료·세금과공과는 연 인상률 0%.")
    return ps
