"""주요 기사 누락 추적(설계서 9.5.1, 2026-12-05).

후보 → 수집 → 1단계 적합도 → 사건 묶음·대장 대조 → 점수 → 지면까지 자료(doc_id)마다 한 줄로 남긴다
(review/{주차}-trace.csv). 빠진 자료에는 어느 단계에서 왜 빠졌는지를 ID와 함께 적는다.

중요 후보 누락(검토 ②의 'M 누락 점검'에 보인다. 사외 프로필에서도 보인다):
- 수집 실패: 사외 수집에서 원문을 가져오지 못한 중요 후보(manifest discovery.dropouts — 경쟁사·여러 경로·공식 채널)
- 자동 판정 실패: 1단계 적합도 판정이 실패해 보류된 자료
- 중복 판정 제외: 대장에서 '변화 없는 같은 사건'으로 빠졌지만 점수가 핵심 자격 이상이거나 경쟁사인 사건
- 경계 아래: 다시 채점하면 게재되지만 묻지 않고 빠진 사건(재채점 시 게재), 핵심 자격 점수인데 편성 한도로 빠진 사건
- 경쟁사 자료 제외: 1단계에서 제외(EXCLUDE)된 경쟁사 자료
더 볼 거리에 실린 자료는 누락으로 보지 않는다."""
import csv

COLUMNS = ["doc_id", "title", "publisher", "url", "routes", "fit", "fit_note", "event_id", "event_kind", "ledger",
           "score", "cap", "slot", "rank", "more", "outcome", "drop_stage", "drop_reason", "important", "rescore_history"]


def _routes(rec):
    return ";".join(sorted({f"{x.get('route')}:{x.get('agent')}" for x in rec.get("discovery") or []}))


def build(records, fit, events, more_doc_ids=(), dropouts=(), cfg=None):
    """반환: (행 목록, 중요 누락 목록). 중요 누락: {kind, ref, title, reason}."""
    cfg = cfg or {}
    core_min = cfg.get("core_min_score", 70)
    more = set(more_doc_ids or ())
    by_doc = {}
    for e in events:
        for d in e.get("doc_ids") or []:
            by_doc.setdefault(d, e)
    rows, missing = [], []
    for d in sorted(records):
        rec, f, e = records[d], fit.get(d) or {}, by_doc.get(d)
        sc = (e or {}).get("score") or {}
        slot = (e or {}).get("slot")
        row = {"doc_id": d, "title": rec.get("title") or "", "publisher": rec.get("publisher") or "", "url": rec.get("source_url"),
               "routes": _routes(rec), "fit": f.get("decision") or "", "fit_note": f.get("note") or ";".join(f.get("flags") or []),
               "event_id": (e or {}).get("event_id", ""), "event_kind": (e or {}).get("kind", ""),
               "ledger": ((e or {}).get("ledger") or {}).get("verdict", ""), "score": sc.get("total") if sc.get("total") is not None else "",
               "cap": (e or {}).get("cap") or "", "slot": slot or "", "rank": (e or {}).get("rank") or "",
               "more": "Y" if d in more else "", "outcome": "", "drop_stage": "", "drop_reason": "", "important": ""}
        row["rescore_history"] = (e or {}).get("rescore_history", "")
        if slot in ("core", "brief"):
            row["outcome"] = {"core": "핵심", "brief": "단신"}[slot]
        elif d in more:
            row["outcome"] = "더 볼 거리"
            if e is not None and "재채점 시 게재" in (e.get("flags") or []) and e.get("rep_doc_id", d) == d:
                # 다시 채점하면 기사로 실리는데 더 볼 거리 한 줄로만 남은 사건: 편집자가 보게 한다
                row["important"] = "경계 아래(더 볼 거리)"
                missing.append({"kind": "경계 아래(더 볼 거리)", "ref": e["event_id"], "doc_id": d, "title": rec.get("title") or "",
                                "reason": f"편성: {e.get('note') or '-'} · 다시 채점하면 게재"})
        else:
            row["outcome"] = "미게재"
            stage, reason = _drop(f, e)
            row.update(drop_stage=stage, drop_reason=reason)
            imp = _important(f, e, core_min)
            if imp:
                row["important"] = imp
                missing.append({"kind": imp, "ref": (e or {}).get("event_id") or d, "doc_id": d, "title": rec.get("title") or "",
                                "reason": f"{stage}: {reason}"})
        rows.append(row)
    seen = set()
    for x in dropouts or ():
        if x.get("doc_id") in records or x.get("doc_id") in seen:
            continue
        seen.add(x.get("doc_id"))
        why = ", ".join(x.get("reason_codes") or [])
        rows.append({"doc_id": x.get("doc_id"), "title": x.get("title") or "", "publisher": x.get("publisher") or "",
                     "url": x.get("url"), "routes": ";".join(x.get("routes") or []), "fit": "", "fit_note": "", "event_id": "",
                     "event_kind": "", "ledger": "", "score": "", "cap": "", "slot": "", "rank": "", "more": "",
                     "outcome": "미반입", "drop_stage": "수집", "drop_reason": f"{x.get('status')} {why}".strip(),
                     "important": "수집 실패"})
        missing.append({"kind": "수집 실패", "ref": x.get("doc_id"), "doc_id": x.get("doc_id"), "title": x.get("title") or x.get("url"),
                        "reason": f"수집: {why or x.get('status')} · {'; '.join(x.get('why') or [])}"})
    return rows, missing


def _drop(f, e):
    if f.get("decision") == "HOLD":
        return "1단계", f.get("note") or "보류"
    if f.get("decision") == "EXCLUDE":
        return "1단계", f"제외({f.get('exclusion_code') or f.get('note') or '-'})"
    if e is None:
        return "사건 묶음", "사건 없음"
    if (e.get("ledger") or {}).get("verdict") == "SAME_NO_CHANGE":
        return "대장 대조", f"변화 없는 같은 사건({e['ledger'].get('key') or '-'})"
    if e.get("status") == "HOLD":
        return "점수", e.get("note") or "보류"
    return "편성", e.get("note") or e.get("slot") or "-"


def _important(f, e, core_min):
    if "자동 판정 실패" in (f.get("flags") or []):
        return "자동 판정 실패"
    if e is None:
        return ""
    total = (e.get("score") or {}).get("total")
    if (e.get("ledger") or {}).get("verdict") == "SAME_NO_CHANGE" and ((total or 0) >= core_min or e.get("competitor")):
        return "중복 판정 제외"
    if "재채점 시 게재" in (e.get("flags") or []):
        return "경계 아래"
    if e.get("status") == "PASS" and e.get("slot") == "out" and (total or 0) >= core_min:
        return "경계 아래"
    if f.get("decision") == "EXCLUDE" and e.get("competitor"):
        return "경쟁사 자료 제외"
    return ""


def write_csv(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS)
        w.writeheader()
        for r in rows:
            w.writerow(r)
    return path


KIND_ORDER = ["경계 아래(더 볼 거리)", "경계 아래", "중복 판정 제외", "자동 판정 실패", "수집 실패", "경쟁사 자료 제외"]


def merge_missing(missing):
    """같은 제목(같은 글이 여러 언어·주소로 들어온 경우)을 한 줄로 합치고 중요한 종류부터 늘어놓는다(2026-12-13).
    W51: 'M 누락 점검' 앞쪽 12줄이 SK하이닉스 Tech Note 같은 글의 반복으로 채워져 정작 볼 후보가 묻혔다. 반환 항목에 count가 붙는다."""
    import re
    groups = {}
    for m in missing:
        key = (m["kind"], re.sub(r"\W+", "", (m.get("title") or m.get("ref") or "").lower())[:40])
        if key in groups:
            groups[key]["count"] += 1
        else:
            groups[key] = dict(m, count=1)
    rank = {k: i for i, k in enumerate(KIND_ORDER)}
    return sorted(groups.values(), key=lambda m: (rank.get(m["kind"], len(KIND_ORDER)), -m["count"], m["ref"] or ""))


def render_lines(missing, limit=12):
    """검토 ②의 'M 누락 점검' 줄. 묻지 않는 정보이며, 싣기로 하면 처음부터 다시 편성하거나 다음 호에 반영한다.
    같은 글은 한 줄로 합치고(×N건) 중요한 종류부터 보인다."""
    if not missing:
        return ["[M 누락 점검]   (없음)"]
    merged = merge_missing(missing)
    L = [f"[M 누락 점검]   중요 후보 {len(missing)}건이 실리지 않았습니다(같은 글을 합쳐 {len(merged)}줄, 전체 추적: review/…-trace.csv)"]
    for n, m in enumerate(merged[:limit], 1):
        times = f" ×{m['count']}건" if m["count"] > 1 else ""
        L.append(f"  M{n} [{m['kind']}] {(m['title'] or '')[:50]}{times} — {m['reason'][:90]} ({(m['ref'] or '')[:24]})")
    if len(merged) > limit:
        L.append(f"  … 외 {len(merged) - limit}줄")
    L.append("  (싣기로 하면 응답 대신 '처음부터'로 편성부터 다시 하거나 다음 호에 반영합니다. 'K 실을지 확인할 후보'에 있으면 K로 올립니다)")
    return L
