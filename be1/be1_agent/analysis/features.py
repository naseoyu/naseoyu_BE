"""Agent 가 분석 전략을 정하기 전에 확인하는 데이터 특징 (순수 Python/NumPy 계산).

LLM 은 숫자를 계산하지 않는다. 모든 수치는 여기서 계산된다.
이 함수는 누락/간격 검증을 통과한 데이터에 대해서만 호출된다.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from be1_agent.core.config import Settings
from be1_agent.schemas.analysis import (
    ComponentFeature,
    CostInput,
    DataFeatures,
    TrendDirection,
    VolatilityLevel,
)


def build_frame(ci: CostInput) -> pd.DataFrame:
    """index=월(YYYY-MM), columns=비용 항목. 누락은 NaN 으로 보존."""
    comps = ci.components
    rows = [[r.costs.get(c) for c in comps] for r in ci.records]
    return pd.DataFrame(rows, columns=comps, index=[r.month for r in ci.records], dtype=float)


def _trend(values: np.ndarray, flat_thr: float) -> tuple[TrendDirection, float, np.ndarray]:
    x = np.arange(len(values), dtype=float)
    slope, intercept = np.polyfit(x, values, 1)
    mean = float(values.mean())
    monthly_pct = float(slope / mean * 100) if mean > 0 else 0.0
    if monthly_pct > flat_thr:
        direction: TrendDirection = "increasing"
    elif monthly_pct < -flat_thr:
        direction = "decreasing"
    else:
        direction = "flat"
    return direction, monthly_pct, values - (slope * x + intercept)


def _first_last_change(values: np.ndarray) -> float | None:
    # 24개월 이상이면 계절 영향을 상쇄하도록 첫 12개월 vs 마지막 12개월, 아니면 첫 3개월 vs 마지막 3개월
    k = 12 if len(values) >= 24 else (min(3, len(values) // 2) or 1)
    first, last = float(values[:k].mean()), float(values[-k:].mean())
    return (last - first) / first * 100 if first > 0 else None


def _volatility(values: np.ndarray, settings: Settings) -> tuple[float, VolatilityLevel]:
    """변동성 = 전월 대비 변화율의 표준편차 (추세·계절 완만 변화보다 불규칙한 변동에 민감)."""
    prev = values[:-1]
    if len(values) < 3 or (prev <= 0).any():
        return 0.0, "low"
    vol = float(np.std(np.diff(values) / prev, ddof=1))
    if vol >= settings.volatility_high:
        return vol, "high"
    if vol >= settings.volatility_medium:
        return vol, "medium"
    return vol, "low"


def _outlier_indices(resid: np.ndarray, z_thr: float) -> list[int]:
    """추세 제거 잔차의 수정 z-score(MAD 기반)로 이상치 '후보'를 찾는다."""
    med = np.median(resid)
    mad = np.median(np.abs(resid - med))
    if mad == 0:
        return []
    z = 0.6745 * (resid - med) / mad
    return [int(i) for i in np.where(np.abs(z) > z_thr)[0]]


def _lag_autocorr(resid: np.ndarray, lag: int) -> float | None:
    if len(resid) <= lag + 2:
        return None
    a, b = resid[:-lag], resid[lag:]
    if a.std() == 0 or b.std() == 0:
        return None
    return float(np.corrcoef(a, b)[0, 1])


def compute_features(ci: CostInput, settings: Settings) -> DataFeatures:
    df = build_frame(ci)
    months = list(df.index)
    has_missing = bool(df.isna().any().any())
    total = df.sum(axis=1, skipna=False).to_numpy(dtype=float)

    direction, monthly_pct, resid = _trend(total, settings.trend_flat_threshold_pct)
    vol, vol_level = _volatility(total, settings)
    outliers = [months[i] for i in _outlier_indices(resid, settings.outlier_z_threshold)]
    reviewable = len(total) >= settings.seasonality_min_obs

    total_mean = float(total.mean())
    comps: list[ComponentFeature] = []
    for name in df.columns:
        v = df[name].to_numpy(dtype=float)
        c_dir, c_pct, c_resid = _trend(v, settings.trend_flat_threshold_pct)
        c_vol, c_level = _volatility(v, settings)
        comps.append(
            ComponentFeature(
                name=name,
                mean=float(v.mean()),
                share_of_total_pct=float(v.mean() / total_mean * 100) if total_mean > 0 else 0.0,
                trend_direction=c_dir,
                monthly_trend_pct=c_pct,
                first_last_change_pct=_first_last_change(v),
                volatility=c_vol,
                volatility_level=c_level,
                outlier_months=[months[i] for i in _outlier_indices(c_resid, settings.outlier_z_threshold)],
            )
        )
    top = max(comps, key=lambda c: c.mean).name

    return DataFeatures(
        period_start=months[0],
        period_end=months[-1],
        n_observations=len(months),
        has_missing=has_missing,
        total_mean=total_mean,
        total_latest=float(total[-1]),
        trend_direction=direction,
        monthly_trend_pct=monthly_pct,
        first_last_change_pct=_first_last_change(total),
        volatility=vol,
        volatility_level=vol_level,
        outlier_months=outliers,
        seasonality_reviewable=reviewable,
        seasonal_lag12_autocorr=_lag_autocorr(resid, 12) if reviewable else None,
        top_component=top,
        components=comps,
    )


def series_payload(ci: CostInput, name: str | None = None, currency: str | None = None) -> dict:
    """분석 도구(Data 담당 함수)에 넘기는 단일 시계열 dict. name=None 이면 총비용."""
    df = build_frame(ci)
    series = df.sum(axis=1, skipna=False) if name is None else df[name]
    return {
        "name": name or "total",
        "currency": currency or ci.currency,
        "months": list(df.index),
        "values": [float(x) for x in series.to_numpy()],
    }
