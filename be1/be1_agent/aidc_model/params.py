"""기준 Excel 모델의 고정 상수 (출처 셀 주소 포함).

원본: AIDC_데이터기반_비용예측_대시보드.xlsx (원본은 수정하지 않음)
- 여기 값은 '모델 가정값'이다. 사용자별 입력(가동 시점, 사용 기간, GPU 종류·개수, 스토리지, DIA)은
  ModelInputs 로 받고, 아래 상수는 모델이 고정한 단가·요율·일정 규칙이다.
- 최종 GPU 자료 및 FE 가정(환율 1,300원, 연 3%)이 기존 Excel fixture보다 우선한다.
- 기존 Excel fixture는 변경 전 검증 자료로 보존한다.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

SOURCE_FILE = "AIDC_데이터기반_비용예측_대시보드.xlsx"
TIMELINE_ORIGIN = date(2025, 1, 1)  # ●DC_Cost!P4, ●Depreciation!D8 (월 열 1번)
COMMENCEMENT_MIN = date(2026, 10, 1)  # ●Reference!B19
COMMENCEMENT_MAX = date(2030, 12, 31)  # ●Reference!B20
USAGE_MONTHS_MAX = 60  # ●Input_Output!D38 (60 초과 시 Error)
DLC = "Direct Liquid Cooling"
AIR = "Air Cooling"
ANNUAL_ESCALATION = 0.03  # FE 기본 산정 가정: 연 3%


@dataclass(frozen=True)
class GpuSystem:
    index: int  # 최종 GPU_Main 번호
    name: str  # AG
    unit: str  # AH
    it_kw: float  # AJ 시스템/랙 IT 전력(kW)
    cooling: str  # AK 권장 냉각방식
    price_usd: float  # AL GPU System 구매가(USD)
    storage_price_usd: tuple[float, float, float]  # AP, AQ, AR (스토리지 등급 1~3)


# gpu_시스템 (최종).xlsx — GPU_Main!B3:AB14 (FE와 1~12 번호 동일)
GPU_SYSTEMS: tuple[GpuSystem, ...] = (
    GpuSystem(1, "1_NVIDIA DGX H100", "8 GPU / 1 server", 10.2, AIR, 400_000, (16_000, 50_000, 140_000)),
    GpuSystem(2, "2_NVIDIA DGX H200", "8 GPU / 1 server", 10.2, AIR, 500_000, (16_000, 50_000, 140_000)),
    GpuSystem(3, "3_NVIDIA DGX GB200", "4 GPU + 2 Grace CPU / compute tray", 6.7, DLC, 200_000, (14_000, 39_000, 110_000)),
    GpuSystem(4, "4_NVIDIA DGX GB300", "4 GPU + 2 Grace CPU / compute tray", 7.5, DLC, 280_000, (14_000, 39_000, 110_000)),
    GpuSystem(5, "5_NVIDIA DGX GB200 NVL72", "72 GPU / 1 rack", 135, DLC, 3_200_000, (175_000, 475_000, 1_300_000)),
    GpuSystem(6, "6_NVIDIA DGX GB300 NVL72", "72 GPU / 1 rack", 142, DLC, 4_400_000, (175_000, 475_000, 1_300_000)),
    GpuSystem(7, "7_OEM HGX H100", "8 GPU / Dell 6U or Supermicro 8U server", 10.2, AIR, 312_500, (16_000, 50_000, 140_000)),
    GpuSystem(8, "8_OEM HGX H200", "8 GPU / Dell 6U or Supermicro 8U server", 10.2, AIR, 461_500, (16_000, 50_000, 140_000)),
    GpuSystem(9, "9_OEM HGX GB200", "4 GPU + 2 Grace CPU / 1U liquid-cooled node", 6.7, DLC, 177_500, (14_000, 39_000, 110_000)),
    GpuSystem(10, "10_OEM HGX GB300", "4 GPU + 2 Grace CPU / liquid-cooled compute tray", 7.5, DLC, 245_000, (14_000, 39_000, 110_000)),
    GpuSystem(11, "11_OEM HGX GB200 NVL72", "72 GPU / 1 rack", 135, DLC, 3_200_000, (175_000, 475_000, 1_300_000)),
    GpuSystem(12, "12_OEM HGX GB300 NVL72", "72 GPU / 1 rack", 142, DLC, 4_400_000, (175_000, 475_000, 1_300_000)),
)

# ●Reference!B53:D55 (등급 1~3) — (이름, NW 전력비율 C열, 스토리지 전력비율 D열)
STORAGE_TIERS = (
    ("최소형 PoC/추론중심 스토리지 필요량", 0.09, 0.03),
    ("표준형 권장 스토리지 필요량", 0.12, 0.08),
    ("대규모 학습형 스토리지 필요량", 0.20, 0.10),
)

# ●Reference!B59:D63 Infiniband 및 기타 부자재 투자비 비율 (IT MW 하한, 비율)
AI_NW_RATIO = [(0, 0.11), (1, 0.12), (10, 0.13), (50, 0.15), (100, 0.17)]

# ●Reference!B26:E48 데이터센터 구축 규모 (Utility 50MW 단위, Design Peak PUE 50/33)
SIZE_ROWS = 23

# ●Investment_Main 단가·기준시점·연인상율 (P, R, U 열)
GPU_PRICE_BASE_DATE = date(2026, 10, 1)  # R5 (U5=0: 인상 없음)
DC_BUILD = dict(per_mw=17_000_000_000, base=date(2025, 1, 1), annual=ANNUAL_ESCALATION, it_mw=33, months=26)  # row 14/23 (I13=33 고정)
FITOUT = dict(per_mw=500_000_000, base=date(2026, 1, 1), annual=ANNUAL_ESCALATION, months_dlc=10, months_air=6)  # row 15/24, M15
DLC_BUILD = dict(per_mw=2_500_000_000, base=date(2026, 1, 1), annual=ANNUAL_ESCALATION)  # row 16/25
# 감가상각 (●Investment_Main!G38:H42, ●Depreciation!F 열)
DC_DEP_BLOCKS = ((40, 0.44), (20, 0.43), (8, 0.13))
FITOUT_DEP_YEARS = 8
DLC_DEP_YEARS = 8
GPU_DEP_YEARS = 5  # GPU·스토리지·AI NW 정액상각 60개월 기본값 (구축자 3~5년 선택, 이용자 5년 고정)
DEP_TABLE_MONTHS = 96  # ●Depreciation 각 블록 D8:D103 (2025-01~2032-12)

# ●DC_Cost C002 / C003 / C004
IT_LOAD_RATIO = 0.8  # F41
OFFICE_KW = 30  # row 43
PUE_MONTH_WEIGHT = (0.6, 0.65, 0.8, 0.95, 1.1, 1.25, 1.45, 1.5, 1.15, 0.85, 0.6, 0.55)  # F52:F63
PUE_I52 = 58.8
DLC_PUE_REDUCTION = 0.12  # E68

# ●Electricity_Cost (일반용전력(을) 고압B, 선택요금 3 — F60=3)
ELEC_ANNUAL_ESCALATION = ANNUAL_ESCALATION  # F4
ELEC_BASE_YEAR = 2025  # $F11
ELEC_BASIC_RATE = 8190  # row 23 (월별 고정, 인상 미적용)
# row 24~26: 2025년 1~12월 기준 단가(원/kWh). 이후는 ROUND(기준*(1+인상율),1)
ELEC_RATE_LIGHT = (97.5, 97.5, 90.4, 90.4, 90.4, 90.4, 90.4, 90.4, 90.4, 90.4, 97.5, 97.5)
ELEC_RATE_MID = (142.7, 142.7, 112.8, 112.8, 112.8, 142.7, 142.7, 142.7, 112.8, 112.8, 142.7, 142.7)
ELEC_RATE_PEAK = (198.9, 198.9, 143.1, 143.1, 143.1, 224, 224, 224, 143.1, 143.1, 198.9, 198.9)
# 기준 파일 Electricity_Cost 15~26행. 이 단가는 일반용(을) 고압B 모델 전용이다.
ELECTRICITY_PLANS = {
    'KEPCO_OPT_1': (6630,
        (102.9, 102.9, 95.9, 95.9, 95.9, 95.9, 95.9, 95.9, 95.9, 95.9, 102.9, 102.9),
        (148.2, 148.2, 118.2, 118.2, 118.2, 148.2, 148.2, 148.2, 118.2, 118.2, 148.2, 148.2),
        (204.4, 204.4, 148.5, 148.5, 148.5, 229.4, 229.4, 229.4, 148.5, 148.5, 204.4, 204.4)),
    'KEPCO_OPT_2': (7380,
        (99.1, 99.1, 92.1, 92.1, 92.1, 92.1, 92.1, 92.1, 92.1, 92.1, 99.1, 99.1),
        (144.4, 144.4, 114.4, 114.4, 114.4, 144.4, 144.4, 144.4, 114.4, 114.4, 144.4, 144.4),
        (200.6, 200.6, 144.7, 144.7, 144.7, 225.6, 225.6, 225.6, 144.7, 144.7, 200.6, 200.6)),
    'KEPCO_OPT_3': (ELEC_BASIC_RATE, ELEC_RATE_LIGHT, ELEC_RATE_MID, ELEC_RATE_PEAK),
}
ELEC_CLIMATE = 9  # row 28
ELEC_FUEL_ADJ = 5  # row 29
ELEC_FUND = 0.027  # row 30
ELEC_DAYS_NO_LEAP = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)  # row 34
ELEC_LOAD_LIGHT = (0.56673, 0.49809, 0.54535, 0.4925, 0.52717, 0.53289, 0.49151, 0.52934, 0.49381, 0.5889, 0.51367, 0.51102)
ELEC_LOAD_MID = (0.27975, 0.32219, 0.29173, 0.32346, 0.31063, 0.30055, 0.32294, 0.30954, 0.32289, 0.26762, 0.32018, 0.31237)
ELEC_LOAD_PEAK = (0.15352, 0.17972, 0.16292, 0.18404, 0.1622, 0.16656, 0.18555, 0.16112, 0.1833, 0.14348, 0.16615, 0.17661)
ELEC_MIN_DEMAND_RATIO = 0.30  # row 62 MAX(계약전력*30%, 사용전력)
ELEC_RESERVE_RATIO = 0.02  # row 80
ELEC_LAGGING_PF = -0.01  # row 91
ELEC_AUTOPAY = -500  # row 96
ELEC_VAT = 0.10  # row 99

# ●DC_Cost C006 연료비(발전기): (금액, 기준년도, 인상률, 조건)
FUEL_COMMISSIONING = (450_000_000, 950_000_000)  # F88, F89 (준공 다음 달 1회)
FUEL_SAFETY = 80_000_000  # F90 — 법정 안전검사 3년 1회
FUEL_NOLOAD = 25_000_000  # F91 — 무부하운전 연 1회
FUEL_BASE_YEAR, FUEL_ESC = 2025, ANNUAL_ESCALATION

# C007 상수도(식수)
DRINK_RESIDENTS, DRINK_LPD = 100, 50  # H98, G98
DRINK_WATER_TABLE = [(0, 1100), (51, 1300), (101, 1500), (301, 1600)]  # I98:J101
DRINK_SEWER_TABLE = [(0, 1500), (51, 1900), (101, 2100), (301, 2300)]  # I98:K101
DRINK_ESC, DRINK_BASE_YEAR = ANNUAL_ESCALATION, 2025

# C008 공업용수(냉각용)
COOL_UT_RATIO = 0.30  # row 110
COOL_TOWER_RT = 1600  # row 112
COOL_TON_PER_TOWER_DAY = 277  # F113
COOL_SAFETY = 1.1  # row 113
COOL_PRICE = 498  # F116 원/톤
COOL_SEWER_SHARE = 0.16  # row 117
COOL_SEWER_TABLE = [(0, 1100), (50, 1330), (100, 1500), (300, 1620)]  # H109:I112
COOL_MONTH_CORR = (0.75, 0.75, 0.8, 0.8, 0.9, 0.9, 1, 1, 0.9, 0.8, 0.75, 0.75)  # K109:L120
COOL_ESC, COOL_BASE_YEAR = ANNUAL_ESCALATION, 2026  # F122, J122

# C009 인건비(정규직): (월 금액, 발생 플래그) 임금 인상 3%/년, 기준 2025
LABOR_ROWS = ((10 * 180_000_000 / 12, "commencement"), (2 * 180_000_000 / 12, "labor"), (2 * 180_000_000 / 12, "labor"),
              (2 * 180_000_000 / 12, "labor"), (120_000_000 * 1.8 / 12, "labor"))
LABOR_ESC, LABOR_BASE_YEAR = ANNUAL_ESCALATION, 2025
# C010 외주용역비_시설운영 (M/M × 단가 / 12)
FACILITY_OUTSOURCE_MONTHLY = (8 * 105_000_000 / 12, 8 * 71_000_000 / 12, 6 * 57_000_000 / 12, 3 * 41_000_000 / 12)
# C011 외주용역비_NW운영
NW_OUTSOURCE_MONTHLY = 8 * 75_000_000 / 12
OUTSOURCE_ESC, OUTSOURCE_BASE_YEAR = ANNUAL_ESCALATION, 2025

# C012 / C014 / C015 수선유지비 (연 금액, 적용 기간 플래그). 인상 3%/년, 기준 2025
MAINT_BUILDING = ((5_000_000, ("y1_3",)), (60_000_000, ("y4_15",)), (72_000_000, ("y16_20",)),
                  (84_000_000, ("y21_30",)), (96_000_000, ("y31",)))
MAINT_POWER = ((120_000_000, ("y4_15", "y1_3")), (144_000_000, ("y16_20",)), (168_000_000, ("y21_30",)),
               (192_000_000, ("y31",)))
MAINT_ENV = ((5_000_000, ("y1_3",)), (195_000_000, ("y4_15",)), (234_000_000, ("y16_20",)),
             (273_000_000, ("y21_30",)), (312_000_000, ("y31",)))
MAINT_ESC, MAINT_BASE_YEAR = ANNUAL_ESCALATION, 2025
# C013 수선유지비_기타: CRAH 필터(년 2회, 1회 금액) + 수선비 기타(월)
MAINT_OTHER_FILTERS = (5000 * 7500, 5000 * 10000, 760 * 7500, 760 * 10000)
MAINT_OTHER_MONTHLY = 380_000_000 / 12
# C016 수선유지비_NW설비
NW_EQUIP_INVEST = 1_502_895_329 + 584_223_111  # E210
NW_EQUIP_PRICE_YEAR = 2028  # F208
NW_EQUIP_ESC, NW_EQUIP_RATE = ANNUAL_ESCALATION, 0.02  # J, K
NW_EQUIP_CYCLE_MONTHS, NW_EQUIP_START_AFTER, NW_EQUIP_ROUNDS = 144, 96, 5
# C017 수선유지비_제조사유지보수 (연 금액) 인상 3%/년, 기준 2026
MAKER_MAINT_ANNUAL = (10_000_000, 500_000_000, 18_000_000, 18_000_000, 47_000_000, 200_000_000,
                      125_000_000, 280_000_000, 310_000_000)
MAKER_ESC, MAKER_BASE_YEAR = ANNUAL_ESCALATION, 2026
# C018 수선유지비_액체냉각: (투자비 비중, 유지보수요율)
DLC_MAINT_PARTS = ((0.25, 0.01), (0.35, 0.02), (0.40, 0.05))
# C019 소모품비_시설운영
CONSUMABLE_FIRST_YEAR, CONSUMABLE_AFTER = 5_000_000, 33_000_000  # 연 금액 E242, E243
CONSUMABLE_END = date(2079, 12, 31)  # K243
# C020 소모품비_NW운영 (월 금액)
NW_CONSUMABLE_MONTHLY = 300_000
# C021 지급수수료_센터운영 (연)
CENTER_FEE_ANNUAL = 170_000_000
# C022 지급수수료_인증검사
CERT_CONSULT, CERT_AUDIT = 80_000_000, 8_000_000
# C023 보험료 (연 비용 추정액 고정(0%))
INSURANCE_ANNUAL = (30_000_000, 25_000_000)
# C024 세금과공과 (연 비용 추정액 고정(0%))
TAX_ANNUAL = (2_300_000, 28_000_000)
GENERIC_ESC, GENERIC_BASE_YEAR = ANNUAL_ESCALATION, 2025
# C024 인터넷전용회선서비스: 1Gbps 당 월요금 (공유 비중 미적용, 인상 0)
DIA_PER_GBPS_MONTHLY = 3_500_000

# 모델 기본 가정값 (Excel 현재 입력) — 사용자 기본값으로 쓰지 않고 검증·표시용으로만 사용
EXCEL_DEFAULT_INPUTS = dict(
    commencement_date=date(2026, 10, 1), usage_months=60, gpu_system_index=5, gpu_count=100,
    storage_tier=2, dia_gbps=2, fx_krw_per_usd=1300.0, utilization=1.0,
)
MODEL_ASSUMPTION_FX = 1300.0  # ●Input_Output!C6 (시장 환율 아님)
MODEL_ASSUMPTION_UTILIZATION = 1.0  # ●Input_Output!C7
