"""D2 LLM 후보 파일 읽기와 탐색 프롬프트 생성.

Claude·GPT·Gemini 모두 같은 프롬프트를 받고 같은 형식으로 답한다.
스크립트는 URL·분야 힌트·트랙·탐색 경로만 쓰고 나머지 값은 원문에서 다시 추출하므로,
어느 모델이 찾았는지는 레코드의 discovery 목록에만 남는다."""
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

import yaml

from .competitors import complete_counts
from .ref import MISSED_SOURCE, document_key, to_ascii_uri
from .settings import LLM_AGENTS, PROMPT_TOPICS, TOPIC_CODES, TOPIC_SHORT

FILE_RE = re.compile(r"^(?P<agent>claude|gpt|gemini)-(?:(?P<supplement>supplement)|(?P<resurvey>resurvey-)?(?P<topup>topup-)?(?P<topic>T1|T2|T3|T4|B))"
                     r"\.(json|txt|md)$")
SUPPLEMENT_FILE = "supplement.json"      # work/{주차}/manual/ — 사내 파이프라인(사외 프로필)이 쓰는 보강 대상(설계서 9.12)
SUPPLEMENT_LINKS_PER_DOC = 5


def _extract_json(text):
    """모델별 출력 습관(코드 펜스, 앞뒤 설명문)을 흡수해 첫 JSON 객체를 꺼낸다."""
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.M)
    start = text.find("{")
    if start < 0:
        raise ValueError("JSON 객체 없음")
    dec = json.JSONDecoder()
    obj, _ = dec.raw_decode(text[start:])
    return obj


def _response(text):
    obj = _extract_json(text)
    if not isinstance(obj, dict) or not isinstance(obj.get("candidates", []), list):
        raise ValueError("candidates 배열 없음")
    return obj


def _candidate_key(item):
    url = item.get("url") if isinstance(item, dict) else None
    if not isinstance(url, str) or not re.match(r"^https?://", url.strip()):
        return None
    try:
        _, key = document_key(to_ascii_uri(url))
    except ValueError:
        return None
    # 같은 URL이라도 보강 대상이 다르면 대상별 연결을 보존한다.
    target = item.get("for_doc")
    return key, target.strip() if isinstance(target, str) else None


def _atomic_text(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    out = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, prefix=".", delete=False)
    tmp = Path(out.name)
    try:
        with out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def candidate_scope(prompt, issue_week, start, end, generated_at):
    prompt_hash = hashlib.sha256(prompt.read_bytes()).hexdigest()
    signature = json.dumps([issue_week, start.isoformat(), end.isoformat(), prompt_hash, generated_at])
    return hashlib.sha256(signature.encode("utf-8")).hexdigest()


def save_candidate_attempt(path, text, scope, generated_at=None):
    """원본을 먼저 보존하고 같은 작업 범위의 후보만 호환 파일로 합친다."""
    path = Path(path)
    attempts = path.parent / "attempts" / path.stem / scope
    if not attempts.exists() and path.exists():
        previous = path.read_text(encoding="utf-8")
        try:
            metadata = _response(previous).get("_runner_attempt")
        except ValueError:
            metadata = None
        # 새 프롬프트보다 최신인 기존 수동 답만 최초 병합에 포함한다.
        if metadata is None and (generated_at is None or path.stat().st_mtime >= generated_at):
            _atomic_text(attempts / "00000000000000000000.txt", previous)
    originals = sorted(attempts.glob("*.txt"))
    sequence = int(originals[-1].stem) + 1 if originals else 1
    saved = attempts / f"{sequence:020d}.txt"
    _atomic_text(saved, text)

    candidates = {}
    coverage = {}
    searches = []
    for original in [*originals, saved]:
        try:
            response = _response(original.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if isinstance(response.get("searched"), list):
            for search in response["searched"]:
                if search not in searches:
                    searches.append(search)
        for row in _norm_coverage(response.get("coverage")):
            if row["checked"]:
                coverage[row["company"]] = row
        for item in response.get("candidates", []):
            key = _candidate_key(item)
            if key is not None:
                candidates[key] = item

    try:
        latest = _response(text)
        error = None
    except ValueError as exc:
        latest = {}
        error = f"JSON 파싱 실패: {exc}"[:200]
    items = latest.get("candidates", [])
    invalid = [item for item in items if _candidate_key(item) is None]
    if latest.get("searched") and searches:
        latest["searched"] = searches
    if coverage:
        latest["coverage"] = list(coverage.values())
    latest["candidates"] = [*candidates.values(), *invalid]
    latest["_runner_attempt"] = {"scope": scope, "error": error, "valid": len(items) - len(invalid)}
    _atomic_text(path, json.dumps(latest, ensure_ascii=False) + "\n")


def _norm_topics(values, default):
    out = []
    for v in values or []:
        v = str(v).strip()
        code = TOPIC_SHORT.get(v[:2]) if v[:2] in TOPIC_SHORT else (v if v in TOPIC_CODES else None)
        if code and code not in out:
            out.append(code)
    return out or default


def _norm_coverage(raw):
    """T1 파일의 선택 키 coverage: [{"company","checked":[...],"found":n}]. 형식이 틀린 항목은 버린다."""
    out = []
    for c in raw if isinstance(raw, list) else []:
        if not isinstance(c, dict) or not isinstance(c.get("company"), str) or not c["company"].strip():
            continue
        checked = [str(x) for x in c.get("checked") if str(x).strip()] if isinstance(c.get("checked"), list) else []
        found = c.get("found")
        out.append({"company": c["company"].strip(), "checked": checked,
                    "found": found if isinstance(found, int) and not isinstance(found, bool) and found >= 0 else None})
    return out


def load_candidate_files(directory, scopes=None):
    """반환: (후보 목록, 파일별 로그)."""
    directory = Path(directory)
    cands, logs = [], []
    if not directory.exists():
        return cands, logs
    for p in sorted(directory.iterdir()):
        if not p.is_file():
            continue
        m = FILE_RE.match(p.name)
        if not m:
            logs.append({"file": p.name, "agent": None, "topic": None, "resurvey": False,
                         "valid": 0, "invalid": 0, "error": "파일 이름 규칙 불일치(무시)"})
            continue
        agent, topic, resurvey, supplement = m["agent"], m["topic"], bool(m["resurvey"]), bool(m["supplement"])
        topup = bool(m["topup"])        # 추가 조사(수집 뒤 기간만, 2026-12-13): 탐색 완료 검사와 별개
        log = {"file": p.name, "agent": agent, "topic": "보강" if supplement else topic, "resurvey": resurvey, "topup": topup, "valid": 0,
               "invalid": 0, "error": None, "coverage": [], "searched": False, "searched_docs": []}
        try:
            obj = _extract_json(p.read_text(encoding="utf-8"))
            attempt = obj.get("_runner_attempt") if isinstance(obj, dict) else None
            if isinstance(attempt, dict):
                prompt_name = ("supplement" if supplement else f"{'resurvey-' if resurvey else ''}{'topup-' if topup else ''}{topic}") + ".txt"
                if scopes is not None and attempt.get("scope") != scopes.get(prompt_name):
                    log["stale_attempt"] = True
                    logs.append(log)
                    continue
                log["error"] = attempt.get("error")
                log["attempt_valid"] = attempt.get("valid", 0)
            items = obj.get("candidates", []) if isinstance(obj, dict) else []
            log["coverage"] = _norm_coverage(obj.get("coverage") if isinstance(obj, dict) else None)
            if not isinstance(obj, dict) or not isinstance(obj.get("candidates", []), list):
                raise ValueError("candidates 배열 없음")
            # 0건에는 실제 검색어·채널 기록이 필요하며 기업 확인표만으로는 부족하다.
            searched = obj.get("searched")
            log["search_terms"] = [x.strip() for x in searched if isinstance(x, str) and x.strip()] if isinstance(searched, list) else []
            log["searched_docs"] = sorted({str(x.get("for_doc")).strip() for x in searched if isinstance(x, dict)
                                           and x.get("for_doc") and x.get("checked")}) if isinstance(searched, list) else []
            log["searched"] = bool(isinstance(searched, list) and any(
                (isinstance(x, str) and x.strip()) or (isinstance(x, dict) and x.get("checked")) for x in searched))

        except (ValueError, json.JSONDecodeError) as e:
            log["error"] = f"JSON 파싱 실패: {e}"[:200]
            logs.append(log)
            continue
        default_topics = [TOPIC_SHORT[topic]] if topic in TOPIC_SHORT else []
        seen = set()
        log["invalid_positions"] = []
        log["duplicates"] = 0
        for position, it in enumerate(items, 1):
            key = _candidate_key(it)
            if key is None:
                log["invalid"] += 1
                log["invalid_positions"].append(position)
                continue
            if key in seen:
                log["duplicates"] += 1
            seen.add(key)
            url = it["url"]
            track = it.get("track") if it.get("track") in ("A", "B") else ("B" if topic == "B" else "A")
            query = it.get("found_via") if isinstance(it.get("found_via"), str) and it.get("found_via").strip() else None
            if (supplement or resurvey) and isinstance(it.get("for_doc"), str) and it["for_doc"].strip():
                query = f"{it['for_doc'].strip()} {query or ''}".strip()     # 사내가 보강 결과를 대상 자료와 잇는 데 쓴다
            tag = "[보강]" if supplement else "[재조사]" if resurvey else "[추가 조사]" if topup else ""
            cands.append({
                "url": url.strip(), "date_hint": None, "at_hint": None,
                "discovery": {"route": "llm_search", "agent": agent, "source_id": None,
                              "query": ((tag + " " if tag else "") + query[:300]) if query else (tag or None)},
                "topic_hints": _norm_topics(it.get("topic_hints"), default_topics),
                "track": track, "resurvey": resurvey, "prompt_topic": topic,
            })
            log["valid"] = len(seen)
        logs.append(log)
    return cands, logs


def load_supplement(path):
    """보강 대상 목록(manual/supplement.json). 없거나 읽을 수 없으면 빈 목록."""
    path = Path(path)
    if not path.exists():
        return []
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return []
    return [t for t in obj.get("targets", []) if isinstance(t, dict) and t.get("doc_id")] if isinstance(obj, dict) else []


def _link_rank(link, page_url):
    """1차 출처일 가능성이 높은 링크를 앞에: 다른 사이트·PDF·보도자료 경로."""
    from urllib.parse import urlsplit
    u, p = urlsplit(link["url"]), urlsplit(page_url or "")
    other = (u.hostname or "") != (p.hostname or "")
    hint = bool(re.search(r"\.pdf$|news|press|release|newsroom|media|investor|/ir/", u.path.lower()))
    return (not other, not hint)


def load_supplement_links(path):
    """보강 대상 자료의 본문 속 링크를 후보로(경로 body_link, 사람·모델 없이 스크립트가 따라간다). 자료당 최대 5개."""
    out = []
    for t in load_supplement(path):
        links = [l for l in t.get("links") or [] if isinstance(l, dict) and re.match(r"^https?://", str(l.get("url", "")))]
        for l in sorted(links, key=lambda l: _link_rank(l, t.get("url")))[:SUPPLEMENT_LINKS_PER_DOC]:
            out.append({"url": l["url"], "date_hint": None, "at_hint": None,
                        "discovery": {"route": "body_link", "agent": "script", "source_id": None,
                                      "query": f"[보강] {t['doc_id']} 본문 링크"},
                        "topic_hints": [], "track": "A", "resurvey": False})
    return out


def render_supplement_prompt(settings, targets, start, end):
    """보강 탐색 프롬프트(prompts/supplement.md). 본문만으로 분야를 정하지 못한 자료의 1차 출처·다른 보도를 찾는다."""
    tpl = (settings.root / "prompts" / "supplement.md").read_text(encoding="utf-8")
    tpl = tpl.split("<!-- PROMPT START -->", 1)[1].split("<!-- PROMPT END -->", 1)[0].strip()
    items = "\n".join(f"{i}. {t.get('title') or '(제목 없음)'} · {t.get('publisher') or '-'} · {t.get('published_date') or '-'}\n"
                      f"   URL: {t.get('url')}\n   doc_id: {t['doc_id']}" for i, t in enumerate(targets, 1))
    values = {"window_start": start.isoformat(), "window_end_exclusive": end.isoformat(), "items": items or "(없음)"}
    for k, v in values.items():
        tpl = tpl.replace("{{" + k + "}}", v)
    return tpl.strip()


def load_manual_urls(path):
    """manual/urls.txt: 한 줄에 URL 하나(# 주석). 운영자가 직접 찾은 자료."""
    path = Path(path)
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and re.match(r"^https?://", line):
            out.append({"url": line, "date_hint": None, "at_hint": None,
                        "discovery": {"route": "manual", "agent": "manual", "source_id": None, "query": None},
                        "topic_hints": [], "track": "A", "resurvey": False})
    return out


def load_missed(path):
    """manual/missed.yaml: 지난주에 놓쳐 이번 호에 싣기로 사용자가 정한 자료(설계서 4.6). [{url, note}] 목록.
    형식이 틀리면 조용히 넘기지 않고 멈춘다(사용자가 싣기로 한 소식이 빠지면 안 된다)."""
    path = Path(path)
    if not path.exists():
        return []
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    if not isinstance(data, list):
        raise SystemExit(f"{path}: 목록이어야 합니다(- url: … / note: …)")
    out = []
    for n, it in enumerate(data, 1):
        url = str((it or {}).get("url") or "").strip() if isinstance(it, dict) else ""
        if not re.match(r"^https?://", url):
            raise SystemExit(f"{path}: {n}번째 항목에 http(s) url이 없습니다")
        out.append({"url": url, "date_hint": None, "at_hint": None,
                    "discovery": {"route": "manual", "agent": "manual", "source_id": MISSED_SOURCE,
                                  "query": str(it.get("note") or "").strip() or None},
                    "topic_hints": [], "track": "A", "resurvey": False})
    return out


def zero_complete_companies(settings, issue_week):
    """이번 주 최신 병합 결과에서 complete가 0건인 경쟁사 이름(재조사 우선 대상). 결과가 없으면 None."""
    files = sorted(Path(settings.out_dir(issue_week)).glob(f"mtc-ax-{issue_week.replace('-', '')}-merged-r*.json"),
                   key=lambda p: int(p.stem.rsplit("-r", 1)[1]) if p.stem.rsplit("-r", 1)[1].isdigit() else 0)
    if not files:
        return None
    try:
        recs = json.loads(files[-1].read_text(encoding="utf-8")).get("records", [])
    except (ValueError, OSError):
        return None
    counts = complete_counts(settings.queries.get("competitors", []), recs)
    return [n for n, k in counts.items() if k == 0]


def _competitor_block(companies, priority):
    """T1 프롬프트의 [경쟁사별 확인 목록]. priority 회사를 맨 앞에 둔다(재조사)."""
    order = [c for c in companies if c["name"] in (priority or [])] + [c for c in companies if c["name"] not in (priority or [])]
    lines = ["[경쟁사별 확인 목록] 아래 회사를 하나도 빠뜨리지 말고 하나씩 확인하라.",
             "경쟁사 소식이라도 설계·개발이 아니라 제조 현장(팹 운영)의 AI·자동화에 관한 것만 찾는다. "
             "설계·개발 소식(칩·회로 설계, 설계용 AI·EDA, 신제품·신기술 개발·출시, AI 칩 판매, R&D 투자, 실적·주가·가격)은 반환하지 않는다."]
    if priority:
        lines.append("지난 수집 결과에서 complete가 0건이던 회사를 앞에 두었다. 이 회사들부터 확인하라: " + ", ".join(priority))
    for i, c in enumerate(order, 1):
        mark = " ★재조사 우선" if c["name"] in (priority or []) else ""
        lines.append(f"{i}. {c['name']}{mark}")
        lines.append(f"   - 공식 채널: {', '.join(c.get('channels') or ['(없음)'])}")
        lines.append(f"   - 검색어: {' / '.join(c.get('queries') or ['(없음)'])}")
    lines += [
        "회사마다 다음 ①~⑤를 확인한다.",
        "  ① 공식 채널의 이번 기간 발표",
        "  ② 회사 이름 + 제조 AI 검색어(위 검색어와 현지어)",
        "  ③ 학회·컨퍼런스 발표(SEMICON, IEDM, VLSI, ASMC, SPIE, 회사 자체 기술 행사)",
        "  ④ 실적 발표·IR에서 팹 AI·자동화 언급",
        "  ⑤ 현지어 산업 매체(대만 經濟日報·DigiTimes, 일본 日経·日刊工業新聞, 중국 集微网, 한국 전자신문·디일렉·ZDNet Korea, 미국 EE Times·Semiconductor Engineering)",
        "이 범위 안에서는 넓게 반환한다. 기간 안에 직접적인 사례가 없어도 그 회사의 팹 자동화·스마트 팩토리·제조 데이터 플랫폼·팹 로봇에 관한 기술 발표·인터뷰·학회 발표처럼 제조 AX와 관련될 가능성이 있는 자료는 반환한다(판정은 다른 단계에서 한다).",
    ]
    return "\n".join(lines)


COVERAGE_KEY = ',\n "coverage":[{"company":"SK hynix","checked":["뉴스룸","검색어 3개","DigiTimes"],"found":2}]'
COVERAGE_NOTE = ('"coverage"에는 위 목록의 모든 회사를 한 번씩 적는다. "company"에는 목록의 이름을 글자 그대로 적고, checked는 실제로 확인한 채널·검색어·매체, '
                 'found는 그 회사에서 찾아 candidates에 넣은 URL 수다. 확인하지 못한 회사도 checked를 빈 배열로 적는다.')


def registry_status(settings, issue_week):
    """D1 순회 결과(work/{주차}/registry-status.json, collector registry·run이 쓴다). 없으면 None."""
    p = Path(settings.work_dir(issue_week)) / "registry-status.json"
    if not p.exists():
        return None
    try:
        return {r["id"]: r for r in json.loads(p.read_text(encoding="utf-8")).get("sources", [])}
    except (ValueError, OSError, KeyError):
        return None


def _crawl_note(row):
    if row is None:
        return "이번 주 순회 결과 없음"
    if row.get("status") != 200:
        return f"자동 순회 실패: {row.get('note') or row.get('status')}"
    if row.get("capped"):
        return f"순회가 발행처 상한에 걸림({row.get('note')})"
    if row.get("covers_start") is False:
        return f"피드가 기간 시작까지 닿지 않음(가장 오래된 항목 {row.get('oldest')})"
    return None


def render_prompt(settings, topic, start, end, resurvey=False, priority_companies=None, status=None, topup_since=None):
    """topup_since: 추가 조사(2026-12-13). 이번 주 수집을 마친 뒤 발행 전까지 새로 공개된 자료만 찾게 기간 시작을 그 시각으로 좁힌다.
    검색어·우선 확인 발행처는 정규 탐색과 같다."""
    if topic not in PROMPT_TOPICS:
        raise ValueError(f"topic은 {PROMPT_TOPICS} 중 하나")
    tpl = (settings.root / "prompts" / "discovery.md").read_text(encoding="utf-8")
    tpl = tpl.split("<!-- PROMPT START -->", 1)[1].split("<!-- PROMPT END -->", 1)[0].strip()
    q = settings.queries
    tdef = q["topics"][topic]
    crawl = ("rss", "sitemap", "list_html")
    # 순회 결과(4.5.1): 이번 주 실제로 순회해 기간 시작까지 덮은 발행처만 '이미 순회'로 안내한다.
    # 순회 실패·기간 미충족·순회 결과가 없는 발행처는 LLM이 직접 확인할 우선 대상으로 넘긴다(프롬프트가 순회보다 앞서던 문제 수정)
    crawl_src = [s for s in settings.sources if s["method"] in crawl and s.get("verified")]
    crawled = [s["publisher"] for s in crawl_src if status is not None and _crawl_note(status.get(s["id"])) is None]
    short = [s for s in crawl_src if status is None or _crawl_note(status.get(s["id"])) is not None]

    def relevant(s):
        if topic == "B":
            return s.get("track") == "B"
        return s.get("track", "A") == "A" and (TOPIC_SHORT[topic] in s.get("topics", []) or not s.get("topics"))
    # 순회하지 않거나 아직 확인되지 않은 발행처는 LLM이 직접 확인한다(순회 실패 시 누락 방지)
    search_first = [f"{s['publisher']} ({s.get('home_url', '')})" for s in settings.sources
                    if relevant(s) and (s["method"] not in crawl or not s.get("verified"))]
    search_first += [f"{s['publisher']} ({s.get('home_url', '')}) — {_crawl_note((status or {}).get(s['id']))}, "
                     f"이번 기간 목록을 처음부터 직접 확인" for s in short if relevant(s)]
    queries = tdef.get("resurvey_queries" if resurvey else "queries", [])
    fmt = lambda xs: "\n".join(f"  - {x}" for x in xs) or "  - (없음)"
    values = {
        "window_start": (topup_since or start).isoformat(), "window_end_exclusive": end.isoformat(),
        "topic_code": topic, "topic_name": tdef["name"], "topic_scope": tdef["scope"].strip(),
        "queries": fmt(queries), "crawled_publishers": fmt(crawled), "search_first": fmt(search_first),
        "mode": "재조사(기존 탐색에서 놓친 공식 채널·현지어 원문·대체 원발표 위주)" if resurvey else
                (f"추가 조사(이번 주 수집을 마친 뒤 새로 공개된 자료만. {topup_since.isoformat()} 이전 자료는 이미 수집했으니 찾지 않는다)"
                 if topup_since else "정규 탐색"),
        "default_track": "B" if topic == "B" else "A",
    }
    companies = q.get("competitors", [])
    values["competitor_names"] = ", ".join(c["name"] for c in companies) or "(목록 없음)"
    values["competitor_checklist"] = _competitor_block(companies, priority_companies) if topic == "T1" and companies else ""
    values["coverage_key"] = COVERAGE_KEY if topic == "T1" and companies else ""
    values["coverage_note"] = COVERAGE_NOTE if topic == "T1" and companies else ""
    for k, v in values.items():
        tpl = tpl.replace("{{" + k + "}}", v)
    return re.sub(r"\n{3,}", "\n\n", tpl).strip()


def candidate_filename(agent, topic, resurvey=False, topup=False):
    if agent not in LLM_AGENTS:
        raise ValueError(f"agent는 {LLM_AGENTS} 중 하나")
    return f"{agent}-{'resurvey-' if resurvey else ''}{'topup-' if topup else ''}{topic}.json"
