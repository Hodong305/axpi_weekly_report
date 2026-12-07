"""탐색 완료 검사(설계서 4.5.1, 2026-12-05).

LLM 후보 탐색은 모델(claude·gpt·gemini) × 주제(T1~T4·B) 작업 15개로 나눠 하나씩 완료 여부를 판정한다.
모델마다 유효한 URL이 하나라도 있으면 경고가 사라지던 이전 방식은 세 모델이 T2만 제출해 작업 12개가 비어도
알리지 못했다(2026-W50). 0건 결과도 '검색을 실제로 했다는 근거'가 있을 때만 완료로 인정한다.

상태
- complete        유효한 후보 URL이 1건 이상
- searched_zero   후보 0건이지만 검색 근거(searched 목록, T1은 coverage의 checked)가 있음 → 완료로 인정
- not_run         결과 파일 없음
- failed          JSON 파싱 실패(잘린 답 포함), 후보가 전부 형식 오류, 근거 없는 0건
- stale           결과 파일이 지금 프롬프트보다 먼저 저장됨(기간·주제가 바뀐 프롬프트의 답일 수 있음)

프롬프트 매니페스트(work/{주차}/prompts/manifest.json)에 프롬프트별 sha256·기간·생성 시각을 남기고,
검사 결과(out/{주차}/…-discovery-r{n}.json)는 같은 revision의 package·send가 확인한다(필수 작업 미완료 시 중단)."""
import hashlib
import json
from datetime import datetime
from pathlib import Path

from .ref import KST
from .settings import LLM_AGENTS, PROMPT_TOPICS, file_name

DONE = ("complete", "searched_zero")
MANIFEST = "manifest.json"
RESURVEY_TOPICS = ["T1", "T2", "T3", "T4", "B"]   # 2026-12-05: B 경로도 재조사(더 볼 거리·단신 후보 누락 방지)


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def manifest_path(settings, issue_week):
    return Path(settings.work_dir(issue_week)) / "prompts" / MANIFEST


def load_manifest(settings, issue_week):
    p = manifest_path(settings, issue_week)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return {}


def candidate_scopes(settings, issue_week, start, end):
    from .candidates import candidate_scope

    directory = manifest_path(settings, issue_week).parent
    manifest = load_manifest(settings, issue_week)
    names = [_prompt_name(topic, resurvey) for topic in PROMPT_TOPICS for resurvey in (False, True)]
    scopes = {}
    for name in [*names, "supplement.txt"]:
        prompt = directory / name
        if prompt.is_file():
            scopes[name] = candidate_scope(prompt, issue_week, start, end, manifest.get(name, {}).get("generated_at"))
    return scopes


def record_prompt(settings, issue_week, name, text, kind, topic, start, end, weeks, now=None):
    """prompt 명령이 프롬프트 파일을 쓸 때 매니페스트에 sha256·기간을 남긴다. 같은 내용이면 생성 시각을 바꾸지 않는다."""
    m = load_manifest(settings, issue_week)
    h = sha(text)
    old = m.get(name)
    if not old or old.get("sha256") != h:
        m[name] = {"kind": kind, "topic": topic, "sha256": h, "window_start": start.isoformat(),
                   "window_end_exclusive": end.isoformat(), "weeks": weeks,
                   "generated_at": (now or datetime.now(KST)).isoformat(timespec="seconds")}
    p = manifest_path(settings, issue_week)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(m, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return m[name]


def required_agents(settings):
    agents = (settings.c.get("collection") or {}).get("discovery_agents") or LLM_AGENTS
    return [a for a in agents if a in LLM_AGENTS]


def _prompt_name(topic, resurvey):
    return f"{'resurvey-' if resurvey else ''}{topic}.txt"


def task_status(log, prompt_entry=None, file_mtime=None):
    """후보 파일 로그(load_candidate_files) 하나 → (상태, 사유)."""
    if log is None:
        return "not_run", "결과 파일 없음"
    if log.get("stale_attempt"):
        return "stale", "자동 탐색 결과의 발행 기간 또는 프롬프트 범위가 바뀜"
    if log.get("error"):
        return "failed", log["error"]
    if prompt_entry and file_mtime is not None:
        try:
            gen = datetime.fromisoformat(prompt_entry["generated_at"]).timestamp()
        except (KeyError, ValueError):
            gen = None
        if gen is not None and file_mtime < gen:
            return "stale", "결과 파일이 지금 프롬프트보다 먼저 저장됨(프롬프트를 다시 만든 뒤의 답이 아님)"
    if log.get("attempt_valid", log.get("valid", 0)) > 0:
        return "complete", f"유효 후보 {log['valid']}건"
    if log.get("invalid", 0) > 0:
        return "failed", f"후보 {log['invalid']}건이 모두 형식 오류"
    if log.get("searched"):
        return "searched_zero", "검색 근거 있음·후보 0건"
    return "failed", "후보 0건이고 검색 근거(searched·coverage)가 없음"


def evaluate_tasks(settings, issue_week, logs, candidates_dir, resurvey=False, topics=None):
    """모델 × 주제 작업별 상태 목록."""
    manifest = load_manifest(settings, issue_week)
    by_key = {}
    for lg in logs:
        if lg.get("agent") and lg.get("topic") and bool(lg.get("resurvey")) == resurvey and lg.get("topic") != "보강":
            by_key[(lg["agent"], lg["topic"])] = lg
    topics = topics if topics is not None else (RESURVEY_TOPICS if resurvey else PROMPT_TOPICS)
    out = []
    for agent in required_agents(settings):
        for topic in topics:
            lg = by_key.get((agent, topic))
            pe = manifest.get(_prompt_name(topic, resurvey))
            mtime = None
            if lg:
                p = Path(candidates_dir) / lg["file"]
                mtime = p.stat().st_mtime if p.exists() else None
            status, reason = task_status(lg, pe, mtime)
            out.append({"agent": agent, "topic": topic, "kind": "resurvey" if resurvey else "regular", "status": status,
                        "reason": reason, "file": lg["file"] if lg else None, "valid": lg.get("valid", 0) if lg else 0,
                        "prompt_sha256": pe.get("sha256") if pe else None})
    return out


def requested_resurvey_topics(settings, issue_week):
    """재조사 프롬프트를 만든 주제(prompt --resurvey). 만든 적이 없으면 빈 목록."""
    m = load_manifest(settings, issue_week)
    return [v["topic"] for v in m.values() if v.get("kind") == "resurvey" and v.get("topic") in RESURVEY_TOPICS]


def topics_done(tasks, topics):
    """주제별 완료: 필수 모델 모두의 작업이 완료(유효 후보 또는 근거 있는 0건)여야 그 주제가 끝난 것이다.
    한 모델이라도 잘리거나 빠지면 그 주제는 미완료로 남는다."""
    out = []
    for t in topics:
        mine = [x for x in tasks if x["topic"] == t]
        if mine and all(x["status"] in DONE for x in mine):
            out.append(t)
    return sorted(out)


def resurvey_reasons(settings, merged, stats, competitor_names=None):
    """재조사(보완 탐색)가 필요한 이유 목록. 비어 있으면 필요 없음.
    complete 미달 외에 필수 발행처 기간 미충족·순회 실패, 경쟁사 채널 미확인, 경쟁사 원문 조회 실패를 본다."""
    from .competitors import find_company
    reasons = []
    imin = settings.c["thresholds"]["intake_min"]
    s = merged["summary"]
    if s["complete"] < imin:
        reasons.append({"code": "INTAKE_MIN", "detail": f"complete {s['complete']}건 < intake_min {imin}건"})
    for g in stats.get("registry") or []:
        if g.get("status") == "skip":
            continue
        if g.get("capped"):
            reasons.append({"code": "FEED_CAPPED", "detail": f"{g['id']} 순회가 발행처 상한에 걸려 기간 안 항목이 남았을 수 있음({g.get('note')})"})
        elif g.get("covers_start") is False:
            reasons.append({"code": "FEED_SHORT", "detail": f"{g['id']} 피드가 기간 시작을 덮지 못함(가장 오래된 항목 {g.get('oldest')})"})
        elif g.get("status") not in (200, None) or (g.get("status") is None and g.get("note")):
            reasons.append({"code": "FEED_FAILED", "detail": f"{g['id']} 순회 실패({g.get('note') or g.get('status')})"})
    comps = competitor_names or []
    checked = set()
    for lg in stats.get("llm_files") or []:
        for c in lg.get("coverage") or []:
            if c.get("checked"):
                checked.add(c["company"])
    unchecked = [c for c in comps if c not in checked]
    if comps and unchecked:
        reasons.append({"code": "COMPETITOR_UNCHECKED", "detail": "확인 기록 없는 경쟁사: " + ", ".join(unchecked)})
    comp_objs = (settings.queries or {}).get("competitors") or []
    failed = []
    for r in merged.get("records") or []:
        if r["status"] != "partial" or not set(r.get("reason_codes") or []) & {"FETCH_FAILED", "ACCESS_BLOCKED", "BODY_MISSING"}:
            continue
        if find_company(comp_objs, r.get("title"), r.get("publisher") or r.get("source_url")):
            failed.append(r.get("title") or r["source_url"])
    if failed:
        reasons.append({"code": "COMPETITOR_FETCH_FAILED", "detail": f"경쟁사 관련 원문 조회 실패 {len(failed)}건: " + "; ".join(x[:40] for x in failed[:5])})
    return reasons


FETCH_CODES = {"FETCH_FAILED", "ACCESS_BLOCKED", "BODY_MISSING", "BODY_TRUNCATED", "PAYWALL"}
DROPOUT_MAX = 40


def dropouts(settings, merged):
    """원문을 가져오지 못해 사내로 넘어가지 못한 중요 후보(9.5.1 누락 추적). 중요: 경쟁사 관련, 둘 이상의 경로(모델·순회)가
    함께 찾음, 공식 채널(company_official·순회). 사내 검토 ②의 'M 누락 점검'과 trace.csv에 보인다."""
    from .competitors import record_company
    comps = (settings.queries or {}).get("competitors") or []
    out = []
    for r in merged.get("records") or []:
        if r["status"] == "complete" or not set(r.get("reason_codes") or []) & FETCH_CODES:
            continue
        why = []
        comp = record_company(comps, r)
        if comp:
            why.append(f"경쟁사 {comp}")
        agents = {x.get("agent") for x in r.get("discovery") or [] if x.get("route") == "llm_search"}
        routes = {x.get("route") for x in r.get("discovery") or []}
        if len(agents) >= 2 or len(routes) >= 2:
            why.append(f"여러 경로가 찾음({', '.join(sorted(agents | (routes - {'llm_search'})))})")
        if r.get("source_type") == "company_official" or "registry" in routes:
            why.append("공식 채널")
        if why:
            out.append({"doc_id": r["doc_id"], "url": r["source_url"], "title": r.get("title"), "publisher": r.get("publisher"),
                        "status": r["status"], "reason_codes": r.get("reason_codes") or [], "why": why,
                        "routes": sorted({f"{x.get('route')}:{x.get('agent')}" for x in r.get("discovery") or []})})
    out.sort(key=lambda x: (-len(x["why"]), x["doc_id"]))
    return out[:DROPOUT_MAX]


def supplement_coverage(settings, issue_week, merged, logs):
    """보강 수집(9.12) 대상 자료별 처리 근거. 대상 doc_id를 가리키는 수집 기록(본문 링크·LLM 보강 후보)이 있거나
    보강 답의 searched에 그 doc_id가 있어야 '처리됨'이다. 사내 S2X는 처리되지 않은 대상이 남으면 다시 멈춘다."""
    from .candidates import SUPPLEMENT_FILE, load_supplement
    targets = [t["doc_id"] for t in load_supplement(Path(settings.work_dir(issue_week)) / "manual" / SUPPLEMENT_FILE) if t.get("doc_id")]
    if not targets:
        return None
    answered = sorted({lg["agent"] for lg in logs if lg.get("topic") == "보강"
                       and not lg.get("error") and not lg.get("stale_attempt")})
    rows, handled = {}, []
    for t in targets:
        tag = f"[보강] {t}"
        body = sorted({r["doc_id"] for r in merged.get("records") or [] for x in r.get("discovery") or []
                       if (x.get("query") or "").startswith(tag) and x.get("route") == "body_link"})
        llm = sorted({r["doc_id"] for r in merged.get("records") or [] for x in r.get("discovery") or []
                      if (x.get("query") or "").startswith(tag) and x.get("route") == "llm_search"})
        searched = sorted({lg["agent"] for lg in logs if lg.get("topic") == "보강" and t in (lg.get("searched_docs") or [])})
        rows[t] = {"body_link_docs": body, "llm_docs": llm, "searched_by": searched}
        if body or llm or searched:
            handled.append(t)
    return {"targets": rows, "answered_agents": answered, "handled": handled,
            "unhandled": [t for t in targets if t not in handled]}


def evaluate(settings, issue_week, merged, stats, candidates_dir):
    """수집 1회(revision)의 탐색 완료 검사 결과. ok가 거짓이면 package·send가 멈춘다(운영자 승인 기록이 있으면 진행)."""
    logs = stats.get("llm_files") or []
    regular = evaluate_tasks(settings, issue_week, logs, candidates_dir)
    missing = [t for t in regular if t["status"] not in DONE]
    comp_names = [c["name"] for c in (settings.queries or {}).get("competitors") or []]
    reasons = resurvey_reasons(settings, merged, stats, comp_names)
    requested = requested_resurvey_topics(settings, issue_week)
    rs_tasks = evaluate_tasks(settings, issue_week, logs, candidates_dir, resurvey=True, topics=requested) if requested else []
    done_topics = topics_done(rs_tasks, requested)
    rs_missing = [t for t in requested if t not in done_topics]
    resurvey = {"needed": bool(reasons), "reasons": reasons, "requested_topics": requested, "done_topics": done_topics,
                "missing_topics": rs_missing if requested else (RESURVEY_TOPICS if reasons else []),
                "done": bool(requested) and not rs_missing, "tasks": rs_tasks}
    ok = not missing and (not resurvey["needed"] or resurvey["done"])
    return {"issue_week": issue_week, "revision": merged["revision"], "window_start": merged["window_start"],
            "window_end_exclusive": merged["window_end_exclusive"], "window_weeks": merged["window_weeks"],
            "agents": required_agents(settings), "tasks": regular, "missing": [f"{t['agent']}-{t['topic']}" for t in missing],
            "resurvey": resurvey, "supplement": supplement_coverage(settings, issue_week, merged, logs),
            "dropouts": dropouts(settings, merged), "ok": ok}


def write(settings, issue_week, revision, result):
    p = Path(settings.out_dir(issue_week)) / file_name(issue_week, "discovery", revision)
    p.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return p


def load(settings, issue_week, revision):
    p = Path(settings.out_dir(issue_week)) / file_name(issue_week, "discovery", revision)
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def blocking_lines(result):
    """package·send가 멈출 때 보여 줄 사유."""
    lines = []
    if result is None:
        return ["탐색 완료 검사 결과가 없습니다. 이 revision은 검사 도입 전 수집이므로 `run`을 다시 실행하세요."]
    if result["missing"]:
        lines.append("미완료 탐색 작업 " + str(len(result["missing"])) + "개: " + ", ".join(result["missing"]))
        lines += [f"  - {t['agent']}-{t['topic']}: {t['status']} ({t['reason']})" for t in result["tasks"] if t["status"] not in DONE]
    rs = result["resurvey"]
    if rs["needed"] and not rs["done"]:
        lines.append("재조사 필요(미완료 주제 " + ", ".join(rs["missing_topics"]) + "): "
                     + "; ".join(r["detail"] for r in rs["reasons"]))
    return lines


def approval_path(settings, issue_week, revision):
    return Path(settings.out_dir(issue_week)) / "package" / f"approval-r{revision}.json"


def record_approval(settings, issue_week, revision, reason, by, result, now=None):
    """필수 탐색이 끝나지 않은 채 진행할 때의 운영자 승인 기록(사유 필수)."""
    if not (reason or "").strip():
        raise ValueError("승인 사유가 비어 있습니다")
    rec = {"issue_week": issue_week, "revision": revision, "reason": reason.strip(), "approved_by": by or "operator",
           "approved_at": (now or datetime.now(KST)).isoformat(timespec="seconds"),
           "missing": result["missing"] if result else None,
           "resurvey_missing": result["resurvey"]["missing_topics"] if result else None}
    p = approval_path(settings, issue_week, revision)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rec, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return rec


def load_approval(settings, issue_week, revision):
    p = approval_path(settings, issue_week, revision)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def gate(settings, issue_week, revision):
    """(통과 여부, 검사 결과, 승인 기록, 사유 줄)."""
    result = load(settings, issue_week, revision)
    lines = blocking_lines(result) if result is None or not result["ok"] else []
    approval = load_approval(settings, issue_week, revision) if lines else None
    return (not lines or approval is not None), result, approval, lines
