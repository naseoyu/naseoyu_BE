from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import re
import shutil
import subprocess
from threading import Barrier
from uuid import uuid4
from xml.etree import ElementTree

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from be2_backend import migrations
from be2_backend.api import create_app
from be2_backend.config import Settings
from be2_backend.db import DashboardRevision, Database, Run


@pytest.fixture
def backend(tmp_path):
    db = Database(f'sqlite:///{tmp_path / "dashboard.db"}')
    db.migrate()
    settings = Settings(database_url=db.url, inline_worker=False, _env_file=None)
    with TestClient(create_app(settings, db)) as client:
        yield client, db


def example():
    timestamp = '2026-12-01T10:00:00Z'
    return {'entry': {
        'id': 'hist-24-1', 'runKey': 24, 'sequenceNumber': 1,
        'title': '전력 비용 검토', 'memo': '', 'analysisRequest': '기간별 비교',
        'timeframe': '3y', 'focusArea': 'power', 'isAdditional': False,
        'aidcSpecs': {'commencementDate': '', 'usageDuration': '', 'gpuSystemType': '',
                      'storageCapacity': '512 TB', 'diaBandwidth': '100 Gbps'},
        'documents': [{'id': 'doc-1', 'name': '예시 서류', 'sourceType': 'preset_sample',
                       'sizeBytes': 100, 'pageCount': 1, 'uploadedAt': timestamp}],
        'result': None, 'createdAt': timestamp,
    }}


def make_url():
    return '/v1/dashboard-history/' + str(uuid4())


def test_isolated_revisions_retry_and_fresh_database_connection(backend):
    client, db = backend
    url, other = make_url(), make_url()
    body = example()
    edited = {**body, 'edits': {'cells': {'25': {'y0': 0, 'yPlus2': 7685}}}}
    assert client.put(url+'/revisions/2', json=edited).status_code == 409
    assert client.get(url+'/report.pdf').status_code == 404
    response = client.put(url+'/revisions/1', json=body)
    assert response.status_code == 201 and response.json()['snapshot'] == body
    assert client.put(url+'/revisions/1', json=body).status_code == 200
    assert client.put(url+'/revisions/2', json=edited).status_code == 201
    assert client.put(url+'/revisions/2', json=body).status_code == 409
    assert client.put(other+'/revisions/1', json=body).status_code == 201
    assert client.get(other).json()['snapshot'] == body
    assert client.get(url+'?revision=1').json()['snapshot'] == body
    assert client.get(url+'?revision=3').status_code == 404
    assert client.get(url).headers['cache-control'] == 'no-store'
    wrong = deepcopy(edited)
    wrong['entry']['runKey'] += 1
    assert client.put(url+'/revisions/3', json=wrong).status_code == 409

    reopened = Database(db.url)
    with TestClient(create_app(Settings(database_url=db.url, inline_worker=False), reopened)) as fresh:
        assert fresh.get(url).json()['snapshot'] == edited
    with db.session() as session:
        assert session.scalar(select(func.count()).select_from(Run)) == 0


def test_two_writers_preserve_winning_revision(backend):
    client, _ = backend
    url = make_url()
    barrier = Barrier(2)

    def write(value):
        body = example()
        body['edits'] = {'cells': {'1': {'y0': value}}}
        barrier.wait(timeout=5)
        return client.put(url+'/revisions/1', json=body).status_code, value

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = sorted(pool.map(write, [17, 22]))
    assert [code for code, _ in outcomes] == [201, 409]
    assert client.get(url).json()['snapshot']['edits']['cells']['1']['y0'] == outcomes[0][1]


@pytest.mark.parametrize('edits', [
    {'cells': {'26': {'y0': 3}}},
    {'cells': {'1': {'y5': 3}}},
    {'cells': {'1': {'y0': -1}}},
    {'cells': {'1': {'y0': None}}},
    {'cells': {'1': {'y0': 1.5}}},
    {'cells': {'1': {'y0': 2**53}}},
    {'cells': {'1': {}}},
    {'periods': [{'key': 'y0', 'label': 'Y', 'startDate': '2026-05-31',
                  'endDate': '2026-05-01', 'months': 1}]},
    {'periods': [{'key': 'y0', 'label': 'Y', 'startDate': '2026-05-01',
                  'endDate': '2026-05-31', 'months': 61}]},
    {'periods': [{'key': 'y0', 'label': 'Y', 'startDate': '2026-05-01',
                  'endDate': '2026-05-31', 'months': 1}]*2},
])
def test_bad_forecast_edits_are_not_saved(backend, edits):
    client, _ = backend
    url = make_url()
    r = client.put(url+'/revisions/1', json={**example(), 'edits': edits})
    assert r.status_code == 422 and client.get(url).status_code == 404


def test_reject_document_bytes_and_forged_worker_output(backend):
    client, db = backend
    url, body = make_url(), example()
    body['entry']['documents'][0]['base64Data'] = 'private-data-must-not-appear'
    error = client.put(url+'/revisions/1', json=body)
    assert error.status_code == 422 and 'private-data-must-not-appear' not in error.text
    del body['entry']['documents'][0]['base64Data']
    body['entry']['result'] = {'state': 'completed', 'is_mock': False}
    assert client.put(url+'/revisions/1', json=body).status_code == 422
    with db.session() as session:
        assert session.scalar(select(func.count()).select_from(DashboardRevision)) == 0


def forecast_result(extracted):
    keys = ['yMinus1', 'y0', 'yPlus1', 'yPlus2', 'yPlus3', 'yPlus4']
    return {
        'appliedScopeLabel': '전체 기간', 'executiveSummary': '문서별 검토 요약',
        'keyMetrics': [{'label': '비교', 'value': 'A & B', 'context': '<표>'}],
        'highlightedItemNumbers': [1], 'itemInsights': [], 'documentInsights': [],
        'recommendations': [], 'modelUsed': 'offline-fixture',
        'forecast25Data': {'hasExtractedForecast': extracted, 'periods': [
            {'key': k, 'label': k, 'startDate': f'{2026+i}-01-01',
             'endDate': f'{2026+i}-12-31', 'months': 12} for i, k in enumerate(keys)],
            'matrix': {str(n): dict.fromkeys(keys, 123456789) for n in range(1, 26)}},
    }


def test_pdf_is_a_real_versioned_attachment(backend):
    client, _ = backend
    url = make_url()
    client.put(url+'/revisions/1', json=example()).raise_for_status()
    pdf = client.get(url+'/report.pdf?revision=1')
    assert pdf.status_code == 200 and pdf.content.startswith(b'%PDF-')
    assert pdf.headers['content-type'] == 'application/pdf'
    assert 'r1.pdf' in pdf.headers['content-disposition']
    assert pdf.headers['cache-control'] == 'no-store'


def test_documented_history_error_responses(backend):
    client, _ = backend
    url = make_url()
    schema = client.get('/openapi.json').json()
    base = '/v1/dashboard-history/{history_id}'
    put = schema['paths'][base+'/revisions/{revision}']['put']['responses']
    assert set(put) == {'200', '201', '409', '413', '422'}
    for endpoint in (base, base+'/report.pdf'):
        assert '404' in schema['paths'][endpoint]['get']['responses']
    error = client.put(url+'/revisions/1', json={}).json()
    assert put['422']['content']['application/json']['schema']['$ref'].endswith('/HistoryValidationError')
    assert set(error['detail'][0]) == set(schema['components']['schemas']['InputIssue']['required'])


@pytest.mark.skipif(not shutil.which('pdftotext'), reason='requires Poppler')
@pytest.mark.parametrize('extracted', [None, False, True])
def test_report_labels_source_and_prints_only_available_values(backend, extracted):
    client, _ = backend
    body, url = example(), make_url()
    if extracted is not None:
        body['entry']['result'] = forecast_result(extracted)
    client.put(url+'/revisions/1', json=body).raise_for_status()
    body['edits'] = {'cells': {'1': {'y0': 0, 'yPlus1': 7777}}}
    client.put(url+'/revisions/2', json=body).raise_for_status()

    def pdf_text(revision):
        response = client.get(url+'/report.pdf', params={'revision': revision})
        response.raise_for_status()
        return subprocess.run(['pdftotext', '-layout', '-', '-'], input=response.content,
                              capture_output=True, check=True, timeout=10).stdout.decode()

    before, after = pdf_text(1), pdf_text(2)
    assert '7,777' not in before and re.search(r'7,777\s*\*', after) and re.search(r'\b0\s*\*', after)
    assert '전력 비용 검토' in after and '2026-12-01 19:00 KST' in after
    assert ('123,456,789' in after) is (extracted is True)
    assert ('실시간 분석 요약이 생성되지 않았습니다' in after) is (extracted is None)
    assert ('예시 데이터' in after) is (extracted is not True)
    if extracted is not None:
        assert '<표>' in after and 'A & B' in after


@pytest.mark.skipif(not shutil.which('pdftotext'), reason='requires Poppler')
def test_adjacent_large_won_amounts_do_not_overlap_in_pdf(backend):
    client, _ = backend
    body, url = example(), make_url()
    keys = ['yMinus1', 'y0', 'yPlus1', 'yPlus2', 'yPlus3', 'yPlus4']
    body['edits'] = {'cells': {'1': dict.fromkeys(keys, 2**53-1)}}
    client.put(url+'/revisions/1', json=body).raise_for_status()
    pdf = client.get(url+'/report.pdf').content
    bbox = subprocess.run(['pdftotext', '-bbox', '-', '-'], input=pdf, capture_output=True,
                          check=True, timeout=10).stdout
    words = ElementTree.fromstring(bbox).findall('.//{*}word')
    amounts = [w for w in words if '9,007,199,254,740,991' in (w.text or '')]
    assert len(amounts) == 6
    for previous, following in zip(amounts, amounts[1:]):
        assert float(following.get('xMin')) - float(previous.get('xMax')) >= 6


def test_upgrade_keeps_previous_data(tmp_path):
    db = Database(f'sqlite:///{tmp_path / "older.db"}')
    config = Config()
    config.set_main_option('script_location', str(next(iter(migrations.__path__))))
    with db.engine.begin() as connection:
        config.attributes['connection'] = connection
        command.upgrade(config, 'be2_0002')
        connection.exec_driver_sql("INSERT INTO scenarios VALUES ('existing', 1, '보존', 0)")
    db.migrate()
    db.check_schema()
    with db.engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT name FROM scenarios WHERE id='existing'").scalar_one() == '보존'
    db.engine.dispose()
