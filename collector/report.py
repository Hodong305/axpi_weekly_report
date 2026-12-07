"""수집 리포트(Markdown). 운영자가 수집 직후(발행 주 월요일 오전)에 확인하고 사내로 함께 보낸다."""
import random

from .competitors import complete_counts, find_company
from .settings import LLM_AGENTS, TOPIC_CODES

ACTION = {
    "ACCESS_BLOCKED": "개인 브라우저로 열어(필요하면 무료 로그인) 페이지를 저장 → `{manual}/{did}.html` (PDF는 `.pdf`)",
    "FETCH_FAILED": "잠시 후 `run` 재실행. 계속 실패하면 브라우저로 저장 → `{manual}/{did}.html`",
    "BODY_MISSING": "브라우저로 저장 → `{manual}/{did}.html`. 스캔 PDF면 건너뜀",
    "BODY_TRUNCATED": "전문이 맞으면 overrides.yaml에 `accept_short: true`, 아니면 전체 페이지 저장",
    "TABLE_MISSING": "표가 보이는 상태로 페이지 저장 → `{manual}/{did}.html`",
    "DATE_UNCERTAIN": "원문에서 날짜 확인 → overrides.yaml에 `published_date`와 `note`",
    "MERGE_CONFLICT": "원문 발행일 확인 → overrides.yaml에 `published_date`와 `note`",
}


def _agents(r):
    return sorted({d["agent"] for d in r["discovery"]})


def coverage_table(settings, recs, llm_files):
    """경쟁사 탐색 범위(설계서 4.5): 회사 × 모델의 확인 여부·후보 수, 수집 결과 complete 수. 재조사 대상 표시."""
    companies = settings.queries.get("competitors", [])
    if not companies:
        return []
    cov = {}          # (회사, 모델) → {"checked": 확인 항목 수, "found": 후보 수}
    submitted = False
    for f in llm_files:
        if f.get("topic") != "T1" or not f.get("agent"):
            continue
        for c in f.get("coverage") or []:
            name = find_company(companies, c["company"])
            if not name:
                continue
            submitted = True
            cur = cov.setdefault((name, f["agent"]), {"checked": 0, "found": 0})
            cur["checked"] += len(c["checked"])
            cur["found"] += c["found"] or 0
    counts = complete_counts(companies, recs)
    L = ["## 경쟁사 탐색 범위",
         "| 경쟁사 | " + " | ".join(LLM_AGENTS) + " | complete | 비고 |",
         "|---|" + "---|" * (len(LLM_AGENTS) + 2)]
    todo = []
    for c in companies:
        cells, any_checked = [], False
        for a in LLM_AGENTS:
            v = cov.get((c["name"], a))
            if v is None:
                cells.append("-")
            elif v["checked"]:
                any_checked = True
                cells.append(f"확인 · 후보 {v['found']}")
            else:
                cells.append(f"미확인 · 후보 {v['found']}")
        # coverage가 한 건도 없으면(모델이 안 적었거나 T1 파일이 없음) 확인 여부로는 판단하지 않는다
        need = counts[c["name"]] == 0 or (submitted and not any_checked)
        if need:
            todo.append(c["name"])
        L.append(f"| {c['name']} | " + " | ".join(cells) + f" | {counts[c['name']]} | {'**재조사 대상**' if need else ''} |")
    if not submitted:
        L.append("")
        L.append("T1 후보 파일에 coverage가 없어 확인 여부는 알 수 없습니다. complete 수만 표시했습니다.")
    if todo:
        L.append("")
        L.append("- 재조사 대상: " + ", ".join(todo) + " (재조사 T1 프롬프트가 이 회사를 맨 앞에 나열합니다)")
    L.append("")
    return L


# 네트워크 차단 진단(설계서 4.3, 2026-12-03) ---------------------------------------------------------
# 수집 PC(클라우드 세션 포함)의 네트워크가 일부 사이트만 허용하면 조회가 403(프록시 거부)으로 실패한다. 이는 사이트 문제가 아니라
# 환경 문제라 따로 표시하지 않으면 '자료 부족'으로 오해해 재조사만 반복하게 된다.
BLOCK_MARKERS = ("agent proxy", "no rule or network setting allows this host", "Tunnel connection failed: 403")


def blocked_hosts(recs, registry_logs=()):
    """프록시 거부(환경의 네트워크 제한)로 실패한 호스트 목록. 레코드의 시도 기록과 발행처 피드 순회 메모를 본다."""
    from urllib.parse import urlsplit
    seen = {}
    for r in recs:
        for a in r.get("attempts") or []:
            obs = a.get("observation") or ""
            if any(k in obs for k in BLOCK_MARKERS):
                host = urlsplit(a.get("url") or r.get("source_url") or "").hostname
                if host:
                    seen[host] = seen.get(host, 0) + 1
    for g in registry_logs:
        if any(k in (g.get("note") or "") for k in BLOCK_MARKERS) and g.get("url_host"):
            seen[g["url_host"]] = seen.get(g["url_host"], 0) + 1
    return sorted(seen)


def network_block_lines(hosts, issue_week):
    if not hosts:
        return []
    return ["## ⚠ 네트워크 제한으로 막힌 사이트",
            f"이 PC의 네트워크가 아래 {len(hosts)}개 호스트를 허용하지 않아 조회에 실패했습니다(프록시 403). 자료가 없어서가 아니라 **환경 문제**입니다.",
            "수집 PC는 인터넷 제한이 없어야 합니다(설계서 4.3). 클라우드 세션이면 환경의 네트워크를 '제한 없음'으로 바꾼 뒤 `run`을 다시 실행하세요.",
            "- " + ", ".join(hosts), ""]


STATUS_KO = {"partial": "부분 완료", "complete": "완료", "searched_zero": "검색 완료·0건", "not_run": "미실행", "failed": "실패", "stale": "이전 프롬프트의 답"}


def discovery_lines(dsc):
    """## 탐색 완료 검사: 모델 × 주제 표(4.5.1)."""
    if not dsc:
        return []
    topics = sorted({t["topic"] for t in dsc["tasks"]}, key=lambda x: (x == "B", x))
    L = ["## 탐색 완료 검사", f"- 결과: {'통과' if dsc['ok'] else '**미통과** — package가 멈춥니다'} · 필수 모델 {', '.join(dsc['agents'])}",
         "", "| 모델 | " + " | ".join(topics) + " |", "|---|" + "---|" * len(topics)]
    by = {(t["agent"], t["topic"]): t for t in dsc["tasks"]}
    for a in dsc["agents"]:
        L.append(f"| {a} | " + " | ".join(STATUS_KO.get(by[(a, tp)]["status"], by[(a, tp)]["status"]) if (a, tp) in by else "-"
                                         for tp in topics) + " |")
    rs = dsc.get("resurvey") or {}
    if rs.get("needed") or rs.get("requested_topics"):
        L.append("")
        L.append(f"- 재조사: 필요 {'예' if rs.get('needed') else '아니오'} · 요청 주제 {', '.join(rs.get('requested_topics') or []) or '-'}"
                 f" · 완료 {', '.join(rs.get('done_topics') or []) or '-'}")
        for r in rs.get("reasons") or []:
            L.append(f"  - {r['code']}: {r['detail']}")
    sp = dsc.get("supplement")
    if sp:
        L.append("")
        L.append(f"- 보강 대상 {len(sp['targets'])}건 · 처리 근거 있음 {len(sp['handled'])}건 · 답한 모델 {', '.join(sp['answered_agents']) or '-'}")
        for t in sp["unhandled"]:
            L.append(f"  - {t}: 처리 근거 없음(본문 링크 수집·보강 후보·searched 모두 없음) — 사내 S2X가 다시 멈춥니다")
    L.append("")
    return L


def write_report(settings, docs, stats, meta, errors, path):
    m = docs["merged"]
    recs = m["records"]
    manual = f"work/{m['issue_week']}/manual"
    L = []
    L.append(f"# 수집 리포트 {m['issue_week']} r{m['revision']}")
    L.append("")
    L.append(f"- 기간: {m['window_start']} ~ {m['window_end_exclusive']} ({m['window_weeks']}주)")
    L.append(f"- 생성: {m['generated_at']} · 수집기 {m['generator']['version']} · 레지스트리 {m['generator']['registry_version']} · 설정 {m['generator']['config_version']}")
    s = m["summary"]
    L.append(f"- **complete {s['complete']}** / partial {s['partial']} / drop {s['drop']} (유료 {s['paywall']}) / 전체 {s['records']}")
    dsc = stats.get("discovery")
    rs = (dsc or {}).get("resurvey") or {}
    weeks_opt = " --weeks 2" if m.get("window_weeks") == 2 else ""
    if rs.get("needed") and not rs.get("done"):
        # 재조사 필요(4.5.1): 재조사 기록이 있어도 요청한 주제마다 유효한 결과가 없으면 계속 '필요'로 남는다
        L.append(f"- ⚠ **재조사 필요**(미완료 주제 {', '.join(rs.get('missing_topics') or []) or '-'}): "
                 + "; ".join(r["detail"] for r in rs.get("reasons") or [])
                 + f" — `python -m collector prompt --issue-week {m['issue_week']}{weeks_opt} --resurvey`로 프롬프트를 만들고 "
                 f"결과를 `candidates/{{agent}}-resurvey-{{T1..T4,B}}.json`으로 저장한 뒤 `run`을 다시 실행하세요.")
    if m.get("resurvey"):
        L.append(f"- 재조사: {m['resurvey']['report']}" + (" · 요청 주제 모두 완료" if rs.get("done") else
                                                           f" · 미완료 주제 {', '.join(rs.get('missing_topics') or [])}" if rs.get("requested_topics") else ""))
    L.append(f"- 기간 이후 발행이라 다음 주로 넘긴 후보: {len(stats['future'])}건")
    if stats.get("browser_error"):
        L.append(f"- ⚠ 브라우저 재시도를 못 했습니다({stats['browser_error']}). `playwright install chromium`을 하거나 "
                 f"이미 있는 Chromium 경로를 `MTCAX_BROWSER`(또는 config `collection.browser_executable`)에 적으세요.")
    if dsc and dsc.get("missing"):
        # 탐색 완료 검사(4.5.1): 모델 × 주제 작업 하나하나를 본다(모델에 유효 URL이 하나라도 있으면 경고가 사라지던 문제 수정)
        L.append(f"- ⚠ **미완료 탐색 작업 {len(dsc['missing'])}/{len(dsc['tasks'])}개**: {', '.join(dsc['missing'])} — "
                 f"결과를 `candidates/{{agent}}-{{T1..T4,B}}.json`으로 저장한 뒤 `run`을 다시 실행하세요. "
                 f"이대로는 `package`가 멈춥니다(운영자 승인 `--approve-incomplete \"사유\"`로만 진행).")
    sk = stats.get("skipped_hosts") or {}
    if sk:           # 응답 없는 사이트 포기(2026-12-03)
        L.append("- ⚠ 응답이 없어 이번 실행에서 포기한 사이트: " + ", ".join(f"{h}({n}건)" for h, n in sorted(sk.items(), key=lambda x: -x[1]))
                 + " — 해당 글은 partial(조회 실패)로 남습니다. 꼭 필요한 글은 수동 보완으로 처리하세요.")
    if stats.get("pass2_over_budget"):
        L.append(f"- ⚠ 2단계 재시도 시간 상한을 넘겨 {stats['pass2_over_budget']}건은 재시도하지 않았습니다(`collection.pass2_budget_sec`).")
    short = [g for g in stats.get("registry") or [] if g.get("covers_start") is False]
    if short:        # 피드·목록이 기간 앞부분을 덮지 못함(2026-12-03): sources.yaml에 page_url을 넣거나 LLM·뉴스 검색이 보완한다
        L.append(f"- ⚠ **기간 시작을 덮지 못한 피드 {len(short)}곳**: "
                 + ", ".join(f"{g['id']}(가장 오래된 항목 {g['oldest']})" for g in short)
                 + f" — 기간 {m['window_start'][:10]} 이후 앞부분 글이 빠졌을 수 있습니다. `sources.yaml`에 `page_url`(다음 쪽)을 넣거나 `max_pages`를 늘리세요.")
    blocked = blocked_hosts(recs, stats.get("registry") or [])
    if blocked:
        L.append(f"- ⚠ **네트워크 제한으로 막힌 사이트 {len(blocked)}곳** — 아래 '네트워크 제한으로 막힌 사이트'를 먼저 확인하세요(재조사로 해결되지 않습니다).")
    L.append("")
    L += network_block_lines(blocked, m["issue_week"])
    L += discovery_lines(dsc)

    errs = {k: v for k, v in errors.items() if v[0] or v[1]}
    L.append("## 검증")
    if not errs:
        L.append("모든 단계 파일 통과.")
    for k, (e, w) in errs.items():
        for x in e[:20]:
            L.append(f"- ❌ {k}: {x}")
        for x in w:
            L.append(f"- ⚠ {k}: {x}")
    L.append("")

    L.append("## 분야·경로별 complete")
    L.append("| 분야 | complete |")
    L.append("|---|---|")
    comp = [r for r in recs if r["status"] == "complete"]
    for t in TOPIC_CODES:
        L.append(f"| {t} | {sum(t in r['topic_hints'] for r in comp)} |")
    L.append(f"| (분야 힌트 없음) | {sum(not r['topic_hints'] for r in comp)} |")
    L.append("")
    L.append("| 발견 주체 | 후보 레코드 | complete | 이 주체만 찾은 complete |")
    L.append("|---|---|---|---|")
    for a in ["script", "claude", "gpt", "gemini", "manual"]:
        mine = [r for r in recs if a in _agents(r)]
        only = [r for r in comp if _agents(r) == [a]]
        L.append(f"| {a} | {len(mine)} | {sum(r['status'] == 'complete' for r in mine)} | {len(only)} |")
    L.append("")

    L.append("## LLM 후보 파일")
    if not stats["llm_files"]:
        L.append("없음. 레지스트리 결과만 사용했습니다.")
    for f in stats["llm_files"]:
        L.append(f"- {f['file']}: 유효 {f['valid']}, 무효 {f['invalid']}" + (f" — {f['error']}" if f["error"] else ""))
    for b in stats["bad_urls"]:
        L.append(f"- 잘못된 URL 무시: {b['url']} ({b['error']})")
    L.append("")

    L += coverage_table(settings, recs, stats["llm_files"])

    L.append("## 고정 목록 순회 ① 발행처 피드")
    L.append("| id | 방식 | HTTP | 항목 | 채택 | 가장 오래된 항목 | 비고 |")
    L.append("|---|---|---|---|---|---|---|")
    for g in stats["registry"]:
        if g["status"] == "skip":
            continue
        old = g.get("oldest") or "-"
        if g.get("covers_start") is False:
            old += " ⚠"
        L.append(f"| {g['id']} | {g['method']} | {g['status']} | {g['items']} | {g['kept']} | {old} | {g['note']} |")
    L.append("")

    srch = stats.get("search") or []
    if srch:
        hit = [r for r in recs if any(d.get("source_id") == "news_search" for d in r["discovery"])]
        only = [r for r in hit if all(d.get("source_id") == "news_search" for d in r["discovery"])]
        L.append("## 고정 목록 순회 ② 검색어")
        L.append(f"검색어 {len(srch)}개 · 후보 {sum(g['kept'] for g in srch)}건 · complete {sum(1 for r in hit if r['status'] == 'complete')}건"
                 f"(이 경로만 찾은 complete {sum(1 for r in only if r['status'] == 'complete')}건)")
        bad = [g for g in srch if g["status"] != 200]
        if bad:
            L.append(f"- 실패한 검색어 {len(bad)}개: " + ", ".join(f"{g['query']}({g['note'] or g['status']})" for g in bad[:10]))
        L.append("| 검색어 | 언어 | 결과 | 채택 |")
        L.append("|---|---|---|---|")
        for g in sorted(srch, key=lambda g: -g["kept"])[:40]:
            L.append(f"| {g['query']} | {g['lang']} | {g['items']} | {g['kept']} |")
        L.append("")

    L.append("## 수동 보완 큐 (선택 사항, 이번 실행에서만 처리)")
    part = [r for r in recs if r["status"] == "partial"]
    if not part:
        L.append("없음.")
    for r in part:
        acts = "; ".join(ACTION[c].format(manual=manual, did=r["doc_id"]) for c in r["reason_codes"] if c in ACTION)
        L.append(f"- `{r['doc_id']}` {r['title'] or '(제목 없음)'} — {r['publisher'] or '-'}")
        L.append(f"  - URL: {r['source_url']}")
        L.append(f"  - 사유: {', '.join(r['reason_codes'])} → {acts}")
    L.append("")

    L.append("## 제외(drop)")
    drops = [r for r in recs if r["status"] == "drop"]
    if not drops:
        L.append("없음.")
    for r in drops:
        L.append(f"- {', '.join(r['reason_codes'])}: {r['title'] or r['source_url']} ({r['publisher'] or '-'}, {r['published_date'] or '날짜 없음'})")
    L.append("")

    L.append("## 추출 표본 확인 (complete 3건, 원문과 앞·뒤 문단 대조)")
    rnd = random.Random(m["issue_week"] + str(m["revision"]))
    for r in rnd.sample(comp, min(3, len(comp))):
        b = r["body"]["blocks"]
        L.append(f"- **{r['title']}** ({r['publisher']}, {r['published_date']}) — {r['source_url']}")
        L.append(f"  - 처음: {b[0]['text'][:160]}")
        L.append(f"  - 끝: {b[-1]['text'][-160:]}")
    L.append("")

    L.append("## complete 목록")
    for r in comp:
        L.append(f"- {r['published_date']} · {r['publisher']} · {r['title']} · {','.join(x[:2] for x in r['topic_hints']) or '-'} · 발견 {'/'.join(_agents(r))}")
    path.write_text("\n".join(L) + "\n", encoding="utf-8")
    return path
