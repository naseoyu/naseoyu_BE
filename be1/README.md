# BE1 — AI Agent · 기준 Excel 모델 · 누락 비용 선택

- `be1_agent/aidc_model` : `AIDC_데이터기반_비용예측_대시보드.xlsx` 수식 재현 (25개 항목, Excel 대조 테스트)
- `be1_agent/intake` : CSV/DOCX/PDF 추출 → 누락 분류 → 모델 추정값 → 사용자 선택 확정 (`/v1/intake/*`)
- `be1_agent/agent` : 확정 데이터 분석(`confirmed_flow.py`) + 시계열 오케스트레이터(후보·MAE·재분석)
- `be1_agent/integrations/be2_adapter.py` : BE2 `TeamAgent`

실행·API·테스트 결과는 [docs/integration_report.md](docs/integration_report.md), Excel 분석은 [docs/excel_model_mapping.md](docs/excel_model_mapping.md).

```powershell
..\be2\.venv\Scripts\python.exe -m pip install -e .
..\be2\.venv\Scripts\python.exe -m pytest          # OpenAI 호출 없음
```

Excel 기준값 재생성(Windows + Excel 필요, 원본은 읽기만 함):
`powershell -ExecutionPolicy Bypass -File tools\build_excel_fixtures.ps1 -Workbook "<xlsx 경로>"`
