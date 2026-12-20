"""Exercise the real team model without remote credentials."""
from decimal import Decimal, ROUND_HALF_UP
import io
import time
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from be2_backend.api import create_app
from be2_backend.config import Settings
from be2_backend.db import Account, GuestProfile, Database
from be2_backend.accounts import token_digest

SPECS = dict(commencementDate='2026-10-01', usageDuration='12개월', gpuCount='12',
             gpuSystemType='1_NVIDIA DGX H100', storageCapacity='표준형 권장 스토리지 필요량',
             diaBandwidth='10 Gbps')
TENANT = {**SPECS, 'marginRate': '20'}
QUOTE = '/v1/usage/quote'


@pytest.fixture
def backend(tmp_path):
    database = Database(f'sqlite:///{tmp_path / "test.db"}')
    database.migrate()
    with TestClient(create_app(Settings(database_url=database.url, inline_worker=False, _env_file=None),
                               database)) as client:
        yield client, database


def guest(client, role):
    response = client.post('/v1/usage/guests', json={'accountType': role})
    assert response.status_code == 201
    return {'Authorization': 'Bearer ' + response.json()['access_token']}


def member(client, role):
    credentials = dict(username='example', password=uuid4().hex)
    assert client.post('/v1/auth/register', json=credentials).json()['accountType'] is None
    logged = client.post('/v1/auth/login', json={**credentials, 'accountType': role})
    assert logged.json()['accountType'] == role
    assert client.post('/v1/auth/login', json=credentials).json()['accountType'] == role
    return {'Authorization': 'Bearer ' + logged.json()['access_token']}


def test_guest_lifetime_and_separation(backend):
    c, db = backend
    assert c.post('/v1/usage/guests', json={'accountType': 'admin'}).status_code == 422
    headers = guest(c, 'tenant')
    token = headers['Authorization'].split()[1]
    assert c.get('/v1/usage/profile', headers=headers).json() == {'accountType': 'tenant'}
    assert c.get('/v1/dashboard-history', headers=headers).status_code == 401
    assert c.get('/v1/auth/me', headers=headers).status_code == 401
    with db.session() as s:
        assert s.scalar(select(Account)) is None
        entry = s.get(GuestProfile, token_digest(token))
        assert entry.account_type == 'tenant'
        entry.expires_at = time.time() - 1
        s.commit()
    assert c.post(QUOTE, headers=headers, json=TENANT).status_code == 401
    guest(c, 'operator')
    with db.session() as s:
        assert s.get(GuestProfile, token_digest(token)) is None


@pytest.mark.parametrize('provider', [member, guest])
def test_operator_rejects_tenant_quote(backend, provider):
    c, _ = backend
    assert c.post(QUOTE, json=TENANT).status_code == 401
    assert c.post(QUOTE, headers=provider(c, 'operator'), json=TENANT).status_code == 403


@pytest.mark.parametrize('patch', [
    {'marginRate': None}, {'marginRate': '-1'}, {'marginRate': '1e3'}, {'marginRate': 'NaN'},
    {'gpuCount': True}, {'gpuCount': 0}, {'gpuCount': '1.5'}, {'gpuSystemType': '1_unknown'},
    {'diaBandwidth': '-5 Gbps'}, {'diaBandwidth':'0 Mbps'}, {'diaBandwidth': '10G 20G'},
    {'storageCapacity': '잘못된 값'}, {'usageDuration':'61개월'}, {'usageDuration':'2년 (12개월)'},
    {'commencementDate':'2026-09-01'}, {'commencementDate':'2026-10-12'},
    {'amount':0}, {'gpuSystems':[{'gpuSystemType':'1_NVIDIA DGX H100','gpuCount':1}]},
])
def test_invalid_quote_input(backend, patch):
    pytest.importorskip('be1_agent')
    c, _ = backend
    assert c.post(QUOTE, headers=guest(c, 'tenant'), json={**TENANT, **patch}).status_code == 422


@pytest.mark.parametrize('provider', [member, guest])
def test_tenant_quote_uses_exact_service_months(backend, provider):
    model = pytest.importorskip('be1_agent.aidc_model')
    from datetime import date
    c, _ = backend
    headers = provider(c, 'tenant')
    result = model.compute(model.ModelInputs(date(2026,10,1), 12, 1, 12, 2, 10))
    start = result.month_starts.index(date(2026,10,1))
    expected = round(sum(sum(series[start:start+12]) for series in result.monthly.values()))
    for rate in ('0', '12.5', '20'):
        r = c.post(QUOTE, headers=headers, json={**TENANT, 'marginRate':rate, 'usageDuration':'1년 (12개월)'})
        assert r.status_code == 200, r.text
        q = r.json()['usageQuote']
        assert q['baseCost'] == expected
        assert q['markup'] == (Decimal(rate)*expected/100).quantize(Decimal(1), rounding=ROUND_HALF_UP)
        assert q['totalFee'] == expected + q['markup']
        assert q['usageMonths']==12 and q['accountType']=='tenant'
    for fields in ({'gpuCount':'15'}, {'usageDuration':'6개월'}, {'diaBandwidth':'5 Gbps'}):
        assert c.post(QUOTE, headers=headers, json={**TENANT, **fields}).json()['usageQuote']['baseCost'] != expected


def test_no_document_history_and_pdf(backend):
    pytest.importorskip('be1_agent')
    pdf = pytest.importorskip('pypdf')
    c, _ = backend
    headers = member(c, 'tenant')
    result = c.post(QUOTE, headers=headers, json=TENANT).json()
    entry = dict(id=str(uuid4()), runKey=3, sequenceNumber=1, title='이용요금 분석', memo='',
                 analysisRequest='', timeframe='all', focusArea='all', aidcSpecs=TENANT, documents=[],
                 result=result, createdAt='2026-12-16T00:01:02Z')
    url='/v1/dashboard-history/'+entry['id']
    assert c.put(url+'/revisions/1',headers=headers,json={'entry':entry}).status_code==201
    assert c.get(url,headers=headers).json()['snapshot']['entry']==entry
    report=c.get(url+'/report.pdf', headers=headers)
    text=''.join(p.extract_text() for p in pdf.PdfReader(io.BytesIO(report.content)).pages)
    assert '목표 마진율' in text and '계산 미반영' not in text
    assert f"{result['usageQuote']['totalFee']:,}" in text
    entry['result']['usageQuote']['totalFee']=1
    assert c.put(url+'/revisions/2',headers=headers,json={'entry':entry}).status_code==422


def test_operator_preview_and_rejected_role(backend):
    pytest.importorskip('be1_agent')
    import json
    c, _ = backend
    def preview(headers, specs):
        return c.post('/v1/intake/preview', headers=headers, data={'specs':json.dumps(specs)},
                      files={'files':('test.csv','기간,전력료\n2026-10,10000\n'.encode())})
    system = {key: SPECS[key] for key in ('gpuSystemType', 'gpuCount')}
    # 목록이 있으면 첫 행은 기존 대표 필드와 일치해야 한다.
    incompatible = dict(SPECS, gpuSystems=[system, dict(system, gpuSystemType='3_NVIDIA DGX GB200')])
    assert preview({}, incompatible).status_code == 422
    assert c.post(QUOTE, headers=guest(c, 'tenant'), json=dict(incompatible, marginRate='20')).status_code == 422
    assert preview({}, {'gpuSystems': [system]}).status_code == 422
    assert preview({}, {**SPECS, 'gpuSystems': [system]}).status_code == 201
    assert preview({}, {}).status_code == 201
    for rows in ([system, system], [dict(system, gpuCount='999')], 'bad', [None]):
        assert preview({}, {**SPECS, 'gpuSystems': rows}).status_code == 422
    assert preview({}, TENANT).status_code == 422
    assert preview(guest(c,'tenant'),SPECS).status_code==403
    for provider in (member,guest):
        operator=provider(c,'operator')
        assert preview(operator, incompatible).status_code == 422
        assert preview(operator,TENANT).status_code==422
        assert preview(operator,{**SPECS,'gpuSystems':[{},{}]}).status_code==422
        response = preview(operator,SPECS)
        assert response.status_code==201,response.text
        assert len(response.json()['items'])==25


def test_single_system_list_survives_quote_and_save(backend):
    pytest.importorskip('be1_agent')
    c, _ = backend
    headers = member(c, 'tenant')
    system = {k:TENANT[k] for k in ('gpuSystemType','gpuCount')}
    priced = c.post(QUOTE, headers=headers, json={**TENANT,'gpuSystems':[system]})
    assert priced.status_code == 200
    specs = {**TENANT,'gpuSystems':[{'id':'sys-1', **system}]}
    entry = dict(id=str(uuid4()), runKey=8, sequenceNumber=1, title='이용요금', memo='',
                 analysisRequest='', timeframe='all', focusArea='all', aidcSpecs=specs, documents=[],
                 result=priced.json(), createdAt='2026-12-16T00:01:02Z')
    url='/v1/dashboard-history/'+entry['id']+'/revisions/'
    assert c.put(url+'1',headers=headers,json={'entry':entry}).status_code == 201
    specs['gpuSystems'][0]['gpuCount']='15'
    assert c.put(url+'2',headers=headers,json={'entry':entry}).status_code == 422


def test_firebase_identity_and_history(tmp_path, monkeypatch):
    """실제 서명 검증은 실행하고 외부 인증서와 Firestore HTTP 응답만 대체한다."""
    import json
    from types import SimpleNamespace
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from google.auth import crypt, jwt
    from be2_backend import firebase_identity as identity

    pytest.importorskip('be1_agent')
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    signer = crypt.RSASigner(key, 'test')
    public = key.public_key().public_bytes(serialization.Encoding.PEM,
                                          serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    certs = SimpleNamespace(status=200, data=json.dumps({'test': public}).encode())
    monkeypatch.setattr(identity, '_certificate_request', lambda *a, **kw: certs)
    project = 'demo-test'
    now = int(time.time())

    def headers(uid='user1', **overrides):
        payload = dict(sub=uid, iat=now, exp=now+600, auth_time=now, aud=project,
                       iss='https://securetoken.google.com/' + project)
        return {'Authorization': 'Bearer ' + jwt.encode(signer, {**payload, **overrides}).decode()}

    def profile(url, **kwargs):
        assert '/projects/demo-test/databases/team-db/documents/users/' in url
        assert kwargs['headers']['Authorization'].startswith('Bearer ')
        uid = url.split('/')[-1]
        role = 'operator' if uid == 'operator' else 'tenant'
        return SimpleNamespace(status_code=200, json=lambda: {'fields': {
            'uid': {'stringValue': uid}, 'accountType': {'stringValue': role}}})

    monkeypatch.setattr(identity.requests, 'get', profile)
    database = Database(f'sqlite:///{tmp_path / "firebase.db"}')
    database.migrate()
    config = Settings(database_url=database.url, inline_worker=False, _env_file=None,
                      firebase_project_id=project, firestore_database_id='team-db')
    with TestClient(create_app(config, database)) as c:
        for invalid in [headers(aud='other'), headers(iss='other'), headers(exp=now-100),
                        {'Authorization':'Bearer invalid.token.value'}]:
            assert c.post(QUOTE, headers=invalid, json=TENANT).status_code == 401
        assert c.post('/v1/auth/login', json={'username':'foo','password':'example123'}).status_code == 409
        assert c.post(QUOTE, headers=headers('operator'), json=TENANT).status_code == 403
        assert c.post(QUOTE, headers=guest(c,'tenant'), json=TENANT).status_code == 200
        member_headers = headers()
        assert c.get('/v1/auth/me', headers=member_headers).json()['accountType'] == 'tenant'
        result = c.post(QUOTE, headers=member_headers, json=TENANT)
        assert result.status_code == 200, result.text
        entry = dict(id=str(uuid4()), runKey=8, sequenceNumber=1, title='이용요금', memo='',
                     analysisRequest='', timeframe='all', focusArea='all', aidcSpecs=TENANT, documents=[],
                     result=result.json(), createdAt='2026-12-19T00:01:02Z')
        url = '/v1/dashboard-history'
        assert c.put(url+'/'+entry['id']+'/revisions/1', headers=member_headers, json={'entry':entry}).status_code == 201
        assert len(c.get(url, headers=headers(exp=now+900)).json()) == 1
        assert c.get(url, headers=headers('user2')).json() == []
        monkeypatch.setattr(identity.requests, 'get', lambda *a, **kw: SimpleNamespace(status_code=503))
        assert c.post(QUOTE, headers=member_headers, json=TENANT).status_code == 503


@pytest.mark.parametrize('first,second', [
    ('1_NVIDIA DGX H100', '7_OEM HGX H100'),
    ('3_NVIDIA DGX GB200', '5_NVIDIA DGX GB200 NVL72'),
])
def test_operator_same_cooling_systems(backend, first, second):
    pytest.importorskip('be1_agent')
    import json
    from be1_agent.aidc_model import compute
    from be2_backend.usage import OperatorConditions
    c, _ = backend
    headers = guest(c, 'operator')
    a = dict(gpuSystemType=first, gpuCount='12')
    b = dict(gpuSystemType=second, gpuCount='2')

    def model(*rows):
        specs = dict(SPECS, **rows[0], gpuSystems=list(rows))
        response = c.post('/v1/intake/preview', headers=headers, data={'specs': json.dumps(specs)},
                          files={'files': ('test.csv', '기간,전력료\n2026-10,10000\n'.encode())})
        assert response.status_code == 201, response.text
        return compute(OperatorConditions.model_validate(specs).model_inputs())

    single = model(a)
    fleet = model(a, b)
    assert fleet.monthly[2] == single.monthly[2]
    assert fleet.monthly == model(b, a).monthly
    assert fleet.intermediate['gpu_capex_krw'] > single.intermediate['gpu_capex_krw']
    assert model(a, dict(b, gpuCount='3')).intermediate['gpu_capex_krw'] > fleet.intermediate['gpu_capex_krw']


@pytest.mark.parametrize('provider', [member, guest])
def test_tenant_one_model_multiple_units(backend, provider):
    pytest.importorskip('be1_agent')
    c, _ = backend
    headers = provider(c, 'tenant')
    a = dict(gpuSystemType=TENANT['gpuSystemType'], gpuCount='12')
    b = dict(gpuSystemType='7_OEM HGX H100', gpuCount='2')
    result = c.post(QUOTE, headers=headers, json=dict(TENANT, gpuSystems=[a]))
    assert result.status_code == 200
    assert result.json() == c.post(QUOTE, headers=headers, json=TENANT).json()
    assert c.post(QUOTE, headers=headers, json=dict(TENANT, gpuSystems=[a, b])).status_code == 422
    if provider is guest:
        return
    specs = dict(TENANT, gpuSystems=[dict(a, id='a')])
    entry = dict(id=str(uuid4()), runKey=3, sequenceNumber=1, title='단일 모델', memo='',
                 analysisRequest='', timeframe='all', focusArea='all', aidcSpecs=specs, documents=[],
                 result=result.json(), createdAt='2026-12-19T00:01:02Z')
    url = '/v1/dashboard-history/' + entry['id']
    assert c.put(url+'/revisions/1', headers=headers, json={'entry': entry}).status_code == 201
    assert c.get(url, headers=headers).json()['snapshot']['entry'] == entry
    specs['gpuSystems'].append(dict(b, id='b'))
    assert c.put(url+'/revisions/2', headers=headers, json={'entry': entry}).status_code == 422


def test_final_gpu_catalog_through_quote_api(backend):
    params = pytest.importorskip('be1_agent.aidc_model.params')
    c, _ = backend
    headers = guest(c, 'tenant')
    for gpu in params.GPU_SYSTEMS:
        response = c.post(QUOTE, headers=headers, json={**TENANT, 'gpuSystemType': gpu.name})
        assert response.status_code == 200, response.text
        assert response.json()['usageQuote']['baseCost'] > 0
    for removed in ('7_NVIDIA DGX Vera Rubin', '9_OEM HGX H100'):
        assert c.post(QUOTE, headers=headers, json={**TENANT, 'gpuSystemType': removed}).status_code == 422


def test_three_year_tenant_uses_only_36_months_of_five_year_depreciation(backend):
    model = pytest.importorskip('be1_agent.aidc_model')
    from datetime import date
    c, _ = backend
    headers = guest(c, 'tenant')
    response = c.post(QUOTE, headers=headers, json={**TENANT, 'usageDuration': '36개월', 'marginRate': '0'})
    assert response.status_code == 200, response.text
    result = model.compute(model.ModelInputs(date(2026,10,1), 36, 1, 12, 2, 10))
    start = result.month_index(date(2026,10,1))
    asset = sum(result.intermediate[k] for k in ('gpu_capex_krw','storage_capex_krw','ainw_capex_krw'))
    other_costs = sum(sum(values[start:start+36]) for key, values in result.monthly.items() if key != 6)
    quote = response.json()['usageQuote']
    assert quote['usageMonths'] == 36
    assert quote['baseCost'] == round(other_costs + asset * .6)


def test_operator_depreciation_choice_and_tenant_isolation(backend):
    import json
    c, _ = backend
    headers = guest(c, 'operator')
    for years in (3,4,5,2):
        r = c.post('/v1/intake/preview', headers=headers,
                   data={'specs':json.dumps({**SPECS, 'usageDuration':'36개월','gpuDepreciationYears':years})},
                   files={'files':('test.csv','기간,전력료\n2026-10,10000\n'.encode())})
        if years == 2:
            assert r.status_code == 422
        else:
            assert r.status_code == 201, r.text
            d = r.json()['gpu_depreciation']
            assert d['years'] == years and d['remaining_months'] == (years-3)*12
    assert c.post(QUOTE,headers=guest(c,'tenant'),json={**TENANT,'gpuDepreciationYears':3}).status_code == 422


def test_virtual_centers(backend):
    c, _ = backend
    centers = {a['id']: a for a in c.get('/v1/usage/centers').json()}
    assert set(centers) == {'A', 'B'}
    for center in centers.values():
        assert [item['id'] for item in center['costAssumptions']] == list(range(1, 26))
        assert center['costAssumptions'][0]['parameters']['basicKrwPerKwMonth'] == 8190
        assert center['costAssumptions'][3]['parameters']['residents'] == 100
    assert centers['A']['costAssumptions'][8]['parameters']['krwPerItMw'] == 0
    assert centers['B']['costAssumptions'][8]['parameters']['krwPerItMw'] == 2_500_000_000
    assert centers['A']['costAssumptions'][4] == centers['B']['costAssumptions'][4]
    assert [g['id'] for g in centers['A']['gpuSystems']] == [1, 2, 7, 8]
    assert [g['id'] for g in centers['B']['gpuSystems']] == [3, 4, 5, 6, 9, 10, 11, 12]
    assert centers['A']['itCapacityMw'] == centers['B']['itCapacityMw'] == 33
    headers = guest(c, 'tenant')
    a = c.post(QUOTE, headers=headers, json={**TENANT,'dataCenterId':'A'})
    assert a.status_code == 200, a.text
    assert a.json()['usageQuote']['dataCenterId'] == 'A'
    assert a.json()['usageQuote']['requestedItKw'] == 148
    for tier in centers['A']['storageTiers']:
        assert c.post(QUOTE, headers=headers, json={**TENANT,'dataCenterId':'A','storageCapacity':tier['name']}).status_code == 200
    b_specs = {**TENANT, 'dataCenterId':'B','gpuSystemType':'5_NVIDIA DGX GB200 NVL72'}
    b = c.post(QUOTE, headers=headers, json=b_specs)
    assert b.status_code == 200, b.text
    assert b.json()['usageQuote']['dataCenterId'] == 'B'
    assert b.json()['usageQuote']['requestedItKw'] == 1945
    for invalid in ({'dataCenterId':'B'}, {'dataCenterId':'X'}, {'dataCenterId':'A','gpuCount':'2697'}):
        r = c.post(QUOTE, headers=headers, json={**TENANT, **invalid})
        assert r.status_code == 422, r.text
    assert c.post(QUOTE, headers=headers, json={**TENANT,'dataCenterId':'A','gpuCount':'2696'}).status_code == 200
    # Fixed center also survives the member history round trip.
    headers = member(c,'tenant')
    r = c.post(QUOTE, headers=headers, json=b_specs)
    entry = dict(id=str(uuid4()), runKey=3, sequenceNumber=1, title='B센터', memo='',
                 analysisRequest='', timeframe='all', focusArea='all', aidcSpecs=b_specs,
                 documents=[], result=r.json(), createdAt='2026-12-16T00:01:02Z')
    url='/v1/dashboard-history/'+entry['id']
    saved=c.put(url+'/revisions/1',headers=headers,json={'entry':entry})
    assert saved.status_code == 201, saved.text
    assert c.get(url,headers=headers).json()['snapshot']['entry']['aidcSpecs']['dataCenterId']=='B'
