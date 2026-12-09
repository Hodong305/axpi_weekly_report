"""S4 2단계 중요도(설계서 9.4). 모델은 지표별 구간만 고르고, 합계·상한·검증은 코드가 한다."""
import copy
import json

from .common import add_flag, evidence_errors
from .llm import AutoJudgeFailed
from .settings import TOPICS

# v4.7 개편: MTC 연관성(적용 영역 30 + 대상 15) 45 · 근거 30 · 구체성 15 · 이번 주 변화 10 = 100.
# 현장 성숙도(단계 구분)와 실행 가능성은 폐지했다. 대상(mtc_target)은 모델이 아니라 코드가 분야·경쟁사 목록으로 매긴다.
METRICS = ["mtc_area", "mtc_target", "evidence_level", "specificity", "weekly_change"]
MODEL_METRICS = ["mtc_area", "evidence_level", "specificity", "weekly_change"]
METRIC_LABEL = {"mtc_area": "MTC 연관성·적용 영역", "mtc_target": "MTC 연관성·대상", "evidence_level": "근거 수준",
                "specificity": "구체성", "weekly_change": "이번 주 변화"}
TIERS = {"mtc_area": [30, 20, 10], "mtc_target": [15, 10, 5], "evidence_level": [30, 22, 15, 8],
         "specificity": [15, 10, 5], "weekly_change": [10, 5, 0]}
UNKNOWN = "미확인"
CLAIM_TYPES = ["실측", "규모", "목표", "계획", "기관 결정"]
SCORE_FIELDS = ["event_id", "status", "primary_topic", "claim", "evidence_ids", "maturity", "score_tiers",
                "placement_cap", "fact", "mtc_impact", "action_watch", "unresolved"]

# 이전 방식과 비교한 변화(독자 가치 L3, 2026-12-09). 원문에 없으면 '미확인'. 이전 응답과 맞추려고 선택 키로 둔다.
CHANGE_KEYS = ("before", "role_change", "metric_change")
CHANGE_SCHEMA = {"type": "object", "additionalProperties": False, "required": list(CHANGE_KEYS),
                 "properties": {k: {"type": "string"} for k in CHANGE_KEYS}}


def clean_change(change):
    """S4의 change를 정리한다. 빈 칸·없는 칸은 '미확인'. 모두 미확인이면 None."""
    out = {k: ((change or {}).get(k) or "").strip() or UNKNOWN for k in CHANGE_KEYS}
    return out if any(v != UNKNOWN for v in out.values()) else None


SCORE_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": SCORE_FIELDS,
    "properties": {
        "event_id": {"type": "string"},
        "status": {"enum": ["PASS", "HOLD", "EXCLUDE"]},
        "primary_topic": {"enum": TOPICS},
        "claim": {"type": "string"},
        "evidence_ids": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["id", "type"],
            "properties": {"id": {"type": "string"}, "type": {"enum": CLAIM_TYPES}}}},
        "maturity": {"type": "string"},
        "change": CHANGE_SCHEMA,
        "score_tiers": {"type": "object", "additionalProperties": False, "required": MODEL_METRICS,
                        "properties": {m: {"type": "object", "additionalProperties": False, "required": ["tier", "reason"],
                                           "properties": {"tier": {"enum": TIERS[m] + [UNKNOWN]},
                                                          "reason": {"type": "string"}}} for m in MODEL_METRICS}},
        "placement_cap": {"enum": ["core", "brief"]},
        "fact": {"type": "array", "items": {"type": "string"}},
        "mtc_impact": {"type": "string"},
        "action_watch": {"type": "string"},
        "unresolved": {"type": "array", "items": {"type": "string"}},
    },
}


def tier_errors(tiers):
    """구간 허용값 검사. 허용값이 아니면 오류 목록을 반환한다."""
    errs = []
    for m in MODEL_METRICS:
        t = tiers[m]["tier"]
        if isinstance(t, bool) or (t != UNKNOWN and t not in TIERS[m]):
            errs.append(f"{METRIC_LABEL[m]} 구간 {t!r}은(는) 허용값 {TIERS[m]} 밖")
    return errs


def compute_total(tiers):
    """합계. 미확인이 하나라도 있으면 None(총점 보류)."""
    vals = [tiers[m]["tier"] for m in METRICS]
    if any(v == UNKNOWN for v in vals):
        return None
    return sum(vals)


def detect_competitor(ev, records, cfg):
    """경쟁사 사건이면 회사 이름, 아니면 ""(9.5). 주체를 먼저 보고, 없으면 대표 자료 발행처, 그것도 없으면 제목을 본다."""
    from collector.competitors import find_company
    companies = (cfg or {}).get("competitors") or []
    if not companies:
        return ""
    rec = (records or {}).get(ev.get("rep_doc_id")) or {}
    texts = [ev.get("subject")]
    if not (ev.get("subject") or "").strip():
        texts += [rec.get("publisher"), rec.get("title")]
    else:
        texts.append(rec.get("publisher"))
    return find_company(companies, *texts) or ""


def target_tier(topic, competitor):
    """MTC 연관성·대상(코드가 매긴다): 칩메이커 팹(경쟁사 사건 또는 칩메이커 분야) 15, 칩메이커에 공급하는 장비·솔루션 10, 그 밖 5."""
    if competitor or topic == "T1_CHIPMAKER":
        return 15
    if topic in ("T2_EQUIPMENT", "T3_SOLUTION"):
        return 10
    return 5


def mtc_score(tiers):
    """MTC 연관성 합계(적용 영역 + 대상). 미확인이면 None."""
    a, t = tiers.get("mtc_area"), tiers.get("mtc_target")
    return a + t if isinstance(a, int) and isinstance(t, int) else None


def compute_cap(event, recs, tiers, model_cap, topic, mtc_min=30):
    """게재 상한(9.4): 산업 배경, MTC 연관성 미달, 공급사 구상, B 경로 전이 사례는 단신이 상한이다.
    v4.7 개편: 단일 언론·원발표 없는 언론 근거는 상한을 두지 않는다(근거 수준 점수에만 반영).
    모델이 낮춘 상한(brief)은 존중하되 코드가 높이지는 않는다. 반환: (cap, 사유 목록)."""
    reasons = []
    if model_cap == "brief":
        reasons.append("모델 판단")
    if tiers["mtc_area"]["tier"] == 10:
        reasons.append("산업 배경")
    else:
        m = mtc_score({k: v["tier"] for k, v in tiers.items()})
        if m is not None and m < mtc_min:
            reasons.append(f"MTC 연관성 미달({m}<{mtc_min})")
    if topic == "T3_SOLUTION" and tiers["specificity"]["tier"] == 5:
        reasons.append("공급사 구상")
    if recs and all(r["track"] == "B" for r in recs):
        reasons.append("B 경로 전이 사례")
    return ("brief" if reasons else "core"), reasons


def _validator(event, records):
    docs = set(event["doc_ids"])

    def validate(obj):
        errs = []
        if obj["event_id"] != event["event_id"]:
            errs.append(f"event_id가 입력과 다름: {obj['event_id']}")
        errs += evidence_errors([e["id"] for e in obj["evidence_ids"]], records, docs)
        if obj["status"] == "PASS":
            errs += tier_errors(obj["score_tiers"])
            if not obj["evidence_ids"]:
                errs.append("PASS인데 근거 ID가 없음")
            if not obj["claim"].strip():
                errs.append("PASS인데 대표 주장이 비어 있음")
        return errs
    return validate


def autofix(event, records):
    """형식 자동 정정(9.4, 설정 auto_fix_format): event_id를 입력 값으로, 숫자 문자열 구간을 숫자로, 이 사건 자료에 없는
    근거 ID를 지운다. 구간 선택·주장·사실은 고치지 않는다. PASS인데 근거가 모두 지워지면 검증에서 걸려 다시 요청한다."""
    docs = set(event["doc_ids"])

    def fix(obj):
        notes = []
        if not isinstance(obj, dict):
            return obj, notes
        if "event_id" in obj and obj["event_id"] != event["event_id"]:
            obj["event_id"] = event["event_id"]
            notes.append("event_id를 입력 값으로")
        tiers = obj.get("score_tiers")
        if isinstance(tiers, dict):
            for m, v in tiers.items():
                if isinstance(v, dict) and isinstance(v.get("tier"), str) and v["tier"].strip().isdigit():
                    v["tier"] = int(v["tier"].strip())
                    notes.append(f"{m} 구간을 숫자로")
        ev = obj.get("evidence_ids")
        if isinstance(ev, list):
            keep = [e for e in ev if isinstance(e, dict) and not evidence_errors([e.get("id")], records, docs)]
            if len(keep) != len(ev):
                notes.append(f"없는 근거 ID {len(ev) - len(keep)}개 지움")
                obj["evidence_ids"] = keep
        return obj, notes
    return fix


def _user(judge, event, fit, records, doc_order=None, lead=None):
    led = event["ledger"]
    parts = ["[사건]\n" + json.dumps({"event_id": event["event_id"], "subject": event["subject"],
                                      "site_task": event["site_task"]}, ensure_ascii=False)]
    parts.append("[1단계 결과]\n" + json.dumps({d: (fit[d].get("stage2") or fit[d].get("stage1")) for d in event["doc_ids"]},
                                              ensure_ascii=False))
    parts.append("[사건 대장 대조 결과]\n" + json.dumps({"verdict": led["verdict"], "matched_event_key": led["key"],
                                                    "changes": led["changes"]}, ensure_ascii=False))
    if led["verdict"] == "SAME_WITH_CHANGE":
        parts.append("[해당 대장 항목]\n" + json.dumps(led.get("entry"), ensure_ascii=False))
    parts += [judge.source(records[d]) for d in (doc_order or event["doc_ids"])]
    return "\n".join(([lead] if lead else []) + parts)


def apply_result(event, res, records, fit, cfg=None):
    """검증된 모델 응답을 사건에 반영한다. 대상 점수·합계·상한은 여기서 계산한다."""
    cfg = cfg or {}
    event["competitor"] = detect_competitor(event, records, cfg)
    tiers = dict(res["score_tiers"])
    tiers["mtc_target"] = {"tier": target_tier(res["primary_topic"], event["competitor"]),
                           "reason": "코드: " + (f"경쟁사({event['competitor']})" if event["competitor"] else res["primary_topic"])}
    status = res["status"]
    total = None
    if status == "PASS":
        total = compute_total(tiers)
        if total is None:
            status = "HOLD"
            event["note"] = "총점 보류(미확인 항목)"
            add_flag(event, "근거 미확인")
    recs = [records[d] for d in event["doc_ids"]]
    cap, reasons = compute_cap(event, recs, tiers, res["placement_cap"], res["primary_topic"], cfg.get("core_mtc_min", 30))
    event["primary_topic"] = res["primary_topic"]
    event["status"] = status
    event["cap"], event["cap_reasons"] = cap, reasons
    event["score"] = {"total": total if status == "PASS" else None,
                      "tiers": {m: tiers[m]["tier"] for m in METRICS},
                      "tier_reasons": {m: tiers[m]["reason"] for m in METRICS},
                      "claim": res["claim"], "evidence": res["evidence_ids"], "maturity": res["maturity"],
                      "change": clean_change(res.get("change")),
                      "fact": res["fact"], "mtc_impact": res["mtc_impact"], "action_watch": res["action_watch"],
                      "unresolved": res["unresolved"]}
    if status == "HOLD" and not event["note"]:
        event["note"] = "근거 미확인·출처 충돌" if res["unresolved"] else "보류"
    if status == "EXCLUDE":
        event["note"] = "2단계 제외"


def score_events(judge, events, records, fit, cfg=None):
    if judge.batching:
        judge.prefetch([("s4_score", _user(judge, ev, fit, records), SCORE_SCHEMA)
                        for ev in events if ev["kind"] == "event" and ev["status"] == "PENDING"])
    """PASS 후보 사건마다 2단계를 호출한다. 두 번 실패하면 '자동 판정 실패'로 대기 목록에 올린다."""
    for ev in events:
        if ev["kind"] != "event" or ev["status"] != "PENDING":
            continue
        try:
            res = judge.ask("s4_score", _user(judge, ev, fit, records), SCORE_SCHEMA, _validator(ev, records),
                            autofix(ev, records) if (cfg or {}).get("auto_fix_format") else None)
            if judge.last_fixes:
                add_flag(ev, "형식 자동 정정")
        except AutoJudgeFailed as e:
            ev.update(status="HOLD", note="자동 판정 실패")
            add_flag(ev, "자동 판정 실패")
            ev["score"] = None
            continue
        apply_result(ev, res, records, fit, cfg)
    return events


# 확인 채점(9.5, 2026-12-01): 편성된 사건을 한 번 더 채점해 핵심·단신 경계를 넘는 흔들림을 찾는다 ----------------

def rescore_user(judge, event, fit, records):
    """확인 채점 입력: 맨 앞에 확인 채점 문구를 붙이고 자료를 거꾸로 놓는다. 입력이 1차와 달라 응답 저장 키도 다르다."""
    return _user(judge, event, fit, records, list(reversed(event["doc_ids"])), judge.phrase("x_rescore"))


def near_boundary_out(events, cfg):
    """경계 아래 미게재 사건: PASS·채점됨·지면 out이면서 점수가 게재 하한 - rescore_out_margin 이상인 사건."""
    margin = cfg.get("rescore_out_margin", 10)
    if margin is None or margin < 0 or "brief_min_score" not in cfg:
        return []
    floor = cfg["brief_min_score"] - margin
    return [e for e in events if e["slot"] == "out" and e["kind"] == "event" and e["status"] == "PASS"
            and e.get("score") and e["score"].get("total") is not None and (e["score"]["total"] >= floor or
                (cfg.get("independent_rescore") and e.get("competitor")))]


def arbitrate(judge, event, alt, records, fit, cfg):
    """동일 루브릭의 독립 평가 세 건에서 중앙값에 해당하는 평가 전체를 채택한다."""
    if alt is None:
        return None, None
    user = "독립 검증 평가입니다. 원문 근거만 사용하세요.\n" + _user(judge, event, fit, records)
    try:
        result = judge.ask("s4_score", user, SCORE_SCHEMA, _validator(event, records))
    except AutoJudgeFailed:
        return None, None
    third = copy.deepcopy(event)
    third["note"] = ""
    apply_result(third, result, records, fit, cfg)
    choices = [event, alt, third]
    if any(not isinstance((e.get("score") or {}).get("total"), (int, float)) for e in choices):
        return None, None
    return sorted(choices, key=lambda e: e["score"]["total"])[1], third["score"]["total"]


def rescore_events(judge, events, records, fit, cfg=None):
    """편성(핵심·단신)된 사건을 다시 채점한다. 반환: {event_id: 다시 채점한 사건 사본 | None(자동 판정 실패)}.
    원래 사건은 바꾸지 않는다. 사본은 1차와 같은 규칙(apply_result)으로 합계·상한을 계산한다."""
    targets = [e for e in events if e["slot"] in ("core", "brief") and e["kind"] == "event" and e.get("score")]
    # 경계 아래 미게재 사건(P1, 2026-12-05): 게재 하한 바로 아래이거나 편성 한도로 빠진 PASS 사건도 다시 채점한다.
    # 한 번의 채점 흔들림으로 중요한 소식이 빠지는 것을 막는다(다시 채점하면 게재되는 사건만 편집자에게 보인다)
    targets += near_boundary_out(events, cfg or {})
    if judge.batching:
        judge.prefetch([("s4_score", rescore_user(judge, ev, fit, records), SCORE_SCHEMA) for ev in targets])
    out = {}
    for ev in targets:
        try:
            res = judge.ask("s4_score", rescore_user(judge, ev, fit, records), SCORE_SCHEMA, _validator(ev, records),
                            autofix(ev, records) if (cfg or {}).get("auto_fix_format") else None)
        except AutoJudgeFailed:
            out[ev["event_id"]] = None
            continue
        alt = copy.deepcopy(ev)
        alt["note"] = ""
        apply_result(alt, res, records, fit, cfg)
        out[ev["event_id"]] = alt
    return out
