# axpi_weekly_report

MTC AX/PI팀이 매주 내는 **제조 AI 동향 소식지 "MTC AX Tech Brief"**를 만드는 저장소입니다.
매주 화요일에 지난 7일(지난주 화요일~이번 주 월요일)의 공개 기사를 사외에서 모으고(Part 1), 고르고 써서 사내에서 메일로 발송합니다(Part 2 · 사내 또는 사외에서 편집).

- 기준 문서: [`docs/MTC-AX-Unified-Design-v4.7.md`](docs/MTC-AX-Unified-Design-v4.7.md) (설계서, 모든 규칙의 원본)
- 에이전트(Claude Code·Codex·Gemini CLI)용 작업 규칙: [`AGENTS.md`](AGENTS.md)
- 비개발자용 설명(그림 포함): [`docs/process/소식지-발간-프로세스.md`](docs/process/소식지-발간-프로세스.md)
- 기본 브랜치는 `main`입니다.

## 전체 흐름 (한눈에 보기)

```mermaid
flowchart TD
    A["① 수집 · 사외 PC · 매주<br/>기간 계산 → 탐색 프롬프트 생성<br/>→ LLM이 후보 URL만 찾음 → 원문 수집·검증 → 패키지"]
    UA{{"사람 · 필요할 때만<br/>재조사: 자료가 기준보다 적을 때<br/>수동 보완: 못 가져온 자료가 있을 때"}}
    Q{"② 편집 시작<br/>이 PC는 사내 PC인가?<br/>PC마다 처음 한 번 묻고 기억"}
    IN["사내 프로세스<br/>패키지를 메일로 사내 반입<br/>사내 모델 서버로 판정·작성"]
    EX["사외 전체 진행<br/>패키지를 그대로 사용<br/>에이전트 또는 사외 모델로 판정·작성"]
    E["③ 판정·편성 · 자동<br/>분야 적합도 → 사건 묶음 → 채점<br/>→ 핵심·단신 편성 → 재채점"]
    UE{{"사람 · 필요할 때만<br/>재채점 확인: 핵심↔단신이 뒤집힐 때<br/>검토 ① 선정: 보류·중복 의심·경계 동점이 있을 때"}}
    W["④ 원고·검사 · 자동<br/>기사·헤드라인·요약 작성 → 숫자·출처·글자 수 검사"]
    R2{{"사람 · 매주<br/>검토 ② 헤드라인·제목 승인"}}
    R3{{"사람 · 매주<br/>발송 확인 + 경쟁사 레이더 입력"}}
    F["⑤ 발송본 · 자동<br/>소식지 HTML·메일 초안 → 사건 대장 갱신"]
    S{{"사람 · 매주<br/>사내에서 받는 사람을 넣어 발송"}}

    A -.- UA
    A --> Q
    Q -- "1 · 사내" --> IN
    Q -- "2 · Enter · 답 없음" --> EX
    IN --> E
    EX --> E
    E -.- UE
    E --> W --> R2 --> R3 --> F --> S

    classDef human fill:#fff3b0,stroke:#b58900,color:#222
    classDef split fill:#ffffff,stroke:#222,stroke-width:2px,color:#222
    classDef inside fill:#e8f0fe,stroke:#0b1f4b,color:#0b1f4b
    classDef outside fill:#fdebf2,stroke:#b0124f,color:#6b0b30
    class UA,UE,R2,R3,S human
    class Q split
    class IN inside
    class EX outside
```

노란 육각형은 사람이 판단하는 곳입니다. 나머지는 코드가 자동으로 진행합니다.

**사내·사외가 갈리는 기준과 차이**: 수집은 인터넷이 필요해 항상 사외에서 합니다. 편집을 시작하는 `python -m internal run`을 그 PC에서 처음 실행할 때 "이 PC는 사내 PC입니까?"를 한 번 묻고 답을 기억합니다. 사내로 확인될 때만 사내 프로세스로, 그 밖(답이 `2`·Enter이거나 답할 사람이 없을 때)에는 사외로 진행합니다.

| | 사내 프로세스 | 사외 전체 진행 |
|---|---|---|
| 패키지 | 메일로 사내에 반입 | 사외에서 그대로 사용 |
| 판정·작성 모델 | 사내 모델 서버 | 에이전트 또는 사외 모델 |
| AI가 분야를 정하지 못한 기사 | 검토 ①에서 사람이 판단 | **보강 수집 1회**: 본문 속 링크·1차 출처를 수집기로 더 모아 다시 판정, 그래도 못 정하면 '더 볼 거리' 후보 또는 제외 |
| 재채점 확인·검토 ① 선정 | 필요할 때만 물음 | 묻지 않음(1차 편성·자동 편성안대로, 넘긴 내용은 화면·수정 이력에 기록) |
| 수집 단계 재조사·수동 보완 | 필요할 때 물음 | 묻지 않음(재조사는 바로 1회 실행, 수동 보완은 건너뜀) |
| 매주 사람이 답하는 곳 | 검토 ②·발송 확인 + 필요할 때 재채점 확인·검토 ① | 검토 ②·발송 확인만 |
| 모델 응답의 형식 오류 | 다시 요청 | 코드가 형식만 고침(근거는 만들지 않음) |
| 편성 판단 기록 | 사내 PC 안(`log/`) | 지정한 폴더(예: 개인 기록 저장소) |
| 결과물 | 사내에서 바로 발송 | 소식지 HTML·메일 초안만 사내로 가져가 발송 |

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

## 2. Part 1 · 화요일 오전: 사외 수집

```bash
python -m collector window                                   # 이번 issue_week(예: 2026-W49)와 기간 확인
python -m collector prompt --issue-week 2026-W49             # work/2026-W49/prompts/ 에 T1~T4·B 탐색 프롬프트
```

1. 프롬프트 파일을 **수정 없이** Claude·GPT·Gemini(웹 검색 켜기)에 넣고, 답을 그대로 `work/2026-W49/candidates/{claude|gpt|gemini}-{T1|T2|T3|T4|B}.json`에 저장합니다. 모델 앱에 한 번만 넣으려면 `python tools/combine_prompts.py combine --issue-week 2026-W49`로 만든 `ALL.txt`를 쓰고, 답은 `split`으로 나눕니다.
2. 사람이 찾은 URL은 `work/2026-W49/manual/urls.txt`에 한 줄씩 적습니다.
3. 수집과 발송:

```bash
python -m collector run --issue-week 2026-W49                # 원문 수집·추출·검증 → out/2026-W49/ 리포트
python -m collector package --issue-week 2026-W49 --send     # 압축 intake·리포트·manifest(·이미지 묶음)를 사내 메일로
```

- 리포트(`out/2026-W49/mtc-ax-2026W49-report-r{n}.md`)에 "재조사 필요"가 있으면 `prompt --resurvey`로 다시 찾고 `run`을 다시 합니다.
- 첫 발송 전에는 `python -m collector send --issue-week 2026-W49 --dry-run`으로 확인합니다.
- 지난주를 건너뛰었을 때만 모든 명령에 `--weeks 2`를 붙입니다.

에이전트가 할 때의 규칙(결과 JSON을 직접 고치지 않기 등)은 [`AGENTS.md`](AGENTS.md)를 따릅니다.

## 3. Part 2 · 화요일: 편집·발행

메일로 받은 첨부를 한 폴더(예: `package/`)에 두고 실행합니다.

```bash
python -m internal run --package package/          # S1~S8. 검토 지점에서 멈추고 답을 기다린다
python -m internal resume --answer "1"             # 멈춘 검토 요청에 답하고 이어서(비대화형)
python -m internal status                          # 진행 상태
```

편집자가 답하는 곳은 아래와 같습니다(형식은 설계서 9.2). 재채점 확인과 검토 ①은 사람이 판단할 것이 있을 때만 나옵니다. 답 끝에 `#이유`를 붙이면 편성 수정 이력(`log/selection-edits.jsonl`)에 남아 나중에 규칙을 다듬는 근거가 됩니다.

| 지점 | 보는 것 | 흔한 답 |
|---|---|---|
| 재채점 확인(경계를 넘을 때만) | 다시 채점하면 핵심↔단신이 바뀌는 기사의 요약·두 점수 | `1`(핵심), `2 #근거가 매체 보도뿐`(단신) |
| 검토 ① 선정(필요할 때만) | 자동 편성표(핵심·단신·대기)와 `[확인할 점]`(보류 사건·중복 의심·경계 동점). 없으면 자동 승인 | `1`(그대로 승인), `2) 3=핵심, 4=빼기 #이유` |
| 검토 ② 머리부·제목 | 헤드라인·한 줄 요약·제목 후보, 남은 경고 | `승인`, `A2 B1 C1 …` |
| 발송 확인 | 분량·출처·경고 요약 | `1`(발송본 생성), `2`(검토 ②로) |

**경쟁사 레이더 입력(S6 기본 레이아웃)**: 발송 확인 직전에 `review/{주차}-radar.yaml` 틀이 생깁니다. 게재 기사마다 `area`(팹 영역)·`stage`(계획·실증·적용·확대)를 채우고 발송 확인에서 `1`을 고르면 발송본 레이더에 반영됩니다. 비워 두면 레이더 없이 나갑니다. 단계는 틀에 적힌 채점 성숙도와 어긋나지 않게 정합니다. 레이더의 설계 의도와 영역·단계 판정 기준(한 기사는 한 칸, 가장 앞선 단계 하나 등)은 설계서 9.8 '경쟁사 레이더'에 있고, 실제로 채운 예시는 [`docs/samples/radar-2026-W48.yaml`](docs/samples/radar-2026-W48.yaml)입니다.

결과물은 `out_internal/{주차}/`에 생깁니다.
- `MTC AX／PI팀 뉴스_W49.html`: 소식지(이미지 내장, 브라우저로 열림). 이름은 `config.yaml`의 `internal.newsletter_file_name`으로 정합니다. 파일 이름에 '/'를 쓸 수 없어 전각 '／'를 씁니다
- `newsletter.eml`: 소식지를 메일 본문으로 바로 보낼 때의 초안. 메일 프로그램으로 열어 받는 사람을 넣고 보냅니다
- `newsletter.txt`: 텍스트본

**사내·사외 구분**: 이 PC에서 처음 `run`을 하면 "이 PC는 사내 PC입니까?"를 묻습니다. `1`이면 사내 프로세스, `2`나 Enter면 사외 전체 진행(결과물만 사내로 반입)이고, 답은 PC에 기억됩니다(`.mtcax-local.yaml`, 보기·바꾸기 `python -m internal where [--set internal|external | --clear]`). `resume`은 시작한 환경을 따릅니다. 따로 설정할 것은 없습니다. 사람이 답할 수 없는 자동 실행에서만 `--profile internal|external`을 붙입니다. 사외에서는 `config.external.yaml`이 덮어써져 사람 확인이 검토 ②·발송 확인으로 줄고, 모델 응답의 형식 오류는 코드가 고칩니다. 사내 기본 실행은 바뀌지 않습니다(설계서 9.12).

**보강 수집(사외, 종료 코드 5)**: AI가 분야를 정하지 못한 기사가 있으면 `work/{주차}/manual/supplement.json`을 남기고 멈춥니다. `python -m collector prompt --issue-week {주차} --supplement`(보강 탐색 프롬프트, 답은 `candidates/{claude|gpt|gemini}-supplement.json`) → `python -m collector run` → `python -m collector package` → `python -m internal resume` 순서로 한 번 진행합니다. 기사 본문 속 링크는 수집기가 자동으로 따라갑니다. 바로 `resume`하면 보강 없이 진행합니다.

**원문 링크**: 수집 레코드는 원문 주소(`source_url`, 필수)와 본문 속 링크(`links[]`, 최대 30개)를 함께 남깁니다.

사내 모델 없이 사람·에이전트가 모델 역할을 하려면 `--llm-backend file`을 씁니다. 요청은 `review/{주차}-llm/NNNN-단계.request.json`에 쓰이고, 같은 번호의 `.response.json`을 쓰면 `resume --llm-backend file`로 이어 갑니다(종료 코드 3).

## 4. 소식지 디자인

- 레이아웃은 `internal/templates/newsletter-*.html`과 `internal/templates/themes.yaml`의 테마로 정합니다. 현재 기본은 **S6 레이더 매거진**입니다.
- S6 구성: 머리띠 → 헤드라인·한 줄 요약 → 이번 주 브리핑 → **경쟁사 레이더** → 숫자로 보는 이번 주(맨 앞에 가장 놀라운 숫자) → 이번 주 핵심 → 단신 → 더 볼 거리 → 이번 호 용어 사전.
- 메일 호환을 위해 표 기반 배치와 인라인 스타일만 씁니다. 원격 이미지·스크립트는 넣지 않습니다(코드가 검사).
- 링크: 이번 주 브리핑의 번호를 누르면 해당 기사로 이동하고, 기사 출처마다 `원문` 링크가 붙습니다. 원문 링크는 사내 보안 점검 전 임시 조치라 `config.yaml`의 `internal.newsletter_source_links`를 `false`로 바꾸면 빠집니다(설계서 9.8 '링크').
- 이미 만든 호를 다른 레이아웃이나 원고 사본으로 다시 그려 보기:

```bash
python tools/preview_issue.py --issue-week 2026-W48 --theme S6 --overlay review/2026-W48-radar.yaml   # → out_internal/2026-W48-preview/
python tools/render_sample.py --themes S6 B6                                                          # 견본 원고로 테마 비교
```

## 5. 원고 문체

사내 모델의 원고 작성 프롬프트(`prompts/internal-steps.md`)는 마지막 단계에서 AI 글투를 걷어내도록 되어 있습니다(humanizer 기준). 사실·수치·이름·근거는 그대로 두고, 무게만 싣는 대비, "~로 볼 만하다" 같은 맺음말, 같은 틀의 반복 같은 버릇만 고칩니다. 규칙은 설계서 9.6 "독자 맞춤 작성 기준" 11번에 있습니다.

## 6. 폴더 구성

| 경로 | 내용 |
|---|---|
| `collector/` | 사외 수집기(`window`·`prompt`·`run`·`package`·`send`·`check-sources`) |
| `internal/` | 사내 파이프라인 S1~S8, 렌더러(`render.py`), 템플릿(`templates/`) |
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
