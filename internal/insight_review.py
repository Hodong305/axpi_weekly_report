"""MTC AX Insight 편집 검토(설계서 9.6 작성 기준 3, 2026-12-11).

S7 자동 검사가 끝난 원고에서, 편집장 역할의 모델이 이번 호 핵심 기사의 Insight를 한 번에 보고
기사마다 유지(keep)·다시 쓰기(rewrite)·빼기(drop)·새로 쓰기(add, 지금 Insight가 없는 기사)를 정한다.
쓰는 모델의 자기 점검은 남기는 쪽으로 기울기 쉬워, 다른 시선으로 호 전체를 한 번 더 본다. 문구 목록이 아니라 내용으로 판단한다.

코드는 판정을 그대로 믿지 않는다. 다시 쓰거나 새로 쓴 문장은 S7과 같은 기준(글자 수, URL, 원고 숫자가 근거에 있는지,
근거에 없는 기업명, 원문 연속 일치, 가상·견본 표현)으로 확인하고, 어기면 원래 상태를 둔다.
결과는 기사의 insight_review(verdict, reason)로 원고에 남고 발송 확인 [편집 알림]에 나온다(소식지에는 싣지 않는다).
"""
import json

from . import checks
from .llm import AutoJudgeFailed

VERDICTS = ["keep", "rewrite", "drop", "add"]
REVIEW_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["items"],
    "properties": {"items": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["ref", "verdict", "reason"],
        "properties": {"ref": {"type": "string"}, "verdict": {"enum": VERDICTS},
                       "watch": {"anyOf": [{"type": "null"}, {"type": "string"}]},
                       "reason": {"type": "string", "minLength": 1}}}}}}


def _refs(d):
    """검토 대상: 핵심 기사 {ref: articles 인덱스}."""
    return {f"a{i + 1}": i for i, a in enumerate(d.get("articles") or []) if a["slot"] == "core"}


def build_user(judge, d, events_by_id, records, cfg):
    refs = _refs(d)
    parts = ["[작성 지침]\n" + json.dumps({"Insight_글자수_한도": cfg["watch_chars"], "검토_대상": list(refs)}, ensure_ascii=False)]
    for ref, i in refs.items():
        a = d["articles"][i]
        ev = events_by_id[a["event_id"]]
        sc = ev.get("score") or {}
        item = {"ref": ref, "title": a["title"], "deck": a.get("deck"), "points": a.get("points"),
                "watch": a.get("watch") or None, "watch_skip_reason": a.get("watch_skip_reason"),
                "change": sc.get("change") or "미확인", "maturity": sc.get("maturity")}
        parts.append(f"[기사 {ref}]\n" + json.dumps(item, ensure_ascii=False))
        parts += [judge.source(records[x]) for x in ev["doc_ids"] if x in records]
    return "\n".join(parts)


def check_text(text, a, ev, records, cfg):
    """다시 쓰거나 새로 쓴 Insight를 받아도 되는지. 반환: 거절 사유 또는 None."""
    t = (text or "").strip()
    if not t:
        return "빈 문장"
    if len(t) > cfg["watch_chars"]:
        return f"글자 수 한도 초과({len(t)}>{cfg['watch_chars']})"
    if checks.strip_urls(t)[1]:
        return "URL·도메인이 들어 있음"
    pairs = [(e, checks.evidence_text(e, records)) for e in a.get("evidence_ids") or []]
    if checks.number_warnings(t, pairs, ["watch"], "Insight"):
        return "근거에 없는 숫자"
    src = checks._source_text(ev, records)
    if checks.company_warnings(t, src, "Insight", checks.alias_groups(cfg)):
        return "근거에 없는 기업명"
    if checks.verbatim_hit(t, src, cfg["verbatim_max_run"]):
        return "원문 연속 일치"
    if any(p.search(t) for p, _ in checks.PLACEHOLDER_PATTERNS):
        return "가상·견본 표현"
    return None


def review_insights(judge, d, events, records, cfg):
    """원고 dict를 그 자리에서 고친다. 반환: {asked, changed, dropped, rejected:[(ref, 사유)], failed}."""
    refs = _refs(d)
    stats = {"asked": len(refs), "changed": 0, "dropped": 0, "rejected": [], "failed": False}
    if not refs or not cfg.get("insight_review", True):
        return stats
    by_id = {e["event_id"]: e for e in events}

    def validate(obj):
        got = [it["ref"] for it in obj["items"]]
        errs = []
        if sorted(got) != sorted(refs):
            errs.append(f"검토 대상 {sorted(refs)}을 한 번씩 모두 판정하라(받은 것: {got})")
        for it in obj["items"]:
            if it["verdict"] in ("rewrite", "add") and not (it.get("watch") or "").strip():
                errs.append(f"{it['ref']}: {it['verdict']}이면 watch에 새 문장을 적어라")
            if it["ref"] in refs and it["verdict"] == "add" and (d["articles"][refs[it["ref"]]].get("watch") or "").strip():
                errs.append(f"{it['ref']}: Insight가 이미 있으니 add가 아니라 keep·rewrite·drop 중에서 골라라")
        return errs
    try:
        r = judge.ask("s6_insight_review", build_user(judge, d, by_id, records, cfg), REVIEW_SCHEMA, validate)
    except AutoJudgeFailed:
        stats["failed"] = True
        return stats
    for it in r["items"]:
        a = d["articles"][refs[it["ref"]]]
        v, reason = it["verdict"], it["reason"].strip()
        if v == "keep":
            continue
        if v == "drop":
            if (a.get("watch") or "").strip():
                a["watch"] = ""
                a["watch_skip_reason"] = f"편집 검토: {reason}"
                a["insight_review"] = {"verdict": "drop", "reason": reason}
                stats["dropped"] += 1
            continue
        new = it["watch"].strip()
        why = check_text(new, a, by_id[a["event_id"]], records, cfg)
        if why:
            stats["rejected"].append((it["ref"], why))
            continue
        a["watch"] = new
        a.pop("watch_skip_reason", None)
        a["insight_review"] = {"verdict": v, "reason": reason}
        stats["changed"] += 1
    return stats
