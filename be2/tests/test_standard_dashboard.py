"""로컬 합성 자료로 표준 양식과 요금 명세를 검증한다."""
from io import BytesIO

import pytest
from openpyxl import Workbook

pytest.importorskip('be1_agent')
from be1_agent.intake.service import IntakeError, build_confirmed_dataset
from be1_agent.intake.store import IntakeStore
from be2_backend.standard import SETTINGS, COSTS, KEYS, LABELS, UNITS, standard_preview
from be2_backend.usage import OperatorConditions, TenantConditions, estimate_usage

BASE = dict(commencementDate='2026-12-01', usageDuration='24개월', diaBandwidth='5 Gbps',
            gpuSystemType='1_NVIDIA DGX H100', gpuCount='12', storageCapacity='표준형 권장 스토리지 필요량')


def workbook(change=None, *, compact=False, tariff=3):
    book = Workbook()
    config = book.active
    config.title = SETTINGS
    rows = book.create_sheet(COSTS)
    for i, (key, val) in enumerate(zip(KEYS, ('test','AIR','2026-12-01',24,2500,0.8,1.35,'KEPCO_OPT_3',50,5)), 12):
        config.cell(i, 1, key)
        config.cell(i, 3, val)
    for i, label in enumerate(LABELS, 1):
        rows.cell(i+4, 1, i)
        rows.cell(i+4, 5, label)
        rows.cell(i+4, 8, UNITS.get(i,'원/월'))
        rows.cell(i+4, 7, {1:None, 2:3500000, 4:1100, 5:500, 6:60, 9:0, 18:0.08}.get(i,100))
    if compact:
        config.delete_rows(12, 10)
        for i, (key, value) in enumerate([('it_capacity_kw', 2500), ('utilization_rate', 0.8),
                                          ('design_pue', 1.35), ('kepco_tariff', tariff),
                                          ('resident_staff', 50)], 12):
            config.cell(i, 1, key)
            config.cell(i, 3, value)
            config.cell(i, 6, '안내')
        config['A17'] = '참고'
        rows['G10'] = None
    if change:
        target = config if change[0][0] in 'AC' else rows
        target[change[0]] = change[1]
    out = BytesIO()
    book.save(out)
    return out.getvalue()


def test_standard(tmp_path):
    data = standard_preview('sample.xlsx', workbook(), OperatorConditions(**BASE), IntakeStore(tmp_path))
    assert len(data['periods']) == 24 and data['periods'][-1] == '2028-11'
    decisions = {e['estimate_id']: e['item_number'] != 1 for e in data['estimates']}
    items = build_confirmed_dataset(data, decisions)['items']
    assert items[0]['cells'][0]['origin'] == 'excluded_estimate'
    assert items[8]['cells'][0]['value'] == 0
    assert items[1]['cells'][0]['value'] == 17500000
    assert items[3]['cells'][0]['value'] == 232500
    assert items[5]['cells'][0]['value'] == 129866667
    assert items[17]['cells'][0]['value'] == 41600000
    assert items[24]['cells'][0]['value'] == 100


@pytest.mark.parametrize('change',[('H6','원/월'),('G10',48),('G22',8),('G7',-1),('G8','=100'),('E8','전력료')])
def test_bad_template(tmp_path, change):
    with pytest.raises(IntakeError):
        standard_preview('bad.xlsx', workbook(change), OperatorConditions(**BASE), IntakeStore(tmp_path))


@pytest.mark.parametrize('center,gpu', [('A','1_NVIDIA DGX H100'), ('B','3_NVIDIA DGX GB200')])
def test_quote_totals(center, gpu):
    quote = estimate_usage(TenantConditions(**{**BASE, 'gpuSystemType':gpu}, dataCenterId=center, marginRate='20'))
    assert len(quote.costItems) == 25
    assert sum(row.amount for row in quote.costItems) == quote.baseCost
    assert quote.totalFee == quote.baseCost + quote.markup


def test_scope_totals_and_source(tmp_path):
    from be1_agent.agent.confirmed_flow import ConfirmedDataset, cost_structure
    data = standard_preview('sample.xlsx', workbook(), OperatorConditions(**BASE), IntakeStore(tmp_path))
    selected = {e['estimate_id']: True for e in data['estimates']}
    dataset = ConfirmedDataset.model_validate(build_confirmed_dataset(data, selected))
    report = cost_structure(dataset)
    totals = report['scope_totals']
    assert sum(totals.values()) == report['grand_total']
    assert totals['모델 배분 추정'] == 0
    assert totals['센터 운영·시설'] > 0
    assert totals['선택 GPU·회선'] == (17500000 + 129866667 + 41600000) * 24
    assert dataset.items[0].cells[0].source.startswith('sample.xlsx')
    assert dataset.items[0].cells[0].value == 317027419


@pytest.mark.parametrize('tariff', [1, 2, 3, '1', '2', '3'])
def test_compact_specs_and_tariff(tmp_path, tariff):
    from be2_backend.standard import read_template
    raw = workbook(compact=True, tariff=tariff)
    config, values = read_template(raw)
    assert config['kepco_tariff'] == f'KEPCO_OPT_{tariff}'
    assert values[9] == 0 and values[25] == 100
    body = OperatorConditions(**{**BASE, 'datacenterName': '테스트센터', 'usageDuration': '12개월',
                                 'commencementDate': '2027-01-01', 'diaBandwidth': '10 Gbps',
                                 'gpuDepreciationYears': 3})
    data = standard_preview('compact.xlsx', raw, body, IntakeStore(tmp_path))
    assert data['periods'] == [f'2027-{m:02}' for m in range(1, 13)]
    assert data['datacenter_name'] == '테스트센터'
    assert len(data['items']) == 25
    estimates = {e['item_number']: e for e in data['estimates']}
    assert estimates[1]['source']['reference'] == '표준 양식 A12:F16'
    assert estimates[2]['estimated_total'] == 3500000 * 10 * 12
    assert data['items'][24]['cells'][0]['value'] == 100


@pytest.mark.parametrize('change', [('C15', 0), ('C15', 4), ('C15', True), ('C15', 1.5),
                                    ('C15', '=1'), ('A16', 'design_pue'), ('E29', '오류')])
def test_reject_bad_compact(tmp_path, change):
    with pytest.raises(IntakeError):
        standard_preview('bad.xlsx', workbook(change, compact=True), OperatorConditions(**BASE), IntakeStore(tmp_path))
