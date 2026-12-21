"""구축자 표준 입력의 단가를 월별 승인 후보로 환산한다. 전역 단가를 변경하지 않는다."""
from . import params as P
from .engine import electricity_bill
from .excel_funcs import days_in_month, excel_round, vlookup_approx


def monthly_estimates(config, values, result, month):
    # 단가·비율은 월 금액으로 직접 기록하지 않고 사용자에게 승인받는다.
    days = days_in_month(month)
    derived = {}
    # 표준 입력의 용량은 센터 전체 IT kW. GPU 배분율을 다시 곱하지 않는다.
    capacity = config['it_capacity_kw']
    load = capacity * config['utilization_rate']
    if 1 not in values:
        pue = config['design_pue']
        if pue < 1 or config['kepco_tariff'] not in P.ELECTRICITY_PLANS:
            raise ValueError('invalid PUE or tariff')
        # 설계 PUE 중 냉각 등 부가 전력에만 계절 가중치를 적용한다.
        demand = load * (1 + (pue - 1) * P.PUE_MONTH_WEIGHT[month.month - 1])
        derived[1] = electricity_bill(month, demand, capacity * pue, config['kepco_tariff'])
    if 2 in values:
        derived[2] = values[2] * result.inputs.dia_gbps
    if 4 in values:
        water = config['resident_staff'] * P.DRINK_LPD * days / 1000
        derived[4] = water * (values[4] + vlookup_approx(water, P.DRINK_SEWER_TABLE))
    if 5 in values:
        rt = load * (1 + P.COOL_UT_RATIO) * 3600 / 4.18 / 3024
        tons = rt / P.COOL_TOWER_RT * P.COOL_TON_PER_TOWER_DAY * P.COOL_SAFETY * days
        derived[5] = tons * values[5] * P.COOL_MONTH_CORR[month.month-1]
    if 18 in values:
        derived[18] = result.intermediate['gpu_capex_krw'] * values[18] / 12
    return {i: int(excel_round(v)) for i, v in derived.items()}
