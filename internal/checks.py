"""S7 원고 자동 검사(설계서 9.7).

휴리스틱 설명(설계서가 방법을 정하지 않은 부분):
- 숫자: 원고의 숫자 토큰(콤마 제거)이 해당 기사가 인용한 근거 블록 텍스트에 있어야 한다. 1~10의 작은 정수는 근거에 영문 숫자 단어
  (one~ten)가 있으면 통과한다. 근거에 있어도 근거 쪽에 한정어(최대·최소·약·up to·at least·about 등)가 붙어 있는데 원고에 없으면 경고한다.
- 기업명: 원고에서 (a) 대문자로 시작하는 라틴 문자 연속어·전부 대문자 3자 이상 약어(일반 약어 목록 제외), (b) 회사형 접미사(전자·하이닉스·
  테크·로보틱스·시스템즈 등)로 끝나는 한글 어절을 기업명 후보로 뽑아 근거 자료(제목·발행처·본문) 어디에도 없으면 경고한다.
- 원문 연속 일치: 공백을 하나로 줄인 뒤 따옴표(“ ” " 「 」) 안을 뺀 원고 문장에서 verbatim_max_run자 창이 근거 자료 본문에 그대로 있으면 위반이다.
"""
import re
import unicodedata

from .common import evidence_errors, evidence_text, figure_value_errors
from .draft import find_candidate, fix_credit_publisher, format_credit, image_candidates
from .review import article_labels

_URL_CHARS = r"[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]"
_TLD = "com|org|net|io|kr|jp|cn|ai|co|edu|gov|info|biz|tv|de|uk|us|eu|tw|fr"
_URL_RES = [re.compile(rf"https?://{_URL_CHARS}*", re.I), re.compile(rf"\bwww\.{_URL_CHARS}*", re.I),
            re.compile(rf"\b(?:[A-Za-z0-9-]+\.)+(?:{_TLD})\b(?:/{_URL_CHARS}*)?", re.I)]


def strip_urls(text):
    """URL·http·도메인 문자열을 지운다. 반환: (새 텍스트, 지운 문자열 목록)."""
    removed = []
    for rx in _URL_RES:
        removed += rx.findall(text)
        text = rx.sub("", text)
    if re.search(r"https?", text, re.I):
        removed.append("http")
        text = re.sub(r"https?:?/*", "", text, flags=re.I)
    return re.sub(r"[ \t]{2,}", " ", text).strip(), removed


def credit_blank_publisher(credit):
    """출처 줄에서 URL·도메인을 지운 뒤 발행처 자리가 비면 참(렌더 결과가 ', 「원제」'가 되는 경우)."""
    if not credit:
        return False
    shown = strip_urls(fix_credit_publisher(credit))[0]
    return bool(re.match(r"^[\s,(（]*「", shown)) or shown.startswith(",")


def norm(text):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", text)).strip().casefold()


_QUOTE_RES = [re.compile(r"“[^”]*”"), re.compile(r"\"[^\"]*\""), re.compile(r"「[^」]*」"), re.compile(r"‘[^’]*’")]


def verbatim_hit(text, source_norm, run):
    """따옴표 인용을 뺀 text에서 source_norm과 run자 이상 연속 일치하는 구간(없으면 None)."""
    for rx in _QUOTE_RES:
        text = rx.sub("\x00", text)
    for seg in norm(text).split("\x00"):
        seg = seg.strip()
        for i in range(0, max(0, len(seg) - run + 1)):
            if seg[i:i + run] in source_norm:
                return seg[i:i + run]
    return None


# 숫자 ------------------------------------------------------------------------

from .common import _EN_NUM, _NUM, _num_in, _num_re, _numval, scaled_match  # noqa: E402,F401  (숫자 검사 도구는 common에 있다)

# 한정어 그룹: 근거(영문·한글)에서 찾는 말(앞·뒤)과, 원고에서 같은 뜻으로 인정하는 말(앞·뒤), 수정안에 넣을 한글 한정어.
# 원고의 한정어는 숫자 앞뒤 어느 쪽에 있어도 된다(한국어는 "90,000건 넘게"처럼 뒤에 붙는 경우가 많다).
_OVER_OK = (["more than", "over", "at least", "최소", "초과"], ["넘게", "넘는", "넘어", "이상", "초과", "+"])
_QUAL = {  # 그룹: (근거 앞, 근거 뒤, 원고 앞, 원고 뒤, 수정안 한정어)
    "max": (["up to", "as much as", "최대", "최고"], ["이하", "까지"],
            ["up to", "as much as", "최대", "최고"], ["까지", "이하"], "최대"),
    "min": (["at least", "최소"], ["이상"], *_OVER_OK, "최소"),
    "over": (["over", "more than", "greater than", "초과"], ["초과"], *_OVER_OK, None),
    "approx": (["about", "approximately", "around", "nearly", "roughly", "약", "대략"], ["가량", "정도", "안팎"],
               ["about", "approximately", "around", "nearly", "roughly", "약", "대략", "거의"], ["가량", "정도", "안팎", "거의", "가까이", "남짓"], "약"),
    "under": (["less than", "under"], ["미만"], ["less than", "under", "미만"], ["미만", "이하"], None),
}
_AFTER_YEO = re.compile(r"\s*[%％]?\s*여(?![가-힣])")     # "30여 건"의 '여'(한 글자라 따로 검사)


def _word_before(w, before):
    return re.search(rf"(?<![A-Za-z가-힣]){re.escape(w)}\s*$", before) is not None


def _qual_in_source(tok, text):
    """근거 텍스트에서 숫자 바로 앞·뒤 한정어를 찾는다. 반환: (그룹, 근거 발췌) 또는 None."""
    flat = text.replace(",", "")
    v = _numval(tok)
    for m in _num_re(tok).finditer(flat):
        before = flat[max(0, m.start() - 14):m.start()].lower()
        after = flat[m.end():m.end() + 10]
        unit = after[:1] if after[:1] in ("%", "％") else ""
        for g, (bef, aft, *_rest) in _QUAL.items():
            for w in bef:
                if _word_before(w, before):
                    return g, f"{w} {v}{unit}"
            for w in aft:
                if re.match(rf"\s*[%％]?\s*{w}", after):
                    return g, f"{v}{unit} {w}"
    return None


def _qual_in_draft(group, text, start, end):
    """원고의 숫자 앞 8자·뒤 10자에 같은 뜻의 한정어가 있는지 본다."""
    _, _, bef, aft, _ = _QUAL[group]
    before = text[max(0, start - 8):start].lower()
    after = text[end:end + 10]
    if any(_word_before(w, before) for w in bef) or any(w in after for w in aft):
        return True
    return group == "approx" and bool(_AFTER_YEO.match(after))


def _fix_text(group, old, figure):
    """한정어를 넣은 수정안. 수치 카드는 '90,000+'처럼 짧게 고치고, 문장은 한정어를 앞뒤에 넣는다. 정할 수 없으면 None."""
    if figure:
        return {"max": "최대 " + old, "min": old + "+", "over": old + "+", "approx": "약 " + old, "under": old + " 미만"}.get(group)
    if group in ("max", "min", "approx"):
        return f"{_QUAL[group][4]} {old}"
    if group == "over":
        first, _, rest = old.partition(" ")
        # '9만 건'처럼 수 단위(만·억·천·조) 뒤에 띄어 쓴 단위 명사가 오면 그 명사 뒤에 붙인다('9만 넘게 건' 방지)
        if re.search(r"\d\s*[천만억조]$", first) and rest:
            noun, _, tail = rest.partition(" ")
            return f"{first} {noun} 넘게" + (f" {tail}" if tail else "")
        return f"{first} 넘게" + (f" {rest}" if rest else "")
    return None


def number_warnings(field_text, pairs, target, scope, figure=False):
    """field_text의 숫자가 근거 블록(pairs=[(근거 ID, 텍스트)])에 있는지, 한정어가 빠지지 않았는지 검사한다."""
    out = []
    joined = "\n".join(t for _, t in pairs)
    first_id = pairs[0][0] if pairs else ""
    for m in _NUM.finditer(field_text):
        tok = m.group()
        e1 = re.compile(r"\S*").match(field_text, m.start()).end()      # 단위가 붙은 어절 끝
        nxt = re.compile(r"\s+\S+").match(field_text, e1)                # 다음 어절 하나까지가 수정안 범위
        old = field_text[m.start():(e1 if figure else (nxt.end() if nxt else e1))]
        src_tok = tok
        if not _num_in(tok, joined):
            src_tok = scaled_match(field_text, m.start(), tok, joined)     # '9만' ↔ '90,000'처럼 단위만 다른 같은 값
        if src_tok is None:
            fix = None
            if field_text[m.end():m.end() + 1] in ("%", "％"):
                cands = {x for x in _NUM.findall(joined) if re.search(rf"(?<![\d.]){re.escape(x)}\s*[%％]", joined)}
                if len(cands) == 1 and field_text.count(old) == 1:
                    fix = {"target": target, "old": old, "new": old.replace(tok, next(iter(cands)), 1)}
            out.append({"scope": scope, "quote": old, "kind": "숫자",
                        "message": f"숫자 {tok}이(가) 인용한 근거 블록({first_id or '없음'} 등)에 없음", "fix": fix})
            continue
        q = _qual_in_source(src_tok, joined)
        if q and not _qual_in_draft(q[0], field_text, m.start(), m.end()):
            # 범위의 끝 수('50~100개'의 100)는 범위 표기가 이미 한정한다: 경고하지 않는다(2026-12-06, '50~약 100개' 방지)
            if re.search(r"[~∼〜\-–]\s*$", field_text[max(0, m.start() - 2):m.start()]):
                continue
            # 다른 한정어가 이미 붙어 있으면('약 80%') 겹쳐 넣지 않는다('약 최대 80%' 방지): 경고만 남긴다
            other = any(_qual_in_draft(g, field_text, m.start(), m.end()) for g in _QUAL if g != q[0])
            if figure:      # 수치 카드는 값 전체에 한정어를 붙인다('25 seconds' → '25 seconds 미만', '25 미만 seconds' 방지)
                old = field_text
            new = None if other else _fix_text(q[0], old, figure)
            fix = {"target": target, "old": old, "new": new} if new and field_text.count(old) == 1 else None
            eid = next((e for e, t in pairs if _num_re(src_tok).search(t.replace(",", ""))), first_id)
            out.append({"scope": scope, "quote": old, "kind": "숫자",
                        "message": f"근거 {eid}은(는) \"{q[1]}\" — 한정어 누락", "fix": fix})
    return out


# 기업명 ----------------------------------------------------------------------

_ACRO_STOP = {"AI", "MES", "EUV", "HBM", "DRAM", "NAND", "EDA", "KPI", "CAPEX", "FAB", "MTC", "AX", "PI", "ISO", "SEMI",
              "IOT", "ML", "LLM", "PDF", "ROI", "CEO", "CTO", "GPU", "CPU", "NPU", "API", "SPC", "APC", "FDC", "OEE",
              "WIP", "AMHS", "OHT", "AGV", "AMR", "HOLD", "PASS", "NEW", "SW", "HW", "AOI", "CMP", "CVD", "PVD", "OCR"}
_LATIN = re.compile(r"\b[A-Z][A-Za-z0-9&\-]+(?:\s+[A-Z][A-Za-z0-9&\-]+)*\b")
_KO_SUFFIX = "전자|하이닉스|테크놀로지|테크|로보틱스|시스템즈|머티리얼즈|머티어리얼즈|솔루션즈|디스플레이|엔지니어링|케미칼|하이텍|홀딩스"
_KO_CO = re.compile(rf"[가-힣A-Za-z0-9]{{1,12}}(?:{_KO_SUFFIX})")


def company_candidates(text):
    out = []
    for m in _LATIN.finditer(text):
        tok = m.group()
        words = tok.split()
        if len(words) == 1 and (tok.upper() in _ACRO_STOP or (tok.isupper() and len(tok) < 3)):
            continue
        if len(words) == 1 and not (tok.isupper() or re.search(r"[a-z]", tok[1:])):
            continue
        out.append(tok)
    out += [m.group() for m in _KO_CO.finditer(text)]
    return out


# 영문·한글 표기가 다른 같은 회사(v4.7 개편). 경쟁사는 설정(internal.competitors)의 별칭을 함께 쓴다.
CO_ALIASES = [["Samsung Electronics", "Samsung", "삼성전자", "삼성"], ["SK hynix", "SK하이닉스", "하이닉스"],
              ["Applied Materials", "어플라이드 머티어리얼즈", "어플라이드머티어리얼즈"], ["Lam Research", "램리서치"],
              ["Tokyo Electron", "TEL", "도쿄일렉트론"], ["ASML", "에이에스엠엘"], ["KLA", "케이엘에이"],
              ["NVIDIA", "엔비디아"], ["Siemens", "지멘스"], ["Boston Dynamics", "보스턴 다이내믹스", "보스턴다이내믹스"]]


_TITLE_HEAD = re.compile(r"^[\s‘’'\"“”\[(]*([^\s,·…‘’'\"“”\])]+)")


def title_names(ev, cfg=None):
    """제목 맨 앞에 올 수 있는 이름: 사건 주체(·, 쉼표로 나눈 각 이름과 그 첫 어절)·경쟁사 이름과 그 별칭."""
    names = []
    for part in re.split(r"[·,/]|\s및\s", ev.get("subject") or ""):
        part = part.strip()
        if part:
            names += [part, part.split()[0]]
    if ev.get("competitor"):
        names.append(ev["competitor"])
    low = {n.lower() for n in names}
    for g in alias_groups(cfg):
        if any(x.lower() in low for x in g):
            names += g
    return list(dict.fromkeys(n for n in names if n))


def title_company_issue(title, ev, cfg=None):
    """회사 이름 맨 앞(9.6, 2026-12-03): 제목의 첫 어절이 주체 회사·기관 이름(또는 그 줄임·별칭)으로 시작해야 한다. 어기면 메시지, 지키면 None."""
    m = _TITLE_HEAD.match(title or "")
    names = title_names(ev, cfg)
    if not m or not names:
        return None if not names else "제목이 비어 있음"
    tok = m.group(1).lower()
    for n in names:
        n = n.lower().replace(" ", "")
        if tok.startswith(n) or (len(tok) >= 2 and n.startswith(tok)):
            return None
    return f"제목이 회사·기관 이름으로 시작하지 않음(첫 어절 '{m.group(1)}'). '{names[0]}' 같은 주체 이름을 맨 앞에 두어라"


def title_prefix_name(ev, text="", cfg=None):
    """제목 앞에 붙일 주체 이름(9.6 폴백): 주체·별칭 중 기사 글에 실제로 나온 이름(한글 표기 우선), 없으면 주체 첫 이름."""
    parts = [p.strip() for p in re.split(r"[·,/]|\s및\s", ev.get("subject") or "") if p.strip()]
    first = parts[0] if parts else (ev.get("competitor") or "")
    cands = title_names({"subject": first, "competitor": "" if parts else ev.get("competitor")}, cfg) if first else []
    low = (text or "").lower()
    hits = [n for n in cands if len(n) >= 2 and n.lower() in low]
    hits.sort(key=lambda n: (not re.search(r"[가-힣]", n), -len(n)))
    return hits[0] if hits else first


def fix_title_company(article, ev, cfg=None):
    """회사 이름 맨 앞 폴백(9.6, 2026-12-03): 재생성 뒤에도 제목이 주체 이름으로 시작하지 않으면 '주체, 제목'으로 고친다. 고친 제목 또는 None."""
    if not title_company_issue(article.get("title"), ev, cfg):
        return None
    text = " ".join([article.get("title") or "", article.get("deck") or "", article.get("body") or "",
                     " ".join((article.get("points") or {}).values())])
    name = title_prefix_name(ev, text, cfg)
    if not name:
        return None
    article["title"] = f"{name}, {article['title'].strip()}"
    return article["title"]


def alias_groups(cfg=None):
    groups = [list(g) for g in CO_ALIASES]
    for c in (cfg or {}).get("competitors") or []:
        groups.append([c["name"]] + list(c.get("aliases") or []))
    return groups


def _in_source(name, source_norm):
    n = norm(name)
    return n in source_norm or n.replace(" ", "") in source_norm.replace(" ", "")


def company_warnings(text, source_norm, scope, aliases=None):
    out = []
    for c in dict.fromkeys(company_candidates(text)):
        if _in_source(c, source_norm):
            continue
        nc = norm(c).replace(" ", "")
        same = [g for g in (aliases or []) if any(norm(x).replace(" ", "") == nc for x in g)]
        if any(_in_source(x, source_norm) for g in same for x in g):     # '삼성전자' ↔ 근거의 'Samsung Electronics'
            continue
        out.append({"scope": scope, "quote": c, "kind": "기업명", "message": "근거 자료에 없는 기업명", "fix": None})
    return out


# 점검 본체 -------------------------------------------------------------------

def _source_text(event, records):
    parts = []
    for d in event["doc_ids"]:
        r = records[d]
        parts += [r["title"], r["publisher"]] + [b["text"] for b in r["body"]["blocks"]]
    return norm("\n".join(parts))


SUFFIXES = (" (논문)", " (보도)")


def strip_suffix(line):
    for x in SUFFIXES:
        if line.endswith(x):
            return line[:-len(x)]
    return line


def more_docs(item, events_by_id):
    """더 볼 거리 항목이 가리키는 자료 doc_id 집합(ref가 doc_id이면 그 자료, 사건이면 사건의 자료)."""
    if item["ref"].startswith("url1_"):
        return {item["ref"]}
    ev = events_by_id.get(item["ref"])
    return set(ev["doc_ids"]) if ev else set()


def more_source(item, events_by_id, records):
    ev = events_by_id.get(item["ref"])
    return _source_text(ev, records) if ev else norm("\n".join(
        [records[item["ref"]]["title"]] + [b["text"] for b in records[item["ref"]]["body"]["blocks"]]) if item["ref"] in records else "")


def search_term_check(a, records):
    """검색어(9.7): 기사가 인용한 근거 블록에 대소문자 무시로 그대로 있는 것만 남긴다. 반환: (남긴 목록, 지운 목록)."""
    source = norm("\n".join(evidence_text(e, records) for e in a.get("evidence_ids") or []))
    keep, dropped = [], []
    for t in a.get("search_terms") or []:
        (keep if norm(t) and norm(t) in source else dropped).append(t)
    return keep, dropped


def autofix(draft, records):
    """URL 삭제, 출처 정보 형식 보정, 근거에 없는 검색어 삭제. 반환: 경고 목록."""
    warns = []

    def clean(text, scope, label):
        new, removed = strip_urls(text)
        if removed:
            warns.append({"scope": scope, "quote": removed[0][:40], "kind": "URL",
                          "message": f"{label}에서 URL·도메인 문자열을 자동 삭제함", "fix": None})
        return new
    labels = {i: lab for lab, i in article_labels(draft).items()}
    for k in ("issue_title", "summary"):
        draft[k] = clean(draft[k], "머리부", k)
    for k in ("issue_title_candidates", "summary_candidates"):
        draft[k] = [clean(c, "머리부", k) for c in draft.get(k) or []]
    for p in [draft.get("punch")] + list(draft.get("punch_candidates") or []):
        if p:
            for k in ("big", "text", "twist"):
                p[k] = clean(p[k], "머리부", f"한 방 {k}")
    for i, a in enumerate(draft["articles"]):
        a["title"] = clean(a["title"], labels[i], "제목")
        a["body"] = clean(a["body"], labels[i], "본문")
        if a.get("watch"):
            a["watch"] = clean(a["watch"], labels[i], "MTC AX Insight")
        if a.get("deck"):
            a["deck"] = clean(a["deck"], labels[i], "한 줄 핵심")
        for pk in list(a.get("points") or {}):
            a["points"][pk] = clean(a["points"][pk], labels[i], "요점")
        for k in list(a.get("key_figures") or []) + ([a["figure"]] if a.get("figure") else []):
            k["value"], k["label"] = clean(k["value"], labels[i], "수치 카드"), clean(k["label"], labels[i], "수치 카드")
            if k.get("why"):
                k["why"] = clean(k["why"], labels[i], "수치 의미")
        a["title_alternatives"] = [clean(t, labels[i], "제목 대안") for t in a["title_alternatives"]]
        if a.get("image"):
            a["image"]["caption"] = clean(a["image"]["caption"], labels[i], "이미지 설명")
        # 출처 정보: 코드가 자료 메타데이터로 만든 형식으로 항상 되돌린다(자동 보정)
        docs = []
        for e in a["evidence_ids"]:
            d = e.split("/")[0]
            if d in records and d not in docs:
                docs.append(d)
        if docs:
            a["credits"] = [format_credit(records[d]) for d in docs]
        if a.get("search_terms"):
            keep, dropped = search_term_check(a, records)
            for t in dropped:
                warns.append({"scope": labels[i], "quote": t[:40], "kind": "검색어",
                              "message": f"검색어 '{t}'가 인용한 근거 블록에 없어 자동 삭제함", "fix": None})
            if keep:
                a["search_terms"] = keep
            else:
                a.pop("search_terms")
    for j, m in enumerate(draft.get("more") or [], 1):
        m["line"] = clean(m["line"], f"F{j}", "더 볼 거리")
    return warns


def length_violations(draft, cfg, issue_type):
    """글자 수 검사. 반환: [(대상, 메시지)] 대상은 ("article", i), ("more", j) 또는 ("header",)"""
    v = []
    smin, smax = cfg["summary_chars"]
    if len(draft["issue_title"]) > cfg["issue_title_max"]:
        v.append((("header",), f"헤드라인 {len(draft['issue_title'])}자 > 한도 {cfg['issue_title_max']}자"))
    if issue_type != "현황호" and not smin <= len(draft["summary"]) <= smax:
        v.append((("header",), f"총론 {len(draft['summary'])}자, 허용 {smin}~{smax}자"))
    p = draft.get("punch")
    if p and len(p["text"]) + len(p["twist"]) > cfg["punch_chars"]:
        v.append((("header",), f"이번 주 한 방 {len(p['text']) + len(p['twist'])}자 > 한도 {cfg['punch_chars']}자(big 제외)"))
    for i, a in enumerate(draft["articles"]):
        if len(a["title"]) > cfg["article_title_max"]:
            v.append((("article", i), f"제목 {len(a['title'])}자 > 한도 {cfg['article_title_max']}자"))
        lo, hi = cfg["core_chars"] if a["slot"] == "core" else cfg["brief_chars"]
        if not lo <= len(a["body"]) <= hi:
            v.append((("article", i), f"본문 {len(a['body'])}자, 허용 {lo}~{hi}자"))
        if a.get("image") and len(a["image"]["caption"]) > cfg["image_caption_chars"]:
            v.append((("article", i), f"이미지 설명 {len(a['image']['caption'])}자 > 한도 {cfg['image_caption_chars']}자"))
        if a["slot"] == "core" and len(a.get("watch") or "") > cfg["watch_chars"]:
            v.append((("article", i), f"MTC AX Insight {len(a['watch'])}자 > 한도 {cfg['watch_chars']}자"))
        dmax, pmax, wmax = cfg.get("deck_chars", 60), cfg.get("point_chars", 90), cfg.get("figure_why_chars", 40)
        for k in list(a.get("key_figures") or []) + ([a["figure"]] if a.get("figure") else []):
            if len(k.get("why") or "") > wmax:
                v.append((("article", i), f"수치 카드 '{k['value']}'의 의미 {len(k['why'])}자 > 한도 {wmax}자"))
        if a["slot"] == "core" and len(a.get("deck") or "") > dmax:
            v.append((("article", i), f"한 줄 핵심 {len(a['deck'])}자 > 한도 {dmax}자"))
        for pk, pt in (a.get("points") or {}).items():
            if len(pt) > pmax:
                v.append((("article", i), f"요점({pk}) {len(pt)}자 > 한도 {pmax}자"))
    for j, m in enumerate(draft.get("more") or []):
        n = len(strip_suffix(m["line"]))
        if n > cfg["more_line_chars"]:
            v.append((("more", j), f"더 볼 거리 한 줄 {n}자 > 한도 {cfg['more_line_chars']}자"))
    return v


def body_total(draft):
    """9.8의 4~6: 이번 주 한 방(text+twist) + 핵심 한 줄 핵심·요점·본문·MTC AX Insight + 단신 본문(더 볼 거리·꼬리말은 넣지 않는다)"""
    p = draft.get("punch")
    return ((len(p["text"]) + len(p["twist"]) if p else 0)
            + sum(len(a["body"]) + len(a.get("watch") or "") + len(a.get("deck") or "") + sum(len(x) for x in (a.get("points") or {}).values())
                  for a in draft["articles"]))


def article_fields(a):
    """검사 대상 글 칸: [(경로 꼬리, 텍스트)]. 요점은 ("points", 키)."""
    out = [((f,), a[f]) for f in ("title", "deck", "body", "watch") if a.get(f)]
    out += [(("points", k), v) for k, v in (a.get("points") or {}).items() if v]
    out += [(("key_figures", n, "why"), k["why"]) for n, k in enumerate(a.get("key_figures") or []) if k.get("why")]
    if (a.get("figure") or {}).get("why"):
        out.append((("figure", "why"), a["figure"]["why"]))
    return out


def hard_violations(draft, events_by_id, records, cfg, issue_type):
    """재생성 대상 검사: 글자 수, 근거 ID 실재, 원문 연속 일치. 반환: [(대상, 종류, 메시지)]"""
    v = [(t, "글자 수", m) for t, m in length_violations(draft, cfg, issue_type)]
    run = cfg["verbatim_max_run"]
    all_src = ""
    for i, a in enumerate(draft["articles"]):
        ev = events_by_id[a["event_id"]]
        errs = evidence_errors(a["evidence_ids"], records, set(ev["doc_ids"]))
        if errs or not a["evidence_ids"]:
            v.append((("article", i), "근거 ID", "; ".join(errs) or "근거 ID가 없음"))
        src = _source_text(ev, records)
        all_src += "\n" + src
        img = a.get("image")
        if img:      # 후보 실재·정책 대상 여부, 설명이 원문 캡션을 옮기지 않았는지(활용 원칙 3)
            cand = find_candidate(image_candidates(ev, records, cfg), img["media_ref"])
            if cand is None:
                v.append((("article", i), "이미지", f"후보에 없거나 이미지 정책 대상이 아닌 media_ref: {img['media_ref']}"))
            else:
                hit = verbatim_hit(img["caption"], norm(" ".join(x for x in (cand["caption"], cand["alt"]) if x)), run)
                if hit:
                    v.append((("article", i), "원문 연속 일치", f"이미지 설명이 원문 캡션과 {run}자 이상 같음: \"{hit[:40]}…\""))
        for path, text in article_fields(a):
            hit = verbatim_hit(text, src, run)
            if hit:
                v.append((("article", i), "원문 연속 일치", f"{'.'.join(path)}에 원문과 {run}자 이상 같은 구간: \"{hit[:40]}…\""))
                break
    for j, m in enumerate(draft.get("more") or []):
        errs = evidence_errors(m["evidence_ids"], records, more_docs(m, events_by_id))
        if errs or not m["evidence_ids"]:
            v.append((("more", j), "근거 ID", "; ".join(errs) or "근거 ID가 없음"))
        hit = verbatim_hit(strip_suffix(m["line"]), more_source(m, events_by_id, records), run)
        if hit:
            v.append((("more", j), "원문 연속 일치", f"한 줄 요약이 원문과 {run}자 이상 같음: \"{hit[:40]}…\""))
    if draft["articles"]:
        p = draft.get("punch")
        text = draft["summary"] + "\n" + (p["text"] + " " + p["twist"] if p else "")
        hit = verbatim_hit(text, all_src, run)
        if hit:
            v.append((("header",), "원문 연속 일치", f"머리부에 원문과 {run}자 이상 같은 구간: \"{hit[:40]}…\""))
    if cfg.get("title_company_first", True):      # 회사 이름 맨 앞(9.6, 2026-12-03): 재생성 대상
        for i, a in enumerate(draft["articles"]):
            msg = title_company_issue(a["title"], events_by_id[a["event_id"]], cfg)
            if msg:
                v.append((("article", i), "제목 맨 앞 회사", msg))
    # 가상·견본 데이터(모델이 쓴 칸): 재생성 대상. 출처 줄은 코드가 원문 정보로 만들므로 여기서는 보지 않고 발송 확인·S8에서 막는다.
    for i, a in enumerate(draft["articles"]):
        for path, text in article_fields(a):
            for pat, kind in PLACEHOLDER_PATTERNS:
                m = pat.search(text)
                if m:
                    v.append((("article", i), "가상 데이터", f"{'.'.join(path)}에 {kind} '{m.group(0).strip()}' — 실제 이름·실제 내용으로 써라"))
                    break
    for j, m_ in enumerate(draft.get("more") or []):
        for pat, kind in PLACEHOLDER_PATTERNS:
            m = pat.search(m_["line"])
            if m:
                v.append((("more", j), "가상 데이터", f"{kind} '{m.group(0).strip()}' — 실제 이름·실제 내용으로 써라"))
                break
    head = " ".join([draft.get("issue_title") or "", draft.get("summary") or ""]
                    + ([str(draft["punch"].get(k) or "") for k in ("text", "twist")] if draft.get("punch") else []))
    for pat, kind in PLACEHOLDER_PATTERNS:
        m = pat.search(head)
        if m:
            v.append((("header",), "가상 데이터", f"머리부에 {kind} '{m.group(0).strip()}' — 실제 이름·실제 내용으로 써라"))
            break
    p = draft.get("punch")
    if p:
        errs = evidence_errors([p["evidence_id"]], records)
        if not errs:
            errs = [f"한 방 big {e}" for e in figure_value_errors(p["big"], evidence_text(p["evidence_id"], records))]
        if errs:
            v.append((("header",), "근거 ID", "; ".join(errs)))
    return v


def fix_broken_number(v):
    """수치 표기 깨짐을 고친 값(깨짐이 없으면 그대로): '50~약 100개' → '약 50~100개', '25 미만 seconds' → '25초 미만',
    '약 최대 80%' → '최대 80%'."""
    v2 = re.sub(r"(\d[\d.,]*)\s*([~∼〜])\s*(약|최대|최소)\s*(\d)", lambda m: f"{m.group(3)} {m.group(1)}{m.group(2)}{m.group(4)}", v)
    v2 = re.sub(r"\b(약|대략)\s+(최대|최소)\s+", r"\2 ", v2)
    unit = {"seconds": "초", "second": "초", "sec": "초", "minutes": "분", "minute": "분", "hours": "시간", "hour": "시간", "days": "일"}
    v2 = re.sub(r"(\d[\d.,]*)\s*(미만|이상|이하|초과)\s+(seconds?|sec|minutes?|hours?|days)\b",
                lambda m: f"{m.group(1)}{unit[m.group(3)]} {m.group(2)}", v2)
    return v2


# 적용 단계 표기(독자 가치 L2, 2026-12-09): 계획·시험·양산 적용을 독자가 구분할 수 있는 말. '운영사'는 단계가 아니다.
STAGE_WORDS = re.compile(r"계획|구상|목표|추진|연구|개발|시험|시범|실증|검증|파일럿|PoC|pilot|적용|도입|양산|운영(?!사)|가동|배치|확대|확산|상용|출시|구축|설치",
                         re.I)


def stage_text(a):
    """적용 단계를 찾을 글: 핵심은 요점 '어디까지'(없으면 한 줄 핵심·본문), 단신은 본문."""
    if a["slot"] == "core":
        return ((a.get("points") or {}).get("scope") or "") or ((a.get("deck") or "") + " " + a["body"])
    return a["body"]


# 상투적인 Insight(2026-12-10): 회사 이름만 바꾸면 어느 기사에나 붙는 말. S7이 한 번 다시 쓰게 하고, 남으면 발송 확인에서 알린다.
STOCK_INSIGHT = re.compile(
    r"지켜볼\s?(필요|만|일)|주목할\s?(만|필요)|눈여겨\s?볼|관심을\s?가질|귀추가\s?주목|눈길을\s?끈|"
    r"시사(하는\s?바|점)가\s?(크|적지)|의미가\s?(크|작지\s?않)|간과할\s?수\s?없|"
    r"검토(할|해\s?볼)\s?필요가\s?있|참고할\s?만|벤치마킹할\s?만|대응이\s?필요|발\s?빠른\s?대응|"
    r"경쟁력\s?(강화|확보)에\s?(도움|기여)|중요성이\s?(커|높아)|향후\s?(추이|동향|확산\s?여부)")


def stock_insight_hits(a):
    """핵심 기사 MTC AX Insight의 상투 문구(찾은 문구 목록)."""
    return [m.group(0) for m in STOCK_INSIGHT.finditer(a.get("watch") or "")] if a["slot"] == "core" else []


def stock_insight_feedback(hits):
    """상투 문구가 있는 Insight를 다시 쓰게 하는 지시(S7 재생성 1회)."""
    return ("[Insight 상투 문구] MTC AX Insight의 " + ", ".join(f"'{h}'" for h in hits)
            + "는 회사 이름만 바꾸면 어느 기사에나 붙는 말이다. 이 기사의 기술 이름, 바뀐 업무 단계, 수치, 적용 범위 가운데 "
              "근거에 있는 것을 짚어 우리 팀이 실제로 확인하거나 비교할 것을 구체적으로 다시 써라. "
              "그렇게 쓸 말이 없으면 watch를 null로 두고 watch_skip_reason에 사유를 적어라.")


def level_notices(draft, events=(), cfg=None):
    """발송 확인의 [편집 알림](9.6 독자 가치 점검, 2026-12-10). 답을 받지 않고 발송도 막지 않는다. 검토 ② [E]에는 넣지 않는다."""
    labels = {i: lab for lab, i in article_labels(draft).items()}
    out = []
    n_core = sum(a["slot"] == "core" for a in draft["articles"])
    need = int((cfg or {}).get("core_min_count", 0) or 0)
    if draft["articles"] and n_core < need:
        out.append(f"핵심 {n_core}건: 핵심 자격을 갖춘 사건이 최소 {need}건에 못 미칩니다. 억지로 채우지 않았습니다")
    for i, a in enumerate(draft["articles"]):
        if not STAGE_WORDS.search(stage_text(a)):
            where = "요점 '어디까지'" if a["slot"] == "core" and (a.get("points") or {}).get("scope") else "본문"
            out.append(f"{labels[i]} · 적용 단계: {where}에 계획·실증·적용·양산·확대 같은 단계가 드러나지 않습니다")
        if a["slot"] == "core" and not (a.get("watch") or "").strip():
            out.append(f"{labels[i]} · MTC AX Insight 생략: {a.get('watch_skip_reason') or '사유 없음'}")
        hits = stock_insight_hits(a)
        if hits:
            out.append(f"{labels[i]} · MTC AX Insight 상투 문구가 남음: " + ", ".join(f"'{h}'" for h in hits))
    return out


def soft_warnings(draft, events_by_id, records, cfg, issue_type):
    """경고만 내는 검사: 숫자, 기업명, 게재 상한, 본문 합계."""
    warns = []
    al = alias_groups(cfg)
    labels = {i: lab for lab, i in article_labels(draft).items()}
    for i, a in enumerate(draft["articles"]):        # 출처 발행처 빈칸(9.8, 2026-12-03 재발 방지): 렌더 단계 도메인 지우기 뒤 기준
        for c in a.get("credits") or []:
            if credit_blank_publisher(c):
                warns.append({"scope": labels[i], "quote": c[:40], "kind": "출처 발행처",
                              "message": "출처 줄의 발행처가 비어 보입니다(도메인 표기만 있음). 발행처 이름을 확인하세요", "fix": None})
    for i, a in enumerate(draft["articles"]):        # 숫자 표기 깨짐(2026-12-06): 범위 안 한정어('50~약 100개'), 한정어가 영문 단위 앞('25 미만 seconds')
        figs = [(["articles", i, "key_figures", j, "value"], f) for j, f in enumerate(a.get("key_figures") or [])]
        if a.get("figure"):
            figs.append((["articles", i, "figure", "value"], a["figure"]))
        for target, f in figs:
            v = f.get("value") or ""
            new = fix_broken_number(v)
            if new != v:
                warns.append({"scope": labels[i], "quote": v, "kind": "숫자 표기",
                              "message": "수치 표기가 깨져 있음(한정어 위치·단위)", "fix": {"target": target, "old": v, "new": new}})
    for j, m_ in enumerate(draft.get("more") or []):
        if credit_blank_publisher(m_.get("credit") or ""):
            warns.append({"scope": f"F{j + 1}", "quote": (m_.get("credit") or "")[:40], "kind": "출처 발행처",
                          "message": "출처 줄의 발행처가 비어 보입니다(도메인 표기만 있음). 발행처 이름을 확인하세요", "fix": None})
    all_src, all_pairs = "", []
    for i, a in enumerate(draft["articles"]):
        ev = events_by_id[a["event_id"]]
        pairs = [(e, evidence_text(e, records)) for e in a["evidence_ids"]]
        all_pairs += pairs
        src = _source_text(ev, records)
        all_src += "\n" + src
        for path, text in article_fields(a):
            warns += number_warnings(text, pairs, ["articles", i, *path], labels[i])
            warns += company_warnings(text, src, labels[i], al)
        for k_i, k in enumerate(a.get("key_figures") or []):
            warns += number_warnings(k["value"], pairs, ["articles", i, "key_figures", k_i, "value"], labels[i], figure=True)
            warns += company_warnings(k["label"], src, labels[i], al)
        if a.get("figure"):
            warns += number_warnings(a["figure"]["value"], pairs, ["articles", i, "figure", "value"], labels[i], figure=True)
        if a["slot"] == "core" and ev["cap"] == "brief" and not ev["cap_override"]:
            warns.append({"scope": labels[i], "quote": a["title"], "kind": "게재 상한",
                          "message": f"게재 상한 위반: 상한 '단신'({' · '.join(ev['cap_reasons'])})인데 핵심으로 편성됨", "fix": None})
    bg = [e for e in events_by_id.values() if e["slot"] in ("core", "brief") and e.get("score")
          and e["score"]["tiers"]["mtc_area"] == 10]
    if len(bg) > 1:
        warns.append({"scope": "머리부", "quote": "", "kind": "게재 상한", "message": f"게재 상한 위반: 산업 배경 사건이 {len(bg)}건(최대 1건)",
                      "fix": None})
    for j, m in enumerate(draft.get("more") or []):       # 총론·한 방은 더 볼 거리 근거도 인용할 수 있다
        all_pairs += [(e, evidence_text(e, records)) for e in m["evidence_ids"]]
        all_src += "\n" + more_source(m, events_by_id, records)
    for fld in ("issue_title", "summary"):
        warns += number_warnings(draft[fld], all_pairs, [fld], "머리부")
        warns += company_warnings(draft[fld], all_src, "머리부", al)
    p = draft.get("punch")
    if p:
        for fld in ("text", "twist"):
            warns += number_warnings(p[fld], all_pairs, ["punch", fld], "머리부")
            warns += company_warnings(p[fld], all_src, "머리부", al)
    for j, m in enumerate(draft.get("more") or []):
        pairs = [(e, evidence_text(e, records)) for e in m["evidence_ids"]]
        warns += number_warnings(m["line"], pairs, ["more", j, "line"], f"F{j + 1}")
        warns += company_warnings(m["line"], more_source(m, events_by_id, records), f"F{j + 1}", al)
    total = body_total(draft)
    if total > cfg["issue_body_max"]:
        warns.append({"scope": "머리부", "quote": "", "kind": "글자 수",
                      "message": f"본문 합계 {total:,}자 > 한도 {cfg['issue_body_max']:,}자", "fix": None})
    return warns


def number_ids(warns):
    for i, w in enumerate(warns, 1):
        w["id"] = f"E{i}"
    return warns


# 가상·견본 데이터 차단(v4.7, 설계서 9.7·9.2 ③) --------------------------------------------
# 실제 발간물에는 견본 표시, 가상 인물, 가려 쓴 회사 이름, 자리 표시 글자가 절대 들어가면 안 된다.
# '가상 계측'·'샘플링 검사'처럼 제조 용어로 쓰이는 말은 걸리지 않게 낱말을 좁혀 둔다.
PLACEHOLDER_PATTERNS = [
    (re.compile(r"견본"), "견본 표시"),
    (re.compile(r"레이아웃\s*확인용|가상\s*(?:데이터|내용|회사|기업|인물|사례)|더미\s*데이터|예시\s*데이터|테스트\s*데이터"), "가상 데이터 표시"),
    (re.compile(r"홍길동|김철수|이영희|아무개"), "가상 인물"),
    (re.compile(r"(?i)\blorem\b|\bipsum\b|\bplaceholder\b|\bdummy\b|\bTODO\b|\bTBD\b|\bFIXME\b"), "자리 표시 글자"),
    (re.compile(r"XXX|○○|OOO|△△|＊＊＊"), "자리 표시 글자"),
    (re.compile(r"(?:설비사|장비사|칩메이커|파운드리|메모리|솔루션|로봇|반도체|경쟁|소재|부품)?\s*(?:기업|회사|업체|경쟁사|설비사|장비사|칩메이커|솔루션사)\s?[A-Z](?![A-Za-z0-9])"),
     "가려 쓴 회사 이름"),
]


def placeholder_fields(draft):
    """검사할 모든 글 칸: [(위치 이름, 텍스트)]. 머리부·기사(제목·한 줄 핵심·요점·본문·MTC AX Insight·수치·출처·검색어)·더 볼 거리·용어."""
    out = [("헤드라인", draft.get("issue_title") or ""), ("한 줄 요약", draft.get("summary") or "")]
    p = draft.get("punch")
    if p:
        out += [("이번 주 한 방", " ".join(str(p.get(k) or "") for k in ("big", "text", "twist")))]
    labels = {i: lab for lab, i in article_labels(draft).items()}
    for i, a in enumerate(draft.get("articles") or []):
        lab = labels.get(i, f"기사{i + 1}")
        out += [(lab, t) for _, t in article_fields(a)]
        for k in list(a.get("key_figures") or []) + ([a["figure"]] if a.get("figure") else []):
            out.append((lab, " ".join(str(k.get(x) or "") for x in ("value", "label"))))
        out += [(f"{lab} 출처", c) for c in a.get("credits") or []]
        out += [(f"{lab} 검색어", t) for t in a.get("search_terms") or []]
        if a.get("image"):
            out.append((lab, a["image"].get("caption") or ""))
    for j, m in enumerate(draft.get("more") or [], 1):
        out += [(f"F{j}", m.get("line") or ""), (f"F{j} 출처", m.get("credit") or "")]
    out += [("용어", f"{g.get('term', '')} {g.get('meaning', '')}") for g in draft.get("glossary") or []]
    return out


def placeholder_hits(draft, extra_text=None):
    """가상·견본 데이터 흔적. 반환: [{"scope", "quote", "kind"}]. extra_text(완성된 텍스트본 등)도 함께 본다."""
    fields = placeholder_fields(draft) + ([("발송본", extra_text)] if extra_text else [])
    hits, seen = [], set()
    for scope, text in fields:
        for pat, kind in PLACEHOLDER_PATTERNS:
            for m in pat.finditer(text or ""):
                q = m.group(0).strip()
                if (scope, q) in seen:
                    continue
                seen.add((scope, q))
                hits.append({"scope": scope, "quote": q, "kind": kind})
    return hits
