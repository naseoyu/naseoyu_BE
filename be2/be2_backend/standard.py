"""구축자 표준 양식 전용 어댑터. 입력 금액과 추정값을 분리한 뒤 기존 확정 흐름을 사용한다."""
import csv
import hashlib
import io
import math
from datetime import date, datetime
from pathlib import PurePosixPath
from zipfile import ZipFile

from fastapi import APIRouter, File, Form, UploadFile
from fastapi.responses import JSONResponse

from be1_agent.aidc_model import compute, params as P
from be1_agent.aidc_model.standard_costs import monthly_estimates
from be1_agent.intake.catalog import ITEMS
from be1_agent.intake.service import IntakeError, UploadedFile, preview
from .usage import OperatorConditions

SETTINGS = '1_기본설정_및_안내'
COSTS = '2_25개항목_입력양식'
KEYS = 'center_name cooling_mode start_date duration_months it_capacity_kw utilization_rate design_pue kepco_tariff resident_staff dia_bandwidth_gbps'.split()
WEB_KEYS = {'center_name', 'cooling_mode', 'start_date', 'duration_months', 'dia_bandwidth_gbps'}
COMPACT_KEYS = set(KEYS) - WEB_KEYS
TARIFFS = {str(n): f'KEPCO_OPT_{n}' for n in (1, 2, 3)}
LABELS = ('전력료|인터넷 전용 회선비|발전기 연료비|식수용 상수도비|냉각용 공업용수비|GPU 감가상각비|'
          '데이터센터 구축비|Fit-out 공사비|액체냉각 구축비|인건비|시설 운영 외주비|네트워크 운영 외주비|'
          '건물 유지보수비|CRAH 필터 교체비|전원설비 유지보수비|환경설비 유지보수비|NW 설비 유지보수비|'
          '제조사 유지보수비|액체냉각 교체비|시설 운영 소모품비|네트워크 운영 소모품비|센터 운영 수수료|'
          '인증 검사 수수료|보험료|세금과공과').split('|')
UNITS = {2: '원/Gbps·월', 4: '원/㎥', 5: '원/㎥', 6: '개월', 18: '%/년'}


def check(ok, message):
    if not ok:
        raise IntakeError('INVALID_STANDARD', message)


def number(value, label, upper=10**12):
    check(type(value) in (float, int) and 0 <= value <= upper and math.isfinite(value),
          f'{label} 입력값을 확인하세요. 수식 대신 음수가 아닌 숫자를 입력하세요.')
    return value


def read_template(data):
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise IntakeError('XLSX_DEPENDENCY', '서버에 openpyxl 설치가 필요합니다.', 503) from exc
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            check(len(entries) <= 100 and sum(e.file_size for e in entries) <= 4*1024*1024,
                  '표준 양식의 압축 해제 크기 한도를 초과했습니다.')
            for e in entries:
                check(not e.filename.lower().endswith('.bin'), '매크로 파일은 지원하지 않습니다.')
                if e.filename.endswith(('.xml', '.rels')):
                    xml = archive.read(e).replace(b'\x00', b'').upper()
                    check(b'<!DOCTYPE' not in xml and b'<!ENTITY' not in xml, '지원하지 않는 XML입니다.')
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=False, keep_links=False)
        try:
            # 새 양식은 A12:F16만 읽는다. 기존 10행 양식은 첫 키로 구분한다.
            settings = list(book[SETTINGS].iter_rows(min_row=12, max_row=16, max_col=6, values_only=True))
            if settings and settings[0][0] == KEYS[0]:
                settings.extend(book[SETTINGS].iter_rows(min_row=17, max_row=21, max_col=6, values_only=True))
            rows = list(book[COSTS].iter_rows(min_row=5, max_row=29, max_col=8, values_only=True))
        finally:
            book.close()
    except IntakeError:
        raise
    except Exception as exc:
        raise IntakeError('INVALID_STANDARD', '구축자 25개 항목 표준 XLSX 양식을 사용하세요.') from exc
    keys = [r[0] for r in settings]
    compact = len(keys) == 5 and set(keys) == COMPACT_KEYS
    check((compact or keys == KEYS) and len(rows) == 25, '표준 양식의 기본설정 키와 비용 25개 행을 확인하세요.')
    config = {r[0]: r[2] for r in settings}
    tariff = config['kepco_tariff']
    # Excel 드롭다운은 숫자를 문자열로 저장할 수도 있다.
    if type(tariff) in (int, float) and tariff in (1, 2, 3):
        tariff = str(int(tariff))
    if isinstance(tariff, str):
        tariff = tariff.strip()
    config['kepco_tariff'] = TARIFFS.get(tariff, tariff)
    if compact and tariff is not None:
        check(config['kepco_tariff'] in TARIFFS.values(), '한전 요금제는 1, 2, 3 중 하나를 선택하세요.')
    values = {}
    # C024와 C025는 중복된다. 코드만으로 항목을 결정하지 않는다.
    for n, row in enumerate(rows, 1):
        check((row[0], row[4], row[7]) == (n, LABELS[n-1], UNITS.get(n, '원/월')),
              f'입력양식 {n+4}행의 순번·항목명·단위를 확인하세요.')
        if row[6] is not None:
            values[n] = number(row[6], f'G{n+4}', 1 if n == 18 else 10**12)
    return config, values


def validate(config, values, inputs):
    d = config.get('start_date', inputs.commencement_date)
    if isinstance(d, datetime):
        d = d.date()
    expected = {'start_date': inputs.commencement_date.isoformat(), 'duration_months': inputs.usage_months,
                'dia_bandwidth_gbps': inputs.dia_gbps,
                'cooling_mode': 'AIR' if P.GPU_SYSTEMS[inputs.gpu_system_index-1].cooling == P.AIR else 'DLC'}
    config['start_date'] = d.isoformat() if isinstance(d, date) else d
    for key, val in expected.items():
        config.setdefault(key, val)
        check(config[key] == val, f'화면과 엑셀의 조건이 다릅니다. {key} 엑셀 값은 {str(config[key])[:40]}입니다.')
    check(values.get(6, inputs.gpu_depreciation_years*12) == inputs.gpu_depreciation_years*12,
          'GPU 내용연수(G10)는 화면 감가상각 기간(년) × 12개월과 일치해야 합니다.')
    for k in ['it_capacity_kw', 'utilization_rate', 'design_pue']:
        check(number(config[k], k, 1 if k == 'utilization_rate' else 10**6) > 0, k+' 값을 확인하세요.')
    if 1 not in values:
        check(config['design_pue'] >= 1, '설계 PUE는 1 이상이어야 합니다.')
        check(config['kepco_tariff'] in P.ELECTRICITY_PLANS, '전력료를 직접 입력하거나 한전 선택 1~3을 지정하세요.')
    check(number(config['resident_staff'], '상주 인원', 100000) % 1 == 0, '상주 인원은 정수로 입력하세요.')


def standard_preview(name, data, body, store):
    inputs = body.model_inputs()
    config, values = read_template(data)
    compact = 'start_date' not in config
    if compact:
        # 새 양식에서 빠진 공통 조건은 검증한 화면 사양으로 채운다.
        config['center_name'] = body.datacenterName
    validate(config, values, inputs)
    model = compute(inputs)
    start = model.month_index(inputs.commencement_date)
    months = model.month_starts[start:start+inputs.usage_months]
    check(len(months) == inputs.usage_months, '분석 가능 기간을 초과했습니다.')
    monthly = {n: v for n, v in values.items() if n not in UNITS}
    check(any(monthly.values()), '분석할 월 금액을 하나 이상 입력하세요.')
    stream = io.StringIO()
    writer = csv.writer(stream)
    writer.writerow(['기간', *[item.name for item in ITEMS]])
    rates = {}
    for month in months:
        key = month.strftime('%Y-%m')
        writer.writerow([key, *[monthly.get(n, '') for n in range(1, 26)]])
        rates[key] = monthly_estimates(config, values, model, month)
        check(sum(monthly.values()) + sum(rates[key].values()) < (2**53-1)/len(months),
              '환산 금액이 너무 큽니다. 단위와 수량을 확인하세요.')
    # 임시 CSV 대신 원본 양식의 메타데이터만 영속화한다.
    class Prepared:
        def create(self, payload):
            return payload
    session = preview([UploadedFile('standard.csv', stream.getvalue().encode())],
                      body.model_dump(exclude_none=True), Prepared())
    session['files'][0].update(name=name, kind='xlsx', size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
    notices = [
        '표준 양식의 월 금액은 입력한 기간 동안 동일하게 적용합니다. 0원은 유지하며 공란의 추정값은 승인해야 반영됩니다.',
        '회선은 단가×Gbps, 식수는 상주 인원×50L/일과 하수도 단가, 공업용수는 IT용량×가동률 기반 냉각탑 보충량과 월 보정치, 제조사 유지보수는 GPU 구매액×연율÷12로 추정합니다. 별도 인상률은 적용하지 않습니다.',
        '센터 전체 입력액과 GPU 관련 비용을 구분합니다. 공란의 기존 GPU 배분 추정값은 센터 실측액과 구별해 확인하세요.',
    ]
    formulas = {
        1: 'IT용량 × 가동률 × (1 + (설계 PUE − 1) × 월 가중치). 계약전력은 IT용량 × 설계 PUE로 가정합니다.',
        2: '회선 단가 × 대역폭(Gbps)',
        4: '상주 인원 × 하루 50L × 월 일수 ÷ 1,000 × (상수도 단가 + 구간 하수도 단가)',
        5: 'IT용량 × 가동률 기반 냉각탑 보충량 × 공업용수 단가 × 월 보정치',
        18: '선택 GPU 구매액 × 연간 유지보수율 ÷ 12',
    }
    if 1 not in values:
        notices.insert(0, f"전력료는 일반용(을) 고압B 선택 {config['kepco_tariff'][-1]} 모델 추정값입니다. "
                       "산업용 요금이 필요하면 선택하지 말고 G5에 월 금액을 직접 입력하세요.")
    session['warnings'] = notices + session['warnings']
    session['assumptions'].extend(notices)
    for row in session['items']:
        for cell in row['cells']:
            if cell.get('source'):
                cell['source'] = f"{name} G{row['item_number']+4}"
    derived_items = next(iter(rates.values()))
    for est in session['estimates']:
        n = est['item_number']
        if n not in derived_items:
            continue
        for mp in est['missing_periods']:
            mp.update(estimated_value=rates[mp['period']][n], note=None)
        used = {LABELS[n-1]: f'{values[n]} {UNITS[n]}'} if n != 1 else {
            'IT 용량': f"{config['it_capacity_kw']} kW", '가동률': f"{config['utilization_rate']:.1%}",
            '설계 PUE': str(config['design_pue']), '일반용 고압B': config['kepco_tariff']}
        if n == 1:
            est['label'] += ' (일반용 고압B 모델 추정)'
        est.update(calculation_status='estimated', reason=None,
                   estimated_total=sum(r[n] for r in rates.values()),
                   basis={'summary': formulas[n], 'inputs_used': used}, assumptions=[formulas[n]])
        est['source'].update(file=name, scope='center' if n in (1, 4, 5) else 'dedicated',
                             sheet=SETTINGS if n == 1 else COSTS,
                             reference=('표준 양식 A12:F16' if compact else '표준 양식 C16:C19') if n == 1 else f'표준 양식 G{n+4}',
                             verification='일반용 고압B 모의 요금' if n == 1 else '단가 환산 추정')
    for status in ('estimated', 'policy_excluded', 'unavailable', 'not_applicable'):
        session['estimate_summary'][status] = sum(e['calculation_status'] == status for e in session['estimates'])
    return store.create(session)


def standard_router(store):
    router = APIRouter()

    @router.post('/v1/intake/standard-preview', status_code=201)
    def upload(files: list[UploadFile] = File(...), specs: str = Form(...)):
        try:
            check(len(files) == 1, '표준 XLSX는 한 번에 한 파일만 업로드하세요.')
            name = PurePosixPath((files[0].filename or '').replace('\\', '/')).name
            check(name.lower().endswith('.xlsx') and len(name) <= 150, '표준 XLSX 파일명을 확인하세요.')
            return standard_preview(name, files[0].file.read(), OperatorConditions.model_validate_json(specs), store)
        except IntakeError as exc:
            return JSONResponse({'error': str(exc), 'code': exc.code, 'details': exc.details}, status_code=exc.status)
        except ValueError:
            return JSONResponse({'error': '구축자 조건을 확인하세요.', 'code': 'INVALID_SPECS', 'details': []}, status_code=422)
    return router
