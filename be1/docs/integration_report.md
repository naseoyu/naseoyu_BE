# BE1 누락 비용 선택 흐름 통합 보고서

작성 기준: 2026-12-06, 브랜치 `feat/agent-missing-data-flow` (BE: `origin/be2/work` 기준, FE: `main` 기준). 원격 Push 하지 않음.

## 1. 저장소 실제 구조 (Clone 결과)

```
ai-datacenter-agent/
├── backend/ , docs/        이전 BE1 Agent 작업본 (Git 아님, 그대로 보존)
├── naseoyu_BE/             main = README 1개뿐. 실제 코드는 origin/be2/work (BE2 담당)
│   ├── be2/                FastAPI · SQLAlchemy/Alembic · SQLite · SSE · CSV 업로드 · PDF 항목명 검사 · 대시보드 이력/PDF
│   └── be1/                ← 이번 추가: BE1 Agent + Excel 모델 + intake
└── naseoyu_FE/             main. React 19 + Vite 8 + Tailwind 4 + Express(server.ts, Gemini) + Firebase Auth/Firestore
```

## 2. 구현 상태 분석표 (작업 전 → 작업 후)

| 기능 | 기존 구현 여부 (실제 코드 확인) | 관련 파일 | 수정 |
|---|---|---|---|
| 파일 업로드 | FE: PDF만, base64 로 Gemini 전달. BE2: CSV 원문 저장(`/v1/uploads`), PDF 항목명 검사(`/api/inspect-documents`, pdftotext) | FE `UploadPage.tsx`, BE2 `uploads.py`, `inspection.py` | FE: CSV·DOCX 허용. BE1 `/v1/intake/preview` 신설(다중 파일) |
| 데이터 추출 | 금액 추출 없음(BE2 는 구조 검증·항목명 존재만, FE 는 Gemini 가 추출) | `server.ts /api/analyze` | BE1 `intake/extract.py` (CSV/DOCX 표, PDF 텍스트 줄) |
| 누락값 확인 | BE2: 항목명 존재 여부(25행), FE: Gemini O/X | `inspection.py`, `App.tsx` | BE1 `intake/assess.py` — 열 없음/공란/문서 미발견/명시적 0/해당없음/해석불가/충돌 구분 |
| 추정값 계산 | 없음(BE2 문서: "추천 금액 산출은 BE1 담당"). FE 는 Gemini "시장 기준 추정치" | – | BE1 `aidc_model/*` Excel 재현 + `intake/estimate.py` |
| 사용자 선택 모달 | FE STEP1 표에 `includeEstimate` 체크(LLM 추정치 대상). BE2 `missingCostChoices` blank/recommended 저장 계약 | `UploadPage.tsx`, `dashboard.py` | FE `MissingCostSelectionModal.tsx` 신설, 서버 측 검증 `/confirm` |
| Agent 분석 | BE2: MockAgent(계산 없음). BE1(별도 폴더): 시계열 오케스트레이터(후보·MAE·재분석) | `be2_backend/agent.py`, `backend/app/agent` | BE1 을 `be1/` 로 이관, `confirmed_flow.py` + BE2 어댑터 |
| 분석 단계 표시 | BE2 SSE(`/v1/analyses/{id}/events`) 구현, FE 는 고정 애니메이션 로딩 페이지 | `api.py`, `AnalysisLoadingPage.tsx` | FE 모달에서 실제 SSE 단계 표시 |
| 리포트 출력 | BE2 report_block 저장·조회, FE 대시보드는 Gemini 결과 표시 | `worker.py`, `DashboardPreviewPage.tsx` | BE1 6개 섹션 리포트, FE 모달·대시보드에 렌더링 |

## 3. 최종 서비스 데이터 흐름

```
[FE 업로드 화면] CSV/DOCX/PDF + AIDC 사양(가동 시점·기간·GPU 종류·GPU 개수·스토리지·DIA)
   └─ "분석 시작" → 모달
POST /v1/intake/preview (multipart)              ← 분석은 시작하지 않음
   추출 → 25개 항목 × 기간 칸 상태 판정 → 누락 칸에 Excel 모델 추정값(조건 부족 시 unavailable)
   → intake 세션 저장(TTL 1시간, 원본 바이트 미저장) → 화면용 JSON
[FE 모달] 데이터 확인 · 항목별 체크박스(기본 해제) · 근거 보기 · '선택 확인' 체크
POST /v1/intake/{id}/confirm {selections:{id:true|false}}
   서버가 저장한 추정값과 대조(미제안 ID·적용 불가 항목·결정 누락·금액 필드 → 422)
   → 확정 데이터셋(be1.confirmed_costs.v1: 칸마다 actual / approved_estimate / excluded_estimate / missing_unavailable / not_applicable)
   → BE2 시나리오 저장 + 분석 등록(Idempotency-Key=intake-{id}, 재전송은 같은 분석)
BE2 워커 → TeamAgent.analyze → confirmed_flow (Python 계산 + 시계열 오케스트레이터)
GET /v1/analyses/{id}/events (SSE) → GET /v1/analyses/{id} (result) / report
[FE] 진행 단계 표시 → 리포트 → 대시보드(요약·지표·권고 + 리포트 블록)
```

## 4. BE API 변경

| 메서드 | 경로 | 내용 | 비고 |
|---|---|---|---|
| POST | `/v1/intake/preview` | `files`(1~10개, 파일당 10MiB, 합계 30MiB), `specs`(JSON 문자열) → 201 미리보기 | 신규 |
| GET | `/v1/intake/{intake_id}` | 미리보기 재조회, 만료 410 | 신규 |
| POST | `/v1/intake/{intake_id}/confirm` | `{selections, name?}` → 202 `{analysis:{id,events_url}}`, 다른 선택으로 재확정 409 | 신규 |
| 기존 | `/v1/analyses/*` | 변경 없음 (SSE·결과·리포트 재사용) | |

요구사항 문서의 제안 경로(`/uploads/preview`, `POST /analyses`)는 BE2 에 이미 다른 의미로 존재(`/v1/uploads`=CSV 원문, `/v1/analyses`=시나리오 분석)하므로 호환성을 위해 `/v1/intake/*` 로 분리했다.
오류 형식: `{error, code, details[]}` (BE2 inspection 과 동일). 주요 코드: `UNSUPPORTED_TYPE(415)`, `INVALID_FORMAT`, `FILE_UNREADABLE`, `PDF_ENCRYPTED`, `EMPTY_FILE`, `MIXED_PERIODS`, `FILE_TOO_LARGE(413)`, `SELECTION_INCOMPLETE`, `UNKNOWN_ESTIMATE`, `ESTIMATE_NOT_SELECTABLE`, `INVALID_SELECTION`, `ANALYSIS_BLOCKED`, `ALREADY_CONFIRMED(409)`, `INTAKE_EXPIRED(410)`.

## 5. BE1 Agent 연동

- `BE2_AGENT_FACTORY=be1_agent.integrations.be2_adapter:TeamAgent`, `supported_input_schemas=('be1.confirmed_costs.v1',)` — 원시 CSV 는 선언하지 않아 BE2 가 실행 전 거부.
- 분석 순서(`agent/confirmed_flow.py`): 수신 → 입력 검증(Pydantic) → 완전성·추정 비중 → 비용 구조(기간별 실제/추정 분리, 항목 비중, 두 기간 모두 값 있는 항목만으로 증감) → 시계열 가능 여부(월별 ≥12개월 & 전 기간 값 있는 항목만, 부분 누락 항목은 제외·기록) → 기존 오케스트레이터(Naive/이동평균/계절 Naive 후보, rolling-origin MAE, 인접 파라미터 재분석, 종료 조건) → 권고(정성, 절감액 미산출) → 6개 섹션 리포트 → BE2 AgentResult.
- 진행 이벤트: `input_received, input_validation, data_quality, cost_analysis, timeseries_check, ts_*(시계열 단계), recommendation, report_generation`.
- LLM: 숫자는 Python 계산. 리포트 본문은 템플릿, 시계열 구간 설명만 기존 LLM 경로(키 없으면 Mock/템플릿, 응답 숫자 검증 후 불일치 시 템플릿 대체). **OpenAI 실제 키로는 테스트하지 않았다.** 키 제공 시 `be1/.env` 에 `OPENAI_API_KEY`, `OPENAI_MODEL`, `LLM_MODE=auto`.
- `forecast25Data`(FE 25×6 표)는 제공하지 않음: 빈 칸 0 채움 금지·기간 메타 미확정. 칸별 값·출처는 `result.metadata.items`.

## 6. FE 화면 변경 (naseoyu_FE, 별도 문서 `docs/BE1_MISSING_COST_FLOW.md`)

업로드 → (분석 시작) 모달: 데이터 확인 → 누락값 선택 → 분석 진행(SSE) → 리포트 → 대시보드. `VITE_BE1_FLOW=off` 로 기존 Gemini 흐름 복귀 가능.

## 7. 수정 파일 목록과 이유

### naseoyu_BE (BE2 영역 — **BE2 담당 리뷰 필요**)
| 파일 | 변경 | 이유 |
|---|---|---|
| `be2/be2_backend/api.py` | `PATH_BODY_LIMITS`(intake 경로 32MiB), be1 설치 시에만 intake 라우터 연결 + 시나리오 저장·분석 등록 함수 주입 | 업로드 본문이 기존 2MiB 한도 초과, 확정 데이터를 기존 큐로 실행. be1 미설치 환경은 기존 동작 그대로 |

### naseoyu_BE/be1 (신규, BE1 담당)
| 파일 | 이유 |
|---|---|
| `be1_agent/**` (agent, analysis, schemas, core) | 기존 BE1 코드 이관(패키지명 `app`→`be1_agent` 만 변경, 기존 테스트 67개 통과) |
| `be1_agent/aidc_model/{params,excel_funcs,engine}.py` | Excel 모델 재현 (25개 항목 월별·구간) |
| `be1_agent/intake/{catalog,values,extract,specs,assess,estimate,store,service,api}.py` | 업로드 추출·누락 분류·추정·세션·확정·API |
| `be1_agent/agent/confirmed_flow.py`, `integrations/be2_adapter.py` | 확정 데이터 Agent 흐름, BE2 연결 |
| `tools/build_excel_fixtures.ps1`, `tests/fixtures/excel_scenarios.json` | Excel 재계산 기준값 생성·보관 |
| `tests/test_aidc_model.py, test_intake.py, test_confirmed_flow.py, test_intake_api.py, intake_helpers.py` | 검증 |
| `pyproject.toml, requirements.txt, .gitignore, .env.example, docs/*` | 설치·문서 (`python-docx`, `pypdf` 추가) |

## 8. 실행 방법 (Windows PowerShell)

```powershell
# BE (BE2 API + BE1)
cd naseoyu_BE\be2
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-tested.txt
.\.venv\Scripts\python.exe -m pip install -e . -e ..\be1
$env:BE2_AGENT_FACTORY = "be1_agent.integrations.be2_adapter:TeamAgent"
$env:BE2_AGENT_REVISION = "be1-confirmed-v1"
$env:LLM_MODE = "mock"            # OpenAI 키 제공 전
.\.venv\Scripts\python.exe -m be2_backend.cli serve --port 8010   # /docs 에서 API 확인

# FE
cd naseoyu_FE
npm install --legacy-peer-deps    # 기존 package.json 의 esbuild/vite peer 충돌 때문 (아래 협의 사항)
$env:BE_API_BASE = "http://127.0.0.1:8010"
npm run dev                       # http://localhost:3000
```

## 9. 테스트 실행 결과 (2026-12-06, 로컬 Windows, Python 3.12.x, Node 24)

| 대상 | 명령 | 결과 |
|---|---|---|
| BE1 전체 | `cd be1; ..\be2\.venv\Scripts\python.exe -m pytest` | **130 passed** (기존 67 + Excel 모델 25 + intake 26 + Agent 9 + HTTP 통합 3), 8.1초 |
| BE2 전체(회귀) | `cd be2; .\.venv\Scripts\python.exe -m pytest` | **71 passed, 6 skipped** (작업 전 기준선과 동일) |
| FE 타입 검사 | `npx tsc --noEmit` | 오류 0 |
| E2E (서버 2개 실제 실행, FE 프록시 경유) | scratchpad 스크립트, 가상 CSV/DOCX/PDF | 전체 적용·전체 제외·일부 적용 모두 분석 완료, SSE·리포트 6블록 확인, 오류 파일 코드 확인 |

Excel 대조: 900개 값 최대 오차 0.00003원 (`excel_model_mapping.md` 5절).
**미검증**: FE 화면을 브라우저에서 직접 클릭해 보는 수동 테스트는 하지 않았다(타입 검사·서버 응답·API 경유 시나리오만 확인). 실제 OpenAI 호출, 스캔 PDF(OCR), 대용량 파일 성능.

## 10. 구현 완료 / 미완성

완료: 다중 형식 추출, 누락 6종 구분(+충돌), Excel 25개 항목 재현·검증, 조건 부족 시 unavailable, 추정값 자동 적용 금지·서버 검증, 확정 후에만 분석, 중복 분석 방지, 만료, 실제/추정 구분 리포트, SSE 진행 표시, Mock LLM.

미완성·한계:
- 사용자가 추정 금액을 직접 수정하는 기능(제안 사항) 미구현.
- PDF 는 텍스트 줄 기반(표 셀 병합·줄바꿈된 항목명·스캔본 미지원). DOCX 병합 셀은 중복 텍스트로 읽힐 수 있음.
- '-' 표기는 0원이 아닌 공란으로 처리(회계상 0 의미일 수 있어 팀 확인 필요).
- intake 세션은 파일(JSON) 저장 + 프로세스 내 잠금 → API 다중 프로세스 배포 시 DB 이관 필요.
- 시계열 도구는 기존 기본 모델(Naive/이동평균/계절 Naive). Data 담당 모델 연결 전.
- `forecast25Data` 미제공 → FE 25개 항목 표는 기존 예시표를 보여줌(FE 협의).
- FE 의 분석 이력 저장(Firestore)은 기존 로직 그대로이며 BE2 대시보드 이력 API 와는 연결하지 않음.

## 11. 팀원 협의 사항

1. **BE2**: `api.py` 변경 승인, intake 세션 저장소를 BE2 DB 테이블로 옮길지, `missingCostChoices` 와 `confirmed_dataset` 관계.
2. **FE**: GPU System 개수 입력 신설, STEP1(Gemini 검사) 숨김, 모달 디자인, 25개 항목 예시표 노출 여부, `package.json` peer 충돌(esbuild ^0.25 vs vite 8).
3. **정책**: 조건부 8개 항목 추정값 제공 여부, '-' 의미, 환율·가동률 기본 가정값 사용 허용 여부.
4. **Excel 담당**: 6절 이상 징후(PUE 상대참조, GPU 5년/8년, 연료비 주기, 액체냉각 비중 이중 적용, DC 건축 33MW 고정) 확인.

## 12. 커밋·PR 제안 (Push 는 승인 후)

BE (`feat/agent-missing-data-flow` → PR 대상 `be2/work` 권장, main 은 비어 있음)
1. `feat(be1): import BE1 agent package (app -> be1_agent)`
2. `feat(be1): replicate AIDC Excel cost model with Excel COM fixtures`
3. `feat(be1): upload intake with missing-cost detection and model estimates`
4. `feat(be1): confirmed-data agent flow and BE2 TeamAgent adapter`
5. `feat(be2): mount BE1 intake router and per-path body limit` ← BE2 리뷰어 지정

FE (`feat/agent-missing-data-flow` → `main`)
1. `feat(upload): accept CSV/DOCX and GPU system count`
2. `feat(be1): missing-cost selection modal, SSE progress, report rendering`
3. `chore(server): proxy /v1/intake and /v1/analyses to backend`
