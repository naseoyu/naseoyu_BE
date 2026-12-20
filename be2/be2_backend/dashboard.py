"""Store the FE's compact history entry without creating a BE1 analysis job."""
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from pydantic import AwareDatetime, ConfigDict, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from .db import Account, DashboardRevision
from .domain import Forecast25Data, ForecastKey, ForecastPeriod, Model, Report, UsageQuote, WonAmount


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


class GpuSystem(FrontendModel):
    id: str = Field(min_length=1, max_length=200)
    gpuSystemType: str
    gpuConfig: str | None = None
    gpuCoolingType: str | None = None
    gpuCount: str | None = None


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
    # Snapshot of the input, not a change to BE1 calculation semantics.
    gpuCount: str | None = None
    gpuSystems: list[GpuSystem] | None = Field(default=None, max_length=20)
    dataCenterId: Literal["A", "B"] | None = Field(default=None, exclude_if=lambda v: v is None)
    marginRate: str | None = None
    gpuDepreciationYears: Literal[3, 4, 5] | None = None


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


class SavedAgentReport(Report):
    analysisId: UUID
    summary: str = Field(max_length=8000)
    metrics: dict[str, str | None] = Field(max_length=100)
    estimatesApplied: list[str] = Field(max_length=25)


class FrontendResult(FrontendModel):
    usageQuote: UsageQuote | None = None
    be1Report: SavedAgentReport | None = None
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
    missingCostChoices: dict[ItemKey, Literal['blank', 'recommended']] = Field(default_factory=dict)

    @property
    def extracted_forecast(self) -> Forecast25Data | None:
        result = self.entry.result
        forecast = result.forecast25Data if result else None
        return forecast if forecast and forecast.hasExtractedForecast else None


class SavedRevision(FrontendModel):
    historyId: UUID
    revision: int
    snapshot: DashboardSnapshot


class HistorySelection(Model):
    historyIds: list[UUID] = Field(min_length=1, max_length=30)


class HistorySummary(FrontendModel):
    historyId: UUID
    revision: int
    title: str
    memo: str
    createdAt: AwareDatetime
    sequenceNumber: int
    executiveSummary: str | None


class SummaryPage(FrontendModel):
    items: list[HistorySummary]
    missingIds: list[UUID]


class RevisionRef(Model):
    historyId: UUID
    revision: int = Field(strict=True, ge=1, le=2147483647)


class CompareRequest(Model):
    left: RevisionRef
    right: RevisionRef


class HistoryComparison(FrontendModel):
    left: SavedRevision
    right: SavedRevision
    addedDocuments: list[str]
    removedDocuments: list[str]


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


def read_revision(db, history_id, revision, username):
    if revision is None:
        row = db.scalar(select(DashboardRevision).where(DashboardRevision.history_id == history_id)
                        .order_by(DashboardRevision.revision.desc()).limit(1))
    else:
        row = db.get(DashboardRevision, (history_id, revision))
    if row is None or row.username != username:
        raise HTTPException(404, '저장된 대시보드 이력이 없습니다')
    return row


def same_payload_or_conflict(row, payload, username):
    if row.username != username:
        raise HTTPException(404, '저장된 대시보드 이력이 없습니다')
    if row.payload != payload:
        raise HTTPException(409, '이 버전은 이미 다른 내용으로 저장됐습니다')
    return row


def save_revision(db, history_id, revision, payload, username):
    key = history_id, revision
    existing = db.get(DashboardRevision, key)
    if existing is not None:
        return same_payload_or_conflict(existing, payload, username), False
    if revision > 1:
        previous = db.get(DashboardRevision, (history_id, revision - 1))
        if previous is None:
            raise HTTPException(409, '바로 이전 버전을 먼저 저장하세요')
        if previous.username != username:
            raise HTTPException(404, '저장된 대시보드 이력이 없습니다')
        identity = ('id', 'runKey', 'sequenceNumber')
        if any(previous.payload['entry'][k] != payload['entry'][k] for k in identity):
            raise HTTPException(409, '다른 분석에는 새 이력 ID를 사용하세요')
    row = DashboardRevision(history_id=history_id, revision=revision, payload=payload, username=username)
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.get(DashboardRevision, key)
        if existing is None:
            raise
        return same_payload_or_conflict(existing, payload, username), False
    return row, True


def saved(row):
    return {'historyId': row.history_id, 'revision': row.revision, 'snapshot': row.payload}


def router(database, current_session):
    routes = APIRouter(prefix='/v1/dashboard-history', tags=['dashboard history'],
                       responses={401: {'model': HistoryError}, 422: {'model': HistoryValidationError}})

    def summary_query(username, ids=None):
        table = DashboardRevision
        revisions = select(table.history_id, func.max(table.revision).label('revision')).where(
            table.username == username)
        if ids is not None:
            revisions = revisions.where(table.history_id.in_(ids))
        latest = revisions.group_by(table.history_id).subquery()
        entry = table.payload['entry']
        return (select(table.history_id.label('historyId'), table.revision,
                        entry['title'].as_string().label('title'),
                        entry['memo'].as_string().label('memo'),
                        entry['createdAt'].as_string().label('createdAt'),
                        entry['sequenceNumber'].as_integer().label('sequenceNumber'),
                        entry['result']['executiveSummary'].as_string().label('executiveSummary'))
                 .join(latest, (table.history_id == latest.c.history_id)
                       & (table.revision == latest.c.revision)))

    @routes.get('', response_model=list[HistorySummary])
    def list_history(response: Response, limit: int = Query(30, ge=1, le=100),
                     offset: int = Query(0, ge=0), session=Depends(current_session)):
        query = summary_query(session.username).order_by(
            DashboardRevision.payload['entry']['sequenceNumber'].as_integer().desc(),
            DashboardRevision.history_id).limit(limit).offset(offset)
        with database.session() as db:
            items = db.execute(query).mappings().all()
        response.headers['Cache-Control'] = 'no-store'
        return items

    @routes.post('/summaries', response_model=SummaryPage)
    def history_summaries(body: HistorySelection, response: Response, session=Depends(current_session)):
        ids = list(dict.fromkeys(str(value) for value in body.historyIds))
        with database.session() as db:
            summaries = {row['historyId']: row for row in db.execute(summary_query(session.username, ids)).mappings()}
        response.headers['Cache-Control'] = 'no-store'
        return {'items': [summaries[key] for key in ids if key in summaries],
                'missingIds': [key for key in ids if key not in summaries]}

    @routes.post('/compare', response_model=HistoryComparison, response_model_exclude_unset=True,
                 responses={404: {'model': HistoryError}})
    def compare_history(body: CompareRequest, response: Response, session=Depends(current_session)):
        with database.session() as db:
            left, right = [saved(read_revision(db, str(ref.historyId), ref.revision, session.username))
                           for ref in (body.left, body.right)]
        def document_names(item):
            return dict.fromkeys(doc.get('originalFileName') or doc['name']
                                 for doc in item['snapshot']['entry']['documents'])
        before, after = document_names(left), document_names(right)
        response.headers['Cache-Control'] = 'no-store'
        return {'left': left, 'right': right,
                'addedDocuments': [name for name in after if name not in before],
                'removedDocuments': [name for name in before if name not in after]}

    @routes.put('/{history_id}/revisions/{revision}', response_model=SavedRevision,
                response_model_exclude_unset=True, responses={
                    201: {'model': SavedRevision}, 404: {'model': HistoryError}, 409: {'model': HistoryError}, 413: {'model': HistoryError}})
    def save_history_revision(history_id: UUID, revision: Revision, body: DashboardSnapshot, response: Response, session=Depends(current_session)):
        payload = body.model_dump(mode='json', exclude_unset=True)
        with database.session() as db:
            if body.entry.result and body.entry.result.usageQuote:
                from .usage import validate_saved_quote
                validate_saved_quote(body.entry, db.get(Account, session.username).account_type)
            row, created = save_revision(db, str(history_id), revision, payload, session.username)
            response.status_code = 201 if created else 200
            response.headers['Cache-Control'] = 'no-store'
            return saved(row)

    @routes.get('/{history_id}', response_model=SavedRevision, response_model_exclude_unset=True,
                responses={404: {'model': HistoryError}})
    def get_history_revision(history_id: UUID, response: Response, revision: SelectedRevision = None, session=Depends(current_session)):
        with database.session() as db:
            response.headers['Cache-Control'] = 'no-store'
            return saved(read_revision(db, str(history_id), revision, session.username))

    @routes.get('/{history_id}/report.pdf', response_class=Response, responses={
        200: {'content': {'application/pdf': {'schema': {'type': 'string', 'format': 'binary'}}}},
        404: {'model': HistoryError},
    })
    def download_dashboard_report(history_id: UUID, revision: SelectedRevision = None, session=Depends(current_session)):
        from .dashboard_pdf import render_report
        with database.session() as db:
            row = read_revision(db, str(history_id), revision, session.username)
            snapshot = DashboardSnapshot.model_validate(row.payload)
            number = row.revision
        filename = f'dashboard-{history_id}-r{number}.pdf'
        return Response(render_report(snapshot, number), media_type='application/pdf', headers={
            'Content-Disposition': f'attachment; filename="{filename}"', 'Cache-Control': 'no-store',
        })

    return routes
