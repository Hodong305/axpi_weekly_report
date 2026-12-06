"""S2 1단계 적합도(설계서 9.3). 다음 처리는 코드가 정한다."""
from .llm import AutoJudgeFailed
from .settings import TOPICS

FIT_VALUES = ["2", "1", "0", "U"]
EXCLUSION_CODES = ["DESIGN_ONLY", "MARKET_ONLY", "ROBOT_OUTSIDE_FAB", "NO_WEEKLY_CHANGE", "NO_AI_OPS"]
STAGE2_ONLY_CODES = {"NO_AI_OPS"}     # 본문 전체 재분류(2단계)에서만 붙일 수 있다. 1단계(제목·첫 문단)나 키워드로는 붙이지 않는다
ROUTES = ["REVIEW", "EXCLUDE_CANDIDATE", "WATCH_TRANSFER"]

FIT_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["doc_id", "fit", "reasons", "evidence_ids", "route", "exclusion_code"],
    "properties": {
        "doc_id": {"type": "string"},
        "fit": {"type": "object", "additionalProperties": False, "required": TOPICS,
                "properties": {t: {"enum": FIT_VALUES} for t in TOPICS}},
        "reasons": {"type": "object", "additionalProperties": False, "required": TOPICS,
                    "properties": {t: {"type": "string"} for t in TOPICS}},
        "evidence_ids": {"type": "array", "items": {"type": "string"}},
        "route": {"enum": ROUTES},
        "exclusion_code": {"enum": [None] + EXCLUSION_CODES},
    },
}


def decide_stage1(res):
    """1단계 결과의 다음 처리(9.3 표). ADVANCE | RECLASSIFY(본문 전체로 재분류).
    모두 0이어도 제외 사유가 불명확하면 U로 되돌려 RECLASSIFY한다. 제외 후보도 본문으로 한 번 더 확인한다."""
    if "2" in res["fit"].values():
        return "ADVANCE"
    return "RECLASSIFY"


HOLD_UNDECIDED, HOLD_PARTIAL, HOLD_TRANSFER = "분야 판정 불가", "부분 관련", "전이 사례"
QUIET_HOLD_NOTES = {HOLD_UNDECIDED, HOLD_PARTIAL, HOLD_TRANSFER}


def hold_note(res):
    """본문 재분류 보류의 종류(2026-12-07 재설계, 설계서 9.3·9.12).
    - 분야 판정 불가: U가 있거나(본문으로 판단할 수 없음) 모두 0인데 제외 사유가 불명확 → 보강 수집(S2X) 대상
    - 부분 관련: 본문 전체를 읽고 한 분야 이상 1(관련은 있으나 팹 운영 변화가 약함) → 더 볼 거리 후보(경쟁사·당사·지정 행사는 채점으로)
    - 전이 사례: 반도체 밖 전이 가능 기술(WATCH_TRANSFER) → 더 볼 거리 B 경로 후보
    부분 관련·전이 사례는 본문으로 이미 판정이 끝났으므로 보강 수집하지 않는다(W50: 보강 대상 136건 중 판정 불가는 1건)."""
    vals = set((res.get("fit") or {}).values())
    if "U" in vals:
        return HOLD_UNDECIDED
    if "1" in vals:
        return HOLD_PARTIAL
    if res.get("route") == "WATCH_TRANSFER":
        return HOLD_TRANSFER
    return HOLD_UNDECIDED


def decide_stage2(res):
    """본문 전체 재분류 결과: ADVANCE | EXCLUDE | HOLD(판단 보류)."""
    vals = list(res["fit"].values())
    if "2" in vals:
        return "ADVANCE"
    if all(v == "0" for v in vals) and res.get("exclusion_code") and all(res["reasons"][t].strip() for t in TOPICS):
        return "EXCLUDE"
    return "HOLD"


def _normalize(obj):
    f = obj.get("fit")
    if isinstance(f, dict):
        obj["fit"] = {k: (str(v) if isinstance(v, int) and not isinstance(v, bool) else v) for k, v in f.items()}
    return obj


def _validator(rec, allowed_blocks, records, stage2=False):
    ids = {f"{rec['doc_id']}/{b}" for b in allowed_blocks}

    def validate(obj):
        _normalize(obj)
        errs = []
        if not stage2 and obj.get("exclusion_code") in STAGE2_ONLY_CODES:
            errs.append(f"{obj['exclusion_code']}는 본문 전체 재분류에서만 쓸 수 있음")
        if obj.get("doc_id") != rec["doc_id"]:
            errs.append(f"doc_id가 입력과 다름: {obj.get('doc_id')}")
        bad = [e for e in obj.get("evidence_ids", []) if e not in ids]
        errs += [f"제공되지 않은 근거 ID: {e}" for e in bad]
        if obj.get("fit") and all(v == "U" for v in obj["fit"].values()) and obj.get("evidence_ids"):
            errs.append("U의 근거 ID는 비워 두어야 함")
        return errs
    return validate


def autofix(rec, allowed_blocks, stage2=False):
    """형식 자동 정정(9.3, 설정 auto_fix_format). 판정 내용(fit 값·사유)은 건드리지 않고 형식만 고친다."""
    ids = {f"{rec['doc_id']}/{b}" for b in allowed_blocks}

    def fix(obj):
        notes = []
        if not isinstance(obj, dict):
            return obj, notes
        if "doc_id" in obj and obj.get("doc_id") != rec["doc_id"]:
            obj["doc_id"] = rec["doc_id"]
            notes.append("doc_id를 입력 값으로")
        _normalize(obj)
        ev = obj.get("evidence_ids")
        if isinstance(ev, list):
            keep = [e for e in ev if e in ids]
            if len(keep) != len(ev):
                notes.append(f"제공되지 않은 근거 ID {len(ev) - len(keep)}개 지움")
                obj["evidence_ids"] = keep
            f = obj.get("fit")
            if isinstance(f, dict) and f and all(v == "U" for v in f.values()) and obj["evidence_ids"]:
                obj["evidence_ids"] = []
                notes.append("모두 U라 근거 ID 비움")
        code = obj.get("exclusion_code", None)
        if "exclusion_code" in obj and code is not None and (code not in EXCLUSION_CODES or (not stage2 and code in STAGE2_ONLY_CODES)):
            obj["exclusion_code"] = None
            notes.append(f"쓸 수 없는 제외 코드 {code!r} 비움")
        return obj, notes
    return fix


def stage1_request(judge, rec):
    return ("s2_fit", judge.source(rec, set(rec["body"]["lead_ids"])), FIT_SCHEMA)


def classify_doc(judge, rec, records, auto_fix=False):
    """한 문서를 판정해 결과를 {stage1, stage2, decision, flags, ...}로 반환한다. auto_fix: 형식 자동 정정."""
    out = {"doc_id": rec["doc_id"], "stage1": None, "stage2": None, "decision": None, "flags": [],
           "exclusion_code": None, "route": None}
    lead = rec["body"]["lead_ids"]
    user = judge.source(rec, set(lead))
    try:
        s1 = judge.ask("s2_fit", user, FIT_SCHEMA, _validator(rec, lead, records), autofix(rec, lead) if auto_fix else None)
        if judge.last_fixes:
            out["flags"].append("형식 자동 정정")
    except AutoJudgeFailed:
        out.update(decision="HOLD", flags=["자동 판정 실패"], note="자동 판정 실패")
        return out
    _normalize(s1)
    out["stage1"] = s1
    out["route"] = s1["route"]
    if decide_stage1(s1) == "ADVANCE":
        out["decision"] = "ADVANCE"
        return out
    all_ids = [b["id"] for b in rec["body"]["blocks"]]
    try:
        s2 = judge.ask("s2_reclassify", judge.source(rec), FIT_SCHEMA, _validator(rec, all_ids, records, stage2=True),
                       autofix(rec, all_ids, stage2=True) if auto_fix else None)
        if judge.last_fixes and "형식 자동 정정" not in out["flags"]:
            out["flags"].append("형식 자동 정정")
    except AutoJudgeFailed:
        out.update(decision="HOLD", flags=["자동 판정 실패"], note="자동 판정 실패")
        return out
    _normalize(s2)
    out["stage2"] = s2
    out["route"] = s2["route"]
    out["decision"] = decide_stage2(s2)
    if out["decision"] == "EXCLUDE":
        out["exclusion_code"] = s2["exclusion_code"]
        out["note"] = s2["exclusion_code"]
    elif out["decision"] == "HOLD":
        out["note"] = hold_note(s2)
    return out


def run_fit(judge, records, auto_fix=False):
    if judge.batching:      # 파일 모드: 1단계 요청을 모두 내보내고, 답이 오면 재분류 요청도 한꺼번에 내보낸다
        recs = [records[d] for d in sorted(records)]
        judge.prefetch([stage1_request(judge, r) for r in recs])
        need = []
        for r in recs:
            try:
                s1 = judge.ask("s2_fit", stage1_request(judge, r)[1], FIT_SCHEMA, _validator(r, r["body"]["lead_ids"], records),
                               autofix(r, r["body"]["lead_ids"]) if auto_fix else None)
            except AutoJudgeFailed:
                continue
            if decide_stage1(_normalize(s1)) != "ADVANCE":
                need.append(("s2_reclassify", judge.source(r), FIT_SCHEMA))
        judge.prefetch(need)
    return {doc_id: classify_doc(judge, rec, records, auto_fix) for doc_id, rec in sorted(records.items())}
