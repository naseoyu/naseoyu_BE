"""Store the FE's compact history entry without creating a BE1 analysis job."""
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Path, Query, Response
from pydantic import AwareDatetime, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from .db import DashboardRevision
from .domain import Forecast25Data, ForecastKey, ForecastPeriod, Model, WonAmount


class FrontendModel(Model):
    model_config = ConfigDict(str_strip_whitespace=False, str_max_length=16000)


class DocumentMetadata(FrontendModel):
    id: str
    name: str = Field(min_length=1, max_length=500)
    originalFileName: str | None = None
    isCustomTitle: bool | None = None
    sizeBytes: int = Field(strict=True, ge=0)
    uploadedAt: AwareDatetime
    pageCount: int = Field(strict=True, ge=0)
    sourceType: Literal['local_upload', 'preset_sample']
    documentSummary: str | None = None
    note: str | None = None


class AidcSpecs(FrontendModel):
    commencementDate: str
    usageDuration: str
    usageEndDate: str | None = None
    gpuSystemType: str
    gpuConfig: str | None = None
    gpuCoolingType: str | None = None
    storageCapacity: str
    storagePerGpuRequirement: str | None = None
    diaBandwidth: str


class KeyMetric(FrontendModel):
    label: str
    value: str
    context: str


CoreItemNumber = Annotated[int, Field(strict=True, ge=1, le=11)]


class ItemInsight(FrontendModel):
    itemNumber: CoreItemNumber
    focusNote: str
    priority: str


class DocumentInsight(FrontendModel):
    documentName: str
    detectedFocus: str
    keyFindings: str


class FrontendRecommendation(FrontendModel):
    title: str
    impactEstimate: str
    actionDetail: str


class FrontendResult(FrontendModel):
    appliedScopeLabel: str
    executiveSummary: str
    keyMetrics: list[KeyMetric] = Field(max_length=100)
    highlightedItemNumbers: list[CoreItemNumber] = Field(max_length=11)
    itemInsights: list[ItemInsight] = Field(max_length=100)
    documentInsights: list[DocumentInsight] = Field(max_length=100)
    recommendations: list[FrontendRecommendation] = Field(max_length=100)
    forecast25Data: Forecast25Data | None = None
    generatedAt: AwareDatetime | None = None
    modelUsed: str | None = None


class HistoryEntry(FrontendModel):
    id: str = Field(min_length=1, max_length=200)
    runKey: int = Field(ge=0, strict=True)
    sequenceNumber: int = Field(ge=1, strict=True)
    title: str = Field(min_length=1, max_length=500)
    memo: str
    analysisRequest: str
    timeframe: Literal['all', '1y', '3y', '5y']
    focusArea: Literal['all', 'power', 'depreciation', 'opex_only', 'maintenance']
    aidcSpecs: AidcSpecs
    documents: list[DocumentMetadata] = Field(max_length=100)
    result: FrontendResult | None
    createdAt: AwareDatetime
    isAdditional: bool | None = None
    addedDocCount: int | None = Field(default=None, ge=0, strict=True)


ItemKey = Annotated[str, Field(pattern=r'^(?:[1-9]|1[0-9]|2[0-5])$')]
EditedAmounts = Annotated[dict[ForecastKey, WonAmount], Field(min_length=1)]


class EditedPeriod(ForecastPeriod):
    months: int = Field(strict=True, ge=0, le=60)


class ForecastEdits(FrontendModel):
    cells: dict[ItemKey, EditedAmounts] = Field(default_factory=dict)
    periods: list[EditedPeriod] = Field(default_factory=list, max_length=6)

    @model_validator(mode='after')
    def unique_periods(self):
        if len({p.key for p in self.periods}) != len(self.periods):
            raise ValueError('같은 기간은 한 번만 지정하세요')
        return self


class DashboardSnapshot(FrontendModel):
    entry: HistoryEntry
    edits: ForecastEdits = Field(default_factory=ForecastEdits)

    @property
    def extracted_forecast(self) -> Forecast25Data | None:
        result = self.entry.result
        forecast = result.forecast25Data if result else None
        return forecast if forecast and forecast.hasExtractedForecast else None


class SavedRevision(FrontendModel):
    historyId: UUID
    revision: int
    snapshot: DashboardSnapshot


class HistoryError(Model):
    detail: str


class InputIssue(Model):
    location: list[str | int]
    message: str
    type: str


class HistoryValidationError(Model):
    detail: list[InputIssue]


Revision = Annotated[int, Path(ge=1, le=2147483647)]
SelectedRevision = Annotated[int | None, Query(ge=1, le=2147483647)]


def read_revision(db, history_id, revision):
    if revision is None:
        row = db.scalar(select(DashboardRevision).where(DashboardRevision.history_id == history_id)
                        .order_by(DashboardRevision.revision.desc()).limit(1))
    else:
        row = db.get(DashboardRevision, (history_id, revision))
    if row is None:
        raise HTTPException(404, '저장된 대시보드 이력이 없습니다')
    return row


def same_payload_or_conflict(row, payload):
    if row.payload != payload:
        raise HTTPException(409, '이 버전은 이미 다른 내용으로 저장됐습니다')
    return row


def save_revision(db, history_id, revision, payload):
    key = history_id, revision
    existing = db.get(DashboardRevision, key)
    if existing is not None:
        return same_payload_or_conflict(existing, payload), False
    if revision > 1:
        previous = db.get(DashboardRevision, (history_id, revision - 1))
        if previous is None:
            raise HTTPException(409, '바로 이전 버전을 먼저 저장하세요')
        identity = ('id', 'runKey', 'sequenceNumber')
        if any(previous.payload['entry'][k] != payload['entry'][k] for k in identity):
            raise HTTPException(409, '다른 분석에는 새 이력 ID를 사용하세요')
    row = DashboardRevision(history_id=history_id, revision=revision, payload=payload)
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.get(DashboardRevision, key)
        if existing is None:
            raise
        return same_payload_or_conflict(existing, payload), False
    return row, True


def saved(row):
    return {'historyId': row.history_id, 'revision': row.revision, 'snapshot': row.payload}


def router(database):
    routes = APIRouter(prefix='/v1/dashboard-history', tags=['dashboard history'],
                       responses={422: {'model': HistoryValidationError}})

    @routes.put('/{history_id}/revisions/{revision}', response_model=SavedRevision,
                response_model_exclude_unset=True, responses={
                    201: {'model': SavedRevision}, 409: {'model': HistoryError}, 413: {'model': HistoryError}})
    def save_history_revision(history_id: UUID, revision: Revision, body: DashboardSnapshot, response: Response):
        payload = body.model_dump(mode='json', exclude_unset=True)
        with database.session() as db:
            row, created = save_revision(db, str(history_id), revision, payload)
            response.status_code = 201 if created else 200
            response.headers['Cache-Control'] = 'no-store'
            return saved(row)

    @routes.get('/{history_id}', response_model=SavedRevision, response_model_exclude_unset=True,
                responses={404: {'model': HistoryError}})
    def get_history_revision(history_id: UUID, response: Response, revision: SelectedRevision = None):
        with database.session() as db:
            response.headers['Cache-Control'] = 'no-store'
            return saved(read_revision(db, str(history_id), revision))

    @routes.get('/{history_id}/report.pdf', response_class=Response, responses={
        200: {'content': {'application/pdf': {'schema': {'type': 'string', 'format': 'binary'}}}},
        404: {'model': HistoryError},
    })
    def download_dashboard_report(history_id: UUID, revision: SelectedRevision = None):
        from .dashboard_pdf import render_report
        with database.session() as db:
            row = read_revision(db, str(history_id), revision)
            snapshot = DashboardSnapshot.model_validate(row.payload)
            number = row.revision
        filename = f'dashboard-{history_id}-r{number}.pdf'
        return Response(render_report(snapshot, number), media_type='application/pdf', headers={
            'Content-Disposition': f'attachment; filename="{filename}"', 'Cache-Control': 'no-store',
        })

    return routes
