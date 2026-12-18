"""Local, evidence-only inspection of text PDFs from the frontend upload screen."""
import asyncio
import base64
import binascii
import tempfile
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .cost_items import ITEM_NAMES

router = APIRouter()
PATH = '/api/inspect-documents'
BODY_BYTES = 50 * 1024**2
PDF_BYTES = 15 * 1024**2
TEXT_BYTES = 4 * 1024**2

# Numbering follows the frontend CoreCostItem taxonomy.
ITEMS = (
    ('전력료', '전기요금', 'electricity cost'),
    ('인터넷 전용 회선 서비스', '인터넷전용회선', 'dedicated internet access'),
    ('발전기 연료비', 'generator fuel', '연료비_발전기'),
    ('공업용수 및 냉각 비용', '냉각용수', 'cooling water', '공업용수_냉각'),
    ('GPU 시스템 감가상각비', 'gpu depreciation', '감가상각비_GPU_System'),
    ('데이터센터 구축 감가상각비', 'data center depreciation', '감가상각비_DC구축'),
    ('Fit-out 공사 감가상각비', 'fit-out depreciation', '감가상각비_Fit-out공사'),
    ('액체냉각 구축 감가상각비', 'liquid cooling depreciation', '감가상각비_액체냉각구축'),
    ('시설 운영 외주용역비', 'outsourced facility operations', '외주용역비_시설운영'),
    ('NW 운영 외주용역비', 'outsourced network operations', '외주용역비_NW운영'),
    ('수선유지비', 'repair and maintenance'),
)


class Document(BaseModel):
    name: str = Field(min_length=1, max_length=500)
    sizeBytes: int = Field(ge=0)
    sourceType: Literal['local_upload', 'preset_sample']
    base64Data: str | None = Field(default=None, max_length=4 * ((PDF_BYTES + 2) // 3))


class InspectionRequest(BaseModel):
    documents: list[Document] = Field(min_length=1)
    # The FE also sends aidcSpecs. Hardware assumptions do not establish document evidence.


class InspectionItem(BaseModel):
    itemNumber: int
    itemName: str
    existsInDocument: bool
    detectedValue: str
    estimatedValue: str
    estimateBasis: str


class CostRowInspection(BaseModel):
    itemNumber: int
    itemName: str
    existsInDocument: bool
    evidence: str | None
    sourceFileName: str | None
    choices: list[Literal['blank', 'recommended']]


class InspectionResult(BaseModel):
    costItems: list[CostRowInspection]
    items: list[InspectionItem]
    inspectedAt: datetime
    modelUsed: str


class ErrorResponse(BaseModel):
    error: str
    code: str


class InspectionError(Exception):
    def __init__(self, message, code, status=422):
        super().__init__(message)
        self.code, self.status = code, status


async def extract(document):
    if not document.base64Data:
        raise InspectionError('PDF 원문이 필요합니다. 15 MiB 이하의 로컬 PDF를 선택하세요.', 'PDF_REQUIRED')
    try:
        data = base64.b64decode(document.base64Data, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise InspectionError('PDF 인코딩을 확인하세요.', 'INVALID_PDF') from exc
    if len(data) != document.sizeBytes or len(data) > PDF_BYTES or not data.startswith(b'%PDF-'):
        raise InspectionError('PDF 형식 또는 파일 크기가 일치하지 않습니다.', 'INVALID_PDF')
    with tempfile.TemporaryFile() as source:
        source.write(data)
        source.seek(0)
        try:
            proc = await asyncio.create_subprocess_exec(
                'pdftotext', '-enc', 'UTF-8', '-', '-', stdin=source,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        except FileNotFoundError as exc:
            raise InspectionError('서버에 Poppler pdftotext 설치가 필요합니다.', 'EXTRACTOR_UNAVAILABLE', 503) from exc
        try:
            async with asyncio.timeout(15):
                output = bytearray()
                while chunk := await proc.stdout.read(65536):
                    output.extend(chunk)
                    if len(output) > TEXT_BYTES:
                        raise InspectionError('추출된 텍스트가 너무 큽니다.', 'TEXT_TOO_LARGE', 413)
                if await proc.wait():
                    raise InspectionError('손상 또는 암호화된 PDF를 확인하세요.', 'PDF_UNREADABLE')
        except TimeoutError as exc:
            raise InspectionError('문서 읽기 제한 시간을 초과했습니다.', 'INSPECTION_TIMEOUT', 504) from exc
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.communicate()
    text = output.decode('utf-8', errors='replace')
    if not text.strip():
        raise InspectionError('읽을 수 있는 텍스트가 없습니다. 스캔본은 문자 인식이 필요합니다.', 'TEXT_REQUIRED')
    return text


def normalize(text):
    return ''.join(text.casefold().split()).replace('_', '')


NORMALIZED_ITEMS = tuple(tuple(normalize(alias) for alias in names) for names in ITEMS)


# A general maintenance heading does not identify any of the seven detailed rows.
DETAILED_ALIASES = {1: ITEMS[0], 2: ITEMS[1], 3: ITEMS[2], 5: ITEMS[3], 6: ITEMS[4],
                    7: ITEMS[5], 8: ITEMS[6], 9: ITEMS[7], 11: ITEMS[8], 12: ITEMS[9]}
COST_ALIASES = tuple(tuple({normalize(name), *(normalize(alias) for alias in DETAILED_ALIASES.get(i, ()))})
                     for i, name in enumerate(ITEM_NAMES, 1))


def find_evidence(text, filename, found, item_aliases):
    for line in text.splitlines():
        if len(found) == len(item_aliases):
            break
        normalized = normalize(line)
        if not normalized:
            continue
        for number, aliases in enumerate(item_aliases, 1):
            if number not in found and any(alias in normalized for alias in aliases):
                found[number] = (line.strip()[:500], filename)


@router.post(PATH, response_model=InspectionResult, responses={
    status: {'model': ErrorResponse} for status in (413, 422, 503, 504)
})
async def inspect_documents(body: InspectionRequest):
    found = {}
    cost_found = {}
    try:
        for doc in body.documents:
            text = await extract(doc)
            await asyncio.to_thread(find_evidence, text, doc.name, found, NORMALIZED_ITEMS)
            await asyncio.to_thread(find_evidence, text, doc.name, cost_found, COST_ALIASES)
    except InspectionError as exc:
        return JSONResponse({'error': str(exc), 'code': exc.code}, status_code=exc.status)
    items = []
    for number, names in enumerate(ITEMS, 1):
        value, source = found.get(number, ('미기재', '검사한 텍스트에서 등록된 명칭을 찾지 못했습니다.'))
        items.append(InspectionItem(itemNumber=number, itemName=names[0], existsInDocument=number in found,
                                    detectedValue=value, estimatedValue='-', estimateBasis=source))
    cost_items = []
    for number, name in enumerate(ITEM_NAMES, 1):
        evidence, filename = cost_found.get(number, (None, None))
        present = number in cost_found
        cost_items.append(CostRowInspection(itemNumber=number, itemName=name, existsInDocument=present,
                                            evidence=evidence, sourceFileName=filename,
                                            choices=[] if present else ['blank', 'recommended']))
    return InspectionResult(items=items, costItems=cost_items, inspectedAt=datetime.now(UTC),
                            modelUsed='local-text-match-v3')
