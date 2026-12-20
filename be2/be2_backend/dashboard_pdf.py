"""Printable snapshot of a frontend history revision. No cost calculations."""
from datetime import timedelta, timezone
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .dashboard import DashboardSnapshot
from .cost_items import ITEM_NAMES


FONT = 'BE2NanumGothic'
pdfmetrics.registerFont(TTFont(FONT, Path(__file__).with_name('fonts') / 'NanumGothic-Regular.ttf'))
PERIODS = {'yMinus1': 'Y-1', 'y0': 'Y', 'yPlus1': 'Y+1', 'yPlus2': 'Y+2',
           'yPlus3': 'Y+3', 'yPlus4': 'Y+4'}



def paragraph(value, size=10, color='#233247'):
    style = ParagraphStyle('text', fontName=FONT, fontSize=size, leading=size*1.5,
                           wordWrap='CJK', spaceAfter=4, textColor=colors.HexColor(color))
    return Paragraph(escape(str(value)).replace('\n', '<br/>'), style)


def heading(value):
    return paragraph(value, 14, '#195876')


def forecast_section(snapshot):
    extracted = snapshot.extracted_forecast
    edits = snapshot.edits
    section = [heading('비용 전망표 · 원 단위')]
    if extracted:
        section.append(paragraph('기준 자료는 FE가 문서 추출로 표시한 전망표입니다. '
                                 'FE가 빈 값도 0으로 전달할 수 있어 추출표의 0원은 원문 확인이 필요합니다.'))
    else:
        section.append(paragraph('화면 기준은 예시 데이터입니다. 보고서에는 예시 금액을 싣지 않습니다.'))
    periods = {p.key: p for p in extracted.periods} if extracted else {}
    periods.update({p.key: p for p in edits.periods})
    edited_periods = {p.key for p in edits.periods}
    for key, label in PERIODS.items():
        if key in periods:
            period = periods[key]
            suffix = ' · 직접 수정' if key in edited_periods else ''
            section.append(paragraph(f'{label}  {period.startDate} ~ {period.endDate}  ({period.months}개월){suffix}', 9))
    if not extracted and not edits.cells:
        return section
    section.append(paragraph('별표(*)는 사용자가 입력한 셀입니다. 빈칸은 저장된 금액이 없는 셀입니다.', 9))
    data = [['비용 항목', *PERIODS.values()]]
    for number, name in enumerate(ITEM_NAMES, 1):
        row_key = str(number)
        changes = edits.cells.get(row_key, {})
        if not extracted and not changes:
            continue
        amounts = []
        for key in PERIODS:
            if key in changes:
                amounts.append(f'{changes[key]:,} *')
            elif extracted:
                amounts.append(f'{extracted.matrix[row_key][key]:,}')
            else:
                amounts.append('')
        data.append([f'{number}. {name}', *amounts])
    table = Table(data, colWidths=[127, *([102]*6)], repeatRows=1, hAlign='LEFT')
    table.setStyle(TableStyle([
        ('FONTNAME', (0, 0), (-1, -1), FONT), ('FONTSIZE', (0, 0), (-1, -1), 8),
        ('ALIGN', (1, 0), (-1, -1), 'RIGHT'), ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#DDEBF0')),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F4F7F9')]),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('LEFTPADDING', (1, 0), (-1, -1), 2), ('RIGHTPADDING', (1, 0), (-1, -1), 2),
    ]))
    section.append(table)
    return section


def render_report(snapshot: DashboardSnapshot, revision: int) -> bytes:
    entry = snapshot.entry
    created_kst = entry.createdAt.astimezone(timezone(timedelta(hours=9)))
    stream = BytesIO()
    doc = SimpleDocTemplate(stream, pagesize=landscape(A4), leftMargin=42, rightMargin=42,
                            topMargin=38, bottomMargin=36, title='데이터센터 비용 분석 보고서')
    story = [paragraph('데이터센터 비용 분석 보고서', 12, '#195876'), paragraph(entry.title, 20),
             paragraph(f'분석 #{entry.sequenceNumber:03}   /   저장 버전 {revision}   /   {created_kst:%Y-%m-%d %H:%M} KST', 9),
             heading('분석 조건')]
    quote = entry.result.usageQuote if entry.result else None
    timeframes = {'all': '전체 기간', '1y': '1년', '3y': '3년', '5y': '5년'}
    focus = {'all': '25대 항목 전체' if entry.result and entry.result.be1Report else '11대 항목 전체', 'power': '전력·냉각', 'depreciation': '감가상각',
             'opex_only': '운영비', 'maintenance': '수선유지비'}
    story.append(paragraph('GPU·데이터센터 이용요금' if quote else f'{timeframes[entry.timeframe]} · {focus[entry.focusArea]}'))
    for label, value in [('분석 요청', entry.analysisRequest), ('메모', entry.memo)]:
        if value:
            story.append(paragraph(f'{label}  {value}'))
    for document in entry.documents:
        source = '샘플 서류' if document.sourceType == 'preset_sample' else '업로드 서류'
        story.append(paragraph(f'{source}  {document.name}', 9))
    specs = entry.aidcSpecs
    for label, value in [('사용 시작일', specs.commencementDate), ('사용 기간', specs.usageDuration),
                         ('사용 종료일', specs.usageEndDate), ('GPU 시스템', specs.gpuSystemType),
                         ('GPU 구성', specs.gpuConfig), ('냉각', specs.gpuCoolingType),
                         ('스토리지', specs.storageCapacity), ('GPU당 스토리지', specs.storagePerGpuRequirement),
                         ('전용회선', specs.diaBandwidth)]:
        if value:
            story.append(paragraph(f'{label}  {value}', 9))
    if specs.gpuSystems and len(specs.gpuSystems) > 1:
        for row in specs.gpuSystems:
            story.append(paragraph(f'{row.gpuSystemType} × {row.gpuCount}', 9))
    elif specs.gpuCount:
        story.append(paragraph(f'GPU System 수량  {specs.gpuCount}', 9))
    if quote:
        story.append(paragraph(f'목표 마진율  {quote.marginRate}% (원가 기준)', 9))
    elif specs.marginRate:
        story.append(paragraph(f'참고용 마진율  {specs.marginRate}% (계산 미반영)', 9))
    story.extend([Spacer(1, 6), heading('분석 결과')])
    result = entry.result
    if result is None:
        story.append(paragraph('실시간 분석 요약이 생성되지 않았습니다.'))
    else:
        story.append(paragraph(result.appliedScopeLabel))
        story.append(paragraph(result.executiveSummary))
        if result.modelUsed:
            story.append(paragraph(f'FE가 기록한 모델  {result.modelUsed}', 9))
        for metric in result.keyMetrics:
            story.append(paragraph(f'{metric.label}  {metric.value}  {metric.context}'))
        for item in result.itemInsights:
            story.append(paragraph(f'항목 {item.itemNumber} ({item.priority})  {item.focusNote}'))
        for item in result.documentInsights:
            story.append(paragraph(f'{item.documentName}  {item.detectedFocus}  {item.keyFindings}'))
        for rec in result.recommendations:
            story.append(paragraph(f'{rec.title}  {rec.actionDetail}  {rec.impactEstimate}'))
        if result.be1Report:
            story.append(heading(result.be1Report.title))
            for block in result.be1Report.blocks:
                for line in block.text.splitlines():
                    if line.strip():
                        story.append(paragraph(line, 9))
    if not quote:
        story.extend([Spacer(1, 8), *forecast_section(snapshot)])

    def page_number(canvas, document):
        canvas.setFont(FONT, 9)
        canvas.drawRightString(document.pagesize[0]-42, 18, str(document.page))

    doc.build(story, onFirstPage=page_number, onLaterPages=page_number)
    return stream.getvalue()
