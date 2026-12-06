"""원고 글투 다듬기(humanizer 단계, 설계서 9.6 작성 기준 11번, 2026-12-06).

S6이 기사·더 볼 거리·머리부를 다 쓴 뒤, 모델이 원고 전체를 한 번에 읽고 AI 글투(무게만 싣는 대비, 맺음말,
같은 틀 반복, 부풀린 말 등)를 걷어 낸다. 사실·수치·이름은 바꾸지 않는다. 코드는 칸마다 다음을 검사하고,
어긴 칸은 원래 문장을 그대로 둔다: 숫자(같은 수·같은 횟수), 영문 표기(회사·제품 이름), 괄호 꼬리표, 줄표, 글자 수 한도.
"""
import json
import re
from collections import Counter

from .llm import AutoJudgeFailed

HUMANIZE_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["fields"],
                   "properties": {"fields": {"type": "object", "additionalProperties": {"type": "string"}}}}

_NUM = re.compile(r"\d+(?:[.,]\d+)*")
_LATIN = re.compile(r"[A-Za-z][A-Za-z0-9.+/\-]*")
_TAIL = re.compile(r"\s*\((?:보도|논문|공급사 주장|회사 발표)\)\s*$")


def collect(d):
    """다듬을 칸: {키: (부모 dict, 필드, 글자 수 한도 키)}. 제목·출처·수치 값·근거 ID는 넣지 않는다."""
    out = {}
    if d.get("summary"):
        out["summary"] = (d, "summary", "summary_chars")
    if d.get("punch"):
        for k in ("text", "twist"):
            if d["punch"].get(k):
                out[f"punch.{k}"] = (d["punch"], k, "punch_chars")
    for i, a in enumerate(d.get("articles") or []):
        n = f"a{i + 1}"
        for k, lim in (("deck", "deck_chars"), ("body", "core_chars" if a["slot"] == "core" else "brief_chars"), ("watch", "watch_chars")):
            if a.get(k):
                out[f"{n}.{k}"] = (a, k, lim)
        for k, v in (a.get("points") or {}).items():
            if v:
                out[f"{n}.points.{k}"] = (a["points"], k, "point_chars")
        for j, f in enumerate(a.get("key_figures") or []):
            if f.get("why"):
                out[f"{n}.kf{j + 1}.why"] = (f, "why", "figure_why_chars")
        if a.get("figure") and a["figure"].get("why"):
            out[f"{n}.figure.why"] = (a["figure"], "why", "figure_why_chars")
    for j, m in enumerate(d.get("more") or []):
        if m.get("line"):
            out[f"m{j + 1}.line"] = (m, "line", "more_line_chars")
    return out


def _limit(cfg, key):
    v = cfg.get(key)
    if isinstance(v, (list, tuple)):
        return v[1]
    return v


def check_field(old, new, limit):
    """다듬은 문장을 받아도 되는지. 반환: 거절 사유 또는 None."""
    if not new.strip():
        return "빈 문장"
    if Counter(_NUM.findall(old.replace(",", ""))) != Counter(_NUM.findall(new.replace(",", ""))):
        return "숫자가 바뀜"
    if set(_LATIN.findall(old)) != set(_LATIN.findall(new)):
        return "영문 표기가 바뀜"
    t_old, t_new = _TAIL.search(old), _TAIL.search(new)
    if (t_old.group().strip() if t_old else "") != (t_new.group().strip() if t_new else ""):
        return "꼬리표가 바뀜"
    if re.search(r"[—–]", new) and not re.search(r"[—–]", old):
        return "줄표를 넣음"
    if limit and len(new) > max(limit, len(old)):
        return f"글자 수 한도 초과({len(new)}>{limit})"
    return None


def humanize_draft(judge, d, cfg):
    """원고를 다듬는다(원고 dict를 그 자리에서 고친다). 반환: {asked, changed, rejected:[(키, 사유)], failed}."""
    fields = collect(d)
    stats = {"asked": len(fields), "changed": 0, "rejected": [], "failed": False}
    if not fields:
        return stats
    src = {k: node[f] for k, (node, f, _) in fields.items()}
    limits = {k: _limit(cfg, lim) for k, (_, _, lim) in fields.items()}
    user = ("[작성 지침]\n" + json.dumps({"칸별_글자수_한도": limits}, ensure_ascii=False)
            + "\n[원고 칸]\n" + json.dumps(src, ensure_ascii=False, indent=0))

    def validate(obj):
        keys = set((obj.get("fields") or {}).keys())
        return [f"입력과 다른 키: {sorted(keys ^ set(src))[:5]}"] if keys != set(src) else []
    try:
        r = judge.ask("s6_humanize", user, HUMANIZE_SCHEMA, validate)
    except AutoJudgeFailed:
        stats["failed"] = True
        return stats
    for k, new in r["fields"].items():
        node, f, _ = fields[k]
        new = new.strip()
        if new == node[f]:
            continue
        why = check_field(node[f], new, limits[k])
        if why:
            stats["rejected"].append((k, why))
            continue
        old_val = node[f]
        node[f] = new
        stats["changed"] += 1
        # 검토 ②의 '승인'은 후보 1번을 고르므로, 같은 문장인 후보도 함께 바꾼다(총론·한 방이 다듬기 전으로 돌아가지 않게)
        if k == "summary":
            d["summary_candidates"] = [new if c == old_val else c for c in d.get("summary_candidates") or []]
        elif k.startswith("punch."):
            for c in d.get("punch_candidates") or []:
                if c.get(f) == old_val:
                    c[f] = new
    return stats
