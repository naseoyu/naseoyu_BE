"""25개 비용 항목 카탈로그 (공통 데이터 스키마의 항목 축).

- 번호·명칭은 BE2 cost_items.ITEM_NAMES / FE forecast25 / Excel ●PL 12~36행과 같다.
- category: 'core' = 기본 분석 대상(팀 회의 결정), 'conditional' = 입력이 있을 때만 반영.
- 상위 분류만 적힌 경우('수선유지비', '감가상각비')는 세부 항목으로 간주하지 않는다(BE2 inspection 규칙과 동일).
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from be1_agent.aidc_model.engine import ITEM_NAMES


@dataclass(frozen=True)
class CostItem:
    number: int
    name: str  # 표준 명칭 (예: 감가상각비_GPU_System)
    field: str  # 영문 키 (API/CSV 헤더 허용)
    label: str  # 화면 표시명
    category: str  # core | conditional
    aliases: tuple[str, ...]
    requires: tuple[str, ...]  # Excel 모델로 추정할 때 필요한 사용자 조건


_BASE_SPECS = ("commencement_date", "usage_months", "gpu_system_index", "gpu_count", "storage_tier")
_DEF = [
    (1, "electricity_cost", "전력료", "core", ("전기요금", "전력요금", "전기료", "electricity cost", "electricity")),
    (2, "dedicated_internet", "인터넷 전용 회선 서비스", "core", ("인터넷 전용 회선 서비스", "인터넷전용회선", "전용회선", "dia", "dedicated internet access")),
    (3, "generator_fuel", "발전기 연료비", "core", ("발전기 연료비", "연료비(발전기)", "generator fuel")),
    (4, "drinking_water", "상수도(식수)", "conditional", ("상수도(식수)", "상수도 식수", "식수", "drinking water")),
    (5, "cooling_industrial_water", "공업용수(냉각)", "core", ("공업용수 및 냉각 비용", "공업용수(냉각용)", "공업용수", "냉각용수", "냉각 용수", "cooling water")),
    (6, "depreciation_gpu_system", "GPU 시스템 감가상각비", "core", ("GPU 시스템 감가상각비", "GPU 감가상각비", "gpu depreciation")),
    (7, "depreciation_dc_build", "데이터센터 구축 감가상각비", "core", ("데이터센터 구축 감가상각비", "DC 구축 감가상각비", "data center depreciation")),
    (8, "depreciation_fitout", "Fit-out 공사 감가상각비", "core", ("Fit-out 공사 감가상각비", "fit-out depreciation")),
    (9, "depreciation_liquid_cooling", "액체냉각 구축 감가상각비", "core", ("액체냉각 구축 감가상각비", "liquid cooling depreciation")),
    (10, "labor_regular", "정규직 인건비", "conditional", ("정규직 인건비", "인건비(정규직)", "인건비", "labor cost")),
    (11, "outsourcing_facility_ops", "시설 운영 외주용역비", "core", ("시설 운영 외주용역비", "시설운영 외주용역비", "outsourced facility operations")),
    (12, "outsourcing_nw_ops", "NW 운영 외주용역비", "core", ("NW 운영 외주용역비", "네트워크 운영 외주용역비", "외부용역비_NW운영", "outsourced network operations")),
    (13, "maintenance_building", "건물 수선유지비", "core", ("건물 수선유지비", "수선유지비(건물)")),
    (14, "maintenance_other", "기타 수선유지비", "core", ("기타 수선유지비", "수선유지비(기타)")),
    (15, "maintenance_power", "전원설비 수선유지비", "core", ("전원설비 수선유지비", "수선유지비(전원설비)")),
    (16, "maintenance_environment", "환경설비 수선유지비", "core", ("환경설비 수선유지비", "수선유지비(환경설비)")),
    (17, "maintenance_network", "네트워크설비 수선유지비", "core", ("네트워크설비 수선유지비", "NW설비 수선유지비", "수선유지비(NW설비)")),
    (18, "maintenance_vendor", "제조사 유지보수 비용", "core", ("제조사유지보수", "제조사 유지보수", "제조사유지보수 비용")),
    (19, "maintenance_liquid_cooling", "액체냉각 수선유지비", "core", ("액체냉각 수선유지비", "수선유지비(액체냉각)")),
    (20, "consumables_facility", "시설 운영 소모품비", "conditional", ("시설 운영 소모품비", "시설운영 소모품비")),
    (21, "consumables_network", "네트워크 운영 소모품비", "conditional", ("네트워크 운영 소모품비", "NW운영 소모품비", "NW 운영 소모품비")),
    (22, "fee_center_ops", "센터운영 수수료", "conditional", ("센터운영 수수료", "센터 운영 수수료", "지급수수료(센터운영)")),
    (23, "fee_certification", "인증 검사 수수료", "conditional", ("인증 검사 수수료", "인증검사 수수료", "지급수수료(인증검사)")),
    (24, "insurance", "보험료", "conditional", ("insurance",)),
    (25, "taxes_dues", "세금과공과", "conditional", ("세금과 공과", "제세공과금", "taxes and dues")),
]

ITEMS: tuple[CostItem, ...] = tuple(
    CostItem(
        number=n, name=ITEM_NAMES[n - 1], field=f, label=label, category=cat, aliases=aliases,
        # 항목 2 도 기간 구간(Y-1 길이 등)이 냉각 방식·일정에 따라 달라지므로 기본 조건 전체가 필요하다
        requires=_BASE_SPECS + ("dia_gbps",) if n == 2 else _BASE_SPECS,
    )
    for n, f, label, cat, aliases in _DEF
)
BY_NUMBER = {i.number: i for i in ITEMS}
GENERIC_HEADINGS = {"수선유지비", "감가상각비", "외주용역비", "소모품비", "지급수수료", "수도광열비", "합계", "총계", "소계", "total"}


def normalize(text: str) -> str:
    return re.sub(r"[\s_\-·/()\[\]{}:,.]", "", str(text).casefold())


def _keys(item: CostItem) -> list[str]:
    raw = [item.name, item.field, item.label, *item.aliases]
    return sorted({normalize(k) for k in raw if normalize(k)}, key=len, reverse=True)


_MATCH_TABLE = sorted(((k, item.number) for item in ITEMS for k in _keys(item)), key=lambda p: len(p[0]), reverse=True)


def match_item(text: str, *, allow_contains: bool = True) -> int | None:
    """셀/행 텍스트 → 항목 번호. 정확 일치 우선, 그다음 가장 긴 별칭 포함. 상위 분류만 있으면 None."""
    norm = normalize(text)
    if not norm or norm in {normalize(g) for g in GENERIC_HEADINGS}:
        return None
    for key, number in _MATCH_TABLE:
        if norm == key:
            return number
    if allow_contains:
        for key, number in _MATCH_TABLE:
            # 짧은 별칭(식수, dia 등)은 포함 검색에 쓰지 않는다 (오탐 방지)
            min_len = 6 if key.isascii() else 3
            if len(key) >= min_len and key in norm:
                return number
    return None
