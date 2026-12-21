"""표준 입력에서 센터 전력과 GPU 배분 전력을 섞지 않는다."""
from datetime import date

import pytest

from be1_agent.aidc_model.engine import electricity_bill
from be1_agent.aidc_model.standard_costs import monthly_estimates

MONTH = date(2026, 12, 1)
CENTER = dict(it_capacity_kw=2500, utilization_rate=0.8, design_pue=1.35, kepco_tariff='KEPCO_OPT_3')


@pytest.mark.parametrize('option,bill', [(1,323991223), (2,318228106), (3,317027419)])
def test_plan_selection(option, bill):
    # 12월 가중치 0.55, IT 2000kW, 설계 부하 3375kW
    config = dict(CENTER, kepco_tariff=f'KEPCO_OPT_{option}')
    assert monthly_estimates(config, {}, None, MONTH)[1] == bill
    assert electricity_bill(MONTH, 2385, 3375) == 317027419


@pytest.mark.parametrize('field,value', [('design_pue',1.2), ('utilization_rate',0.5), ('it_capacity_kw',1000)])
def test_center_parameters(field, value):
    modified = dict(CENTER, **{field:value})
    assert monthly_estimates(modified, {}, None, MONTH)[1] < monthly_estimates(CENTER, {}, None, MONTH)[1]


def test_explicit_zero_and_custom_water():
    zero = monthly_estimates(CENTER, {1:0,5:0}, None, MONTH)
    assert zero == {5:0}
    assert monthly_estimates(CENTER, {5:300}, None, MONTH)[5] < monthly_estimates(CENTER, {5:500}, None, MONTH)[5]
