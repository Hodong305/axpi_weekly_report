"""S8 발송본 생성(설계서 9.8): 외부 스크립트·원격 이미지·링크가 없는 정적 HTML과 텍스트본.
HTML은 internal/templates/newsletter.html(표 기반, 인라인 스타일, 최대 폭 680px)을 작은 치환기로 채우고, 색은 templates/themes.yaml의
테마(A|B|C)에서 가져온다. 구조는 하나이고 색만 다르다. 의존성 없음.
템플릿 문법: {{키}}(HTML 이스케이프 치환), {{{키}}}(코드가 만든 HTML 그대로), <!--IF 키-->…<!--END 키-->(값이 참일 때), <!--LOOP 키-->…<!--END 키-->(목록 반복)."""
import base64
import copy
import html
import io
import re
from email.message import EmailMessage
from datetime import date, timedelta
from pathlib import Path

import yaml
from PIL import Image

from collector.ref import is_missed

from .checks import strip_urls
from .draft import POINT_LABELS, TOPIC_LABEL, fix_credit_publisher
from .glossary import annotate, gloss_fields

TEMPLATE_DIR = Path(__file__).resolve().parent / "templates"
TEMPLATE = TEMPLATE_DIR / "newsletter.html"
LABEL_CODE = {v: k for k, v in {"T1": "칩메이커", "T2": "설비사", "T3": "제조 AI 솔루션", "T4": "Physical AI", "B": "기반기술 전이 사례"}.items()}
LABEL_CODE["제조 솔루션"] = "T3"      # 2026-12-07 이전 원고(제조 솔루션 표기)도 읽는다
LABEL_CODE["장비사"] = "T2"      # 2026-12-03 이전 원고(장비사 표기)도 읽는다
TOPIC_CODE = {"T1_CHIPMAKER": "T1", "T2_EQUIPMENT": "T2", "T3_SOLUTION": "T3", "T4_PHYSICAL_AI": "T4", "B": "B"}
TOPIC_ICON = {"T1": "🏭", "T2": "⚙️", "T3": "📊", "T4": "🤖", "B": "🧪"}
TOPIC_NAME = {"T1": "칩메이커", "T2": "설비사", "T3": "제조 AI 솔루션", "T4": "Physical AI", "B": "기반기술 전이 사례"}
GLOSS_STYLE = "color:#7a8597;font-size:12.5px;"
SEMAFORM_LABELS = {"what": "사실 · 무슨 일", "how_much": "사실 · 얼마나", "why": "해석 · 왜 중요", "scope": "해석 · 근거와 한계"}


def load_themes():
    return yaml.safe_load((TEMPLATE_DIR / "themes.yaml").read_text(encoding="utf-8"))


def _s(text):
    """URL·도메인 문자열이 남지 않도록 한 번 더 거른다."""
    return strip_urls(str(text))[0]


def period_text(window_start, window_end_exclusive):
    s = date.fromisoformat(window_start[:10])
    e = date.fromisoformat(window_end_exclusive[:10]) - timedelta(days=1)
    return f"{s.isoformat()} ~ {e.isoformat()}"


def period_short(window_start, window_end_exclusive):
    s = date.fromisoformat(window_start[:10])
    e = date.fromisoformat(window_end_exclusive[:10]) - timedelta(days=1)
    return f"{s.month}.{s.day} ~ {e.month}.{e.day}"


def period_compact(period):
    """S6 노란 띠의 대상 기간: '2026-11-15 ~ 2026-11-21' → '2026-11-15 ~ 11-21'(해가 바뀌면 끝 날짜에도 연도를 남긴다)."""
    a, sep, b = str(period).partition(" ~ ")
    if sep and a[:4] == b[:4] and len(b) == 10:
        return f"{a} ~ {b[5:]}"
    return str(period)


# 치환기 ------------------------------------------------------------------------

_BLOCK = re.compile(r"<!--(IF|LOOP) (\w+)-->(.*?)<!--END \2-->", re.S)
_RAW = re.compile(r"\{\{\{(\w+)\}\}\}")
_VAR = re.compile(r"\{\{(\w+)\}\}")


def fill(template, ctx):
    def block(m):
        kind, name, inner = m.groups()
        v = ctx.get(name)
        if kind == "IF":
            return fill(inner, ctx) if v else ""
        return "".join(fill(inner, {**ctx, **item}) for item in (v or []))
    out = _BLOCK.sub(block, template)
    out = _RAW.sub(lambda m: str(ctx.get(m.group(1), "")), out)
    return _VAR.sub(lambda m: html.escape(_s(ctx.get(m.group(1), "")), quote=True), out)


_DATA_URI = re.compile(r"data:image/(?:jpeg|png);base64,[A-Za-z0-9+/=]+")
_IMG = re.compile(r"<img\b[^>]*>", re.I)
_IMG_SRC = re.compile(r'\bsrc="(cid:[^"]+|data:image/(?:jpeg|png);base64,[A-Za-z0-9+/=]+)"')


_ANCHOR_LINK = re.compile(r'<a href="#(?:art-\d{2}|briefing|top|radar|radar-all)"[^>]*>|<a name="(?:art-\d{2}|briefing|top|radar|radar-all)"[^>]*>', re.I)   # 브리핑 번호 → 기사, 기사 끝 RETURN → 브리핑(같은 문서 안)
_SOURCE_LINK = re.compile(r'<a href="https?://[^"<>\s]+" class="src"[^>]*>', re.I)       # 출처 원문 링크(source_links를 켰을 때만)


def verify_static(doc, allow_source_links=False):
    """외부 스크립트·원격 이미지·링크 금지. 이미지는 cid: 또는 data: 주소로 내장된 것만 허용한다(base64 안에는 어떤 글자열이든 우연히 나올 수 있어 검사에서 뺀다).
    예외: 같은 문서 안 링크(브리핑 → 기사 #art-NN, 기사 → 브리핑 #briefing)는 늘 허용하고, 출처 원문 링크(class="src")는 allow_source_links일 때만 허용한다(설정 newsletter_source_links)."""
    doc = _ANCHOR_LINK.sub("", doc)
    if allow_source_links:
        doc = _SOURCE_LINK.sub("", doc)
    for tag in _IMG.findall(doc):
        if not _IMG_SRC.search(tag):
            raise ValueError(f"발송본의 이미지는 cid: 또는 data: 로 내장된 것만 허용됩니다: {tag[:60]}")
    low = _DATA_URI.sub("data:", doc).lower()
    low = _IMG.sub("", low)      # <img> 태그는 위에서 검사했다
    for bad in ("http", "<a ", "<script", "<link", "<iframe", "@import", "url("):
        if bad in low:
            raise ValueError(f"발송본에 허용되지 않는 요소가 있습니다: {bad}")


def prepare_image(data, max_kb, width=624):
    """발송본용 이미지: 표시 폭(624px)보다 넓으면 줄이고, 파일 크기가 max_kb 이하가 되도록 품질·크기를 낮춘다. 반환: (바이트, mime, 가로, 세로)"""
    im = Image.open(io.BytesIO(data))
    im.load()
    if im.width > width:
        im = im.resize((width, max(1, round(im.height * width / im.width))), Image.LANCZOS)
    if im.mode != "RGB":
        im = im.convert("RGBA")
        bg = Image.new("RGB", im.size, (255, 255, 255))
        bg.paste(im, mask=im.split()[-1])
        im = bg
    limit, q = max_kb * 1024, 82
    while True:
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=q, optimize=True)
        if buf.tell() <= limit or (q <= 40 and im.width <= 200):
            return buf.getvalue(), "image/jpeg", im.width, im.height
        if q > 40:
            q -= 8
        else:
            im = im.resize((max(1, round(im.width * 0.85)), max(1, round(im.height * 0.85))), Image.LANCZOS)


# 내용 -------------------------------------------------------------------------

B3_NAME = {"T1": "칩메이커", "T2": "설비사", "T3": "제조 AI 솔루션", "T4": "Physical AI", "B": "기반기술"}
B3_NUM = {"T1": "01", "T2": "02", "T3": "03", "T4": "04", "B": "+"}


def number_marker(theme, code):
    """B3 꼭지 표식: 번호 배지(01~04, 기반기술은 +) + 꼭지 이름. 이모지 대신 색 표식을 쓴다."""
    fg, _ = theme["topic"][code]
    return (f'<span style="display:inline-block;background:{fg};color:#ffffff;font-size:11px;font-weight:bold;padding:2px 6px;border-radius:4px;">'
            f'{B3_NUM[code]}</span>&nbsp;<span style="font-size:12px;font-weight:bold;color:{fg};">{B3_NAME[code]}</span>')


def card_codes(a):
    """기사에 붙는 분야 카드 코드: 칩메이커(T1)가 있으면 항상 맨 앞, 그다음 주 분야, 보조 분야(T1 → T4 순, 2026-12-28).
    레이더 입력에서 칩메이커로 확정한 기사(chipmaker: true)에도 칩메이커 카드를 붙인다."""
    subs = sorted(TOPIC_CODE[t] for t in a.get("sub_topics") or [] if t in TOPIC_CODE)
    codes = [LABEL_CODE.get((a.get("tags") or [""])[0], "B")] + subs + (["T1"] if a.get("chipmaker") is True else [])
    return sorted(dict.fromkeys(codes), key=lambda c: c != "T1")


def topic_cards(a, accent, ink):
    """S6 분야 카드(9.8): 주 분야 카드 + 보조 분야 카드. 모두 같은 모양(검정 바탕·강조색 글자)."""
    seen = card_codes(a)
    return "&nbsp;".join(f'<span style="display:inline-block;background:{ink};color:{accent};font-size:11.5px;font-weight:900;'
                         f'letter-spacing:0.5px;padding:3px 8px;">{B3_NAME[c]}</span>' for c in seen)


def topic_pill(theme, code):
    """v4.7 꼭지 표식: 꼭지 색 바탕의 작은 이름표(이모지·번호 없음)."""
    fg, bg = theme["topic"][code]
    return (f'<span style="display:inline-block;background:{bg};color:{fg};font-size:11.5px;font-weight:bold;padding:2px 8px;'
            f'border-radius:999px;">{B3_NAME[code]}</span>')



def read_minutes(draft, show_body, cpm):
    """읽는 시간(분, 반올림, 최소 1)과 30초 브리핑(헤드라인 + 한 줄 핵심·단신 제목)을 읽는 시간(초, 10초 단위)."""
    arts = draft.get("articles") or []
    full = len(draft.get("issue_title", "")) + len(draft.get("summary", ""))
    p = draft.get("punch")
    full += len(p["text"]) + len(p["twist"]) if p else 0
    for a in arts:
        full += len(a["title"]) + len(a.get("deck") or "") + sum(len(x) for x in (a.get("points") or {}).values())
        full += len(a.get("watch") or "") + (len(a["body"]) if (show_body or a["slot"] != "core") else 0)
    full += sum(len(m["line"]) for m in draft.get("more") or [])
    skim = len(draft.get("issue_title", "")) + sum(len(a.get("deck") or a["title"]) for a in arts)
    return max(1, round(full / cpm)), max(10, round(skim / cpm * 60 / 10) * 10)


_NUM_QUAL = re.compile(r"^(?:약|최대|최소|무려|단|총|연|월|평균|대략|거의|~|∼|\+)+|(?:이상|이하|초과|미만|가량|정도|여|남짓|\+|~|∼)+$")


def number_key(value):
    """숫자 비교용 값(9.8, 2026-12-03): 공백·쉼표를 지우고 앞뒤 수식어(약·최대·이상·~·+ 등)를 뗀다. '약 100배' → '100배'."""
    v = re.sub(r"[\s,]", "", value or "")
    prev = None
    while prev != v:
        prev, v = v, _NUM_QUAL.sub("", v)
    return v


def same_number(a, b):
    """가장 놀라운 숫자와 타일이 같은 값인지: 수식어를 뗀 값이 같으면 같다."""
    ka, kb = number_key(a), number_key(b)
    return bool(ka) and ka == kb


def value_size(value, big=23):
    """숫자 칸 글씨 크기: 짧은 수치는 크게, '수 시간 → 수 분' 같은 긴 말은 줄여 옆 칸을 침범하지 않게."""
    n = len(value)
    return big if n <= 7 else big - 5 if n <= 10 else big - 8


def pairs(items):
    """2열 격자용: [{"cells": [a, b]}, ...]. 홀수면 마지막 칸은 빈 칸({"filler": True})."""
    rows = []
    for k in range(0, len(items), 2):
        cells = list(items[k:k + 2])
        if len(cells) == 1:
            cells.append({"filler": True})
        rows.append({"cells": [dict(c, filler=c.get("filler", False)) for c in cells]})
    return rows


def chip(theme, code, size="12px"):
    fg, bg = theme["topic"][code]
    return (f'<span style="display:inline-block;background:{bg};color:{fg};font-weight:bold;padding:3px 10px;border-radius:999px;'
            f'font-size:{size};">{TOPIC_ICON[code]} {TOPIC_NAME[code]}</span>')


def _img_src(im, mode):
    if not im:
        return ""
    if mode == "eml":
        return "cid:" + im["cid"]
    return f"data:{im['mime']};base64," + base64.b64encode(im["data"]).decode("ascii")


def _followup(ev):
    led = ev["ledger"] if ev else None
    if led and led["verdict"] == "SAME_WITH_CHANGE" and led.get("issue"):
        return f"{led['issue']} 보도 후속"
    return ""


def missed_docs(records):
    """지난주 놓친 소식(설계서 4.6·9.8)의 {doc_id: 발행일}. 발송본과 미리보기가 같이 쓴다."""
    return {k: r.get("published_date") for k, r in records.items() if is_missed(r)}


MISSED_LABEL = "지난주 주요 소식으로 보완"      # 독자에게 보이는 말. 내부 용어(놓친 소식)는 싣지 않는다


def _missed_note(ev, missed):
    """출처 줄 바로 아래 작은 주석(표기는 독자용으로 순화, 2026-12-28). 사건의 자료가 모두 놓친 소식일 때만 붙인다(이번 주 자료가 하나라도 있으면 이번 주 소식이다)."""
    docs = (ev or {}).get("doc_ids") or []
    if not docs or not missed or any(d not in missed for d in docs):
        return ""
    days = sorted(missed[d] for d in docs if missed[d])
    if not days:
        return MISSED_LABEL
    _, m, d = days[0].split("-")
    return f"{MISSED_LABEL} · {int(m)}월 {int(d)}일 보도"


def name_html(name, accent, theme=None):
    """이름 꾸밈. 테마에 name_em_words가 있으면 끝 N단어(예: Tech Brief)를 name_em_color로, 없으면 이름의 첫 숫자에 강조색을 입힌다(예: FAB4 위클리)."""
    n = (theme or {}).get("name_em_words")
    if n:
        words = name.split(" ")
        if len(words) > n:
            return html.escape(" ".join(words[:-n])) + f' <span style="color:{theme["name_em_color"]};">' + html.escape(" ".join(words[-n:])) + "</span>"
    m = re.search(r"\d+", name)
    if not m:
        return html.escape(name)
    return html.escape(name[:m.start()]) + f'<span style="color:{accent};">{m.group()}</span>' + html.escape(name[m.end():])


def glossed(draft, top=False):
    """첫 등장에 풀이를 붙인 조각들. 반환: {칸 키: [(조각, 풀이 또는 None)]}  (제목·헤드라인·총론에는 붙이지 않는다)"""
    meanings = {g["term"]: g.get("short") or g["meaning"] for g in draft.get("glossary") or [] if g.get("meaning")}
    fields = [(k, _s(t)) for k, t in gloss_fields(draft, top)]
    segs, _ = annotate(fields, meanings)
    return segs


MORE_FIRST_GAP, MORE_GAP = 5, 23      # 더 볼 거리: 분야 이름 아래 첫 항목 5px, 항목 사이 23px(본문 14px·줄 간격 1.65 = 한 줄)
TIP_STYLE = "border-bottom:1px dotted #8a94a6;cursor:help;"
TIPS = {}      # 툴팁에 띄울 글(2026-12-07): {용어: '원래 이름 · 풀이'}. build_all이 이번 호 용어 사전으로 채운다(본문 괄호 풀이·텍스트본은 짧은 뜻 그대로)


def to_html(segs, mode="inline"):
    """mode="inline": 용어 뒤 회색 괄호 풀이. mode="tooltip"(v4.7): 용어에 점선 밑줄을 긋고 마우스를 올리면 풀이가 뜬다(title).
    툴팁은 마우스가 없는 휴대폰·일부 메일 프로그램에서는 보이지 않으므로, 풀이는 '이번 호 용어 사전'에도 늘 싣는다."""
    if mode == "tooltip":
        return "".join(f'<span title="{html.escape(TIPS.get(t) or m, quote=True)}" style="{TIP_STYLE}">{html.escape(t)}</span>' if m else html.escape(t)
                       for t, m in segs)
    return "".join(html.escape(t) + (f'<span style="{GLOSS_STYLE}">({html.escape(m)})</span>' if m else "") for t, m in segs)


def to_plain(segs):
    return "".join(t + (f"({m})" if m else "") for t, m in segs)


# v4.7 B7: 이번 주 판도(칩메이커 레이더 · 팹 지도) ----------------------------------------------------------
# 기사에 area·stage(영역·단계 코드, 지금은 편집자가 원고에 적는다)가 있을 때만 그린다. 회사·칩메이커 여부는 사건 정보에서 가져온다.
AREAS = (("process", "공정 최적화"), ("metrology", "검사·계측"), ("defect", "결함·수율 분석"), ("logistics", "팹 물류"),
         ("maintenance", "설비 보전·순찰"), ("test", "테스트·후공정"))
AREA_FABWIDE = ("fabwide", "팹 전체")
AREA_NAME = dict(AREAS + (AREA_FABWIDE,))


def area_label(area):
    """영역 이름: 기본 코드면 정해 둔 이름, 아니면 원고에 적은 글 그대로(기본 열에 없는 새 영역)."""
    return AREA_NAME.get(area, _s(area).strip())


def area_columns(items):
    """레이더·지도의 열: 기본 열(AREAS, 고정 순서) + 이번 주 기사에만 있는 새 영역(처음 나온 순서) + 팹 전체(맨 끝).
    새 영역은 그 주에만 열로 덧붙인다(빈 열이 쌓이지 않게 다음 주에는 그 주 기사가 있을 때만 다시 나온다)."""
    extra = []
    for x in items:
        if x["area"] not in AREA_NAME and x["area"] not in [k for k, _ in extra]:
            extra.append((x["area"], area_label(x["area"])))
    return AREAS + tuple(extra) + (AREA_FABWIDE,)
STAGES = {"plan": ("계획", "#eceef2", "#3f4652", "발표·계획·연구 소개"), "pilot": ("실증", "#fdecc4", "#7a4b00", "개발·시범·실증 중"),
          "deployed": ("적용", "#d5f3df", "#14532d", "일부 현장 적용"), "scaled": ("확대", "#15803d", "#ffffff", "여러 팹 확대·상시 운영")}


RADAR_BOX = (46, 24)      # 레이더 칸의 번호 배지·단계 꼬리표 공통 상자(가로, 세로 px)


def _box_css(border_css, dims=None):
    """고정 상자 스타일: 테두리 두께를 빼고 글자를 세로 가운데에 둔다(테두리가 굵어도 바깥 크기는 같다)."""
    bw = max([int(x) for x in re.findall(r"(\d+)px solid", border_css)] or [0])
    w, h = dims or RADAR_BOX
    return f"box-sizing:border-box;width:{w}px;height:{h}px;line-height:{h - 2 * bw}px;padding:0;text-align:center;"


def stage_chip(stage, num="", th=None, box=False, dims=None, fsize="12.5px"):
    """단계 꼬리표. 테마의 stage_colors({단계: [바탕, 글자, 테두리, 그라데이션 끝 색(선택)]})가 있으면 그 색을 쓴다(S 계열 흑백·노랑)."""
    lab, bg, fg, _ = STAGES[stage]
    sc = ((th or {}).get("stage_colors") or {}).get(stage)
    border = ""
    grad = ""
    if sc:
        bg, fg = sc[0], sc[1]
        b3 = sc[2] if len(sc) > 2 else ""
        border = (b3[4:] if b3.startswith("css:") else f"border:1px solid {b3};") if b3 else ""   # "css:"로 시작하면 테두리 스타일 그대로
        if len(sc) > 3 and sc[3]:      # 4번째 값이 있으면 왼쪽→오른쪽 그라데이션(그라데이션을 못 그리는 메일 프로그램은 바탕색만)
            grad = f"background-image:linear-gradient(90deg,{sc[0]},{sc[3]});"
    n = f' <span style="font-weight:normal;opacity:.8;">{html.escape(num)}</span>' if num else ""
    size = _box_css(border, dims) + f"font-size:{fsize};" if box else "font-size:11.5px;padding:2px 7px;"
    return (f'<span style="display:inline-block;background:{bg};color:{fg};{size}font-weight:bold;'
            f'border-radius:{(th or {}).get("stage_radius", "5px")};white-space:nowrap;margin:1px 0;{border}{grad}">{lab}{n}</span>')


def num_badge(num, th, size="14px", box=False, dims=None):
    """기사 번호 배지: 이번 주 브리핑의 번호와 같은 색(진한 바탕에 강조색 굵은 숫자), 모서리는 테마 stage_radius(S6은 사각)."""
    ink = th.get("ink", "#111111")
    css = _box_css(f"1px solid {ink}", dims) + f"border:1px solid {ink};" if box else "line-height:1.25;padding:2px 7px;"
    return (f'<span style="display:inline-block;background:{ink};color:{th.get("accent", "#ffd60a")};font-size:{size};'
            f'font-weight:900;{css}border-radius:{th.get("stage_radius", "5px")};white-space:nowrap;'
            f'letter-spacing:-0.3px;">{html.escape(num)}</span>')


def radar_cell(x, th):
    """레이더 칸 하나. 테마 radar_cell로 고른다.
    chip(기본): 단계 꼬리표 안에 번호 / badge(S6): 위에 기사 번호 배지(브리핑 번호와 같은 색), 아래에 단계 꼬리표 /
    stack: 큰 기사 번호 위, 단계 꼬리표 아래 / fill: 칸을 단계 색 타일로 칠하고 기사 번호만 크게."""
    mode = th.get("radar_cell", "chip")
    if mode == "badge":
        return f'<div>{num_badge(x["num"], th, box=True)}</div><div style="margin-top:3px;">{stage_chip(x["stage"], th=th, box=True)}</div>'
    if mode == "stack":
        return (f'<div style="font-size:19px;font-weight:900;line-height:1.05;letter-spacing:-0.5px;color:{th.get("ink", "#111111")};">{html.escape(x["num"])}</div>'
                f'<div style="margin-top:3px;">{stage_chip(x["stage"], th=th)}</div>')
    if mode == "fill":
        lab, bg, fg, _ = STAGES[x["stage"]]
        sc = (th.get("stage_colors") or {}).get(x["stage"])
        border = f"border:1px solid {fg};"
        if sc:
            bg, fg = sc[0], sc[1]
            border = f"border:1px solid {sc[2] if len(sc) > 2 else sc[0]};"
        return (f'<div style="background:{bg};color:{fg};{border}font-size:17px;font-weight:900;line-height:28px;height:28px;'
                f'text-align:center;letter-spacing:-0.3px;">{html.escape(x["num"])}</div>')
    return stage_chip(x["stage"], x["num"], th)


GUIDE_BOX = (34, 18)      # 안내 문구 속 예시 상자(글 높이에 맞춘 작은 크기)


def radar_guide_html(th):
    """레이더 표 위 읽는 법: [01] 기사 번호… / [확대] 가장 앞선 단계… 두 줄. 상자는 칸과 같은 모양을 작게."""
    rows = [(num_badge("01", th, "11.5px", box=True, dims=GUIDE_BOX), "기사 번호(브리핑·본문 번호와 같음)"),
            (stage_chip("scaled", th=th, box=True, dims=GUIDE_BOX, fsize="11px"), "진행 단계: 공개 자료로 확인된 가장 앞선 단계(아래 범례)")]
    trs = "".join(f'<tr><td width="40" valign="middle" style="padding:2px 0;">{b}</td>'
                  f'<td valign="middle" style="padding:2px 0;font-size:12.5px;line-height:18px;color:{th.get("muted", "#777777")};">{html.escape(t)}</td></tr>'
                  for b, t in rows)
    return f'<table role="presentation" cellpadding="0" cellspacing="0" style="margin:4px 0 10px 0;">{trs}</table>'


_CO_SPLIT = re.compile(r"\s*(?:[·,/]|\s및\s|\s&\s)\s*")


def own_display(name, own=None):
    """당사 표기(9.8, 2026-12-03): 이름이 설정 own_company의 이름·별칭이면 표시 이름('당사(삼성전자)'), 아니면 None."""
    if not own or not name:
        return None
    n = name.strip().lower()
    for x in [own.get("name", "")] + list(own.get("aliases") or []) + [own.get("display", "")]:
        x = (x or "").strip().lower()
        if x and (n == x or n.startswith(x + " ")):
            return own.get("display") or own.get("name")
    return None


def radar_row_key(part, ev, comps=None, n_parts=1):
    """누적 레이더의 행 키: 경쟁사 목록 이름(이름·별칭이 맞으면) → 단독 주체면 사건의 경쟁사 이름 → 표기 그대로.
    표시 이름이 주마다 달라도(SK하이닉스·SK hynix) 같은 행에 쌓이게 한다."""
    p = (part or "").strip().lower()
    for c in comps or []:
        for x in [c.get("name", "")] + list(c.get("aliases") or []):
            x = (x or "").strip().lower()
            if x and (p == x or p.startswith(x + " ")):
                return c["name"]
    if n_parts == 1 and ev.get("competitor"):
        return ev["competitor"]
    return part


def overview_items(draft, nums, by_id=None, own=None, comps=None):
    """판도에 쓸 기사: [{num, company, chipmaker, area, stage, own}] (area·stage가 알려진 코드인 것만, 브리핑 번호 순).
    회사는 원고의 company(편집자가 고친 값)가 우선이고, 없으면 사건의 경쟁사 이름 → 주체(subject). 칩메이커 여부도 같은 순서
    (원고의 chipmaker → 경쟁사이거나 분야가 칩메이커인 사건). 회사가 둘 이상(`삼성전자·SK하이닉스`)이면 회사마다 한 행에 같은 칸을 싣고,
    당사(own_company)는 표시 이름 '당사(삼성전자)'로 바꾼다(9.8, 2026-12-03)."""
    out = []
    for i, a in enumerate(draft.get("articles") or []):
        ev = (by_id or {}).get(a.get("event_id")) or {}
        company = a.get("company") or ev.get("competitor") or ev.get("subject") or ""
        chip = a["chipmaker"] if "chipmaker" in a else (bool(ev.get("competitor")) or ev.get("primary_topic") == "T1_CHIPMAKER")
        area = _s(a.get("area") or "").strip()
        if i in nums and area and a.get("stage") in STAGES and company:
            parts = [p for p in _CO_SPLIT.split(_s(company)) if p] or [_s(company)]
            for part in parts:
                mine = own_display(part, own)
                led = ev.get("ledger") or {}
                ekey = led.get("key") if led.get("verdict") not in (None, "NEW") and led.get("key") else a.get("event_id")
                out.append({"num": nums[i], "company": mine or part, "chipmaker": bool(chip), "area": area, "stage": a["stage"],
                            "own": bool(mine), "key": ev.get("competitor") or part, "ekey": ekey or "",
                            "row": "당사" if mine else radar_row_key(part, ev, comps, len(parts))})
    return sorted(out, key=lambda x: x["num"])


RADAR_EMPTY_TEXT = "이번 주 소식지 내에 경쟁사 칩메이커의 제조 AX관련 소식 없음"     # 칩메이커 소식이 0건인 주(9.8, 2026-12-03)


def radar_html(items, th, competitors=(), own_shade=""):
    """칩메이커 레이더: 회사(행) × 영역(열), 칸에는 단계 꼬리표와 브리핑 번호. 당사 행은 맨 첫 행에 고정하고 own_shade 음영(9.8, 2026-12-03).
    칩메이커 소식이 0건인 주에만 행 자리에 '소식 없음' 한 줄을 싣는다. 소식이 있는 주에는 소식 없는 경쟁사를 나열하지 않는다.
    정렬: 머리줄·칸은 가운데(가로·세로), 회사 칸은 왼쪽·세로 가운데, 줄 높이는 같게(40px)."""
    by_co = {}
    for it in items:
        if it["chipmaker"]:
            by_co.setdefault(it["company"], {}).setdefault(it["area"], []).append(it)
    own_names = {it["company"] for it in items if it.get("own")}
    rows = sorted(by_co.items(), key=lambda kv: kv[0] not in own_names)      # 당사 먼저(나머지는 처음 나온 순서 그대로)
    cols = area_columns([x for x in items if x["chipmaker"]])
    b = th.get("ov_grid", th["card_border"])
    cell = f"border:1px solid {b};vertical-align:middle;word-break:keep-all;"
    head = "".join(f'<td align="center" height="40" style="{cell}text-align:center;padding:4px 3px;font-size:11.5px;font-weight:bold;line-height:1.3;'
                   f'color:{th["ink"]};background:{th["soft"]};">{html.escape(n)}</td>' for _, n in cols)
    body = ""
    if not rows:      # 칩메이커 소식이 없는 주도 같은 형식: 머리줄(회사 + 기본 7열)은 두고 행 자리에 한 줄. 경쟁사 이름은 나열하지 않는다
        body = (f'<tr><td colspan="{len(cols) + 1}" align="center" height="40" style="{cell}text-align:center;padding:10px;font-size:13px;'
                f'font-weight:bold;color:{th.get("muted", "#777777")};">{html.escape(RADAR_EMPTY_TEXT)}</td></tr>')
    for name, cells in rows:
        bg = f"background:{own_shade};" if (own_shade and name in own_names) else ""
        tds = "".join(f'<td align="center" height="40" style="{cell}{bg}text-align:center;padding:6px 3px;">'
                      + ("<br>" if th.get("radar_cell", "chip") == "chip" else '<div style="height:8px;"></div>').join(radar_cell(x, th) for x in cells.get(k, []))
                      + "</td>" for k, _ in cols)
        body += (f'<tr><td align="left" height="40" style="{cell}{bg}text-align:left;padding:4px 10px;font-size:13px;font-weight:800;line-height:1.3;">'
                 f'{html.escape(name)}</td>{tds}</tr>')
    return (f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;table-layout:fixed;">'
            f'<tr><td width="112" align="left" height="40" style="{cell}text-align:left;padding:4px 10px;font-size:11.5px;font-weight:bold;'
            f'color:{th.get("muted", "#777777")};background:{th["soft"]};">회사</td>{head}</tr>{body}</table>')


# 누적 경쟁사 레이더(9.8, 2026-12-06 확정, 테마 radar_style: cumulative) --------------------------------------
# 지난 호들의 레이더 값(ledger/radar.jsonl)과 이번 주 기사를 합쳐 회사 × 영역 칸마다 단계별 소식 수를 '단계 기둥'으로 쌓는다.
# 같은 사건(대장 event_key)·회사·영역·단계는 한 번만 센다(재보도는 건수를 늘리지 않는다). 이번 주 기사는 해당 단계 기둥 맨 위 사각형에
# 붉은 테를 두르고 그 위에 기사 번호 배지(브리핑 번호와 같은 모양 + 붉은 테, 누르면 기사로)를 단다.
RADAR_FILL = {"plan": ("#ffffff", "#111111"), "pilot": ("#cfcfcf", "#cfcfcf"), "deployed": ("#ffd60a", "#d9b400"), "scaled": ("#111111", "#111111")}
RADAR_HIT = "#e0201b"
RADAR_SQ = 9                  # 기둥 사각형 한 변(px). 합계 줄은 7px


def radar_entries(items, week):
    """이번 주 레이더 칸(칩메이커만)을 누적 대장 항목으로: {issue_week, event_key, row, company, own, area, stage, num}."""
    return [{"issue_week": week, "event_key": x.get("ekey") or "", "row": x["row"], "company": x["company"], "own": bool(x.get("own")),
             "area": x["area"], "stage": x["stage"], "num": x["num"]} for x in items if x["chipmaker"]]


def _iso_span(first, last):
    """'2026-W48'~'2026-W52' 사이 주 수(양 끝 포함)."""
    def monday(w):
        y, n = w.split("-W")
        return date.fromisocalendar(int(y), int(n), 1)
    return max(1, (monday(last) - monday(first)).days // 7 + 1)


def radar_cumulate(history, items, week, keys=None):
    """누적 레이더 자료. history: 지난 호 항목(이번 주 항목은 무시하고 items로 다시 만든다 → 같은 호를 다시 그려도 같다).
    keys(고정 레이더 회사, 2026-12-14)가 있으면 그 행만 만든다(건수·영역 열도 그 회사만). 대장에는 모든 칩메이커 칸이 그대로 쌓인다.
    반환: {rows: [{row, name, own, now, cells: {area: {counts: [4], hits: {stage: [번호]}}}}], total, weeks, areas}"""
    past = [e for e in history or [] if e.get("issue_week") != week and e.get("stage") in STAGES and e.get("area")]
    now = radar_entries(items, week)
    seen, rows = set(), {}
    order = []

    def row_of(e):
        r = rows.get(e["row"])
        if r is None:
            r = rows[e["row"]] = {"row": e["row"], "name": e["company"], "own": bool(e.get("own")), "now": False, "cells": {}}
            order.append(e["row"])
        return r

    weeks = _iso_span(min([e["issue_week"] for e in past] + [week]), week)
    if keys is not None:
        past, now = [e for e in past if e["row"] in keys], [e for e in now if e["row"] in keys]
    for e in sorted(past, key=lambda x: x["issue_week"]) + now:
        r = row_of(e)
        r["name"] = e["company"] or r["name"]            # 표시 이름은 가장 최근 것
        r["own"] = r["own"] or bool(e.get("own"))
        cell = r["cells"].setdefault(e["area"], {"counts": [0, 0, 0, 0], "hits": {}})
        key = (e.get("event_key") or f"{e['issue_week']}-{e.get('num')}", e["row"], e["area"], e["stage"])
        if key not in seen:                               # 같은 사건·회사·영역·단계는 한 번만(재보도)
            seen.add(key)
            cell["counts"][list(STAGES).index(e["stage"])] += 1
        if e["issue_week"] == week:
            r["now"] = True
            cell["hits"].setdefault(e["stage"], []).append(e["num"])
    areas = area_columns([{"area": a} for r in rows.values() for a in r["cells"]])
    return {"rows": [rows[k] for k in order], "total": len(seen), "weeks": weeks, "areas": areas}


RADAR_COL = 14                # 단계 기둥 한 칸의 폭(px). 모든 칸·합계 줄이 같은 폭이라 가운데 정렬 위치가 같다. 기사 번호 배지(두 자리, 약 13px)보다 넓어야 한다
RADAR_GAP = 3                 # 기둥(단계) 사이 틈(px). x축도 이 틈에서 끊겨 단계마다 따로 그어진다(2026-12-07)
RADAR_BARS_W = 4 * RADAR_COL + 3 * RADAR_GAP      # 기둥 묶음 폭(65px). 본문 폭 620px에서 칸 하나가 72px라 칸 안에 들어간다


RADAR_CELL_W = RADAR_BARS_W + 4 + 2         # 기둥 묶음 폭 + 칸 안쪽 여백(좌우 2px씩) + 칸 테두리(1px씩) = 칸이 줄어들 수 있는 가장 좁은 폭
RADAR_FIRST_W = 112                                # 회사 칸 폭
RADAR_TABLE_MIN = RADAR_FIRST_W + 7 * RADAR_CELL_W   # 표가 줄어들 수 있는 가장 좁은 폭(px)


def _px(w, h, bg, border, inner="&nbsp;"):
    """메일(Outlook 포함)에서도 크기가 지켜지는 작은 칸: 표 칸(td)에 폭·높이·바탕·테두리를 준다(span·div 상자는 Outlook이 무시한다)."""
    return (f'<table role="presentation" cellpadding="0" cellspacing="0" align="center" style="border-collapse:collapse;margin:0 auto;"><tr>'
            f'<td width="{w}" height="{h}" bgcolor="{bg}" style="width:{w}px;height:{h}px;background:{bg};border:{border};'
            f'padding:0;font-size:1px;line-height:1px;mso-line-height-rule:exactly;">{inner}</td></tr></table>')


def radar_badge(num, link=True):
    """누적 레이더의 이번 주 기사 번호: 브리핑 번호와 같은 모양(검정 바탕·노랑 숫자) + 붉은 테, 누르면 기사로. 표 칸이라 메일에서도 상자가 유지된다."""
    n = html.escape(num)
    return (f'<table role="presentation" cellpadding="0" cellspacing="0" align="center" style="border-collapse:collapse;margin:0 auto;"><tr>'
            f'<td bgcolor="#111111" align="center" style="background:#111111;border:2px solid {RADAR_HIT};padding:0;font-size:9px;line-height:11px;'
            f'font-weight:900;letter-spacing:-0.3px;white-space:nowrap;color:#ffd60a;">'
            + (f'<a href="#art-{n}" style="color:#ffd60a;text-decoration:none;">{n}</a>' if link else n) + '</td></tr></table>')


def radar_bars(counts, hits=None, small=False):
    """단계 기둥: 계획·실증·적용·확대 네 기둥에 소식 하나당 사각형 하나. hits(단계 → 이번 주 번호): 그 기둥 맨 위 사각형에 붉은 테, 위에 번호.
    전부 표 칸으로 그린다(메일 안전). 기둥 폭은 모든 칸에서 같고(RADAR_COL), 밑줄은 1px 하나로 통일한다."""
    hits = hits or {}
    sz = 7 if small else RADAR_SQ
    cols = ""
    for j, s in enumerate(STAGES):
        bg, bd = RADAR_FILL[s]
        bd = "#111111" if s == "plan" else bd
        c, hit = counts[j], hits.get(s) or []
        stack = "".join(f'<tr><td align="center" style="padding:0 0 1px 0;">{radar_badge(n)}</td></tr>' for n in hit)
        for k in range(c):                                 # 위에서 아래로: 맨 위 len(hit)개가 이번 주
            border = f"2px solid {RADAR_HIT}" if k < len(hit) else f"1px solid {bd}"
            w = sz - 2 if k < len(hit) else sz                # 붉은 테(2px)도 바깥 크기는 같게
            stack += f'<tr><td align="center" style="padding:1px 0 0 0;">{_px(w, w, bg, border)}</td></tr>'
        cols += (f'<td width="{RADAR_COL}" valign="bottom" align="center" style="width:{RADAR_COL}px;padding:0;vertical-align:bottom;">'
                 f'<table role="presentation" cellpadding="0" cellspacing="0" align="center" style="border-collapse:collapse;margin:0 auto;">{stack}</table></td>')
        if j < 3:
            cols += f'<td width="{RADAR_GAP}" style="width:{RADAR_GAP}px;padding:0;font-size:1px;line-height:1px;">&nbsp;</td>'
    # x축(2026-12-07): 이어진 한 줄이 아니라 단계(기둥)마다 따로 긋는다. 기둥 칸 아래만 1px 선, 틈 칸은 비워 둔다.
    axis = "".join((f'<td width="{RADAR_COL}" height="1" bgcolor="#111111" style="width:{RADAR_COL}px;height:1px;background:#111111;padding:0;'
                    f'font-size:1px;line-height:1px;mso-line-height-rule:exactly;">&nbsp;</td>') if k % 2 == 0 else
                   f'<td width="{RADAR_GAP}" height="1" style="width:{RADAR_GAP}px;height:1px;padding:0;font-size:1px;line-height:1px;">&nbsp;</td>'
                   for k in range(7))
    base = (f'<tr><td colspan="7" height="2" style="height:2px;padding:0;font-size:1px;line-height:1px;">&nbsp;</td></tr><tr>{axis}</tr>')
    return (f'<table role="presentation" cellpadding="0" cellspacing="0" align="center" width="{RADAR_BARS_W}" '
            f'style="border-collapse:collapse;margin:0 auto;width:{RADAR_BARS_W}px;table-layout:fixed;"><tr>{cols}</tr>{base}</table>')


def _legend_box(bg, border):
    return (f'<td width="10" height="10" bgcolor="{bg}" style="width:10px;height:10px;background:{bg};border:{border};padding:0;'
            f'font-size:1px;line-height:1px;">&nbsp;</td>')


# 고정 레이더의 회사 구분(2026-12-14): 회사 이름 칸만 옅게 칠한다. (이름 칸 색, 범례 상자 테두리, 범례 말)
RADAR_TYPES = {"memory": ("#e6effa", "#8fa8c4", "메모리"), "foundry": ("#e9f3e1", "#9bb586", "파운드리")}


def radar_legend_html(types=()):
    """누적 레이더 범례(표 위 오른쪽, 2026-12-14): 윗줄 회사 구분(types가 있을 때), 아랫줄 단계 색 | 이번 주 번호 배지.
    색 상자는 표 칸이라 Outlook에서도 보인다(span 상자는 글씨만 남는다)."""
    txt = 'style="font-size:11px;color:#777777;padding:0 10px 0 3px;white-space:nowrap;"'
    kinds = "".join(_legend_box(RADAR_TYPES[t][0], f"1px solid {RADAR_TYPES[t][1]}") + f"<td {txt}>{RADAR_TYPES[t][2]}</td>" for t in types)
    stages = "".join(_legend_box(RADAR_FILL[s][0], f"1px solid {'#111111' if s == 'plan' else RADAR_FILL[s][1]}") + f'<td {txt}>{STAGES[s][0]}</td>'
                     for s in STAGES)
    week = (f'<td style="font-size:11px;color:#cccccc;padding:0 10px 0 0;">|</td><td style="padding:0;">{radar_badge("04", link=False)}</td>'
            '<td style="font-size:11px;color:#777777;padding:0 0 0 3px;white-space:nowrap;">이번 주 소식 (번호를 누르면 기사로)</td>')
    tbl = lambda r: f'<table role="presentation" cellpadding="0" cellspacing="0" align="right" style="border-collapse:separate;"><tr>{r}</tr></table>'
    top = f'<tr><td align="right" style="padding:0 0 5px 0;">{tbl(kinds)}</td></tr>' if kinds else ""
    return (f'<table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="margin:0 0 6px 0;">'
            f'{top}<tr><td align="right">{tbl(stages + week)}</td></tr></table>')


def radar_sub_text(cum):
    return f"지난 {cum['weeks']}주간 누적 · 중복 제거한 소식 {cum['total']}건 · 기둥은 계획·실증·적용·확대 순, 높을수록 그 단계 소식이 많음"


def radar_table_html(cum, th, rows, own_shade="", full=False):
    """누적 레이더 표: 회사 × 영역 칸마다 단계 기둥. 맨 아래 '경쟁사 합계(당사 제외)'는 그 표에 보이는 경쟁사 행의 합
    (본문: 이번 주 소식이 있는 경쟁사, 전체 보기: 모든 경쟁사)."""
    b = th.get("ov_grid", th["card_border"])
    cell = f"border:1px solid {b};vertical-align:middle;word-break:keep-all;"
    cols = cum["areas"]
    head = "".join(f'<td align="center" height="36" style="{cell}text-align:center;padding:4px 3px;font-size:11.5px;font-weight:bold;line-height:1.3;'
                   f'color:{th["ink"]};background:{th["soft"]};">{html.escape(n)}</td>' for _, n in cols)

    def tr(r):
        bg = f"background:{own_shade};" if (own_shade and r["own"]) else ""
        h = 62 if r["cells"] else 30                         # 누적 소식이 없는 회사(전체 보기)는 낮은 줄
        tds = "".join(f'<td align="center" valign="bottom" height="{h}" style="{cell}{bg}text-align:center;padding:3px 2px 6px 2px;vertical-align:bottom;">'
                      + (radar_bars(r["cells"][k]["counts"], r["cells"][k]["hits"]) if k in r["cells"] else "") + "</td>" for k, _ in cols)
        kind = RADAR_TYPES.get(r.get("type")) if not r["own"] else None
        name_bg = f"background:{kind[0]};" if kind else bg
        attr = f' bgcolor="{kind[0]}"' if kind else ""
        return (f'<tr><td align="left"{attr} style="{cell}{name_bg}text-align:left;padding:4px 10px;font-size:13px;font-weight:800;line-height:1.3;">'
                f'{html.escape(r["name"])}</td>{tds}</tr>')

    body = "".join(tr(r) for r in rows)      # 2026-12-14: '이번 주 소식 없는 경쟁사' 구분 줄은 두지 않는다
    tot = []
    for k, _ in cols:                                    # 합계 = 이 표에 보이는 경쟁사 행의 합(본문은 위 행만, 전체 보기는 모든 경쟁사)
        t = [0, 0, 0, 0]
        for r in rows:
            if not r["own"] and k in r["cells"]:
                t = [x + y for x, y in zip(t, r["cells"][k]["counts"])]
        tot.append(t)
    scope = "당사 제외 · 전체 경쟁사" if full else "당사 제외 · 위 경쟁사"
    foot = (f'<tr><td style="{cell}padding:4px 10px;font-size:11px;font-weight:900;background:{th["soft"]};line-height:1.35;">경쟁사 합계<br>'
            f'<span style="font-weight:600;color:{th.get("muted", "#777777")};font-size:10px;">{scope}</span></td>'
            + "".join(f'<td align="center" valign="bottom" style="{cell}padding:4px 2px 6px 2px;background:{th["soft"]};vertical-align:bottom;">'
                      + (radar_bars(t, small=True) if sum(t) else "") + "</td>" for t in tot) + "</tr>")
    # 창이 좁아져 본문이 줄어도 기둥이 칸 밖으로 삐져나오지 않도록(2026-12-07, 맨 오른쪽 열 가로 축이 칸을 벗어나던 문제):
    # 표는 본문 폭을 따라 줄어들되 기둥 묶음이 들어가는 가장 좁은 폭(RADAR_TABLE_MIN) 밑으로는 줄지 않고, 그보다 좁은 창에서는 감싼 상자가 스크롤한다.
    return (f'<div style="overflow-x:auto;max-width:100%;">'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
            f'style="border-collapse:collapse;table-layout:fixed;min-width:{RADAR_TABLE_MIN}px;">'
            f'<tr><td width="{RADAR_FIRST_W}" align="left" style="{cell}text-align:left;padding:4px 10px;font-size:11.5px;font-weight:bold;'
            f'color:{th.get("muted", "#777777")};background:{th["soft"]};">회사</td>{head}</tr>{body}{foot}</table></div>')


def radar_link_button(text, href):
    return (f'<table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="margin-top:8px;"><tr><td align="right">'
            f'<a href="{href}" style="display:inline-block;background:#111111;color:#ffd60a;font-size:11.5px;font-weight:900;padding:3px 9px;'
            f'text-decoration:none;">{html.escape(text)}</a></td></tr></table>')


def radar_row_keys(fixed):
    """고정 레이더 설정(radar_rows: {memory: [...], foundry: [...]})의 행 키를 순서대로. 없으면 None."""
    return [k for names in fixed.values() for k in names] if fixed else None


def radar_ordered_rows(cum, fixed=None, own_label="당사"):
    """누적 레이더의 행 순서(9.8, 2026-12-14). fixed(설정 radar_rows: 구분 → 회사 이름, '당사' 포함)가 있으면 그 회사를 그 순서로
    항상 모두 보인다(소식이 없어도 빈 줄, 별첨 '전체 보기' 없음). 각 행에 type(memory·foundry)을 붙인다.
    반환: (본문 행, 전체 보기 행). fixed가 없으면 당사 → 이번 주 → 나머지(누적 많은 순)를 전체 보기로 둔다."""
    rows = cum["rows"]
    if not fixed:
        own = [r for r in rows if r["own"]]
        now = [r for r in rows if r["now"] and not r["own"]]
        quiet = sorted([r for r in rows if not r["now"] and not r["own"]], key=lambda r: -sum(sum(c["counts"]) for c in r["cells"].values()))
        return own + now, own + now + quiet
    by = {r["row"]: r for r in rows}
    blank = lambda k: {"row": k, "name": own_label if k == "당사" else k, "own": k == "당사", "now": False, "cells": {}}
    out = [dict(by.get(k) or blank(k), type=kind) for kind, names in fixed.items() for k in names]
    return out, out


def radar_cumulative(cum, th, own_shade="", fixed=None, own_label="당사"):
    """누적 레이더 본문 표와 별첨 '전체 보기' 표(행 순서는 radar_ordered_rows). 고정 행이면 본문 하나뿐이다.
    반환: (본문 HTML, 별첨 HTML 또는 '')"""
    main_rows, full_rows = radar_ordered_rows(cum, fixed, own_label)
    main = radar_table_html(cum, th, main_rows, own_shade)
    if len(full_rows) == len(main_rows):
        return main, ""
    main += radar_link_button("전체 보기 ▼", "#radar-all")
    full = radar_table_html(cum, th, full_rows, own_shade, full=True) + radar_link_button("▲ 경쟁사 레이더로", "#radar")
    return main, full


def fabmap_html(items, th):
    """팹 지도: 공정 영역을 왼쪽에서 오른쪽으로 놓고, 영역마다 이번 주 기사(번호·회사)를 꽂는다. 소식 없는 영역은 흐리게."""
    if not items:
        return ""
    on, off = th.get("ov_line", th["accent"]), "#c3cad3"
    num_c = th.get("ov_num", on)
    pin_b = th.get("ov_pin_border", th["card_border"])
    cells, pins = "", ""
    for k, n in area_columns(items)[:-1]:
        here = [x for x in items if x["area"] == k]
        c = on if here else off
        cells += (f'<td align="center" valign="top" style="padding:0 3px;">'
                  f'<div style="height:4px;background:{c};margin:7px 0 0 0;"></div>'
                  f'<div style="width:14px;height:14px;border-radius:50%;background:{"#ffffff" if not here else c};border:3px solid {c};margin:-9px auto 0 auto;"></div>'
                  f'<div style="font-size:12px;font-weight:800;line-height:1.3;margin-top:6px;color:{th["ink"] if here else "#9aa5b1"};">{html.escape(n)}</div></td>')
        pins += ('<td valign="top" style="padding:6px 3px 0 3px;">' + ("".join(
            f'<div style="background:{th["soft"]};border:1px solid {pin_b};border-radius:{th.get("stage_radius", "7px")};padding:5px 6px;margin-bottom:5px;'
            f'font-size:12px;line-height:1.4;"><b style="color:{num_c};">{html.escape(x["num"])}</b> {html.escape(x["company"])}<br>{stage_chip(x["stage"], th=th)}</div>'
            for x in here) or f'<div style="font-size:11.5px;color:#a4adb8;text-align:center;">소식 없음</div>') + "</td>")
    wide = [x for x in items if x["area"] == AREA_FABWIDE[0]]
    wide_html = ("" if not wide else
                 f'<div style="font-size:12.5px;margin-top:8px;border-top:1px dashed {th["card_border"]};padding-top:7px;"><b>팹 전체</b> · '
                 + " · ".join(f'<b style="color:{num_c};">{html.escape(x["num"])}</b> {html.escape(x["company"])} {stage_chip(x["stage"], th=th)}' for x in wide) + "</div>")
    return (f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="table-layout:fixed;"><tr>{cells}</tr><tr>{pins}</tr></table>'
            + wide_html)


def stage_legend_html(th=None):
    """단계 범례: 네 칸 표(칸마다 꼬리표 위, 설명 아래, 왼쪽 정렬)로 줄을 맞춘다."""
    box = (th or {}).get("radar_cell") == "badge"
    tds = "".join(f'<td width="25%" valign="top" style="text-align:left;padding:0 8px 0 0;">{stage_chip(k, th=th, box=box)}'
                  f'<div style="font-size:11.5px;line-height:1.45;color:#6b7480;margin-top:4px;">{STAGES[k][3]}</div></td>' for k in STAGES)
    return f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="table-layout:fixed;"><tr>{tds}</tr></table>'


def overview_text(items, competitors=(), with_map=True, enabled=False, cumulative_note=""):
    """텍스트본의 [이번 주 판도](레이더 + 팹 지도) 또는 [경쟁사 레이더](레이더만). enabled: 레이더를 쓰는 테마.
    cumulative_note: 누적 레이더면 '지난 N주간 누적 …' 한 줄(누적 표는 HTML본에만 있다)."""
    note = [cumulative_note + " (누적 표는 HTML본)"] if cumulative_note else []
    if not items:
        return (["[경쟁사 레이더]", *note, RADAR_EMPTY_TEXT, ""] if enabled else [])
    if not any(x["chipmaker"] for x in items) and not with_map:
        return ["[경쟁사 레이더]", *note, RADAR_EMPTY_TEXT, ""]
    L = ["[이번 주 판도]", "칩메이커 레이더 (회사 · 영역 · 단계 · 브리핑 번호)"] if with_map else ["[경쟁사 레이더] (회사 · 영역 · 단계 · 브리핑 번호)", *note]
    chips = sorted((x for x in items if x["chipmaker"]), key=lambda x: not x.get("own"))     # 당사 먼저
    L += [f"- {x['company']}: {area_label(x['area'])} · {STAGES[x['stage']][0]} ({x['num']})" for x in chips]
    if not with_map:
        return L + [""]
    L.append("팹 지도 (영역별 이번 주 소식)")
    for k, n in area_columns(items):
        here = [f"{x['num']} {x['company']}" for x in items if x["area"] == k]
        if here or k != AREA_FABWIDE[0]:
            L.append(f"- {n}: " + (", ".join(here) if here else "소식 없음"))
    return L + [""]


HTML_NAME_DEFAULT = "[{week}] 글로벌 FAB 제조 AX Weekly News"    # 소식지 HTML·메일 첨부 파일 이름(2026-12-28 변경). 파일 이름에 쓸 수 없는 '/'는 전각 '／'로 쓴다


def html_file_name(issue_week, pattern=None):
    """소식지 HTML 파일 이름: 설정 newsletter_file_name(기본 '[{week}] 글로벌 FAB 제조 AX Weekly News', week = W48) + .html.
    운영체제가 파일 이름에 못 쓰는 글자(/ \\ : * ? " < > |)는 전각으로 바꾼다."""
    from .common import short_week
    name = (pattern or HTML_NAME_DEFAULT).format(week=short_week(issue_week), issue_week=issue_week)
    name = name.translate(str.maketrans({"/": "／", "\\": "＼", ":": "：", "*": "＊", "?": "？", '"': "＂", "<": "＜", ">": "＞", "|": "｜"}))
    return name + ".html"


def order_articles(draft, own=None):
    """기사 순서(9.8, 2026-12-07): 핵심 → 단신, 각 지면 안에서 칩메이커(T1) 기사를 먼저 두고 나머지는 원래(점수) 순서를 지킨다.
    단신에서는 당사(own_company) 칩메이커 기사가 맨 앞이다(2026-12-28).
    번호는 이 순서로 01부터 매기므로 목차·앵커·레이더 배지·숫자 캡션이 모두 같은 번호를 쓴다. 원고 dict를 그 자리에서 정렬한다."""
    arts = draft.get("articles") or []
    draft["articles"] = sorted(arts, key=lambda a: (
        a["slot"] != "core", not (a["slot"] == "brief" and a.get("chipmaker") is True and own_display(a.get("company"), own)),
        LABEL_CODE.get((a.get("tags") or [""])[0], "B") != "T1"))
    return draft


def week_html(week, accent, rest="#ffffff"):
    """마스트헤드 주차(2026-12-07): '2026-'은 강조색, 'W48'은 흰색."""
    y, _, w = week.partition("-")
    return f'<span style="color:{accent};">{html.escape(y)}-</span><span style="color:{rest};">{html.escape(w)}</span>' if w else html.escape(week)


def src_link(text_html, url):
    """출처 원문 링크(9.8, 2026-12-07): 출처 문구 자체에 원문 주소를 건다. 주소가 없으면 문구만."""
    if not (url or "").startswith(("http://", "https://")):
        return text_html
    return f'<a href="{html.escape(url, quote=True)}" class="src" style="color:#555555;text-decoration:underline;">{text_html}</a>'


def build(draft, ctx):
    """미리 보기용 HTML(이미지는 data URI)과 텍스트본. 반환: (html, text)"""
    r = build_all(draft, ctx)
    return r["html_preview"], r["text"]


def build_all(draft, ctx):
    """발송본 전체. 반환: {"html_eml"(이미지는 cid:), "html_preview"(data URI), "text", "images": [(cid, 바이트, mime)]}.
    ctx["image_loader"](media_ref) → (원본 바이트, 발행처) 또는 None. 없으면 이미지 없이 만든다. ctx["image_max_kb"] 기본 300."""
    draft = copy.deepcopy(draft)          # 출처 줄의 도메인 발행처를 이름으로(예전 원고 안전망, 9.8). 원고 자체는 바꾸지 않는다
    for a in draft.get("articles") or []:
        a["credits"] = [fix_credit_publisher(c) for c in a.get("credits") or []]
    for m in draft.get("more") or []:
        if m.get("credit"):
            m["credit"] = fix_credit_publisher(m["credit"])
    order_articles(draft, ctx.get("own_company"))   # 기사 순서(9.8, 2026-12-07): 지면마다 칩메이커 먼저, 번호는 정렬 뒤 01부터
    from .glossary import apply_term_style, gloss_line
    apply_term_style(draft, ctx.get("term_style"))     # 업계 표기 통일(2026-12-07, 예전 원고 안전망): 서브팹 → Sub Fab, 팹 AI → Fab AI
    full = ctx.get("glossary_full") or {}             # 약어의 원래 이름을 용어 사전 풀이 맨 앞에(2026-12-07)
    for g in draft.get("glossary") or []:
        if g.get("meaning"):
            g["short"] = g["meaning"]                  # 본문 첫 등장 괄호 풀이는 짧은 뜻 그대로
            g["meaning"] = gloss_line(g["term"], g["meaning"], g.get("full") or full.get(g["term"]))
    TIPS.clear()
    TIPS.update({g["term"]: g["meaning"] for g in draft.get("glossary") or [] if g.get("meaning")})      # 툴팁은 원래 이름까지 포함
    images, imgs = [], {}
    loader = ctx.get("image_loader")
    for i, a in enumerate(draft["articles"]):
        img = a.get("image")
        got = loader(img["media_ref"]) if (img and loader and a["slot"] == "core") else None
        if got:
            data, mime, w, h = prepare_image(got[0], ctx.get("image_max_kb", 300))
            cid = f"img{len(images) + 1}@newsletter"
            images.append((cid, data, mime))
            imgs[i] = {"cid": cid, "data": data, "mime": mime, "caption": img["caption"], "credit": got[1]}
    out = {"images": images}
    sink = {}
    for mode in ("eml", "preview"):
        html_doc, text = _build(draft, ctx, imgs, mode, sink)
        out["html_" + mode] = html_doc
    TIPS.clear()          # 다음 호출에 새지 않게(build_all 안에서만 쓴다)
    out["text"] = text
    out["radar_entries"] = sink.get("radar_entries", [])
    out["layout"] = layout_check(draft, ctx, out["html_preview"])      # S6 레이아웃 규칙 점검(9.8, 2026-12-07)      # 누적 레이더 대장에 쌓을 이번 주 칸(S8이 저장)
    return out


def _build(draft, ctx, imgs, mode, sink=None):
    """ctx: issue_week, period, period_short, issue_type, counts{pass_docs,published}, events, status_rows, corrections, note,
    issue_no, n_docs, newsletter_name, newsletter_tagline, newsletter_team, theme. 반환: (html, text)"""
    themes = load_themes()
    key = ctx.get("theme", "A")
    if key not in themes:
        raise ValueError(f"알 수 없는 테마: {key} (A|B|C)")
    th = themes[key]
    b3 = th.get("template") == "newsletter-b3.html"
    show_body = th.get("show_body", True)       # B5(스마트 브리핑)는 핵심 본문을 싣지 않고 요점으로 대신한다
    by_id = {e["event_id"]: e for e in ctx["events"]}
    segs = glossed(draft, th.get("gloss_top", False))
    gmode = th.get("gloss_mode", "inline")       # v4.7: B6·S4는 툴팁(용어에 마우스를 올리면 풀이)
    note = ""        # 축약호의 문서·사건 건수 줄은 싣지 않는다(9.8, 2026-12-28)
    core = [(i, a) for i, a in enumerate(draft["articles"]) if a["slot"] == "core"]
    brief = [(i, a) for i, a in enumerate(draft["articles"]) if a["slot"] == "brief"]
    more = draft.get("more") or []
    punch = draft.get("punch")

    def code_of(a):
        return LABEL_CODE.get((a.get("tags") or [""])[0], "B")

    doc_urls = ctx.get("doc_urls") or {}
    links_on = bool(ctx.get("source_links")) and bool(doc_urls)

    def credit_parts(a):
        """출처 문구와 원문 주소 짝. 순서는 draft.build_credits와 같다(근거 ID에 나온 자료 순서, 없으면 대표 자료)."""
        docs = []
        for e in a.get("evidence_ids") or []:
            d = e.split("/")[0]
            if d in doc_urls and d not in docs:
                docs.append(d)
        if not docs:
            rep = (by_id.get(a["event_id"]) or {}).get("rep_doc_id")
            docs = [rep] if rep in doc_urls else []
        urls = [doc_urls[d] for d in docs]
        return [(c, urls[k] if k < len(urls) and len(urls) == len(a["credits"]) else "") for k, c in enumerate(a["credits"])]

    def credit_html(a):
        if not links_on:
            return html.escape(_s(" / ".join(a["credits"])))
        out = []
        for c, u in credit_parts(a):
            t = html.escape(_s(c))
            out.append(src_link(t, u))
        return " / ".join(out)

    def art(i, a):
        code = code_of(a)
        fg, bg = th["topic"][code]
        figs = a.get("key_figures") or []
        w = max(1, 100 // max(1, len(figs)))
        fig = a.get("figure")
        tags = a.get("tags") or []
        pts = a.get("points") or {}
        points = [{"label": lab, "text_html": to_html(segs[("articles", i, "point_" + k)], gmode)}
                  for k, lab in POINT_LABELS if pts.get(k) and ("articles", i, "point_" + k) in segs]
        pt = {f"pt_{k}_html": to_html(segs[("articles", i, "point_" + k)], gmode) if pts.get(k) and ("articles", i, "point_" + k) in segs else ""
              for k, _ in POINT_LABELS}
        return {**pt, "has_fact": bool(pt["pt_what_html"] or pt["pt_how_much_html"]), "has_view": bool(pt["pt_why_html"] or pt["pt_scope_html"]),
                "pill_html": topic_pill(th, code), "topic_name": B3_NAME[code], "cards_html": topic_cards(a, th.get("accent", "#ffd400"), th.get("ink", "#111111")), "deck": a.get("deck") or "",
                "points": points, "has_points": bool(points), "show_body": show_body or a["slot"] != "core",
                "fig1_value": figs[0]["value"] if figs else "", "fig1_label": figs[0]["label"] if figs else "",
                "fig_rest": [{"value": k["value"], "label": k["label"]} for k in figs[1:]],
                "marker_html": number_marker(th, code) if b3 else "", "tags_text": " · ".join((a.get("tags") or [])[1:]),
                "inner_pad": "10px 18px 16px 18px" if i in imgs else "16px 18px",
                "title": a["title"], "missed_note": _missed_note(by_id.get(a["event_id"]), ctx.get("missed_docs")), "followup": _followup(by_id.get(a["event_id"])), "topic_chip": chip(th, code), "topic_fg": fg, "topic_bg": bg,
                "tags": [{"text": t} for t in (a.get("tags") or [])[1:]], "body_html": to_html(segs[("articles", i, "body")], gmode),
                "watch_html": to_html(segs[("articles", i, "watch")], gmode) if ("articles", i, "watch") in segs else "",
                "credit": " / ".join(a["credits"]), "credit_html": credit_html(a), "has_figures": bool(figs),
                "source_urls": [u for _, u in credit_parts(a) if u] if links_on else [],
                "terms_text": ("🔎 검색어 · " + " · ".join(a["search_terms"])) if a.get("search_terms") else "",
                "figures": [{"value": k["value"], "label": k["label"], "why": k.get("why") or "", "w": w, "vsize": value_size(k["value"])} for k in figs],
                "fig_value": fig["value"] if fig else "", "fig_label": fig["label"] if fig else "", "fig_why": (fig or {}).get("why", ""),
                "image_src": _img_src(imgs.get(i), mode), "image_caption": imgs[i]["caption"] if i in imgs else "",
                "image_credit": imgs[i]["credit"] if i in imgs else ""}
    tldr = []
    for n, (i, a) in enumerate(core + brief, 1):
        code = code_of(a)
        line = (a.get("deck") or a["title"]) if a["slot"] == "core" else a["title"]
        key = ("articles", i, "deck")
        line_html = to_html(segs[key], gmode) if (a["slot"] == "core" and key in segs) else html.escape(_s(line))
        line_plain = to_plain(segs[key]) if (a["slot"] == "core" and key in segs) else line
        tldr.append({"num": f"{n:02d}", "fg": th["topic"][code][0], "pill_html": topic_pill(th, code), "topic_name": B3_NAME[code],
                     "line": line, "line_html": line_html, "line_plain": line_plain, "is_core": a["slot"] == "core", "is_brief": a["slot"] != "core"})
    mins, secs = read_minutes(draft, show_body, ctx.get("read_chars_per_min", 500))
    core_ctx, brief_ctx = [art(i, a) for i, a in core], [art(i, a) for i, a in brief]
    for n, c in enumerate(core_ctx + brief_ctx, 1):       # 30초 브리핑과 같은 번호(E·S 디자인이 기사 앞에 쓴다)
        c["num"] = f"{n:02d}"
    for k, c in enumerate(core_ctx):                      # S6: 섹션 제목 바로 아래 첫 기사는 위 선을 겹쳐 긋지 않는다
        c["is_first"], c["not_first"] = k == 0, k > 0
    numbers = []      # v4.7 '숫자로 보는 이번 주': 게재 기사의 수치를 기사 번호와 함께 모은다(핵심 수치 카드 → 단신 수치)
    for c, (i, a) in zip(core_ctx + brief_ctx, core + brief):
        figs = list(a.get("key_figures") or []) + ([a["figure"]] if a.get("figure") else [])
        for k in figs:
            numbers.append({"num": c["num"], "value": k["value"], "label": k["label"], "why": k.get("why") or "", "vsize": value_size(k["value"]),
                            "topic_name": c["topic_name"], "topic_fg": c["topic_fg"], "topic_bg": c["topic_bg"], "article_title": a["title"]})
    nums = {i: c["num"] for c, (i, a) in zip(core_ctx + brief_ctx, core + brief)}
    ov_items = overview_items(draft, nums, by_id, ctx.get("own_company"), ctx.get("competitor_list")) if th.get("overview") else []
    competitors = list(ctx.get("competitors") or [])
    cumulative = th.get("overview") and th.get("radar_style") == "cumulative"
    radar_all, radar_sub = "", ""
    if cumulative:                                     # 누적 레이더(9.8, 2026-12-06): 지난 호 대장 + 이번 주
        fixed = ctx.get("radar_rows")
        cum = radar_cumulate(ctx.get("radar_history") or [], ov_items, ctx["issue_week"], radar_row_keys(fixed))
        radar, radar_all = radar_cumulative(cum, th, ctx.get("own_row_shade") or "", fixed,
                                            (ctx.get("own_company") or {}).get("display") or "당사")
        radar_sub = radar_sub_text(cum)
        if sink is not None:
            sink["radar_entries"] = radar_entries(ov_items, ctx["issue_week"])
    else:
        radar = radar_html(ov_items, th, competitors, ctx.get("own_row_shade") or "") if th.get("overview") else ""     # 레이더 테마는 소식이 없는 주에도 섹션을 싣는다
    fabmap = fabmap_html(ov_items, th) if th.get("overview") in (True, "all") else ""     # overview: radar면 레이더만
    punch_num, punch_topic = "", ""
    if punch:       # 가장 놀라운 숫자의 기사 번호·분류(2026-12-07): 근거 ID가 든 기사, 없으면 같은 값의 숫자 타일 기사
        pe = punch.get("evidence_id") or ""
        hit = next((c for c, (i, a) in zip(core_ctx + brief_ctx, core + brief) if pe and pe in (a.get("evidence_ids") or [])), None)
        if hit is None and pe:
            hit = next((c for c, (i, a) in zip(core_ctx + brief_ctx, core + brief)
                        if any(e.split("/")[0] == pe.split("/")[0] for e in a.get("evidence_ids") or [])), None)
        if hit is None:
            x = next((x for x in numbers if same_number(x["value"], punch["big"])), None)
            hit = next((c for c in core_ctx + brief_ctx if x and c["num"] == x["num"]), None)
        if hit:
            punch_num, punch_topic = hit["num"], hit["topic_name"]
    if th.get("punch_in_numbers") and punch:        # S6: 가장 놀라운 숫자가 숫자 섹션 맨 앞에 오므로 같은 값의 타일은 한 번만
        numbers = [x for x in numbers if not same_number(x["value"], punch["big"])]
    summary_html = to_html(segs[("summary",)], gmode) if ("summary",) in segs else html.escape(_s(draft["summary"]))
    first = re.split(r"(?<=다\.)\s", _s(draft["summary"]), maxsplit=1)[0]
    index = [{"name": n, "count": c} for n, c in (("브리핑", len(tldr)), ("숫자로 보는 이번 주", len(numbers)), ("이번 주 핵심", len(core)),
                                                    ("단신", len(brief)), ("더 볼 거리", len(more)), ("용어", len([g for g in draft.get("glossary") or [] if g.get("meaning")]) if th.get("glossary_section", True) else 0))
             if c]
    groups = []
    for j, m in enumerate(more):
        code = TOPIC_CODE.get(m["topic"], "B")
        head = TOPIC_NAME[code]
        if not groups or groups[-1]["heading"] != head:
            groups.append({"heading": head, "icon": TOPIC_ICON[code], "fg": th["topic"][code][0], "items": [],
                           "marker_html": number_marker(th, code) if b3 else "", "pill_html": topic_pill(th, code)})
        mdoc = next((e.split("/")[0] for e in m.get("evidence_ids") or [] if e.split("/")[0] in doc_urls), m.get("ref"))
        groups[-1]["items"].append({"gap": MORE_FIRST_GAP if not groups[-1]["items"] else MORE_GAP,      # 더 볼 거리 항목 사이 한 줄 띄움(2026-12-07)
                                    "line_html": to_html(segs[("more", j, "line")], gmode), "credit": m["credit"],
                                    "credit_html": src_link(html.escape(_s(m["credit"])), doc_urls.get(mdoc, "")) if links_on
                                    else html.escape(_s(m["credit"]))})
    status = [{"name": n, "result": r} for n, r in ctx["status_rows"]] if ctx["issue_type"] == "현황호" else []
    corr = [f"{c.get('event_key', '')} 이전 표현 「{c['before']}」 → 수정 표현 「{c['after']}」 ({c.get('date', '')})" for c in ctx.get("corrections") or []]
    gl = [g for g in draft.get("glossary") or [] if g.get("meaning")]
    if not th.get("glossary_section", True):      # S6(2026-12-07): '이번 호 용어 사전'을 싣지 않는다. 본문 용어의 마우스 툴팁(원래 이름 · 풀이)은 그대로
        gl = []
    big = punch["big"] if punch else ""
    t = {**{k: v for k, v in th.items() if k not in ("topic", "name", "hero_dark", "template", "name_em_words", "name_em_color", "show_body",
                                                     "gloss_top", "numbers_panel", "footer", "gloss_mode", "overview", "core_layout",
                                                     "stage_colors", "stage_radius", "ov_grid", "ov_line", "ov_num", "ov_pin_border", "punch_in_numbers", "radar_cell", "radar_style")},
         "has_overview": bool(radar or fabmap), "has_radar": bool(radar), "radar_html": radar, "has_fabmap": bool(fabmap), "fabmap_html": fabmap,
         "stage_legend_html": "" if cumulative else stage_legend_html(th),
         "has_radar_all": bool(radar_all), "radar_all_html": radar_all,
         "radar_sub_html": (f'<div style="font-size:12.5px;color:#777777;margin:4px 0 8px 0;line-height:1.5;">{html.escape(radar_sub)}</div>'
                            + radar_legend_html(tuple(fixed or ()))) if cumulative else "",
         # 레이더 안내: 두 줄, 줄마다 맨 앞에 글 높이만 한 예시 상자(칸과 같은 모양) + 설명
         "radar_guide_html": "" if cumulative else radar_guide_html(th),
         "overview_text": overview_text(ov_items, competitors, bool(fabmap), bool(th.get("overview")), radar_sub),
         "overview_both": bool(radar and fabmap), "overview_title": "이번 주 판도" if (radar and fabmap) else "경쟁사 레이더",
         "semaform": th.get("core_layout") == "semaform",
         "show_footer": th.get("footer", True),
         "tldr": tldr, "has_tldr": bool(tldr), "read_min": mins, "skim_sec": secs, "skim_min": max(1, round(secs / 60)),
         "numbers": numbers, "has_numbers": bool(numbers), "summary_html": summary_html, "preheader": first,
         "index": index, "n_core": len(core), "n_brief": len(brief),
         "brief_rows": pairs(brief_ctx), "number_rows": pairs(numbers), "show_numbers": th.get("numbers_panel", False),
         "has_image": bool(imgs),
         "hero_dark": th["hero_dark"], "hero_light": not th["hero_dark"],
         "title_tag": f"{ctx['newsletter_name']} {ctx['issue_week']} {draft['issue_title']}", "name": ctx["newsletter_name"],
         "name_html": name_html(ctx["newsletter_name"], th["accent"], th), "week_html": week_html(ctx["issue_week"], th["accent"]), "tagline": ctx["newsletter_tagline"].replace("\n", " "), "team": ctx["newsletter_team"],
         "tagline_html": "<br>".join(html.escape(_s(x)) for x in ctx["newsletter_tagline"].split("\n")),     # S6: 설정의 \n에서 줄을 바꾼다
         "publisher": ctx.get("newsletter_publisher") or ctx["newsletter_team"], "schedule": ctx.get("newsletter_schedule") or "",
         "period_compact": period_compact(ctx["period"]),
         "issue_no": ctx["issue_no"], "issue_week": ctx["issue_week"], "period_short": ctx["period_short"], "period": ctx["period"],
         "masthead_chips": [{"chip": chip(th, c, "11.5px")} for c in ("T1", "T2", "T3", "T4")],
         "n_docs": ctx["n_docs"], "n_pub": ctx["counts"]["published"], "note": note,
         "issue_title": draft["issue_title"], "summary": draft["summary"],
         "punch": bool(punch), "punch_alone": bool(punch) and not (numbers and th.get("numbers_panel", False)), "punch_big_text": big, "punch_big_size": 40 if len(big) <= 6 else 26 if len(big) <= 12 else 20,
         "punch_label_text": punch["label"] if punch else "", "punch_text_body": punch["text"] if punch else "",
         "punch_twist_body": punch["twist"] if punch else "", "punch_num": punch_num, "punch_topic": punch_topic,
         "has_status": bool(status), "status_rows": status, "status_note": ctx["note"] if status else "",
         "has_core": bool(core), "core": core_ctx, "has_brief": bool(brief), "brief": brief_ctx,
         "has_more": bool(groups), "more": groups, "has_gloss": bool(gl), "glossary": [{"term": g["term"], "meaning": g["meaning"]} for g in gl],
         "has_corr": bool(corr), "corrections": [{"text": c} for c in corr], "excluded_count": draft.get("excluded_count", 0)}
    out_html = fill((TEMPLATE_DIR / th.get("template", "newsletter.html")).read_text(encoding="utf-8"), t)
    verify_static(out_html, allow_source_links=links_on)
    return out_html, build_text(draft, ctx, t, segs, core, brief, groups, gl, note, imgs, b3, show_body)


def ctx_theme_flag(ctx, key):
    return bool(load_themes().get(ctx.get("theme", "A"), {}).get(key))


def build_text(draft, ctx, t, segs, core, brief, groups, gl, note, imgs=None, b3=False, show_body=True):
    imgs = imgs or {}
    L = [f"{ctx['newsletter_name']} · {ctx['issue_week']}", ctx["newsletter_tagline"].replace("\n", " "),     # 호수 표기 없음(2026-12-07)
         f"대상 기간 {ctx['period']}", "01 칩메이커 · 02 설비사 · 03 제조 AI 솔루션 · 04 Physical AI" if b3 else
         "칩메이커 · 설비사 · 제조 AI 솔루션 · Physical AI" if ctx.get("theme") not in ("A", "B", "C") else
         "🏭 칩메이커 · ⚙️ 설비사 · 📊 제조 AI 솔루션 · 🤖 Physical AI", "",
         "[이번 주 헤드라인]", draft["issue_title"], "", "[요약]", to_plain(segs[("summary",)]) if ("summary",) in segs else draft["summary"], ""]
    if t["tldr"]:
        brief_name = "30초 브리핑" if t.get("show_footer", True) else "이번 주 브리핑"   # B6·S4는 HTML과 같은 이름
        L.append(f"[{brief_name}]")      # 읽는 시간 표기 없음(2026-12-07)
        L += [f"{x['num']} {x.get('line_plain', x['line'])}" for x in t["tldr"]] + [""]
    L += t.get("overview_text") or []
    if note:
        L += [note, ""]
    p = draft.get("punch")
    inside = bool(p) and ctx_theme_flag(ctx, "punch_in_numbers") and t.get("show_numbers")
    if p and not inside:
        L += [f"[{p['label']}]", f"{p['big']} — {p['text']}", p["twist"], ""]
    if inside:        # S6: 숫자로 보는 이번 주 맨 앞에 가장 놀라운 숫자
        L += ["[숫자로 보는 이번 주]", f"{p['label']} · {p['big']} — {p['text']}", p["twist"]]
        L += [f"- {x['value']} {x['label']} (기사 {x['num']})" + (f" — {x['why']}" if x["why"] else "") for x in t["numbers"]] + [""]
    elif t.get("show_numbers") and t["numbers"]:
        L.append("[숫자로 보는 이번 주]")
        L += [f"- {x['value']} {x['label']} (기사 {x['num']})" + (f" — {x['why']}" if x["why"] else "") for x in t["numbers"]] + [""]
    if t["has_status"]:
        L.append("[네 분야 조사 결과]")
        L += [f"- {r['name']}: {r['result']}" for r in t["status_rows"]]
        L += [f"0건 사유: {ctx['note']}", ""]

    def article(i, a, tc):
        fu = tc["followup"]
        L.append((f"({fu}) " if fu else "") + a["title"])
        if a.get("tags") and t.get("show_footer", True):     # B6·S4는 꼬리표 글을 싣지 않는다(9.8 중언부언 지양)
            L.append("  꼬리표: " + " · ".join(a["tags"]))
        if i in imgs:
            L.append(f"  [이미지] {imgs[i]['caption']} · 이미지 · {imgs[i]['credit']}")
        if a.get("deck") and a["slot"] == "core":
            L.append(f"  ▶ {a['deck']}")
        for k, lab in POINT_LABELS:
            if ("articles", i, "point_" + k) in segs:
                if t.get("semaform"):        # B7: 확인된 사실(무슨 일·얼마나) | 해석과 한계(왜 중요·근거와 한계)
                    lab = SEMAFORM_LABELS[k]
                L.append(f"  · {lab}: {to_plain(segs[('articles', i, 'point_' + k)])}")
        if show_body or a["slot"] != "core":
            L.append(to_plain(segs[("articles", i, "body")]))
        figs = (a.get("key_figures") or []) + ([a["figure"]] if a.get("figure") else [])
        if figs:
            L.append("  수치: " + " / ".join(f"{k['value']} {k['label']}" + (f"(왜 중요: {k['why']})" if k.get("why") else "") for k in figs))
        if ("articles", i, "watch") in segs:
            L.append(f"  MTC AX Insight · {to_plain(segs[('articles', i, 'watch')])}")
        L.append(f"  출처 · {tc['credit']}")
        if tc.get("source_urls"):
            L.append(SRC_MARK + "  원문 · " + " / ".join(tc["source_urls"]))
        if tc.get("missed_note"):
            L.append(f"  ※ {tc['missed_note']}")
        if a.get("search_terms"):
            L.append("  검색어 · " + ", ".join(a["search_terms"]))
        L.append("")
    if t["has_core"]:
        L.append("[이번 주 핵심]")
        for (i, a), tc in zip(core, t["core"]):
            article(i, a, tc)
    if t["has_brief"]:
        L.append("[단신]")
        for (i, a), tc in zip(brief, t["brief"]):
            article(i, a, tc)
    if groups:
        L.append("[더 볼 거리]")
        j = 0
        for g in groups:
            L.append(f"<{g['heading']}>")
            for k, it in enumerate(g["items"]):
                if k:
                    L.append("")          # 항목 사이 한 줄 띄움(2026-12-07)
                L += [f"- {to_plain(segs[('more', j, 'line')])}", f"  {it['credit']}"]
                j += 1
        L.append("")
    if gl:
        L.append("[이번 호 용어 사전]")
        L += [f"- {g['term']}: {g['meaning']}" for g in gl] + [""]
    if t["has_corr"]:
        L += ["[정정]"] + [c["text"] for c in t["corrections"]] + [""]
    if not t.get("show_footer", True):      # B6·S4: 꼬리말(받는 이유·만드는 방식·링크·의견)을 싣지 않는다(9.8 중언부언 지양)
        return "\n".join(_line(x) for x in L).rstrip() + "\n"
    L += [f"{ctx['newsletter_name']}는 {ctx['newsletter_team']}이 매주 화요일 보내는 제조 AI 동향 소식지입니다. 이번 호는 공개 자료 {ctx['n_docs']}건을 검토해 "
          f"{ctx['counts']['published']}건을 골랐고, 사내 AI가 초안을 쓰고 편집자가 검토했습니다. 원문 링크는 보안 정책상 싣지 않으니 출처의 발행처·제목으로 검색해 보세요."
          + (" 이미지는 각 발행처의 공개 자료이며 저작권은 발행처에 있습니다." if imgs else ""),
          f"이 밖에 검토했으나 싣지 않은 자료는 {t['excluded_count']}건입니다.", "의견·제보·정정은 이 메일에 회신해 주세요."]
    return "\n".join(_line(x) for x in L) + "\n"


SRC_MARK = "\x00src\x00"      # 텍스트본의 원문 주소 줄 표시: 이 줄만 URL 거르기를 건너뛴다(source_links를 켰을 때만 생긴다)


def _line(x):
    return x[len(SRC_MARK):] if x.startswith(SRC_MARK) else _s(x)


def build_eml(draft, ctx, built):
    from .common import short_week
    """newsletter.eml: multipart/related(HTML + 텍스트 대체본, 이미지는 cid로 내장). 제목 = [W00] 소식지 이름 + 헤드라인. 수신자는 비운다(편집자가 정한다)."""
    msg = EmailMessage()
    msg["Subject"] = f"[{short_week(ctx['issue_week'])}] {ctx['newsletter_name']} {draft['issue_title']}"
    if ctx.get("newsletter_from"):
        msg["From"] = ctx["newsletter_from"]
    msg["X-Unsent"] = "1"       # 메일 프로그램이 보내지 않은 초안으로 연다
    msg.set_content(built["text"])
    msg.add_alternative(built["html_eml"], subtype="html")
    html_part = msg.get_payload()[1]
    for cid, data, mime in built["images"]:
        maintype, subtype = mime.split("/")
        html_part.add_related(data, maintype, subtype, cid=f"<{cid}>")
    # 첨부(2026-12-07): 본문과 같은 소식지 HTML(이미지 내장)을 파일로도 붙인다. 메일 본문이 깨지거나 전달할 때 그대로 열 수 있게
    fname = ctx.get("attachment_name") or html_file_name(ctx["issue_week"], ctx.get("newsletter_file_name"))
    msg.make_mixed()
    msg.add_attachment(built["html_preview"].encode("utf-8"), maintype="text", subtype="html", filename=fname)
    return msg


# S6 레이아웃 규칙 점검(9.8, 2026-12-07): 발송 확인·S8이 발송본 HTML로 확인한다 ------------------------------------
LAYOUT_RULES = ["목차 앵커", "RETURN", "출처 링크", "분류 뱃지", "마스트헤드", "메타 바", "기사 순서", "번호 일치", "삭제 항목", "용어 사전", "더 볼 거리 간격", "레이더 고정 행"]


def layout_check(draft, ctx, html_doc):
    """S6 기본 규칙이 발송본에 적용됐는지 본다. draft는 order_articles를 거친 원고(build_all 안의 사본).
    반환: 문제 목록 [{rule, message}] (비어 있으면 통과)."""
    th = load_themes().get(ctx.get("theme", "A"), {})
    if not th.get("layout_rules") or not [a for a in draft.get("articles") or [] if a["slot"] in ("core", "brief")]:
        return []      # 게재 기사가 없는 호(현황호)는 목차·기사 규칙이 없다
    out = []
    bad = lambda rule, msg: out.append({"rule": rule, "message": msg})
    arts = [a for a in draft.get("articles") or [] if a["slot"] in ("core", "brief")]
    nums = [f"{n:02d}" for n in range(1, len(arts) + 1)]
    h = html_doc
    # 목차 앵커: 맨 위 Top 앵커, 목차의 번호와 제목 모두 기사로
    if not re.search(r'<a name="top"', h):
        bad("목차 앵커", "목차에 Top 앵커(#top)가 없음")
    toc = h[h.find('name="top"'):h.find("<!-- 경쟁사 레이더") if "<!-- 경쟁사 레이더" in h else len(h)]
    for n in nums:
        if toc.count(f'href="#art-{n}"') < 2:
            bad("목차 앵커", f"목차 {n}번의 번호·제목이 모두 기사로 이어지지 않음")
        if f'name="art-{n}"' not in h:
            bad("목차 앵커", f"기사 {n}번의 앵커가 없음")
    # 기사별 블록
    starts = [(n, h.find(f'<a name="art-{n}"')) for n in nums]
    ends = [s for _, s in starts[1:]] + [min(i for i in (h.find("더 볼 거리</div>"), h.find("이번 호 용어 사전"), len(h)) if i > 0)]
    links_on = bool(ctx.get("source_links")) and bool(ctx.get("doc_urls"))
    for (n, s), e, a in zip(starts, ends, arts):
        if s < 0:
            continue
        blk = h[s:e]
        ret = blk.find('href="#top"')
        if ret < 0 or "RETURN" not in blk[ret:ret + 120]:
            bad("RETURN", f"기사 {n}번 끝에 #top으로 가는 RETURN이 없음")
        else:
            src_i, term_i = blk.find("출처 · "), blk.find("검색어 · ")
            if ret < max(src_i, term_i) or "align=\"right\"" not in blk[max(0, ret - 400):ret]:
                bad("RETURN", f"기사 {n}번 RETURN이 출처·검색어 줄 아래 오른쪽이 아님")
        if links_on:
            line = blk[blk.find("출처 · "):]
            line = line[:line.find("</div>")]
            if line.count('class="src"') < len(a.get("credits") or []):
                bad("출처 링크", f"기사 {n}번 출처 {len(a.get('credits') or [])}건 중 원문 링크 {line.count('class=\"src\"')}건")
            if len(a.get("credits") or []) > 1 and line.count(" / ") < len(a["credits"]) - 1:
                bad("출처 링크", f"기사 {n}번 여러 출처가 슬래시로 구분되지 않음")
            if a["slot"] == "brief" and any(nm in re.sub(r"<[^>]+>", "", line) for nm in ("· 칩메이커", "· 설비사", "· 제조 AI 솔루션", "· 제조 솔루션", "· Physical AI", "· 단신")):
                bad("삭제 항목", f"단신 {n}번 출처 줄에 분류 표기가 있음")
        want = len(card_codes(a))
        got = len(re.findall(r'display:inline-block;background:[^;]+;color:[^;]+;font-size:11\.5px;font-weight:900;letter-spacing:0\.5px', blk[:blk.find("</td>") + 600]))
        if got != want:
            bad("분류 뱃지", f"기사 {n}번 분류 뱃지 {got}개(필요 {want}개)")
    if links_on:
        more_blk = h[h.find("더 볼 거리</div>"):h.find("<!--", h.find("더 볼 거리</div>")) if "더 볼 거리</div>" in h else 0]
        items = more_blk.count("■ ")
        if items and more_blk.count('class="src"') < items:
            bad("출처 링크", f"더 볼 거리 {items}건 중 원문 링크 {more_blk.count('class=\"src\"')}건")
    # 마스트헤드·메타 바
    name, week = ctx.get("newsletter_name", ""), ctx.get("issue_week", "")
    acc = th.get("accent", "")
    if name.endswith("Weekly News") and f'<span style="color:{acc};">Weekly News</span>' not in h:
        bad("마스트헤드", "'Weekly News'만 강조색이 아님")
    y, _, w = week.partition("-")
    if f'<span style="color:{acc};">{y}-</span><span style="color:#ffffff;">{w}</span>' not in h:
        bad("마스트헤드", f"주차 표기가 '{y}-'(강조색)·'{w}'(흰색)가 아님")
    for txt, rule in ((ctx.get("newsletter_schedule"), "마스트헤드"), (ctx.get("newsletter_publisher"), "메타 바"),
                      (period_compact(ctx.get("period", "")), "메타 바")):
        if txt and html.escape(txt) not in h:
            bad(rule, f"'{txt}' 표기가 없음")
    tag1 = (ctx.get("newsletter_tagline") or "").split("\n")[0]
    if tag1 and html.escape(tag1) not in h:
        bad("마스트헤드", "부제가 없음")
    # 기사 순서: 각 지면에서 칩메이커가 먼저
    for slot in ("core", "brief"):
        here = [a for a in arts if a["slot"] == slot]
        if any(LABEL_CODE.get((a.get("tags") or [""])[0], "B") == "T1" for a in here) and "T1" not in card_codes(here[0]):
            bad("기사 순서", f"{'핵심' if slot == 'core' else '단신'} 첫 기사가 칩메이커가 아님")
    # 번호 일치: 레이더 배지·숫자 캡션이 기사 번호 안에 있어야
    for m in re.findall(r'href="#art-(\d{2})"', h):
        if m not in nums:
            bad("번호 일치", f"없는 기사 번호 {m}로 가는 링크")
    if draft.get("punch") and "숫자로 보는 이번 주" in h:
        sec = h[h.find("숫자로 보는 이번 주"):]
        sec = sec[:sec.find("<!--LOOP number_rows-->") if "<!--LOOP number_rows-->" in sec else 3000]
        box = sec[:sec.find("</table>", sec.find(html.escape(draft["punch"].get("twist") or "") or "</table>"))]
        if not re.search(r"기사 \d{2} · ", box):
            bad("번호 일치", "가장 놀라운 숫자 상자에 기사 번호·분류가 없음")
    for m in re.findall(r"기사 (\d{2}) · ", h):
        if m not in nums:
            bad("번호 일치", f"숫자 캡션의 기사 번호 {m}가 없음")
    # 용어 사전: 모든 용어에 원래 이름(영문 full name)이 있어야 한다(영어 낱말 용어 'Sub Fab'·'Physical AI'처럼 이미 영어면 예외)
    fullmap = ctx.get("glossary_full") or {}
    for g in draft.get("glossary") or []:
        if not g.get("meaning"):
            continue
        t = g["term"]
        full_t = g.get("full") or fullmap.get(t) or ""
        if re.fullmatch(r"[A-Za-z][A-Za-z ]*", t) and " " in t:
            continue
        if full_t and full_t.casefold() == t.casefold():
            continue          # 약어가 아니라 이름이라 풀어 쓸 말이 없는 용어(예: ADClaw)
        if not full_t or (full_t not in g["meaning"] and not g["meaning"].startswith(full_t)):
            bad("용어 사전", f"용어 '{t}'에 원래 이름(full name)이 없음 — glossary.yaml full_names에 추가하세요")
    if not th.get("glossary_section", True) and "이번 호 용어 사전" in h:
        bad("용어 사전", "'이번 호 용어 사전' 섹션이 남아 있음(S6는 싣지 않고 본문 용어 툴팁만 둔다)")
    # 더 볼 거리 항목 사이 한 줄 띄움(2026-12-07)
    mi = h.find("더 볼 거리</div>")
    if mi >= 0:
        nxt = [i for i in (h.find("name=\"radar-all\"", mi), h.find("<!--", mi)) if i > 0]
        blk = h[mi:min(nxt) if nxt else len(h)]
        items, groups_n = blk.count("■ "), blk.count("background:%s;padding:1px 5px;" % th.get("accent", "#ffd60a"))
        if items > groups_n and blk.count(f"margin-top:{MORE_GAP}px") < items - groups_n:
            bad("더 볼 거리 간격", f"더 볼 거리 항목 {items}건 사이가 한 줄({MORE_GAP}px)씩 떨어져 있지 않음")
    # 레이더 고정 행(2026-12-14 확정, 2026-12-21 점검 추가): 설정 radar_rows의 회사를 그 순서로 항상 모두 싣고 '전체 보기'는 없어야 한다
    fixed = ctx.get("radar_rows")
    if fixed and 'name="radar"' in h:
        keys = radar_row_keys(fixed)
        sec = h[h.find('name="radar"'):h.find("숫자로 보는 이번 주") if "숫자로 보는 이번 주" in h else len(h)]
        names = [n for n in re.findall(r'padding:4px 10px;font-size:13px;font-weight:800;line-height:1\.3;">([^<]*)</td>', sec) if "합계" not in n]
        if len(names) != len(keys):
            bad("레이더 고정 행", f"레이더 행이 {len(names)}곳(고정 {len(keys)}곳: {' · '.join(keys)})")
        if 'name="radar-all"' in h or "전체 보기" in sec:
            bad("레이더 고정 행", "고정 행 레이더에 '전체 보기' 별첨이 남아 있음")
    # 삭제 항목
    if re.search(r"제\s*\d+\s*호|ISSUE\s*\d", re.sub(r"<[^>]+>", " ", h)):
        bad("삭제 항목", "호수 표기가 남아 있음")
    if re.search(r"약 \d+분|분 읽기|읽는 시간", re.sub(r"<[^>]+>", " ", h)):
        bad("삭제 항목", "읽는 시간 표기가 남아 있음")
    if RADAR_EMPTY_TEXT in h:
        bad("삭제 항목", "레이더 '제조 AI 소식 없음' 행이 남아 있음")
    seen, uniq = set(), []
    for p in out:
        k = (p["rule"], p["message"])
        if k not in seen:
            seen.add(k)
            uniq.append(p)
    return uniq
