"""약어·용어 풀이(설계서 9.8 '약어 풀이'): glossary.yaml 읽기, 이번 호에 쓴 용어 모으기, 첫 등장에 풀이 붙이기, 모르는 약어 찾기, 새 풀이 추가.
glossary.yaml은 사람이 손으로 고치는 파일이라 주석·순서를 보존하도록 새 용어는 파일 끝(terms 아래)에 줄로 덧붙인다."""
import re
from datetime import date

import yaml

GLOSS_MAX = 25      # 모델이 제안하는 풀이의 글자 수 한도(9.8)
EDIT_MAX = 40       # 편집자가 직접 쓰는 풀이의 한도


def load(path):
    """반환: (terms {용어: 풀이}, common 집합)"""
    d = yaml.safe_load(open(path, encoding="utf-8").read()) or {}
    return {str(k): str(v) for k, v in (d.get("terms") or {}).items()}, set(d.get("common") or [])


def load_full(path):
    """약어의 원래 이름(영문 full name) {용어: 이름}. glossary.yaml의 full_names(2026-12-07). 없으면 빈 dict."""
    d = yaml.safe_load(open(path, encoding="utf-8").read()) or {}
    return {str(k): str(v) for k, v in (d.get("full_names") or {}).items()}


def gloss_line(term, meaning, full=None):
    """용어 사전 한 줄의 풀이 칸: 원래 이름이 있으면 맨 앞에 둔다. 예: 'Chemical Mechanical Polishing · 화학적 기계 연마'."""
    return f"{full} · {meaning}" if full and full.casefold() != term.casefold() and full not in meaning else meaning


def apply_term_style(draft, style):
    """업계 표기 통일(2026-12-07, 설정 term_style: {서브팹: Sub Fab, 팹 AI: Fab AI}). 원고의 글 칸(제목·요약·본문·수치 설명·더 볼 거리)만
    바꾸고 출처(원제)·검색어·근거 ID는 건드리지 않는다. 원고 dict를 그 자리에서 고친다. 반환: 바꾼 횟수."""
    if not style:
        return 0
    pats = [(re.compile((r"(?<![가-힣A-Za-z])" if re.match(r"[가-힣]", k) else r"(?<![A-Za-z0-9])") + re.escape(k)), v)
            for k, v in sorted(style.items(), key=lambda kv: -len(kv[0]))]
    n = 0

    def fix(text):
        nonlocal n
        if not isinstance(text, str):
            return text
        for pat, v in pats:
            text, k = pat.subn(v, text)
            n += k
        return text

    def fix_list(node, key):
        if isinstance(node.get(key), list):
            node[key] = [fix(x) if isinstance(x, str) else x for x in node[key]]
    def setf(node, k):
        if isinstance(node.get(k), str):
            node[k] = fix(node[k])
    for k in ("issue_title", "summary"):
        setf(draft, k)
    fix_list(draft, "issue_title_candidates")
    fix_list(draft, "summary_candidates")
    for p in ([draft.get("punch")] if draft.get("punch") else []) + list(draft.get("punch_candidates") or []):
        for k in ("text", "twist"):
            setf(p, k)
    for a in draft.get("articles") or []:
        for k in ("title", "deck", "body", "watch"):
            setf(a, k)
        fix_list(a, "title_alternatives")
        for k, v in list((a.get("points") or {}).items()):
            a["points"][k] = fix(v)
        for f in list(a.get("key_figures") or []) + ([a["figure"]] if a.get("figure") else []):
            for k in ("label", "why"):
                setf(f, k)
        if a.get("image"):
            setf(a["image"], "caption")
    for m in draft.get("more") or []:
        setf(m, "line")
    for g in draft.get("glossary") or []:
        setf(g, "term")
    return n


def _pattern(term):
    if re.match(r"[A-Za-z0-9]", term[0]):
        return re.compile(r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])")
    return re.compile(re.escape(term))


def gloss_fields(draft, top=False):
    """풀이를 붙이는 자리(제목·헤드라인·총론·한 줄 핵심에는 붙이지 않는다), 문서 순서: 핵심 요점·본문·MTC AX Insight → 단신 본문 → 더 볼 거리.
    반환: [(경로, 텍스트)]. 요점은 ("articles", i, "point_what") 등.
    top=True(v4.7 B6·S4, 용어 찾기): 맨 위의 한 줄 요약과 30초 브리핑(핵심 기사의 한 줄 핵심)부터 풀이한다.
    독자가 처음 만나는 곳에서 풀어 주기 위해서다(제목·헤드라인에는 여전히 붙이지 않는다)."""
    out = []
    if top:
        if draft.get("summary"):
            out.append((("summary",), draft["summary"]))
        for i, a in enumerate(draft.get("articles") or []):
            if a.get("slot") == "core" and a.get("deck"):
                out.append((("articles", i, "deck"), a["deck"]))
    for i, a in enumerate(draft.get("articles") or []):
        for k, v in (a.get("points") or {}).items():
            if v:
                out.append((("articles", i, "point_" + k), v))
        out.append((("articles", i, "body"), a["body"]))
        if a.get("watch"):
            out.append((("articles", i, "watch"), a["watch"]))
    for j, m in enumerate(draft.get("more") or []):
        out.append((("more", j, "line"), m["line"]))
    return out


def annotate(fields, meanings):
    """첫 등장에만 풀이를 붙인다. fields: [(키, 텍스트)], meanings: {용어: 풀이}.
    반환: ({키: [(조각, 풀이 또는 None), ...]}, 쓴 용어 목록(첫 등장 순서)). 풀이를 다는 용어는 그 용어만으로 된 조각이고
    풀이는 그 조각에 붙는다(괄호 표시든 툴팁이든 용어에 정확히 붙이도록)."""
    pats = {t: _pattern(t) for t in meanings}
    seen, used, out = set(), [], {}
    for key, text in fields:
        hits = []
        for t, p in pats.items():
            if t in seen:
                continue
            m = p.search(text)
            if m:
                hits.append((m.start(), -len(t), m.end(), t))
        hits.sort()
        segs, pos, last_end = [], 0, 0
        for start, _, end, t in hits:
            if start < last_end:            # 앞 용어와 겹치면 건너뜀(긴 용어가 먼저 잡힌다)
                continue
            seen.add(t)
            used.append(t)
            if start > pos:
                segs.append((text[pos:start], None))
            nxt = text[end:end + 1]
            segs.append((text[start:end], meanings[t] if nxt != "(" else None))      # 이미 괄호 설명이 붙어 있으면 풀이를 달지 않는다
            pos, last_end = end, end
        segs.append((text[pos:], None))
        out[key] = segs
    return out, used


def known_meanings(terms):
    return dict(terms)


def build_glossary(draft, terms, previous=()):
    """이번 호에 쓴 용어 목록을 draft['glossary']로 만든다(첫 등장 순서). 풀이는 glossary.yaml → 이전에 확정·제안한 값 순서로 찾는다.
    풀이를 찾지 못한 용어는 넣지 않는다(모르는 약어는 find_unknown이 따로 찾는다)."""
    prev = {g["term"]: g for g in previous}
    meanings = dict(terms)
    for g in prev.values():
        if g["source"] != "glossary" and g.get("meaning"):
            meanings[g["term"]] = g["meaning"]
    _, used = annotate(gloss_fields(draft, top=True), meanings)
    out = []
    for t in used:
        src = prev[t]["source"] if t in prev and prev[t]["source"] != "glossary" else "glossary" if t in terms else prev[t]["source"]
        e = {"term": t, "meaning": meanings[t], "source": src}
        if t in prev and prev[t].get("full"):
            e["full"] = prev[t]["full"]
        out.append(e)
    return out


_TOKEN = re.compile(r"(?<![A-Za-z0-9])[A-Za-z][A-Za-z0-9&\-]*[A-Za-z0-9](?![A-Za-z0-9])")


def find_unknown(draft, terms, common, ignore_words=()):
    """풀이가 없는 약어를 찾는다: 대문자 2자 이상(영문 대소문자 섞임 포함). 단어 전체가 대문자이거나 6자 이하여야 하며(긴 고유명사 제외),
    공통어, glossary 용어(와 그 구성 단어), 발행처 이름 단어는 제외한다. 반환: 첫 등장 순서의 용어 목록"""
    words = {w for t in terms for w in re.findall(r"[A-Za-z0-9]+", t)}
    skip = set(common) | set(terms) | words | {w.casefold() for w in ignore_words}
    out = []
    for _, text in gloss_fields(draft, top=True):
        for m in _TOKEN.finditer(text):
            tok = m.group()
            caps = sum(c.isupper() for c in tok)
            if caps < 2 or tok in skip or tok.casefold() in skip or tok in out:
                continue
            if not (tok.isupper() or len(tok) <= 6):
                continue
            out.append(tok)
    return out


def append_full_names(path, pairs):
    """glossary.yaml의 full_names에 새 원래 이름을 덧붙인다(없으면 블록을 만든다, 이미 있는 용어는 건너뜀). 반환: 추가한 개수"""
    have = load_full(path)
    add = [(t, f) for t, f in pairs if f and t not in have]
    if not add:
        return 0
    text = open(path, encoding="utf-8").read().rstrip("\n")
    q = lambda v: '"' + v.replace('"', '\\"') + '"'
    lines = [f"  {q(t)}: {q(f)}" for t, f in add]
    if re.search(r"^full_names\s*:", text, re.M):
        text += "\n" + "\n".join(lines)
    else:
        text += "\n\nfull_names:   # 약어의 원래 이름(영문). 용어 사전 풀이 칸 맨 앞에 붙는다(2026-12-07)\n" + "\n".join(lines)
    open(path, "w", encoding="utf-8").write(text + "\n")
    return len(add)


def append_terms(path, new_terms, issue_week, today=None):
    """glossary.yaml의 terms 끝에 새 용어를 덧붙인다(주석·순서 보존). 이미 있는 용어는 건너뜀. 반환: 추가한 개수"""
    text = open(path, encoding="utf-8").read()
    existing, _ = load(path)
    add = [(t, m) for t, m in new_terms if t not in existing and m]
    if not add:
        return 0
    lines = text.rstrip("\n").split("\n")
    start = next((i for i, l in enumerate(lines) if re.match(r"terms\s*:", l)), None)
    if start is None:
        lines += ["", "terms:"]
        end = len(lines)
    else:
        end = len(lines)
        for i in range(start + 1, len(lines)):
            if lines[i].strip() and not lines[i].startswith((" ", "\t", "#")):
                end = i
                break
        while end > start + 1 and not lines[end - 1].strip():    # 다음 키 앞의 빈 줄은 뒤에 둔다
            end -= 1
    stamp = (today or date.today()).isoformat()
    block = [f"  # {stamp} {issue_week} 검토 요청 ②에서 확정"]
    for t, m in add:
        key = t if re.fullmatch(r"[A-Za-z0-9가-힣][A-Za-z0-9가-힣 _\-/&.]*", t) and not re.fullmatch(r"(?i)y|n|yes|no|true|false|null|on|off|\d+", t) else yaml.safe_dump(t).strip().split("\n")[0]
        val = m if not re.search(r"[:#]|^[\-\[\]{}&*!|>'\"%@`]", m) else '"' + m.replace("\\", "\\\\").replace('"', '\\"') + '"'
        block.append(f"  {key}: {val}")
    lines[end:end] = block
    open(path, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    return len(add)


def term_contexts(term, draft, events_by_id, records, limit=3):
    """모르는 약어가 나온 원고 칸이 인용한 근거 자료에서 그 약어가 있는 블록을 찾는다. 반환: [(레코드, [블록 ID])]
    인용한 자료에 없으면 입력 전체에서 찾는다."""
    pat = _pattern(term)
    docs = []
    for key, text in gloss_fields(draft, top=True):
        if pat.search(text):
            if key == ("summary",):        # 총론: 근거가 따로 없으므로 게재 기사 전체의 근거에서 찾는다
                docs += [e.split("/")[0] for a in draft.get("articles") or [] for e in a["evidence_ids"]]
                break
            kind, idx, _ = key
            ids = (draft["articles"][idx] if kind == "articles" else draft["more"][idx])["evidence_ids"]
            docs += [e.split("/")[0] for e in ids]
            break
    out = []
    for pool in (list(dict.fromkeys(docs)), sorted(records)):
        for d in pool:
            rec = records.get(d)
            hit = [b["id"] for b in (rec["body"]["blocks"] if rec else []) if pat.search(b["text"])]
            if hit:
                out.append((rec, hit[:2]))
            if len(out) >= limit:
                return out
        if out:
            break
    return out
