"""S5 자동 편성(설계서 9.5) → review/{issue_week}-selection.csv."""
import csv
from datetime import datetime

from collector.competitors import find_company
from collector.ref import KST

from .common import add_flag, evidence_text, trunc
from .events import _norm, ledger_label
from .score import METRICS, detect_competitor  # noqa: F401  (detect_competitor는 이전 위치 호환)

CSV_COLUMNS = ["rank", "slot", "event_id", "total", "placement_cap", "title_draft", "claim", "stage", "evidence",
               "ledger", "flags", "note", "competitor", "sources", "latest_published"]
SELECT_FLAGS = ("동점", "경쟁사 채움")      # select가 매번 다시 붙이는 표시(다시 편성할 때 먼저 지운다)


def _tie_key(ev):
    """점수 비교 키: 총점 → MTC 연관성(적용 영역 + 대상) → 경쟁사 사건 → 근거 수준 → 이번 주 변화.
    v4.7 개편(2026-12-01): 제조 AI 연관성이 먼저이고 경쟁사 여부는 그다음이다."""
    t = ev["score"]["tiers"]
    return (ev["score"]["total"], t["mtc_area"] + t["mtc_target"], 1 if ev.get("competitor") else 0, t["evidence_level"],
            t["weekly_change"])


def latest_published(ev, records):
    """사건 자료 중 가장 늦은 발행 시각(KST ISO 문자열). 자료나 날짜가 없으면 빈 문자열(가장 오래된 것으로 본다)."""
    best = ""
    for d in ev.get("doc_ids") or []:
        rec = (records or {}).get(d) or {}
        if rec.get("published_at"):
            v = datetime.fromisoformat(rec["published_at"]).astimezone(KST).isoformat()
        elif rec.get("published_date"):
            v = rec["published_date"] + "T00:00:00+09:00"
        else:
            continue
        best = max(best, v)
    return best


def order_key(ev, records=None):
    """편성 정렬 키(모두 내림차순): 점수 비교 키 → 근거 자료 수(여러 매체가 다룬 사건 먼저) → 최신 발행 먼저."""
    return _tie_key(ev) + (len(ev.get("doc_ids") or []), latest_published(ev, records))


def sort_candidates(events, records=None):
    """order_key 내림차순. 모두 같으면 event_id 오름차순으로 고정한다(같은 입력이면 순서가 항상 같다)."""
    return sorted(sorted(events, key=lambda e: e["event_id"]), key=lambda e: order_key(e, records), reverse=True)


def subject_key(ev, cfg=None):
    """같은 주체 판정 키(9.5). 주체가 별칭 묶음(경쟁사 목록 + checks.CO_ALIASES)의 이름·별칭과 맞으면 묶음의 대표 이름을 쓴다.
    그래서 'SK hynix'와 'SK하이닉스', 'TSMC'와 '台積電'은 같은 주체다. 묶음에 없으면 기호·공백을 지운 주체, 주체가 없으면 경쟁사 이름."""
    from .checks import alias_groups
    groups = [{"name": g[0], "aliases": g[1:]} for g in alias_groups(cfg)]
    subj = ev.get("subject") or ""
    name = find_company(groups, subj) if subj.strip() else None
    if name:
        return "co:" + _norm(name)
    if subj.strip():
        return _norm(subj)
    return ("co:" + _norm(ev["competitor"])) if ev.get("competitor") else ev["event_id"]


def select(events, cfg, records=None):
    """사건의 slot·rank·flags를 정한다(제자리 수정). 반환: 요약 dict. records는 경쟁사 판정(대표 자료 발행처·제목)과
    정렬의 근거 자료 수·발행 시각에 쓴다."""
    core_min, brief_min = cfg["core_min_score"], cfg["brief_min_score"]
    comp_min = cfg.get("competitor_core_min", 2)
    comp_floor = cfg.get("competitor_fill_min_score", 0) or 0
    core_gap, core_min_count = cfg.get("core_gap", 10), cfg.get("core_min_count", 2)
    core_max = cfg.get("core_max") or 99
    bg_max = cfg.get("brief_background_max", 1)
    for ev in events:
        ev["competitor"] = detect_competitor(ev, records, cfg)
        ev["flags"] = [f for f in ev.get("flags") or [] if f not in SELECT_FLAGS]
    for ev in events:
        if ev["status"] == "HOLD":
            ev["slot"], ev["rank"] = "hold", None
        elif ev["status"] == "EXCLUDE":
            ev["slot"], ev["rank"] = "out", None
    passed = [e for e in events if e["status"] == "PASS" and e["score"]["total"] is not None]
    cands = sort_candidates([e for e in passed if e["score"]["total"] >= brief_min], records)

    # 핵심(v4.7): 게재 상한이 단신인 사건은 점수와 관계없이 뺀다. core_min 이상을 점수 낙차(core_gap)에서 자른다.
    # 경쟁사 사건도 1단계 적합도·점수 판정을 통과한 제조 AX·AI 사건(PASS)만 여기에 온다.
    # 같은 주체는 핵심+단신을 합쳐 same_subject_max건까지이며(별칭은 한 주체로 센다), 넘는 사건은 점수가 낮은 쪽부터 빠진다.
    limit = cfg.get("same_subject_max") or 99
    count, subj_skipped = {}, set()

    def room(e):
        if count.get(subject_key(e, cfg), 0) >= limit:
            subj_skipped.add(e["event_id"])
            return False
        return True

    def take(e):
        k = subject_key(e, cfg)
        count[k] = count.get(k, 0) + 1

    # 핵심 자격(v4.7 개편): 게재 상한이 단신이 아닌 사건(MTC 연관성 미달·산업 배경 등은 상한이 단신). 정렬 순.
    eligible = [e for e in cands if e["cap"] != "brief"]
    pool = [e for e in eligible if e["score"]["total"] >= core_min]
    # 낙차 컷: 바로 앞 사건보다 core_gap점 이상 낮아지는 첫 지점에서 자른다. 앞의 core_min_count건(4)은 낙차와 관계없이 핵심이고,
    # 낙차는 그 뒤에서부터 찾는다. 핵심은 최대 core_max건(6).
    cut = len(pool)
    for i in range(max(1, core_min_count), len(pool)):
        if pool[i - 1]["score"]["total"] - pool[i]["score"]["total"] >= core_gap:
            cut = i
            break
    core = []
    for e in pool[:cut]:
        if len(core) < core_max and room(e):
            core.append(e)
            take(e)
    # 최소 채우기(2026-12-01 개편): core_min_score 이상이 core_min_count건보다 적으면
    # ① 경쟁사 사건을 먼저 채운다. 점수 하한은 competitor_fill_min_score(기본 0, 사실상 없음)이고, 제조 AI와 무관한 소식이
    #    들어오지 않도록 PASS이면서 게재 상한이 단신이 아닌 사건(적용 영역이 팹 운영 직접·인접)만 쓴다.
    # ② 그래도 모자라면 핵심 자격이 있는 나머지(core_fill_min_score 이상, 기본 55)를 정렬 순으로 더한다.
    need = min(core_min_count, core_max)
    comp_fill = sort_candidates([e for e in passed if e["competitor"] and e["cap"] != "brief"
                                 and e["score"]["total"] >= comp_floor], records)
    for e in comp_fill:
        if len(core) >= need:
            break
        if e not in core and room(e):
            core.append(e)
            take(e)
            add_flag(e, "경쟁사 채움")
    fill_floor = cfg.get("core_fill_min_score", brief_min)     # ② 채우기 하한은 단신 하한과 따로 둔다(2026-12-04, 단신 50·채우기 55)
    for e in eligible:
        if len(core) >= need:
            break
        if e not in core and fill_floor <= e["score"]["total"] < core_min and room(e):
            core.append(e)
            take(e)
    # 경쟁사 최소: 핵심 밖의 자격 경쟁사 사건(core_min 이상)을 정렬 순으로 더해 competitor_core_min건을 채운다.
    # 핵심이 core_max건으로 차 있으면 가장 낮은 비경쟁사 사건과 바꾼다.
    for e in pool:
        if sum(1 for c in core if c["competitor"]) >= comp_min:
            break
        if e in core or not e["competitor"] or not room(e):
            continue
        if len(core) >= core_max:
            out_e = next((c for c in sorted(core, key=lambda c: c["score"]["total"]) if not c["competitor"]), None)
            if out_e is None:
                break
            core.remove(out_e)
            count[subject_key(out_e, cfg)] -= 1
        core.append(e)
        take(e)
    core = sort_candidates(core, records)      # 핵심 안의 순서도 편성 정렬 키 순
    # 단신: 남은 brief_min 이상 중 최대 brief_max건, 정렬 순. 산업 배경은 최대 brief_background_max건(기본 1).
    max_brief = cfg["brief_max"]
    brief, background, bg_skipped = [], 0, set()
    for e in cands:
        if e in core:
            continue
        if len(brief) >= max_brief:
            break
        if not room(e):
            continue
        if e["score"]["tiers"]["mtc_area"] == 10:
            if background >= bg_max:
                bg_skipped.add(e["event_id"])      # 산업 배경 한도에 걸려 건너뜀
                continue
            background += 1
        brief.append(e)
        take(e)
    chosen = core + brief
    for e in passed:
        if e in chosen:
            continue
        e["slot"], e["rank"] = "out", None
        if e["score"]["total"] < brief_min:
            e["note"] = f"점수 미달({e['score']['total']}<{brief_min})"
        else:
            e["note"] = ("같은 주체 한도" if e["event_id"] in subj_skipped else
                         f"편성 한도 초과(산업 배경은 {bg_max}건)" if e["event_id"] in bg_skipped else "편성 한도 초과")
    for i, e in enumerate(core, 1):
        e["slot"], e["rank"] = "core", i
    for i, e in enumerate(brief, len(core) + 1):
        e["slot"], e["rank"] = "brief", i
    # 동점: 정렬 키(근거 자료 수·발행 시각까지)가 모두 같아 event_id로 순서가 정해진 사건. 편성 대상에 있으면 표시한다.
    for e in passed:
        same = [o for o in passed if order_key(o, records) == order_key(e, records)]
        if len(same) > 1 and any(o in chosen for o in same):
            add_flag(e, "동점")
    return {"candidates": len(chosen), "core": len(core), "brief": len(brief)}


def boundary_ties(events, records=None):
    """편성 경계에 걸린 동점 묶음: 정렬 키가 모두 같은데 지면(핵심·단신·제외)이 갈린 사건들. 반환: [[사건, …], …]"""
    passed = [e for e in events if e["status"] == "PASS" and e.get("score") and e["score"]["total"] is not None]
    groups = {}
    for e in passed:
        groups.setdefault(order_key(e, records), []).append(e)
    return [sorted(g, key=lambda e: e["event_id"]) for g in groups.values()
            if len(g) > 1 and len({e["slot"] for e in g}) > 1 and any(e["slot"] in ("core", "brief") for e in g)]


def rerank(events, records=None):
    """편집자가 지면을 정한 뒤 번호를 다시 매긴다: 핵심 → 단신, 각각 편성 정렬 키 순."""
    core = sort_candidates([e for e in events if e["slot"] == "core"], records)
    brief = sort_candidates([e for e in events if e["slot"] == "brief"], records)
    for i, e in enumerate(core + brief, 1):
        e["rank"] = i
    for e in events:
        if e["slot"] not in ("core", "brief"):
            e["rank"] = None


def rescore_crossings(events, alts, cfg, records=None):
    """확인 채점 결과(alts: {event_id: 사본 | None})로 사건마다 편성을 다시 돌려 지면이 어떻게 되는지 본다.
    다른 사건은 1차 점수 그대로 두고 그 사건만 바꾼다. 반환: 사건별 비교 항목 목록(crossed = 핵심↔단신 경계를 넘음)."""
    import copy
    items = []
    for ev in [e for e in events if e["event_id"] in alts]:
        alt = alts[ev["event_id"]]
        sc = ev["score"]
        item = {"event_id": ev["event_id"], "slot": ev["slot"], "total": sc["total"], "tiers": dict(sc["tiers"]),
                "reasons": dict(sc.get("tier_reasons") or {}), "cap": ev["cap"]}
        if alt is None:
            items.append(dict(item, alt_status="FAILED", alt_slot=None, alt_total=None, alt_tiers={}, alt_reasons={},
                              alt_cap=None, alt_cap_reasons=[], crossed=False))
            continue
        trial = copy.deepcopy(events)
        trial = [copy.deepcopy(alt) if e["event_id"] == ev["event_id"] else e for e in trial]
        select(trial, cfg, records)
        alt_slot = next(e["slot"] for e in trial if e["event_id"] == ev["event_id"])
        asc = alt.get("score") or {}
        items.append(dict(item, alt_status=alt["status"], alt_slot=alt_slot, alt_total=asc.get("total"),
                          alt_tiers=dict(asc.get("tiers") or {}), alt_reasons=dict(asc.get("tier_reasons") or {}),
                          alt_cap=alt["cap"], alt_cap_reasons=list(alt.get("cap_reasons") or []),
                          # 경계: 핵심↔단신을 넘거나, 미게재(out) 사건이 다시 채점하면 게재되는 경우
                          crossed={ev["slot"], alt_slot} == {"core", "brief"}
                          or (ev["slot"] == "out" and alt_slot in ("core", "brief"))))
    return items


def core_eligible(events, cfg):
    """핵심 자격: core_min_score 이상이면서 게재 상한이 단신이 아닌 사건(8장 분모 정의, MTC 연관성 미달은 상한이 단신)."""
    return [e for e in events if e["status"] == "PASS" and e["score"] and e["score"]["total"] is not None
            and e["score"]["total"] >= cfg["core_min_score"] and e["cap"] != "brief" and e["slot"] in ("core", "brief")]


def issue_type(events, cfg):
    """8장: 정규호 / 축약호 / 현황호. 게재 가능 사건은 편성(핵심+단신)된 사건이다."""
    published = [e for e in events if e["slot"] in ("core", "brief")]
    if not published:
        return "현황호"
    if len(published) >= 3 and core_eligible(events, cfg):
        return "정규호"
    return "축약호"


def evidence_excerpt(ev, records):
    sc = ev.get("score")
    if sc and sc["evidence"]:
        text = evidence_text(sc["evidence"][0]["id"], records)
        if text:
            return trunc(text, 200)
    rec = records[ev["rep_doc_id"]]
    lead = rec["body"]["lead_ids"]
    blocks = {b["id"]: b["text"] for b in rec["body"]["blocks"]}
    return trunc(blocks.get(lead[0], rec["title"]) if lead else rec["title"], 200)


def ordered(events):
    """slot 순서(core, brief, hold, out)와 rank로 정렬한 사건 목록."""
    order = {"core": 0, "brief": 1, "hold": 2, "out": 3}
    return sorted(events, key=lambda e: (order.get(e["slot"], 4), e["rank"] or 9999, e["event_id"]))


def write_csv(path, events, records, cfg=None):
    """편성표 CSV. 같은 폴더에 편성 점검표(…-ranking.md)도 쓴다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.with_name(path.name.replace("selection.csv", "ranking.md")).write_text(ranking_md(events, records, cfg), encoding="utf-8")
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        w.writeheader()
        for e in ordered(events):
            sc = e.get("score")
            w.writerow({"rank": e["rank"] or "", "slot": e["slot"], "event_id": e["event_id"],
                        "total": sc["total"] if sc and sc["total"] is not None else "",
                        "placement_cap": e["cap"] or "", "title_draft": e["title_draft"],
                        "claim": sc["claim"] if sc else "", "stage": sc["maturity"] if sc else "",
                        "evidence": evidence_excerpt(e, records), "ledger": ledger_label(e) if e["kind"] == "event" else "NEW",
                        "flags": ";".join(e["flags"]), "note": e["note"], "competitor": e.get("competitor") or "",
                        "sources": len(e.get("doc_ids") or []), "latest_published": latest_published(e, records)[:10]})


RANK_TOPIC = {"T1_CHIPMAKER": "칩메이커", "T2_EQUIPMENT": "설비사", "T3_SOLUTION": "제조 AI 솔루션", "T4_PHYSICAL_AI": "Physical AI", "B": "기반기술"}
RANK_SLOT = {"core": "핵심", "brief": "단신", "hold": "보류", "out": "제외"}


def ranking_md(events, records, cfg=None):
    """편성 점검표(9.5, 2026-12-03): 점수 순위별 회사·분야·한 줄과 지표 점수, 편성 결과·사유. 채점 체계 점검과 편집자 판단용.
    점수가 없는 보류·제외 자료는 사유별로 묶어 제목만 싣는다. 파일만 쓰고 묻지 않는다."""
    cfg = cfg or {}
    scored = sorted((e for e in events if e.get("score") and e["score"].get("total") is not None),
                    key=lambda e: (-e["score"]["total"], e["event_id"]))
    L = ["# 편성 점검표", "",
         f"핵심 자격 {cfg.get('core_min_score', '-')}점 · 게재 하한 {cfg.get('brief_min_score', '-')}점. "
         "지표: 영역(30/20/10) · 대상(15/5) · 근거(30/22/15/8) · 구체(15/10/5) · 변화(10/5/0).", "",
         "| 순위 | 점수 | 영역·대상·근거·구체·변화 | 결과 | 분야 | 회사 | 한 줄 | 사유 |", "|---|---|---|---|---|---|---|---|"]
    for n, e in enumerate(scored, 1):
        t = e["score"].get("tiers") or {}
        tiers = "·".join(str(t.get(k, "-")) for k in ("mtc_area", "mtc_target", "evidence_level", "specificity", "weekly_change"))
        why = "; ".join(x for x in [e.get("note") or "", ", ".join(e.get("cap_reasons") or []), ";".join(e.get("flags") or [])] if x)
        cell = lambda x: str(x or "").replace("|", "/").replace("\n", " ")
        L.append(f"| {n} | {e['score']['total']} | {tiers} | {RANK_SLOT.get(e['slot'], e['slot'])} | {RANK_TOPIC.get(e.get('primary_topic'), '-')} "
                 f"| {cell(e.get('subject'))} | {cell(trunc(e.get('title_draft') or '', 60))} | {cell(why)} |")
    rest = [e for e in events if e not in scored]
    if rest:
        groups = {}
        for e in rest:
            groups.setdefault(e.get("note") or RANK_SLOT.get(e["slot"], e["slot"]), []).append(e)
        L += ["", f"## 점수 없이 빠진 자료 {len(rest)}건(사유별)", ""]
        for why, es in sorted(groups.items(), key=lambda kv: -len(kv[1])):
            L.append(f"- **{why}** {len(es)}건")
            for e in es:
                rec = records.get(e.get("rep_doc_id")) or {}
                L.append(f"  - {trunc(rec.get('publisher') or e.get('subject') or '', 24)} · {trunc(rec.get('title') or e.get('title_draft') or '', 70)}")
    return "\n".join(L) + "\n"


TOPIC_ORDER = ["T1_CHIPMAKER", "T2_EQUIPMENT", "T3_SOLUTION", "T4_PHYSICAL_AI", "B"]


def _group_held(judge, out, records, title_max):
    """보류 자료 항목을 같은 사건끼리 하나로 묶는다(9.6, v4.7 개편). S3의 묶음 단계(s3_group)를 그대로 써서
    모델이 묶음을 제안하고 코드가 모든 자료가 정확히 한 묶음에 있는지 검증한다. 두 번 실패하면 묶지 않는다.
    PASS 사건 항목은 이미 사건 단위라 그대로 둔다. 묶인 항목의 대표 자료는 S3와 같은 규칙(representative)으로 고른다."""
    from .common import representative
    from .events import propose_groups
    held = [t for t in out if t[0]["kind"] == "hold_doc"]
    if judge is None or len(held) < 2:
        return out
    groups, _ok = propose_groups(judge, [t[1] for t in held], title_max)
    by_doc = {t[1]["doc_id"]: t for t in held}
    merged = [t for t in out if t[0]["kind"] != "hold_doc"]
    for g in groups:
        parts = [by_doc[d] for d in g["doc_ids"] if d in by_doc]
        if not parts:
            continue
        rep = representative([t[1] for t in parts])
        base = next(t for t in parts if t[1]["doc_id"] == rep["doc_id"])
        topic = base[2] or next((t[2] for t in parts if t[2]), None)
        docs = sorted({d for t in parts for d in t[5]})
        merged.append((base[0], base[1], topic, any(t[3] for t in parts), None, docs))
    return merged


def more_candidates(events, fit, records, cfg, judge=None):
    """'더 볼 거리' 후보(9.6): 편성되지 않은 PASS 사건(점수 무관)과, 본문 재분류에서 한 분야 이상 1을 받았거나 WATCH_TRANSFER인 보류 자료.
    제외(EXCLUDE) 자료는 넣지 않는다. 보류 자료는 judge가 있으면 같은 사건끼리 한 항목으로 묶는다(같은 소식이 여러 줄로 나오지 않게).
    순서: 분야(T1→T4, 그다음 B 경로 전이 사례) 안에서 점수 높은 순. 점수가 없는 항목은 당사·경쟁사 소식 먼저,
    그다음 같은 소식을 실은 자료가 많은 묶음 먼저(여러 매체가 다룬 소식), 그다음 발행일 최신 순(2026-12-13, W51: 언론 13곳이 실은
    당사 피지컬 AI 실증이 논문 한 편짜리 항목들에 밀려 더 볼 거리에서 빠졌다).
    반환: (항목 목록, more_max를 넘어 빠진 건수). 항목: {ref, topic, doc_id, doc_ids, title, event_id, score}"""
    out = []
    for e in events:
        rec = records[e["rep_doc_id"]]
        if e["kind"] == "event" and e["status"] == "PASS" and e["slot"] == "out":
            transfer = "B 경로 전이 사례" in e.get("cap_reasons", [])
            out.append((e, rec, e["primary_topic"], transfer, e["score"]["total"] if e.get("score") else None, list(e["doc_ids"])))
        elif e["kind"] == "hold_doc" and e["slot"] == "hold":
            f = fit.get(e["rep_doc_id"], {})
            st2 = f.get("stage2") or f.get("stage1") or {}
            signal = "1" in (st2.get("fit") or {}).values() or f.get("route") == "WATCH_TRANSFER"
            if signal:
                one = next((t for t, v in (st2.get("fit") or {}).items() if v == "1"), None)
                out.append((e, rec, one, f.get("route") == "WATCH_TRANSFER", None, list(e["doc_ids"])))
    out = _group_held(judge, out, records, cfg.get("article_title_max", 50))

    def key(t):
        e, rec, topic, transfer, score, docs = t
        grp = TOPIC_ORDER.index("B") if transfer else (TOPIC_ORDER.index(topic) if topic in TOPIC_ORDER else len(TOPIC_ORDER))
        date = rec.get("published_date") or ""
        watched = 0 if company_tag(cfg, rec)[1] in ("own", "competitor") else 1
        # 점수가 있는 항목이 먼저(높은 순). 없으면 당사·경쟁사 → 자료 수 많은 묶음 → 발행일 최신 순
        return (grp, 0 if score is not None else 1, -(score or 0), watched if score is None else 0, -len(docs),
                "".join(chr(255 - ord(c)) for c in date), e["event_id"])
    out.sort(key=key)
    overflow = max(0, len(out) - cfg["more_max"])
    items = []
    for e, rec, topic, transfer, score, docs in out[:cfg["more_max"]]:
        sc = e.get("score")
        items.append({"ref": rec["doc_id"] if e["kind"] == "hold_doc" else e["event_id"], "topic": "B" if transfer else (topic or ""),
                      "doc_id": rec["doc_id"], "doc_ids": docs, "title": rec["title"], "event_id": e["event_id"],
                      "score": score,
                      # 사건 항목의 입력은 S4의 대표 주장과 근거 블록이다(대표 자료 첫 문단이 사건과 무관할 수 있다)
                      "claim": sc["claim"] if sc else None, "evidence_ids": [x["id"] for x in sc["evidence"]] if sc else []})
    return items, overflow


# 당사 별칭('삼성', 'Samsung')이 계열사 이름에도 들어 있어 당사로 잘못 잡히지 않게 뺀다(W51: '시높시스, 삼성SDI와 …').
_AFFILIATE = __import__("re").compile(r"삼성\s?(SDI|SDS|물산|바이오|중공업|디스플레이|전기|생명|화재|증권|카드|E&A|엔지니어링)"
                                      r"|Samsung\s(SDI|SDS|Biologics|Heavy|Display|Electro|C&T|Life|Fire|Securities|Card|E&A)", 2)


def company_tag(cfg, rec):
    """자료의 회사 표시(2026-12-13): ("당사"|경쟁사 이름|설비사 이름|"", "own"|"competitor"|"equipment"|""). 제목·발행처로 찾는다."""
    texts = (rec.get("title"), rec.get("publisher"))
    own = cfg.get("own_company")
    if own and any(t and find_company([own], _AFFILIATE.sub(" ", t)) for t in texts):
        return "당사", "own"
    for key, kind in (("competitors", "competitor"), ("equipment_makers", "equipment")):
        name = find_company(cfg.get(key) or [], *texts)
        if name:
            return name, kind
    return "", ""


def review2_candidates(events, fit, records, cfg, judge=None, placed_more=()):
    """검토 요청 ②의 'K 실을지 확인할 후보'(설계서 9.2, 2026-12-13). 사외 전체 진행처럼 검토 ①을 묻지 않아도 사람이 한 번은 보게 한다.
    - 게재 하한 바로 아래 사건: 점수가 brief_min_score - review2_near_margin 이상이고 실리지 않은 사건
    - 당사·경쟁사 소식인 보류 묶음, 같은 소식을 실은 자료가 review2_wide_docs건 이상인 보류 묶음
    더 볼 거리와 같은 후보·같은 묶음(저장된 응답)을 쓴다. 순서: 당사 → 경쟁사 → 설비사 → 그 밖, 같으면 점수·자료 수 순.
    항목: {event_id, doc_ids, title, score, who, kind, why, more}. more는 더 볼 거리에 실린 번호(F1…) 또는 빈 문자열."""
    lo = cfg.get("brief_min_score", 50) - cfg.get("review2_near_margin", 10)
    wide = cfg.get("review2_wide_docs", 5)
    items, _ = more_candidates(events, fit, records, {**cfg, "more_max": 10 ** 6}, judge)
    by_id = {e["event_id"]: e for e in events}
    placed = {r: n for n, r in enumerate(placed_more or (), 1)}
    out = []
    for it in items:
        ev, rec = by_id.get(it["event_id"]) or {}, records[it["doc_id"]]
        who, kind = company_tag(cfg, rec)
        if not who and ev.get("subject"):
            who, kind = company_tag(cfg, {"title": ev["subject"]})
        n = len(it["doc_ids"])
        why = []
        if it["score"] is not None and it["score"] >= lo:
            why.append(f"게재 하한 {cfg.get('brief_min_score', 50)}점 아래 {it['score']}점")
        if it["score"] is None and (kind in ("own", "competitor") or n >= wide):
            why.append(ev.get("note") or "보류")
        if not why:
            continue
        if n > 1:
            why.append(f"자료 {n}건")
        out.append({"event_id": it["event_id"], "doc_ids": list(it["doc_ids"]), "title": rec.get("title") or it["title"],
                    "score": it["score"], "who": who, "kind": kind, "why": " · ".join(why),
                    "more": f"F{placed[it['ref']]}" if it["ref"] in placed else ""})
    rank = {"own": 0, "competitor": 1, "equipment": 2}
    out.sort(key=lambda x: (rank.get(x["kind"], 3), -(x["score"] or 0), -len(x["doc_ids"]), x["event_id"]))
    return out[:cfg.get("review2_candidates_max", 8)]


def more_waiting(events, fit, records, cfg, judge=None, placed_refs=(), limit=12):
    """검토 요청 ②의 '더 볼 거리' 대기 후보(F3=X2로 교체, 2026-12-06). more_candidates와 같은 후보·같은 묶음에서
    이미 실린 항목을 뺀 나머지. 실리지 않은 채점 사건과 경쟁사 자료를 먼저, 그다음 원래 정렬 순으로 limit건까지.
    항목: more_candidates 항목 + company(경쟁사 목록 이름, 없으면 빈 문자열)."""
    from collector.competitors import find_company
    items, _ = more_candidates(events, fit, records, {**cfg, "more_max": 10 ** 6}, judge)
    placed = set(placed_refs)
    comps = cfg.get("competitors") or []
    rest = []
    for it in items:
        if it["ref"] in placed:
            continue
        rec = records[it["doc_id"]]
        it["company"] = find_company(comps, rec.get("title"), rec.get("publisher")) or ""
        rest.append(it)
    first = [it for it in rest if it["score"] is not None or it["company"]]
    others = [it for it in rest if it not in first]
    return (first + others)[:limit]
