"""기준 Excel 모델(●DC_Cost / ●Electricity_Cost / ●Investment_Main / ●Depreciation / ●PL)의 Python 재현.

- 월 단위(2025-01 = 1번 열)로 25개 비용 항목을 계산한 뒤 ●PL 과 같은 방식으로 Y-1 ~ Y+4 구간 합계를 만든다.
- 입력은 사용자 데이터센터 조건(ModelInputs). Excel 에 입력돼 있던 특정 조건의 결과를 복사하지 않는다.
- 프로젝트 최종 GPU 데이터 및 연 3% 인상률을 적용한다. 액체냉각 PUE와 유지보수비 중복 배분 오류는 수정한다.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from . import params as P
from .centers import CENTERS, modeled_pue
from .excel_funcs import (
    add_months, days_in_month, eomonth, excel_round, excel_rounddown, excel_roundup, first_after, vlookup_approx,
)

# BE2 cost_items.ITEM_NAMES 와 같은 순서(1~25) — ●PL!D12:D36
ITEM_NAMES = (
    "전력료", "인터넷전용회선서비스", "연료비_발전기", "상수도_식수", "공업용수_냉각",
    "감가상각비_GPU_System", "감가상각비_DC구축", "감가상각비_Fit-out공사", "감가상각비_액체냉각구축",
    "인건비_정규직", "외주용역비_시설운영", "외주용역비_NW운영", "수선유지비_건물", "수선유지비_기타",
    "수선유지비_전원설비", "수선유지비_환경설비", "수선유지비_NW설비", "수선유지비_제조사유지보수",
    "수선유지비_액체냉각", "소모품비_시설운영", "소모품비_NW운영", "지급수수료_센터운영",
    "지급수수료_인증검사", "보험료", "세금과공과",
)
# 항목별 원본 위치 (●DC_Cost 블록 코드, 월별 합계 행) — 추정 근거 표시용
ITEM_SOURCES = {
    1: ("C005 한전전기요금 / ●Electricity_Cost 103행", "●DC_Cost!84행 (=Electricity_Cost!103 × 전기요금 발생월 × A 사용 비중)"),
    2: ("C024 인터넷전용회선서비스", "●DC_Cost!302행 (=1Gbps당 월요금 3,500,000 × Bandwidth)"),
    3: ("C006 연료비(발전기)", "●DC_Cost!94행"),
    4: ("C007 상수도(식수)", "●DC_Cost!105행"),
    5: ("C008 공업용수(냉각용)", "●DC_Cost!124행"),
    6: ("C025 감가상각비 / ●Depreciation '4_GPU투자'", "●Depreciation!593행 (●Investment_Main!I35 정액 96개월)"),
    7: ("C025 감가상각비 / ●Depreciation '1_DC투자'", "●Depreciation!590행 (●Investment_Main!I38:I40 40/20/8년)"),
    8: ("C025 감가상각비 / ●Depreciation '2_Fit-out투자'", "●Depreciation!591행 (●Investment_Main!I41 8년)"),
    9: ("C025 감가상각비 / ●Depreciation '3_액체냉각투자'", "●Depreciation!592행 (●Investment_Main!I42 8년)"),
    10: ("C009 인건비(정규직)", "●DC_Cost!134행"),
    11: ("C010 외주용역비_시설운영", "●DC_Cost!154행"),
    12: ("C011 외부용역비_NW운영", "●DC_Cost!164행"),
    13: ("C012 수선유지비_건물", "●DC_Cost!174행"),
    14: ("C013 수선유지비_기타", "●DC_Cost!184행"),
    15: ("C014 수선유지비_전원설비", "●DC_Cost!194행"),
    16: ("C015 수선유지비_환경설비", "●DC_Cost!204행"),
    17: ("C016 수선유지비_NW설비", "●DC_Cost!214행"),
    18: ("C017 수선유지비_제조사유지보수", "●DC_Cost!228행"),
    19: ("C018 수선유지비_액체냉각", "●DC_Cost!238행"),
    20: ("C019 소모품비_시설운영", "●DC_Cost!248행"),
    21: ("C020 소모품비_NW운영", "●DC_Cost!258행"),
    22: ("C021 지급수수료_센터운영", "●DC_Cost!268행"),
    23: ("C022 지급수수료_인증검사", "●DC_Cost!278행"),
    24: ("C023 보험료", "●DC_Cost!288행"),
    25: ("C024 세금과공과", "●DC_Cost!298행"),
}
PERIOD_KEYS = ("yMinus1", "y0", "yPlus1", "yPlus2", "yPlus3", "yPlus4")
PERIOD_LABELS = ("Y-1년차", "Y년", "Y+1년", "Y+2년", "Y+3년", "Y+4년")
N_MONTHS = 240  # 2025-01 ~ 2044-12 (가동 2030-12 + 60개월 + 여유)


class ModelInputError(ValueError):
    """모델 계산에 필요한 조건이 없거나 허용 범위를 벗어난 경우. 사유를 그대로 사용자에게 보여준다."""


@dataclass(frozen=True)
class ModelInputs:
    commencement_date: date  # ●Input_Output!C23 (월 1일)
    usage_months: int  # C38 (1~60)
    gpu_system_index: int  # 최종 GPU_Main 번호 (1~12)
    gpu_count: int  # ●Input_Output!C55
    storage_tier: int  # ●Investment_Main!B6 (1~3)
    dia_gbps: float | None = None  # C66 (항목 2 에만 필요)
    fx_krw_per_usd: float = P.MODEL_ASSUMPTION_FX  # C6 (모델 가정값)
    utilization: float = P.MODEL_ASSUMPTION_UTILIZATION  # C7

    # 대표 필드는 기존 단일 입력과 호환한다. 추가 행은 모델 번호와 시스템 수로 보관한다.
    additional_systems: tuple[tuple[int, int], ...] = ()
    gpu_depreciation_years: int = P.GPU_DEP_YEARS
    center_id: str | None = None

    @property
    def systems(self):
        return ((self.gpu_system_index, self.gpu_count), *self.additional_systems)

    def validate(self) -> None:
        errs = []
        d = self.commencement_date
        if d.day != 1:
            errs.append("가동 시점은 월 1일이어야 합니다 (예: 2026-10-01).")
        if not (P.COMMENCEMENT_MIN <= d <= P.COMMENCEMENT_MAX):
            errs.append("기준 모델은 가동 시점 2026-10-01 ~ 2030-12-01 범위만 계산합니다.")
        if not (1 <= self.usage_months <= P.USAGE_MONTHS_MAX):
            errs.append("사용 기간은 1~60개월이어야 합니다 (모델 제약).")
        if not (1 <= self.gpu_system_index <= len(P.GPU_SYSTEMS)):
            errs.append("GPU System 종류가 기준 모델 목록(1~12)에 없습니다.")
        if len({idx for idx, _ in self.systems}) != len(self.systems):
            errs.append("같은 모델은 한 행에 수량을 합쳐 주세요.")
        if any(not 1 <= idx <= len(P.GPU_SYSTEMS) or count <= 0 for idx, count in self.additional_systems):
            errs.append("추가 GPU System 종류와 수량을 확인하세요.")
        if not errs and len({P.GPU_SYSTEMS[i - 1].cooling for i, _ in self.systems}) > 1:
            errs.append("냉각 방식이 같은 GPU System만 함께 계산할 수 있습니다.")
        if type(self.gpu_depreciation_years) is not int or self.gpu_depreciation_years not in (3, 4, 5):
            errs.append("GPU 감가상각 기간은 3~5년 중 하나여야 합니다.")
        if self.gpu_count <= 0:
            errs.append("GPU System 개수는 1 이상이어야 합니다.")
        if self.storage_tier not in (1, 2, 3):
            errs.append("스토리지 등급은 1~3 중 하나여야 합니다.")
        if not (self.fx_krw_per_usd > 0):
            errs.append("환율은 0 보다 커야 합니다.")
        if not (0 < self.utilization <= 1):
            errs.append("데이터센터 가동률은 0 초과 100% 이하여야 합니다.")
        if self.dia_gbps is not None and self.dia_gbps <= 0:
            errs.append("DIA Bandwidth 는 0 보다 커야 합니다.")
        if self.center_id is not None:
            center = CENTERS.get(self.center_id)
            if center is None:
                errs.append("가상 데이터센터 A 또는 B를 선택하세요.")
            elif not errs and any(P.GPU_SYSTEMS[i-1].cooling != center.cooling for i, _ in self.systems):
                errs.append(f"{center.name}에서 지원하지 않는 GPU System입니다.")
            elif self.utilization != P.MODEL_ASSUMPTION_UTILIZATION:
                errs.append("가상 센터의 가동률은 모델 기본값을 사용합니다.")
        if errs:
            raise ModelInputError(" / ".join(errs))


@dataclass
class ModelResult:
    inputs: ModelInputs
    month_starts: list[date]
    monthly: dict[int, list[float]]  # item -> 월별 금액(원, 실수). index 0 = 2025-01
    periods: list[dict]  # [{key,label,startDate,endDate,months,start_index}]
    matrix: dict[int, dict[str, float]]  # item -> period key -> 금액
    intermediate: dict = field(default_factory=dict)
    timeline: dict = field(default_factory=dict)

    def month_index(self, d: date) -> int:
        return (d.year - P.TIMELINE_ORIGIN.year) * 12 + d.month - 1


def _months_between_floor(later: date, earlier: date) -> int:
    """Investment_Main T열: IF(INT((S-R)/(365/12))>0, INT(...), 0)."""
    v = (later - earlier).days / (365 / 12)
    import math
    n = math.floor(v)
    return n if n > 0 else 0


def _escalated(q: float, invest: date, base: date, annual: float) -> float:
    t = _months_between_floor(invest, base)
    w = (1 + annual / 12) ** t - 1
    return excel_round(q * (1 + w), -6)


def _size_table() -> list[tuple[float, float, float]]:
    """●Reference!B26:E48 → [(B 하한 IT MW, C 센터 IT MW, E Utility MW)]."""
    d = 50 / 33
    e = [50.0 * (k + 1) for k in range(P.SIZE_ROWS)]
    b = [0.0] + [e[k - 1] / d for k in range(1, P.SIZE_ROWS)]
    c = [b[k + 1] if k + 1 < P.SIZE_ROWS else b[k] for k in range(P.SIZE_ROWS)]
    return [(b[k], c[k], e[k]) for k in range(P.SIZE_ROWS)]


def electricity_bill(month: date, total_kw: float, contract: float, tariff: str = 'KEPCO_OPT_3') -> float:
    """배분 전 센터 전력료. 기존 모델과 표준 양식의 동일한 반올림 순서를 유지한다."""
    y, mon = month.year, month.month
    basic_rate, light, mid, peak = P.ELECTRICITY_PLANS[tariff]
    kwh = total_kw * 24 * P.ELEC_DAYS_NO_LEAP[mon - 1]
    billing_kw = max(contract * P.ELEC_MIN_DEMAND_RATIO, total_kw)
    basic = billing_kw * basic_rate
    basic_total = basic + billing_kw * P.ELEC_RESERVE_RATIO * basic_rate
    esc = (1 + P.ELEC_ANNUAL_ESCALATION) ** (y - P.ELEC_BASE_YEAR) - 1
    u_l, u_m, u_p = kwh * P.ELEC_LOAD_LIGHT[mon - 1], kwh * P.ELEC_LOAD_MID[mon - 1], kwh * P.ELEC_LOAD_PEAK[mon - 1]
    energy = (u_l * excel_round(light[mon - 1] * (1 + esc), 1)
              + u_m * excel_round(mid[mon - 1] * (1 + esc), 1)
              + u_p * excel_round(peak[mon - 1] * (1 + esc), 1))
    usage = u_l + u_m + u_p
    other = (excel_rounddown(basic * P.ELEC_LAGGING_PF) + excel_rounddown(usage * P.ELEC_CLIMATE)
             + excel_rounddown(usage * P.ELEC_FUEL_ADJ) + (P.ELEC_AUTOPAY if usage > 0 else 0))
    bill = excel_round(basic_total + energy + other, 0)
    total = bill + excel_round(bill * P.ELEC_VAT, 0) + excel_rounddown(bill * P.ELEC_FUND, -1)
    return total


def compute(inputs: ModelInputs) -> ModelResult:
    inputs.validate()
    # 동일 센터를 공유하므로 용량과 투자비를 먼저 합산하고 공통 비용은 한 번만 계산한다.
    fleet = [(P.GPU_SYSTEMS[idx - 1], count) for idx, count in sorted(inputs.systems)]
    kw = sum(g.it_kw * n for g, n in fleet)
    cooling = fleet[0][0].cooling
    tier_name, nw_ratio, storage_ratio = P.STORAGE_TIERS[inputs.storage_tier - 1]
    is_dlc = cooling == P.DLC
    fx = inputs.fx_krw_per_usd

    # ---- 일정 (●Input_Output C26:C41) ----
    c23 = inputs.commencement_date
    fitout_months = P.FITOUT["months_dlc"] if is_dlc else P.FITOUT["months_air"]  # ●Investment_Main!M15
    c27 = first_after(eomonth(c23, -2))  # Early Access
    c28 = first_after(eomonth(c27, -fitout_months))  # Fit-out 공사 시점
    c30 = eomonth(c28, -1)  # 건축 준공일
    c31 = first_after(eomonth(c30, -3))  # 수전 개시일
    c32 = first_after(eomonth(c30, -P.DC_BUILD["months"]))  # 착공일
    c41 = eomonth(c23, inputs.usage_months - 1)  # 사용 종료일
    e8 = first_after(c30)  # 준공 다음 날(첫 경상운영 월)
    f8, g8 = e8.month, e8.year
    f9 = first_after(eomonth(e8, 5)).month
    h8, i8, j8, k8 = (eomonth(c30, y * 12) for y in (3, 15, 20, 30))
    labor_from = eomonth(c30, -2)

    # ---- IT 용량·센터 규모 (●Investment_Main K5:K8, ●DC_Cost C001) ----
    k5 = excel_roundup(kw)
    k6 = excel_roundup(sum(n * (g.it_kw * storage_ratio) for g, n in fleet))
    k7 = excel_roundup(sum(n * (g.it_kw * nw_ratio) for g, n in fleet))
    e31 = k5 + k6 + k7
    if inputs.center_id is not None:
        center = CENTERS[inputs.center_id]
        h31, g31 = center.it_mw, center.utility_mw
        if e31 > h31 * 1000 * inputs.utilization:
            raise ModelInputError(f"{center.name}의 IT 용량({h31}MW)을 초과합니다. GPU 수량을 줄여 주세요.")
    else:
        table = _size_table()
        x = e31 / 1000 / inputs.utilization
        if x > table[-1][0] + 33:
            raise ModelInputError("요청 IT 용량이 기준 모델의 최대 센터 규모(726MW)를 초과합니다.")
        h31 = vlookup_approx(x, [(b, c) for b, c, _ in table])
        g31 = vlookup_approx(h31, [(c, e) for _, c, e in table])
    e32 = h31 * inputs.utilization * 1000 - e31
    share = e31 / (e31 + e32)  # F31 'A 사용 비중'
    mult = g31 / 50  # J52 '센터 규모 배수'

    # ---- 감가상각 및 유지비 산정용 투자비 (●Investment_Main X 열) ----
    hardware = sum(n * g.price_usd for g, n in fleet)
    storage = sum(n * g.storage_price_usd[inputs.storage_tier - 1] for g, n in fleet)
    x5 = excel_round(hardware * fx, -6)
    x6 = excel_round(storage * fx, -6)
    i7 = vlookup_approx(e31 / 1000, P.AI_NW_RATIO)
    x7 = excel_round((hardware + storage) * i7 * fx, -6)
    it_share_mw = P.DC_BUILD["it_mw"] * mult * share
    x23 = _escalated(it_share_mw * P.DC_BUILD["per_mw"], c32, P.DC_BUILD["base"], P.DC_BUILD["annual"])
    x24 = _escalated(it_share_mw * P.FITOUT["per_mw"], c28, P.FITOUT["base"], P.FITOUT["annual"])
    x25 = _escalated(it_share_mw * P.DLC_BUILD["per_mw"], c28, P.DLC_BUILD["base"], P.DLC_BUILD["annual"]) if is_dlc else 0.0
    gpu_total = x5 + x6 + x7  # I35

    months = [add_months(P.TIMELINE_ORIGIN, i) for i in range(N_MONTHS)]
    out: dict[int, list[float]] = {k: [0.0] * N_MONTHS for k in range(1, 26)}

    def dep_start(d: date) -> int | None:
        """●Depreciation MATCH(K, D8:D103): 2025-01~2032-12 범위 밖(이전)이면 상각 없음(IFERROR→0)."""
        idx = (d.year - 2025) * 12 + d.month - 1
        if idx < 0:
            return None
        return min(idx, P.DEP_TABLE_MONTHS - 1)

    def add_straight_line(item: int, amount: float, start: int | None, years: int) -> None:
        if start is None or amount == 0:
            return
        monthly = amount / (years * 12)
        for i in range(start, min(N_MONTHS, start + years * 12)):
            out[item][i] += monthly

    gpu_dep_start = dep_start(c23)
    add_straight_line(6, gpu_total, gpu_dep_start, inputs.gpu_depreciation_years)
    dc_dep_start = dep_start(first_after(eomonth(c30, -1)))  # K37 = EOMONTH(준공일,-1)+1
    for years, ratio in P.DC_DEP_BLOCKS:
        add_straight_line(7, x23 * ratio, dc_dep_start, years)
    add_straight_line(8, x24, gpu_dep_start, P.FITOUT_DEP_YEARS)
    add_straight_line(9, x25, gpu_dep_start, P.DLC_DEP_YEARS)

    # NW 설비 도입 회차 (C016 H208:M212)
    nw_rounds = []
    h = first_after(eomonth(c30, -1))
    first_year = h.year
    for r in range(P.NW_EQUIP_ROUNDS):
        price_year_ref = P.NW_EQUIP_PRICE_YEAR if r == 0 else first_year
        invest = P.NW_EQUIP_INVEST * (1 + P.NW_EQUIP_ESC) ** (h.year - price_year_ref)
        start = first_after(eomonth(h, P.NW_EQUIP_START_AFTER - 1))
        end = eomonth(h, P.NW_EQUIP_CYCLE_MONTHS - 1)
        nw_rounds.append((start, end, invest * P.NW_EQUIP_RATE / 12))
        h = first_after(eomonth(h, P.NW_EQUIP_CYCLE_MONTHS - 1))

    consumable_first_end = eomonth(e8, 11)
    consumable_after_start = first_after(eomonth(e8, 11))
    dia_start = first_after(eomonth(c23, -2))
    k52 = h31 / mult * 1000
    dlc_monthly = sum(x25 * part * rate / 12 for part, rate in P.DLC_MAINT_PARTS)

    for i, s in enumerate(months):
        e = eomonth(s, 0)
        y, mon = s.year, s.month
        days = days_in_month(s)
        # 타임라인 플래그 (●DC_Cost 10~22행)
        f_elec = c31 <= s
        f_opex = c30 <= s
        f_labor = labor_from <= s
        f_comm = c23 <= s
        f_semi = (mon in (f8, f9)) and c30 < s
        f_annual = f_opex and mon == f8
        f_3y = (y - g8) % 3 == 0 and mon == f8 and g8 < y
        f_y1_3 = c30 < s and e <= h8
        f_y4_15 = h8 < s and e <= i8
        f_y16_20 = i8 < s and e <= j8
        f_y21_30 = j8 < s and e <= k8
        f_y31 = k8 < s
        period_flag = {"y1_3": f_y1_3, "y4_15": f_y4_15, "y16_20": f_y16_20, "y21_30": f_y21_30, "y31": f_y31}

        # IT Load (C002) / PUE (C003)
        load = (e31 * P.IT_LOAD_RATIO + e32 * P.IT_LOAD_RATIO) * f_comm + (P.OFFICE_KW if f_opex else 0)
        p52 = load / mult
        pue = modeled_pue(k52, p52, mon, is_dlc)

        # 1. 전력료 (●Electricity_Cost)
        if f_elec:
            total_kw = load * pue
            total = electricity_bill(s, total_kw, g31 * 1000)
            out[1][i] = total * share
        # 2. 인터넷전용회선 (공유 비중 미적용)
        if inputs.dia_gbps is not None and dia_start <= s:
            out[2][i] = P.DIA_PER_GBPS_MONTHLY * inputs.dia_gbps
        # 3. 연료비_발전기
        fuel_esc = (1 + P.FUEL_ESC) ** (y - P.FUEL_BASE_YEAR)
        fuel = (sum(P.FUEL_COMMISSIONING) * fuel_esc if e8 == s else 0) + (P.FUEL_SAFETY * fuel_esc if f_3y else 0) \
            + (P.FUEL_NOLOAD * fuel_esc if f_annual else 0)
        out[3][i] = fuel * mult * share
        # 4. 상수도_식수
        residents = P.DRINK_RESIDENTS * mult * f_opex
        m3 = residents * P.DRINK_LPD * days / 1000
        d_esc = (1 + P.DRINK_ESC) ** (y - P.DRINK_BASE_YEAR)
        out[4][i] = (m3 * vlookup_approx(m3, P.DRINK_WATER_TABLE) * d_esc
                     + m3 * vlookup_approx(m3, P.DRINK_SEWER_TABLE) * d_esc) * share
        # 5. 공업용수_냉각
        rt = load * (1 + P.COOL_UT_RATIO) * 3600 / 4.18 / 3024
        tons = rt / P.COOL_TOWER_RT * P.COOL_TON_PER_TOWER_DAY * P.COOL_SAFETY * days
        sewer = tons * P.COOL_SEWER_SHARE
        corr = P.COOL_MONTH_CORR[mon - 1]
        out[5][i] = ((tons * P.COOL_PRICE * corr + sewer * vlookup_approx(sewer, P.COOL_SEWER_TABLE) * corr)
                     * (1 + P.COOL_ESC) ** (y - P.COOL_BASE_YEAR)) * mult * share
        # 10. 인건비_정규직
        l_esc = (1 + P.LABOR_ESC) ** (y - P.LABOR_BASE_YEAR)
        out[10][i] = sum(amt * l_esc * (f_comm if flag == "commencement" else f_labor) for amt, flag in P.LABOR_ROWS) * mult * share
        # 11/12. 외주용역비
        o_esc = (1 + P.OUTSOURCE_ESC) ** (y - P.OUTSOURCE_BASE_YEAR)
        out[11][i] = sum(P.FACILITY_OUTSOURCE_MONTHLY) * o_esc * f_labor * mult * share
        out[12][i] = P.NW_OUTSOURCE_MONTHLY * o_esc * f_labor * mult * share
        # 13/15/16. 수선유지비 (기간별 단가)
        m_esc = (1 + P.MAINT_ESC) ** (y - P.MAINT_BASE_YEAR)
        for item, rows in ((13, P.MAINT_BUILDING), (15, P.MAINT_POWER), (16, P.MAINT_ENV)):
            out[item][i] = sum(annual / 12 * m_esc for annual, flags in rows if any(period_flag[f] for f in flags)) * mult * share
        # 14. 수선유지비_기타
        other_maint = (sum(P.MAINT_OTHER_FILTERS) * m_esc if f_semi else 0) + (P.MAINT_OTHER_MONTHLY * m_esc if f_opex else 0)
        out[14][i] = other_maint * f_comm * mult * share
        # 17. 수선유지비_NW설비
        out[17][i] = sum(v for st, en, v in nw_rounds if st <= s < en) * mult * share
        # 18. 수선유지비_제조사유지보수
        if e8 <= s:
            out[18][i] = sum(a / 12 for a in P.MAKER_MAINT_ANNUAL) * (1 + P.MAKER_ESC) ** (y - P.MAKER_BASE_YEAR) * mult * share
        # 19. 수선유지비_액체냉각: x25에는 이미 규모·사용 비중을 반영했다.
        # 재배분하지 않고 가동연도 이후 연 3% 인상한다.
        if is_dlc and c23 <= s:
            out[19][i] = dlc_monthly * (1 + P.ANNUAL_ESCALATION) ** (y - c23.year)
        # 20. 소모품비_시설운영
        g_esc = (1 + P.GENERIC_ESC) ** (y - P.GENERIC_BASE_YEAR)
        cons = (P.CONSUMABLE_FIRST_YEAR / 12 * g_esc if e8 <= s <= consumable_first_end else 0) \
            + (P.CONSUMABLE_AFTER / 12 * g_esc if consumable_after_start <= s <= P.CONSUMABLE_END else 0)
        out[20][i] = cons * mult * share
        # 21/22. 소모품비_NW운영, 지급수수료_센터운영
        if e8 <= s:
            out[21][i] = P.NW_CONSUMABLE_MONTHLY * g_esc * mult * share
            out[22][i] = P.CENTER_FEE_ANNUAL / 12 * g_esc * mult * share
            out[25][i] = sum(a / 12 for a in P.TAX_ANNUAL) * mult * share
        # 23. 지급수수료_인증검사
        cert = (P.CERT_CONSULT * g_esc if ((y - g8) % 3 == 0 and mon == f8 and g8 <= y) else 0) \
            + (P.CERT_AUDIT * g_esc if (f_opex and mon == f8) else 0)
        out[23][i] = cert * mult * share
        # 24. 보험료
        if c23 <= s:
            out[24][i] = sum(a / 12 for a in P.INSURANCE_ANNUAL) * mult * share

    # ---- ●PL 구간 (●DC_Cost E3, H3, I3, J3, F18:K25) ----
    e3 = excel_round((c23 - P.TIMELINE_ORIGIN).days / (365 / 12), 0)
    h3 = excel_round((c41 - c23).days / (365 / 12), 0)
    cost_months = 0
    for s in months + [add_months(P.TIMELINE_ORIGIN, i) for i in range(N_MONTHS, 660)]:
        e = eomonth(s, 0)
        dc_cost = c31 <= s or c30 <= s or labor_from <= s
        usage_on = c23 <= s and e <= c41
        if c41 >= e and (dc_cost or usage_on):
            cost_months += 1
    j3 = cost_months - h3
    lengths = [int(j3)] + [int(max(0, 12 if h3 >= 12 * (k + 1) else h3 - 12 * k)) for k in range(5)]
    starts = [int(e3 - j3) + 1] + [int(e3 + 12 * k) + 1 for k in range(5)]
    periods, matrix = [], {k: {} for k in range(1, 26)}
    for key, label, st, ln in zip(PERIOD_KEYS, PERIOD_LABELS, starts, lengths):
        start_d = add_months(P.TIMELINE_ORIGIN, st - 1)
        periods.append({
            "key": key, "label": label, "months": ln, "start_index": st - 1,
            "startDate": start_d.isoformat() if ln > 0 or key in ("yMinus1", "y0") else None,
            "endDate": eomonth(start_d, ln - 1).isoformat() if ln > 0 else None,
        })
        for item in range(1, 26):
            matrix[item][key] = sum(out[item][st - 1: st - 1 + ln]) if ln > 0 else 0.0

    return ModelResult(
        inputs=inputs, month_starts=months, monthly=out, periods=periods, matrix=matrix,
        intermediate=dict(
            it_kw_total=e31, gpu_capex_krw=x5, storage_capex_krw=x6, ainw_capex_krw=x7,
            dc_build_krw=x23, fitout_krw=x24, dlc_krw=x25, center_it_mw=h31, utility_mw=g31, share_a=share,
            gpu_depreciation=dict(
                years=inputs.gpu_depreciation_years, analysis_months=inputs.usage_months,
                capex_krw=gpu_total, monthly_krw=gpu_total/(inputs.gpu_depreciation_years*12),
                accumulated_krw=gpu_total*min(inputs.usage_months, inputs.gpu_depreciation_years*12)/(inputs.gpu_depreciation_years*12),
                remaining_months=max(0, inputs.gpu_depreciation_years*12-inputs.usage_months),
                remaining_book_value_krw=gpu_total*max(0, inputs.gpu_depreciation_years*12-inputs.usage_months)/(inputs.gpu_depreciation_years*12),
            ),
            gpu_name=" + ".join(g.name for g, _ in fleet), cooling=cooling, storage_tier_name=tier_name,
        ),
        timeline=dict(
            commencement=c23.isoformat(), early_access=c27.isoformat(), fitout_start=c28.isoformat(),
            completion=c30.isoformat(), utility_energization=c31.isoformat(), construction_start=c32.isoformat(),
            usage_end=c41.isoformat(),
        ),
    )
