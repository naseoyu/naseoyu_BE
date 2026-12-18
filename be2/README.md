# 데이터센터 Agent — BE 2 전용 백엔드

## v1.1.1 — 2026-12-01 개발

# 데이터센터 Agent — BE 2 백엔드

AI 데이터센터 비용 예측 Agent의 API·저장·비동기 실행을 담당하는 백엔드입니다.
비용 분석·추천·LLM 호출(BE 1)은 정해진 Agent 인터페이스로 연결되며,
기본 `MockAgent`로 전체 흐름을 실행할 수 있습니다(결과 `is_mock=true`, 비용 `null`).

## 주요 기능

- Preset 기반 시나리오 저장과 버전 관리
- 분석 작업 등록, 비동기 실행, 취소·재시도
- SSE를 통한 실시간 진행 상황 전달과 재생
- 분석 리포트 조회 및 JSON 내보내기
- CSV 비용 데이터 업로드와 시나리오 연결
- PDF 문서의 비용 항목 사전 검사
- 25개 비용 항목의 기간별 예측표 보존
- 운영자·사용자 계정 유형 선택과 로그인 세션 복원
- 대시보드 이력 버전 저장과 한글 PDF 리포트 다운로드

## 구현 내용

### 로그인과 계정 유형

로그인 전에 `GET /v1/auth/account-types`로 **운영자**(`operator`)와 **사용자**(`tenant`)를 순서대로 조회합니다. 운영자는 데이터센터 구축·운영 비용을, 사용자는 GPU·센터 이용 요금을 분석하는 유형입니다. 두 유형 모두 본인의 대시보드 이력만 볼 수 있습니다.

회원 인증은 FE의 Firebase Auth를 사용합니다. `.env.example`의 `BE2_FIREBASE_PROJECT_ID`와 `BE2_FIRESTORE_DATABASE_ID`를 실행 환경에 설정하고 의존성을 갱신하세요. Firestore 본인 프로필 읽기 권한이 필요합니다. 회원은 BE2 게스트 토큰을 발급받지 않습니다.

Firebase 미설정 환경의 기존 로컬 방식에서는 가입 또는 로그인할 때 아이디·비밀번호와 함께 `accountType`을 보냅니다. 유형이 없는 기존 계정은 인증에 성공한 뒤 처음 선택한 유형을 저장합니다. 기존 유형과 다르면 로그인 요청에 409를 반환합니다. 자세한 연동 방법은 [계정 API](docs/FRONTEND.md#로그인-유형-선택)를 참고하세요.

기존 DB는 분리 실행 전에 `be2 init`으로 `be2_0006`까지 갱신하세요. `be2 serve`는 시작할 때 자동으로 갱신합니다. 기존 자체 계정과 Firebase 회원 이력은 자동으로 합쳐지지 않습니다.

### 운영자와 이용자 분석

공통 조건은 사용 시작일, 기간, GPU System 종류와 개수, 스토리지, 전용회선 대역폭입니다. GPU System의 수량 단위는 모델마다 다릅니다.

- 운영자는 공통 조건과 CSV·DOCX·PDF로 25개 비용 항목을 검토합니다. 추천값 적용은 기존 확인 절차를 따릅니다.
- 이용자는 공통 조건과 목표 마진율로 `POST /v1/usage/quote`를 호출합니다. 업로드 없이 기간 총액, 월평균, 기준 원가와 마진 금액을 받습니다.
- 게스트는 `POST /v1/usage/guests`로 임시 유형을 선택합니다. 회원 이력에 접근할 수 없으며 현재 탭에서만 결과를 복원합니다.

계산은 통합 브랜치의 BE1 패키지가 필요합니다. FE는 로그인한 회원과 비회원의 견적 요청을 구분합니다. [계약과 적용 가정](docs/FRONTEND.md#유형별-분석)을 함께 확인하세요.

### 시나리오와 Preset
- 소형·중형·대형 Preset을 DB에 저장하고 조회합니다.
- 시나리오는 `{name, inputs}` 형식으로 저장하며, 수정 시 새 버전을 만듭니다.
- `expected_version`으로 동시 수정 충돌을 감지합니다(409). 이전 버전은 변경하지 않습니다.

### 분석 실행
- 분석 요청은 DB에 등록되고 워커가 가져가 실행합니다.
- `Idempotency-Key`로 중복 요청을 막습니다. 같은 키·같은 요청은 같은 분석을 반환합니다.
- 워커는 실행 소유권(임대)을 주기적으로 갱신하고, 만료된 작업은 다른 워커가 회수합니다.
- 취소 시 소유권을 무효화해 늦게 도착한 결과가 저장되지 않게 합니다.
- 실패·취소된 작업은 명시적으로 재시도할 수 있습니다.
- API 내장 워커(기본)와 별도 프로세스 워커 모두 지원합니다.

### 실시간 진행 상황
- `GET /v1/analyses/{id}/events`로 SSE 이벤트를 구독합니다.
- 이전 이벤트 재생과 중단 지점부터의 재개를 지원합니다.

### 리포트와 내보내기
- 완료된 분석의 리포트를 조회합니다.
- 입력 스냅샷·결과·리포트를 하나의 JSON 파일로 내려받습니다.

### CSV 업로드
- CSV 구조를 검증하고 원본을 저장한 뒤 미리보기를 제공합니다.
- 업로드한 데이터를 시나리오로 바로 저장할 수 있습니다.
- 제한: 1 MiB, 5,000행, 100열, 셀당 10,000자

### PDF 비용 항목 사전 검사
- 업로드한 텍스트 PDF 전체에서 아래 25개 항목의 명칭을 확인합니다. `costItems`는 번호순으로 첫 근거 행과 파일명을 반환합니다. 기존 11개 핵심 항목은 `items`로 제공합니다.
- 항목명이 확인되면 금액이 0원이거나 금액 칸이 비어 있어도 선택지는 비어 있습니다. 항목명을 찾지 못한 행만 **공란 유지 / 추천값 사용**을 반환합니다. FE 표시 기본값은 공란입니다. 선택 결과는 분석 이력의 `missingCostChoices`에 저장할 수 있습니다. 추천 금액의 산출은 BE1 담당입니다.
- 상위 분류인 ‘수선유지비’만 있으면 13~19번 세부 항목은 미확인으로 둡니다. 여러 파일 중 하나라도 읽지 못하면 검사 오류를 표시합니다.
- 금액 검증·추정은 하지 않으며, 문서와 결과는 DB에 저장하지 않습니다.
- Poppler `pdftotext`를 사용합니다. 제한: PDF당 15 MiB, 요청 전체 50 MiB

| 번호 | 비용 항목 | 번호 | 비용 항목 |
|---:|---|---:|---|
| 1 | 전력료 | 14 | 수선유지비_기타 |
| 2 | 인터넷전용회선서비스 | 15 | 수선유지비_전원설비 |
| 3 | 연료비_발전기 | 16 | 수선유지비_환경설비 |
| 4 | 상수도_식수 | 17 | 수선유지비_NW설비 |
| 5 | 공업용수_냉각 | 18 | 수선유지비_제조사유지보수 |
| 6 | 감가상각비_GPU_System | 19 | 수선유지비_액체냉각 |
| 7 | 감가상각비_DC구축 | 20 | 소모품비_시설운영 |
| 8 | 감가상각비_Fit-out공사 | 21 | 소모품비_NW운영 |
| 9 | 감가상각비_액체냉각구축 | 22 | 지급수수료_센터운영 |
| 10 | 인건비_정규직 | 23 | 지급수수료_인증검사 |
| 11 | 외주용역비_시설운영 | 24 | 보험료 |
| 12 | 외주용역비_NW운영 | 25 | 세금과공과 |
| 13 | 수선유지비_건물 |  |  |

### 25개 비용 항목 예측표
- BE 1 Agent가 `forecast25Data`를 제공하면 분석 결과에 그대로 보존합니다.
- 기간은 Y-1부터 Y+4까지 6개, 항목은 1~25번, 값은 원 단위 정수입니다.

### 대시보드 이력과 PDF 리포트
- 프론트의 분석 이력과 사용자가 수정한 비용표를 버전별로 저장합니다.
- 원하는 버전을 복원할 수 있습니다(`?revision=n`).
- 저장된 스냅샷을 A4 가로 한글 PDF로 내려받습니다(나눔고딕).

## API

| 메서드 | 경로 | 기능 |
|---|---|---|
| GET | `/health` | API·DB 상태 확인 |
| GET | `/v1/presets`, `/v1/presets/{id}` | Preset 목록·상세 |
| POST / GET | `/v1/scenarios` | 시나리오 저장·목록 |
| GET | `/v1/scenarios/{id}` | 최신 버전 조회 |
| POST / GET | `/v1/scenarios/{id}/versions` | 새 버전 저장·버전 목록 |
| GET | `/v1/scenarios/{id}/versions/{n}` | 특정 버전 조회 |
| POST / GET | `/v1/analyses` | 분석 등록·이력 목록 |
| GET | `/v1/analyses/{id}` | 상태 및 결과 |
| GET | `/v1/analyses/{id}/events` | SSE 이벤트 |
| GET | `/v1/analyses/{id}/report` | 리포트 |
| GET | `/v1/analyses/{id}/export` | JSON 내보내기 |
| POST | `/v1/analyses/{id}/cancel` | 취소 |
| POST | `/v1/analyses/{id}/retry` | 재시도 |
| POST / GET | `/v1/uploads` | CSV 업로드·목록 |
| GET | `/v1/uploads/{id}` | 업로드 미리보기 |
| POST | `/v1/uploads/{id}/scenarios` | 업로드를 시나리오로 저장 |
| POST | `/api/inspect-documents` | PDF 비용 항목 검사 |
| GET | `/v1/auth/account-types` | 로그인 전 계정 유형 목록 |
| GET | `/v1/auth/me` | 현재 세션의 아이디·계정 유형 조회 |
| POST | `/v1/auth/register`, `/v1/auth/login`, `/v1/auth/logout` | 아이디·비밀번호 가입과 세션 관리 |
| GET | `/v1/dashboard-history` | 로그인한 계정의 히스토리 목록 |
| POST | `/v1/dashboard-history/summaries` | 선택한 UUID의 최신 이력 요약 조회 |
| POST | `/v1/dashboard-history/compare` | 지정한 두 버전의 분석 결과와 추가·제외 서류 비교 |
| PUT | `/v1/dashboard-history/{id}/revisions/{n}` | 대시보드 이력 저장 |
| GET | `/v1/dashboard-history/{id}` | 이력 복원 |
| GET | `/v1/dashboard-history/{id}/report.pdf` | PDF 리포트 다운로드 |

## 기술 스택

FastAPI · SQLAlchemy · Alembic · SQLite(기본) / PostgreSQL(선택) · reportlab · Poppler

## 구성

| 파일 | 역할 |
|---|---|
| `api.py` | API 라우팅, SSE, CORS, 요청 크기 제한 |
| `accounts.py` | 계정 유형, 가입, 로그인, 세션 조회와 로그아웃 |
| `db.py`, `migrations/` | DB 모델과 스키마 |
| `repository.py` | 트랜잭션, 중복 요청, 상태 전환, 실행 소유권 |
| `worker.py` | Agent 실행, 타임아웃, 임대 갱신 |
| `agent.py` | Agent 연결 인터페이스와 MockAgent |
| `domain.py`, `contracts.py` | 데이터 계약 |
| `uploads.py` | CSV 업로드 |
| `inspection.py` | PDF 비용 항목 검사 |
| `dashboard.py`, `dashboard_pdf.py` | 대시보드 이력과 PDF 리포트 |
| `presets.py`, `config.py`, `cli.py` | 초기 데이터, 설정, 실행기 |

현재 API는 이전 통합 백엔드의 입력 계약과 다릅니다. 기존 프론트를 그대로 붙이지 말고 제공한 OpenAPI와 예제를 기준으로 연결하세요.
