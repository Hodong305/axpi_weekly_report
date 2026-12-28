# axpi_weekly_report

MTC AX/PI팀이 매주 내는 **제조 AI 동향 소식지 "글로벌 FAB 제조 AX Weekly News"**를 만드는 저장소입니다.
매주 월요일에 직전 주(월~일) 7일의 공개 기사를 사외에서 모으고(Part 1), 같은 월요일에 고르고 써서 검토한 뒤(Part 2 · 사내 또는 사외에서 편집), 화요일 07시에 사내 메일로 발행합니다.

- 기준 문서: [`docs/MTC-AX-Unified-Design-v4.7.md`](docs/MTC-AX-Unified-Design-v4.7.md) (설계서, 모든 규칙의 원본)
- 에이전트(Claude Code·Codex·Gemini CLI)용 작업 규칙: [`AGENTS.md`](AGENTS.md)
- 비개발자용 설명(그림 포함): [`docs/process/소식지-발간-프로세스.md`](docs/process/소식지-발간-프로세스.md)
- 기본 브랜치는 `main`입니다.

## 전체 흐름 (한눈에 보기)

전체 흐름은 두 파트입니다. 같은 월요일에 Part 1(소스 수집)을 사외 PC에서 하고, Part 2(편집·검토)를 사내 또는 사외 PC에서 한 뒤 화요일 07시에 발행합니다. 그림을 누르면 크게 볼 수 있습니다.

| Part 1 · 소스 수집 | Part 2 · 편집·발행 |
|---|---|
| [![Part 1 소스 수집](docs/diagrams/part1-collect.png)](docs/diagrams/part1-collect.png) | [![Part 2 편집·발행](docs/diagrams/part2-edit-publish.png)](docs/diagrams/part2-edit-publish.png) |

그림 원본(Mermaid)과 설명은 [`docs/diagrams/`](docs/diagrams/)에 있습니다. 그림 속 모양은 오른쪽 그림 우상단 범례를 따릅니다: 노란 사다리꼴은 사람이 판단·승인하는 곳이고, 나머지는 프로그램·AI가 자동으로 진행합니다.

**사내·사외가 갈리는 기준과 차이**: 수집은 인터넷이 필요해 항상 사외에서 합니다(수집 PC는 인터넷 접속 제한이 없어야 합니다. 클라우드 세션이면 환경의 네트워크를 '제한 없음'으로 설정하세요). 편집을 시작하는 `python -m internal run`을 그 PC에서 처음 실행할 때 "이 PC는 사내 PC입니까?"를 한 번 묻고 답을 기억합니다. 사내로 확인될 때만 사내 프로세스로, 그 밖(답이 `2`·Enter이거나 답할 사람이 없을 때)에는 사외로 진행합니다.

두 흐름의 단계별 차이(패키지 받는 방식, 모델, 분야를 정하지 못한 기사, 형식 오류, 판단 기록 위치, 발송)는 위 Part 2 그림의 파랑(사내)·분홍(사외) 박스에 있습니다. 그림에 없는 차이는 두 가지입니다.

| | 사내 프로세스 | 사외 전체 진행 |
|---|---|---|
| 수집 단계 재조사·수동 보완 (Part 1) | 필요할 때 물음 | 묻지 않음(재조사는 바로 1회 실행, 수동 보완은 건너뜀) |
| 매주 사람이 답하는 곳 | 검토 ②·발송 확인 + 필요할 때 재채점 확인·검토 ① | 검토 ②·발송 확인만 |

사내 프로세스는 우리 팀의 판단·원고를 외부 AI로 내보내지 않으려는 운영입니다. 사외 전체 진행은 판단이 사외를 거치므로 회사 기준에서 허용되는지 먼저 확인합니다(설계서 9.12).

## 1. 설치 (처음 한 번)

Python 3.11 이상(개발은 3.14에서 확인)이 필요합니다.

```bash
git clone https://github.com/Hodong305/axpi_weekly_report
cd axpi_weekly_report
python -m venv .venv
. .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m pytest -q           # 모두 passed면 설치 완료
```

선택 설치:
- 봇 차단·자바스크립트 페이지 재시도: `pip install playwright && playwright install chromium`
- PDF 본문은 `markitdown[pdf]`(requirements에 포함)로 읽습니다.

설정 파일:

| 파일 | 할 일 |
|---|---|
| `mail.local.yaml` | `mail.local.example.yaml`을 복사해 SMTP 정보와 받는 사내 주소를 채웁니다(저장소에 올리지 않음). 비밀번호는 파일에 쓰지 않고 환경변수 `MTCAX_SMTP_PASSWORD`에 넣습니다. Gmail은 앱 비밀번호를 씁니다 |
| `config.yaml` → `internal.llm` | 사내 모델 서버(`base_url`, `model`, API 키 환경변수 이름 `INTERNAL_LLM_API_KEY`). 사내 모델 없이 시험하려면 `--llm-backend file` |
| `config.yaml` → `internal.newsletter_theme` | 소식지 레이아웃. 현재 기본은 `S6`(레이더 매거진) |

자세한 사외 PC 준비 체크리스트는 [`docs/SETUP-home.md`](docs/SETUP-home.md)에 있습니다.

## 2. Part 1 · 월요일 오전: 사외 수집

```bash
python -m collector window                                   # 이번 issue_week(예: 2026-W49)와 기간 확인
python -m collector prompt --issue-week 2026-W49             # work/2026-W49/prompts/ 에 T1~T4·B 탐색 프롬프트
```

1. 프롬프트 파일을 **수정 없이** Claude·GPT·Gemini(웹 검색 켜기, Gemini는 Deep Research 권장)에 넣고, 답을 그대로 `work/2026-W49/candidates/{claude|gpt|gemini}-{T1|T2|T3|T4|B}.json`에 저장합니다. 모델 앱에 한 번만 넣으려면 `python tools/combine_prompts.py combine --issue-week 2026-W49`로 만든 `ALL.txt`를 쓰고, 답은 `split`으로 나눕니다.
   세 모델 모두 돌리는 것이 기본이며, Claude Code로 수집하면 에이전트가 직접 웹 검색해 `claude-*.json`을 씁니다. 빠진 모델이 있으면 리포트 맨 위에 경고가 나옵니다.
2. 사람이 찾은 URL은 `work/2026-W49/manual/urls.txt`에 한 줄씩 적습니다. 지난 호에 놓쳐 이번 호에 싣기로 한 소식은 `manual/missed.yaml`에 `- url:`과 `note:`로 적습니다(직전 한 주까지, 출처 아래 '지난주 주요 소식으로 보완' 표시).
3. 수집과 발송:

```bash
python -m collector run --issue-week 2026-W49                # 원문 수집·추출·검증 → out/2026-W49/ 리포트
python -m collector package --issue-week 2026-W49 --send     # 압축 intake·리포트·manifest(·이미지 묶음)를 사내 메일로
```

- 후보는 두 갈래로 모읍니다. **고정 목록 순회(코드)**: 등록 발행처 피드(기간 시작까지 다음 쪽 넘기기, 제목 필터, 업계 매체는 제목+요약의 제조 현장 필터, 기간을 덮지 못한 피드는 리포트 맨 위에 경고)와 **검색어 순회**(`queries.yaml`의 `news_search`: 경쟁사 × 제조 키워드, 분야별·업계 매체 검색어를 Bing 뉴스 RSS로)를 `run`이 매주 같은 방식으로 돕니다. **넓은 웹 탐색(LLM)**: Claude·GPT·Gemini가 찾은 후보 파일. 검색어 순회의 이용 조건은 회사 기준으로 확인하고, 문제가 되면 `news_search.enabled: false`로 끕니다.
- 리포트(`out/2026-W49/mtc-ax-2026W49-report-r{n}.md`)에 "재조사 필요"가 있으면 `prompt --resurvey`로 T1~T4·B 다섯 주제를 다시 찾고 `run`을 다시 합니다.
- **탐색 완료 검사**: 리포트의 '탐색 완료 검사' 표에 모델 × 주제(15개) 작업 상태가 나옵니다. 빠진 작업·끝나지 않은 재조사가 있으면 `package`·`send`가 멈춥니다. 빠진 탐색을 채우고 `run`을 다시 하거나, 그래도 진행하려면 `package --approve-incomplete "사유"`로 승인을 남깁니다.
발행 주차를 지정한 검토본은 `python -m runner request 2026-W51`로 요청한다. 일요일에는 다음 월요일과 일치하는 `W51`도 허용한다. 선수집 후 종료 경계를 지나 같은 전체 주차로 다시 실행한다. 부분 성공은 재탐색 대상이며 재조사 사유가 남으면 승인 대기로 전환한다. 사외 재채점은 지면 전환 또는 큰 점수 차이와 경쟁사 미게재 후보에 독립 평가를 적용한다.

- **주간 실행기**: `python -m runner weekly`가 위 순서와 사내 단계를 상태와 함께 이어서 돌립니다(실패한 탐색 작업만 다시, 검토 요청에서 멈춤). 화요일 발행은 `python -m runner publish`. 설정·예약은 [`docs/process/주간-자동-실행.md`](docs/process/주간-자동-실행.md). 자동 탐색 재시도는 같은 작업 범위의 앞선 후보를 보존합니다.
- 첫 발송 전에는 `python -m collector send --issue-week 2026-W49 --dry-run`으로 확인합니다.
- 지난주를 건너뛰었을 때만 모든 명령에 `--weeks 2`를 붙입니다.

에이전트가 할 때의 규칙(결과 JSON을 직접 고치지 않기 등)은 [`AGENTS.md`](AGENTS.md)를 따릅니다.

## 3. Part 2 · 월요일 편집·검토 → 화요일 07시 발행

메일로 받은 첨부를 한 폴더(예: `package/`)에 두고 실행합니다.

```bash
python -m internal run --package package/          # S1~S8. 검토 지점에서 멈추고 답을 기다린다
python -m internal resume --answer "1"             # 멈춘 검토 요청에 답하고 이어서(비대화형)
python -m internal status                          # 진행 상태
```

편집자가 답하는 곳은 아래와 같습니다(형식은 설계서 9.2). 재채점 확인과 검토 ①은 사람이 판단할 것이 있을 때만 나옵니다. 답 끝에 `#이유`를 붙이면 편성 수정 이력(`log/selection-edits.jsonl`)에 남아 나중에 규칙을 다듬는 근거가 됩니다.

| 지점 | 보는 것 | 흔한 답 |
|---|---|---|
| 재채점 확인(경계를 넘을 때만) | 다시 채점하면 핵심↔단신이 바뀌거나, 게재 하한 바로 아래로 빠졌던 기사가 게재되는 경우의 요약·두 점수 | `1`(핵심), `2 #근거가 매체 보도뿐`(단신), 빠졌던 기사면 `3`(게재하지 않음) |
| 검토 ① 선정(필요할 때만) | 자동 편성표(핵심·단신·대기)와 `[확인할 점]`(보류 사건·중복 의심·경계 동점). 없으면 자동 승인 | `1`(그대로 승인), `2) 3=핵심, 4=빼기 #이유` |
| 검토 ② 머리부·제목 | 헤드라인·한 줄 요약·제목 후보, 남은 경고, 실을지 확인할 후보(`K`: 하한 바로 아래·당사·경쟁사·여러 매체 보류 소식), 실리지 않은 중요 후보(`M 누락 점검`, 전체 추적 `review/{주차}-trace.csv`) | `승인`, `A2 B1 C1 …`, 후보를 올릴 때 `K1=단신` |
| 발송 확인 | 분량·출처·경고 요약 | `1`(발송본 생성), `2`(검토 ②로) |

**경쟁사 레이더(S6 기본 레이아웃)**: 사내·사외 상관없이 **AI가 초안을 쓰고 편집자는 특이사항만 고칩니다.** 원고 단계(S7)에서 AI가 칩메이커 기사마다 `area`(팹 영역)·`stage`(계획·실증·적용·확대)·`company`를 판정 기준대로 채운 `review/{주차}-radar.yaml`이 생기고, 초안 요약이 검토 요청 ②와 발송 확인 화면에 나옵니다(검토 ② 미리보기에도 레이더가 채워져 보입니다). 이상한 칸만 고치고 발송 확인에서 `1`을 고르면 됩니다. 손대지 않으면 초안대로 실리고, AI 판정이 실패해 비어 있는 기사는 경고로 알려 줍니다. 경쟁사 칩메이커 소식이 하나도 없는 주에도 레이더 섹션은 같은 형식으로 실리고, 표에 '이번 주 소식지 내에 경쟁사 칩메이커의 제조 AX관련 소식 없음' 한 줄이 들어갑니다. 레이더의 설계 의도와 영역·단계 판정 기준(한 기사는 한 칸, 가장 앞선 단계 하나 등)은 설계서 9.8 '경쟁사 레이더'에 있고, 실제로 채운 예시는 [`docs/samples/radar-2026-W48.yaml`](docs/samples/radar-2026-W48.yaml)입니다.

결과물은 `out_internal/{주차}/`에 생깁니다.
- `[W49] 글로벌 FAB 제조 AX Weekly News.html`: 소식지(이미지 내장, 브라우저로 열림). 이름은 `config.yaml`의 `internal.newsletter_file_name`으로 정하며, 메일 첨부 파일 이름도 같습니다
- `newsletter.eml`: 소식지를 메일 본문으로 바로 보낼 때의 초안. 메일 프로그램으로 열어 받는 사람을 넣고 보냅니다
- `newsletter.txt`: 텍스트본

**사내·사외 구분**: 이 PC에서 처음 `run`을 하면 "이 PC는 사내 PC입니까?"를 묻습니다. `1`이면 사내 프로세스, `2`나 Enter면 사외 전체 진행(결과물만 사내로 반입)이고, 답은 PC에 기억됩니다(`.mtcax-local.yaml`, 보기·바꾸기 `python -m internal where [--set internal|external | --clear]`). `resume`은 시작한 환경을 따릅니다. 따로 설정할 것은 없습니다. 사람이 답할 수 없는 자동 실행에서만 `--profile internal|external`을 붙입니다. 사외에서는 `config.external.yaml`이 덮어써져 사람 확인이 검토 ②·발송 확인으로 줄고, 모델 응답의 형식 오류는 코드가 고칩니다. 사내 기본 실행은 바뀌지 않습니다(설계서 9.12).

**지난 호 중복 배제**: 최근 4개 호(`ledger_compare_issues`)에 실린 기사(핵심·단신)는 이번 주 사건마다 전부 비교합니다. 같은 소식을 다른 매체가 다시 보도한 경우도 찾아 새 사실이 없으면 빼고, 변화가 있으면 '지난 호 보도 후속'으로 싣습니다. 비교 기준은 사건 대장(`ledger/events.jsonl`)이므로, 발행한 PC의 대장을 다음 주 편집 PC로 그대로 이어 써야 합니다.

**보강 수집(사외, 종료 코드 5)**: AI가 분야를 정하지 못한 기사가 있으면 `work/{주차}/manual/supplement.json`을 남기고 멈춥니다. `python -m collector prompt --issue-week {주차} --supplement`(보강 탐색 프롬프트, 답은 `candidates/{claude|gpt|gemini}-supplement.json`) → `python -m collector run` → `python -m collector package` → `python -m internal resume` 순서로 한 번 진행합니다. 기사 본문 속 링크는 수집기가 자동으로 따라갑니다. 대상은 본문으로도 분야를 정하지 못한 기사 전부이고(본문을 읽고 '관련은 있으나 약함'으로 판정된 기사와 반도체 밖 전이 사례는 보강하지 않습니다. 그중 경쟁사·당사·세미콘 기사는 채점으로 보내 점수로 지면을 정합니다), 보강은 건너뛸 수 없습니다(새 패키지 없이 `resume`하면 다시 멈춤). 네트워크 차단처럼 수집을 할 수 없을 때만 `python -m internal resume --skip-supplement "사유"`로 넘어갑니다.

**핵심 기사 이미지 수집(사외, 종료 코드 5)**: 편성 뒤 핵심 기사 자료 중 이미지가 없는 자료를 `work/{주차}/manual/media-docs.json`에 적고 멈춥니다. `python -m collector run` → `python -m collector package` → `python -m internal resume` 순서로 한 번 진행하면 언론·기타 원문에서도 대표 이미지 후보를 받고, 원고 단계에서 모델이 기사 대상을 보여 주는 사진이나 요약의 핵심 수치를 담은 인포그래픽만 고릅니다(단체·기념 사진, 인물, 로고, 무관한 차트는 제외, 없으면 싣지 않음). 받을 수 없을 때만 `--skip-media "사유"`.

**원문 링크**: 수집 레코드는 원문 주소(`source_url`, 필수)와 본문 속 링크(`links[]`, 최대 30개)를 함께 남깁니다.

사내 모델 없이 사람·에이전트가 모델 역할을 하려면 `--llm-backend file`을 씁니다. 요청은 `review/{주차}-llm/NNNN-단계.request.json`에 쓰이고, 같은 번호의 `.response.json`을 쓰면 `resume --llm-backend file`로 이어 갑니다(종료 코드 3).

## 4. 소식지 디자인

- 레이아웃은 `internal/templates/newsletter-*.html`과 `internal/templates/themes.yaml`의 테마로 정합니다. 현재 기본은 **S6 레이더 매거진**입니다.
- 메일(`newsletter.eml`)은 본문과 함께 같은 소식지 HTML을 첨부로도 담습니다. 가장 놀라운 숫자 상자에도 숫자 타일처럼 '기사 NN · 분류'가 붙습니다.
- S6 기본 레이아웃 규칙(2026-12-07): 목차 번호·제목 링크와 Top 앵커, 기사 끝 RETURN(→ 목차), 모든 출처 원문 링크(더 볼 거리 포함), 두 분류면 뱃지 2개, 새 마스트헤드·메타 바, 지면마다 칩메이커 먼저·정렬 뒤 번호, 호수·읽는 시간·레이더 '소식 없음' 행 삭제. 발송 확인에서 `[레이아웃 점검]`이 통과해야 발송본을 만듭니다.
- S6 구성: 머리띠 → 헤드라인·요약 → 이번 주 브리핑 → **경쟁사 레이더** → 숫자로 보는 이번 주(맨 앞에 가장 놀라운 숫자, 2열 타일은 같은 행끼리 높이를 맞춤) → 이번 주 핵심 → 단신 → 더 볼 거리(항목 사이 한 줄 띄움). '이번 호 용어 사전' 섹션은 싣지 않고, 본문 용어에 마우스를 올리면 뜨는 툴팁만 둡니다. 분야 칩은 칩메이커·설비사·제조 AI 솔루션·Physical AI.
- 게재하지 않는 소식(2026-12-19): 지난 호에 실린 사건(새 사실 없는 재보도), 단순 인사 소식(사외이사·임원 선임 등), 단순 공급계약은 점수와 관계없이 싣지 않습니다(설계서 9.5). 재보도는 사건 대장 대조가, 인사·공급계약은 1·2단계 프롬프트의 모델 판단이 막고, 남은 것은 검토 단계에서 편집자가 뺍니다.
- 메일 호환을 위해 표 기반 배치와 인라인 스타일만 씁니다. 원격 이미지·스크립트는 넣지 않습니다(코드가 검사).
- 머리띠: `글로벌 FAB 제조 AX Weekly News` · 두 줄 부제 · 주차와 '매주 화요일 07시 발행', 노란 띠에 발행 팀과 기간(`config.yaml`의 `newsletter_*`). 단신도 제목 위에 분야 카드가 붙고, 다른 분야의 회사·제품을 한 축으로 다루는 기사는 그 분야 카드도 함께 붙습니다(예: 칩메이커·설비사). 반도체 장비 회사는 '설비사'로 부르고, 주체가 설비사면 설비사 카드가 함께 붙습니다. 기사 제목은 회사·기관 이름으로 시작합니다(어려우면 `기업 이름, …`). 칩메이커 카드는 항상 맨 앞이고, 단신에서는 당사 칩메이커 기사가 맨 앞이다(2026-12-28).
- 경쟁사 레이더(2026-12-06 누적 레이더): 발송한 호마다 레이더 칸을 `ledger/radar.jsonl`에 쌓아, 회사 × 영역 칸마다 계획·실증·적용·확대 **단계 기둥**(소식 하나 = 사각형 하나, 같은 사건의 재보도는 한 번만)으로 보여 줍니다. 이번 주 기사는 붉은 테와 기사 번호 배지(누르면 기사로)로 표시합니다. 본문에는 당사(삼성전자, 맨 첫 행·옅은 회색 음영)와 이번 주 소식이 있는 경쟁사만 싣고, 이력만 있는 경쟁사는 `전체 보기 ▼`를 누르면 용어 사전 앞의 별첨 표에서 봅니다.
- 편성 점검표: 매주 `review/{주차}-ranking.md`에 점수 순위·지표·결과·회사·한 줄과 점수 없이 빠진 자료(사유별)가 남습니다. 채점 기준을 점검할 때 봅니다.
- 링크: 이번 주 브리핑의 번호를 누르면 해당 기사로 이동하고, 기사 끝의 `▲ RETURN`을 누르면 목차(브리핑) 맨 위로 돌아오며, 기사 출처마다 `원문` 링크가 붙습니다. 원문 링크는 사내 보안 점검 전 임시 조치라 `config.yaml`의 `internal.newsletter_source_links`를 `false`로 바꾸면 빠집니다(설계서 9.8 '링크').
- 이미 만든 호를 다른 레이아웃이나 원고 사본으로 다시 그려 보기:

```bash
python tools/preview_issue.py --issue-week 2026-W48 --theme S6 --overlay review/2026-W48-radar.yaml   # → out_internal/2026-W48-preview/
python tools/render_sample.py --themes S6 B6                                                          # 견본 원고로 테마 비교
```

## 5. 원고 문체

사내 모델의 원고 작성 프롬프트(`prompts/internal-steps.md`)는 마지막 단계에서 AI 글투를 걷어내도록 되어 있습니다(humanizer 기준). 사실·수치·이름·근거는 그대로 두고, 무게만 싣는 대비, "~로 볼 만하다" 같은 맺음말, 같은 틀의 반복 같은 버릇만 고칩니다. 규칙은 설계서 9.6 "독자 맞춤 작성 기준" 11번에 있습니다. 여기에 더해 매주 원고가 다 만들어진 뒤(S7 자동 검사 다음) 원고 전체를 한 번에 다듬는 **글투 다듬기 단계**가 기본으로 돕니다. 기사마다 같은 끝말이 반복되는 것처럼 칸 하나만 봐서는 안 보이는 버릇을 고치고, 숫자·영문 이름·글자 수를 바꾼 칸은 원래 문장으로 되돌립니다(설정 `humanize_pass`).

발행 전에는 **독자 가치 5단계 점검**(L1 수집 · L2 요약 · L3 분석 · L4 시사점 · L5 실행)도 합니다. 모든 기사는 L1~L2, 핵심 기사는 L3, 전략적 의미가 큰 1~3건은 L4~L5까지 보고, 마지막으로 "이번 호를 읽은 현장 리더가 새로 알게 된 변화 한 가지와 검토할 질문 한 가지를 말할 수 있는가"를 묻습니다. 발송 확인(최종 검토)에서 `[편집 알림]`과 함께 나오며, 발송을 막지는 않습니다. 원고를 쓸 때도 같은 기준을 따릅니다. 채점 단계에서 '이전에는 어떻게 했고 무엇이 바뀌었나'를 원문에서 뽑습니다. MTC AX Insight는 해석·발전 방향·고려할 점·새로운 시각 중 기사에 맞는 것으로 쓰고, 개수 제한 없이 쓸 만할 때만 씁니다. 근거가 없거나 뻔하면 비우고 이유를 남깁니다(이유는 소식지에 실리지 않습니다). 원고 검사 뒤에는 편집장 역할의 모델이 이번 호 Insight 전체를 한 번 더 보고 유지·다시 쓰기·빼기·새로 쓰기를 정하고(설정 `insight_review`), 글투 다듬기 단계가 제목을 뺀 소식지 전반의 상투적 말투를 문맥으로 다듬습니다. 적용 단계가 안 드러난 기사, Insight를 비운 기사, 핵심이 최소 건수보다 적은 호는 발송 확인의 `[편집 알림]`으로만 알립니다. 기준은 설계서 9.6 "독자 가치 5단계 점검"에 있고 소식지 본문에는 소제목으로 붙이지 않습니다.

용어 사전의 약어는 풀이 앞에 원래 이름(영문)이 붙고(`glossary.yaml`의 `full_names`, 모든 용어에 있어야 하며 본문 용어의 마우스 툴팁에도 같은 글이 뜹니다), 'Sub Fab'·'Fab AI'처럼 업계가 영문으로 쓰는 말은 영문으로 통일합니다(설정 `term_style`).

## 6. 폴더 구성

| 경로 | 내용 |
|---|---|
| `collector/` | 사외 수집기(`window`·`prompt`·`run`·`package`·`send`·`check-sources`) |
| `internal/` | 사내 파이프라인 S1~S8, 렌더러(`render.py`), 템플릿(`templates/`) |
| `runner/` | 주간 실행기(`weekly`·`publish`·`status`) |
| `prompts/` | 탐색 프롬프트(`discovery.md`), 사내 운영·단계 프롬프트(`internal-*.md`) |
| `config.yaml`, `sources.yaml`, `queries.yaml`, `glossary.yaml` | 설정, 발행처, 검색어·경쟁사 목록, 용어 풀이 |
| `config.external.yaml` | 사외 전체 진행 프로필(`--profile external`일 때만 `config.yaml` 위에 덮어씀) |
| `schema/` | 사외 수집 결과 JSON 스키마 |
| `tools/` | 통합 프롬프트, 미리 보기, 견본 렌더, 수집 결과 비교 등 보조 도구 |
| `tests/` | 오프라인 시험(`python -m pytest -q`) |
| `docs/` | 설계서, 설치 체크리스트, 프로세스 설명, 견본, 이전 버전 |
| `work/`, `out/`, `review/`, `ledger/`, `log/`, `out_internal/` | 실행 중 생기는 작업·결과 폴더(일부는 저장소에 올리지 않음) |

## 7. 고칠 때

- 규칙을 바꾸면 설계서를 먼저 고치고, 코드와 테스트를 맞춘 뒤 `python -m pytest -q`가 모두 통과하는지 확인합니다.
- `config.yaml`·`sources.yaml`·`queries.yaml`·`prompts/`는 운영 책임자의 승인을 받고 바꿉니다.
