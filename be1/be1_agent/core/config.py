"""BE 1 설정.

- 비밀값(API 키, 모델명)은 환경변수/.env 에서만 읽는다. 코드에 하드코딩하지 않는다.
- 실행 횟수 상한 등 Agent 동작 상수는 여기서 한 곳에 관리한다.
  (환경변수 BE1_* 로 덮어쓸 수 있다.)
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

BACKEND_ROOT = Path(__file__).resolve().parents[2]


class ConfigError(Exception):
    """필수 설정이 없거나 잘못된 경우."""


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} 는 정수여야 합니다.") from exc


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} 는 숫자여야 합니다.") from exc


@dataclass(frozen=True)
class Settings:
    # --- LLM (비밀값은 repr 에서 제외) ---
    openai_api_key: str | None = field(default=None, repr=False)
    openai_model: str | None = None
    # auto: 키·모델이 모두 있으면 OpenAI, 아니면 Mock / mock: 항상 Mock / openai: 반드시 OpenAI
    llm_mode: str = "auto"
    llm_timeout_seconds: float = 60.0
    llm_max_retries: int = 2

    # --- 입력 검증 ---
    min_observations: int = 12  # 이보다 적으면 시계열 예측을 진행하지 않는다

    # --- 검증/예측 ---
    validation_points: int = 6  # 시간 순서 rolling-origin 검증에 쓰는 마지막 N개월
    forecast_horizon: int = 6  # 향후 예측 개월 수

    # --- Agent 종료 조건 ---
    max_analysis_rounds: int = 3  # 초기 평가 + 재분석(정제) 라운드 합계 상한
    max_total_evaluations: int = 20  # 전체 후보 평가 횟수 상한

    # --- 데이터 특징 판단 기준 (분석 방법 선택 근거용 임계값) ---
    seasonality_min_obs: int = 24  # 12개월 계절성을 검토하려면 최소 2주기
    outlier_z_threshold: float = 3.5  # 수정 z-score(MAD 기반) 임계값
    trend_flat_threshold_pct: float = 0.5  # 월평균 변화율이 이 값 미만이면 '유지'
    volatility_medium: float = 0.04  # 전월 대비 변화율 표준편차 기준
    volatility_high: float = 0.07
    relative_error_warn: float = 0.10  # MAE/평균비용 이 이 값을 넘으면 경고

    @property
    def use_openai(self) -> bool:
        return bool(self.openai_api_key and self.openai_model)

    @classmethod
    def from_env(cls, dotenv_path: Path | None = None) -> "Settings":
        load_dotenv(dotenv_path or (BACKEND_ROOT / ".env"), override=False)
        mode = (os.getenv("LLM_MODE") or "auto").strip().lower()
        if mode not in {"auto", "mock", "openai"}:
            raise ConfigError("LLM_MODE 는 auto | mock | openai 중 하나여야 합니다.")
        return cls(
            openai_api_key=(os.getenv("OPENAI_API_KEY") or "").strip() or None,
            openai_model=(os.getenv("OPENAI_MODEL") or "").strip() or None,
            llm_mode=mode,
            llm_timeout_seconds=_env_float("BE1_LLM_TIMEOUT_SECONDS", 60.0),
            llm_max_retries=_env_int("BE1_LLM_MAX_RETRIES", 2),
            min_observations=_env_int("BE1_MIN_OBSERVATIONS", 12),
            validation_points=_env_int("BE1_VALIDATION_POINTS", 6),
            forecast_horizon=_env_int("BE1_FORECAST_HORIZON", 6),
            max_analysis_rounds=_env_int("BE1_MAX_ANALYSIS_ROUNDS", 3),
            max_total_evaluations=_env_int("BE1_MAX_TOTAL_EVALUATIONS", 20),
        )
