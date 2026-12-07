"""테스트용 가상 업로드 파일 생성기 (실제 데이터 아님)."""
from __future__ import annotations

import io
from pathlib import Path

FULL_SPECS = {
    "datacenterName": "테스트 데이터센터",
    "commencementDate": "2026-10-01",
    "usageDuration": "5년 (60개월)",
    "gpuSystemType": "5_NVIDIA DGX GB200 NVL72",
    "gpuCount": 100,
    "storageCapacity": "표준형 권장 스토리지 필요량",
    "diaBandwidth": "2 Gbps",
}
MONTHS_12 = [f"2026-{m:02d}" for m in (10, 11, 12)] + [f"2027-{m:02d}" for m in range(1, 10)]
FONT = Path(__file__).resolve().parents[2] / "be2" / "be2_backend" / "fonts" / "NanumGothic-Regular.ttf"


def wide_csv(months=MONTHS_12, *, columns: dict[str, list[str]] | None = None) -> bytes:
    """기간이 행인 CSV. 기본: 전력료(전부 값), 공업용수_냉각(일부 공란), 보험료(명시적 0), 외주용역비_시설운영(전부 값)."""
    columns = columns or {
        "전력료": [str(2_100_000_000 + i * 10_000_000) for i in range(len(months))],
        "공업용수_냉각": ["18000000" if i % 3 else "" for i in range(len(months))],
        "보험료": ["0"] * len(months),
        "외주용역비_시설운영": [str(80_000_000 + i * 100_000) for i in range(len(months))],
    }
    lines = ["기간," + ",".join(columns)]
    for i, m in enumerate(months):
        lines.append(m + "," + ",".join(v[i] for v in columns.values()))
    return ("\n".join(lines) + "\n").encode("utf-8")


def item_rows_docx(rows: dict[str, list[str]], periods=("Y-1년차", "Y년", "Y+1년", "Y+2년", "Y+3년", "Y+4년"),
                   unit_text: str | None = "(단위: 원)") -> bytes:
    import docx
    d = docx.Document()
    d.add_paragraph("데이터센터 연차별 비용 전망")
    if unit_text:
        d.add_paragraph(unit_text)
    t = d.add_table(rows=1 + len(rows), cols=1 + len(periods))
    t.rows[0].cells[0].text = "항목"
    for j, p in enumerate(periods, 1):
        t.rows[0].cells[j].text = p
    for i, (name, vals) in enumerate(rows.items(), 1):
        t.rows[i].cells[0].text = name
        for j, v in enumerate(vals, 1):
            t.rows[i].cells[j].text = v
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def text_only_docx(text: str = "이 문서는 데이터센터 운영 개요만 설명하며 비용 표가 없습니다.") -> bytes:
    import docx
    d = docx.Document()
    d.add_paragraph(text)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def lines_pdf(lines: list[str]) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas
    if "NanumGothic" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("NanumGothic", str(FONT)))
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setFont("NanumGothic", 10)
    y = 800
    for ln in lines:
        c.drawString(40, y, ln)
        y -= 18
    c.save()
    return buf.getvalue()
