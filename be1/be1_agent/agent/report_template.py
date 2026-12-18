"""facts(dict) -> 한국어 리포트 (LLM 없이 결정론적으로 생성).

용도: (1) Mock LLM 응답, (2) OpenAI 실패/검증 실패 시 안전한 대체 리포트.
모든 숫자는 facts 에 이미 포맷되어 들어 있는 문자열을 그대로 사용한다.
"""
from __future__ import annotations

from typing import Any

SECTION_TITLES = (
    "비용 현황 요약",
    "비용이 가장 큰 항목",
    "비용 증가 및 감소 추세",
    "사용한 분석 알고리즘",
    "선택한 파라미터와 선택 이유",
    "모델 평가 결과",
    "향후 비용 예측",
    "비용 절감 가능 영역과 개선 제안",
    "분석의 한계",
    "추가로 필요한 데이터",
)


def _bullets(items: list[str]) -> str:
    return "\n".join(f"- {x}" for x in items) if items else "- 해당 사항 없음"


def render_template_report(f: dict[str, Any]) -> str:
    comps = f["components"]
    trend, vol = f["trend"], f["volatility"]
    top = f["top_component"]

    s1 = (
        f"{f['datacenter_id']} 데이터센터의 {f['period']} ({f['n_observations']}개월) 월별 비용을 분석했습니다. "
        f"금액 단위는 {f['currency_note']} 입니다. 가장 최근 월의 총비용은 {f['latest_total']}, "
        f"분석 기간 월평균 총비용은 {f['mean_total']} 입니다."
    )
    s2 = (
        f"비용이 가장 큰 항목은 **{top['name']}** 으로, 월평균 {top['mean']} 이며 총비용의 {top['share']} 를 차지합니다.\n"
        + _bullets([f"{c['name']}: 월평균 {c['mean']} (비중 {c['share']})" for c in comps])
    )
    s3 = (
        f"총비용은 전반적으로 **{trend['direction_ko']}** 추세입니다 (월평균 변화율 {trend['monthly_pct']}, "
        f"기간 초·말 비교 {trend['first_last_pct']}). 월별 변동성은 '{vol['level_ko']}' 수준입니다.\n"
        + _bullets([f"{c['name']}: {c['trend']} (초·말 비교 {c['change']})" for c in comps])
        + (
            f"\n\n평소 패턴에서 크게 벗어난 달(이상치 후보): {', '.join(f['outliers'])}"
            if f["outliers"]
            else "\n\n평소 패턴에서 크게 벗어난 달(이상치 후보)은 총비용 기준으로 발견되지 않았습니다."
        )
    )
    s4 = (
        f"{f['n_candidates']}개 후보를 같은 검증 구간에서 비교했습니다. 비교한 알고리즘: {', '.join(f['algorithms_compared'])}. "
        f"최종 사용 알고리즘은 **{f['algorithm']}** 입니다. 계절성: {f['seasonality']}"
    )
    s5 = f"선택한 파라미터: **{f['selected_params']}**\n\n선택 이유: {f['selection_reason']}"
    s6 = (
        "각 후보는 최근 시점들을 '그 이전 데이터만 사용해' 한 달씩 예측해 보고, 실제 값과의 차이(MAE: 평균 절대 오차, "
        "RMSE: 큰 오차에 더 민감한 오차)를 계산한 결과입니다. 값이 작을수록 과거 검증 구간에서 잘 맞았다는 뜻이며, "
        "미래 정확도를 보장하지는 않습니다.\n"
        + _bullets([f"{c['label']}: MAE {c['mae']}, RMSE {c['rmse']}" for c in f["candidates"] if c["status"] == "ok"])
        + "\n\n"
        + f["baseline_comparison"]
    )
    s7 = (
        f"선택된 모델로 향후 {f['horizon']}개월의 총비용을 예측한 결과입니다 (예측 기간 외에는 계산하지 않았습니다).\n"
        + _bullets([f"{p['month']}: {p['value']}" for p in f["forecast"]])
        + "\n\n이 값은 점 예측이며 신뢰구간이나 절감 효과를 의미하지 않습니다."
    )
    s8 = (
        "구체적인 절감 금액을 산출할 근거 데이터(단가, 사용량, 계약 조건 등)가 없으므로 정량적인 절감액은 제시하지 않고, "
        "데이터에서 확인된 사실에 기반한 개선 방향만 제안합니다.\n"
        + _bullets([f"**{s['area']}**: {s['suggestion']} (근거: {s['basis']})" for s in f["suggestions"]])
    )
    s9 = _bullets(f["limitations"] + f["warnings"])
    s10 = _bullets(f["additional_data"])

    bodies = (s1, s2, s3, s4, s5, s6, s7, s8, s9, s10)
    return "\n\n".join(f"## {i}. {t}\n{b}" for i, (t, b) in enumerate(zip(SECTION_TITLES, bodies), 1))
