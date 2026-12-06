"""경쟁사 레이더 초안(설계서 9.8, 2026-12-03 확정): 모델(사내 모델 또는 file 백엔드의 에이전트)이 칩메이커 기사마다
팹 영역(area)과 진행 단계(stage)를 정하고, 코드가 검사한 뒤 review/{주차}-radar.yaml 틀에 미리 채운다.
편집자는 완성된 소식지를 검토하다가 특이사항이 있을 때만 그 파일을 고친다."""
import json

from .common import evidence_errors
from .llm import AutoJudgeFailed
from . import render

RADAR_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["event_id", "area", "stage", "company", "reason", "evidence_ids"],
    "properties": {
        "event_id": {"type": "string"},
        "area": {"type": "string"},
        "stage": {"enum": list(render.STAGES)},
        "company": {"type": "string"},
        "reason": {"type": "string"},
        "evidence_ids": {"type": "array", "items": {"type": "string"}},
    },
}
AREA_TEXT_MAX = 12          # 기본 영역에 없는 새 영역 이름(글)의 최대 길이


def _user(judge, art, ev, records):
    pts = art.get("points") or {}
    lines = ["[기사]", f"event_id: {art['event_id']}", f"제목: {art['title']}"]
    if art.get("deck"):
        lines.append(f"한 줄 핵심: {art['deck']}")
    lines += [f"요점 {k}: {v}" for k, v in pts.items() if v]
    lines.append(f"본문: {art.get('body') or ''}")
    sc = ev.get("score") or {}
    lines += ["[채점 결과]", f"성숙도: {sc.get('maturity') or '-'}", f"대표 주장: {sc.get('claim') or '-'}",
              f"경쟁사: {ev.get('competitor') or '-'} · 주체: {ev.get('subject') or '-'}"]
    parts = ["\n".join(lines)] + [judge.source(records[d]) for d in ev.get("doc_ids") or [] if d in records]
    return "\n".join(parts)


def _validator(art, ev, records):
    docs = set(ev.get("doc_ids") or [])

    def validate(obj):
        errs = []
        if obj["event_id"] != art["event_id"]:
            errs.append(f"event_id가 입력과 다름: {obj['event_id']}")
        area = obj["area"].strip()
        if not area:
            errs.append("area가 비어 있음")
        elif area not in render.AREA_NAME and (area.isascii() or len(area) > AREA_TEXT_MAX):
            errs.append(f"area '{area}'는 기본 코드({', '.join(render.AREA_NAME)})도, 짧은 한국어 영역 이름도 아님")
        if not obj["evidence_ids"]:
            errs.append("단계를 뒷받침하는 근거 ID가 없음")
        errs += evidence_errors(obj["evidence_ids"], records, docs)
        return errs
    return validate


def targets(draft, events):
    """초안을 쓸 기사: 게재(핵심·단신)된 경쟁 칩메이커 기사. 반환: [(기사, 사건)]"""
    by_id = {e["event_id"]: e for e in events}
    out = []
    for a in draft["articles"]:
        ev = by_id.get(a["event_id"], {})
        if a["slot"] in ("core", "brief") and (bool(ev.get("competitor")) or ev.get("primary_topic") == "T1_CHIPMAKER"):
            out.append((a, ev))
    return out


def draft_radar(judge, draft, events, records):
    """칩메이커 기사마다 레이더 초안을 받는다. 반환: {event_id: {area, stage, company, reason, evidence_ids} | None(자동 판정 실패)}"""
    items = targets(draft, events)
    if judge.batching:
        judge.prefetch([("s6_radar", _user(judge, a, ev, records), RADAR_SCHEMA) for a, ev in items])
    out = {}
    for a, ev in items:
        try:
            res = judge.ask("s6_radar", _user(judge, a, ev, records), RADAR_SCHEMA, _validator(a, ev, records))
        except AutoJudgeFailed:
            out[a["event_id"]] = None
            continue
        out[a["event_id"]] = {"area": res["area"].strip(), "stage": res["stage"], "company": res["company"].strip(),
                              "reason": " ".join(res["reason"].split())[:120], "evidence_ids": list(res["evidence_ids"])}
    return out


# 누적 레이더 대장(ledger/radar.jsonl, 9.8 2026-12-06) -----------------------------------------------------------
# 한 줄에 칸 하나: {issue_week, event_key, row, company, own, area, stage, num}. 같은 호를 다시 저장하면 그 호 줄을 통째로 바꾼다(멱등).

def load_history(path):
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def save_history(path, week, entries):
    """이번 호(week) 칸을 대장에 반영한다. 다른 호 줄은 그대로 두고, 이번 호 줄은 새 값으로 바꾼다."""
    rows = [e for e in load_history(path) if e.get("issue_week") != week] + list(entries)
    rows.sort(key=lambda e: (e["issue_week"], e.get("num") or ""))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in rows), encoding="utf-8")
