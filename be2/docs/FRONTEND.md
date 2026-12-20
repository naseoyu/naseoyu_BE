# 프론트 연결 안내

v1.1.0 CSV 업로드는 `CSV_INTAKE.md`를 참고하세요. `FormData`의 `file` 하나를 보내고,
`Content-Type`은 브라우저가 boundary와 함께 설정하도록 직접 지정하지 마세요.
`domain_validation=pending`을 비용 검증 완료로 표시하지 마세요. 미리보기는 최대 20행입니다.

실행 주소의 `/docs`와 `/openapi.json`을 사용합니다. 별도 origin이라면 `BE2_CORS_ORIGINS`에 정확한 origin을 지정합니다.

```javascript
const create = async (path, body, key) => {
  const res = await fetch(path, {
    method: 'POST',
    headers: {'Content-Type':'application/json', ...(key ? {'Idempotency-Key':key} : {})},
    body: JSON.stringify(body)
  });
  if (!res.ok) throw new Error(await res.text());
  return res.json();
};
const preset = await (await fetch('/v1/presets/small')).json();
const version = await create('/v1/scenarios', {scenario:preset.scenario});
const key = crypto.randomUUID(); // 통신 실패로 같은 요청을 재전송할 때 유지
const run = await create('/v1/analyses', {
  scenario_id:version.scenario_id, version:version.version
}, key);
const source = new EventSource(run.events_url);
source.addEventListener('progress', e => console.log(JSON.parse(e.data)));
source.addEventListener('agent_message', e => console.log(JSON.parse(e.data).text));
source.addEventListener('report_block', e => console.log(JSON.parse(e.data)));
source.addEventListener('reset', () => { /* 이전 시도의 임시 설명·리포트를 지웁니다. */ });
source.addEventListener('completed', async () => {
  source.close();
  const saved = await (await fetch(`/v1/analyses/${run.id}`)).json();
  console.log(saved.result); // 최종 화면은 저장된 결과로 확정
});
source.addEventListener('failed', () => source.close());
```

상태: `queued`, `running`, `completed`, `failed`, `cancelled`. 취소는 `POST /v1/analyses/{id}/cancel`, 실패/취소 후 재시도는 `/retry`입니다. 재시도 응답을 받으면 이전 임시 화면을 지우고 스트림을 새로 여세요.

SSE는 `id`, `event`, JSON `data` 형식입니다. `data.attempt`는 실행 시도 번호입니다. report_block에는 `id`, `text`, `evidence_refs`가 있습니다. `(attempt, block.id)` 또는 SSE 이벤트 ID로 중복 렌더링을 막으세요.

- EventSource 자동 재연결은 `Last-Event-ID`를 사용합니다.
- 새 연결에서 직접 이어 보려면 `?after=<마지막 이벤트 ID>`를 사용합니다. 헤더가 있으면 우선합니다.
- 다른 분석의 커서나 존재하지 않는 커서는 400입니다.
- 재시도/작업 회수 시 이전 시도의 이벤트는 제외하고 `reset`으로 새 초안을 시작합니다.
- 완료/실패 이벤트 후 `.close()`해야 반복 재접속하지 않습니다.
- 연결 장애 시 분석 조회 API로 이미 완료됐는지 확인할 수 있습니다.
- `failed` 이벤트의 `code=cancelled`는 사용자 취소입니다.
- `agent_message`와 완료 전 리포트는 초안입니다. 취소되면 확정 결과로 표시하지 않습니다.
- 재연결은 새 분석을 만들지 않습니다.
- `result.is_mock=true`이면 모의 결과임을 표시하고 `null` 금액을 0원으로 바꾸지 마세요.

API 오류: 400(커서), 404(없는 리소스), 409(버전/요청 충돌·상태 오류·미완료 결과), 413(크기 초과), 422(형식 오류). 등록 응답은 202, 시나리오 저장은 201입니다.

### PDF 비용 항목 사전 검사

FE 커밋 `95424cc`의 업로드 화면과 동일한 `POST /api/inspect-documents`를 제공합니다.
실제 화면에서 사용하려면 개발 프록시나 웹 서버에서 **이 경로만** FastAPI로 전달하세요.
현재 FE Express가 같은 경로를 처리하므로 BE2만 실행해도 호출 대상이 바뀌지는 않습니다.
서버의 PATH에 Poppler의 `pdftotext` 실행 파일이 필요합니다.

요청의 `documents`에는 파일별 `name`, `sourceType`, `sizeBytes`, `base64Data`를 넣습니다.
FE가 함께 보내는 ID·페이지 수·사양은 문서 근거로 사용하지 않습니다. PDF당 15 MiB,
전체 JSON 50 MiB 한도입니다. 원문 없는 샘플·메타데이터, 텍스트 없는 스캔, 손상된 PDF는
`error`와 `code`로 응답합니다. 문서 하나라도 읽지 못하면 전체 검사를 실패 처리합니다.

성공 응답에는 번호순 11개 `items`, `inspectedAt`, `modelUsed`가 있습니다.
각 항목의 `existsInDocument`는 읽은 텍스트 한 줄에서 등록된 항목명 또는 별칭을 찾았다는 뜻입니다.
첫 일치 행과 파일명을 반환합니다. 이미지 속 표, 미등록 표현, 줄바꿈으로 나뉜 항목은 놓칠 수 있습니다.
금액 검증이나 시장 추정은 수행하지 않으며 `estimatedValue`는 "-"입니다.
이 검사 결과를 금액으로 합산하지 마세요. PDF와 검사 결과는 이 경로에서 DB에 저장하지 않습니다.

### 파일에 없는 비용 항목 선택

`POST /api/inspect-documents`의 `costItems`가 README에 정의된 25개 행의 표시 기준입니다. 기존 `items`의 11개 번호와 섞지 마세요. FE는 `costItems`를 순회해 `choices`가 빈 배열이면 근거 파일과 행을 표시하고, 나머지는 공란 유지(기본) 또는 추천값 사용 중 하나를 선택하게 합니다. 예를 들어 4번 상수도만 빠졌다면 4번에만 선택지를 표시합니다. 명칭은 있으나 금액이 없는 행은 명칭이 확인된 상태로 유지합니다. 모든 문서를 읽은 뒤 판정하며, 검사 오류에서는 선택지를 표시하지 않습니다.

선택은 스냅샷 최상위 `missingCostChoices`에 비용표 번호별로 보냅니다. 예: `{"4":"blank","25":"recommended"}`. 재검사 후 문서에서 확인된 행의 이전 선택은 제거하세요. 추천 금액은 BE1이 제공해야 하며, 이 필드는 금액이나 계산 결과를 바꾸지 않습니다. 새 FE에서는 미확정 추천을 ‘추천값 대기’로 표시하세요.

### 25개 비용 항목의 기간별 예측표

FE `c907970`의 대시보드는 `CustomAnalysisResult.forecast25Data`를 읽습니다.
BE2 워커는 BE1 어댑터가 같은 형태로 제공한 선택 필드 `forecast25Data`를 분석 이력에 보존합니다.
`GET /v1/analyses/{id}` 및 `/export`의 `result.forecast25Data`에서 읽을 수 있습니다.
기간은 `yMinus1`, `y0`, `yPlus1`부터 `yPlus4` 순이며, 행 키는 문자열 `1`부터 `25`까지입니다.
각 셀은 원 단위 정수입니다. 해당 값이 없는 셀을 0원으로 채우지 마세요.
완전한 표를 제공할 수 없는 어댑터는 필드를 생략할 수 있습니다.
기존 모의 어댑터도 이 필드를 생략합니다. FE의 `POST /api/analyze` 및 `/api/chat`은
계속 FE Express가 처리합니다. BE2 이력을 화면에 표시하려면 해당 분석 ID로 조회한 결과를 연결해야 합니다.

### 대시보드 이력 저장과 PDF 다운로드

FE `c907970`의 `AnalysisHistoryEntry`를 BE2 DB에 버전별로 저장할 수 있습니다. Express에서 분석한 결과와 요약 없이 열린 화면(`result: null`) 모두 지원합니다. 이 기록을 저장해도 계산 워커는 실행되지 않습니다. 최신 스키마는 `be2 init`으로 적용합니다.

| 동작 | 경로 | 처리 |
| --- | --- | --- |
| 저장 | `PUT /v1/dashboard-history/{historyId}/revisions/{revision}` | 최초 버전은 1. 새 버전은 201, 같은 버전·같은 내용 재전송은 200. 버전 누락이나 다른 내용과의 충돌은 409 |
| 복원 | `GET /v1/dashboard-history/{historyId}` | 최신 저장본. `?revision=1`처럼 버전을 지정해 과거 이력을 조회 |
| 보고서 | `GET /v1/dashboard-history/{historyId}/report.pdf?revision=1` | 해당 버전의 한글 PDF 첨부 파일. 없는 이력이나 버전은 404 |

FE 연동 지점은 `App.tsx`의 분석 완료·이력 복원, `CostForecastSection.tsx`의 편집 완료, `DashboardPreviewPage.tsx`의 다운로드 버튼입니다. FE 서버에서 `/v1/dashboard-history/`를 BE2로 전달하세요. 현행 FE의 버튼은 다운로드 알림만 표시합니다.

```javascript
// 최초 저장 전 생성한 UUID를 entry.id와 함께 보관합니다. 다른 분석에는 별도 UUID를 사용합니다.
async function saveHistory(historyId, revision, entry, edits, token) {
  const documents = entry.documents.map(({ base64Data, ...metadata }) => metadata);
  const snapshot = { entry: { ...entry, documents }, edits };
  const url = `/v1/dashboard-history/${historyId}`;
  const res = await fetch(`${url}/revisions/${revision}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
    body: JSON.stringify(snapshot),
  });
  if (!res.ok) throw new Error(`이력 저장 실패 (${res.status})`);
  return `${url}/report.pdf?revision=${revision}`; // 다운로드 시 같은 인증 헤더로 fetch 후 Blob 사용
}
```

편집본 예시는 `edits: {cells: {"1": {y0: 0, yPlus1: 75000}}, periods: []}`입니다. 매 버전에 해당 분석의 누적 편집값을 보냅니다. 셀 키는 FE의 25개 행과 6개 기간을 사용하며, 값은 원 단위 정수입니다. 기간을 편집하면 변경한 기간의 `key, label, startDate, endDate, months`를 보냅니다. 복원할 때는 선택한 이력의 추출표 또는 FE 기본 예시표에 해당 이력의 편집값만 적용합니다. 저장 충돌 시 최신 버전을 조회해 사용자 변경을 비교합니다.

보고서는 문서 이름·분석 조건·저장된 요약과 권고·비용표를 담습니다. FE가 추출표를 제공하지 않은 경우 예시 금액을 생략합니다. 직접 입력한 금액에는 별표를 붙입니다. FE가 추출할 때 빈 값을 0으로 변환할 수 있으므로 추출표만으로 실제 0원과 누락을 구별할 수 없습니다. 이력 API는 PDF 원문의 `base64Data`를 받지 않습니다. PDF 다운로드에도 로그인 토큰이 필요합니다.

PDF 사전 검사기는 대시보드의 `감가상각비_GPU_System`, `외주용역비_NW운영` 등 표에 쓰이는 명칭도 11대 검사 항목에 대응시킵니다. 보고서의 한글 글꼴은 패키지에 포함한 나눔고딕을 사용합니다. [글꼴 원본 및 라이선스](https://github.com/google/fonts/tree/main/ofl/nanumgothic)

### 로그인 유형 선택

FE의 Firebase Auth 로그인을 기준으로 한다. BE2 실행 환경에 `BE2_FIREBASE_PROJECT_ID`와 `BE2_FIRESTORE_DATABASE_ID`를 FE의 `firebase-applet-config.json`과 동일하게 지정한다. 예시는 `.env.example`에 있다. 두 값은 식별자이며 서비스 계정 키는 필요 없다. Google 인증서 및 Firestore REST API에 HTTPS로 접근할 수 있어야 한다.

- 회원은 Firebase SDK의 `getIdToken()`으로 발급한 ID 토큰을 `Authorization: Bearer <token>`으로 보낸다. FE는 업로드 미리보기, 선택 확정, 이용 요금 견적에 적용한다. 인증 실패 시 게스트로 재시도하지 않는다.
- 서버는 서명, 만료, 프로젝트와 발급자를 검증한 후 같은 사용자의 Firestore `users/{uid}`에서 `accountType`을 확인한다. 프로필이나 유형 누락은 409, 인증 오류는 401, 읽기 권한 부족은 403, 외부 서비스 연결 장애는 503이다.
- BE2 이력 API에도 같은 토큰을 사용할 수 있다. 프로젝트와 UID로 이력 소유자를 구분한다. 기존 Firestore 이력은 그대로 유지하며 별도 DB와 자동 동기화하지 않는다. 회원 로그아웃은 Firebase SDK에서 처리한다.
- FE 프록시는 `/v1/usage`, `/v1/auth`, `/v1/dashboard-history`와 기존 BE 경로를 전달한다.

### 기존 로컬 계정 호환 모드

아래 가입 및 로그인은 Firebase 프로젝트를 지정하지 않은 기존 환경에서만 사용한다. Firebase 환경에서는 로컬 가입과 로그인이 비활성화된다.


1. 로그인 창을 열 때 인증 없이 `GET /v1/auth/account-types`를 호출합니다. 배열 순서대로 `label`과 `description`을 표시합니다.
2. **운영자**는 `operator`, **사용자**는 `tenant`입니다. 로컬 FE는 가입 시 아이디와 비밀번호를 보낸 뒤 최초 로그인에서 선택한 `accountType`을 보냅니다. 다음 로그인에는 유형을 생략할 수 있습니다. 운영자에게 다른 계정의 이력 조회 권한이 생기지 않습니다.
3. 가입은 `POST /v1/auth/register`로 요청합니다. 성공하면 201과 `username`, `accountType`을 반환합니다. 이미 사용 중인 아이디는 409입니다. 아이디는 유형을 통틀어 하나만 등록할 수 있습니다.
4. 로그인은 `POST /v1/auth/login`으로 요청합니다. 응답의 `access_token`을 이력 요청의 `Authorization: Bearer <token>` 헤더에 넣고, 응답의 `accountType`으로 화면을 구분합니다.
5. 세션을 복원할 때 같은 인증 헤더로 `GET /v1/auth/me`를 요청하면 `username`과 `accountType`을 반환합니다. 세션은 24시간 유효하며 `POST /v1/auth/logout`으로 종료합니다.

최초 로그인 요청 예시

```json
{"username":"사용자1","password":"개발용예시비밀번호","accountType":"tenant"}
```

아이디는 대소문자를 구분하는 1~64자의 문자·숫자·밑줄·점·하이픈입니다. 비밀번호는 공백을 포함해 8~128자입니다.

| 로그인 요청 | 처리 |
|---|---|
| 유형이 없는 계정에서 처음 선택 | 비밀번호 검증 성공 시에만 유형을 한 번 저장합니다. |
| `accountType` 생략 또는 `null` | 기존 아이디·비밀번호 방식으로 처리합니다. 저장된 유형을 유지하며 미지정 상태는 `null`입니다. |
| 인증 정보 불일치 | 401. 저장된 유형을 알려주지 않습니다. |
| 인증은 맞지만 유형 불일치 | 409. 토큰 발급 없이 유형을 다시 선택하도록 안내합니다. |
| 정의되지 않은 유형 | 422. 지원하는 두 유형 중 하나를 보내세요. |

### 유형별 분석

분석 요청에 회원 또는 게스트가 받은 `Authorization: Bearer <token>`을 사용합니다. 게스트는 `POST /v1/usage/guests`에 `{"accountType":"tenant"}` 또는 `{"accountType":"operator"}`를 보내 임시 세션을 발급받습니다. DB에는 토큰 해시, 유형, 만료 시각만 저장하고 다음 게스트 세션 생성 시 만료 행을 정리합니다. 유효 기간은 24시간입니다. FE에서 직접 비회원 견적을 선택한 경우만 요청 단위로 발급합니다. `GET /v1/usage/profile`로 선택된 유형을 확인합니다. 회원 전용 이력과 PDF는 게스트에게 열리지 않습니다.

**운영자**는 `POST /v1/intake/preview`의 multipart `files`와 `specs`를 사용합니다. 아래 JSON에서 marginRate만 제외한 공통 조건을 specs에 문자열로 전달합니다. 동일 냉각 방식의 여러 모델을 함께 분석할 수 있습니다. `gpuSystems`의 첫 행은 대표 필드와 일치해야 하며 같은 모델의 수량은 한 행에 합산합니다. 누락된 비용은 BE1 추정값을 검토하고 확정합니다. 인증 없는 기존 BE1 요청은 부분 입력과 호환됩니다. 이 유형 구분으로 원본 분석의 소유권까지 제한되지는 않습니다.

**이용자**는 `POST /v1/usage/quote`로 다음 형식의 JSON을 전달합니다. 계정 유형과 원가는 서버에서 확인합니다.

```json
{
  "commencementDate": "2026-10-01",
  "usageDuration": "12개월",
  "gpuSystemType": "1_NVIDIA DGX H100",
  "gpuCount": "12",
  "storageCapacity": "표준형 권장 스토리지 필요량",
  "diaBandwidth": "10 Gbps",
  "marginRate": "20"
}
```

- BE1이 지원하는 시작일은 2026년 10월부터 2030년 12월까지 매월 1일입니다. 1~60개월, 양의 개수와 대역폭을 받습니다. 이용자(회원·게스트) 견적은 GPU System 1종만 허용하며 여러 대는 `gpuCount`로 지정합니다. 2행 이상은 HTTP 422로 거절합니다. 기간은 `1년 (12개월)` 형식도 지원합니다. 단위가 없는 대역폭은 Gbps입니다.
- 응답은 대시보드의 CustomAnalysisResult 구조입니다. `usageQuote`에 baseCost, markup, totalFee, averageMonthlyFee, systemUnit, usageMonths, marginRate와 모델 가정이 들어갑니다. 이력 저장 시 원래 조건과 요금 결과가 일치하는지 서버에서 확인합니다.
- 기간 중 BE1의 25개 월별 비용을 더하고 원 단위로 반올림합니다. 사용 전 비용은 제외하고 감가상각에 반영된 설비 투자비를 별도 가산하지 않습니다. 마진율은 FE의 원가 가산 방식으로 해석합니다. 마진 금액은 기준 원가 × 입력값 ÷ 100, 총액은 원가와 마진의 합, 월평균은 총액 ÷ 개월 수입니다. 각 표시 금액은 0.5원부터 올립니다. 0%도 명시적으로 입력할 수 있습니다. 실제 계약 요금 적용 범위는 팀 확인이 필요합니다.
- 만료 401, 다른 유형의 요청 403, 입력 오류 422, BE1 모듈 부재 시 요금 조회 503입니다. BE2 단독 API 문서에는 BE1이 제공하는 동적 업로드 경로가 제외됩니다.

### 이력 목록 복원과 A/B 비교

로그인 후 `GET /v1/dashboard-history?limit=30&offset=0`으로 해당 계정의 최신 이력 요약 목록을 복원합니다. 분석 순번 내림차순으로 정렬하며 한 번에 최대 100개까지 받습니다. 인증 도입 전의 이력은 소유자를 확인할 수 없어 DB에 보존하고 계정 목록과 API 접근에서 제외합니다. FE 프록시는 `/v1/auth/`와 이력 경로 모두에서 인증 헤더를 전달해야 합니다.

- `POST /v1/dashboard-history/summaries`에 `{"historyIds":["<UUID>"]}`를 보냅니다. 1~30개까지 요청할 수 있습니다. `items`는 각 이력의 최신 버전 번호, 제목, 메모, 생성 시각, 순번, 분석 요약을 요청 순서로 반환합니다. 중복 UUID는 한 번만 처리하며, 저장되지 않은 UUID는 `missingIds`에 담깁니다. 분석 결과가 없으면 요약은 null입니다.
- `POST /v1/dashboard-history/compare`에 `{"left":{"historyId":"<UUID A>","revision":1},"right":{"historyId":"<UUID B>","revision":2}}`를 보냅니다. 반환된 `left.snapshot`과 `right.snapshot`으로 상세·확대 화면을 구성합니다. 오른쪽에서 추가·제외된 서류 이름은 각각 `addedDocuments`와 `removedDocuments`에 담깁니다. FE와 동일하게 원본 파일명(없으면 표시 이름)을 비교하며, 파일 내용 변경을 판별하지 않습니다. 같은 이력의 두 버전도 비교할 수 있습니다. 어느 한 버전이라도 없으면 404입니다.
- 비용표와 핵심 지표는 저장 당시 값을 사용합니다. 비교 요청은 BE1 계산이나 분석 워커를 실행하지 않습니다.
