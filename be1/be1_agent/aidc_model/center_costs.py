"""A/B preset cost assumptions; use the same constants as the BE1 engine.
No new tariffs are inferred and neither center has a separate water-use model.
"""
from . import params as P


def cost_assumptions(dlc: bool) -> list[dict]:
    def won(v):
        return f"{v:,.0f}원"

    def pct(v):
        return f"{v*100:g}%"

    def band(table):
        return f"{won(min(v for _, v in table))}~{won(max(v for _, v in table))}"

    def maintenance(rows):
        return f"연 {band(rows_as_table(rows))} (운영 경과 기간별)"

    def rows_as_table(rows):
        return [(i, amount) for i, (amount, _) in enumerate(rows)]

    # Order equals the engine's 25 PL rows.
    from .engine import ITEM_NAMES
    values = [
        (f"일반용전력(을) 고압 B 선택 Ⅲ · 기본요금 {won(P.ELEC_BASIC_RATE)}/kW·월 · 월별 경/중/최대부하 단가", {
            "tariff": "일반용전력(을) 고압 B 선택 Ⅲ", "baseYear": P.ELEC_BASE_YEAR,
            "basicKrwPerKwMonth": P.ELEC_BASIC_RATE, "lightKrwPerKwhByMonth": P.ELEC_RATE_LIGHT,
            "midKrwPerKwhByMonth": P.ELEC_RATE_MID, "peakKrwPerKwhByMonth": P.ELEC_RATE_PEAK,
            "lightShareByMonth": P.ELEC_LOAD_LIGHT, "midShareByMonth": P.ELEC_LOAD_MID,
            "peakShareByMonth": P.ELEC_LOAD_PEAK, "daysByMonth": P.ELEC_DAYS_NO_LEAP,
            "climateKrwPerKwh": P.ELEC_CLIMATE, "fuelAdjustmentKrwPerKwh": P.ELEC_FUEL_ADJ,
            "fundRate": P.ELEC_FUND, "vatRate": P.ELEC_VAT, "minimumDemandRatio": P.ELEC_MIN_DEMAND_RATIO,
            "reserveRatio": P.ELEC_RESERVE_RATIO, "powerFactorAdjustment": P.ELEC_LAGGING_PF,
            "autopayKrw": P.ELEC_AUTOPAY, "energyEscalation": P.ELEC_ANNUAL_ESCALATION}),
        (f"{won(P.DIA_PER_GBPS_MONTHLY)}/Gbps·월 (고정)", {"krwPerGbpsMonth": P.DIA_PER_GBPS_MONTHLY, "escalation": 0}),
        (f"시운전 최초 1회 {won(sum(P.FUEL_COMMISSIONING))}, 법정 안전검사 3년 1회 {won(P.FUEL_SAFETY)}, 무부하운전 연 1회 {won(P.FUEL_NOLOAD)}", {"commissioningKrw": P.FUEL_COMMISSIONING, "threeYearSafetyKrw": P.FUEL_SAFETY, "annualNoLoadKrw": P.FUEL_NOLOAD, "escalation": P.FUEL_ESC, "baseYear": P.FUEL_BASE_YEAR}),
        (f"{P.DRINK_RESIDENTS}명 × {P.DRINK_LPD}L/일 · 상수도 {band(P.DRINK_WATER_TABLE)}/㎥ · 하수도 {band(P.DRINK_SEWER_TABLE)}/㎥", {"residents": P.DRINK_RESIDENTS, "litersPerPersonDay": P.DRINK_LPD, "waterKrwPerM3Bands": P.DRINK_WATER_TABLE, "sewerKrwPerM3Bands": P.DRINK_SEWER_TABLE, "escalation": P.DRINK_ESC, "baseYear": P.DRINK_BASE_YEAR}),
        (f"공업용수 {won(P.COOL_PRICE)}/톤 · 하수 배출 {pct(P.COOL_SEWER_SHARE)} · 냉각탑 {P.COOL_TOWER_RT:,}RT (공통 모형)", {"waterKrwPerTon": P.COOL_PRICE, "sewerKrwPerTonBands": P.COOL_SEWER_TABLE, "sewerShare": P.COOL_SEWER_SHARE, "coolingTowerRt": P.COOL_TOWER_RT, "tonsPerTowerDay": P.COOL_TON_PER_TOWER_DAY, "safetyFactor": P.COOL_SAFETY, "utRatio": P.COOL_UT_RATIO, "monthlyCorrection": P.COOL_MONTH_CORR, "escalation": P.COOL_ESC, "baseYear": P.COOL_BASE_YEAR}),
        (f"GPU·스토리지·AI NW 구매가 기준, {P.GPU_DEP_YEARS}년 정액상각", {"years": P.GPU_DEP_YEARS, "fxKrwPerUsd": P.MODEL_ASSUMPTION_FX, "aiNwInvestmentRatioBands": P.AI_NW_RATIO}),
        (f"{won(P.DC_BUILD['per_mw'])}/IT MW · 건물/설비별 정액상각", {"krwPerItMw": P.DC_BUILD["per_mw"], "depreciationYearsAndShares": P.DC_DEP_BLOCKS, "escalation": P.DC_BUILD["annual"], "baseDate": P.DC_BUILD["base"].isoformat()}),
        (f"{won(P.FITOUT['per_mw'])}/IT MW · {P.FITOUT_DEP_YEARS}년 상각", {"krwPerItMw": P.FITOUT["per_mw"], "years": P.FITOUT_DEP_YEARS, "escalation": P.FITOUT["annual"], "baseDate": P.FITOUT["base"].isoformat()}),
        (f"{won(P.DLC_BUILD['per_mw'])}/IT MW · {P.DLC_DEP_YEARS}년 상각" if dlc else "해당 없음 (0원)", {"krwPerItMw": P.DLC_BUILD["per_mw"] if dlc else 0, "years": P.DLC_DEP_YEARS, "escalation": P.DLC_BUILD["annual"], "baseDate": P.DLC_BUILD["base"].isoformat()}),
        (f"가동 후 월 {won(sum(a for a,_ in P.LABOR_ROWS))} (기준 센터)", {"monthlyKrwAndPhase": P.LABOR_ROWS, "escalation": P.LABOR_ESC, "baseYear": P.LABOR_BASE_YEAR}),
        (f"월 {won(sum(P.FACILITY_OUTSOURCE_MONTHLY))}", {"monthlyComponentsKrw": P.FACILITY_OUTSOURCE_MONTHLY, "escalation": P.OUTSOURCE_ESC, "baseYear": P.OUTSOURCE_BASE_YEAR}),
        (f"월 {won(P.NW_OUTSOURCE_MONTHLY)}", {"monthlyKrw": P.NW_OUTSOURCE_MONTHLY, "escalation": P.OUTSOURCE_ESC, "baseYear": P.OUTSOURCE_BASE_YEAR}),
        (maintenance(P.MAINT_BUILDING), {"annualKrwAndPhase": P.MAINT_BUILDING, "escalation": P.MAINT_ESC, "baseYear": P.MAINT_BASE_YEAR}),
        (f"필터 반기 {won(sum(P.MAINT_OTHER_FILTERS))} · 기타 월 {won(P.MAINT_OTHER_MONTHLY)}", {"semiannualFilterKrw": P.MAINT_OTHER_FILTERS, "monthlyKrw": P.MAINT_OTHER_MONTHLY, "escalation": P.MAINT_ESC, "baseYear": P.MAINT_BASE_YEAR}),
        (maintenance(P.MAINT_POWER), {"annualKrwAndPhase": P.MAINT_POWER, "escalation": P.MAINT_ESC, "baseYear": P.MAINT_BASE_YEAR}),
        (maintenance(P.MAINT_ENV), {"annualKrwAndPhase": P.MAINT_ENV, "escalation": P.MAINT_ESC, "baseYear": P.MAINT_BASE_YEAR}),
        (f"설비 투자액 {won(P.NW_EQUIP_INVEST)} × 연 {pct(P.NW_EQUIP_RATE)} (보증 종료 후)", {"investmentKrw": P.NW_EQUIP_INVEST, "annualRate": P.NW_EQUIP_RATE, "startAfterMonths": P.NW_EQUIP_START_AFTER, "cycleMonths": P.NW_EQUIP_CYCLE_MONTHS, "rounds": P.NW_EQUIP_ROUNDS, "escalation": P.NW_EQUIP_ESC, "baseYear": P.NW_EQUIP_PRICE_YEAR}),
        (f"연 {won(sum(P.MAKER_MAINT_ANNUAL))}", {"annualComponentsKrw": P.MAKER_MAINT_ANNUAL, "escalation": P.MAKER_ESC, "baseYear": P.MAKER_BASE_YEAR}),
        (f"액체냉각 투자비 × 연 {pct(sum(s*r for s,r in P.DLC_MAINT_PARTS))}" if dlc else "해당 없음 (0원)", {"investmentShareAndRate": P.DLC_MAINT_PARTS if dlc else [], "escalation": P.ANNUAL_ESCALATION}),
        (f"첫해 연 {won(P.CONSUMABLE_FIRST_YEAR)}, 이후 {won(P.CONSUMABLE_AFTER)}", {"firstYearKrw": P.CONSUMABLE_FIRST_YEAR, "laterYearKrw": P.CONSUMABLE_AFTER, "until": P.CONSUMABLE_END.isoformat(), "escalation": P.GENERIC_ESC, "baseYear": P.GENERIC_BASE_YEAR}),
        (f"월 {won(P.NW_CONSUMABLE_MONTHLY)}", {"monthlyKrw": P.NW_CONSUMABLE_MONTHLY, "escalation": P.GENERIC_ESC, "baseYear": P.GENERIC_BASE_YEAR}),
        (f"연 {won(P.CENTER_FEE_ANNUAL)}", {"annualKrw": P.CENTER_FEE_ANNUAL, "escalation": P.GENERIC_ESC, "baseYear": P.GENERIC_BASE_YEAR}),
        (f"컨설팅 3년마다 {won(P.CERT_CONSULT)}, 심사 연 {won(P.CERT_AUDIT)}", {"consultEveryThreeYearsKrw": P.CERT_CONSULT, "annualAuditKrw": P.CERT_AUDIT, "escalation": P.GENERIC_ESC, "baseYear": P.GENERIC_BASE_YEAR}),
        (f"연 {won(sum(P.INSURANCE_ANNUAL))} · 인상률 0%", {"annualComponentsKrw": P.INSURANCE_ANNUAL, "escalation": 0}),
        (f"연 {won(sum(P.TAX_ANNUAL))} · 인상률 0%", {"annualComponentsKrw": P.TAX_ANNUAL, "escalation": 0}),
    ]
    return [{"id": i, "label": label, "summary": summary, "parameters": parameters}
            for i, (label, (summary, parameters)) in enumerate(zip(ITEM_NAMES, values), 1)]
