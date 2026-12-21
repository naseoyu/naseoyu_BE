"""Local integration of the two FE usage profiles. BE1 owns the cost model."""
from dataclasses import replace
from decimal import Decimal, ROUND_HALF_UP
import json
import re
import secrets
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import Field, StrictInt, ValidationError
from sqlalchemy import delete

from .accounts import AccountType, SESSION_SECONDS, bearer, token_digest, unauthorized
from .db import Account, AccountSession, GuestProfile
from .domain import Model, UsageQuote
from .dashboard import FrontendResult, KeyMetric


class GuestChoice(Model):
    accountType: AccountType


class GuestToken(GuestChoice):
    access_token: str
    expiresAt: float


class SystemChoice(Model):
    gpuSystemType: str = Field(max_length=100)
    gpuCount: str | StrictInt


def validate_systems(rows):
    from be1_agent.aidc_model import params
    available = {g.name: g.cooling for g in params.GPU_SYSTEMS}
    cooling = set()
    for row in rows:
        if row.gpuSystemType not in available or not re.fullmatch(r'[1-9][0-9]{0,8}', str(row.gpuCount)):
            raise ValueError('각 모델을 한 번씩 선택하고 양의 정수 수량을 입력하세요.')
        cooling.add(available.pop(row.gpuSystemType))
    if len(cooling) > 1:
        raise ValueError('냉각 방식이 같은 GPU System만 함께 계산할 수 있습니다.')


class Conditions(SystemChoice):
    commencementDate: str = Field(pattern=r'^[0-9]{4}-[0-9]{2}-01$')
    usageDuration: str = Field(max_length=30)
    storageCapacity: Literal['최소형 PoC/추론중심 스토리지 필요량',
                             '표준형 권장 스토리지 필요량', '대규모 학습량 스토리지 필요량',
                             '대규모 학습형 스토리지 필요량']
    diaBandwidth: str = Field(max_length=40)
    gpuSystems: list[SystemChoice] | None = Field(default=None, max_length=12)

    def model_inputs(self):
        # 기존 단일 필드는 목록의 첫 행과 일치해야 한다.
        from be1_agent.aidc_model import params
        from be1_agent.intake.specs import parse_specs

        if self.gpuSystemType not in {gpu.name for gpu in params.GPU_SYSTEMS}:
            raise ValueError('GPU System 종류를 다시 선택하세요.')
        if not re.fullmatch(r'[1-9][0-9]{0,8}', str(self.gpuCount)):
            raise ValueError('GPU System 개수는 양의 정수여야 합니다.')
        if self.gpuSystems:
            validate_systems(self.gpuSystems)
            first = self.gpuSystems[0]
            if first.gpuSystemType != self.gpuSystemType or str(first.gpuCount) != str(self.gpuCount):
                raise ValueError('GPU System 종류와 개수가 목록과 일치하지 않습니다.')
        duration = re.fullmatch(r'(?:([1-5])년\s*\(([1-9][0-9]?)개월\)|([1-9][0-9]?)(?:개월)?)',
                                self.usageDuration)
        if not duration or (duration[1] and int(duration[1]) * 12 != int(duration[2])):
            raise ValueError('사용 기간은 1~60개월로 입력하세요.')
        if not re.fullmatch(r'[0-9]{1,6}(?:\.[0-9]{1,6})?\s*(?:[mgt](?:bps)?)?', self.diaBandwidth, re.I):
            raise ValueError('DIA 대역폭을 숫자와 단위로 입력하세요. 예시 100 Gbps')
        parsed = parse_specs(self.model_dump(exclude_none=True))
        if parsed.problems:
            raise ValueError('사용 시점, GPU 수량 또는 전용회선 대역폭이 올바르지 않습니다.')
        inputs = parsed.model_inputs()
        inputs.validate()
        return inputs


class OperatorConditions(Conditions):
    gpuDepreciationYears: Literal[3, 4, 5] = 5
    datacenterName: str | None = Field(default=None, max_length=100)


class TenantConditions(Conditions):
    # 구버전 FE/이력과의 호환성: 신규 FE는 A 또는 B를 반드시 전송.
    dataCenterId: Literal["A", "B"] | None = None
    # 회원·게스트 견적과 신규 이력은 모델 한 종류만 허용한다. 동일 모델 수량은 gpuCount로 지정한다.
    gpuSystems: list[SystemChoice] | None = Field(default=None, max_length=1)
    marginRate: str = Field(pattern=r'^[0-9]{1,3}(\.[0-9]{1,4})?$')


def estimate_usage(body: TenantConditions) -> UsageQuote:
    """Use only requested service months. FE defines margin as a markup on cost."""
    from be1_agent.aidc_model import compute, params
    inputs = body.model_inputs()
    if body.dataCenterId is not None:
        inputs = replace(inputs, center_id=body.dataCenterId)
    result = compute(inputs)
    start = result.month_index(inputs.commencement_date)
    stop = start + inputs.usage_months
    if start < 0 or stop > len(result.month_starts):
        raise ValueError('요청한 기간이 계산 가능한 모델 범위를 벗어났습니다.')
    # The model returns a monthly series per PL item, including depreciation.
    # Adding equipment investment here would count the same cost twice.
    from be1_agent.intake.catalog import ITEMS
    # 원 단위 반올림 잔차는 누계 차분으로 처리해 25개 행의 합과 견적 원가를 일치시킨다.
    cost = Decimal(0)
    lines = []
    previous = 0
    for item in ITEMS:
        cost += sum(Decimal(str(v)) for v in result.monthly[item.number][start:stop])
        rounded = int(cost.quantize(Decimal('1'), rounding=ROUND_HALF_UP))
        lines.append(dict(label=item.label, amount=rounded-previous))
        previous = rounded
    base = int(cost.quantize(Decimal('1'), rounding=ROUND_HALF_UP))
    markup = int((base * Decimal(body.marginRate) / 100).quantize(Decimal('1'), rounding=ROUND_HALF_UP))
    total = base + markup
    if total > 2**53 - 1:
        raise ValueError('예상 이용요금이 화면에서 정확히 표시할 수 있는 범위를 초과합니다.')
    average = int((Decimal(total) / inputs.usage_months).quantize(Decimal('1'), rounding=ROUND_HALF_UP))
    center_fields = {}
    if body.dataCenterId is not None:
        from be1_agent.aidc_model.centers import CENTERS
        center = CENTERS[body.dataCenterId]
        center_fields = dict(dataCenterId=center.id, dataCenterName=center.name,
                             cooling=center.cooling, centerItCapacityMw=center.it_mw,
                             centerUtilityMw=center.utility_mw,
                             requestedItKw=result.intermediate['it_kw_total'],
                             allocatedShare=result.intermediate['share_a'])
    return UsageQuote(costItems=lines, accountType='tenant', currency='KRW', usageMonths=inputs.usage_months, marginRate=body.marginRate,
                      baseCost=base, markup=markup, totalFee=total, averageMonthlyFee=average,
                      systemUnit=' / '.join(params.GPU_SYSTEMS[i - 1].unit for i, _ in inputs.systems),
                      fxKrwPerUsd=inputs.fx_krw_per_usd, utilization=inputs.utilization, **center_fields)


def usage_result(body: TenantConditions) -> FrontendResult:
    try:
        quote = estimate_usage(body)
    except ModuleNotFoundError as exc:
        raise HTTPException(503, 'BE1 계산 엔진을 사용할 수 없습니다.') from exc
    systems = ' + '.join(f'{r.gpuSystemType} 시스템 {r.gpuCount}개' for r in body.gpuSystems or [body])
    summary = (f'{systems} 기준, {quote.usageMonths}개월 예상 이용요금은 '
               f'{quote.totalFee:,}원입니다. 사용 기간의 원가에 {quote.marginRate}%를 더했습니다. '
               f'시스템 구성은 {quote.systemUnit}입니다. '
               f'모델 가정은 환율 {quote.fxKrwPerUsd:,.0f}원/USD, 가동률 {quote.utilization:.0%}입니다. '
               '실제 계약 요금과 다를 수 있습니다.')
    if quote.dataCenterId is not None:
        summary = f"{quote.dataCenterName} (IT {quote.centerItCapacityMw}MW / 수전 {quote.centerUtilityMw}MW) · " + summary
    if len(body.gpuSystems or []) > 1:
        summary += ' 동일 센터·기간·회선 기준이며 혼합 냉각 시 액체냉각 공사 일정과 전력 비중을 적용한 추정치입니다.'
    metrics = [('예상 이용요금', quote.totalFee, '전체 사용 기간'),
               ('월평균 이용요금', quote.averageMonthlyFee, '기간 총액 ÷ 사용 개월 수'),
               ('기준 원가', quote.baseCost, '사용 월의 25개 원가 항목 합계'),
               ('마진 금액', quote.markup, f'원가의 {quote.marginRate}%')]
    return FrontendResult(appliedScopeLabel='GPU·데이터센터 이용요금', executiveSummary=summary,
                          usageQuote=quote, modelUsed='BE1 AIDC · 원가 가산 방식 v3 (최종 GPU·상각 5년·환율 1300·보험/세금 0%·기타 인상 3%)',
                          keyMetrics=[KeyMetric(label=name, value=f'{value:,}원', context=note)
                                      for name, value, note in metrics],
                          highlightedItemNumbers=[], itemInsights=[], documentInsights=[], recommendations=[])


def validate_saved_quote(entry, account_type):
    if not entry.result or entry.result.usageQuote is None:
        return
    if account_type != 'tenant' or entry.documents:
        raise HTTPException(422, '이용요금 이력은 이용자 계정에서 서류 없이 저장하세요.')
    fields = entry.aidcSpecs.model_dump(include=set(TenantConditions.model_fields), exclude_none=True)
    # History adds row IDs and display labels. Compare only engine inputs, just like the FE request.
    if entry.aidcSpecs.gpuSystems:
        fields['gpuSystems'] = [
            row.model_dump(include=set(SystemChoice.model_fields)) for row in entry.aidcSpecs.gpuSystems
        ]
    try:
        body = TenantConditions.model_validate(fields)
    except ValidationError as exc:
        raise HTTPException(422, '이용요금 입력 조건을 확인하세요.') from exc
    expected = usage_result(body)
    if entry.result.usageQuote.costItems is None:
        expected.usageQuote.costItems = None  # 이전 버전 이력의 선택 필드 생략 허용
    if expected != entry.result:
        raise HTTPException(422, '저장할 이용요금이 입력 조건과 일치하지 않습니다.')


def validate_legacy_preview(raw):
    # 인증 없는 기존 요청도 다중 시스템을 넘기면 전체 모델과 수량을 검사한다.
    try:
        specs = json.loads(raw or '{}')
    except (ValueError, TypeError):
        return  # 잘못된 JSON은 기존 BE1의 INVALID_SPECS 응답을 유지한다.
    if not isinstance(specs, dict):
        return
    if specs.get('marginRate') not in (None, ''):
        raise HTTPException(422, '이용 요금은 POST /v1/usage/quote에서 계산하세요.')
    systems = specs.get('gpuSystems')
    if systems is None or systems == []:
        return
    if not isinstance(systems, list) or len(systems) > 12 or not isinstance(systems[0], dict):
        raise HTTPException(422, 'GPU System 목록을 확인하세요.')
    if len(systems) > 1:
        try:
            validate_systems([SystemChoice.model_validate(r) for r in systems])
        except ValueError as exc:
            raise HTTPException(422, 'GPU System 종류와 수량을 확인하세요.') from exc
    row = systems[0]
    aliases = ('gpuSystemIndex', 'gpu_system_index', 'gpu_system', 'gpu_count', 'gpuSystemCount')
    if (any(key in specs for key in aliases)
            or not any(row.get(key) is not None for key in ('gpuSystemType', 'gpuCount'))
            or any(str(row.get(key)) != str(specs.get(key)) for key in ('gpuSystemType', 'gpuCount'))):
        raise HTTPException(422, 'GPU System 목록 첫 행을 대표 입력 필드와 일치시켜 주세요.')


def usage_routes(database, firebase_member, firebase_enabled):
    routes = APIRouter(prefix='/v1/usage', tags=['analysis profiles'])

    def profile(credentials):
        if not credentials:
            raise unauthorized()
        # 로그인한 회원의 ID 토큰 검증이 실패해도 게스트로 강등하지 않는다.
        if '.' in credentials.credentials:
            return firebase_member(credentials.credentials).account_type
        digest = token_digest(credentials.credentials)
        with database.session() as db:
            guest = db.get(GuestProfile, digest)
            if guest and guest.expires_at > time.time():
                return guest.account_type
            if firebase_enabled:
                raise unauthorized()
            member = db.get(AccountSession, digest)
            if not member or member.expires_at <= time.time():
                raise unauthorized()
            account = db.get(Account, member.username)
            if not account or not account.account_type:
                raise HTTPException(409, '로그인할 때 이용 유형을 선택해 주세요.')
            return account.account_type

    @routes.get('/centers')
    def centers():
        try:
            from be1_agent.aidc_model.centers import CENTERS
        except ModuleNotFoundError as exc:
            raise HTTPException(503, 'BE1 가상 센터 모델을 사용할 수 없습니다.') from exc
        return [center.public() for center in CENTERS.values()]

    @routes.post('/guests', status_code=201)
    def guest(body: GuestChoice, response: Response) -> GuestToken:
        token = secrets.token_urlsafe(32)
        now = time.time()
        with database.session() as db:
            db.execute(delete(GuestProfile).where(GuestProfile.expires_at <= now))
            db.add(GuestProfile(digest=token_digest(token), account_type=body.accountType,
                                expires_at=now + SESSION_SECONDS))
            db.commit()
        response.headers['Cache-Control'] = 'no-store'
        return GuestToken(accountType=body.accountType, access_token=token, expiresAt=now + SESSION_SECONDS)

    @routes.get('/profile')
    def current_profile(response: Response, credentials: HTTPAuthorizationCredentials = Depends(bearer)) -> GuestChoice:
        response.headers['Cache-Control'] = 'no-store'
        return GuestChoice(accountType=profile(credentials))

    @routes.post('/quote', response_model_exclude_unset=True)
    def quote(body: TenantConditions, response: Response,
              credentials: HTTPAuthorizationCredentials = Depends(bearer)) -> FrontendResult:
        if profile(credentials) != 'tenant':
            raise HTTPException(403, '이용자 유형에서 예상 이용요금을 확인하세요.')
        response.headers['Cache-Control'] = 'no-store'
        return usage_result(body)

    async def validate_operator(request: Request, credentials: HTTPAuthorizationCredentials = Depends(bearer)):
        # Anonymous legacy BE1 clients keep their partial-spec preview contract.
        if 'authorization' not in request.headers:
            if request.method == 'POST' and request.url.path.rstrip('/') == '/v1/intake/preview':
                validate_legacy_preview((await request.form()).get('specs'))
            return
        from fastapi.concurrency import run_in_threadpool
        if await run_in_threadpool(profile, credentials) != 'operator':
            raise HTTPException(403, '운영자 유형에서 서류를 분석하세요.')
        if request.url.path.rstrip('/') != '/v1/intake/preview':
            return
        form = await request.form()
        try:
            body = OperatorConditions.model_validate_json(form.get('specs') or '{}')
            body.model_inputs()
        except ValidationError as exc:
            raise HTTPException(422, '운영자 공통 조건 5가지를 확인하세요. GPU System별 수량과 중복 여부를 확인하세요.') from exc
        except ModuleNotFoundError as exc:
            raise HTTPException(503, 'BE1 계산 엔진을 사용할 수 없습니다.') from exc

    return routes, validate_operator
