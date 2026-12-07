"""가상 데이터센터 비용 데이터 생성기 (실제 데이터가 아님).

- 모든 수치는 난수(seed 고정)로 만든 가상 값이다. 재현 가능.
- 항목별 서로 다른 패턴: 완만한 증가, 계절성, 단계적 급증(GPU 증설), 일시적 급증(유지보수).
- 특정 모델/파라미터가 선택되도록 값을 조정하지 않는다. 시나리오는 노이즈 크기만 다르다.

사용:  python -m be1_agent.analysis.mock_data   (sample_data/*.json 재생성)
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

SCENARIOS = {
    # noise: 항목별 무작위 변동 크기, spikes: 일시적 급증 횟수
    # trend: 증가 추세 배율(0 이면 추세 없음), gpu_step: GPU 증설에 의한 단계적 증가 여부
    "steady": {"noise": 0.015, "spikes": 0, "trend": 1.0, "gpu_step": True},
    "volatile": {"noise": 0.07, "spikes": 3, "trend": 1.0, "gpu_step": True},
    "flat": {"noise": 0.04, "spikes": 0, "trend": 0.0, "gpu_step": False},
}


def generate_mock_data(
    scenario: str = "steady", n_months: int = 30, seed: int = 42, start: str = "2024-01"
) -> dict:
    if scenario not in SCENARIOS:
        raise ValueError(f"scenario 는 {list(SCENARIOS)} 중 하나여야 합니다.")
    cfg = SCENARIOS[scenario]
    rng = np.random.default_rng(seed)
    y0, m0 = (int(p) for p in start.split("-"))
    months = [f"{y0 + (m0 - 1 + i) // 12:04d}-{(m0 - 1 + i) % 12 + 1:02d}" for i in range(n_months)]
    t = np.arange(n_months)
    cal_month = np.array([(m0 - 1 + i) % 12 for i in range(n_months)])
    season = np.sin(2 * np.pi * (cal_month - 4) / 12)  # 여름(7~8월)에 최대

    def noise(scale: float = 1.0) -> np.ndarray:
        return 1 + rng.normal(0, cfg["noise"] * scale, n_months)

    series = {
        "electricity_cost": 12_000_000 * (1 + 0.008 * cfg["trend"] * t) * (1 + 0.10 * season) * noise(),
        "gpu_depreciation": 8_000_000 * np.where((t >= 14) & cfg["gpu_step"], 1.25, 1.0) * noise(0.1),  # 14개월차 GPU 증설
        "network_cost": 1_500_000 * (1 + 0.002 * cfg["trend"] * t) * noise(0.5),
        "cooling_water_cost": 2_200_000 * (1 + 0.25 * season) * noise(),
        "facility_operations_cost": 3_000_000 * (1 + 0.004 * cfg["trend"] * t) * noise(0.7),
        "maintenance_cost": 1_200_000 * noise(1.2),
    }
    series["maintenance_cost"][19] *= 1.8  # 일시적 급증 (장비 교체 가정)
    if cfg["spikes"]:
        spike_idx = rng.choice(np.arange(3, n_months - 1), size=cfg["spikes"], replace=False)
        for i in spike_idx:
            series["electricity_cost"][i] *= 1.35

    records = [
        {"month": months[i], **{k: int(round(float(v[i]))) for k, v in series.items()}}
        for i in range(n_months)
    ]
    return {
        "datacenter_id": f"MOCK-{scenario.upper()}",
        "currency": "KRW",
        "amount_unit": "unit",
        "frequency": "monthly",
        "description": f"[가상 데이터] 테스트용 합성 비용 데이터 (scenario={scenario}, seed={seed}). 실제 데이터가 아님.",
        "records": records,
    }


if __name__ == "__main__":
    out_dir = Path(__file__).resolve().parents[2] / "sample_data"
    out_dir.mkdir(exist_ok=True)
    files = (("steady", "sample_cost.json"), ("volatile", "sample_cost_volatile.json"), ("flat", "sample_cost_flat.json"))
    for name, fname in files:
        (out_dir / fname).write_text(
            json.dumps(generate_mock_data(name), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print("written", out_dir / fname)
